"""Comprehensive unit & API tests for Phase 2B ONVIF camera client, guard/auto-return, and router."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import stat
import xml.etree.ElementTree as ET
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.camera_onvif import (
    CameraManager,
    CameraUnreachableError,
    OnvifCameraClient,
    _local,
)
from app.config import Settings, load_settings
from app.main import create_app

CSRF_HEADER = {"X-CCTV-CSRF": "1"}
TEST_SECRET_PASSWORD = "ultra-secret-onvif-password-999"


class FakeClock:
    """Deterministic injectable clock for cache, guard, and auto-return tests."""

    def __init__(self, start: float = 1_798_720_000.0) -> None:
        self.t = start

    def now(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class FakeOnvifServer:
    """Stateful fake ONVIF SOAP 1.2 responder returning realistic XML payloads."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []  # (url, action_name, body_xml)
        self.unreachable: bool = False
        self.fail_on_action: dict[str, Exception | tuple[int, str]] = {}
        self.ignore_encoder_field: str | None = None
        self.presets: list[dict[str, str]] = [{"token": "PRESET_1", "name": "Home"}]
        self._preset_seq = 2

        self.encoders: dict[str, dict[str, Any]] = {
            "V_ENC_000": {
                "width": 2304,
                "height": 1296,
                "fps": 15,
                "bitrate_kbps": 4096,
                "gov_length": 80,
                "quality": 4,
                "encoding_interval": 50,
            },
            "V_ENC_001": {
                "width": 640,
                "height": 360,
                "fps": 15,
                "bitrate_kbps": 512,
                "gov_length": 20,
                "quality": 3,
                "encoding_interval": 50,
            },
        }
        self.imaging: dict[str, Any] = {
            "brightness": 50,
            "contrast": 50,
            "saturation": 50,
            "sharpness": 50,
            "backlight": "OFF",
            "exposure_mode": "AUTO",
            "min_exposure_time": 10,
            "max_exposure_time": 40000,
            "min_gain": 0,
            "max_gain": 100,
            "ir_cut": "AUTO",
            "wdr": "OFF",
            "wdr_level": 50,
            "white_balance": "AUTO",
            "focus_mode": "AUTO",  # unrelated node to verify merge preservation
        }

    def _wrap(self, body: str) -> str:
        return (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
            'xmlns:tt="http://www.onvif.org/ver10/schema" '
            'xmlns:trt="http://www.onvif.org/ver10/media/wsdl" '
            'xmlns:tptz="http://www.onvif.org/ver20/ptz/wsdl" '
            'xmlns:timg="http://www.onvif.org/ver20/imaging/wsdl">'
            f"<s:Body>{body}</s:Body></s:Envelope>"
        )

    def _encoder_xml(self, token: str, tag: str = "trt:Configuration") -> str:
        e = self.encoders[token]
        return (
            f'<{tag} token="{token}">'
            f"<tt:Name>{token}</tt:Name>"
            "<tt:UseCount>2</tt:UseCount>"
            "<tt:Encoding>H264</tt:Encoding>"
            f"<tt:Resolution><tt:Width>{e['width']}</tt:Width><tt:Height>{e['height']}</tt:Height></tt:Resolution>"
            f"<tt:Quality>{e['quality']}</tt:Quality>"
            "<tt:RateControl>"
            f"<tt:FrameRateLimit>{e['fps']}</tt:FrameRateLimit>"
            f"<tt:EncodingInterval>{e['encoding_interval']}</tt:EncodingInterval>"
            f"<tt:BitrateLimit>{e['bitrate_kbps']}</tt:BitrateLimit>"
            "</tt:RateControl>"
            "<tt:H264>"
            f"<tt:GovLength>{e['gov_length']}</tt:GovLength>"
            "<tt:H264Profile>Baseline</tt:H264Profile>"
            "</tt:H264>"
            "<tt:Multicast><tt:Address><tt:Type>IPv4</tt:Type></tt:Address><tt:Port>0</tt:Port></tt:Multicast>"
            "<tt:SessionTimeout>PT60S</tt:SessionTimeout>"
            f"</{tag}>"
        )

    def _imaging_xml(self) -> str:
        im = self.imaging
        return (
            "<timg:ImagingSettings>"
            f"<tt:BacklightCompensation><tt:Mode>{im['backlight']}</tt:Mode></tt:BacklightCompensation>"
            f"<tt:Brightness>{im['brightness']}</tt:Brightness>"
            f"<tt:Saturation>{im['saturation']}</tt:Saturation>"
            f"<tt:Contrast>{im['contrast']}</tt:Contrast>"
            f"<tt:Exposure>"
            f"<tt:Mode>{im['exposure_mode']}</tt:Mode>"
            f"<tt:MinExposureTime>{im['min_exposure_time']}</tt:MinExposureTime>"
            f"<tt:MaxExposureTime>{im['max_exposure_time']}</tt:MaxExposureTime>"
            f"<tt:MinGain>{im['min_gain']}</tt:MinGain>"
            f"<tt:MaxGain>{im['max_gain']}</tt:MaxGain>"
            f"</tt:Exposure>"
            f"<tt:Focus><tt:AutoFocusMode>{im['focus_mode']}</tt:AutoFocusMode></tt:Focus>"
            f"<tt:IrCutFilter>{im['ir_cut']}</tt:IrCutFilter>"
            f"<tt:Sharpness>{im['sharpness']}</tt:Sharpness>"
            f"<tt:WideDynamicRange><tt:Mode>{im['wdr']}</tt:Mode><tt:Level>{im['wdr_level']}</tt:Level></tt:WideDynamicRange>"
            f"<tt:WhiteBalance><tt:Mode>{im['white_balance']}</tt:Mode></tt:WhiteBalance>"
            "</timg:ImagingSettings>"
        )

    async def transport(self, url: str, body: str, soap_action: str | None) -> tuple[int, str]:
        root = ET.fromstring(body)
        soap_body = next(el for el in root.iter() if _local(el.tag) == "Body")
        req_elem = list(soap_body)[0]
        action = _local(req_elem.tag)
        self.calls.append((url, action, body))

        if self.unreachable:
            raise CameraUnreachableError("camera unreachable")

        if action in self.fail_on_action:
            outcome = self.fail_on_action[action]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        if action == "GetProfiles":
            main_enc = self._encoder_xml("V_ENC_000", tag="tt:VideoEncoderConfiguration")
            sub_enc = self._encoder_xml("V_ENC_001", tag="tt:VideoEncoderConfiguration")
            return 200, self._wrap(
                "<trt:GetProfilesResponse>"
                '<trt:Profiles token="PROFILE_000"><tt:Name>main</tt:Name>'
                "<tt:VideoSourceConfiguration><tt:SourceToken>V_SRC_000</tt:SourceToken></tt:VideoSourceConfiguration>"
                f"{main_enc}</trt:Profiles>"
                '<trt:Profiles token="PROFILE_001"><tt:Name>sub</tt:Name>'
                "<tt:VideoSourceConfiguration><tt:SourceToken>V_SRC_000</tt:SourceToken></tt:VideoSourceConfiguration>"
                f"{sub_enc}</trt:Profiles>"
                "</trt:GetProfilesResponse>"
            )

        if action == "GetVideoEncoderConfiguration":
            tok = next(
                (el.text.strip() for el in req_elem.iter() if _local(el.tag) == "ConfigurationToken" and el.text),
                "V_ENC_000",
            )
            return 200, self._wrap(
                f"<trt:GetVideoEncoderConfigurationResponse>{self._encoder_xml(tok)}</trt:GetVideoEncoderConfigurationResponse>"
            )

        if action == "SetVideoEncoderConfiguration":
            cfg = next(el for el in req_elem.iter() if _local(el.tag) == "Configuration")
            tok = cfg.attrib["token"]
            cur = self.encoders[tok]
            for el in cfg.iter():
                tag = _local(el.tag)
                if el.text is None:
                    continue
                if tag == "BitrateLimit" and self.ignore_encoder_field != "bitrate_kbps":
                    cur["bitrate_kbps"] = int(el.text.strip())
                elif tag == "FrameRateLimit" and self.ignore_encoder_field != "fps":
                    cur["fps"] = int(el.text.strip())
                elif tag == "GovLength" and self.ignore_encoder_field != "gov_length":
                    cur["gov_length"] = int(el.text.strip())
                elif tag == "Quality" and self.ignore_encoder_field != "quality":
                    cur["quality"] = int(float(el.text.strip()))
            return 200, self._wrap("<trt:SetVideoEncoderConfigurationResponse/>")

        if action == "GetVideoEncoderConfigurationOptions":
            return 200, self._wrap(
                "<trt:GetVideoEncoderConfigurationOptionsResponse><trt:Options>"
                "<tt:QualityRange><tt:Min>0</tt:Min><tt:Max>100</tt:Max></tt:QualityRange>"
                "<tt:H264>"
                "<tt:ResolutionsAvailable><tt:Width>2560</tt:Width><tt:Height>1440</tt:Height></tt:ResolutionsAvailable>"
                "<tt:ResolutionsAvailable><tt:Width>2304</tt:Width><tt:Height>1296</tt:Height></tt:ResolutionsAvailable>"
                "<tt:ResolutionsAvailable><tt:Width>640</tt:Width><tt:Height>360</tt:Height></tt:ResolutionsAvailable>"
                "<tt:GovLengthRange><tt:Min>10</tt:Min><tt:Max>100</tt:Max></tt:GovLengthRange>"
                "<tt:FrameRateRange><tt:Min>1</tt:Min><tt:Max>30</tt:Max></tt:FrameRateRange>"
                "<tt:H264ProfilesSupported>Baseline</tt:H264ProfilesSupported>"
                "</tt:H264>"
                "</trt:Options></trt:GetVideoEncoderConfigurationOptionsResponse>"
            )

        if action == "GetNodes":
            return 200, self._wrap(
                '<tptz:GetNodesResponse><tptz:PTZNode token="NODE_000">'
                "<tt:SupportedPTZSpaces>"
                "<tt:AbsolutePanTiltPositionSpace><tt:XRange><tt:Min>-1</tt:Min><tt:Max>1</tt:Max></tt:XRange></tt:AbsolutePanTiltPositionSpace>"
                "<tt:AbsoluteZoomPositionSpace><tt:XRange><tt:Min>0</tt:Min><tt:Max>1</tt:Max></tt:XRange></tt:AbsoluteZoomPositionSpace>"
                "</tt:SupportedPTZSpaces></tptz:PTZNode></tptz:GetNodesResponse>"
            )

        if action == "GetConfigurations":
            return 200, self._wrap(
                '<tptz:GetConfigurationsResponse><tptz:PTZConfiguration token="PTZ_000"/></tptz:GetConfigurationsResponse>'
            )

        if action == "GetPresets":
            items = "".join(
                f'<tptz:Preset token="{p["token"]}"><tt:Name>{p["name"]}</tt:Name></tptz:Preset>'
                for p in self.presets
            )
            return 200, self._wrap(f"<tptz:GetPresetsResponse>{items}</tptz:GetPresetsResponse>")

        if action == "SetPreset":
            name = next(
                (el.text.strip() for el in req_elem.iter() if _local(el.tag) == "PresetName" and el.text),
                "Preset",
            )
            existing_tok = next(
                (el.text.strip() for el in req_elem.iter() if _local(el.tag) == "PresetToken" and el.text),
                None,
            )
            if existing_tok:
                for p in self.presets:
                    if p["token"] == existing_tok:
                        p["name"] = name
                tok = existing_tok
            else:
                tok = f"PRESET_{self._preset_seq}"
                self._preset_seq += 1
                self.presets.append({"token": tok, "name": name})
            return 200, self._wrap(f"<tptz:SetPresetResponse><tptz:PresetToken>{tok}</tptz:PresetToken></tptz:SetPresetResponse>")

        if action in ("ContinuousMove", "Stop", "GotoPreset"):
            return 200, self._wrap(f"<tptz:{action}Response/>")

        if action == "GetImagingSettings":
            return 200, self._wrap(
                f"<timg:GetImagingSettingsResponse>{self._imaging_xml()}</timg:GetImagingSettingsResponse>"
            )

        if action == "SetImagingSettings":
            img = next(el for el in req_elem.iter() if _local(el.tag) == "ImagingSettings")
            for child in list(img):
                tag = _local(child.tag)
                if tag == "Brightness" and child.text:
                    self.imaging["brightness"] = int(child.text.strip())
                elif tag == "Contrast" and child.text:
                    self.imaging["contrast"] = int(child.text.strip())
                elif tag == "Saturation" and child.text:
                    self.imaging["saturation"] = int(child.text.strip())
                elif tag == "Sharpness" and child.text:
                    self.imaging["sharpness"] = int(child.text.strip())
                elif tag == "IrCutFilter" and child.text:
                    self.imaging["ir_cut"] = child.text.strip()
                elif tag == "BacklightCompensation":
                    mode = next((c.text.strip() for c in child if _local(c.tag) == "Mode" and c.text), None)
                    if mode:
                        self.imaging["backlight"] = mode
                elif tag == "WideDynamicRange":
                    for c in child:
                        if _local(c.tag) == "Mode" and c.text:
                            self.imaging["wdr"] = c.text.strip()
                        elif _local(c.tag) == "Level" and c.text:
                            self.imaging["wdr_level"] = int(c.text.strip())
                elif tag == "Exposure":
                    for c in child:
                        if _local(c.tag) == "MaxExposureTime" and c.text:
                            self.imaging["max_exposure_time"] = int(c.text.strip())
                        elif _local(c.tag) == "MaxGain" and c.text:
                            self.imaging["max_gain"] = int(c.text.strip())
                elif tag == "WhiteBalance":
                    mode = next((c.text.strip() for c in child if _local(c.tag) == "Mode" and c.text), None)
                    if mode:
                        self.imaging["white_balance"] = mode
                elif tag == "Focus":
                    mode = next((c.text.strip() for c in child if _local(c.tag) == "AutoFocusMode" and c.text), None)
                    if mode:
                        self.imaging["focus_mode"] = mode
            return 200, self._wrap("<timg:SetImagingSettingsResponse/>")

        return 500, "unexpected action"


