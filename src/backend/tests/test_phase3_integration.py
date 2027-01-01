"""Phase 3A end-to-end integration tests & frontend static audit (T28).

Covers:
- Live visit status (GET /api/status/visit): auth wall (401), active visit
  with stale event (stuck_warning=True, group/name from visit_group.json),
  active visit with fresh event (stuck_warning=False), closed visit
  (active=False), stale threshold clamp (60..86400), and missing/corrupt
  files (HTTP 200 safe defaults).
- TV Popup health (GET /api/addons/popup_tv/health): auth wall (401),
  mocked reachable response, 10 s cache hit (cached=True), cache expiry,
  mocked unreachable/timeout returning HTTP 200 reachable=False, and
  last_error / last_popup_at parsing from tv_events.jsonl.
- Person edit/delete active visit sync: PATCH writes updated match identity
  with visit_group_synced=True; DELETE writes admin downgrade marker
  (group="tidak_dikenal", name=None, src="match", fallback=False) with
  visit_group_synced=True; inactive visit writes nothing and returns False.
- Events tg_reason exposure: list & detail return exact suppression reason
  and None for sent rows when column exists, and HTTP 200 with tg_reason=None
  when the column is absent (pre-migration DB).
- Frontend Phase 3A static audit: api.js wiring & CSRF-guarded writes,
  overview.js / popup_tv.js / events.js / eventModal.js Phase 3A markers,
  100% EN/ID key parity across all 6 locale pairs, zero innerHTML assignments,
  zero external URLs (except SVG NS), zero inline scripts/handlers, zero
  deprecated Phase 1 labels, and node --check on all 28 JS modules.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import app.addons.popup_tv as popup_tv_mod
import app.routers.status as status_mod
from app.config import load_settings
from app.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[3]
REAL_FRONTEND_DIR = REPO_ROOT / "src" / "frontend"
MIGRATION_PHASE2B = REPO_ROOT / "docs" / "reference" / "migrations" / "phase2b.sql"

CSRF_HEADER = {"X-CCTV-CSRF": "1"}
WIB = timezone(timedelta(hours=7))
FIXED_NOW = datetime(2027, 1, 1, 2, 0, 0, tzinfo=WIB)


def _parse_locale_keys(path: Path) -> set[str]:
    """Extract all top-level string keys from a flat ES module locale dictionary."""
    text = path.read_text(encoding="utf-8")
    return set(re.findall(r'^\s*"([^"]+)"\s*:', text, flags=re.MULTILINE))


def _login(app: Any, password: str) -> TestClient:
    tc = TestClient(app)
    resp = tc.post("/api/login", json={"password": password})
    assert resp.status_code == 204
    return tc


def _reset_health_cache() -> None:
    popup_tv_mod._HEALTH_CACHE["base_url"] = None
    popup_tv_mod._HEALTH_CACHE["checked_mono"] = None
    popup_tv_mod._HEALTH_CACHE["result"] = None


def _insert_event(
    db_path: Path,
    *,
    detected_at: str,
    visit_id: int | None = None,
    match_person_id: int | None = None,
    match_name: str | None = None,
    match_category: str | None = None,
    enrolled_person_id: int | None = None,
    tg_status: str = "sent",
    tg_reason: str | None = None,
) -> int:
    conn = sqlite3.connect(db_path)
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(events)").fetchall()]
        if "tg_reason" in cols:
            cur = conn.execute(
                "INSERT INTO events "
                "(detected_at, visit_id, face_found, match_person_id, match_name, "
                "match_category, enrolled_person_id, tg_status, tg_reason) "
                "VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?)",
                (
                    detected_at,
                    visit_id,
                    match_person_id,
                    match_name,
                    match_category,
                    enrolled_person_id,
                    tg_status,
                    tg_reason,
                ),
            )
        else:
            cur = conn.execute(
                "INSERT INTO events "
                "(detected_at, visit_id, face_found, match_person_id, match_name, "
                "match_category, enrolled_person_id, tg_status) "
                "VALUES (?, ?, 1, ?, ?, ?, ?, ?)",
                (
                    detected_at,
                    visit_id,
                    match_person_id,
                    match_name,
                    match_category,
                    enrolled_person_id,
                    tg_status,
                ),
            )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def _apply_phase2b_migration(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(MIGRATION_PHASE2B.read_text(encoding="utf-8"))
        conn.commit()
    finally:
        conn.close()


def _build_app(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    *,
    extra_env: dict[str, str] | None = None,
) -> tuple[Any, Any]:
    env: dict[str, str] = {
        **fixture_env["env"],
        "CCTV_DASH_ALLOW_PEOPLE_WRITES": "1",
        "CCTV_DASH_DASHBOARD_AUDIT_FILE": str(tmp_path / "cfg" / "dashboard_audit.jsonl"),
        "CCTV_DASH_POPUP_CONFIG_FILE": str(tmp_path / "cfg" / "popup.json"),
        "CCTV_DASH_POPUP_AUDIT_FILE": str(tmp_path / "cfg" / "popup_audit.jsonl"),
        "CCTV_DASH_POPUP_BACKUP_DIR": str(tmp_path / "cfg" / "popup.backups"),
        "CCTV_DASH_PIPUP_URL": "http://127.0.0.1:19999",
        "CCTV_DASH_VISIT_STALE_SECONDS": "600",
    }
    if extra_env:
        env.update(extra_env)
    settings = load_settings(env)
    return create_app(settings), settings


def _write_active_visit(settings: Any, *, visit_id: int = 1798742061) -> None:
    settings.motion_events_path.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "ts": "2027-01-01 01:34:21",
                        "type": "visit_start",
                        "visit": visit_id,
                        "group": "tidak_dikenal",
                    }
                ),
                json.dumps(
                    {
                        "ts": "2027-01-01 01:59:50",
                        "type": "person",
                        "visit": visit_id,
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (settings.state_dir / "visit_group.json").write_text(
        json.dumps(
            {
                "visit": visit_id,
                "group": "teman",
                "name": "Ken",
                "src": "match",
                "fallback": False,
            }
        ),
        encoding="utf-8",
    )
    settings.bot_status_path.write_text(json.dumps({"presence": True}), encoding="utf-8")


# ---------------------------------------------------------------------------
# Live Visit Status (GET /api/status/visit)
# ---------------------------------------------------------------------------


def test_status_visit_auth_wall(fixture_env: dict[str, Any], tmp_path: Path) -> None:
    app, _settings = _build_app(fixture_env, tmp_path)
    assert TestClient(app).get("/api/status/visit").status_code == 401


def test_status_visit_active_stale_sets_stuck_warning(
    fixture_env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, settings = _build_app(fixture_env, tmp_path)
    tc = _login(app, fixture_env["password"])
    monkeypatch.setattr(status_mod, "_now_site_dt", lambda _s: FIXED_NOW)

    stale_ev_id = _insert_event(
        settings.db_path,
        detected_at="2027-01-01 01:45:00",
        visit_id=1798742061,
        tg_status="suppressed",
    )
    _write_active_visit(settings)

    resp = tc.get("/api/status/visit")
    assert resp.status_code == 200
    body = resp.json()
    assert body["active"] is True
    assert body["active_visit"] == 1798742061
    assert body["group"] == "teman"
    assert body["name"] == "Ken"
    assert body["last_person_age_s"] == 10.0
    assert body["presence_active"] is True
    assert body["last_event_id"] == stale_ev_id
    assert body["last_event_age_s"] == 900.0
    assert body["stale_after_s"] == 600
    assert body["stuck_warning"] is True


def test_status_visit_active_fresh_clears_stuck_warning(
    fixture_env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, settings = _build_app(fixture_env, tmp_path)
    tc = _login(app, fixture_env["password"])
    monkeypatch.setattr(status_mod, "_now_site_dt", lambda _s: FIXED_NOW)

    fresh_ev_id = _insert_event(
        settings.db_path,
        detected_at="2027-01-01 01:59:30",
        visit_id=1798742061,
        tg_status="sent",
    )
    _write_active_visit(settings)

    resp = tc.get("/api/status/visit")
    assert resp.status_code == 200
    body = resp.json()
    assert body["active"] is True
    assert body["last_event_id"] == fresh_ev_id
    assert body["last_event_age_s"] == 30.0
    assert body["stuck_warning"] is False


def test_status_visit_closed_returns_inactive(
    fixture_env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, settings = _build_app(fixture_env, tmp_path)
    tc = _login(app, fixture_env["password"])
    monkeypatch.setattr(status_mod, "_now_site_dt", lambda _s: FIXED_NOW)

    settings.motion_events_path.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "ts": "2027-01-01 01:34:21",
                        "type": "visit_start",
                        "visit": 1798742061,
                        "group": "teman",
                    }
                ),
                json.dumps(
                    {
                        "ts": "2027-01-01 01:59:55",
                        "type": "visit_end",
                        "visit": 1798742061,
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    settings.bot_status_path.write_text(json.dumps({"presence": False}), encoding="utf-8")

    resp = tc.get("/api/status/visit")
    assert resp.status_code == 200
    body = resp.json()
    assert body["active"] is False
    assert body["active_visit"] is None
    assert body["stuck_warning"] is False


def test_status_visit_missing_files_safe_defaults(
    fixture_env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, settings = _build_app(fixture_env, tmp_path)
    tc = _login(app, fixture_env["password"])
    monkeypatch.setattr(status_mod, "_now_site_dt", lambda _s: FIXED_NOW)

    for p in (
        settings.motion_events_path,
        settings.state_dir / "visit_group.json",
        settings.bot_status_path,
    ):
        if p.exists():
            p.unlink()

    resp = tc.get("/api/status/visit")
    assert resp.status_code == 200
    body = resp.json()
    assert body["active"] is False
    assert body["group"] is None
    assert body["name"] is None
    assert body["presence_active"] is False
    assert body["stuck_warning"] is False


def test_status_visit_corrupt_files_safe_defaults(
    fixture_env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, settings = _build_app(fixture_env, tmp_path)
    tc = _login(app, fixture_env["password"])
    monkeypatch.setattr(status_mod, "_now_site_dt", lambda _s: FIXED_NOW)

    settings.motion_events_path.write_text("{bad json\nnot json at all\n", encoding="utf-8")
    (settings.state_dir / "visit_group.json").write_text("{corrupt", encoding="utf-8")
    settings.bot_status_path.write_text("[1,2,3]", encoding="utf-8")

    resp = tc.get("/api/status/visit")
    assert resp.status_code == 200
    body = resp.json()
    assert body["active"] is False
    assert body["presence_active"] is False
    assert body["stuck_warning"] is False


def test_status_visit_stale_seconds_clamped(
    fixture_env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(status_mod, "_now_site_dt", lambda _s: FIXED_NOW)

    app_low, _ = _build_app(
        fixture_env, tmp_path / "low", extra_env={"CCTV_DASH_VISIT_STALE_SECONDS": "10"}
    )
    assert _login(app_low, fixture_env["password"]).get("/api/status/visit").json()["stale_after_s"] == 60

    app_high, _ = _build_app(
        fixture_env, tmp_path / "high", extra_env={"CCTV_DASH_VISIT_STALE_SECONDS": "999999"}
    )
    assert _login(app_high, fixture_env["password"]).get("/api/status/visit").json()["stale_after_s"] == 86400


# ---------------------------------------------------------------------------
# TV Popup Health (GET /api/addons/popup_tv/health)
# ---------------------------------------------------------------------------


def test_popup_health_auth_wall(fixture_env: dict[str, Any], tmp_path: Path) -> None:
    _reset_health_cache()
    app, _settings = _build_app(fixture_env, tmp_path)
    assert TestClient(app).get("/api/addons/popup_tv/health").status_code == 401


def test_popup_health_reachable_fields(
    fixture_env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_health_cache()
    app, _settings = _build_app(fixture_env, tmp_path)
    tc = _login(app, fixture_env["password"])
    monkeypatch.setattr(popup_tv_mod, "_health_monotonic", lambda: 100.0)

    async def fake_ok(_base_url: str, timeout: float = 2.0) -> dict[str, Any]:
        assert timeout <= 2.0
        return {
            "screenOn": True,
            "dreaming": False,
            "visible": True,
            "lastPopup": {"id": "cctv"},
        }

    monkeypatch.setattr(popup_tv_mod, "_probe_pipup_state", fake_ok)
    resp = tc.get("/api/addons/popup_tv/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["reachable"] is True
    assert body["screen_on"] is True
    assert body["dreaming"] is False
    assert body["visible"] is True
    assert body["popup_id"] == "cctv"
    assert body["cached"] is False
    _reset_health_cache()


def test_popup_health_cache_hit_within_10s(
    fixture_env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_health_cache()
    app, _settings = _build_app(fixture_env, tmp_path)
    tc = _login(app, fixture_env["password"])
    clock = {"mono": 200.0}
    calls = {"count": 0}
    monkeypatch.setattr(popup_tv_mod, "_health_monotonic", lambda: clock["mono"])

    async def fake_ok(_base_url: str, timeout: float = 2.0) -> dict[str, Any]:
        calls["count"] += 1
        return {"screenOn": True, "dreaming": False, "visible": False, "lastPopup": {"id": "cctv"}}

    monkeypatch.setattr(popup_tv_mod, "_probe_pipup_state", fake_ok)

    assert tc.get("/api/addons/popup_tv/health").json()["cached"] is False
    clock["mono"] = 209.5
    r2 = tc.get("/api/addons/popup_tv/health")
    assert r2.status_code == 200
    assert r2.json()["cached"] is True
    assert calls["count"] == 1
    _reset_health_cache()


def test_popup_health_cache_expires_after_10s(
    fixture_env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_health_cache()
    app, _settings = _build_app(fixture_env, tmp_path)
    tc = _login(app, fixture_env["password"])
    clock = {"mono": 300.0}
    calls = {"count": 0}
    monkeypatch.setattr(popup_tv_mod, "_health_monotonic", lambda: clock["mono"])

    async def fake_ok(_base_url: str, timeout: float = 2.0) -> dict[str, Any]:
        calls["count"] += 1
        return {"screenOn": True, "dreaming": False, "visible": True}

    monkeypatch.setattr(popup_tv_mod, "_probe_pipup_state", fake_ok)

    assert tc.get("/api/addons/popup_tv/health").json()["cached"] is False
    clock["mono"] = 310.5
    assert tc.get("/api/addons/popup_tv/health").json()["cached"] is False
    assert calls["count"] == 2
    _reset_health_cache()


def test_popup_health_unreachable_returns_200(
    fixture_env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_health_cache()
    app, _settings = _build_app(fixture_env, tmp_path)
    tc = _login(app, fixture_env["password"])
    monkeypatch.setattr(popup_tv_mod, "_health_monotonic", lambda: 400.0)

    async def fake_timeout(_base_url: str, timeout: float = 2.0) -> dict[str, Any]:
        raise TimeoutError("PiPup timed out")

    monkeypatch.setattr(popup_tv_mod, "_probe_pipup_state", fake_timeout)

    resp = tc.get("/api/addons/popup_tv/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["reachable"] is False
    assert body["screen_on"] is None
    assert body["cached"] is False
    _reset_health_cache()


def test_popup_health_parses_last_error_and_last_popup_at(
    fixture_env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_health_cache()
    app, settings = _build_app(fixture_env, tmp_path)
    tc = _login(app, fixture_env["password"])
    monkeypatch.setattr(popup_tv_mod, "_health_monotonic", lambda: 500.0)

    (settings.motion_logs_dir / "tv_events.jsonl").write_text(
        "\n".join(
            [
                json.dumps({"ts": "2027-01-01 01:10:00", "type": "popup_notify", "code": 200}),
                json.dumps(
                    {
                        "ts": "2027-01-01 01:12:00",
                        "type": "tv_unreachable",
                        "message": "connect timeout",
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    async def fake_fail(_base_url: str, timeout: float = 2.0) -> dict[str, Any]:
        raise OSError("network down")

    monkeypatch.setattr(popup_tv_mod, "_probe_pipup_state", fake_fail)

    body = tc.get("/api/addons/popup_tv/health").json()
    assert body["reachable"] is False
    assert body["last_popup_at"] == "2027-01-01 01:10:00"
    assert body["last_error"] == {
        "ts": "2027-01-01 01:12:00",
        "type": "tv_unreachable",
        "message": "connect timeout",
    }
    _reset_health_cache()


def test_popup_health_missing_tv_events_safe(
    fixture_env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _reset_health_cache()
    app, settings = _build_app(fixture_env, tmp_path)
    tc = _login(app, fixture_env["password"])
    monkeypatch.setattr(popup_tv_mod, "_health_monotonic", lambda: 600.0)
    tv_log = settings.motion_logs_dir / "tv_events.jsonl"
    if tv_log.exists():
        tv_log.unlink()

    async def fake_ok(_base_url: str, timeout: float = 2.0) -> dict[str, Any]:
        return {"screenOn": True, "dreaming": False, "visible": False}

    monkeypatch.setattr(popup_tv_mod, "_probe_pipup_state", fake_ok)

    body = tc.get("/api/addons/popup_tv/health").json()
    assert body["reachable"] is True
    assert body["last_error"] is None
    assert body["last_popup_at"] is None
    _reset_health_cache()


# ---------------------------------------------------------------------------
# Person Edit/Delete Active Visit Sync
# ---------------------------------------------------------------------------


def test_person_edit_active_visit_syncs_visit_group(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    app, settings = _build_app(fixture_env, tmp_path)
    _apply_phase2b_migration(settings.db_path)
    tc = _login(app, fixture_env["password"])

    now_s = datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")
    active_visit = 2000123456
    _insert_event(
        settings.db_path,
        detected_at=now_s,
        visit_id=active_visit,
        match_person_id=1,
        match_name="Alice",
        match_category="keluarga",
    )
    settings.motion_events_path.write_text(
        json.dumps({"ts": now_s, "type": "person", "visit": active_visit}) + "\n",
        encoding="utf-8",
    )

    resp = tc.patch(
        "/api/persons/1",
        json={"name": "Alice Updated", "category": "teman"},
        headers=CSRF_HEADER,
    )
    assert resp.status_code == 200
    assert resp.json()["visit_group_synced"] is True
    vg = json.loads((settings.state_dir / "visit_group.json").read_text(encoding="utf-8"))
    assert vg["visit"] == active_visit
    assert vg["group"] == "teman"
    assert vg["name"] == "Alice Updated"
    assert vg["src"] == "match"
    assert vg["fallback"] is False


def test_person_delete_active_visit_writes_downgrade_marker(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    app, settings = _build_app(fixture_env, tmp_path)
    _apply_phase2b_migration(settings.db_path)
    tc = _login(app, fixture_env["password"])

    now_s = datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")
    active_visit = 2000123457
    _insert_event(
        settings.db_path,
        detected_at=now_s,
        visit_id=active_visit,
        match_person_id=1,
        match_name="Alice",
        match_category="keluarga",
    )
    settings.motion_events_path.write_text(
        json.dumps({"ts": now_s, "type": "person", "visit": active_visit}) + "\n",
        encoding="utf-8",
    )

    resp = tc.delete(
        "/api/persons/1",
        params={"confirm_name": "Alice"},
        headers=CSRF_HEADER,
    )
    assert resp.status_code == 200
    assert resp.json()["visit_group_synced"] is True
    vg = json.loads((settings.state_dir / "visit_group.json").read_text(encoding="utf-8"))
    assert vg["visit"] == active_visit
    assert vg["group"] == "tidak_dikenal"
    assert vg["name"] is None
    assert vg["src"] == "match"
    assert vg["fallback"] is False


def test_person_edit_inactive_visit_does_not_write(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    app, settings = _build_app(fixture_env, tmp_path)
    _apply_phase2b_migration(settings.db_path)
    tc = _login(app, fixture_env["password"])

    stale_s = (datetime.now(WIB) - timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M:%S")
    settings.motion_events_path.write_text(
        json.dumps({"ts": stale_s, "type": "person", "visit": 2000999999}) + "\n",
        encoding="utf-8",
    )

    resp = tc.patch("/api/persons/2", json={"name": "Bob Updated"}, headers=CSRF_HEADER)
    assert resp.status_code == 200
    assert resp.json()["visit_group_synced"] is False
    assert not (settings.state_dir / "visit_group.json").exists()


def test_person_delete_inactive_visit_does_not_write(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    app, settings = _build_app(fixture_env, tmp_path)
    _apply_phase2b_migration(settings.db_path)
    tc = _login(app, fixture_env["password"])

    stale_s = (datetime.now(WIB) - timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M:%S")
    settings.motion_events_path.write_text(
        json.dumps({"ts": stale_s, "type": "person", "visit": 2000999998}) + "\n",
        encoding="utf-8",
    )

    resp = tc.delete(
        "/api/persons/2", params={"confirm_name": "Bob"}, headers=CSRF_HEADER
    )
    assert resp.status_code == 200
    assert resp.json()["visit_group_synced"] is False
    assert not (settings.state_dir / "visit_group.json").exists()


# ---------------------------------------------------------------------------
# Events tg_reason Exposure
# ---------------------------------------------------------------------------


def test_events_tg_reason_absent_column_list_and_detail(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    app, settings = _build_app(fixture_env, tmp_path)
    tc = _login(app, fixture_env["password"])
    now_s = datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")

    pre_id = _insert_event(
        settings.db_path, detected_at=now_s, visit_id=3001, tg_status="suppressed"
    )
    r_list = tc.get("/api/events?limit=10")
    assert r_list.status_code == 200
    item = next(i for i in r_list.json()["items"] if i["id"] == pre_id)
    assert item["tg_reason"] is None

    r_detail = tc.get(f"/api/events/{pre_id}")
    assert r_detail.status_code == 200
    assert r_detail.json()["tg_reason"] is None


@pytest.mark.parametrize(
    ("tg_status", "reason"),
    [
        ("suppressed", "unknown_repeat_wait"),
        ("suppressed", "unknown_burst_cap"),
        ("suppressed", "suggest_repeat"),
        ("sent", None),
    ],
)
def test_events_tg_reason_present_column_suppressed_and_sent(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    tg_status: str,
    reason: str | None,
) -> None:
    app, settings = _build_app(fixture_env, tmp_path)
    conn = sqlite3.connect(settings.db_path)
    try:
        conn.execute("ALTER TABLE events ADD COLUMN tg_reason TEXT")
        conn.commit()
    finally:
        conn.close()

    tc = _login(app, fixture_env["password"])
    now_s = datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")
    ev_id = _insert_event(
        settings.db_path,
        detected_at=now_s,
        visit_id=3010,
        tg_status=tg_status,
        tg_reason=reason,
    )

    r_list = tc.get("/api/events?limit=10")
    assert r_list.status_code == 200
    item = next(i for i in r_list.json()["items"] if i["id"] == ev_id)
    assert item["tg_reason"] == reason

    r_detail = tc.get(f"/api/events/{ev_id}")
    assert r_detail.status_code == 200
    assert r_detail.json()["tg_reason"] == reason


# ---------------------------------------------------------------------------
# Frontend Phase 3A Static Audit
# ---------------------------------------------------------------------------


def test_frontend_phase3a_api_and_csrf_wiring() -> None:
    api_js = (REAL_FRONTEND_DIR / "js" / "api.js").read_text(encoding="utf-8")
    assert 'request("/api/status/visit")' in api_js
    assert 'request(fresh ? "/api/addons/popup_tv/health?fresh=1" : "/api/addons/popup_tv/health")' in api_js
    assert "function postWithCsrf(" in api_js
    assert "function patchWithCsrf(" in api_js
    assert "function deleteWithCsrf(" in api_js
    assert "X-CCTV-CSRF" in api_js


def test_frontend_phase3a_ui_markers() -> None:
    overview_js = (REAL_FRONTEND_DIR / "js" / "views" / "overview.js").read_text(encoding="utf-8")
    assert "api.statusVisit()" in overview_js
    assert "stuck_warning" in overview_js

    popup_js = (REAL_FRONTEND_DIR / "js" / "addons" / "popup_tv.js").read_text(encoding="utf-8")
    assert "api.addonPopupHealth({ fresh: force === true })" in popup_js

    events_js = (REAL_FRONTEND_DIR / "js" / "views" / "events.js").read_text(encoding="utf-8")
    modal_js = (REAL_FRONTEND_DIR / "js" / "components" / "eventModal.js").read_text(encoding="utf-8")
    assert "tgReasonBadge(" in events_js
    assert "ev.tg_reason" in events_js
    assert "tgReasonBadge(" in modal_js
    assert "ev.tg_reason" in modal_js


def test_frontend_phase3a_i18n_parity_all_6_pairs() -> None:
    locales_dir = REAL_FRONTEND_DIR / "js" / "locales"
    addons_dir = REAL_FRONTEND_DIR / "js" / "addons"
    for en_path, id_path in (
        (locales_dir / "en.js", locales_dir / "id.js"),
        (locales_dir / "config.en.js", locales_dir / "config.id.js"),
        (locales_dir / "overview.en.js", locales_dir / "overview.id.js"),
        (locales_dir / "camera.en.js", locales_dir / "camera.id.js"),
        (locales_dir / "people.en.js", locales_dir / "people.id.js"),
        (addons_dir / "popup_tv.en.js", addons_dir / "popup_tv.id.js"),
    ):
        en_keys = _parse_locale_keys(en_path)
        id_keys = _parse_locale_keys(id_path)
        assert en_keys, f"No keys parsed from {en_path.name}"
        assert en_keys == id_keys, (
            f"Locale mismatch in {en_path.name} vs {id_path.name}: "
            f"only_en={sorted(en_keys - id_keys)}, only_id={sorted(id_keys - en_keys)}"
        )


def test_frontend_phase3a_csp_no_innerhtml_and_node_check() -> None:
    banned_strings = (
        "readonlyPill",
        "Read-Only Mode (Phase 1)",
        "Mode Baca-Saja (Fase 1)",
        "login-readonly-note",
    )
    allowed_ns = "http://www.w3.org/2000/svg"
    inner_html_re = re.compile(r"\.innerHTML\s*=")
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
        for banned in banned_strings:
            assert banned not in content, f"Deprecated string {banned!r} found in {rel}"
        assert not inner_html_re.search(content), f"innerHTML assignment found in {rel}"
        assert not external_attr_re.search(content), f"External src/href/url in {rel}"
        for match in raw_http_re.findall(content):
            assert match == allowed_ns, f"External URL {match!r} in {rel}"
        if file_path.suffix.lower() in {".html", ".svg"}:
            assert not inline_script_re.search(content), f"Inline <script> in {rel}"
            assert not inline_handler_re.search(content), f"Inline on*= in {rel}"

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
