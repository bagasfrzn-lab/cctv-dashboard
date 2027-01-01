"""API tests for Phase 2A settings endpoints (guards, apply, history, rollback)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import load_settings
from app.main import create_app
from app.settings_store import SettingsStore


def _build_client(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    *,
    allow_writes: bool,
    restart_runner=None,
    health_checker=None,
) -> tuple[TestClient, Any, list[str]]:
    restarted: list[str] = []
    env = {
        **fixture_env["env"],
        "CCTV_DASH_SETTINGS_FILE": str(tmp_path / "settings_cfg" / "settings.json"),
        "CCTV_DASH_SETTINGS_BACKUP_DIR": str(tmp_path / "settings_cfg" / "settings.backups"),
        "CCTV_DASH_SETTINGS_AUDIT_FILE": str(tmp_path / "settings_cfg" / "settings_audit.jsonl"),
        "CCTV_DASH_ALLOW_WRITES": "1" if allow_writes else "0",
    }
    settings = load_settings(env)
    app = create_app(settings)
    app.state.settings_store = SettingsStore(
        settings,
        restart_runner=restart_runner or (lambda u: (restarted.append(u) or True, None)),
        health_checker=health_checker or (lambda _u, _m: (True, None)),
    )
    tc = TestClient(app)
    login = tc.post("/api/login", json={"password": fixture_env["password"]})
    assert login.status_code == 204
    return tc, settings, restarted


def test_phase2a_endpoints_require_auth(client: TestClient) -> None:
    assert client.get("/api/settings/history").status_code == 401
    assert client.post("/api/settings/apply", json={"changes": {"KNOWN_SIM": 0.52}}).status_code == 401
    assert client.post("/api/settings/rollback", json={"backup_id": "abc"}).status_code == 401


def test_writes_disabled_by_default_returns_403(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    tc, _settings, restarted = _build_client(fixture_env, tmp_path, allow_writes=False)

    cur = tc.get("/api/settings/current")
    assert cur.status_code == 200
    body = cur.json()
    assert body["read_only"] is True
    assert body["writes_enabled"] is False
    assert body["store_version"] is None

    r_apply = tc.post(
        "/api/settings/apply",
        json={"changes": {"KNOWN_SIM": 0.52}},
        headers={"X-CCTV-CSRF": "1"},
    )
    assert r_apply.status_code == 403
    assert r_apply.json() == {"detail": "settings writes disabled"}

    r_rb = tc.post(
        "/api/settings/rollback",
        json={"backup_id": "abc"},
        headers={"X-CCTV-CSRF": "1"},
    )
    assert r_rb.status_code == 403
    assert r_rb.json() == {"detail": "settings writes disabled"}
    assert restarted == []


def test_csrf_and_origin_guards_enforced(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    tc, _settings, restarted = _build_client(fixture_env, tmp_path, allow_writes=True)

    # Missing CSRF header
    r1 = tc.post("/api/settings/apply", json={"changes": {"KNOWN_SIM": 0.52}})
    assert r1.status_code == 403
    assert r1.json() == {"detail": "csrf validation failed"}

    # Wrong CSRF header
    r2 = tc.post(
        "/api/settings/apply",
        json={"changes": {"KNOWN_SIM": 0.52}},
        headers={"X-CCTV-CSRF": "0"},
    )
    assert r2.status_code == 403
    assert r2.json() == {"detail": "csrf validation failed"}

    # Cross-origin Origin header
    r3 = tc.post(
        "/api/settings/apply",
        json={"changes": {"KNOWN_SIM": 0.52}},
        headers={"X-CCTV-CSRF": "1", "Origin": "https://evil.example"},
    )
    assert r3.status_code == 403
    assert r3.json() == {"detail": "csrf origin mismatch"}

    # Cross-origin Referer header
    r4 = tc.post(
        "/api/settings/apply",
        json={"changes": {"KNOWN_SIM": 0.52}},
        headers={"X-CCTV-CSRF": "1", "Referer": "https://evil.example/page"},
    )
    assert r4.status_code == 403
    assert r4.json() == {"detail": "csrf origin mismatch"}

    assert restarted == []

    # Same-origin Origin header succeeds
    r5 = tc.post(
        "/api/settings/apply",
        json={"changes": {"KNOWN_SIM": 0.52}},
        headers={"X-CCTV-CSRF": "1", "Origin": "http://testserver"},
    )
    assert r5.status_code == 200
    assert r5.json()["ok"] is True


def test_current_metadata_and_apply_happy_path(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    tc, settings, restarted = _build_client(fixture_env, tmp_path, allow_writes=True)

    cur = tc.get("/api/settings/current").json()
    assert cur["read_only"] is False
    assert cur["writes_enabled"] is True
    assert cur["settings_file"] == str(settings.settings_file)
    assert cur["store_version"] is None

    items = cur["settings"]
    assert len(items) == 34
    editable = [i for i in items if i["editable"] is True]
    readonly = [i for i in items if i["editable"] is False]
    assert len(editable) == 24
    assert len(readonly) == 10
    assert all(i["service"] is None for i in readonly)
    assert len([i for i in editable if i["service"] == "cctv-bot"]) == 12
    assert len([i for i in editable if i["service"] == "cctv-motion"]) == 12

    # Apply both bot and motion changes
    res = tc.post(
        "/api/settings/apply",
        json={"changes": {"PERSIST_POLL": 10, "KNOWN_SIM": 0.54}},
        headers={"X-CCTV-CSRF": "1"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    assert body["restarted"] == ["cctv-bot.service", "cctv-motion.service"]
    assert restarted == ["cctv-bot.service", "cctv-motion.service"]
    assert isinstance(body["backup_id"], str) and body["backup_id"]
    assert isinstance(body["audit_id"], str) and body["audit_id"]

    # GET /api/settings/current reflects file overrides
    after = tc.get("/api/settings/current").json()
    assert after["store_version"] == 1
    by_key = {i["key"]: i for i in after["settings"]}
    assert by_key["KNOWN_SIM"]["current"] == 0.54
    assert by_key["KNOWN_SIM"]["source"] == "file"
    assert by_key["PERSIST_POLL"]["current"] == 10
    assert by_key["PERSIST_POLL"]["source"] == "file"
    assert by_key["KNOWN_MARGIN"]["source"] == "default"


def test_apply_validation_errors_return_400(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    tc, _settings, restarted = _build_client(fixture_env, tmp_path, allow_writes=True)

    # Read-only key
    r1 = tc.post(
        "/api/settings/apply",
        json={"changes": {"ROI": [[0, 0]]}},
        headers={"X-CCTV-CSRF": "1"},
    )
    assert r1.status_code == 400
    assert r1.json()["detail"] == "validation failed"
    assert r1.json()["errors"][0]["key"] == "ROI"

    # Cross-field violation
    r2 = tc.post(
        "/api/settings/apply",
        json={"changes": {"KNOWN_SIM": 0.70}},
        headers={"X-CCTV-CSRF": "1"},
    )
    assert r2.status_code == 400
    assert r2.json()["detail"] == "validation failed"

    # Empty changes
    r3 = tc.post(
        "/api/settings/apply",
        json={"changes": {}},
        headers={"X-CCTV-CSRF": "1"},
    )
    assert r3.status_code == 400
    assert r3.json()["errors"][0]["key"] == "_all"
    assert restarted == []


def test_apply_health_failure_returns_502_and_rolls_back(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    tc, settings, restarted = _build_client(
        fixture_env,
        tmp_path,
        allow_writes=True,
        health_checker=lambda _u, _m: (False, "status.json stale"),
    )

    resp = tc.post(
        "/api/settings/apply",
        json={"changes": {"KNOWN_SIM": 0.55}},
        headers={"X-CCTV-CSRF": "1"},
    )
    assert resp.status_code == 502
    body = resp.json()
    assert body["detail"] == "apply failed; rolled back"
    assert body["rolled_back"] is True
    assert any("status.json stale" in e for e in body["errors"])
    assert not settings.settings_file.exists()
    assert restarted == ["cctv-bot.service", "cctv-bot.service"]

    hist = tc.get("/api/settings/history").json()["items"]
    assert len(hist) == 1
    assert hist[0]["result"] == "rolled_back"


def test_history_ordering_limit_and_rollback(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    tc, settings, _restarted = _build_client(fixture_env, tmp_path, allow_writes=True)

    r1 = tc.post(
        "/api/settings/apply",
        json={"changes": {"POPUP_W": 360}},
        headers={"X-CCTV-CSRF": "1"},
    )
    r2 = tc.post(
        "/api/settings/apply",
        json={"changes": {"POPUP_W": 400}},
        headers={"X-CCTV-CSRF": "1"},
    )
    assert r1.status_code == 200 and r2.status_code == 200

    # History ordering and limit clamp
    hist_all = tc.get("/api/settings/history", params={"limit": 999}).json()["items"]
    assert len(hist_all) == 2
    assert hist_all[0]["id"] == r2.json()["audit_id"]
    assert hist_all[1]["id"] == r1.json()["audit_id"]

    hist_one = tc.get("/api/settings/history", params={"limit": 0}).json()["items"]
    assert len(hist_one) == 1

    # Invalid / traversal backup returns 404
    rb_bad = tc.post(
        "/api/settings/rollback",
        json={"backup_id": "../secret"},
        headers={"X-CCTV-CSRF": "1"},
    )
    assert rb_bad.status_code == 404
    assert rb_bad.json() == {"detail": "backup not found"}

    # Rollback to backup before r2 restores POPUP_W=360
    rb_ok = tc.post(
        "/api/settings/rollback",
        json={"backup_id": r2.json()["backup_id"]},
        headers={"X-CCTV-CSRF": "1"},
    )
    assert rb_ok.status_code == 200
    assert rb_ok.json()["ok"] is True
    assert json.loads(settings.settings_file.read_text(encoding="utf-8"))["values"]["POPUP_W"] == 360

    # Rollback failure restores pre-rollback file and returns 502
    fail_store = SettingsStore(
        settings,
        restart_runner=lambda _u: (True, None),
        health_checker=lambda _u, _m: (False, "motion health timeout"),
    )
    tc.app.state.settings_store = fail_store
    rb_fail = tc.post(
        "/api/settings/rollback",
        json={"backup_id": r1.json()["backup_id"]},
        headers={"X-CCTV-CSRF": "1"},
    )
    assert rb_fail.status_code == 502
    assert rb_fail.json()["rolled_back"] is True
    assert json.loads(settings.settings_file.read_text(encoding="utf-8"))["values"]["POPUP_W"] == 360
