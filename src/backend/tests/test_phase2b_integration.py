"""Phase 2B end-to-end integration tests & frontend static audit (T17).

Covers:
- Camera ONVIF end-to-end flows with mocked SOAP transport, injectable clock/sleep,
  and tmp_path guard/state/audit files (zero real camera/network/systemd calls).
- Gallery / People / Events / Strangers / Audit end-to-end flows on a temp SQLite DB
  built from schema.sql + migrations/phase2b.sql + seed.sql.
- Frontend Phase 2B static audit: asset serving, CSRF header enforcement on every
  mutating API call, 100% EN/ID key parity across all 5 locale pairs, zero external
  URLs / inline scripts / inline handlers, and node --check on all JS modules.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import sqlite3
import stat
import struct
import subprocess
import xml.etree.ElementTree as ET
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

REPO_ROOT = Path(__file__).resolve().parents[3]
REAL_FRONTEND_DIR = REPO_ROOT / "src" / "frontend"
FIXTURES_DIR = REPO_ROOT / "docs" / "reference" / "fixtures"
MIGRATION_SQL_PATH = REPO_ROOT / "docs" / "reference" / "migrations" / "phase2b.sql"

CSRF_HEADER = {"X-CCTV-CSRF": "1"}
TEST_CAMERA_SECRET = "phase2b-integration-onvif-secret-777"


def _make_unit_vec(index: int, dim: int = 512) -> bytes:
    """Create a deterministic normalized float32 embedding blob (synthetic)."""
    vec = [0.0] * dim
    vec[index % dim] = 1.0
    return struct.pack(f"<{dim}f", *vec)


def _assert_no_forbidden_keys(obj: Any, path: str = "$") -> None:
    """Recursively ensure no embedding blobs or camera secrets appear in JSON payloads."""
    forbidden = {
        "embedding",
        "embeddings",
        "camera_password",
        "password_hash",
        "session_secret",
    }
    if isinstance(obj, dict):
        for k, v in obj.items():
            assert str(k).lower() not in forbidden, f"Forbidden key {k!r} at {path}.{k}"
            _assert_no_forbidden_keys(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _assert_no_forbidden_keys(item, f"{path}[{idx}]")


def _parse_locale_keys(path: Path) -> set[str]:
    """Extract all top-level string keys from a flat ES module locale dictionary."""
    text = path.read_text(encoding="utf-8")
    return set(re.findall(r'^\s*"([^"]+)"\s*:', text, flags=re.MULTILINE))


def _login(app: Any, password: str) -> TestClient:
    tc = TestClient(app)
    resp = tc.post("/api/login", json={"password": password})
    assert resp.status_code == 204
    return tc


class _FakeClock:
    def __init__(self, start: float = 1_798_720_000.0) -> None:
        self.t = start

    def now(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class _FakeOnvifServer:
    """Minimal stateful ONVIF SOAP 1.2 responder for integration testing."""

    def __init__(self) -> None:
        self.actions: list[str] = []
        self.last_imaging_xml: str = ""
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
            "focus_mode": "AUTO",
        }
        self.unreachable = False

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
            "<tt:Exposure>"
            f"<tt:Mode>{im['exposure_mode']}</tt:Mode>"
            f"<tt:MinExposureTime>{im['min_exposure_time']}</tt:MinExposureTime>"
            f"<tt:MaxExposureTime>{im['max_exposure_time']}</tt:MaxExposureTime>"
            f"<tt:MinGain>{im['min_gain']}</tt:MinGain>"
            f"<tt:MaxGain>{im['max_gain']}</tt:MaxGain>"
            "</tt:Exposure>"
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
        self.actions.append(action)

        if self.unreachable:
            raise CameraUnreachableError("camera unreachable")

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
                if tag == "BitrateLimit":
                    cur["bitrate_kbps"] = int(el.text.strip())
                elif tag == "FrameRateLimit":
                    cur["fps"] = int(el.text.strip())
                elif tag == "GovLength":
                    cur["gov_length"] = int(el.text.strip())
                elif tag == "Quality":
                    cur["quality"] = int(float(el.text.strip()))
            return 200, self._wrap("<trt:SetVideoEncoderConfigurationResponse/>")

        if action == "GetVideoEncoderConfigurationOptions":
            return 200, self._wrap(
                "<trt:GetVideoEncoderConfigurationOptionsResponse><trt:Options>"
                "<tt:QualityRange><tt:Min>0</tt:Min><tt:Max>100</tt:Max></tt:QualityRange>"
                "<tt:H264>"
                "<tt:ResolutionsAvailable><tt:Width>2304</tt:Width><tt:Height>1296</tt:Height></tt:ResolutionsAvailable>"
                "<tt:ResolutionsAvailable><tt:Width>640</tt:Width><tt:Height>360</tt:Height></tt:ResolutionsAvailable>"
                "<tt:GovLengthRange><tt:Min>10</tt:Min><tt:Max>100</tt:Max></tt:GovLengthRange>"
                "<tt:FrameRateRange><tt:Min>1</tt:Min><tt:Max>30</tt:Max></tt:FrameRateRange>"
                "<tt:H264ProfilesSupported>Baseline</tt:H264ProfilesSupported>"
                "</tt:H264></trt:Options></trt:GetVideoEncoderConfigurationOptionsResponse>"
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
                tok = existing_tok
            else:
                tok = f"PRESET_{self._preset_seq}"
                self._preset_seq += 1
                self.presets.append({"token": tok, "name": name})
            return 200, self._wrap(
                f"<tptz:SetPresetResponse><tptz:PresetToken>{tok}</tptz:PresetToken></tptz:SetPresetResponse>"
            )

        if action in ("ContinuousMove", "Stop", "GotoPreset"):
            return 200, self._wrap(f"<tptz:{action}Response/>")

        if action == "GetImagingSettings":
            return 200, self._wrap(
                f"<timg:GetImagingSettingsResponse>{self._imaging_xml()}</timg:GetImagingSettingsResponse>"
            )

        if action == "SetImagingSettings":
            self.last_imaging_xml = body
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


def _build_camera_app(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    *,
    allow_control: bool = True,
    gate_auto_return: asyncio.Event | None = None,
) -> tuple[Any, CameraManager, _FakeOnvifServer, _FakeClock, Settings]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    cam_env = tmp_path / "camera.env"
    cam_env.write_text(
        f"CCTV_DASH_CAMERA_USER=camadmin\nCCTV_DASH_CAMERA_PASSWORD={TEST_CAMERA_SECRET}\n",
        encoding="utf-8",
    )
    env = {
        **fixture_env["env"],
        "CCTV_DASH_ALLOW_CAMERA_CONTROL": "1" if allow_control else "0",
        "CCTV_DASH_CAMERA_ENV_FILE": str(cam_env),
        "CCTV_DASH_CAMERA_ONVIF_URL": "http://127.0.0.1:19997/onvif/",
        "CCTV_DASH_CAMERA_GUARD_FILE": str(tmp_path / "cam_state" / "camera_guard.json"),
        "CCTV_DASH_CAMERA_STATE_FILE": str(tmp_path / "cam_cfg" / "camera.json"),
        "CCTV_DASH_CAMERA_AUDIT_FILE": str(tmp_path / "cam_cfg" / "camera_audit.jsonl"),
        "CCTV_DASH_CAMERA_RETURN_SECONDS": "25",
        "CCTV_DASH_CAMERA_HOME_PRESET": "Home",
    }
    settings = load_settings(env)
    server = _FakeOnvifServer()
    clock = _FakeClock()

    async def fake_sleep(seconds: float) -> None:
        if gate_auto_return is not None and seconds >= 10.0:
            await gate_auto_return.wait()
        clock.advance(seconds)

    app = create_app(settings)
    onvif = OnvifCameraClient(
        base_url=settings.camera_onvif_url,
        username=settings.camera_user,
        password=settings.camera_password,
        transport=server.transport,
    )
    manager = CameraManager(
        settings,
        client=onvif,
        clock=clock.now,
        sleep_fn=fake_sleep,
        settle_seconds=2.0,
    )
    app.state.camera_manager = manager
    return app, manager, server, clock, settings


def _build_gallery_app(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    *,
    allow_writes: bool = True,
) -> tuple[Any, Path, Path]:
    """Build an isolated app with schema.sql + migrations/phase2b.sql + seed.sql."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "gallery_p2b.sqlite"
    audit_path = tmp_path / "dash_cfg" / "dashboard_audit.jsonl"

    conn = sqlite3.connect(db_path)
    try:
        conn.executescript((FIXTURES_DIR / "schema.sql").read_text(encoding="utf-8"))
        conn.executescript(MIGRATION_SQL_PATH.read_text(encoding="utf-8"))
        seed_sql = (FIXTURES_DIR / "seed.sql").read_text(encoding="utf-8")
        seed_sql = seed_sql.replace("/data/captures", str(fixture_env["captures_dir"]))
        conn.executescript(seed_sql)
        # Replace zeroblob embeddings on events/faces with distinct synthetic unit vectors
        # so cosine deduplication rules behave deterministically.
        conn.execute("UPDATE faces SET embedding = ? WHERE id = 1", (_make_unit_vec(0),))
        conn.execute("UPDATE faces SET embedding = ? WHERE id = 2", (_make_unit_vec(1),))
        conn.execute("UPDATE faces SET embedding = ? WHERE id = 3", (_make_unit_vec(2),))
        conn.execute("UPDATE events SET embedding = ? WHERE id = 1", (_make_unit_vec(10),))
        conn.execute("UPDATE events SET embedding = ? WHERE id = 2", (_make_unit_vec(11),))
        conn.execute("UPDATE events SET embedding = ? WHERE id = 3", (_make_unit_vec(12),))
        conn.execute("UPDATE events SET embedding = ? WHERE id = 4", (_make_unit_vec(13),))
        # Isolate stranger 1 to event 2 so confirming events 3/4 earlier in the lifecycle test
        # does not reconcile stranger 1 before step 6 tests promoting stranger 1 directly.
        conn.execute("UPDATE events SET stranger_id = NULL WHERE id IN (3, 4)")
        conn.execute("UPDATE strangers SET embedding = ? WHERE id = 1", (_make_unit_vec(11),))
        conn.commit()
    finally:
        conn.close()

    env = {
        **fixture_env["env"],
        "CCTV_DASH_DB": str(db_path),
        "CCTV_DASH_ALLOW_PEOPLE_WRITES": "1" if allow_writes else "0",
        "CCTV_DASH_DASHBOARD_AUDIT_FILE": str(audit_path),
    }
    app = create_app(load_settings(env))
    return app, db_path, audit_path