def _make_camera_env(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    *,
    allow_control: bool = True,
    return_seconds: int = 25,
) -> tuple[Settings, FakeOnvifServer, FakeClock, list[float]]:
    cam_env = tmp_path / "camera.env"
    cam_env.write_text(
        f"CCTV_DASH_CAMERA_USER=camadmin\nCCTV_DASH_CAMERA_PASSWORD={TEST_SECRET_PASSWORD}\n",
        encoding="utf-8",
    )
    env = {
        **fixture_env["env"],
        "CCTV_DASH_ALLOW_CAMERA_CONTROL": "1" if allow_control else "0",
        "CCTV_DASH_CAMERA_ENV_FILE": str(cam_env),
        "CCTV_DASH_CAMERA_ONVIF_URL": "http://127.0.0.1:19997/onvif/",
        "CCTV_DASH_CAMERA_GUARD_FILE": str(tmp_path / "state" / "camera_guard.json"),
        "CCTV_DASH_CAMERA_STATE_FILE": str(tmp_path / "cfg" / "camera.json"),
        "CCTV_DASH_CAMERA_AUDIT_FILE": str(tmp_path / "cfg" / "camera_audit.jsonl"),
        "CCTV_DASH_CAMERA_RETURN_SECONDS": str(return_seconds),
        "CCTV_DASH_CAMERA_HOME_PRESET": "Home",
    }
    settings = load_settings(env)
    server = FakeOnvifServer()
    clock = FakeClock()
    sleeps: list[float] = []
    return settings, server, clock, sleeps


