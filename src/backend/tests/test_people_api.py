"""Integration tests for Phase 2B gallery, people, event actions, stranger promote, and audit APIs."""

from __future__ import annotations

import sqlite3
import struct
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import load_settings
from app.main import create_app

MIGRATION_SQL = (
    Path(__file__).resolve().parents[3]
    / "docs"
    / "reference"
    / "migrations"
    / "phase2b.sql"
)
CSRF_HEADERS = {"X-CCTV-CSRF": "1"}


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


def _apply_phase2b(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(MIGRATION_SQL.read_text(encoding="utf-8"))
        # Populate distinct non-zero 512-d float32 embeddings for deterministic dedupe tests.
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


def _make_client(
    fixture_env: dict[str, Any],
    *,
    allow_people_writes: bool = True,
    login: bool = True,
    audit_file: Path | None = None,
) -> tuple[TestClient, Path]:
    db_path: Path = fixture_env["db_path"]
    _apply_phase2b(db_path)

    env = dict(fixture_env["env"])
    env["CCTV_DASH_ALLOW_PEOPLE_WRITES"] = "1" if allow_people_writes else "0"
    target_audit = audit_file or (db_path.parent / "dashboard_audit.jsonl")
    env["CCTV_DASH_DASHBOARD_AUDIT_FILE"] = str(target_audit)

    app = create_app(load_settings(env))
    tc = TestClient(app)
    if login:
        resp = tc.post("/api/login", json={"password": fixture_env["password"]})
        assert resp.status_code == 204
    return tc, target_audit


WRITE_CASES: list[tuple[str, str, dict[str, Any] | None]] = [
    ("POST", "/api/persons", {"name": "Carol", "category": "teman"}),
    ("PATCH", "/api/persons/1", {"name": "Alicia"}),
    ("DELETE", "/api/persons/2?confirm_name=Bob", None),
    ("DELETE", "/api/faces/3", None),
    ("POST", "/api/persons/1/faces", {"event_id": 2}),
    ("POST", "/api/events/2/confirm", {"person_id": 1}),
    ("POST", "/api/events/2/reject", {}),
    ("POST", "/api/events/2/ignore", {}),
    ("POST", "/api/strangers/1/promote", {"name": "Guest"}),
]


@pytest.mark.parametrize(("method", "path", "body"), WRITE_CASES)
def test_people_write_endpoints_require_auth(
    fixture_env: dict[str, Any],
    method: str,
    path: str,
    body: dict[str, Any] | None,
) -> None:
    tc, _ = _make_client(fixture_env, allow_people_writes=True, login=False)
    resp = tc.request(method, path, json=body, headers=CSRF_HEADERS)
    assert resp.status_code == 401
    assert resp.json() == {"detail": "not authenticated"}


def test_audit_requires_auth(fixture_env: dict[str, Any]) -> None:
    tc, _ = _make_client(fixture_env, allow_people_writes=True, login=False)
    resp = tc.get("/api/audit")
    assert resp.status_code == 401


@pytest.mark.parametrize(("method", "path", "body"), WRITE_CASES)
def test_people_writes_disabled_returns_403(
    fixture_env: dict[str, Any],
    method: str,
    path: str,
    body: dict[str, Any] | None,
) -> None:
    tc, _ = _make_client(fixture_env, allow_people_writes=False, login=True)
    resp = tc.request(method, path, json=body, headers=CSRF_HEADERS)
    assert resp.status_code == 403
    assert resp.json() == {"detail": "people writes disabled"}

    # GETs expose writes_enabled: False.
    assert tc.get("/api/persons").json()["writes_enabled"] is False
    assert tc.get("/api/persons/1").json()["writes_enabled"] is False
    assert tc.get("/api/events").json()["writes_enabled"] is False
    assert tc.get("/api/events/1").json()["writes_enabled"] is False
    assert tc.get("/api/strangers").json()["writes_enabled"] is False


@pytest.mark.parametrize(("method", "path", "body"), WRITE_CASES)
def test_people_writes_require_csrf(
    fixture_env: dict[str, Any],
    method: str,
    path: str,
    body: dict[str, Any] | None,
) -> None:
    tc, _ = _make_client(fixture_env, allow_people_writes=True, login=True)
    resp_missing = tc.request(method, path, json=body)
    assert resp_missing.status_code == 403
    assert resp_missing.json() == {"detail": "csrf validation failed"}

    resp_bad = tc.request(
        method,
        path,
        json=body,
        headers={"X-CCTV-CSRF": "1", "Origin": "https://evil.example"},
    )
    assert resp_bad.status_code == 403
    assert resp_bad.json() == {"detail": "csrf origin mismatch"}


def test_person_crud_sync_and_cascade(fixture_env: dict[str, Any]) -> None:
    tc, audit_file = _make_client(fixture_env)

    assert tc.get("/api/persons").json()["writes_enabled"] is True

    # Create person.
    create = tc.post(
        "/api/persons",
        json={"name": "  Carol  ", "category": "service"},
        headers=CSRF_HEADERS,
    )
    assert create.status_code == 201
    carol = create.json()
    assert carol["name"] == "Carol"
    assert carol["category"] == "service"
    carol_id = carol["id"]

    # Case-insensitive duplicate name -> 409.
    dup = tc.post(
        "/api/persons",
        json={"name": "carol", "category": "teman"},
        headers=CSRF_HEADERS,
    )
    assert dup.status_code == 409
    assert dup.json() == {"detail": "name exists", "person_id": carol_id}

    # Edit person: conflict with Bob -> 409.
    conflict = tc.patch(
        f"/api/persons/{carol_id}",
        json={"name": "bob"},
        headers=CSRF_HEADERS,
    )
    assert conflict.status_code == 409
    assert conflict.json()["person_id"] == 2

    # Edit Alice (id=1) -> syncs events.match_name/match_category/suggest_name.
    patch_empty = tc.patch("/api/persons/1", json={}, headers=CSRF_HEADERS)
    assert patch_empty.status_code == 400
    assert tc.patch("/api/persons/999", json={"name": "Nope"}, headers=CSRF_HEADERS).status_code == 404

    patched = tc.patch(
        "/api/persons/1",
        json={"name": "Alicia", "category": "pengawasan"},
        headers=CSRF_HEADERS,
    )
    assert patched.status_code == 200
    pdata = patched.json()
    _assert_no_embedding(pdata)
    assert pdata["ok"] is True
    assert pdata["person"]["name"] == "Alicia"
    assert pdata["person"]["category"] == "pengawasan"

    ev1 = tc.get("/api/events/1").json()
    assert ev1["match"] == {"name": "Alicia", "category": "pengawasan", "sim": 0.61}
    ev3 = tc.get("/api/events/3").json()
    assert ev3["suggest"]["name"] == "Alicia"

    # Delete person: mismatch confirm_name -> 400; missing -> 404.
    assert (
        tc.delete(
            "/api/persons/999?confirm_name=Nope", headers=CSRF_HEADERS
        ).status_code
        == 404
    )
    mismatch = tc.delete(
        "/api/persons/1?confirm_name=Wrong", headers=CSRF_HEADERS
    )
    assert mismatch.status_code == 400
    assert mismatch.json() == {"detail": "confirm_name mismatch"}

    # Link stranger 1 to person 1 temporarily to verify cascade sets strangers.person_id=NULL.
    conn = sqlite3.connect(fixture_env["db_path"])
    try:
        conn.execute("UPDATE strangers SET person_id = 1 WHERE id = 1")
        conn.execute("UPDATE events SET enrolled_person_id = 1 WHERE id = 1")
        conn.commit()
    finally:
        conn.close()

    deleted = tc.delete("/api/persons/1?confirm_name=alicia", headers=CSRF_HEADERS)
    assert deleted.status_code == 200
    assert deleted.json() == {"ok": True, "deleted_faces": 2, "visit_group_synced": False}
    assert tc.get("/api/persons/1").status_code == 404

    conn = sqlite3.connect(fixture_env["db_path"])
    conn.row_factory = sqlite3.Row
    try:
        ev1_row = conn.execute(
            "SELECT match_person_id, enrolled_person_id, match_name, match_category "
            "FROM events WHERE id = 1"
        ).fetchone()
        assert ev1_row["match_person_id"] is None
        assert ev1_row["enrolled_person_id"] is None
        assert ev1_row["match_name"] == "Alicia"
        assert ev1_row["match_category"] == "pengawasan"

        ev3_row = conn.execute(
            "SELECT suggest_person_id FROM events WHERE id = 3"
        ).fetchone()
        assert ev3_row["suggest_person_id"] is None

        stranger_row = conn.execute(
            "SELECT person_id FROM strangers WHERE id = 1"
        ).fetchone()
        assert stranger_row["person_id"] is None
    finally:
        conn.close()

    assert audit_file.is_file()
    audit_items = tc.get("/api/audit", params={"limit": 10}).json()["items"]
    assert [a["action"] for a in audit_items[:3]] == [
        "delete_person",
        "edit_person",
        "add_person",
    ]


def test_delete_face_template(fixture_env: dict[str, Any]) -> None:
    tc, _ = _make_client(fixture_env)

    assert tc.delete("/api/faces/999", headers=CSRF_HEADERS).status_code == 404
    resp = tc.delete("/api/faces/3", headers=CSRF_HEADERS)
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}
    assert tc.get("/api/persons/2").json()["faces"] == []

    audit = tc.get("/api/audit").json()["items"]
    assert audit[0]["action"] == "delete_template"