# ---------------------------------------------------------------------------
# Camera End-to-End Integration Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "body"),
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
def test_camera_auth_wall_401(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    method: str,
    path: str,
    body: dict[str, Any] | None,
) -> None:
    app, _mgr, server, _clock, _settings = _build_camera_app(fixture_env, tmp_path)
    tc = TestClient(app)
    resp = tc.request(method, path, json=body, headers=CSRF_HEADER)
    assert resp.status_code == 401
    assert server.actions == []


def test_camera_flag_off_and_csrf_guards(fixture_env: dict[str, Any], tmp_path: Path) -> None:
    # Default flag OFF
    app_off, _mgr, server_off, _clock, _settings = _build_camera_app(
        fixture_env, tmp_path / "off", allow_control=False
    )
    tc_off = _login(app_off, fixture_env["password"])
    info = tc_off.get("/api/camera/info")
    assert info.status_code == 200
    assert info.json()["writes_enabled"] is False
    assert TEST_CAMERA_SECRET not in info.text

    for path, body in (
        ("/api/camera/ptz/move", {"direction": "left"}),
        ("/api/camera/ptz/stop", {}),
        ("/api/camera/ptz/preset/goto", {"name": "Home"}),
        ("/api/camera/ptz/preset/save", {"name": "Gate"}),
        ("/api/camera/settings/encoder", {"stream": "main", "bitrate_kbps": 2048}),
        ("/api/camera/settings/imaging", {"brightness": 60}),
    ):
        r = tc_off.post(path, json=body, headers=CSRF_HEADER)
        assert r.status_code == 403, f"Expected 403 on {path}, got {r.status_code}"

    # Flag ON but missing CSRF / cross-origin Origin
    app_on, _mgr2, server_on, _clock2, _settings2 = _build_camera_app(
        fixture_env, tmp_path / "on", allow_control=True
    )
    tc_on = _login(app_on, fixture_env["password"])

    r_no_csrf = tc_on.post("/api/camera/ptz/stop", json={})
    assert r_no_csrf.status_code == 403

    r_cross_origin = tc_on.post(
        "/api/camera/ptz/stop",
        json={},
        headers={**CSRF_HEADER, "Origin": "https://evil.example"},
    )
    assert r_cross_origin.status_code == 403
    assert "Stop" not in server_on.actions
    assert "ContinuousMove" not in server_on.actions
    assert "SetVideoEncoderConfiguration" not in server_on.actions
    assert "SetImagingSettings" not in server_on.actions


