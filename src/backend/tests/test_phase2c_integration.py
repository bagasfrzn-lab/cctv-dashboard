"""Phase 2C end-to-end integration tests & frontend static audit (T20).

Covers:
- Camera 2C endpoints with mocked ONVIF SOAP transport, injectable clock/sleep,
  and tmp_path guard/state/roi/audit files (zero real camera/network/systemd calls):
  - Auth wall (401), flag OFF (403), missing CSRF / bad Origin (403) on all new
    write endpoints (/ptz/preset/delete, /guard/settings, /ptz/home, /roi).
  - Preset delete flow (Home forbidden 400, unknown 404, non-Home RemovePreset + audit).
  - Auto-return toggle & guard semantics (info.guard.auto_return default true,
    CAMERA_AUTO_RETURN persistence preserving CAMERA_BITRATE_LIMIT, move with
    auto_return=false keeps guard active far-future, preset/save cancels return
    and keeps guard active, /ptz/home clears guard after settle + return_home audit,
    missing Home returns 400).
  - ROI flow (GET default on missing/malformed file, POST validation errors 400,
    atomic 0600/0700 write, roi_update audit, subsequent GET source="file").
- Events fallback flow on temp SQLite DB (schema.sql + phase2b.sql + seed.sql)
  where match_name/match_category are NULL but enrolled_person_id is set.
- Frontend Phase 2C static audit: deprecated Phase 1 read-only labels removed,
  dynamic writes_enabled badge in app.js, CSRF helpers for all 4 new write calls,
  ROI editor/live preview markers in camera.js, 100% EN/ID parity across all 5
  locale pairs, CSP safety, and node --check on all JS modules.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import sqlite3
import stat
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.camera_onvif import (
    AUTO_RETURN_OFF_UNTIL_SECONDS,
    DEFAULT_ROI_POLYGON,
    GUARD_EXTRA_SECONDS,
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
TEST_CAMERA_SECRET = "phase2c-integration-onvif-secret-999"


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


class _FakeOnvif2CServer:
    """Minimal stateful ONVIF SOAP 1.2 responder supporting Phase 2C operations."""

    def __init__(self, presets: list[dict[str, str]] | None = None) -> None:
        self.actions: list[str] = []
        self.removed_tokens: list[str] = []
        self.goto_tokens: list[str] = []
        self.presets: list[dict[str, str]] = (
            list(presets)
            if presets is not None
            else [
                {"token": "PRESET_1", "name": "Home"},
                {"token": "PRESET_2", "name": "Gate"},
            ]
        )
        self._preset_seq = 3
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

    async def transport(self, url: str, body: str, soap_action: str | None) -> tuple[int, str]:
        root = ET.fromstring(body)
        soap_body = next(el for el in root.iter() if _local(el.tag) == "Body")
        req_elem = list(soap_body)[0]
        action = _local(req_elem.tag)
        self.actions.append(action)

        if self.unreachable:
            raise CameraUnreachableError("camera unreachable")

        if action == "GetProfiles":
            return 200, self._wrap(
                "<trt:GetProfilesResponse>"
                '<trt:Profiles token="PROFILE_000"><tt:Name>main</tt:Name>'
                "<tt:VideoSourceConfiguration><tt:SourceToken>V_SRC_000</tt:SourceToken></tt:VideoSourceConfiguration>"
                '<tt:VideoEncoderConfiguration token="V_ENC_000">'
                "<tt:Name>V_ENC_000</tt:Name><tt:Encoding>H264</tt:Encoding>"
                "<tt:Resolution><tt:Width>2304</tt:Width><tt:Height>1296</tt:Height></tt:Resolution>"
                "<tt:Quality>4</tt:Quality>"
                "<tt:RateControl><tt:FrameRateLimit>15</tt:FrameRateLimit>"
                "<tt:BitrateLimit>4096</tt:BitrateLimit></tt:RateControl>"
                "<tt:H264><tt:GovLength>80</tt:GovLength><tt:H264Profile>Baseline</tt:H264Profile></tt:H264>"
                "</tt:VideoEncoderConfiguration></trt:Profiles>"
                "</trt:GetProfilesResponse>"
            )

        if action == "GetVideoEncoderConfigurationOptions":
            return 200, self._wrap(
                "<trt:GetVideoEncoderConfigurationOptionsResponse><trt:Options>"
                "<tt:QualityRange><tt:Min>0</tt:Min><tt:Max>100</tt:Max></tt:QualityRange>"
                "<tt:H264><tt:GovLengthRange><tt:Min>10</tt:Min><tt:Max>100</tt:Max></tt:GovLengthRange>"
                "<tt:FrameRateRange><tt:Min>1</tt:Min><tt:Max>30</tt:Max></tt:FrameRateRange>"
                "</tt:H264></trt:Options></trt:GetVideoEncoderConfigurationOptionsResponse>"
            )

        if action == "GetNodes":
            return 200, self._wrap(
                '<tptz:GetNodesResponse><tptz:PTZNode token="NODE_000">'
                "<tt:SupportedPTZSpaces>"
                "<tt:AbsolutePanTiltPositionSpace><tt:XRange><tt:Min>-1</tt:Min><tt:Max>1</tt:Max></tt:XRange></tt:AbsolutePanTiltPositionSpace>"
                "</tt:SupportedPTZSpaces></tptz:PTZNode></tptz:GetNodesResponse>"
            )

        if action == "GetConfigurations":
            return 200, self._wrap(
                '<tptz:GetConfigurationsResponse><tptz:PTZConfiguration token="PTZ_000"/></tptz:GetConfigurationsResponse>'
            )

        if action == "GetImagingSettings":
            return 200, self._wrap(
                "<timg:GetImagingSettingsResponse><timg:ImagingSettings>"
                "<tt:Brightness>50</tt:Brightness><tt:Contrast>50</tt:Contrast>"
                "<tt:IrCutFilter>AUTO</tt:IrCutFilter>"
                "<tt:WhiteBalance><tt:Mode>AUTO</tt:Mode></tt:WhiteBalance>"
                "</timg:ImagingSettings></timg:GetImagingSettingsResponse>"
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

        if action == "RemovePreset":
            tok = next(
                (el.text.strip() for el in req_elem.iter() if _local(el.tag) == "PresetToken" and el.text),
                "",
            )
            self.removed_tokens.append(tok)
            self.presets = [p for p in self.presets if p["token"] != tok]
            return 200, self._wrap("<tptz:RemovePresetResponse/>")

        if action == "GotoPreset":
            tok = next(
                (el.text.strip() for el in req_elem.iter() if _local(el.tag) == "PresetToken" and el.text),
                "",
            )
            self.goto_tokens.append(tok)
            return 200, self._wrap("<tptz:GotoPresetResponse/>")

        if action in ("ContinuousMove", "Stop"):
            return 200, self._wrap(f"<tptz:{action}Response/>")

        return 500, f"unexpected action: {action}"


def _build_camera_2c_app(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    *,
    allow_control: bool = True,
    presets: list[dict[str, str]] | None = None,
    gate_auto_return: asyncio.Event | None = None,
) -> tuple[Any, CameraManager, _FakeOnvif2CServer, _FakeClock, Settings]:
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
        "CCTV_DASH_CAMERA_ONVIF_URL": "http://127.0.0.1:19998/onvif/",
        "CCTV_DASH_CAMERA_GUARD_FILE": str(tmp_path / "cam_state" / "camera_guard.json"),
        "CCTV_DASH_CAMERA_STATE_FILE": str(tmp_path / "cam_cfg" / "camera.json"),
        "CCTV_DASH_ROI_FILE": str(tmp_path / "cam_cfg" / "roi.json"),
        "CCTV_DASH_CAMERA_AUDIT_FILE": str(tmp_path / "cam_cfg" / "camera_audit.jsonl"),
        "CCTV_DASH_CAMERA_RETURN_SECONDS": "25",
        "CCTV_DASH_CAMERA_HOME_PRESET": "Home",
    }
    settings = load_settings(env)
    server = _FakeOnvif2CServer(presets=presets)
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


def _build_events_fallback_app(
    fixture_env: dict[str, Any], tmp_path: Path
) -> tuple[Any, Path]:
    """Create a temp SQLite DB with schema.sql + phase2b.sql + seed.sql and a fallback event."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "gallery_p2c.sqlite"
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript((FIXTURES_DIR / "schema.sql").read_text(encoding="utf-8"))
        conn.executescript(MIGRATION_SQL_PATH.read_text(encoding="utf-8"))
        seed_sql = (FIXTURES_DIR / "seed.sql").read_text(encoding="utf-8")
        seed_sql = seed_sql.replace("/data/captures", str(fixture_env["captures_dir"]))
        conn.executescript(seed_sql)
        # Insert an event whose match_name/match_category are NULL but enrolled_person_id points to Bob (id=2)
        conn.execute(
            "INSERT INTO events "
            "(id, detected_at, visit_id, face_found, match_name, match_category, match_sim, "
            "suggest_name, suggest_sim, confirm_status, enroll_status, tg_status, "
            "stranger_id, stranger_hits, enrolled_person_id, quality, photo_path, capture_path, captured_at) "
            "VALUES (5, '2026-12-31 13:00:00', 5, 1, NULL, NULL, NULL, "
            "NULL, NULL, 'confirmed', 'enrolled', 'sent', "
            "NULL, NULL, 2, '{\"blur\": 120.0}', NULL, NULL, '2026-12-31 13:00:00')"
        )
        conn.commit()
    finally:
        conn.close()

    env = {
        **fixture_env["env"],
        "CCTV_DASH_DB": str(db_path),
    }
    return create_app(load_settings(env)), db_path


