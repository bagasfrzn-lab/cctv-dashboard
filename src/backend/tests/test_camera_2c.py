"""Comprehensive tests for Phase 2C camera backend additions.

Covers:
- Preset delete (Home forbidden 400, unknown 404, non-Home ok + RemovePreset + audit)
- Auto-return toggle persisting CAMERA_AUTO_RETURN in camera.json preserving CAMERA_BITRATE_LIMIT
- Auto-return toggle adjusting active guard vs inactive guard
- PTZ move and non-Home goto with auto_return=false (guard active far-future, return_at=None)
- preset/save while guard active cancels auto-return, keeps guard active far-future, no camera move
- POST /api/camera/ptz/home clears guard after settle + return_home audit; missing Home -> 400
- GET /api/camera/roi default (missing file), valid file, corrupt/invalid file fallback (never 500)
- POST /api/camera/roi validation (points, bounds, NaN/bool, area >= 0.0001 -> 400) & atomic 0600/0700 write + audit
- Auth 401, flag off 403, missing CSRF / bad Origin 403 on all new write routes
"""

from __future__ import annotations

import asyncio
import json
import math
import stat
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.camera_onvif import (
    AUTO_RETURN_OFF_UNTIL_SECONDS,
    DEFAULT_ROI_POLYGON,
    CameraManager,
    OnvifCameraClient,
    _local,
)
from app.config import Settings, load_settings
from app.main import create_app

CSRF_HEADER = {"X-CCTV-CSRF": "1"}
TEST_SECRET_PASSWORD = "ultra-secret-onvif-password-2c"


class FakeClock:
    def __init__(self, start: float = 1_798_720_000.0) -> None:
        self.t = start

    def now(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class FakeOnvifServer2C:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self.presets: list[dict[str, str]] = [
            {"token": "PRESET_1", "name": "Home"},
            {"token": "PRESET_2", "name": "Gate"},
        ]
        self._preset_seq = 3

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
        self.calls.append((url, action, body))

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
            return 200, self._wrap(
                f"<tptz:SetPresetResponse><tptz:PresetToken>{tok}</tptz:PresetToken></tptz:SetPresetResponse>"
            )

        if action == "RemovePreset":
            tok = next(
                (el.text.strip() for el in req_elem.iter() if _local(el.tag) == "PresetToken" and el.text),
                None,
            )
            self.presets = [p for p in self.presets if p["token"] != tok]
            return 200, self._wrap("<tptz:RemovePresetResponse/>")

        if action in ("ContinuousMove", "Stop", "GotoPreset"):
            return 200, self._wrap(f"<tptz:{action}Response/>")

        return 500, f"unexpected action: {action}"


def _make_env(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    *,
    allow_control: bool = True,
    return_seconds: int = 25,
) -> tuple[Settings, FakeOnvifServer2C, FakeClock, list[float]]:
    tmp_path.mkdir(parents=True, exist_ok=True)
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
        "CCTV_DASH_ROI_FILE": str(tmp_path / "cfg" / "roi.json"),
        "CCTV_DASH_CAMERA_AUDIT_FILE": str(tmp_path / "cfg" / "camera_audit.jsonl"),
        "CCTV_DASH_CAMERA_RETURN_SECONDS": str(return_seconds),
        "CCTV_DASH_CAMERA_HOME_PRESET": "Home",
    }
    settings = load_settings(env)
    return settings, FakeOnvifServer2C(), FakeClock(), []


def _build_app(
    settings: Settings,
    server: FakeOnvifServer2C,
    clock: FakeClock,
    sleeps: list[float],
    *,
    sleep_fn: Any = None,
) -> tuple[Any, CameraManager]:
    async def default_fake_sleep(seconds: float) -> None:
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
        sleep_fn=sleep_fn or default_fake_sleep,
        settle_seconds=2.0,
    )
    app.state.camera_manager = manager
    return app, manager


def _login(tc: TestClient, password: str) -> None:
    resp = tc.post("/api/login", json={"password": password})
    assert resp.status_code == 204