def test_camera_full_ptz_guard_autoreturn_encoder_imaging_audit_lifecycle(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    gate = asyncio.Event()
    app, manager, server, clock, settings = _build_camera_app(
        fixture_env, tmp_path, allow_control=True, gate_auto_return=gate
    )
    tc = _login(app, fixture_env["password"])

    # 1. PTZ move -> guard active + ContinuousMove + Stop
    move_resp = tc.post(
        "/api/camera/ptz/move",
        json={"direction": "right", "speed": 0.5, "duration_ms": 400},
        headers=CSRF_HEADER,
    )
    assert move_resp.status_code == 200
    move_data = move_resp.json()
    assert move_data["ok"] is True
    assert move_data["guard"]["active"] is True
    assert settings.camera_guard_file.is_file()
    guard_disk = json.loads(settings.camera_guard_file.read_text(encoding="utf-8"))
    assert guard_disk["active"] is True
    assert "ContinuousMove" in server.actions
    assert "Stop" in server.actions

    # 2. Simulate auto-return to Home clearing guard and appending audit
    async def fast_sleep(seconds: float) -> None:
        clock.advance(seconds)

    manager._sleep_fn = fast_sleep
    manager._return_at = clock.now()
    asyncio.run(manager._auto_return_worker("PROFILE_000"))
    guard_after = json.loads(settings.camera_guard_file.read_text(encoding="utf-8"))
    assert guard_after["active"] is False
    assert "GotoPreset" in server.actions

    # 3. Preset save & goto
    save_resp = tc.post(
        "/api/camera/ptz/preset/save",
        json={"name": "Driveway"},
        headers=CSRF_HEADER,
    )
    assert save_resp.status_code == 200
    saved_token = save_resp.json()["token"]
    assert saved_token

    goto_resp = tc.post(
        "/api/camera/ptz/preset/goto",
        json={"token": saved_token},
        headers=CSRF_HEADER,
    )
    assert goto_resp.status_code == 200
    assert goto_resp.json()["name"] == "Driveway"

    # 4. Encoder main bitrate update writes camera.json (0600 in 0700 dir)
    enc_resp = tc.post(
        "/api/camera/settings/encoder",
        json={"stream": "main", "bitrate_kbps": 3072, "fps": 20},
        headers=CSRF_HEADER,
    )
    assert enc_resp.status_code == 200
    assert enc_resp.json()["readback"]["bitrate_kbps"] == 3072
    assert settings.camera_state_file.is_file()
    state_mode = stat.S_IMODE(settings.camera_state_file.stat().st_mode)
    dir_mode = stat.S_IMODE(settings.camera_state_file.parent.stat().st_mode)
    assert state_mode == 0o600
    assert dir_mode == 0o700
    cam_state = json.loads(settings.camera_state_file.read_text(encoding="utf-8"))
    assert cam_state["values"]["CAMERA_BITRATE_LIMIT"] == 3072

    # 5. Imaging update merges XML (preserves untouched Focus node)
    img_resp = tc.post(
        "/api/camera/settings/imaging",
        json={"brightness": 65},
        headers=CSRF_HEADER,
    )
    assert img_resp.status_code == 200
    assert img_resp.json()["readback"]["brightness"] == 65
    assert "AutoFocusMode" in server.last_imaging_xml
    assert "Contrast" in server.last_imaging_xml

    # 6. Audit newest first + zero password leakage anywhere
    audit_resp = tc.get("/api/camera/audit?limit=50")
    assert audit_resp.status_code == 200
    items = audit_resp.json()["items"]
    actions_seen = [item["action"] for item in items]
    assert actions_seen[0] == "imaging_update"
    assert actions_seen[1] == "encoder_update"
    assert "auto_return" in actions_seen
    assert "preset_save" in actions_seen
    assert "preset_goto" in actions_seen
    assert "ptz_move" in actions_seen
    assert TEST_CAMERA_SECRET not in audit_resp.text
    raw_audit_text = settings.camera_audit_file.read_text(encoding="utf-8")
    assert TEST_CAMERA_SECRET not in raw_audit_text
    _assert_no_forbidden_keys(audit_resp.json())


# ---------------------------------------------------------------------------
# Gallery / People / Events / Strangers End-to-End Integration Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/api/persons", {"name": "Charlie", "category": "teman"}),
        ("PATCH", "/api/persons/1", {"name": "Alicia"}),
        ("DELETE", "/api/persons/1?confirm_name=Alice", None),
        ("DELETE", "/api/faces/1", None),
        ("POST", "/api/persons/1/faces", {"event_id": 2}),
        ("POST", "/api/events/2/confirm", {"person_id": 1}),
        ("POST", "/api/events/2/reject", {}),
        ("POST", "/api/events/2/ignore", {}),
        ("POST", "/api/strangers/1/promote", {"name": "Guest One", "category": "teman"}),
        ("GET", "/api/audit", None),
    ],
)
def test_gallery_ops_auth_wall_401(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    method: str,
    path: str,
    body: dict[str, Any] | None,
) -> None:
    app, _db, _audit = _build_gallery_app(fixture_env, tmp_path, allow_writes=True)
    tc = TestClient(app)
    resp = tc.request(method, path, json=body, headers=CSRF_HEADER)
    assert resp.status_code == 401