def _login(app: Any, password: str) -> TestClient:
    tc = TestClient(app)
    resp = tc.post("/api/login", json={"password": password})
    assert resp.status_code == 204
    return tc


def _build_app_with_fake_camera(
    settings: Settings,
    server: FakeOnvifServer,
    clock: FakeClock,
    sleeps: list[float],
) -> tuple[Any, CameraManager]:
    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock.advance(seconds)

    app = create_app(settings)
    client = OnvifCameraClient(
        base_url=settings.camera_onvif_url,
        username=settings.camera_user,
        password=settings.camera_password,
        transport=server.transport,
    )
    manager = CameraManager(
        settings,
        client=client,
        clock=clock.now,
        sleep_fn=fake_sleep,
        settle_seconds=2.0,
    )
    app.state.camera_manager = manager
    return app, manager


# ---------------------------------------------------------------------------
# Config & WS-Security Digest
# ---------------------------------------------------------------------------


def test_config_loads_camera_env_and_direct_overrides(fixture_env: dict[str, Any], tmp_path: Path) -> None:
    cam_env = tmp_path / "camera.env"
    cam_env.write_text(
        "CCTV_DASH_CAMERA_USER=file_user\nCCTV_DASH_CAMERA_PASSWORD=file_pass\n",
        encoding="utf-8",
    )
    s_from_file = load_settings(
        {
            **fixture_env["env"],
            "CCTV_DASH_CAMERA_ENV_FILE": str(cam_env),
            "CCTV_DASH_CAMERA_RETURN_SECONDS": "0",
        }
    )
    assert s_from_file.allow_camera_control is False
    assert s_from_file.camera_user == "file_user"
    assert s_from_file.camera_password == "file_pass"
    assert s_from_file.camera_return_seconds == 1  # clamped >= 1

    s_override = load_settings(
        {
            **fixture_env["env"],
            "CCTV_DASH_CAMERA_ENV_FILE": str(cam_env),
            "CCTV_DASH_CAMERA_USER": "env_user",
            "CCTV_DASH_CAMERA_PASSWORD": "env_pass",
        }
    )
    assert s_override.camera_user == "env_user"
    assert s_override.camera_password == "env_pass"


