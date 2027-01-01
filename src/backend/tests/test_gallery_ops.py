"""Unit tests for app.gallery_ops helpers (validation, cosine, templates, audit)."""

from __future__ import annotations

import math
import os
import sqlite3
import stat
import struct
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.gallery_ops import (
    AUTO_TEMPLATE_MAX,
    append_dashboard_audit,
    apply_template_rules,
    cosine_similarity,
    get_handled_event_ids,
    get_latest_handled_action,
    get_recent_event_actions,
    insert_event_action,
    open_rw_db,
    read_dashboard_audit,
    validate_category,
    validate_name,
)

FIXTURES_DIR = Path(__file__).resolve().parents[3] / "docs" / "reference" / "fixtures"
MIGRATION_SQL = (
    Path(__file__).resolve().parents[3]
    / "docs"
    / "reference"
    / "migrations"
    / "phase2b.sql"
)


def make_embedding(index: int, dims: int = 512) -> bytes:
    """Create a deterministic unit-ish synthetic 512-d float32 embedding."""
    vec = [0.0] * dims
    vec[index % dims] = 1.0
    return struct.pack(f"<{dims}f", *vec)


def make_similar_embedding(index: int, angle: float, dims: int = 512) -> bytes:
    """Create a unit vector at a controlled angle from basis vector `index`."""
    vec = [0.0] * dims
    vec[index % dims] = math.cos(angle)
    vec[(index + 1) % dims] = math.sin(angle)
    return struct.pack(f"<{dims}f", *vec)


def _create_temp_db(tmp_path: Path, migrated: bool = True) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "ops.sqlite"
    schema_sql = (FIXTURES_DIR / "schema.sql").read_text(encoding="utf-8")
    seed_sql = (FIXTURES_DIR / "seed.sql").read_text(encoding="utf-8")
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(schema_sql)
        if migrated:
            conn.executescript(MIGRATION_SQL.read_text(encoding="utf-8"))
        conn.executescript(seed_sql)
        conn.commit()
    finally:
        conn.close()
    return db_path


def test_validate_name_and_category() -> None:
    assert validate_name("  Carol  ") == "Carol"
    assert validate_name("A") == "A"
    assert validate_name("X" * 40) == "X" * 40

    for bad in ("", "   ", "X" * 41, "Bad\nName", "Bad\x00Name", "Bad\x7f", 123, None):
        with pytest.raises(HTTPException) as exc:
            validate_name(bad)
        assert exc.value.status_code == 400

    for cat in ("keluarga", "teman", "service", "pengawasan", "diabaikan"):
        assert validate_category(cat) == cat
        assert validate_category(f"  {cat}  ") == cat

    for bad in ("", "unknown", "KELUARGA", None, 42):
        with pytest.raises(HTTPException) as exc:
            validate_category(bad)
        assert exc.value.status_code == 400


def test_cosine_similarity_edge_cases() -> None:
    a = make_embedding(0)
    b = make_embedding(1)
    zero = struct.pack("<512f", *([0.0] * 512))
    neg_a = struct.pack("<512f", *([-1.0] + [0.0] * 511))

    assert cosine_similarity(a, a) == pytest.approx(1.0)
    assert cosine_similarity(a, b) == pytest.approx(0.0)
    assert cosine_similarity(a, neg_a) == pytest.approx(-1.0)
    assert cosine_similarity(a, zero) == 0.0
    assert cosine_similarity(zero, zero) == 0.0
    assert cosine_similarity(b"", a) == 0.0
    assert cosine_similarity(None, a) == 0.0
    assert cosine_similarity(b"\x00\x01\x02", b"\x00\x01\x02") == 0.0
    assert cosine_similarity(a, struct.pack("<4f", 1.0, 0.0, 0.0, 0.0)) == 0.0


def test_open_rw_db_commit_and_rollback(tmp_path: Path) -> None:
    db_path = _create_temp_db(tmp_path)

    with open_rw_db(db_path) as conn:
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert str(mode).lower() == "wal"
        conn.execute(
            "INSERT INTO persons (name, category, created_at, updated_at) "
            "VALUES ('Committed', 'teman', '2026-12-31 10:00:00', '2026-12-31 10:00:00')"
        )

    with pytest.raises(RuntimeError):
        with open_rw_db(db_path) as conn:
            conn.execute(
                "INSERT INTO persons (name, category, created_at, updated_at) "
                "VALUES ('RolledBack', 'teman', '2026-12-31 10:00:00', '2026-12-31 10:00:00')"
            )
            raise RuntimeError("boom")

    with open_rw_db(db_path) as conn:
        names = [
            row["name"]
            for row in conn.execute("SELECT name FROM persons ORDER BY id").fetchall()
        ]
    assert "Committed" in names
    assert "RolledBack" not in names