def test_gallery_ops_flag_off_and_csrf_guards(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    app_off, _db_off, _audit_off = _build_gallery_app(
        fixture_env, tmp_path / "off", allow_writes=False
    )
    tc_off = _login(app_off, fixture_env["password"])

    # GETs advertise writes_enabled: false
    assert tc_off.get("/api/persons").json()["writes_enabled"] is False
    assert tc_off.get("/api/persons/1").json()["writes_enabled"] is False
    assert tc_off.get("/api/events").json()["writes_enabled"] is False
    assert tc_off.get("/api/events/1").json()["writes_enabled"] is False
    assert tc_off.get("/api/strangers").json()["writes_enabled"] is False

    for method, path, body in (
        ("POST", "/api/persons", {"name": "Charlie", "category": "teman"}),
        ("PATCH", "/api/persons/1", {"name": "Alicia"}),
        ("DELETE", "/api/persons/1?confirm_name=Alice", None),
        ("DELETE", "/api/faces/1", None),
        ("POST", "/api/persons/1/faces", {"event_id": 2}),
        ("POST", "/api/events/2/confirm", {"person_id": 1}),
        ("POST", "/api/events/2/reject", {}),
        ("POST", "/api/events/2/ignore", {}),
        ("POST", "/api/strangers/1/promote", {"name": "Guest One", "category": "teman"}),
    ):
        r = tc_off.request(method, path, json=body, headers=CSRF_HEADER)
        assert r.status_code == 403, f"Expected 403 on {method} {path}, got {r.status_code}"

    # Flag ON but missing CSRF or cross-origin Origin
    app_on, _db_on, _audit_on = _build_gallery_app(
        fixture_env, tmp_path / "on", allow_writes=True
    )
    tc_on = _login(app_on, fixture_env["password"])
    assert (
        tc_on.post("/api/persons", json={"name": "Charlie", "category": "teman"}).status_code
        == 403
    )
    assert (
        tc_on.post(
            "/api/persons",
            json={"name": "Charlie", "category": "teman"},
            headers={**CSRF_HEADER, "Origin": "https://attacker.example"},
        ).status_code
        == 403
    )


def test_gallery_full_lifecycle_and_telegram_conflict(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    app, db_path, audit_path = _build_gallery_app(
        fixture_env, tmp_path, allow_writes=True
    )
    tc = _login(app, fixture_env["password"])

    # 1. Add person
    add_resp = tc.post(
        "/api/persons",
        json={"name": "Charlie", "category": "teman"},
        headers=CSRF_HEADER,
    )
    assert add_resp.status_code == 201
    charlie_id = add_resp.json()["id"]

    # 2. Edit Alice -> syncs denormalized events (event 1 match_name, event 3 suggest_name)
    edit_resp = tc.patch(
        "/api/persons/1",
        json={"name": "Alicia", "category": "keluarga"},
        headers=CSRF_HEADER,
    )
    assert edit_resp.status_code == 200
    assert edit_resp.json()["person"]["name"] == "Alicia"
    ev1_after_edit = tc.get("/api/events/1").json()
    ev3_after_edit = tc.get("/api/events/3").json()
    assert ev1_after_edit["match"]["name"] == "Alicia"
    assert ev3_after_edit["suggest"]["name"] == "Alicia"

    # 3. Confirm event 3 (suggestion Alicia) -> template added + event_actions + handled_by dashboard
    confirm_resp = tc.post(
        "/api/events/3/confirm",
        json={},
        headers=CSRF_HEADER,
    )
    assert confirm_resp.status_code == 200
    confirm_data = confirm_resp.json()
    assert confirm_data["ok"] is True
    assert confirm_data["already"] is False
    assert confirm_data["person_name"] == "Alicia"
    assert confirm_data["template"] == "added"
    created_face_id = confirm_data["face_id"]
    assert created_face_id is not None

    ev3_detail = tc.get("/api/events/3").json()
    assert ev3_detail["handled_by"] == "dashboard"
    assert ev3_detail["handled_action"] == "confirm"
    assert len(ev3_detail["actions"]) >= 1
    assert ev3_detail["actions"][0]["actor"] == "dashboard"

    # 4. Dashboard idempotent retry returns already: True without adding duplicate template
    retry_resp = tc.post("/api/events/3/confirm", json={}, headers=CSRF_HEADER)
    assert retry_resp.status_code == 200
    assert retry_resp.json()["already"] is True
    assert retry_resp.json()["handled_by"] == "dashboard"

    # 5. Simulate Telegram-handled event 4 -> 409 conflict -> force: True succeeds
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO event_actions "
            "(event_id, actor, action, person_id, person_name, category, face_id, detail, created_at) "
            "VALUES (?, 'telegram', 'confirm', ?, 'Bob', 'teman', NULL, 'tg', '2026-12-31 12:15:00')",
            (4, 2),
        )
        conn.commit()
    finally:
        conn.close()

    conflict_resp = tc.post(
        "/api/events/4/confirm",
        json={"person_id": charlie_id},
        headers=CSRF_HEADER,
    )
    assert conflict_resp.status_code == 409
    assert conflict_resp.json()["handled_by"] == "telegram"

    force_resp = tc.post(
        "/api/events/4/confirm",
        json={"person_id": charlie_id, "force": True},
        headers=CSRF_HEADER,
    )
    assert force_resp.status_code == 200
    assert force_resp.json()["person_id"] == charlie_id
    assert force_resp.json()["already"] is False

    # 6. Promote stranger 1 (linked to event 2)
    promote_resp = tc.post(
        "/api/strangers/1/promote",
        json={"name": "Diana", "category": "service"},
        headers=CSRF_HEADER,
    )
    assert promote_resp.status_code == 200
    assert promote_resp.json()["stranger_id"] == 1
    assert promote_resp.json()["person_name"] == "Diana"

    # 7. Delete single face template created in step 3
    del_face_resp = tc.delete(f"/api/faces/{created_face_id}", headers=CSRF_HEADER)
    assert del_face_resp.status_code == 200
    assert del_face_resp.json()["ok"] is True

    # 8. Delete person with confirm_name mismatch (400) then match (200, keeps match_name history)
    bad_del = tc.delete("/api/persons/1?confirm_name=WrongName", headers=CSRF_HEADER)
    assert bad_del.status_code == 400
    assert bad_del.json()["detail"] == "confirm_name mismatch"

    ok_del = tc.delete("/api/persons/1?confirm_name=alicia", headers=CSRF_HEADER)
    assert ok_del.status_code == 200
    assert ok_del.json()["deleted_faces"] >= 1

    ev1_after_del = tc.get("/api/events/1").json()
    assert ev1_after_del["match"]["name"] == "Alicia"  # history preserved

    # 9. Audit endpoint newest first + zero embedding keys anywhere
    audit_resp = tc.get("/api/audit?limit=50")
    assert audit_resp.status_code == 200
    assert audit_path.is_file()
    audit_actions = [entry["action"] for entry in audit_resp.json()["items"]]
    assert audit_actions[0] == "delete_person"
    assert "delete_template" in audit_actions
    assert "promote_stranger" in audit_actions
    assert "confirm" in audit_actions
    assert "edit_person" in audit_actions
    assert "add_person" in audit_actions

    for payload in (
        tc.get("/api/persons").json(),
        tc.get("/api/persons/2").json(),
        tc.get("/api/events").json(),
        ev1_after_del,
        ev3_detail,
        tc.get("/api/strangers?include_named=true").json(),
        audit_resp.json(),
    ):
        _assert_no_forbidden_keys(payload)


# ---------------------------------------------------------------------------
# Frontend Phase 2B Static Audit
# ---------------------------------------------------------------------------


def test_real_frontend_phase2b_assets_served(fixture_env: dict[str, Any]) -> None:
    """GET / serves index.html and every referenced asset + Phase 2B modules return 200."""
    env = {
        **fixture_env["env"],
        "CCTV_DASH_FRONTEND_DIR": str(REAL_FRONTEND_DIR),
    }
    tc = TestClient(create_app(load_settings(env)))

    index_resp = tc.get("/")
    assert index_resp.status_code == 200
    html = index_resp.text

    refs = set(re.findall(r"""(?:src|href)=["'](/(?:css|js|assets)/[^"']+)["']""", html))
    required = {
        "/css/camera.css",
        "/js/views/camera.js",
        "/js/locales/camera.en.js",
        "/js/locales/camera.id.js",
        "/js/locales/people.en.js",
        "/js/locales/people.id.js",
    }
    for path in sorted(refs | required):
        resp = tc.get(path)
        assert resp.status_code == 200, f"Expected 200 for {path}, got {resp.status_code}"


def test_frontend_phase2b_csrf_i18n_csp_and_syntax() -> None:
    """Verify CSRF on every mutating helper, 5-pair EN/ID parity, CSP safety, and node --check."""
    api_js = (REAL_FRONTEND_DIR / "js" / "api.js").read_text(encoding="utf-8")

    # Every mutating method literal must belong to login, logout, or a *WithCsrf helper
    assert '"X-CCTV-CSRF": "1"' in api_js
    for helper in ("postWithCsrf", "patchWithCsrf", "deleteWithCsrf"):
        m = re.search(rf"function\s+{helper}\s*\([^)]*\)\s*\{{(.*?)\n\}}", api_js, re.S)
        assert m, f"Missing helper {helper} in api.js"
        assert '"X-CCTV-CSRF": "1"' in m.group(1), f"{helper} must send X-CCTV-CSRF: 1"

    # Strip the 3 CSRF helper bodies and login/logout, verify zero raw mutating calls remain
    raw_method_hits = re.findall(
        r"""method\s*:\s*["'](POST|PUT|PATCH|DELETE)["']""",
        api_js,
        flags=re.IGNORECASE,
    )
    assert [m.upper() for m in raw_method_hits] == [
        "POST",
        "PATCH",
        "DELETE",
        "POST",
        "POST",
    ]
    assert '"/api/login"' in api_js
    assert '"/api/logout"' in api_js

    # Every mutating Phase 2B endpoint must use a CSRF helper
    for call_snippet in (
        'postWithCsrf("/api/persons"',
        "patchWithCsrf(`/api/persons/",
        "deleteWithCsrf(",
        "postWithCsrf(`/api/events/",
        "postWithCsrf(`/api/strangers/",
        'postWithCsrf("/api/settings/apply"',
        'postWithCsrf("/api/settings/rollback"',
        'postWithCsrf("/api/camera/ptz/move"',
        'postWithCsrf("/api/camera/ptz/stop"',
        'postWithCsrf("/api/camera/ptz/preset/goto"',
        'postWithCsrf("/api/camera/ptz/preset/save"',
        'postWithCsrf("/api/camera/settings/encoder"',
        'postWithCsrf("/api/camera/settings/imaging"',
    ):
        assert call_snippet in api_js, f"Missing CSRF-guarded call {call_snippet!r} in api.js"

    # 100% EN/ID key parity across ALL 5 locale pairs
    locales_dir = REAL_FRONTEND_DIR / "js" / "locales"
    for en_name, id_name in (
        ("en.js", "id.js"),
        ("config.en.js", "config.id.js"),
        ("overview.en.js", "overview.id.js"),
        ("camera.en.js", "camera.id.js"),
        ("people.en.js", "people.id.js"),
    ):
        en_keys = _parse_locale_keys(locales_dir / en_name)
        id_keys = _parse_locale_keys(locales_dir / id_name)
        assert en_keys, f"No keys parsed from {en_name}"
        assert en_keys == id_keys, (
            f"Locale mismatch in {en_name} vs {id_name}: "
            f"only_en={sorted(en_keys - id_keys)}, only_id={sorted(id_keys - en_keys)}"
        )

    # Zero external URLs (except SVG XML namespace), zero inline <script>, zero inline on*=
    allowed_ns = "http://www.w3.org/2000/svg"
    external_attr_re = re.compile(
        r"""(?:src|href)\s*=\s*["']\s*(?:https?:)?//|url\(\s*["']?\s*(?:https?:)?//""",
        re.IGNORECASE,
    )
    raw_http_re = re.compile(r"https?://[^\s\"')<>]+", re.IGNORECASE)
    inline_script_re = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>", re.IGNORECASE)
    inline_handler_re = re.compile(r"""\bon[a-z]+\s*=\s*["']""", re.IGNORECASE)

    for file_path in REAL_FRONTEND_DIR.rglob("*"):
        if not file_path.is_file() or file_path.suffix.lower() not in {
            ".html",
            ".css",
            ".js",
            ".svg",
        }:
            continue
        content = file_path.read_text(encoding="utf-8")
        rel = file_path.relative_to(REPO_ROOT)
        assert not external_attr_re.search(content), f"External src/href/url in {rel}"
        for match in raw_http_re.findall(content):
            assert match == allowed_ns, f"External URL {match!r} in {rel}"
        if file_path.suffix.lower() in {".html", ".svg"}:
            assert not inline_script_re.search(content), f"Inline <script> in {rel}"
            assert not inline_handler_re.search(content), f"Inline on*= in {rel}"

    # All JS modules under src/frontend/js pass node --check
    node = shutil.which("node")
    assert node, "node is required to syntax-check frontend ES modules"
    js_files = sorted((REAL_FRONTEND_DIR / "js").rglob("*.js"))
    assert len(js_files) >= 28
    for js_file in js_files:
        proc = subprocess.run(
            [node, "--check", str(js_file)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"node --check failed for {js_file}: {proc.stderr}"