def test_wsse_password_digest_header(fixture_env: dict[str, Any], tmp_path: Path) -> None:
    settings, server, _clock, _sleeps = _make_camera_env(fixture_env, tmp_path)
    client = OnvifCameraClient(
        settings.camera_onvif_url,
        settings.camera_user,
        settings.camera_password,
        transport=server.transport,
    )
    asyncio.run(client.ptz_stop("PROFILE_000"))
    assert len(server.calls) == 1
    _url, action, body = server.calls[0]
    assert action == "Stop"
    assert TEST_SECRET_PASSWORD not in body

    root = ET.fromstring(body)
    pw_el = next(el for el in root.iter() if _local(el.tag) == "Password")
    nonce_el = next(el for el in root.iter() if _local(el.tag) == "Nonce")
    created_el = next(el for el in root.iter() if _local(el.tag) == "Created")
    expected_digest = base64.b64encode(
        hashlib.sha1(
            base64.b64decode(nonce_el.text)
            + created_el.text.encode("utf-8")
            + TEST_SECRET_PASSWORD.encode("utf-8")
        ).digest()
    ).decode("ascii")
    assert pw_el.text == expected_digest


# ---------------------------------------------------------------------------
# Auth, Flag Off, CSRF
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "json_body"),
    [
        ("GET", "/api/camera/info", None),
        ("GET", "/api/camera/audit", None),
        ("POST", "/api/camera/ptz/move", {"direction": "left"}),
        ("POST", "/api/camera/ptz/stop", {}),
        ("POST", "/api/camera/ptz/preset/goto", {"name": "Home"}),
        ("POST", "/api/camera/ptz/preset/save", {"name": "Gate"}),
        ("POST", "/api/camera/settings/encoder", {"stream": "main", "fps": 15}),
        ("POST", "/api/camera/settings/imaging", {"brightness": 55}),
    ],
)
def test_camera_routes_require_auth(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    method: str,
    path: str,
    json_body: dict[str, Any] | None,
) -> None:
    settings, server, clock, sleeps = _make_camera_env(fixture_env, tmp_path)
    app, _mgr = _build_app_with_fake_camera(settings, server, clock, sleeps)
    tc = TestClient(app)
    resp = tc.request(method, path, json=json_body, headers=CSRF_HEADER)
    assert resp.status_code == 401
    assert server.calls == []


