"""Phase 3B end-to-end integration tests & frontend static audit (T32).

Covers:
- Reported bug reproduction journey (stale stranger linked to an already
  dashboard-confirmed event): defensive filter hides it immediately, repeat
  confirm returns already=True and repairs strangers.person_id with zero
  duplicate faces/actions/audit, subsequent promote is idempotent.
- Fresh stranger confirm journey: visible in GET /api/strangers -> confirm ->
  strangers.person_id set -> disappears from default list -> visible in
  include_named=true -> subsequent promote returns already=True without dupes.
- Fresh stranger promote journey: visible in GET /api/strangers -> promote
  returns already=False, links person_id, updates event, writes audit ->
  disappears from default list -> repeat promote returns already=True.
- Backfill SQL E2E test (`pipeline/migrations/phase3b_reconcile_strangers.sql`):
  2 stale rows repaired, 1 already-linked intact, 1 truly unknown intact,
  1 orphan (missing person) left NULL, verification query on non-orphan rows
  returns 0, and second execution modifies 0 rows.
- Static frontend Phase 3B audit: promoteAlready key in EN/ID, 100% EN/ID key
  parity across all 6 locale pairs, strangers.js handles res.already / reload /
  focus+visibility cleanup, eventModal.js calls onUpdated on confirm+already,
  CSP safety (no innerHTML, no external URLs except SVG NS, no inline
  script/on*=, no banned Phase 1 strings), and node --check on all 28 JS files.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import struct
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import load_settings
from app.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[3]
REAL_FRONTEND_DIR = REPO_ROOT / "src" / "frontend"
MIGRATION_PHASE2B = REPO_ROOT / "docs" / "reference" / "migrations" / "phase2b.sql"
MIGRATION_PHASE3B = REPO_ROOT / "pipeline" / "migrations" / "phase3b_reconcile_strangers.sql"

CSRF_HEADER = {"X-CCTV-CSRF": "1"}
WIB = timezone(timedelta(hours=7))


def _fake_embedding(seed: float) -> bytes:
    """Create a deterministic 512-dim float32 embedding blob."""
    return struct.pack("<512f", *[seed + (i * 0.0001) for i in range(512)])


def _parse_locale_keys(path: Path) -> set[str]:
    text = path.read_text(encoding="utf-8")
    return set(re.findall(r'^\s*"([^"]+)"\s*:', text, flags=re.MULTILINE))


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
) -> tuple[Any, Any, Path]:
    audit_file = tmp_path / "cfg" / "dashboard_audit.jsonl"
    env: dict[str, str] = {
        **fixture_env["env"],
        "CCTV_DASH_ALLOW_PEOPLE_WRITES": "1",
        "CCTV_DASH_DASHBOARD_AUDIT_FILE": str(audit_file),
    }
    settings = load_settings(env)
    _apply_phase2b_migration(settings.db_path)
    return create_app(settings), settings, audit_file


def _login(app: Any, password: str) -> TestClient:
    tc = TestClient(app)
    resp = tc.post("/api/login", json={"password": password})
    assert resp.status_code == 204
    return tc


def _count_rows(db_path: Path, table: str) -> int:
    conn = sqlite3.connect(db_path)
    try:
        return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    finally:
        conn.close()


def _count_audit_lines(audit_file: Path) -> int:
    if not audit_file.exists():
        return 0
    return sum(
        1 for line in audit_file.read_text(encoding="utf-8").splitlines() if line.strip()
    )


def _get_stranger_person_id(db_path: Path, stranger_id: int) -> int | None:
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT person_id FROM strangers WHERE id = ?", (stranger_id,)
        ).fetchone()
        assert row is not None
        return row[0]
    finally:
        conn.close()


def _seed_stranger_event(
    db_path: Path,
    *,
    emb_seed: float,
    detected_at: str,
    quality_score: float = 0.85,
    match_person_id: int | None = None,
    match_name: str | None = None,
    match_category: str | None = None,
    enrolled_person_id: int | None = None,
    confirm_status: str | None = None,
    enroll_status: str | None = None,
    stranger_person_id: int | None = None,
) -> tuple[int, int]:
    """Insert a synthetic event + stranger cluster linked in both directions."""
    quality_json = json.dumps({"score": quality_score, "px_h": 110, "frontal": 0.9})
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.execute(
            "INSERT INTO events "
            "(detected_at, visit_id, face_found, embedding, quality, "
            " match_person_id, match_name, match_category, enrolled_person_id, "
            " confirm_status, enroll_status, tg_status) "
            "VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, 'sent')",
            (
                detected_at,
                91001,
                _fake_embedding(emb_seed),
                quality_json,
                match_person_id,
                match_name,
                match_category,
                enrolled_person_id,
                confirm_status,
                enroll_status,
            ),
        )
        event_id = int(cur.lastrowid)
        scur = conn.execute(
            "INSERT INTO strangers "
            "(embedding, first_seen, last_seen, hits, quality, event_id, person_id) "
            "VALUES (?, ?, ?, 2, ?, ?, ?)",
            (
                _fake_embedding(emb_seed),
                detected_at,
                detected_at,
                quality_score,
                event_id,
                stranger_person_id,
            ),
        )
        stranger_id = int(scur.lastrowid)
        conn.execute(
            "UPDATE events SET stranger_id = ? WHERE id = ?",
            (stranger_id, event_id),
        )
        conn.commit()
        return event_id, stranger_id
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 1. Reported bug reproduction journey (stale dashboard-confirmed cluster)
# ---------------------------------------------------------------------------


def test_reported_bug_journey_defensive_filter_reconcile_and_idempotency(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    app, settings, audit_file = _build_app(fixture_env, tmp_path)
    now_s = datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")

    # Mirror live bug with synthetic data: person Casey already confirmed on event,
    # but strangers.person_id stayed NULL.
    conn = sqlite3.connect(settings.db_path)
    try:
        pcur = conn.execute(
            "INSERT INTO persons (name, category, created_at, updated_at) "
            "VALUES ('Casey', 'teman', ?, ?)",
            (now_s, now_s),
        )
        person_id = int(pcur.lastrowid)
        conn.commit()
    finally:
        conn.close()

    event_id, stranger_id = _seed_stranger_event(
        settings.db_path,
        emb_seed=0.42,
        detected_at=now_s,
        match_person_id=person_id,
        match_name="Casey",
        match_category="teman",
        enrolled_person_id=person_id,
        confirm_status="confirmed",
        enroll_status="enrolled",
        stranger_person_id=None,
    )

    conn = sqlite3.connect(settings.db_path)
    try:
        fcur = conn.execute(
            "INSERT INTO faces (person_id, event_id, embedding, quality, created_at) "
            "VALUES (?, ?, ?, '0.85', ?)",
            (person_id, event_id, _fake_embedding(0.42), now_s),
        )
        face_id = int(fcur.lastrowid)
        conn.execute(
            "INSERT INTO event_actions "
            "(actor, action, event_id, person_id, person_name, category, face_id, created_at) "
            "VALUES ('dashboard', 'confirm', ?, ?, 'Casey', 'teman', ?, ?)",
            (event_id, person_id, face_id, now_s),
        )
        conn.commit()
    finally:
        conn.close()

    faces_before = _count_rows(settings.db_path, "faces")
    actions_before = _count_rows(settings.db_path, "event_actions")
    audit_before = _count_audit_lines(audit_file)

    tc = _login(app, fixture_env["password"])

    # Defensive filter immediately excludes the stale cluster.
    r_list = tc.get("/api/strangers")
    assert r_list.status_code == 200
    assert stranger_id not in {item["id"] for item in r_list.json()["items"]}

    r_named = tc.get("/api/strangers?include_named=true")
    assert r_named.status_code == 200
    assert stranger_id in {item["id"] for item in r_named.json()["items"]}

    # Event detail clearly shows handled_by == "dashboard".
    r_ev = tc.get(f"/api/events/{event_id}")
    assert r_ev.status_code == 200
    assert r_ev.json()["handled_by"] == "dashboard"

    # Repeat confirm returns already=True AND repairs strangers.person_id.
    r_confirm = tc.post(
        f"/api/events/{event_id}/confirm",
        json={"person_id": person_id},
        headers=CSRF_HEADER,
    )
    assert r_confirm.status_code == 200
    cbody = r_confirm.json()
    assert cbody["ok"] is True
    assert cbody["already"] is True
    assert cbody["stranger_reconciled"] is True
    assert _get_stranger_person_id(settings.db_path, stranger_id) == person_id

    # Default list still excludes it; include_named=true shows person_id populated.
    r_list_after = tc.get("/api/strangers")
    assert stranger_id not in {item["id"] for item in r_list_after.json()["items"]}

    r_named_after = tc.get("/api/strangers?include_named=true")
    row_after = next(
        item for item in r_named_after.json()["items"] if item["id"] == stranger_id
    )
    assert row_after["person_id"] == person_id

    # Promote on the reconciled cluster is idempotent (already=True, zero mutation).
    r_promote = tc.post(
        f"/api/strangers/{stranger_id}/promote",
        json={"name": "Casey", "category": "teman"},
        headers=CSRF_HEADER,
    )
    assert r_promote.status_code == 200
    pbody = r_promote.json()
    assert pbody["ok"] is True
    assert pbody["already"] is True
    assert pbody["person_id"] == person_id

    # Zero duplicate faces, event_actions, or audit entries across idempotent calls.
    assert _count_rows(settings.db_path, "faces") == faces_before
    assert _count_rows(settings.db_path, "event_actions") == actions_before
    assert _count_audit_lines(audit_file) == audit_before


# ---------------------------------------------------------------------------
# 2. Fresh stranger confirm journey
# ---------------------------------------------------------------------------


def test_fresh_stranger_confirm_journey(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    app, settings, audit_file = _build_app(fixture_env, tmp_path)
    now_s = datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")
    event_id, stranger_id = _seed_stranger_event(
        settings.db_path, emb_seed=0.71, detected_at=now_s
    )
    tc = _login(app, fixture_env["password"])

    # Initially appears in Unknown list.
    assert stranger_id in {i["id"] for i in tc.get("/api/strangers").json()["items"]}

    # Confirm from event modal as new synthetic person.
    r_confirm = tc.post(
        f"/api/events/{event_id}/confirm",
        json={"name": "Dana", "category": "teman"},
        headers=CSRF_HEADER,
    )
    assert r_confirm.status_code == 200
    cbody = r_confirm.json()
    assert cbody["already"] is False
    pid = cbody["person_id"]
    assert _get_stranger_person_id(settings.db_path, stranger_id) == pid

    # Disappears from default list; appears in include_named=true with person_id.
    assert stranger_id not in {i["id"] for i in tc.get("/api/strangers").json()["items"]}
    named_row = next(
        i
        for i in tc.get("/api/strangers?include_named=true").json()["items"]
        if i["id"] == stranger_id
    )
    assert named_row["person_id"] == pid

    faces_after = _count_rows(settings.db_path, "faces")
    actions_after = _count_rows(settings.db_path, "event_actions")
    audit_after = _count_audit_lines(audit_file)

    # Subsequent promote returns already=True with zero duplicates.
    r_promote = tc.post(
        f"/api/strangers/{stranger_id}/promote",
        json={"name": "Dana", "category": "teman"},
        headers=CSRF_HEADER,
    )
    assert r_promote.status_code == 200
    assert r_promote.json()["already"] is True
    assert _count_rows(settings.db_path, "faces") == faces_after
    assert _count_rows(settings.db_path, "event_actions") == actions_after
    assert _count_audit_lines(audit_file) == audit_after


# ---------------------------------------------------------------------------
# 3. Fresh stranger promote journey
# ---------------------------------------------------------------------------


def test_fresh_stranger_promote_journey(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    app, settings, audit_file = _build_app(fixture_env, tmp_path)
    now_s = datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")
    event_id, stranger_id = _seed_stranger_event(
        settings.db_path, emb_seed=0.93, detected_at=now_s
    )
    tc = _login(app, fixture_env["password"])

    assert stranger_id in {i["id"] for i in tc.get("/api/strangers").json()["items"]}

    audit_before = _count_audit_lines(audit_file)
    r_promote = tc.post(
        f"/api/strangers/{stranger_id}/promote",
        json={"name": "Evan", "category": "service"},
        headers=CSRF_HEADER,
    )
    assert r_promote.status_code == 200
    pbody = r_promote.json()
    assert pbody["ok"] is True
    assert pbody["already"] is False
    pid = pbody["person_id"]
    assert _get_stranger_person_id(settings.db_path, stranger_id) == pid

    # Event updated & audit written.
    ev = tc.get(f"/api/events/{event_id}").json()
    assert ev["confirm_status"] == "confirmed"
    assert ev["enroll_status"] == "enrolled"
    assert ev["handled_by"] == "dashboard"
    assert _count_audit_lines(audit_file) == audit_before + 1

    # Disappears from default list.
    assert stranger_id not in {i["id"] for i in tc.get("/api/strangers").json()["items"]}

    faces_after = _count_rows(settings.db_path, "faces")
    actions_after = _count_rows(settings.db_path, "event_actions")
    audit_after = _count_audit_lines(audit_file)

    # Repeat promote returns already=True with zero duplicates.
    r_repeat = tc.post(
        f"/api/strangers/{stranger_id}/promote",
        json={"name": "Evan", "category": "service"},
        headers=CSRF_HEADER,
    )
    assert r_repeat.status_code == 200
    assert r_repeat.json()["already"] is True
    assert _count_rows(settings.db_path, "faces") == faces_after
    assert _count_rows(settings.db_path, "event_actions") == actions_after
    assert _count_audit_lines(audit_file) == audit_after


# ---------------------------------------------------------------------------
# 4. Backfill SQL E2E test
# ---------------------------------------------------------------------------


def test_backfill_sql_migration_idempotent_and_selective(tmp_path: Path) -> None:
    db_path = tmp_path / "backfill_test.sqlite"
    schema_sql = (REPO_ROOT / "docs" / "reference" / "fixtures" / "schema.sql").read_text(
        encoding="utf-8"
    )
    sql = MIGRATION_PHASE3B.read_text(encoding="utf-8")

    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(schema_sql)
        ts = "2027-01-01 03:00:00"
        conn.execute(
            "INSERT INTO persons (id, name, category, created_at, updated_at) "
            "VALUES (7, 'PersonA', 'teman', ?, ?), (8, 'PersonB', 'teman', ?, ?)",
            (ts, ts, ts, ts),
        )
        # 2 stale rows (enrolled/confirmed, valid persons, strangers.person_id IS NULL)
        conn.execute(
            "INSERT INTO events (id, detected_at, face_found, match_person_id, "
            "enrolled_person_id, confirm_status, enroll_status) "
            "VALUES (101, ?, 1, 7, 7, 'confirmed', 'enrolled'), "
            "       (102, ?, 1, 8, NULL, 'confirmed', NULL)",
            (ts, ts),
        )
        # 1 already-linked row
        conn.execute(
            "INSERT INTO events (id, detected_at, face_found, match_person_id, "
            "enrolled_person_id, confirm_status, enroll_status) "
            "VALUES (103, ?, 1, 7, 7, 'confirmed', 'enrolled')",
            (ts,),
        )
        # 1 truly unknown row
        conn.execute(
            "INSERT INTO events (id, detected_at, face_found) VALUES (104, ?, 1)",
            (ts,),
        )
        # 1 orphan row pointing at a missing person id 999
        conn.execute(
            "INSERT INTO events (id, detected_at, face_found, enrolled_person_id, "
            "confirm_status, enroll_status) VALUES (105, ?, 1, 999, 'confirmed', 'enrolled')",
            (ts,),
        )
        conn.executemany(
            "INSERT INTO strangers (id, embedding, first_seen, last_seen, hits, event_id, person_id) "
            "VALUES (?, ?, ?, ?, 1, ?, ?)",
            [
                (17, _fake_embedding(0.11), ts, ts, 101, None),  # stale -> 7
                (18, _fake_embedding(0.22), ts, ts, 102, None),  # stale -> 8
                (19, _fake_embedding(0.33), ts, ts, 103, 7),     # already linked -> stays 7
                (20, _fake_embedding(0.44), ts, ts, 104, None),  # truly unknown -> stays NULL
                (21, _fake_embedding(0.55), ts, ts, 105, None),  # orphan -> stays NULL
            ],
        )
        conn.commit()

        before_1 = conn.total_changes
        conn.executescript(sql)
        first_run_changes = conn.total_changes - before_1
        assert first_run_changes == 2

        rows = dict(conn.execute("SELECT id, person_id FROM strangers").fetchall())
        assert rows == {17: 7, 18: 8, 19: 7, 20: None, 21: None}

        # Verification query for valid-person rows returns 0.
        stale_valid = conn.execute(
            "SELECT COUNT(*) FROM strangers s "
            "LEFT JOIN events e ON e.id = s.event_id "
            "JOIN persons p ON p.id = COALESCE(e.enrolled_person_id, e.match_person_id) "
            "WHERE s.person_id IS NULL "
            "  AND e.id IS NOT NULL "
            "  AND (e.enrolled_person_id IS NOT NULL "
            "       OR e.match_person_id IS NOT NULL "
            "       OR e.enroll_status = 'enrolled' "
            "       OR e.confirm_status = 'confirmed')"
        ).fetchone()[0]
        assert stale_valid == 0

        # Running migration a second time changes 0 rows.
        before_2 = conn.total_changes
        conn.executescript(sql)
        assert conn.total_changes - before_2 == 0
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 5. Static frontend Phase 3B audit
# ---------------------------------------------------------------------------


def test_frontend_phase3b_promote_already_and_locale_parity() -> None:
    locales_dir = REAL_FRONTEND_DIR / "js" / "locales"
    addons_dir = REAL_FRONTEND_DIR / "js" / "addons"

    people_en = _parse_locale_keys(locales_dir / "people.en.js")
    people_id = _parse_locale_keys(locales_dir / "people.id.js")
    assert "p2b.strangers.promoteAlready" in people_en
    assert "p2b.strangers.promoteAlready" in people_id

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


def test_frontend_phase3b_strangers_and_event_modal_behavior() -> None:
    strangers_js = (REAL_FRONTEND_DIR / "js" / "views" / "strangers.js").read_text(
        encoding="utf-8"
    )
    assert "payload.already === true" in strangers_js
    assert "p2b.strangers.promoteAlready" in strangers_js
    assert "await load();" in strangers_js
    assert 'document.addEventListener("visibilitychange"' in strangers_js
    assert 'window.addEventListener("focus"' in strangers_js
    assert 'document.removeEventListener("visibilitychange"' in strangers_js
    assert 'window.removeEventListener("focus"' in strangers_js

    modal_js = (REAL_FRONTEND_DIR / "js" / "components" / "eventModal.js").read_text(
        encoding="utf-8"
    )
    assert "p2b.modal.confirmAlready" in modal_js
    assert "if (onUpdated) onUpdated();" in modal_js
    assert "await loadAndRender();" in modal_js


def test_frontend_phase3b_csp_no_innerhtml_and_node_check() -> None:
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
