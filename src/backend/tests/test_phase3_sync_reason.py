"""Phase 3A T26 tests: person edit/delete visit_group sync and events tg_reason."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.config import load_settings
from app.db import WIB
from app.gallery_ops import sync_active_visit_for_person
from app.main import create_app

CSRF_HEADERS = {"X-CCTV-CSRF": "1"}
MIGRATION_SQL = (
    Path(__file__).resolve().parents[3]
    / "docs"
    / "reference"
    / "migrations"
    / "phase2b.sql"
)


def _make_app_client(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    *,
    allow_people_writes: bool = True,
    add_tg_reason_col: bool = False,
) -> tuple[TestClient, Any, Path, Path, Path]:
    db_path = fixture_env["db_path"]
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(MIGRATION_SQL.read_text(encoding="utf-8"))
        if add_tg_reason_col:
            conn.execute("ALTER TABLE events ADD COLUMN tg_reason TEXT")
        conn.commit()
    finally:
        conn.close()

    events_jsonl = tmp_path / "motion_events_t26.jsonl"
    state_dir = tmp_path / "state_t26"
    audit_file = tmp_path / "dashboard_audit.jsonl"

    env = dict(fixture_env["env"])
    env["CCTV_DASH_ALLOW_PEOPLE_WRITES"] = "1" if allow_people_writes else "0"
    env["CCTV_DASH_MOTION_EVENTS"] = str(events_jsonl)
    env["CCTV_DASH_STATE"] = str(state_dir)
    env["CCTV_DASH_DASHBOARD_AUDIT_FILE"] = str(audit_file)

    settings = load_settings(env)
    app = create_app(settings)
    tc = TestClient(app)
    resp = tc.post("/api/login", json={"password": fixture_env["password"]})
    assert resp.status_code == 204
    return tc, settings, db_path, events_jsonl, state_dir


def _insert_person_and_event(
    db_path: Path,
    *,
    name: str = "Taro",
    category: str = "teman",
    visit_id: int = 900100,
    detected_at: str,
    use_enrolled_col: bool = False,
) -> tuple[int, int]:
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.execute(
            "INSERT INTO persons (name, category, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (name, category, detected_at, detected_at),
        )
        person_id = int(cur.lastrowid)
        match_pid = None if use_enrolled_col else person_id
        enrolled_pid = person_id if use_enrolled_col else None
        ev_cur = conn.execute(
            "INSERT INTO events ("
            "  detected_at, visit_id, attempt, face_found, "
            "  match_person_id, match_name, match_category, enrolled_person_id, "
            "  confirm_status, enroll_status, tg_status"
            ") VALUES (?, ?, 1, 1, ?, ?, ?, ?, 'confirmed', 'enrolled', 'sent')",
            (detected_at, visit_id, match_pid, name, category, enrolled_pid),
        )
        event_id = int(ev_cur.lastrowid)
        conn.commit()
        return person_id, event_id
    finally:
        conn.close()


def _write_motion_lines(events_jsonl: Path, lines: list[dict[str, Any]]) -> None:
    events_jsonl.write_text(
        "".join(json.dumps(item) + "\n" for item in lines),
        encoding="utf-8",
    )


def test_patch_person_active_visit_syncs_visit_group(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    tc, _settings, db_path, events_jsonl, state_dir = _make_app_client(fixture_env, tmp_path)
    now_s = datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")
    person_id, _event_id = _insert_person_and_event(
        db_path, name="Taro", category="teman", visit_id=900101, detected_at=now_s
    )
    _write_motion_lines(
        events_jsonl,
        [{"ts": now_s, "type": "person", "visit": 900101, "group": "teman"}],
    )

    resp = tc.patch(
        f"/api/persons/{person_id}",
        json={"name": "Taro Updated", "category": "keluarga"},
        headers=CSRF_HEADERS,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["person"]["name"] == "Taro Updated"
    assert body["person"]["category"] == "keluarga"
    assert body["visit_group_synced"] is True

    target = state_dir / "visit_group.json"
    assert target.is_file()
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["visit"] == 900101
    assert data["group"] == "keluarga"
    assert data["name"] == "Taro Updated"
    assert data["src"] == "match"
    assert data["fallback"] is False
    assert isinstance(data["ts"], str)


def test_patch_person_via_enrolled_person_id_and_visit_start(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    tc, _settings, db_path, events_jsonl, state_dir = _make_app_client(fixture_env, tmp_path)
    now_s = datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")
    person_id, _event_id = _insert_person_and_event(
        db_path,
        name="Hana",
        category="teman",
        visit_id=900102,
        detected_at=now_s,
        use_enrolled_col=True,
    )
    _write_motion_lines(
        events_jsonl,
        [{"ts": now_s, "type": "visit_start", "visit": 900102}],
    )

    resp = tc.patch(
        f"/api/persons/{person_id}",
        json={"category": "service"},
        headers=CSRF_HEADERS,
    )
    assert resp.status_code == 200
    assert resp.json()["visit_group_synced"] is True

    data = json.loads((state_dir / "visit_group.json").read_text(encoding="utf-8"))
    assert data["visit"] == 900102
    assert data["group"] == "service"
    assert data["name"] == "Hana"
    assert data["src"] == "match"
    assert data["fallback"] is False


def test_patch_person_stale_or_ended_or_old_event_does_not_write(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    tc, _settings, db_path, events_jsonl, state_dir = _make_app_client(fixture_env, tmp_path)
    now_dt = datetime.now(WIB)
    now_s = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    stale_s = (now_dt - timedelta(seconds=60)).strftime("%Y-%m-%d %H:%M:%S")
    old_ev_s = (now_dt - timedelta(minutes=20)).strftime("%Y-%m-%d %H:%M:%S")

    # 1. Stale person line (>20 s)
    pid_stale, _ = _insert_person_and_event(
        db_path, name="StaleOne", category="teman", visit_id=900201, detected_at=now_s
    )
    _write_motion_lines(
        events_jsonl,
        [{"ts": stale_s, "type": "person", "visit": 900201}],
    )
    r1 = tc.patch(f"/api/persons/{pid_stale}", json={"category": "service"}, headers=CSRF_HEADERS)
    assert r1.status_code == 200
    assert r1.json()["visit_group_synced"] is False
    assert not (state_dir / "visit_group.json").exists()

    # 2. Fresh person line followed by visit_end
    pid_ended, _ = _insert_person_and_event(
        db_path, name="EndedOne", category="teman", visit_id=900202, detected_at=now_s
    )
    _write_motion_lines(
        events_jsonl,
        [
            {"ts": now_s, "type": "person", "visit": 900202},
            {"ts": now_s, "type": "visit_end", "visit": 900202},
        ],
    )
    r2 = tc.patch(f"/api/persons/{pid_ended}", json={"category": "keluarga"}, headers=CSRF_HEADERS)
    assert r2.status_code == 200
    assert r2.json()["visit_group_synced"] is False
    assert not (state_dir / "visit_group.json").exists()

    # 3. Event older than 15 minutes even though visit is active
    pid_old, _ = _insert_person_and_event(
        db_path, name="OldEvOne", category="teman", visit_id=900203, detected_at=old_ev_s
    )
    _write_motion_lines(
        events_jsonl,
        [{"ts": now_s, "type": "person", "visit": 900203}],
    )
    r3 = tc.patch(f"/api/persons/{pid_old}", json={"category": "keluarga"}, headers=CSRF_HEADERS)
    assert r3.status_code == 200
    assert r3.json()["visit_group_synced"] is False
    assert not (state_dir / "visit_group.json").exists()


def test_delete_person_active_visit_writes_admin_downgrade_marker(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    tc, _settings, db_path, events_jsonl, state_dir = _make_app_client(fixture_env, tmp_path)
    now_s = datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")
    person_id, _event_id = _insert_person_and_event(
        db_path, name="Ren", category="keluarga", visit_id=900301, detected_at=now_s
    )
    _write_motion_lines(
        events_jsonl,
        [{"ts": now_s, "type": "person", "visit": 900301, "group": "keluarga"}],
    )

    resp = tc.delete(
        f"/api/persons/{person_id}",
        params={"confirm_name": "Ren"},
        headers=CSRF_HEADERS,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["deleted_faces"] == 0
    assert body["visit_group_synced"] is True

    data = json.loads((state_dir / "visit_group.json").read_text(encoding="utf-8"))
    assert data["visit"] == 900301
    assert data["group"] == "tidak_dikenal"
    assert data["name"] is None
    assert data["src"] == "match"
    assert data["fallback"] is False
    assert isinstance(data["ts"], str)


def test_delete_person_inactive_visit_does_not_write(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    tc, _settings, db_path, events_jsonl, state_dir = _make_app_client(fixture_env, tmp_path)
    now_dt = datetime.now(WIB)
    now_s = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    stale_s = (now_dt - timedelta(seconds=90)).strftime("%Y-%m-%d %H:%M:%S")
    person_id, _ = _insert_person_and_event(
        db_path, name="Sora", category="teman", visit_id=900302, detected_at=now_s
    )
    _write_motion_lines(
        events_jsonl,
        [{"ts": stale_s, "type": "person", "visit": 900302}],
    )

    resp = tc.delete(
        f"/api/persons/{person_id}",
        params={"confirm_name": "Sora"},
        headers=CSRF_HEADERS,
    )
    assert resp.status_code == 200
    assert resp.json()["visit_group_synced"] is False
    assert not (state_dir / "visit_group.json").exists()


def test_missing_files_and_guards_safe(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    tc, settings, db_path, events_jsonl, state_dir = _make_app_client(fixture_env, tmp_path)
    now_dt = datetime.now(WIB)
    now_s = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    person_id, _ = _insert_person_and_event(
        db_path, name="Kaito", category="teman", visit_id=900401, detected_at=now_s
    )
    assert not events_jsonl.exists()

    # PATCH with missing events.jsonl returns 200 and visit_group_synced=False
    resp = tc.patch(
        f"/api/persons/{person_id}",
        json={"category": "pengawasan"},
        headers=CSRF_HEADERS,
    )
    assert resp.status_code == 200
    assert resp.json()["visit_group_synced"] is False
    assert not (state_dir / "visit_group.json").exists()

    # Direct helper with missing DB / invalid visit_id never raises
    assert sync_active_visit_for_person(
        settings, person_id, name="Kaito", category="teman", now_ts=now_dt
    ) is False
    assert sync_active_visit_for_person(
        settings, person_id, deleted=True, visit_id="bad", now_ts=now_dt
    ) is False
    assert sync_active_visit_for_person(
        settings, person_id, deleted=True, db_path=tmp_path / "nope.sqlite", now_ts=now_dt
    ) is False

    # CSRF check still enforced
    assert tc.patch(f"/api/persons/{person_id}", json={"category": "teman"}).status_code == 403

    # Flag-off check still enforced
    tc_ro, _s2, _db2, _ev2, _st2 = _make_app_client(
        fixture_env, tmp_path / "ro", allow_people_writes=False
    )
    assert (
        tc_ro.patch(
            f"/api/persons/{person_id}",
            json={"category": "teman"},
            headers=CSRF_HEADERS,
        ).status_code
        == 403
    )

    # Auth still enforced
    unauth = TestClient(create_app(settings))
    assert (
        unauth.patch(
            f"/api/persons/{person_id}",
            json={"category": "teman"},
            headers=CSRF_HEADERS,
        ).status_code
        == 401
    )


def test_events_tg_reason_when_column_present(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    tc, _settings, db_path, _events_jsonl, _state_dir = _make_app_client(
        fixture_env, tmp_path, add_tg_reason_col=True
    )
    now_s = datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(db_path)
    try:
        rows = [
            (now_s, 910001, "suppressed", "unknown_repeat_wait"),
            (now_s, 910002, "suppressed", "unknown_burst_cap"),
            (now_s, 910003, "suppressed", "suggest_repeat"),
            (now_s, 910004, "sent", None),
        ]
        ids: list[int] = []
        for det, vid, tg_status, tg_reason in rows:
            cur = conn.execute(
                "INSERT INTO events ("
                "  detected_at, visit_id, attempt, face_found, "
                "  confirm_status, enroll_status, tg_status, tg_reason"
                ") VALUES (?, ?, 1, 1, 'pending', 'none', ?, ?)",
                (det, vid, tg_status, tg_reason),
            )
            ids.append(int(cur.lastrowid))
        conn.commit()
    finally:
        conn.close()

    from_s = (datetime.now(WIB) - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
    to_s = (datetime.now(WIB) + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")

    list_resp = tc.get("/api/events", params={"from": from_s, "to": to_s, "limit": 50})
    assert list_resp.status_code == 200
    by_id = {item["id"]: item for item in list_resp.json()["items"]}
    assert by_id[ids[0]]["tg_reason"] == "unknown_repeat_wait"
    assert by_id[ids[1]]["tg_reason"] == "unknown_burst_cap"
    assert by_id[ids[2]]["tg_reason"] == "suggest_repeat"
    assert by_id[ids[3]]["tg_reason"] is None

    # Detail endpoint matches
    d_supp = tc.get(f"/api/events/{ids[0]}")
    assert d_supp.status_code == 200
    assert d_supp.json()["tg_reason"] == "unknown_repeat_wait"

    d_sent = tc.get(f"/api/events/{ids[3]}")
    assert d_sent.status_code == 200
    assert d_sent.json()["tg_reason"] is None


def test_events_tg_reason_absent_column_returns_null(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    tc, _settings, db_path, _events_jsonl, _state_dir = _make_app_client(
        fixture_env, tmp_path, add_tg_reason_col=False
    )
    # Confirm column does not exist on pre-migration fixture DB
    conn = sqlite3.connect(db_path)
    try:
        cols = [row[1] for row in conn.execute("PRAGMA table_info(events)").fetchall()]
        assert "tg_reason" not in cols
        first_id = int(conn.execute("SELECT id FROM events ORDER BY id ASC LIMIT 1").fetchone()[0])
    finally:
        conn.close()

    list_resp = tc.get(
        "/api/events",
        params={"from": "2020-01-01 00:00:00", "to": "2030-01-01 00:00:00", "limit": 50},
    )
    assert list_resp.status_code == 200
    items = list_resp.json()["items"]
    assert len(items) > 0
    assert all("tg_reason" in item and item["tg_reason"] is None for item in items)

    detail_resp = tc.get(f"/api/events/{first_id}")
    assert detail_resp.status_code == 200
    assert "tg_reason" in detail_resp.json()
    assert detail_resp.json()["tg_reason"] is None