@pytest.mark.parametrize(
    ("path", "json_body"),
    [
        ("/api/camera/ptz/move", {"direction": "left"}),
        ("/api/camera/ptz/stop", {}),
        ("/api/camera/ptz/preset/goto", {"name": "Home"}),
        ("/api/camera/ptz/preset/save", {"name": "Gate"}),
        ("/api/camera/settings/encoder", {"stream": "main", "fps": 15}),
        ("/api/camera/settings/imaging", {"brightness": 55}),
    ],
)
def test_camera_writes_disabled_when_flag_off(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    path: str,
    json_body: dict[str, Any],
) -> None:
    settings, server, clock, sleeps = _make_camera_env(
        fixture_env, tmp_path, allow_control=False
    )
    app, _mgr = _build_app_with_fake_camera(settings, server, clock, sleeps)
    tc = _login(app, fixture_env["password"])
    resp = tc.post(path, json=json_body, headers=CSRF_HEADER)
    assert resp.status_code == 403
    assert resp.json() == {"detail": "camera control disabled"}
    assert server.calls == []


def test_camera_writes_require_csrf_and_same_origin(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    settings, server, clock, sleeps = _make_camera_env(fixture_env, tmp_path)
    app, _mgr = _build_app_with_fake_camera(settings, server, clock, sleeps)
    tc = _login(app, fixture_env["password"])

    # Missing CSRF header
    resp = tc.post("/api/camera/ptz/stop", json={})
    assert resp.status_code == 403
    assert server.calls == []

    # Cross-origin Origin header
    resp = tc.post(
        "/api/camera/ptz/stop",
        json={},
        headers={**CSRF_HEADER, "Origin": "https://evil.example"},
    )
    assert resp.status_code == 403
    assert server.calls == []

    # Cross-origin Referer header
    resp = tc.post(
        "/api/camera/ptz/stop",
        json={},
        headers={**CSRF_HEADER, "Referer": "https://evil.example/camera"},
    )
    assert resp.status_code == 403
    assert server.calls == []


# ---------------------------------------------------------------------------
# GET /api/camera/info (reachable, 2 s cache, unreachable degrade)
# ---------------------------------------------------------------------------


def test_camera_info_reachable_and_cached(fixture_env: dict[str, Any], tmp_path: Path) -> None:
    settings, server, clock, sleeps = _make_camera_env(fixture_env, tmp_path)
    app, _mgr = _build_app_with_fake_camera(settings, server, clock, sleeps)
    tc = _login(app, fixture_env["password"])

    r1 = tc.get("/api/camera/info")
    assert r1.status_code == 200
    data = r1.json()
    assert data["reachable"] is True
    assert data["writes_enabled"] is True
    assert data["device"]["profile"] == "PROFILE_000"
    assert data["ptz"]["node"] == "NODE_000"
    assert data["ptz"]["configuration"] == "PTZ_000"
    assert data["ptz"]["presets"] == [{"token": "PRESET_1", "name": "Home"}]
    assert len(data["profiles"]) == 2
    assert data["profiles"][0]["encoder"]["bitrate_kbps"] == 4096
    assert data["encoder_options"]["fps"] == [1, 30]
    assert data["imaging"]["white_balance"] == "AUTO"
    assert data["guard"]["active"] is False
    assert data["bitrate_state"] == {"desired": 4096}
    assert TEST_SECRET_PASSWORD not in r1.text

    calls_after_first = len(server.calls)
    clock.advance(1.5)
    r2 = tc.get("/api/camera/info")
    assert r2.status_code == 200
    assert len(server.calls) == calls_after_first  # served from 2 s cache

    clock.advance(1.0)
    r3 = tc.get("/api/camera/info")
    assert r3.status_code == 200
    assert len(server.calls) > calls_after_first  # cache expired


def test_camera_info_unreachable_degrades_gracefully(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    settings, server, clock, sleeps = _make_camera_env(
        fixture_env, tmp_path, allow_control=False
    )
    server.unreachable = True
    app, _mgr = _build_app_with_fake_camera(settings, server, clock, sleeps)
    tc = _login(app, fixture_env["password"])

    resp = tc.get("/api/camera/info")
    assert resp.status_code == 200
    data = resp.json()
    assert data["reachable"] is False
    assert data["error"]
    assert data["writes_enabled"] is False
    assert data["profiles"] == []
    assert data["device"] is None
    assert TEST_SECRET_PASSWORD not in resp.text


# ---------------------------------------------------------------------------
# PTZ move, Stop in finally, rate limit, guard, auto-return
# ---------------------------------------------------------------------------


def test_ptz_move_validation_and_rate_limit(fixture_env: dict[str, Any], tmp_path: Path) -> None:
    settings, server, clock, sleeps = _make_camera_env(fixture_env, tmp_path)
    app, _mgr = _build_app_with_fake_camera(settings, server, clock, sleeps)
    tc = _login(app, fixture_env["password"])

    # Invalid direction
    assert (
        tc.post("/api/camera/ptz/move", json={"direction": "spin"}, headers=CSRF_HEADER).status_code
        == 400
    )
    # Invalid speed
    assert (
        tc.post(
            "/api/camera/ptz/move",
            json={"direction": "left", "speed": 2.0},
            headers=CSRF_HEADER,
        ).status_code
        == 400
    )
    # Invalid duration (bool rejected, out of range rejected)
    assert (
        tc.post(
            "/api/camera/ptz/move",
            json={"direction": "left", "duration_ms": True},
            headers=CSRF_HEADER,
        ).status_code
        == 400
    )
    assert (
        tc.post(
            "/api/camera/ptz/move",
            json={"direction": "left", "duration_ms": 50},
            headers=CSRF_HEADER,
        ).status_code
        == 400
    )
    assert server.calls == []

    # Rate limit: 30 total PTZ requests allowed per 60 s (4 validation calls above already counted), 31st -> 429
    for _ in range(26):
        r = tc.post("/api/camera/ptz/stop", json={}, headers=CSRF_HEADER)
        assert r.status_code == 200
    r31 = tc.post("/api/camera/ptz/stop", json={}, headers=CSRF_HEADER)
    assert r31.status_code == 429
    assert r31.json() == {"detail": "too many PTZ requests"}


def test_ptz_move_writes_guard_and_stops_even_on_error(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    settings, server, clock, sleeps = _make_camera_env(fixture_env, tmp_path)
    server.fail_on_action["ContinuousMove"] = CameraUnreachableError("camera unreachable")
    app, mgr = _build_app_with_fake_camera(settings, server, clock, sleeps)

    # Keep the background auto-return sleep pending while we inspect the active guard file.
    async def pending_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if seconds >= settings.camera_return_seconds:
            await asyncio.sleep(60)
        else:
            clock.advance(seconds)

    mgr._sleep_fn = pending_sleep

    with TestClient(app) as tc:
        assert tc.post("/api/login", json={"password": fixture_env["password"]}).status_code == 204
        resp = tc.post(
            "/api/camera/ptz/move",
            json={"direction": "right", "speed": 0.6, "duration_ms": 500},
            headers=CSRF_HEADER,
        )
        assert resp.status_code == 502
        assert resp.json() == {"detail": "camera unreachable"}
        guard = json.loads(settings.camera_guard_file.read_text(encoding="utf-8"))
        assert guard["active"] is True
        assert guard["reason"] == "ptz"

    actions = [a for _u, a, _b in server.calls]
    assert actions[0] == "ContinuousMove"
    assert "Stop" in actions  # Stop always called in finally


def test_auto_return_to_home_and_missing_home_preset(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    async def _run() -> None:
        settings, server, clock, sleeps = _make_camera_env(
            fixture_env, tmp_path, return_seconds=25
        )

        async def fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)
            clock.advance(seconds)

        client = OnvifCameraClient(
            settings.camera_onvif_url,
            settings.camera_user,
            settings.camera_password,
            transport=server.transport,
        )
        manager = CameraManager(
            settings,
            client=client,
            clock=clock.now,
            sleep_fn=fake_sleep,
            settle_seconds=2.0,
        )

        # Case 1: Home preset exists -> GotoPreset Home -> settle -> guard cleared + audit ok
        guard = manager.write_guard_active()
        assert guard["active"] is True
        manager.schedule_auto_return("PROFILE_000", guard["return_at"])
        await asyncio.wait_for(manager._return_task, timeout=2.0)

        actions = [a for _u, a, _b in server.calls]
        assert "GetPresets" in actions
        assert "GotoPreset" in actions
        guard_after = json.loads(settings.camera_guard_file.read_text(encoding="utf-8"))
        assert guard_after["active"] is False
        audit = manager.read_audit(10)
        assert audit[0]["action"] == "auto_return"
        assert audit[0]["result"] == "ok"
        assert audit[0]["note"] is None

        # Case 2: Home preset missing -> clear guard + audit note home_preset_missing
        server.presets = []
        guard2 = manager.write_guard_active()
        manager.schedule_auto_return("PROFILE_000", guard2["return_at"])
        await asyncio.wait_for(manager._return_task, timeout=2.0)

        guard_after2 = json.loads(settings.camera_guard_file.read_text(encoding="utf-8"))
        assert guard_after2["active"] is False
        audit2 = manager.read_audit(10)
        assert audit2[0]["action"] == "auto_return"
        assert audit2[0]["result"] == "ok"
        assert audit2[0]["note"] == "home_preset_missing"

        await manager.shutdown()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Presets
# ---------------------------------------------------------------------------


def test_preset_save_goto_and_404(fixture_env: dict[str, Any], tmp_path: Path) -> None:
    settings, server, clock, sleeps = _make_camera_env(fixture_env, tmp_path)
    app, _mgr = _build_app_with_fake_camera(settings, server, clock, sleeps)

    with TestClient(app) as tc:
        assert tc.post("/api/login", json={"password": fixture_env["password"]}).status_code == 204

        # Validation 400
        assert (
            tc.post(
                "/api/camera/ptz/preset/save",
                json={"name": "bad/name!"},
                headers=CSRF_HEADER,
            ).status_code
            == 400
        )

        # Save new preset
        r_save = tc.post(
            "/api/camera/ptz/preset/save",
            json={"name": "Garage Gate"},
            headers=CSRF_HEADER,
        )
        assert r_save.status_code == 200
        saved = r_save.json()
        assert saved["ok"] is True
        assert saved["name"] == "Garage Gate"

        # Save same name reuses token
        r_save2 = tc.post(
            "/api/camera/ptz/preset/save",
            json={"name": "Garage Gate"},
            headers=CSRF_HEADER,
        )
        assert r_save2.status_code == 200
        assert r_save2.json()["token"] == saved["token"]

        # Unknown preset -> 404
        r_404 = tc.post(
            "/api/camera/ptz/preset/goto",
            json={"name": "Nonexistent"},
            headers=CSRF_HEADER,
        )
        assert r_404.status_code == 404
        assert r_404.json() == {"detail": "preset not found"}

        # Goto non-Home sets guard
        r_goto = tc.post(
            "/api/camera/ptz/preset/goto",
            json={"token": saved["token"]},
            headers=CSRF_HEADER,
        )
        assert r_goto.status_code == 200
        assert r_goto.json()["guard"]["active"] is True

        # Goto Home clears guard after settle delay
        r_home = tc.post(
            "/api/camera/ptz/preset/goto",
            json={"name": "Home"},
            headers=CSRF_HEADER,
        )
        assert r_home.status_code == 200


# ---------------------------------------------------------------------------
# Encoder settings & camera.json
# ---------------------------------------------------------------------------


def test_encoder_validation_and_camera_json_update(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    settings, server, clock, sleeps = _make_camera_env(fixture_env, tmp_path)
    app, _mgr = _build_app_with_fake_camera(settings, server, clock, sleeps)
    tc = _login(app, fixture_env["password"])

    # Reject resolution (read-only in 2B)
    r_res = tc.post(
        "/api/camera/settings/encoder",
        json={"stream": "main", "resolution": "1920x1080"},
        headers=CSRF_HEADER,
    )
    assert r_res.status_code == 400

    # Reject bools/floats/out-of-range/empty
    assert (
        tc.post(
            "/api/camera/settings/encoder",
            json={"stream": "main"},
            headers=CSRF_HEADER,
        ).status_code
        == 400
    )
    assert (
        tc.post(
            "/api/camera/settings/encoder",
            json={"stream": "main", "bitrate_kbps": 100},
            headers=CSRF_HEADER,
        ).status_code
        == 400
    )
    assert (
        tc.post(
            "/api/camera/settings/encoder",
            json={"stream": "main", "fps": 15.5},
            headers=CSRF_HEADER,
        ).status_code
        == 400
    )
    assert (
        tc.post(
            "/api/camera/settings/encoder",
            json={"stream": "main", "quality": True},
            headers=CSRF_HEADER,
        ).status_code
        == 400
    )

    # Readback mismatch -> 502 and camera.json NOT created
    server.ignore_encoder_field = "bitrate_kbps"
    r_fail = tc.post(
        "/api/camera/settings/encoder",
        json={"stream": "main", "bitrate_kbps": 3072},
        headers=CSRF_HEADER,
    )
    assert r_fail.status_code == 502
    assert r_fail.json()["detail"] == "camera rejected settings"
    assert not settings.camera_state_file.exists()

    # Valid update -> strips Multicast/SessionTimeout/UseCount, updates camera.json (0600 in 0700 dir)
    server.ignore_encoder_field = None
    r_ok = tc.post(
        "/api/camera/settings/encoder",
        json={"stream": "main", "bitrate_kbps": 3072, "fps": 20},
        headers=CSRF_HEADER,
    )
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["ok"] is True
    assert body["stream"] == "main"
    assert body["readback"]["bitrate_kbps"] == 3072
    assert body["readback"]["fps"] == 20
    assert "gov_length" in body["note"]

    set_call = next(b for _u, a, b in server.calls if a == "SetVideoEncoderConfiguration")
    assert "Multicast" not in set_call
    assert "SessionTimeout" not in set_call
    assert "UseCount" not in set_call

    state = json.loads(settings.camera_state_file.read_text(encoding="utf-8"))
    assert state["version"] == 1
    assert state["values"]["CAMERA_BITRATE_LIMIT"] == 3072
    assert stat.S_IMODE(settings.camera_state_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(settings.camera_state_file.parent.stat().st_mode) == 0o700


# ---------------------------------------------------------------------------
# Imaging settings & merge preservation
# ---------------------------------------------------------------------------


def test_imaging_validation_and_xml_merge_preservation(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    settings, server, clock, sleeps = _make_camera_env(fixture_env, tmp_path)
    app, _mgr = _build_app_with_fake_camera(settings, server, clock, sleeps)
    tc = _login(app, fixture_env["password"])

    # Reject non-AUTO white_balance
    r_wb = tc.post(
        "/api/camera/settings/imaging",
        json={"white_balance": "MANUAL"},
        headers=CSRF_HEADER,
    )
    assert r_wb.status_code == 400

    # Reject unknown key
    assert (
        tc.post(
            "/api/camera/settings/imaging",
            json={"hue": 50},
            headers=CSRF_HEADER,
        ).status_code
        == 400
    )

    # Valid partial update preserves unrelated nodes like Focus/AutoFocusMode
    r_ok = tc.post(
        "/api/camera/settings/imaging",
        json={"brightness": 65, "ir_cut": "OFF", "max_exposure_time": 20000},
        headers=CSRF_HEADER,
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["ok"] is True
    assert r_ok.json()["readback"]["brightness"] == 65
    assert r_ok.json()["readback"]["ir_cut"] == "OFF"
    assert r_ok.json()["readback"]["exposure"]["max_exposure_time"] == 20000

    set_call = next(b for _u, a, b in server.calls if a == "SetImagingSettings")
    assert "AutoFocusMode" in set_call
    assert "Contrast" in set_call


# ---------------------------------------------------------------------------
# Audit ordering, limit clamp, and secret redaction
# ---------------------------------------------------------------------------


def test_audit_ordering_limit_clamp_and_no_password_leak(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    settings, server, clock, sleeps = _make_camera_env(fixture_env, tmp_path)
    app, mgr = _build_app_with_fake_camera(settings, server, clock, sleeps)
    tc = _login(app, fixture_env["password"])

    mgr.append_audit("test_1", {"seq": 1, "password": TEST_SECRET_PASSWORD}, note=TEST_SECRET_PASSWORD)
    mgr.append_audit("test_2", {"seq": 2})
    mgr.append_audit("test_3", {"seq": 3})

    r_all = tc.get("/api/camera/audit?limit=999")
    assert r_all.status_code == 200
    items = r_all.json()["items"]
    assert [it["action"] for it in items] == ["test_3", "test_2", "test_1"]
    assert TEST_SECRET_PASSWORD not in r_all.text
    assert TEST_SECRET_PASSWORD not in settings.camera_audit_file.read_text(encoding="utf-8")

    r_one = tc.get("/api/camera/audit?limit=1")
    assert r_one.status_code == 200
    assert len(r_one.json()["items"]) == 1
    assert r_one.json()["items"][0]["action"] == "test_3"