def test_confirm_event_variants_and_idempotency(fixture_env: dict[str, Any]) -> None:
    tc, _ = _make_client(fixture_env)

    # Confirm event 3 using default {} -> picks suggest_person_id=1 (Alice) and copies suggest_sim.
    r3 = tc.post("/api/events/3/confirm", json={}, headers=CSRF_HEADERS)
    assert r3.status_code == 200
    d3 = r3.json()
    _assert_no_embedding(d3)
    assert d3["ok"] is True
    assert d3["already"] is False
    assert d3["person_id"] == 1
    assert d3["person_name"] == "Alice"
    assert d3["template"] == "added"

    ev3 = tc.get("/api/events/3").json()
    assert ev3["confirm_status"] == "confirmed"
    assert ev3["enroll_status"] == "enrolled"
    assert ev3["match"] == {"name": "Alice", "category": "keluarga", "sim": 0.47}
    assert ev3["handled_by"] == "dashboard"
    assert ev3["handled_action"] == "confirm"
    assert ev3["handled_at"] is not None
    assert len(ev3["actions"]) == 1

    # Events list marks event 3 as handled=True, event 2 as handled=False.
    ev_list = tc.get(
        "/api/events",
        params={"from": "2026-12-31 00:00:00", "to": "2026-12-31 23:59:59"},
    ).json()
    by_id = {item["id"]: item for item in ev_list["items"]}
    assert by_id[3]["handled"] is True
    assert by_id[2]["handled"] is False

    # Calling confirm again without force is idempotent (already: True, no new template).
    r3_again = tc.post("/api/events/3/confirm", json={"person_id": 2}, headers=CSRF_HEADERS)
    assert r3_again.status_code == 200
    assert r3_again.json()["already"] is True
    assert r3_again.json()["handled_by"] == "dashboard"
    assert r3_again.json()["person_id"] == 1

    # Confirm event 2 (unknown) with {} -> 400 (no suggest or match).
    assert tc.post("/api/events/2/confirm", json={}, headers=CSRF_HEADERS).status_code == 400

    # Confirm event 2 with new name + category.
    r2 = tc.post(
        "/api/events/2/confirm",
        json={"name": "Dave", "category": "service"},
        headers=CSRF_HEADERS,
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["person_name"] == "Dave"
    assert d2["category"] == "service"
    assert d2["template"] == "added"

    # Confirm event 4 with existing name + new category updates category.
    r4 = tc.post(
        "/api/events/4/confirm",
        json={"name": "dave", "category": "teman"},
        headers=CSRF_HEADERS,
    )
    assert r4.status_code == 200
    assert r4.json()["category"] == "teman"
    assert tc.get(f"/api/persons/{d2['person_id']}").json()["person"]["category"] == "teman"

    # Event 1 default {} uses match_person_id=1.
    r1 = tc.post("/api/events/1/confirm", json={}, headers=CSRF_HEADERS)
    assert r1.status_code == 200
    assert r1.json()["person_id"] == 1

    # Missing event -> 404.
    assert tc.post("/api/events/999/confirm", json={}, headers=CSRF_HEADERS).status_code == 404

    # No face / missing embedding -> 400.
    conn = sqlite3.connect(fixture_env["db_path"])
    try:
        conn.execute(
            "INSERT INTO events (id, detected_at, face_found, embedding) "
            "VALUES (5, '2026-12-31 14:00:00', 0, NULL)"
        )
        conn.commit()
    finally:
        conn.close()
    no_face = tc.post("/api/events/5/confirm", json={"person_id": 1}, headers=CSRF_HEADERS)
    assert no_face.status_code == 400
    assert no_face.json() == {"detail": "no face to enroll"}


def test_telegram_conflict_and_force_override(fixture_env: dict[str, Any]) -> None:
    tc, _ = _make_client(fixture_env)

    # Simulate Telegram already confirming event 2.
    conn = sqlite3.connect(fixture_env["db_path"])
    try:
        conn.execute(
            "INSERT INTO event_actions "
            "(event_id, actor, action, person_id, person_name, category, face_id, detail, created_at) "
            "VALUES (2, 'telegram', 'confirm', 2, 'Bob', 'teman', 3, 'added', '2026-12-31 09:06:00')"
        )
        conn.commit()
    finally:
        conn.close()

    # confirm/reject/ignore/add_template/promote must return 409 without force.
    for path, body in (
        ("/api/events/2/confirm", {"person_id": 1}),
        ("/api/events/2/reject", {}),
        ("/api/events/2/ignore", {}),
        ("/api/persons/1/faces", {"event_id": 2}),
        ("/api/strangers/1/promote", {"name": "NewPerson"}),
    ):
        resp = tc.post(path, json=body, headers=CSRF_HEADERS)
        assert resp.status_code == 409, f"{path} expected 409, got {resp.status_code}"
        data = resp.json()
        assert data["detail"] == "already handled via Telegram"
        assert data["handled_by"] == "telegram"
        assert data["handled_action"] == "confirm"
        assert data["person_name"] == "Bob"

    # With force=True, confirm overrides Telegram.
    override = tc.post(
        "/api/events/2/confirm",
        json={"person_id": 1, "force": True},
        headers=CSRF_HEADERS,
    )
    assert override.status_code == 200
    assert override.json()["person_id"] == 1
    assert override.json()["already"] is False

    ev2 = tc.get("/api/events/2").json()
    assert ev2["handled_by"] == "dashboard"
    assert len(ev2["actions"]) == 2


def test_reject_and_ignore_events(fixture_env: dict[str, Any]) -> None:
    tc, _ = _make_client(fixture_env)

    rej = tc.post("/api/events/2/reject", json={}, headers=CSRF_HEADERS)
    assert rej.status_code == 200
    assert rej.json()["already"] is False
    assert tc.get("/api/events/2").json()["confirm_status"] == "rejected"

    rej_again = tc.post("/api/events/2/reject", json={}, headers=CSRF_HEADERS)
    assert rej_again.status_code == 200
    assert rej_again.json()["already"] is True

    # Ignore event 4 leaves event columns unchanged.
    before = tc.get("/api/events/4").json()
    ign = tc.post("/api/events/4/ignore", json={}, headers=CSRF_HEADERS)
    assert ign.status_code == 200
    assert ign.json()["already"] is False
    after = tc.get("/api/events/4").json()
    assert after["confirm_status"] == before["confirm_status"]
    assert after["enroll_status"] == before["enroll_status"]
    assert after["handled_by"] == "dashboard"
    assert after["handled_action"] == "ignore"


def test_add_face_template_endpoint(fixture_env: dict[str, Any]) -> None:
    tc, _ = _make_client(fixture_env)

    assert tc.post("/api/persons/999/faces", json={"event_id": 2}, headers=CSRF_HEADERS).status_code == 404
    assert tc.post("/api/persons/1/faces", json={"event_id": 999}, headers=CSRF_HEADERS).status_code == 404

    ok = tc.post("/api/persons/1/faces", json={"event_id": 2}, headers=CSRF_HEADERS)
    assert ok.status_code == 200
    assert ok.json()["ok"] is True
    assert ok.json()["template"] == "added"
    assert ok.json()["face_id"] is not None

    # Same event embedding is now a duplicate template.
    dup = tc.post("/api/persons/1/faces", json={"event_id": 2}, headers=CSRF_HEADERS)
    assert dup.status_code == 200
    assert dup.json()["template"] == "duplicate_template"
    assert dup.json()["face_id"] is None

    # Already enrolled event -> 409 unless force=True.
    conn = sqlite3.connect(fixture_env["db_path"])
    try:
        conn.execute(
            "UPDATE events SET enroll_status = 'enrolled', enrolled_person_id = 2 WHERE id = 4"
        )
        conn.commit()
    finally:
        conn.close()

    enrolled = tc.post("/api/persons/1/faces", json={"event_id": 4}, headers=CSRF_HEADERS)
    assert enrolled.status_code == 409
    assert enrolled.json() == {"detail": "event already enrolled", "person_id": 2}

    forced = tc.post(
        "/api/persons/1/faces",
        json={"event_id": 4, "force": True},
        headers=CSRF_HEADERS,
    )
    assert forced.status_code == 200
    assert forced.json()["template"] == "added"


def test_promote_stranger_default_and_existing(fixture_env: dict[str, Any]) -> None:
    tc, _ = _make_client(fixture_env)

    assert tc.post(
        "/api/strangers/999/promote",
        json={"name": "Nobody"},
        headers=CSRF_HEADERS,
    ).status_code == 404

    resp = tc.post(
        "/api/strangers/1/promote",
        json={"name": "Eve"},
        headers=CSRF_HEADERS,
    )
    assert resp.status_code == 200
    data = resp.json()
    _assert_no_embedding(data)
    assert data["ok"] is True
    assert data["stranger_id"] == 1
    assert data["event_id"] == 2
    assert data["person_name"] == "Eve"
    assert data["category"] == "teman"
    assert data["template"] == "added"

    # Stranger 1 now has person_id set and is hidden from default list.
    assert tc.get("/api/strangers").json()["items"] == []
    all_strangers = tc.get("/api/strangers", params={"include_named": "true"}).json()["items"]
    assert all_strangers[0]["person_id"] == data["person_id"]

    # Linked event 2 is confirmed and enrolled.
    ev2 = tc.get("/api/events/2").json()
    assert ev2["confirm_status"] == "confirmed"
    assert ev2["enroll_status"] == "enrolled"
    assert ev2["match"]["name"] == "Eve"
    assert ev2["handled_action"] == "promote_stranger"

    audit = tc.get("/api/audit", params={"limit": 5}).json()["items"]
    assert audit[0]["action"] == "promote_stranger"
    assert audit[0]["target"]["stranger_id"] == 1
