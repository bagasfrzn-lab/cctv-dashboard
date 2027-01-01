"""Phase 3A tests for GET /api/status/visit and GET /api/addons/popup_tv/health (T24)."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.addons import popup_tv
from app.config import load_settings
from app.main import create_app
from app.routers import status as status_router

WIB_TZ = timezone(timedelta(hours=7))
NOW_DT = datetime(2027, 1, 1, 2, 17, 2, tzinfo=WIB_TZ)
EXPECTED_VISIT_KEYS = {
    "active",
    "active_visit",
    "visit_started_at",
    "last_person_at",
    "last_person_age_s",
    "group",
    "name",
    "presence_active",
    "last_event_id",
    "last_event_at",
    "last_event_age_s",
    "stale_after_s",
    "stuck_warning",
}
EXPECTED_HEALTH_KEYS = {
    "target_id",
    "target_name",
    "url",
    "reachable",
    "screen_on",
    "dreaming",
    "visible",
    "popup_id",
    "checked_at",
    "cached",
    "last_error",
    "last_error_active",
    "last_popup_at",
}


@pytest.fixture(autouse=True)
def _reset_popup_health_cache() -> None:
    popup_tv._HEALTH_CACHE["base_url"] = None
    popup_tv._HEALTH_CACHE["checked_mono"] = None
    popup_tv._HEALTH_CACHE["result"] = None


def _make_auth_client(env: dict[str, Any], password: str) -> TestClient:
    app = create_app(load_settings(env))
    tc = TestClient(app)
    resp = tc.post("/api/login", json={"password": password})
    assert resp.status_code == 204
    return tc


def _set_latest_event_time(db_path: Path, detected_at: str) -> int:
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute("SELECT id FROM events ORDER BY id DESC LIMIT 1").fetchone()
        assert row is not None
        event_id = int(row[0])
        conn.execute(
            "UPDATE events SET detected_at = ? WHERE id = ?",
            (detected_at, event_id),
        )
        conn.commit()
        return event_id
    finally:
        conn.close()


def _write_jsonl(path: Path, rows: list[dict[str, Any] | str]) -> None:
    lines: list[str] = []
    for item in rows:
        lines.append(item if isinstance(item, str) else json.dumps(item))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Config clamping & overrides
# ---------------------------------------------------------------------------


def test_visit_stale_seconds_clamping_and_bot_status_override(
    fixture_env: dict[str, Any],
    tmp_path: Path,
) -> None:
    base_env = dict(fixture_env["env"])

    assert load_settings(base_env).visit_stale_seconds == 600
    assert load_settings({**base_env, "CCTV_DASH_VISIT_STALE_SECONDS": "10"}).visit_stale_seconds == 60
    assert (
        load_settings({**base_env, "CCTV_DASH_VISIT_STALE_SECONDS": "999999"}).visit_stale_seconds
        == 86400
    )
    assert (
        load_settings({**base_env, "CCTV_DASH_VISIT_STALE_SECONDS": "not-an-int"}).visit_stale_seconds
        == 600
    )
    assert load_settings({**base_env, "CCTV_DASH_VISIT_STALE_SECONDS": "900"}).visit_stale_seconds == 900

    custom_status = tmp_path / "custom_status.json"
    settings = load_settings({**base_env, "CCTV_DASH_BOT_STATUS_FILE": str(custom_status)})
    assert settings.bot_status_path == custom_status


# ---------------------------------------------------------------------------
# GET /api/status/visit
# ---------------------------------------------------------------------------


def test_visit_status_requires_auth(client: TestClient) -> None:
    resp = client.get("/api/status/visit")
    assert resp.status_code == 401


def test_visit_status_active_stale_triggers_stuck_warning(
    fixture_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(status_router, "_now_site_dt", lambda _s: NOW_DT)

    started_at = (NOW_DT - timedelta(seconds=120)).strftime("%Y-%m-%d %H:%M:%S")
    last_person_at = (NOW_DT - timedelta(seconds=12)).strftime("%Y-%m-%d %H:%M:%S")
    stale_event_at = (NOW_DT - timedelta(seconds=901)).strftime("%Y-%m-%d %H:%M:%S")

    events_path = fixture_env["motion_logs_dir"] / "events.jsonl"
    _write_jsonl(
        events_path,
        [
            "{not valid json",
            {"type": "visit_start", "visit": 1798742061, "group": "tidak_dikenal", "ts": started_at},
            {"type": "person", "visit": 1798742061, "group": "tidak_dikenal", "ts": last_person_at},
        ],
    )
    (fixture_env["state_dir"] / "visit_group.json").write_text(
        json.dumps(
            {
                "visit": 1798742061,
                "group": "teman",
                "name": "Ken",
                "src": "match",
                "fallback": False,
            }
        ),
        encoding="utf-8",
    )
    (fixture_env["bot_logs_dir"] / "status.json").write_text(
        json.dumps({"presence": 1}),
        encoding="utf-8",
    )
    ev_id = _set_latest_event_time(fixture_env["db_path"], stale_event_at)

    tc = _make_auth_client(fixture_env["env"], fixture_env["password"])
    resp = tc.get("/api/status/visit")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == EXPECTED_VISIT_KEYS
    assert body["active"] is True
    assert body["active_visit"] == 1798742061
    assert body["visit_started_at"] == started_at
    assert body["last_person_at"] == last_person_at
    assert body["last_person_age_s"] == 12.0
    assert body["group"] == "teman"
    assert body["name"] == "Ken"
    assert body["presence_active"] is True
    assert body["last_event_id"] == ev_id
    assert body["last_event_at"] == stale_event_at
    assert body["last_event_age_s"] == 901.0
    assert body["stale_after_s"] == 600
    assert body["stuck_warning"] is True


def test_visit_status_active_with_fresh_event_no_warning(
    fixture_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(status_router, "_now_site_dt", lambda _s: NOW_DT)

    started_at = (NOW_DT - timedelta(seconds=30)).strftime("%Y-%m-%d %H:%M:%S")
    last_person_at = (NOW_DT - timedelta(seconds=5)).strftime("%Y-%m-%d %H:%M:%S")
    fresh_event_at = (NOW_DT - timedelta(seconds=45)).strftime("%Y-%m-%d %H:%M:%S")

    events_path = fixture_env["motion_logs_dir"] / "events.jsonl"
    _write_jsonl(
        events_path,
        [
            {"type": "visit_start", "visit": 55, "group": "keluarga", "ts": started_at},
            {"type": "person", "visit": 55, "group": "keluarga", "ts": last_person_at},
        ],
    )
    (fixture_env["bot_logs_dir"] / "status.json").write_text(
        json.dumps({"presence": True}),
        encoding="utf-8",
    )
    _set_latest_event_time(fixture_env["db_path"], fresh_event_at)

    tc = _make_auth_client(fixture_env["env"], fixture_env["password"])
    resp = tc.get("/api/status/visit")
    assert resp.status_code == 200
    body = resp.json()
    assert body["active"] is True
    assert body["group"] == "keluarga"
    assert body["name"] is None
    assert body["last_event_age_s"] == 45.0
    assert body["stuck_warning"] is False


def test_visit_status_closed_visit_is_inactive(
    fixture_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(status_router, "_now_site_dt", lambda _s: NOW_DT)

    events_path = fixture_env["motion_logs_dir"] / "events.jsonl"
    _write_jsonl(
        events_path,
        [
            {
                "type": "visit_start",
                "visit": 9001,
                "group": "teman",
                "ts": (NOW_DT - timedelta(seconds=40)).strftime("%Y-%m-%d %H:%M:%S"),
            },
            {
                "type": "person",
                "visit": 9001,
                "group": "teman",
                "ts": (NOW_DT - timedelta(seconds=5)).strftime("%Y-%m-%d %H:%M:%S"),
            },
            {
                "type": "visit_end",
                "visit": 9001,
                "group": "teman",
                "ts": (NOW_DT - timedelta(seconds=2)).strftime("%Y-%m-%d %H:%M:%S"),
            },
        ],
    )
    (fixture_env["bot_logs_dir"] / "status.json").write_text(
        json.dumps({"presence": 0}),
        encoding="utf-8",
    )
    _set_latest_event_time(
        fixture_env["db_path"],
        (NOW_DT - timedelta(seconds=900)).strftime("%Y-%m-%d %H:%M:%S"),
    )

    tc = _make_auth_client(fixture_env["env"], fixture_env["password"])
    body = tc.get("/api/status/visit").json()
    assert body["active"] is False
    assert body["active_visit"] is None
    assert body["visit_started_at"] is None
    assert body["last_person_at"] is None
    assert body["last_person_age_s"] is None
    assert body["group"] is None
    assert body["name"] is None
    assert body["presence_active"] is False
    assert body["stuck_warning"] is False


def test_visit_status_presence_active_with_stale_event_warns(
    fixture_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(status_router, "_now_site_dt", lambda _s: NOW_DT)

    # No active visit in motion logs, but bot presence is still truthy.
    (fixture_env["motion_logs_dir"] / "events.jsonl").unlink()
    (fixture_env["bot_logs_dir"] / "status.json").write_text(
        json.dumps({"presence": 1}),
        encoding="utf-8",
    )
    _set_latest_event_time(
        fixture_env["db_path"],
        (NOW_DT - timedelta(seconds=700)).strftime("%Y-%m-%d %H:%M:%S"),
    )

    tc = _make_auth_client(fixture_env["env"], fixture_env["password"])
    body = tc.get("/api/status/visit").json()
    assert body["active"] is False
    assert body["presence_active"] is True
    assert body["stuck_warning"] is True


def test_visit_status_stale_person_line_is_inactive(
    fixture_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(status_router, "_now_site_dt", lambda _s: NOW_DT)

    _write_jsonl(
        fixture_env["motion_logs_dir"] / "events.jsonl",
        [
            {
                "type": "visit_start",
                "visit": 123,
                "group": "teman",
                "ts": (NOW_DT - timedelta(seconds=60)).strftime("%Y-%m-%d %H:%M:%S"),
            },
            {
                "type": "person",
                "visit": 123,
                "group": "teman",
                "ts": (NOW_DT - timedelta(seconds=25)).strftime("%Y-%m-%d %H:%M:%S"),
            },
        ],
    )
    (fixture_env["bot_logs_dir"] / "status.json").write_text(
        json.dumps({"presence": 0}),
        encoding="utf-8",
    )

    tc = _make_auth_client(fixture_env["env"], fixture_env["password"])
    body = tc.get("/api/status/visit").json()
    assert body["active"] is False
    assert body["active_visit"] is None


def test_visit_status_missing_and_corrupt_files_safe_defaults(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(status_router, "_now_site_dt", lambda _s: NOW_DT)

    env = dict(fixture_env["env"])
    corrupt_events = tmp_path / "corrupt_events.jsonl"
    corrupt_events.write_text("{bad json\n[]\n\n", encoding="utf-8")
    corrupt_status = tmp_path / "corrupt_status.json"
    corrupt_status.write_text("{not-json", encoding="utf-8")
    empty_state = tmp_path / "empty_state"
    empty_state.mkdir()
    (empty_state / "visit_group.json").write_text("corrupt", encoding="utf-8")

    env.update(
        {
            "CCTV_DASH_MOTION_EVENTS": str(corrupt_events),
            "CCTV_DASH_BOT_STATUS_FILE": str(corrupt_status),
            "CCTV_DASH_STATE": str(empty_state),
            "CCTV_DASH_DB": str(tmp_path / "missing.sqlite"),
        }
    )

    tc = _make_auth_client(env, fixture_env["password"])
    resp = tc.get("/api/status/visit")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == EXPECTED_VISIT_KEYS
    assert body == {
        "active": False,
        "active_visit": None,
        "visit_started_at": None,
        "last_person_at": None,
        "last_person_age_s": None,
        "group": None,
        "name": None,
        "presence_active": False,
        "last_event_id": None,
        "last_event_at": None,
        "last_event_age_s": None,
        "stale_after_s": 600,
        "stuck_warning": False,
    }


def test_visit_status_supports_epoch_ts_and_tail_cap(
    fixture_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(status_router, "_now_site_dt", lambda _s: NOW_DT)
    now_epoch = NOW_DT.timestamp()

    events_path = fixture_env["motion_logs_dir"] / "events.jsonl"
    # Prepend > 260 KB of old filler lines so tail-read skips them.
    filler = (json.dumps({"type": "poll", "pad": "x" * 200}) + "\n") * 1400
    active_lines = "\n".join(
        [
            json.dumps({"type": "visit_start", "visit": 777, "group": "service", "ts": now_epoch - 30}),
            json.dumps({"type": "person", "visit": 777, "group": "service", "ts": now_epoch - 4}),
        ]
    )
    events_path.write_text(filler + active_lines + "\n", encoding="utf-8")

    tc = _make_auth_client(fixture_env["env"], fixture_env["password"])
    body = tc.get("/api/status/visit").json()
    assert body["active"] is True
    assert body["active_visit"] == 777
    assert body["group"] == "service"
    assert body["last_person_age_s"] == 4.0


# ---------------------------------------------------------------------------
# GET /api/addons/popup_tv/health
# ---------------------------------------------------------------------------


def test_popup_health_requires_auth(client: TestClient) -> None:
    resp = client.get("/api/addons/popup_tv/health")
    assert resp.status_code == 401


def test_popup_health_reachable_and_10s_cache(
    fixture_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, float]] = []
    clock = {"mono": 100.0}

    async def fake_probe(base_url: str, timeout: float = 2.0) -> dict[str, Any]:
        calls.append((base_url, timeout))
        return {
            "screenOn": True,
            "dreaming": False,
            "visible": True,
            "lastPopup": {"id": "cctv", "duration": 30},
        }

    monkeypatch.setattr(popup_tv, "_probe_pipup_state", fake_probe)
    monkeypatch.setattr(popup_tv, "_health_monotonic", lambda: clock["mono"])

    _write_jsonl(
        fixture_env["motion_logs_dir"] / "tv_events.jsonl",
        [
            {"type": "popup_notify", "group": "teman", "code": 200, "ts": "2026-12-31 22:09:06"},
            {"type": "tv_state", "mediaError": None, "ts": "2026-12-31 22:09:07"},
        ],
    )

    tc = _make_auth_client(fixture_env["env"], fixture_env["password"])

    r1 = tc.get("/api/addons/popup_tv/health")
    assert r1.status_code == 200
    b1 = r1.json()
    assert set(b1.keys()) == EXPECTED_HEALTH_KEYS
    assert b1["reachable"] is True
    assert b1["screen_on"] is True
    assert b1["dreaming"] is False
    assert b1["visible"] is True
    assert b1["popup_id"] == "cctv"
    assert b1["cached"] is False
    assert b1["last_error"] is None
    assert b1["last_error_active"] is False
    assert b1["last_popup_at"] == "2026-12-31 22:09:06"
    assert len(calls) == 1
    assert calls[0][1] <= 2.0

    # Within 10 s -> cache hit, no extra probe call.
    clock["mono"] = 109.5
    r2 = tc.get("/api/addons/popup_tv/health")
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["cached"] is True
    assert b2["reachable"] is True
    assert len(calls) == 1

    # Past 10 s -> re-probe.
    clock["mono"] = 110.5
    r3 = tc.get("/api/addons/popup_tv/health")
    assert r3.status_code == 200
    b3 = r3.json()
    assert b3["cached"] is False
    assert len(calls) == 2


def test_popup_health_unreachable_and_timeout_degrade_gracefully(
    fixture_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_timeout(base_url: str, timeout: float = 2.0) -> dict[str, Any]:
        raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(popup_tv, "_probe_pipup_state", fake_timeout)
    _write_jsonl(
        fixture_env["motion_logs_dir"] / "tv_events.jsonl",
        [
            {"type": "popup_notify", "group": "keluarga", "ts": "2026-12-31 21:00:00"},
            {"type": "tv_unreachable", "err": "connect timeout", "ts": "2026-12-31 21:05:00"},
        ],
    )

    tc = _make_auth_client(fixture_env["env"], fixture_env["password"])
    resp = tc.get("/api/addons/popup_tv/health")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == EXPECTED_HEALTH_KEYS
    assert body["reachable"] is False
    assert body["screen_on"] is None
    assert body["dreaming"] is None
    assert body["visible"] is None
    assert body["popup_id"] is None
    assert body["cached"] is False
    assert body["last_popup_at"] == "2026-12-31 21:00:00"
    assert body["last_error"] == {
        "ts": "2026-12-31 21:05:00",
        "type": "tv_unreachable",
        "message": "connect timeout",
    }
    assert body["last_error_active"] is True


def test_popup_health_media_error_and_missing_corrupt_logs(
    fixture_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_probe(base_url: str, timeout: float = 2.0) -> dict[str, Any]:
        return {"screenOn": False, "dreaming": True, "visible": False, "popups": [{"id": "live"}]}

    monkeypatch.setattr(popup_tv, "_probe_pipup_state", fake_probe)

    tv_log = fixture_env["motion_logs_dir"] / "tv_events.jsonl"
    _write_jsonl(
        tv_log,
        [
            "not json at all",
            {"type": "tv_unreachable", "err": "old error", "ts": "2026-12-31 20:00:00"},
            {"type": "popup_notify", "group": "teman", "ts": "2026-12-31 22:00:00"},
            {"type": "tv_state", "mediaError": "decode failed", "ts": "2026-12-31 22:01:00"},
            {"type": "tv_state", "mediaError": None, "ts": "2026-12-31 22:02:00"},
        ],
    )

    tc = _make_auth_client(fixture_env["env"], fixture_env["password"])
    body = tc.get("/api/addons/popup_tv/health").json()
    assert body["reachable"] is True
    assert body["screen_on"] is False
    assert body["dreaming"] is True
    assert body["visible"] is False
    assert body["popup_id"] == "live"
    assert body["last_popup_at"] == "2026-12-31 22:00:00"
    assert body["last_error"] == {
        "ts": "2026-12-31 22:01:00",
        "type": "tv_state",
        "message": "decode failed",
    }
    assert body["last_error_active"] is False

    # Missing log file still returns 200 with nulls.
    tv_log.unlink()
    popup_tv._HEALTH_CACHE["result"] = None
    body2 = tc.get("/api/addons/popup_tv/health").json()
    assert body2["last_error"] is None
    assert body2["last_error_active"] is False
    assert body2["last_popup_at"] is None


def test_popup_health_invalid_provider_url_returns_200(
    fixture_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = {"count": 0}

    async def fake_probe(base_url: str, timeout: float = 2.0) -> dict[str, Any]:
        called["count"] += 1
        return {}

    monkeypatch.setattr(popup_tv, "_probe_pipup_state", fake_probe)

    env = dict(fixture_env["env"])
    env["CCTV_DASH_PIPUP_URL"] = "http://127.0.0.1:7979/bad-path"
    tc = _make_auth_client(env, fixture_env["password"])

    resp = tc.get("/api/addons/popup_tv/health")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == EXPECTED_HEALTH_KEYS
    assert body["reachable"] is False
    assert body["last_error"] is not None
    assert body["last_error"]["type"] == "config_invalid"
    assert body["last_error_active"] is True
    assert called["count"] == 0