# ---------------------------------------------------------------------------
# Auth, Flag Off, CSRF on new 2C routes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/api/camera/ptz/preset/delete", {"name": "Gate"}),
        ("POST", "/api/camera/ptz/home", {}),
        ("POST", "/api/camera/guard/settings", {"auto_return": False}),
        ("GET", "/api/camera/roi", None),
        ("POST", "/api/camera/roi", {"polygon": [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9]]}),
    ],
)
def test_2c_routes_require_auth(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    method: str,
    path: str,
    body: dict[str, Any] | None,
) -> None:
    settings, server, clock, sleeps = _make_env(fixture_env, tmp_path)
    app, _mgr = _build_app(settings, server, clock, sleeps)
    tc = TestClient(app)
    resp = tc.request(method, path, json=body, headers=CSRF_HEADER)
    assert resp.status_code == 401
    assert server.calls == []


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/camera/ptz/preset/delete", {"name": "Gate"}),
        ("/api/camera/ptz/home", {}),
        ("/api/camera/guard/settings", {"auto_return": False}),
        ("/api/camera/roi", {"polygon": [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9]]}),
    ],
)
def test_2c_write_routes_flag_off_and_csrf(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    path: str,
    body: dict[str, Any],
) -> None:
    # Flag OFF -> 403
    settings_off, server_off, clock_off, sleeps_off = _make_env(
        fixture_env, tmp_path / "off", allow_control=False
    )
    app_off, _ = _build_app(settings_off, server_off, clock_off, sleeps_off)
    with TestClient(app_off) as tc:
        _login(tc, fixture_env["password"])
        r = tc.post(path, json=body, headers=CSRF_HEADER)
        assert r.status_code == 403
        assert r.json() == {"detail": "camera control disabled"}
        assert server_off.calls == []

    # Missing CSRF -> 403
    settings_on, server_on, clock_on, sleeps_on = _make_env(
        fixture_env, tmp_path / "on", allow_control=True
    )
    app_on, _ = _build_app(settings_on, server_on, clock_on, sleeps_on)
    with TestClient(app_on) as tc:
        _login(tc, fixture_env["password"])
        r_no_csrf = tc.post(path, json=body)
        assert r_no_csrf.status_code == 403
        assert server_on.calls == []

        r_bad_origin = tc.post(
            path,
            json=body,
            headers={**CSRF_HEADER, "Origin": "https://evil.example"},
        )
        assert r_bad_origin.status_code == 403
        assert server_on.calls == []


# ---------------------------------------------------------------------------
# Preset delete
# ---------------------------------------------------------------------------


