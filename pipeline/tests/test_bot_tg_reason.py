"""Offline tests for P2 `events.tg_reason` migration and bot DB write helpers."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_SQL = REPO_ROOT / "docs" / "reference" / "fixtures" / "schema.sql"
MIGRATION_SQL = REPO_ROOT / "pipeline" / "migrations" / "phase3_tg_reason.sql"


def _apply_migration_idempotent(conn: sqlite3.Connection) -> bool:
    """Apply phase3_tg_reason.sql only if `events.tg_reason` is absent."""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(events)").fetchall()]
    if "tg_reason" in cols:
        return False
    conn.executescript(MIGRATION_SQL.read_text(encoding="utf-8"))
    conn.commit()
    return True


def _make_db(tmp_path: Path, *, migrated: bool = True) -> Path:
    db_path = tmp_path / "gallery.sqlite"
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA_SQL.read_text(encoding="utf-8"))
    if migrated:
        _apply_migration_idempotent(conn)
    conn.commit()
    conn.close()
    return db_path


def _insert_event(conn: sqlite3.Connection, *, tg_status: str = "deciding") -> int:
    cur = conn.execute(
        "INSERT INTO events (visit_id, attempt, detected_at, captured_at, face_found, tg_status) "
        "VALUES (100, 1, '2027-01-01 01:00:00', '2027-01-01 01:00:01', 1, ?)",
        (tg_status,),
    )
    conn.commit()
    return int(cur.lastrowid)


def test_migration_file_adds_tg_reason_idempotently(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path, migrated=False)
    conn = sqlite3.connect(db_path)
    try:
        cols_before = [r[1] for r in conn.execute("PRAGMA table_info(events)").fetchall()]
        assert "tg_reason" not in cols_before

        assert _apply_migration_idempotent(conn) is True
        cols_after = [r[1] for r in conn.execute("PRAGMA table_info(events)").fetchall()]
        assert "tg_reason" in cols_after

        # Second run is a no-op via the documented idempotent check.
        assert _apply_migration_idempotent(conn) is False
    finally:
        conn.close()


def test_bot_writes_tg_reason_on_suppressed_and_null_on_sent_and_failed(
    bot_mod, tmp_path: Path
) -> None:
    db_path = _make_db(tmp_path, migrated=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        ev_suppressed = _insert_event(conn, tg_status="deciding")
        assert bot_mod._update_tg_suppressed(conn, ev_suppressed, "unknown_repeat_wait") == 1

        ev_burst = _insert_event(conn, tg_status="deciding")
        assert bot_mod._update_tg_suppressed(conn, ev_burst, "unknown_burst_cap") == 1

        ev_sent = _insert_event(conn, tg_status="sending")
        assert bot_mod._update_tg_sent(conn, ev_sent, 42, 999, "2027-01-01 01:00:05") == 1

        ev_failed = _insert_event(conn, tg_status="sending")
        assert bot_mod._update_tg_failed(conn, ev_failed) == 1
        conn.commit()

        rows = {
            r["id"]: dict(r)
            for r in conn.execute(
                "SELECT id, tg_status, tg_reason, tg_message_id, tg_chat_id, tg_sent_at, tg_attempts "
                "FROM events"
            ).fetchall()
        }
        assert rows[ev_suppressed]["tg_status"] == "suppressed"
        assert rows[ev_suppressed]["tg_reason"] == "unknown_repeat_wait"

        assert rows[ev_burst]["tg_status"] == "suppressed"
        assert rows[ev_burst]["tg_reason"] == "unknown_burst_cap"

        assert rows[ev_sent]["tg_status"] == "sent"
        assert rows[ev_sent]["tg_reason"] is None
        assert rows[ev_sent]["tg_message_id"] == 42
        assert rows[ev_sent]["tg_chat_id"] == 999
        assert rows[ev_sent]["tg_attempts"] == 1

        assert rows[ev_failed]["tg_status"] == "failed"
        assert rows[ev_failed]["tg_reason"] is None
    finally:
        conn.close()


def test_bot_tolerates_pre_migration_db_without_tg_reason(bot_mod, tmp_path: Path) -> None:
    db_path = _make_db(tmp_path, migrated=False)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        assert bot_mod._events_has_column(conn, "tg_reason") is False

        ev_suppressed = _insert_event(conn, tg_status="deciding")
        assert bot_mod._update_tg_suppressed(conn, ev_suppressed, "suggest_repeat") == 1

        ev_sent = _insert_event(conn, tg_status="sending")
        assert bot_mod._update_tg_sent(conn, ev_sent, 77, 888, "2027-01-01 01:01:00") == 1

        ev_failed = _insert_event(conn, tg_status="sending")
        assert bot_mod._update_tg_failed(conn, ev_failed) == 1
        conn.commit()

        rows = {
            r["id"]: dict(r)
            for r in conn.execute("SELECT id, tg_status, tg_message_id, tg_attempts FROM events").fetchall()
        }
        assert rows[ev_suppressed]["tg_status"] == "suppressed"
        assert rows[ev_sent]["tg_status"] == "sent"
        assert rows[ev_sent]["tg_message_id"] == 77
        assert rows[ev_sent]["tg_attempts"] == 1
        assert rows[ev_failed]["tg_status"] == "failed"
    finally:
        conn.close()


@pytest.mark.parametrize("send_ok,reason", [(False, "unknown_burst_cap"), (True, "unknown")])
def test_deliver_event_writes_null_reason_on_sent_and_retry(
    bot_mod, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, send_ok: bool, reason: str
) -> None:
    db_path = _make_db(tmp_path, migrated=True)
    photo_path = tmp_path / "face.jpg"
    photo_path.write_bytes(b"fake-jpeg")

    monkeypatch.setattr(bot_mod, "DB_PATH", str(db_path))
    monkeypatch.setattr(bot_mod, "CHAT_ID", 12345)
    monkeypatch.setattr(bot_mod.cv2, "imread", lambda p: object(), raising=False)

    if send_ok:
        monkeypatch.setattr(bot_mod, "tg_send_photo", lambda photo, caption: 555)
    else:
        def _fail_send(photo, caption):
            raise RuntimeError("network down")
        monkeypatch.setattr(bot_mod, "tg_send_photo", _fail_send)

    with bot_mod.db() as conn:
        cur = conn.execute(
            "INSERT INTO events (visit_id, attempt, detected_at, captured_at, face_found, "
            "photo_path, tg_status, tg_attempts) "
            "VALUES (200, 1, '2027-01-01 02:00:00', '2027-01-01 02:00:01', 1, ?, 'pending', 0)",
            (str(photo_path),),
        )
        ev_id = int(cur.lastrowid)

    result = bot_mod.deliver_event(ev_id)
    assert result is send_ok

    with bot_mod.db() as conn:
        row = dict(
            conn.execute(
                "SELECT tg_status, tg_reason, tg_message_id, tg_attempts FROM events WHERE id=?",
                (ev_id,),
            ).fetchone()
        )
    if send_ok:
        assert row["tg_status"] == "sent"
        assert row["tg_reason"] is None
        assert row["tg_message_id"] == 555
        assert row["tg_attempts"] == 1
    else:
        assert row["tg_status"] == "pending"
        assert row["tg_reason"] is None
        assert row["tg_attempts"] == 1
