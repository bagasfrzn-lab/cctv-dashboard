"""Phase 3B tests: event->stranger reconciliation, idempotent promote, defensive list filter, backfill SQL."""

from __future__ import annotations

import sqlite3
import struct
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.config import load_settings
from app.gallery_ops import reconcile_stranger_for_event
from app.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[3]
MIGRATION_2B = REPO_ROOT / "docs" / "reference" / "migrations" / "phase2b.sql"
MIGRATION_3B = REPO_ROOT / "pipeline" / "migrations" / "phase3b_reconcile_strangers.sql"
CSRF_HEADERS = {"X-CCTV-CSRF": "1"}

EXPECTED_STRANGER_KEYS = {
    "id",
    "label",
    "hits",
    "first_seen",
    "last_seen",
    "person_id",
    "last_notified",
    "quality_score",
    "event_id",
    "thumb_url",
}


def _emb(index: int, dims: int = 512) -> bytes:
    vec = [0.0] * dims
    vec[index % dims] = 1.0
    return struct.pack(f"<{dims}f", *vec)


def _assert_no_embedding(payload: Any) -> None:
    if isinstance(payload, dict):
        assert "embedding" not in payload
        for value in payload.values():
            _assert_no_embedding(value)
    elif isinstance(payload, list):
        for item in payload:
            _assert_no_embedding(item)


def _make_client(
    fixture_env: dict[str, Any],
    *,
    allow_people_writes: bool = True,
) -> tuple[TestClient, Path, Path]:
    db_path: Path = fixture_env["db_path"]
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(MIGRATION_2B.read_text(encoding="utf-8"))
        conn.execute("UPDATE faces SET embedding = ? WHERE id = 1", (_emb(0),))
        conn.execute("UPDATE faces SET embedding = ? WHERE id = 2", (_emb(1),))
        conn.execute("UPDATE faces SET embedding = ? WHERE id = 3", (_emb(2),))
        conn.execute("UPDATE events SET embedding = ? WHERE id = 1", (_emb(10),))
        conn.execute("UPDATE events SET embedding = ? WHERE id = 2", (_emb(11),))
        conn.execute("UPDATE events SET embedding = ? WHERE id = 3", (_emb(12),))
        conn.execute("UPDATE events SET embedding = ? WHERE id = 4", (_emb(13),))
        conn.execute("UPDATE strangers SET embedding = ? WHERE id = 1", (_emb(11),))
        conn.commit()
    finally:
        conn.close()

    audit_file = db_path.parent / "dashboard_audit.jsonl"
    env = dict(fixture_env["env"])
    env["CCTV_DASH_ALLOW_PEOPLE_WRITES"] = "1" if allow_people_writes else "0"
    env["CCTV_DASH_DASHBOARD_AUDIT_FILE"] = str(audit_file)
    app = create_app(load_settings(env))
    tc = TestClient(app)
    resp = tc.post("/api/login", json={"password": fixture_env["password"]})
    assert resp.status_code == 204
    return tc, db_path, audit_file