def test_apply_template_rules_add_dedupe_replace_and_max(tmp_path: Path) -> None:
    db_path = _create_temp_db(tmp_path)

    with open_rw_db(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO persons (name, category, created_at, updated_at) "
            "VALUES ('Carol', 'teman', '2026-12-31 10:00:00', '2026-12-31 10:00:00')"
        )
        pid = int(cur.lastrowid)

        # First distinct embedding -> added.
        e0 = make_embedding(0)
        fid0, res0 = apply_template_rules(conn, pid, e0, 0.50, event_id=1)
        assert res0 == "added"
        assert fid0 is not None

        # Near-identical embedding (cos >= 0.92) -> duplicate_template.
        e0_near = make_similar_embedding(0, angle=0.1)  # cos ~0.995
        fid_dup, res_dup = apply_template_rules(conn, pid, e0_near, 0.99, event_id=2)
        assert res_dup == "duplicate_template"
        assert fid_dup is None

        # Fill up to AUTO_TEMPLATE_MAX (25), including one legacy JSON quality row.
        for i in range(1, AUTO_TEMPLATE_MAX):
            emb = make_embedding(i)
            fid, res = apply_template_rules(conn, pid, emb, 0.60 + i * 0.001, event_id=1)
            assert res == "added"
            assert fid is not None

        # Set face #2's quality to legacy JSON string '{"score": 0.25}' so it is the worst.
        worst_row = conn.execute(
            "SELECT id FROM faces WHERE person_id = ? ORDER BY id ASC LIMIT 1 OFFSET 1",
            (pid,),
        ).fetchone()
        worst_id = int(worst_row["id"])
        conn.execute(
            "UPDATE faces SET quality = ? WHERE id = ?",
            ('{"score": 0.25}', worst_id),
        )

        # Lower score than worst (0.25) -> max_templates (no replace).
        e_low = make_embedding(100)
        fid_low, res_low = apply_template_rules(conn, pid, e_low, 0.20, event_id=3)
        assert res_low == "max_templates"
        assert fid_low is None

        # Higher score than worst (0.25) -> replaced worst_id.
        e_high = make_embedding(101)
        fid_rep, res_rep = apply_template_rules(conn, pid, e_high, 0.88, event_id=3)
        assert res_rep == "replaced"
        assert fid_rep == worst_id

        count = conn.execute(
            "SELECT COUNT(*) AS cnt FROM faces WHERE person_id = ?", (pid,)
        ).fetchone()["cnt"]
        assert count == AUTO_TEMPLATE_MAX

        replaced_row = conn.execute(
            "SELECT quality, event_id FROM faces WHERE id = ?", (worst_id,)
        ).fetchone()
        assert replaced_row["quality"] == pytest.approx(0.88)
        assert replaced_row["event_id"] == 3


def test_event_actions_helpers_unmigrated_and_migrated(tmp_path: Path) -> None:
    unmigrated_db = _create_temp_db(tmp_path / "unmig", migrated=False)
    with open_rw_db(unmigrated_db) as conn:
        assert get_latest_handled_action(conn, 1) is None
        assert get_recent_event_actions(conn, 1) == []
        assert get_handled_event_ids(conn, [1, 2]) == set()

    migrated_db = _create_temp_db(tmp_path / "mig", migrated=True)
    with open_rw_db(migrated_db) as conn:
        insert_event_action(conn, action="add_template", actor="dashboard", event_id=1)
        assert get_latest_handled_action(conn, 1) is None
        assert get_handled_event_ids(conn, [1, 2]) == set()

        insert_event_action(
            conn,
            action="confirm",
            actor="telegram",
            event_id=1,
            person_id=1,
            person_name="Alice",
            category="keluarga",
            face_id=1,
        )
        latest = get_latest_handled_action(conn, 1)
        assert latest is not None
        assert latest["actor"] == "telegram"
        assert latest["action"] == "confirm"
        assert get_handled_event_ids(conn, [1, 2]) == {1}
        recent = get_recent_event_actions(conn, 1, limit=10)
        assert [r["action"] for r in recent] == ["confirm", "add_template"]


def test_dashboard_audit_write_permissions_and_read(tmp_path: Path) -> None:
    audit_dir = tmp_path / "audit_dir"
    audit_file = audit_dir / "dashboard_audit.jsonl"

    assert read_dashboard_audit(audit_file) == []

    for i in range(5):
        append_dashboard_audit(
            audit_file,
            action=f"action_{i}",
            target={"event_id": i},
            changes={"step": i},
            result="ok",
        )

    # Permissions: dir 0700, file 0600 (on POSIX).
    if os.name == "posix":
        assert stat.S_IMODE(audit_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(audit_file.stat().st_mode) == 0o600

    # Append a corrupt line and verify reader skips it gracefully.
    with audit_file.open("a", encoding="utf-8") as f:
        f.write("{not valid json\n")

    entries = read_dashboard_audit(audit_file, limit=3)
    assert len(entries) == 3
    assert [e["action"] for e in entries] == ["action_4", "action_3", "action_2"]
    assert entries[0]["actor"] == "dashboard"
    assert entries[0]["result"] == "ok"

    # Clamp limit to >= 1.
    one = read_dashboard_audit(audit_file, limit=0)
    assert len(one) == 1
    assert one[0]["action"] == "action_4"