# ---------------------------------------------------------------------------
# Auth Wall, Flag OFF & CSRF / Origin Guards on New Phase 2C Routes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/api/camera/ptz/preset/delete", {"token": "PRESET_2"}),
        ("POST", "/api/camera/guard/settings", {"auto_return": False}),
        ("POST", "/api/camera/ptz/home", {}),
        ("GET", "/api/camera/roi", None),
        ("POST", "/api/camera/roi", {"polygon": DEFAULT_ROI_POLYGON}),
    ],
)
def test_phase2c_auth_wall_401(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    method: str,
    path: str,
    body: dict[str, Any] | None,
) -> None:
    app, _mgr, server, _clock, _settings = _build_camera_2c_app(fixture_env, tmp_path)
    tc = TestClient(app)
    resp = tc.request(method, path, json=body, headers=CSRF_HEADER)
    assert resp.status_code == 401
    assert server.actions == []


def test_phase2c_flag_off_and_csrf_guards(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    write_routes = (
        ("/api/camera/ptz/preset/delete", {"token": "PRESET_2"}),
        ("/api/camera/guard/settings", {"auto_return": False}),
        ("/api/camera/ptz/home", {}),
        ("/api/camera/roi", {"polygon": DEFAULT_ROI_POLYGON}),
    )

    # Flag OFF -> 403 on all new write routes, GET /api/camera/roi still readable (200)
    app_off, _mgr, server_off, _clock, settings_off = _build_camera_2c_app(
        fixture_env, tmp_path / "off", allow_control=False
    )
    tc_off = _login(app_off, fixture_env["password"])
    assert tc_off.get("/api/camera/roi").status_code == 200
    for path, body in write_routes:
        resp = tc_off.post(path, json=body, headers=CSRF_HEADER)
        assert resp.status_code == 403, f"Expected 403 with flag OFF on {path}, got {resp.status_code}"
    assert server_off.actions == []
    assert not settings_off.camera_roi_file.exists()

    # Flag ON -> missing CSRF header or cross-origin Origin -> 403
    app_on, _mgr2, server_on, _clock2, settings_on = _build_camera_2c_app(
        fixture_env, tmp_path / "on", allow_control=True
    )
    tc_on = _login(app_on, fixture_env["password"])
    for path, body in write_routes:
        r_no_csrf = tc_on.post(path, json=body)
        assert r_no_csrf.status_code == 403, f"Expected 403 without CSRF on {path}"
        r_bad_origin = tc_on.post(
            path,
            json=body,
            headers={**CSRF_HEADER, "Origin": "https://evil.example"},
        )
        assert r_bad_origin.status_code == 403, f"Expected 403 with bad Origin on {path}"
    assert server_on.actions == []
    assert not settings_on.camera_roi_file.exists()


# ---------------------------------------------------------------------------
# Preset Delete Flow
# ---------------------------------------------------------------------------


def test_phase2c_preset_delete_flow(fixture_env: dict[str, Any], tmp_path: Path) -> None:
    app, _mgr, server, _clock, _settings = _build_camera_2c_app(fixture_env, tmp_path)
    tc = _login(app, fixture_env["password"])

    # Deleting Home is forbidden (400)
    r_home = tc.post(
        "/api/camera/ptz/preset/delete",
        json={"name": "Home"},
        headers=CSRF_HEADER,
    )
    assert r_home.status_code == 400
    assert r_home.json()["detail"] == "cannot delete home preset"
    assert server.removed_tokens == []

    # Unknown preset returns 404
    r_unknown = tc.post(
        "/api/camera/ptz/preset/delete",
        json={"token": "NO_SUCH_PRESET"},
        headers=CSRF_HEADER,
    )
    assert r_unknown.status_code == 404
    assert r_unknown.json()["detail"] == "preset not found"

    # Non-Home preset deleted -> RemovePreset invoked + preset_delete audited
    r_ok = tc.post(
        "/api/camera/ptz/preset/delete",
        json={"token": "PRESET_2"},
        headers=CSRF_HEADER,
    )
    assert r_ok.status_code == 200
    assert r_ok.json() == {"ok": True}
    assert server.removed_tokens == ["PRESET_2"]
    assert all(p["token"] != "PRESET_2" for p in server.presets)

    audit = tc.get("/api/camera/audit?limit=10").json()["items"]
    assert audit[0]["action"] == "preset_delete"
    assert audit[0]["result"] == "ok"


# ---------------------------------------------------------------------------
# Auto-Return Toggle, Guard Semantics & Return-to-Home Flow
# ---------------------------------------------------------------------------


def test_phase2c_auto_return_toggle_guard_and_home_flow(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    gate = asyncio.Event()
    app, _mgr, server, clock, settings = _build_camera_2c_app(
        fixture_env, tmp_path, gate_auto_return=gate
    )
    tc = _login(app, fixture_env["password"])

    # Pre-seed camera.json with CAMERA_BITRATE_LIMIT to verify merge preserves it
    settings.camera_state_file.parent.mkdir(parents=True, exist_ok=True)
    settings.camera_state_file.write_text(
        json.dumps(
            {
                "version": 1,
                "updated_at": "2026-12-31 12:00:00",
                "values": {"CAMERA_BITRATE_LIMIT": 3584},
            }
        ),
        encoding="utf-8",
    )

    # Default auto_return is true when key is missing
    info = tc.get("/api/camera/info")
    assert info.status_code == 200
    assert info.json()["guard"]["auto_return"] is True

    # Disable auto_return -> persists CAMERA_AUTO_RETURN=false while preserving CAMERA_BITRATE_LIMIT
    r_off = tc.post(
        "/api/camera/guard/settings",
        json={"auto_return": False},
        headers=CSRF_HEADER,
    )
    assert r_off.status_code == 200
    assert r_off.json()["guard"]["auto_return"] is False
    cam_state = json.loads(settings.camera_state_file.read_text(encoding="utf-8"))
    assert cam_state["values"]["CAMERA_BITRATE_LIMIT"] == 3584
    assert cam_state["values"]["CAMERA_AUTO_RETURN"] is False
    assert stat.S_IMODE(settings.camera_state_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(settings.camera_state_file.parent.stat().st_mode) == 0o700

    # PTZ move with auto_return=false -> return_at=None and far-future until
    move_start = clock.now()
    r_move = tc.post(
        "/api/camera/ptz/move",
        json={"direction": "left", "speed": 0.5, "duration_ms": 300},
        headers=CSRF_HEADER,
    )
    assert r_move.status_code == 200
    guard_after_move = r_move.json()["guard"]
    assert guard_after_move["active"] is True
    assert guard_after_move["return_at"] is None
    assert guard_after_move["until"] >= move_start + AUTO_RETURN_OFF_UNTIL_SECONDS - 1

    # Re-enable auto_return=true while guard active -> schedules return_at & until
    t_enable = clock.now()
    r_on = tc.post(
        "/api/camera/guard/settings",
        json={"auto_return": True},
        headers=CSRF_HEADER,
    )
    assert r_on.status_code == 200
    guard_on = r_on.json()["guard"]
    assert guard_on["active"] is True
    assert guard_on["auto_return"] is True
    assert guard_on["return_at"] == pytest.approx(t_enable + settings.camera_return_seconds, abs=1.0)
    assert guard_on["until"] == pytest.approx(guard_on["return_at"] + GUARD_EXTRA_SECONDS, abs=1.0)

    # preset/save while guard active cancels return and keeps guard active without moving camera
    goto_count_before = len(server.goto_tokens)
    t_save = clock.now()
    r_save = tc.post(
        "/api/camera/ptz/preset/save",
        json={"name": "Driveway"},
        headers=CSRF_HEADER,
    )
    assert r_save.status_code == 200
    assert len(server.goto_tokens) == goto_count_before
    guard_after_save = r_save.json()["guard"]
    assert guard_after_save["active"] is True
    assert guard_after_save["return_at"] is None
    assert guard_after_save["until"] >= t_save + AUTO_RETURN_OFF_UNTIL_SECONDS - 1

    # POST /api/camera/ptz/home moves to Home, clears guard after settle, logs return_home audit
    r_home = tc.post("/api/camera/ptz/home", json={}, headers=CSRF_HEADER)
    assert r_home.status_code == 200
    assert r_home.json()["ok"] is True
    assert server.goto_tokens[-1] == "PRESET_1"
    guard_disk = json.loads(settings.camera_guard_file.read_text(encoding="utf-8"))
    assert guard_disk["active"] is False
    assert guard_disk["return_at"] is None

    audit_actions = [item["action"] for item in tc.get("/api/camera/audit?limit=20").json()["items"]]
    assert audit_actions[0] == "return_home"
    assert "guard_settings" in audit_actions
    assert "preset_save" in audit_actions
    assert "ptz_move" in audit_actions


def test_phase2c_ptz_home_missing_returns_400(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    app, _mgr, _server, _clock, _settings = _build_camera_2c_app(
        fixture_env,
        tmp_path,
        presets=[{"token": "PRESET_2", "name": "Gate"}],
    )
    tc = _login(app, fixture_env["password"])
    resp = tc.post("/api/camera/ptz/home", json={}, headers=CSRF_HEADER)
    assert resp.status_code == 400
    assert resp.json()["detail"] == "home preset missing"


# ---------------------------------------------------------------------------
# ROI API Flow
# ---------------------------------------------------------------------------


def test_phase2c_roi_default_validation_and_atomic_save(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    app, _mgr, _server, _clock, settings = _build_camera_2c_app(fixture_env, tmp_path)
    tc = _login(app, fixture_env["password"])

    # Missing file -> built-in default (never 500)
    r_missing = tc.get("/api/camera/roi")
    assert r_missing.status_code == 200
    assert r_missing.json() == {
        "polygon": DEFAULT_ROI_POLYGON,
        "source": "default",
        "updated_at": None,
    }

    # Malformed file -> built-in default (never 500)
    settings.camera_roi_file.parent.mkdir(parents=True, exist_ok=True)
    settings.camera_roi_file.write_text("{not valid json", encoding="utf-8")
    r_bad_file = tc.get("/api/camera/roi")
    assert r_bad_file.status_code == 200
    assert r_bad_file.json()["source"] == "default"
    assert r_bad_file.json()["polygon"] == DEFAULT_ROI_POLYGON

    # Invalid polygons -> 400 with errors list
    invalid_payloads: list[dict[str, Any]] = [
        {"polygon": [[0.1, 0.1], [0.2, 0.2]]},  # < 3 points
        {
            "polygon": [[i * 0.1, 0.1] for i in range(9)]  # > 8 points
        },
        {"polygon": [[0.0, 0.0], [1.2, 0.0], [0.5, 0.5]]},  # out of bounds
        {"polygon": [[0.1, 0.1], [0.2, 0.2], [0.3, 0.3]]},  # collinear / zero area
        {"polygon": [[True, 0.1], [0.5, 0.1], [0.5, 0.5]]},  # bool coordinate
        {"polygon": DEFAULT_ROI_POLYGON, "extra": 123},  # unknown key
    ]
    for payload in invalid_payloads:
        r_inv = tc.post("/api/camera/roi", json=payload, headers=CSRF_HEADER)
        assert r_inv.status_code == 400, f"Expected 400 for {payload}, got {r_inv.status_code}"
        body = r_inv.json()
        assert body["detail"] == "invalid roi"
        assert isinstance(body["errors"], list) and len(body["errors"]) >= 1

    # Valid polygon -> atomic write 0600 in 0700 dir, roi_update audit, GET returns source="file"
    new_poly = [[0.2, 0.2], [0.8, 0.2], [0.8, 0.7], [0.2, 0.7]]
    r_save = tc.post("/api/camera/roi", json={"polygon": new_poly}, headers=CSRF_HEADER)
    assert r_save.status_code == 200
    saved = r_save.json()
    assert saved["ok"] is True
    assert saved["polygon"] == new_poly
    assert isinstance(saved["updated_at"], str) and saved["updated_at"]

    assert stat.S_IMODE(settings.camera_roi_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(settings.camera_roi_file.parent.stat().st_mode) == 0o700

    r_get = tc.get("/api/camera/roi")
    assert r_get.status_code == 200
    assert r_get.json() == {
        "polygon": new_poly,
        "source": "file",
        "updated_at": saved["updated_at"],
    }

    audit = tc.get("/api/camera/audit?limit=10").json()["items"]
    assert audit[0]["action"] == "roi_update"
    assert audit[0]["result"] == "ok"


# ---------------------------------------------------------------------------
# Events Fallback Flow (match_name NULL + enrolled_person_id SET)
# ---------------------------------------------------------------------------


def test_phase2c_events_enrolled_person_fallback(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    app, _db_path = _build_events_fallback_app(fixture_env, tmp_path)
    tc = _login(app, fixture_env["password"])
    date_params = {"from": "2026-12-31 00:00:00", "to": "2026-12-31 23:59:59"}

    # Detail resolves Bob / teman from enrolled_person_id=2
    detail = tc.get("/api/events/5")
    assert detail.status_code == 200
    assert detail.json()["match"] == {"name": "Bob", "category": "teman", "sim": None}

    # status=known includes event 5
    known = tc.get("/api/events", params={**date_params, "status": "known"}).json()
    known_ids = {item["id"] for item in known["items"]}
    assert 5 in known_ids
    ev5 = next(item for item in known["items"] if item["id"] == 5)
    assert ev5["match"] == {"name": "Bob", "category": "teman", "sim": None}

    # status=unknown excludes event 5
    unknown = tc.get("/api/events", params={**date_params, "status": "unknown"}).json()
    assert 5 not in {item["id"] for item in unknown["items"]}

    # status=suggest excludes event 5
    suggest = tc.get("/api/events", params={**date_params, "status": "suggest"}).json()
    assert 5 not in {item["id"] for item in suggest["items"]}

    # category filter matches resolved enrolled person category
    by_cat = tc.get("/api/events", params={**date_params, "category": "teman"}).json()
    assert 5 in {item["id"] for item in by_cat["items"]}

    # q search matches resolved enrolled person name
    by_q = tc.get("/api/events", params={**date_params, "q": "bob"}).json()
    assert 5 in {item["id"] for item in by_q["items"]}


# ---------------------------------------------------------------------------
# Static Frontend Phase 2C Audit
# ---------------------------------------------------------------------------


def test_frontend_phase2c_static_audit() -> None:
    """Audit deprecated Phase 1 labels, dynamic badge, CSRF calls, ROI editor, i18n, CSP & syntax."""
    # 1. Zero occurrences of deprecated Phase 1 read-only labels anywhere in src/frontend/
    banned_strings = (
        "readonlyPill",
        "Read-Only Mode (Phase 1)",
        "Mode Baca-Saja (Fase 1)",
        "login-readonly-note",
    )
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
        for banned in banned_strings:
            assert banned not in content, f"Deprecated string {banned!r} found in {rel}"

    # 2. Dynamic writes_enabled badge wired in src/frontend/js/app.js
    app_js = (REAL_FRONTEND_DIR / "js" / "app.js").read_text(encoding="utf-8")
    assert "writes_enabled" in app_js
    assert "api.settingsCurrent()" in app_js
    assert "app.modeWriteEnabled" in app_js
    assert "app.modeReadOnly" in app_js

    # 3. CSRF-guarded calls present in src/frontend/js/api.js for all new Phase 2C writes
    api_js = (REAL_FRONTEND_DIR / "js" / "api.js").read_text(encoding="utf-8")
    for snippet in (
        'postWithCsrf("/api/camera/ptz/preset/delete"',
        'postWithCsrf("/api/camera/guard/settings"',
        'postWithCsrf("/api/camera/ptz/home"',
        'postWithCsrf("/api/camera/roi"',
    ):
        assert snippet in api_js, f"Missing CSRF-guarded call {snippet!r} in api.js"

    # 4. ROI editor & live preview code present in src/frontend/js/views/camera.js
    camera_js = (REAL_FRONTEND_DIR / "js" / "views" / "camera.js").read_text(encoding="utf-8")
    assert "/api/live/mjpeg" in camera_js
    assert '"viewBox", "0 0 1 1"' in camera_js
    for ev_name in ("pointerdown", "pointermove", "pointerup", "pointercancel"):
        assert ev_name in camera_js, f"Missing pointer event {ev_name!r} in camera.js"

    # 5. 100% EN/ID key parity across all 5 locale pairs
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

    # 6. Zero external URLs (except SVG XML namespace), zero inline <script>, zero inline on*=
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

    # 7. All frontend JS modules pass node --check
    node = shutil.which("node")
    assert node, "node is required to syntax-check frontend ES modules"
    js_files = sorted((REAL_FRONTEND_DIR / "js").rglob("*.js"))
    assert len(js_files) >= 25
    for js_file in js_files:
        proc = subprocess.run(
            [node, "--check", str(js_file)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"node --check failed for {js_file}: {proc.stderr}"