def test_preset_delete_home_forbidden_unknown_404_and_ok(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    settings, server, clock, sleeps = _make_env(fixture_env, tmp_path)
    app, mgr = _build_app(settings, server, clock, sleeps)
    with TestClient(app) as tc:
        _login(tc, fixture_env["password"])

        # Unknown preset -> 404
        r404 = tc.post(
            "/api/camera/ptz/preset/delete",
            json={"name": "DoesNotExist"},
            headers=CSRF_HEADER,
        )
        assert r404.status_code == 404
        assert r404.json() == {"detail": "preset not found"}

        # Home preset -> 400 (case-insensitive)
        r_home = tc.post(
            "/api/camera/ptz/preset/delete",
            json={"name": "home"},
            headers=CSRF_HEADER,
        )
        assert r_home.status_code == 400
        assert r_home.json() == {"detail": "cannot delete home preset"}

        # Home preset by token -> 400
        r_home_tok = tc.post(
            "/api/camera/ptz/preset/delete",
            json={"token": "PRESET_1"},
            headers=CSRF_HEADER,
        )
        assert r_home_tok.status_code == 400
        assert r_home_tok.json() == {"detail": "cannot delete home preset"}

        # Non-Home preset -> ok, calls RemovePreset, audits preset_delete
        r_ok = tc.post(
            "/api/camera/ptz/preset/delete",
            json={"token": "PRESET_2"},
            headers=CSRF_HEADER,
        )
        assert r_ok.status_code == 200
        assert r_ok.json() == {"ok": True}
        assert [p["token"] for p in server.presets] == ["PRESET_1"]
        assert any(a == "RemovePreset" for _u, a, _b in server.calls)

        audit = mgr.read_audit(10)
        assert audit[0]["action"] == "preset_delete"
        assert audit[0]["result"] == "ok"
        assert audit[0]["details"] == {"token": "PRESET_2", "name": "Gate"}


# ---------------------------------------------------------------------------
# Auto-return toggle & guard semantics
# ---------------------------------------------------------------------------


def test_auto_return_toggle_persists_and_preserves_bitrate_limit(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    settings, server, clock, sleeps = _make_env(fixture_env, tmp_path)
    app, mgr = _build_app(settings, server, clock, sleeps)

    # Seed camera.json with existing CAMERA_BITRATE_LIMIT
    mgr.write_bitrate_state(3072)
    assert mgr.read_auto_return() is True

    with TestClient(app) as tc:
        _login(tc, fixture_env["password"])

        # Strict boolean validation
        r_bad = tc.post(
            "/api/camera/guard/settings",
            json={"auto_return": "false"},
            headers=CSRF_HEADER,
        )
        assert r_bad.status_code == 400

        # Toggle OFF while guard inactive: persists without activating guard
        r_off = tc.post(
            "/api/camera/guard/settings",
            json={"auto_return": False},
            headers=CSRF_HEADER,
        )
        assert r_off.status_code == 200
        data_off = r_off.json()
        assert data_off["ok"] is True
        assert data_off["guard"]["auto_return"] is False
        assert data_off["guard"]["active"] is False

        # Verify camera.json permissions & preserved CAMERA_BITRATE_LIMIT
        state = json.loads(settings.camera_state_file.read_text(encoding="utf-8"))
        assert state["values"]["CAMERA_BITRATE_LIMIT"] == 3072
        assert state["values"]["CAMERA_AUTO_RETURN"] is False
        assert stat.S_IMODE(settings.camera_state_file.stat().st_mode) == 0o600
        assert stat.S_IMODE(settings.camera_state_file.parent.stat().st_mode) == 0o700

        # Verify write_bitrate_state preserves CAMERA_AUTO_RETURN
        mgr.write_bitrate_state(2048)
        state2 = json.loads(settings.camera_state_file.read_text(encoding="utf-8"))
        assert state2["values"]["CAMERA_BITRATE_LIMIT"] == 2048
        assert state2["values"]["CAMERA_AUTO_RETURN"] is False

        # Activate guard while auto_return is False -> far-future until, return_at=None
        mgr.write_guard_active()
        g_active = mgr.read_guard()
        assert g_active["active"] is True
        assert g_active["return_at"] is None
        assert g_active["until"] == pytest.approx(clock.now() + AUTO_RETURN_OFF_UNTIL_SECONDS)

        # Toggle ON while guard active -> schedules return_at = now + return_seconds, until = return_at + 15
        expected_return_at = clock.now() + settings.camera_return_seconds
        async def pending_sleep(seconds: float) -> None:
            sleeps.append(seconds)
            if seconds >= settings.camera_return_seconds:
                await asyncio.sleep(60)
            else:
                clock.advance(seconds)

        mgr._sleep_fn = pending_sleep
        r_on = tc.post(
            "/api/camera/guard/settings",
            json={"auto_return": True},
            headers=CSRF_HEADER,
        )
        assert r_on.status_code == 200
        g_on = r_on.json()["guard"]
        assert g_on["active"] is True
        assert g_on["auto_return"] is True
        assert g_on["return_at"] == pytest.approx(expected_return_at)
        assert g_on["until"] == pytest.approx(expected_return_at + 15.0)

        # Toggle OFF while guard active -> cancels pending return & sets far-future until
        r_off2 = tc.post(
            "/api/camera/guard/settings",
            json={"auto_return": False},
            headers=CSRF_HEADER,
        )
        assert r_off2.status_code == 200
        g_off2 = r_off2.json()["guard"]
        assert g_off2["active"] is True
        assert g_off2["auto_return"] is False
        assert g_off2["return_at"] is None
        assert g_off2["until"] == pytest.approx(clock.now() + AUTO_RETURN_OFF_UNTIL_SECONDS)

        audit = mgr.read_audit(5)
        assert audit[0]["action"] == "guard_settings"


def test_ptz_move_and_goto_with_auto_return_false(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    settings, server, clock, sleeps = _make_env(fixture_env, tmp_path)
    app, mgr = _build_app(settings, server, clock, sleeps)
    mgr.write_auto_return(False)

    with TestClient(app) as tc:
        _login(tc, fixture_env["password"])

        # Move with auto_return=false -> guard active, return_at=None, until=now+86400
        t_move = clock.now()
        r_move = tc.post(
            "/api/camera/ptz/move",
            json={"direction": "left", "speed": 0.5, "duration_ms": 200},
            headers=CSRF_HEADER,
        )
        assert r_move.status_code == 200
        g_move = r_move.json()["guard"]
        assert g_move["active"] is True
        assert g_move["return_at"] is None
        assert g_move["until"] == pytest.approx(t_move + AUTO_RETURN_OFF_UNTIL_SECONDS)

        # Goto non-Home with auto_return=false -> guard active, return_at=None, until=now+86400
        t_goto = clock.now()
        r_goto = tc.post(
            "/api/camera/ptz/preset/goto",
            json={"name": "Gate"},
            headers=CSRF_HEADER,
        )
        assert r_goto.status_code == 200
        g_goto = r_goto.json()["guard"]
        assert g_goto["active"] is True
        assert g_goto["return_at"] is None
        assert g_goto["until"] == pytest.approx(t_goto + AUTO_RETURN_OFF_UNTIL_SECONDS)


def test_preset_save_while_guard_active_stays(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    settings, server, clock, sleeps = _make_env(fixture_env, tmp_path)

    async def pending_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if seconds > 2.0:
            await asyncio.sleep(60)
        else:
            clock.advance(seconds)

    app, mgr = _build_app(settings, server, clock, sleeps, sleep_fn=pending_sleep)

    with TestClient(app) as tc:
        _login(tc, fixture_env["password"])

        # Move camera with auto_return=True (default) so guard active & return scheduled
        r_move = tc.post(
            "/api/camera/ptz/move",
            json={"direction": "right", "duration_ms": 200},
            headers=CSRF_HEADER,
        )
        assert r_move.status_code == 200
        assert r_move.json()["guard"]["return_at"] is not None

        calls_before = len(server.calls)
        r_save = tc.post(
            "/api/camera/ptz/preset/save",
            json={"name": "Driveway"},
            headers=CSRF_HEADER,
        )
        assert r_save.status_code == 200
        saved = r_save.json()
        assert saved["ok"] is True
        assert saved["name"] == "Driveway"
        assert saved["guard"]["active"] is True
        assert saved["guard"]["return_at"] is None
        assert saved["guard"]["until"] == pytest.approx(clock.now() + AUTO_RETURN_OFF_UNTIL_SECONDS)

        # Ensure camera was NOT moved back to Home (no GotoPreset called)
        new_actions = [a for _u, a, _b in server.calls[calls_before:]]
        assert "GotoPreset" not in new_actions
        assert "SetPreset" in new_actions


# ---------------------------------------------------------------------------
# POST /api/camera/ptz/home
# ---------------------------------------------------------------------------


def test_ptz_home_clears_guard_and_missing_returns_400(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    settings, server, clock, sleeps = _make_env(fixture_env, tmp_path)
    app, mgr = _build_app(settings, server, clock, sleeps)

    with TestClient(app) as tc:
        _login(tc, fixture_env["password"])

        # Activate guard first
        mgr.write_guard_active()
        assert mgr.read_guard()["active"] is True

        r_home = tc.post("/api/camera/ptz/home", json={}, headers=CSRF_HEADER)
        assert r_home.status_code == 200
        assert r_home.json()["ok"] is True
        assert mgr.read_guard()["active"] is False
        assert any(a == "GotoPreset" for _u, a, _b in server.calls)
        assert 2.0 in sleeps

        guard_disk = json.loads(settings.camera_guard_file.read_text(encoding="utf-8"))
        assert guard_disk["active"] is False
        assert guard_disk["reason"] == "home"

        audit = mgr.read_audit(5)
        assert audit[0]["action"] == "return_home"
        assert audit[0]["result"] == "ok"

        # Missing Home preset -> 400
        server.presets = [{"token": "PRESET_2", "name": "Gate"}]
        r_missing = tc.post("/api/camera/ptz/home", json={}, headers=CSRF_HEADER)
        assert r_missing.status_code == 400
        assert r_missing.json() == {"detail": "home preset missing"}


# ---------------------------------------------------------------------------
# GET / POST /api/camera/roi
# ---------------------------------------------------------------------------


def test_roi_get_default_file_and_corrupt_fallback(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    settings, server, clock, sleeps = _make_env(fixture_env, tmp_path, allow_control=False)
    app, _mgr = _build_app(settings, server, clock, sleeps)

    with TestClient(app) as tc:
        _login(tc, fixture_env["password"])

        # Missing file -> default (allowed even when camera control flag is OFF)
        r_def = tc.get("/api/camera/roi")
        assert r_def.status_code == 200
        assert r_def.json() == {
            "polygon": DEFAULT_ROI_POLYGON,
            "source": "default",
            "updated_at": None,
        }

        # Valid file -> source="file"
        settings.camera_roi_file.parent.mkdir(parents=True, exist_ok=True)
        valid_poly = [[0.1, 0.2], [0.8, 0.2], [0.8, 0.7], [0.1, 0.7]]
        settings.camera_roi_file.write_text(
            json.dumps({"version": 1, "polygon": valid_poly, "updated_at": "2026-12-31 19:40:00"}),
            encoding="utf-8",
        )
        r_file = tc.get("/api/camera/roi")
        assert r_file.status_code == 200
        assert r_file.json() == {
            "polygon": valid_poly,
            "source": "file",
            "updated_at": "2026-12-31 19:40:00",
        }

        # Corrupt JSON -> fallback default (never 500)
        settings.camera_roi_file.write_text("{not valid json", encoding="utf-8")
        r_bad = tc.get("/api/camera/roi")
        assert r_bad.status_code == 200
        assert r_bad.json()["source"] == "default"
        assert r_bad.json()["polygon"] == DEFAULT_ROI_POLYGON

        # Invalid polygon in file (degenerate area) -> fallback default
        settings.camera_roi_file.write_text(
            json.dumps({"version": 1, "polygon": [[0.1, 0.1], [0.2, 0.1], [0.3, 0.1]]}),
            encoding="utf-8",
        )
        r_inv = tc.get("/api/camera/roi")
        assert r_inv.status_code == 200
        assert r_inv.json()["source"] == "default"


@pytest.mark.parametrize(
    "bad_polygon",
    [
        "not-a-list",
        [[0.1, 0.1], [0.9, 0.9]],  # too few (2)
        [[i * 0.1, 0.1 if i % 2 == 0 else 0.5] for i in range(9)],  # too many (9)
        [[0.1, 0.1], [1.2, 0.1], [0.5, 0.5]],  # out of range > 1
        [[-0.1, 0.1], [0.5, 0.1], [0.5, 0.5]],  # out of range < 0
        [[True, 0.1], [0.9, 0.1], [0.5, 0.9]],  # bool rejected
        [[0.1, 0.1], [0.5, 0.1], [0.9, 0.1]],  # collinear / area 0
        [[0.1, 0.1], [0.101, 0.1], [0.101, 0.15]],  # area = 0.000025 < 0.0001
        [[0.1], [0.5, 0.1], [0.5, 0.5]],  # wrong point length
    ],
)
def test_roi_post_validation_errors(
    fixture_env: dict[str, Any], tmp_path: Path, bad_polygon: Any
) -> None:
    settings, server, clock, sleeps = _make_env(fixture_env, tmp_path)
    app, _mgr = _build_app(settings, server, clock, sleeps)

    with TestClient(app) as tc:
        _login(tc, fixture_env["password"])
        r = tc.post("/api/camera/roi", json={"polygon": bad_polygon}, headers=CSRF_HEADER)
        assert r.status_code == 400
        data = r.json()
        assert data["detail"] == "invalid roi"
        assert isinstance(data["errors"], list) and len(data["errors"]) >= 1
        assert not settings.camera_roi_file.exists()


def test_roi_post_rejects_nan_and_persists_valid_atomic(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    settings, server, clock, sleeps = _make_env(fixture_env, tmp_path)
    app, mgr = _build_app(settings, server, clock, sleeps)

    # Validate NaN rejection directly on raw JSON body
    with TestClient(app) as tc:
        _login(tc, fixture_env["password"])
        r_nan = tc.post(
            "/api/camera/roi",
            content='{"polygon": [[0.1, 0.1], [NaN, 0.1], [0.5, 0.5]]}',
            headers={**CSRF_HEADER, "Content-Type": "application/json"},
        )
        assert r_nan.status_code == 400
        assert r_nan.json()["detail"] == "invalid roi"

        valid_poly = [[0.2, 0.2], [0.9, 0.2], [0.9, 0.8], [0.2, 0.8]]
        r_ok = tc.post("/api/camera/roi", json={"polygon": valid_poly}, headers=CSRF_HEADER)
        assert r_ok.status_code == 200
        data = r_ok.json()
        assert data["ok"] is True
        assert data["polygon"] == valid_poly
        assert isinstance(data["updated_at"], str)

        # Atomic file permissions 0600 in 0700 dir
        assert settings.camera_roi_file.is_file()
        assert stat.S_IMODE(settings.camera_roi_file.stat().st_mode) == 0o600
        assert stat.S_IMODE(settings.camera_roi_file.parent.stat().st_mode) == 0o700
        stored = json.loads(settings.camera_roi_file.read_text(encoding="utf-8"))
        assert stored["version"] == 1
        assert stored["polygon"] == valid_poly

        # Audit entry written
        audit = mgr.read_audit(5)
        assert audit[0]["action"] == "roi_update"
        assert audit[0]["result"] == "ok"

        # Subsequent GET reads the written file
        r_get = tc.get("/api/camera/roi")
        assert r_get.status_code == 200
        assert r_get.json()["source"] == "file"
        assert r_get.json()["polygon"] == valid_poly