def _seed_cluster(
    db_path: Path,
    *,
    stranger_id: int,
    event_id: int,
    emb_idx: int,
    stranger_person_id: int | None = None,
    match_person_id: int | None = None,
    enrolled_person_id: int | None = None,
    confirm_status: str | None = None,
    enroll_status: str | None = None,
    detected_at: str = "2026-12-31 15:00:00",
    last_seen: str = "2026-12-31 15:05:00",
) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO events "
            "(id, visit_id, detected_at, captured_at, face_found, quality, embedding, "
            "match_person_id, enrolled_person_id, confirm_status, enroll_status, "
            "stranger_id, stranger_hits, tg_status) "
            "VALUES (?, ?, ?, ?, 1, '{\"score\": 0.80}', ?, ?, ?, ?, ?, ?, 1, 'sent')",
            (
                event_id,
                9100 + event_id,
                detected_at,
                detected_at,
                _emb(emb_idx),
                match_person_id,
                enrolled_person_id,
                confirm_status,
                enroll_status,
                stranger_id,
            ),
        )
        conn.execute(
            "INSERT INTO strangers "
            "(id, embedding, quality, first_seen, last_seen, hits, event_id, person_id, last_notified) "
            "VALUES (?, ?, '{\"score\": 0.80}', ?, ?, 1, ?, ?, ?)",
            (
                stranger_id,
                _emb(emb_idx),
                detected_at,
                last_seen,
                event_id,
                stranger_person_id,
                detected_at,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _counts(db_path: Path) -> tuple[int, int]:
    conn = sqlite3.connect(db_path)
    try:
        faces = conn.execute("SELECT COUNT(*) FROM faces").fetchone()[0]
        actions = conn.execute("SELECT COUNT(*) FROM event_actions").fetchone()[0]
        return int(faces), int(actions)
    finally:
        conn.close()


def _stranger_person_id(db_path: Path, stranger_id: int) -> int | None:
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT person_id FROM strangers WHERE id = ?",
            (stranger_id,),
        ).fetchone()
        return int(row[0]) if row and row[0] is not None else None
    finally:
        conn.close()


def test_01_fresh_stranger_confirm_links_cluster(fixture_env: dict[str, Any]) -> None:
    tc, db_path, _ = _make_client(fixture_env)
    _seed_cluster(db_path, stranger_id=17, event_id=164, emb_idx=20)

    initial_ids = [item["id"] for item in tc.get("/api/strangers").json()["items"]]
    assert 17 in initial_ids

    resp = tc.post(
        "/api/events/164/confirm",
        json={"name": "SynthOne", "category": "teman"},
        headers=CSRF_HEADERS,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["already"] is False
    pid = data["person_id"]

    assert _stranger_person_id(db_path, 17) == pid
    default_ids = [item["id"] for item in tc.get("/api/strangers").json()["items"]]
    assert 17 not in default_ids

    all_items = tc.get("/api/strangers", params={"include_named": "true"}).json()["items"]
    by_id = {item["id"]: item for item in all_items}
    assert by_id[17]["person_id"] == pid


def test_02_stale_dashboard_confirm_already_repairs_stranger(
    fixture_env: dict[str, Any],
) -> None:
    tc, db_path, _ = _make_client(fixture_env)
    _seed_cluster(
        db_path,
        stranger_id=17,
        event_id=164,
        emb_idx=21,
        stranger_person_id=None,
        match_person_id=1,
        enrolled_person_id=1,
        confirm_status="confirmed",
        enroll_status="enrolled",
    )
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO event_actions "
            "(event_id, actor, action, person_id, person_name, category, face_id, detail, created_at) "
            "VALUES (164, 'dashboard', 'confirm', 1, 'Alice', 'keluarga', 1, 'added', '2026-12-31 15:01:00')"
        )
        conn.commit()
    finally:
        conn.close()

    # Defensive filter hides stale cluster immediately.
    assert 17 not in [item["id"] for item in tc.get("/api/strangers").json()["items"]]

    before_counts = _counts(db_path)
    resp = tc.post("/api/events/164/confirm", json={"person_id": 1}, headers=CSRF_HEADERS)
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["already"] is True
    assert data["handled_by"] == "dashboard"
    assert data["stranger_reconciled"] is True

    assert _stranger_person_id(db_path, 17) == 1
    assert _counts(db_path) == before_counts
    assert 17 not in [item["id"] for item in tc.get("/api/strangers").json()["items"]]


def test_03_promote_dashboard_handled_is_idempotent_and_repairs(
    fixture_env: dict[str, Any],
) -> None:
    tc, db_path, audit_file = _make_client(fixture_env)
    _seed_cluster(
        db_path,
        stranger_id=18,
        event_id=173,
        emb_idx=22,
        stranger_person_id=None,
        match_person_id=2,
        enrolled_person_id=2,
        confirm_status="confirmed",
        enroll_status="enrolled",
    )
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO event_actions "
            "(event_id, actor, action, person_id, person_name, category, face_id, detail, created_at) "
            "VALUES (173, 'dashboard', 'confirm', 2, 'Bob', 'teman', 3, 'added', '2026-12-31 15:02:00')"
        )
        conn.commit()
    finally:
        conn.close()

    before_counts = _counts(db_path)
    resp = tc.post(
        "/api/strangers/18/promote",
        json={"name": "SynthTwo", "category": "teman"},
        headers=CSRF_HEADERS,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data == {
        "ok": True,
        "already": True,
        "handled_by": "dashboard",
        "handled_action": "confirm",
        "person_id": 2,
        "person_name": "Bob",
        "category": "teman",
        "face_id": 3,
        "at": "2026-12-31 15:02:00",
        "event_id": 173,
        "stranger_id": 18,
    }
    assert _stranger_person_id(db_path, 18) == 2
    assert _counts(db_path) == before_counts
    assert not audit_file.exists()
    assert 18 not in [item["id"] for item in tc.get("/api/strangers").json()["items"]]


def test_04_promote_already_promoted_returns_already_without_mutation(
    fixture_env: dict[str, Any],
) -> None:
    tc, db_path, audit_file = _make_client(fixture_env)
    _seed_cluster(
        db_path,
        stranger_id=19,
        event_id=174,
        emb_idx=23,
        stranger_person_id=1,
        last_seen="2026-12-31 15:10:00",
    )

    before_counts = _counts(db_path)
    resp = tc.post(
        "/api/strangers/19/promote",
        json={"name": "DifferentName", "category": "service"},
        headers=CSRF_HEADERS,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data == {
        "ok": True,
        "already": True,
        "reason": "already_promoted",
        "stranger_id": 19,
        "event_id": 174,
        "person_id": 1,
        "person_name": "Alice",
        "category": "keluarga",
        "handled_by": "dashboard",
        "handled_action": "promote_stranger",
        "handled_at": "2026-12-31 15:10:00",
    }
    assert _stranger_person_id(db_path, 19) == 1
    assert _counts(db_path) == before_counts
    assert not audit_file.exists()


def test_05_promote_telegram_conflict_and_force_override(
    fixture_env: dict[str, Any],
) -> None:
    tc, db_path, _ = _make_client(fixture_env)
    _seed_cluster(db_path, stranger_id=20, event_id=175, emb_idx=24)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO event_actions "
            "(event_id, actor, action, person_id, person_name, category, face_id, detail, created_at) "
            "VALUES (175, 'telegram', 'confirm', 2, 'Bob', 'teman', 3, 'added', '2026-12-31 15:11:00')"
        )
        conn.commit()
    finally:
        conn.close()

    before_counts = _counts(db_path)
    conflict = tc.post(
        "/api/strangers/20/promote",
        json={"name": "SynthForced", "category": "teman"},
        headers=CSRF_HEADERS,
    )
    assert conflict.status_code == 409
    assert conflict.json()["handled_by"] == "telegram"
    assert _counts(db_path) == before_counts
    assert _stranger_person_id(db_path, 20) is None

    forced = tc.post(
        "/api/strangers/20/promote",
        json={"name": "SynthForced", "category": "teman", "force": True},
        headers=CSRF_HEADERS,
    )
    assert forced.status_code == 200
    data = forced.json()
    assert data["ok"] is True
    assert data["already"] is False
    assert _stranger_person_id(db_path, 20) == data["person_id"]


def test_06_confirm_with_force_links_stranger(fixture_env: dict[str, Any]) -> None:
    tc, db_path, _ = _make_client(fixture_env)
    _seed_cluster(db_path, stranger_id=21, event_id=176, emb_idx=25)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO event_actions "
            "(event_id, actor, action, person_id, person_name, category, face_id, detail, created_at) "
            "VALUES (176, 'telegram', 'confirm', 1, 'Alice', 'keluarga', 1, 'added', '2026-12-31 15:12:00')"
        )
        conn.commit()
    finally:
        conn.close()

    resp = tc.post(
        "/api/events/176/confirm",
        json={"person_id": 2, "force": True},
        headers=CSRF_HEADERS,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["already"] is False
    assert data["person_id"] == 2
    assert _stranger_person_id(db_path, 21) == 2


def test_07_reject_and_ignore_do_not_reconcile_stranger(
    fixture_env: dict[str, Any],
) -> None:
    tc, db_path, _ = _make_client(fixture_env)
    _seed_cluster(db_path, stranger_id=22, event_id=177, emb_idx=26)
    _seed_cluster(db_path, stranger_id=23, event_id=178, emb_idx=27)

    r_rej = tc.post("/api/events/177/reject", json={}, headers=CSRF_HEADERS)
    assert r_rej.status_code == 200
    assert _stranger_person_id(db_path, 22) is None

    r_ign = tc.post("/api/events/178/ignore", json={}, headers=CSRF_HEADERS)
    assert r_ign.status_code == 200
    assert _stranger_person_id(db_path, 23) is None

    visible_ids = [item["id"] for item in tc.get("/api/strangers").json()["items"]]
    assert 22 in visible_ids
    assert 23 in visible_ids


def test_08_add_face_from_event_reconciles_stranger(
    fixture_env: dict[str, Any],
) -> None:
    tc, db_path, _ = _make_client(fixture_env)
    _seed_cluster(db_path, stranger_id=24, event_id=179, emb_idx=28)

    resp = tc.post(
        "/api/persons/1/faces",
        json={"event_id": 179},
        headers=CSRF_HEADERS,
    )
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    assert _stranger_person_id(db_path, 24) == 1
    assert 24 not in [item["id"] for item in tc.get("/api/strangers").json()["items"]]


def test_09_defensive_filter_hides_stale_rows(fixture_env: dict[str, Any]) -> None:
    tc, db_path, _ = _make_client(fixture_env)
    _seed_cluster(
        db_path,
        stranger_id=30,
        event_id=180,
        emb_idx=30,
        match_person_id=1,
    )
    _seed_cluster(
        db_path,
        stranger_id=31,
        event_id=181,
        emb_idx=31,
        confirm_status="confirmed",
    )
    _seed_cluster(
        db_path,
        stranger_id=32,
        event_id=182,
        emb_idx=32,
        enroll_status="enrolled",
    )
    _seed_cluster(
        db_path,
        stranger_id=33,
        event_id=183,
        emb_idx=33,
    )

    default_ids = {item["id"] for item in tc.get("/api/strangers").json()["items"]}
    assert {30, 31, 32}.isdisjoint(default_ids)
    assert 33 in default_ids

    all_ids = {
        item["id"]
        for item in tc.get("/api/strangers", params={"include_named": "true"}).json()["items"]
    }
    assert {30, 31, 32, 33}.issubset(all_ids)


def test_10_stranger_list_response_shape_and_no_embeddings(
    fixture_env: dict[str, Any],
) -> None:
    tc, db_path, _ = _make_client(fixture_env)
    _seed_cluster(db_path, stranger_id=40, event_id=190, emb_idx=40)

    for params in ({}, {"include_named": "true"}):
        payload = tc.get("/api/strangers", params=params).json()
        _assert_no_embedding(payload)
        assert "writes_enabled" in payload
        assert "items" in payload
        assert payload["items"]
        for item in payload["items"]:
            assert set(item.keys()) == EXPECTED_STRANGER_KEYS


def test_11_backfill_sql_repairs_only_stale_rows_and_is_idempotent(
    fixture_env: dict[str, Any],
) -> None:
    _, db_path, _ = _make_client(fixture_env)
    # 2 stale rows (confirmed/enrolled with valid persons row, stranger.person_id NULL)
    _seed_cluster(
        db_path,
        stranger_id=50,
        event_id=200,
        emb_idx=50,
        match_person_id=1,
        enrolled_person_id=1,
        confirm_status="confirmed",
        enroll_status="enrolled",
    )
    _seed_cluster(
        db_path,
        stranger_id=51,
        event_id=201,
        emb_idx=51,
        match_person_id=2,
        confirm_status="confirmed",
    )
    # 1 already-correct row (must not be overwritten)
    _seed_cluster(
        db_path,
        stranger_id=52,
        event_id=202,
        emb_idx=52,
        stranger_person_id=1,
        match_person_id=2,
        enrolled_person_id=2,
        confirm_status="confirmed",
        enroll_status="enrolled",
    )
    # 1 truly unknown row (must remain NULL)
    _seed_cluster(
        db_path,
        stranger_id=53,
        event_id=203,
        emb_idx=53,
    )

    sql = MIGRATION_3B.read_text(encoding="utf-8")
    verify_sql = (
        "SELECT COUNT(*) FROM strangers s "
        "LEFT JOIN events e ON e.id = s.event_id "
        "WHERE s.person_id IS NULL "
        "AND e.id IS NOT NULL "
        "AND (e.enrolled_person_id IS NOT NULL OR e.match_person_id IS NOT NULL "
        "OR e.enroll_status = 'enrolled' OR e.confirm_status = 'confirmed')"
    )

    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute(verify_sql).fetchone()[0] == 2

        before_changes = conn.total_changes
        conn.executescript(sql)
        first_run_changes = conn.total_changes - before_changes
        assert first_run_changes == 2
        assert conn.execute(verify_sql).fetchone()[0] == 0

        assert (
            conn.execute("SELECT person_id FROM strangers WHERE id = 50").fetchone()[0]
            == 1
        )
        assert (
            conn.execute("SELECT person_id FROM strangers WHERE id = 51").fetchone()[0]
            == 2
        )
        assert (
            conn.execute("SELECT person_id FROM strangers WHERE id = 52").fetchone()[0]
            == 1
        )
        assert (
            conn.execute("SELECT person_id FROM strangers WHERE id = 53").fetchone()[0]
            is None
        )

        # Second run is a no-op (0 rows updated).
        before_second = conn.total_changes
        conn.executescript(sql)
        assert conn.total_changes - before_second == 0
    finally:
        conn.close()


def test_helper_tolerates_missing_strangers_table_and_never_overwrites() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(
            "CREATE TABLE events (id INTEGER PRIMARY KEY, stranger_id INTEGER, "
            "match_person_id INTEGER, enrolled_person_id INTEGER)"
        )
        conn.execute("CREATE TABLE persons (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute("INSERT INTO persons (id, name) VALUES (1, 'Alice'), (2, 'Bob')")
        conn.execute(
            "INSERT INTO events (id, stranger_id, match_person_id, enrolled_person_id) "
            "VALUES (10, 5, 1, NULL)"
        )
        # Missing strangers table -> returns False, never raises.
        assert reconcile_stranger_for_event(conn, 10, 1) is False

        conn.execute("CREATE TABLE strangers (id INTEGER PRIMARY KEY, person_id INTEGER)")
        conn.execute("INSERT INTO strangers (id, person_id) VALUES (5, NULL)")
        # Non-existent person -> False.
        assert reconcile_stranger_for_event(conn, 10, 999) is False
        # Missing event -> False.
        assert reconcile_stranger_for_event(conn, 999, 1) is False
        # Valid update -> True.
        assert reconcile_stranger_for_event(conn, 10, None) is True
        # Existing non-null link is never overwritten -> False.
        assert reconcile_stranger_for_event(conn, 10, 2) is False
        assert conn.execute("SELECT person_id FROM strangers WHERE id = 5").fetchone()[0] == 1
    finally:
        conn.close()
