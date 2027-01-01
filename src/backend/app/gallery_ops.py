"""Phase 2B gallery, people, event action, conflict detection, and audit helpers."""

from __future__ import annotations

import json
import math
import os
import sqlite3
import struct
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import HTTPException, Request

from app.config import Settings
from app.db import WIB, parse_face_score

VALID_CATEGORIES: tuple[str, ...] = (
    "keluarga",
    "teman",
    "service",
    "pengawasan",
    "diabaikan",
)
HANDLED_ACTIONS: frozenset[str] = frozenset(
    {"confirm", "reject", "ignore", "promote_stranger"}
)
TEMPLATE_DEDUPE_SIM = 0.92
AUTO_TEMPLATE_MAX = 25
DEFAULT_AUDIT_LIMIT = 50
MAX_AUDIT_LIMIT = 200


def now_wib() -> str:
    """Return the current timestamp in WIB formatted as YYYY-MM-DD HH:MM:SS."""
    return datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")


@contextmanager
def open_rw_db(db_path: str | Path) -> Iterator[sqlite3.Connection]:
    """Open SQLite read-write with WAL and busy timeout inside a short transaction."""
    conn = sqlite3.connect(str(db_path), timeout=3)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=3000;")
    conn.execute("PRAGMA journal_mode=WAL;")
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def has_table(conn: sqlite3.Connection, table_name: str) -> bool:
    """Return True if the given table exists in SQLite."""
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1",
        (table_name,),
    ).fetchone()
    return row is not None


def check_people_writes_enabled(settings: Settings) -> None:
    """Raise 403 when CCTV_DASH_ALLOW_PEOPLE_WRITES is disabled."""
    if not settings.allow_people_writes:
        raise HTTPException(status_code=403, detail="people writes disabled")


def check_csrf(request: Request) -> None:
    """Require X-CCTV-CSRF: 1 header and same-origin Origin/Referer when present."""
    if request.headers.get("X-CCTV-CSRF") != "1":
        raise HTTPException(status_code=403, detail="csrf validation failed")

    host = request.headers.get("host", "").lower()
    origin = request.headers.get("origin")
    if origin:
        if urlparse(origin).netloc.lower() != host:
            raise HTTPException(status_code=403, detail="csrf origin mismatch")
        return

    referer = request.headers.get("referer")
    if referer:
        if urlparse(referer).netloc.lower() != host:
            raise HTTPException(status_code=403, detail="csrf origin mismatch")


def require_people_write_guard(request: Request, settings: Settings) -> None:
    """Enforce both the people writes feature flag and CSRF checks."""
    check_people_writes_enabled(settings)
    check_csrf(request)


def validate_name(raw: Any) -> str:
    """Validate and trim a person name (1..40 chars, no ASCII control characters)."""
    if not isinstance(raw, str):
        raise HTTPException(status_code=400, detail="invalid person name")
    name = raw.strip()
    if not name or len(name) > 40:
        raise HTTPException(status_code=400, detail="invalid person name")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise HTTPException(status_code=400, detail="invalid person name")
    return name


def validate_category(raw: Any) -> str:
    """Validate a person category against VALID_CATEGORIES."""
    if not isinstance(raw, str):
        raise HTTPException(status_code=400, detail="invalid category")
    category = raw.strip()
    if category not in VALID_CATEGORIES:
        raise HTTPException(status_code=400, detail="invalid category")
    return category


def cosine_similarity(blob_a: bytes | None, blob_b: bytes | None) -> float:
    """Compute cosine similarity between two little-endian float32 embedding BLOBs.

    Returns 0.0 for empty, mismatched, invalid-length, or zero-norm vectors.
    """
    if not blob_a or not blob_b:
        return 0.0
    if len(blob_a) != len(blob_b) or len(blob_a) % 4 != 0:
        return 0.0
    count = len(blob_a) // 4
    if count == 0:
        return 0.0
    fmt = f"<{count}f"
    vec_a = struct.unpack(fmt, blob_a)
    vec_b = struct.unpack(fmt, blob_b)
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for a, b in zip(vec_a, vec_b):
        dot += a * b
        norm_a += a * a
        norm_b += b * b
    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0
    denom = math.sqrt(norm_a) * math.sqrt(norm_b)
    if denom <= 0.0:
        return 0.0
    return dot / denom


def apply_template_rules(
    conn: sqlite3.Connection,
    person_id: int,
    embedding: bytes,
    score: float,
    event_id: int | None,
    created_at: str | None = None,
) -> tuple[int | None, str]:
    """Apply dedupe (>=0.92) and cap (25, replace worst if higher score) template rules."""
    ts = created_at or now_wib()
    numeric_score = float(score)
    rows = conn.execute(
        "SELECT id, embedding, quality FROM faces WHERE person_id = ? ORDER BY id ASC",
        (person_id,),
    ).fetchall()

    for row in rows:
        if cosine_similarity(embedding, row["embedding"]) >= TEMPLATE_DEDUPE_SIM:
            return None, "duplicate_template"

    if len(rows) < AUTO_TEMPLATE_MAX:
        cur = conn.execute(
            "INSERT INTO faces (person_id, embedding, quality, event_id, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (person_id, embedding, numeric_score, event_id, ts),
        )
        return int(cur.lastrowid), "added"

    worst_id: int | None = None
    worst_score = float("inf")
    for row in rows:
        parsed = parse_face_score(row["quality"])
        face_score = parsed if parsed is not None else -1.0
        if face_score < worst_score:
            worst_score = face_score
            worst_id = int(row["id"])

    if worst_id is not None and numeric_score > worst_score:
        conn.execute(
            "UPDATE faces SET embedding = ?, quality = ?, event_id = ?, created_at = ? "
            "WHERE id = ?",
            (embedding, numeric_score, event_id, ts, worst_id),
        )
        return worst_id, "replaced"

    return None, "max_templates"


def get_latest_handled_action(
    conn: sqlite3.Connection,
    event_id: int,
) -> sqlite3.Row | None:
    """Return the latest HANDLED_ACTIONS row for event_id, or None."""
    if not has_table(conn, "event_actions"):
        return None
    placeholders = ", ".join("?" for _ in HANDLED_ACTIONS)
    params: list[Any] = [event_id, *sorted(HANDLED_ACTIONS)]
    return conn.execute(
        f"SELECT id, event_id, actor, action, person_id, person_name, category, "
        f"face_id, detail, created_at "
        f"FROM event_actions "
        f"WHERE event_id = ? AND action IN ({placeholders}) "
        f"ORDER BY id DESC LIMIT 1",
        params,
    ).fetchone()


def get_handled_event_ids(
    conn: sqlite3.Connection,
    event_ids: list[int],
) -> set[int]:
    """Return the subset of event_ids that have a HANDLED_ACTIONS row."""
    if not event_ids or not has_table(conn, "event_actions"):
        return set()
    id_placeholders = ", ".join("?" for _ in event_ids)
    action_placeholders = ", ".join("?" for _ in HANDLED_ACTIONS)
    params: list[Any] = [*event_ids, *sorted(HANDLED_ACTIONS)]
    rows = conn.execute(
        f"SELECT DISTINCT event_id FROM event_actions "
        f"WHERE event_id IN ({id_placeholders}) "
        f"AND action IN ({action_placeholders})",
        params,
    ).fetchall()
    return {int(row["event_id"]) for row in rows if row["event_id"] is not None}


def get_recent_event_actions(
    conn: sqlite3.Connection,
    event_id: int,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Return the newest event_actions rows for event_id."""
    if not has_table(conn, "event_actions"):
        return []
    rows = conn.execute(
        "SELECT id, actor, action, person_name, category, face_id, created_at, detail "
        "FROM event_actions "
        "WHERE event_id = ? "
        "ORDER BY id DESC LIMIT ?",
        (event_id, limit),
    ).fetchall()
    return [
        {
            "id": row["id"],
            "actor": row["actor"],
            "action": row["action"],
            "person_name": row["person_name"],
            "category": row["category"],
            "face_id": row["face_id"],
            "created_at": row["created_at"],
            "detail": row["detail"],
        }
        for row in rows
    ]


def insert_event_action(
    conn: sqlite3.Connection,
    *,
    action: str,
    actor: str = "dashboard",
    event_id: int | None = None,
    person_id: int | None = None,
    person_name: str | None = None,
    category: str | None = None,
    face_id: int | None = None,
    detail: str | None = None,
    created_at: str | None = None,
) -> int:
    """Insert a row into event_actions and return its ID."""
    ts = created_at or now_wib()
    cur = conn.execute(
        "INSERT INTO event_actions "
        "(event_id, actor, action, person_id, person_name, category, face_id, detail, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (event_id, actor, action, person_id, person_name, category, face_id, detail, ts),
    )
    return int(cur.lastrowid)


def build_conflict_payload(row: sqlite3.Row, detail: str) -> dict[str, Any]:
    """Format a Telegram conflict or dashboard idempotent payload from an event_actions row."""
    return {
        "detail": detail,
        "handled_by": row["actor"],
        "handled_action": row["action"],
        "person_id": row["person_id"],
        "person_name": row["person_name"],
        "category": row["category"],
        "face_id": row["face_id"],
        "at": row["created_at"],
    }


def _resolve_now_dt(now_ts: datetime | float | int | None = None) -> datetime:
    """Resolve an optional clock override into a WIB timezone-aware datetime."""
    if now_ts is None:
        return datetime.now(WIB)
    if isinstance(now_ts, datetime):
        return now_ts if now_ts.tzinfo is not None else now_ts.replace(tzinfo=WIB)
    return datetime.fromtimestamp(float(now_ts), tz=WIB)


def _visit_is_active(
    events_path: Path,
    visit_id: int,
    *,
    max_age_s: float = 20.0,
    now_dt: datetime | None = None,
) -> bool:
    """Return True if visit_id has a fresh person/visit_start line not followed by visit_end."""
    if not events_path.is_file():
        return False
    with events_path.open("rb") as fh:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        fh.seek(max(0, size - 131072))
        tail = fh.read().decode("utf-8", "replace")
    now = now_dt if now_dt is not None else datetime.now(WIB)
    cutoff = (now - timedelta(seconds=max_age_s)).strftime("%Y-%m-%d %H:%M:%S")
    last_ts: str | None = None
    ended = False
    for raw in tail.splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            obj = json.loads(raw)
        except Exception:
            continue
        if obj.get("visit") != visit_id:
            continue
        ev_type = obj.get("type")
        if ev_type == "visit_end":
            ended = True
        elif ev_type in ("person", "visit_start"):
            ts = obj.get("ts")
            if isinstance(ts, str) and ts >= cutoff:
                last_ts = ts
                ended = False
    return last_ts is not None and not ended


def _write_visit_group(
    state_dir: Path,
    visit_id: int,
    group: str,
    name: str | None,
    *,
    fallback: bool,
    now_s: str,
) -> None:
    """Atomically write <state_dir>/visit_group.json."""
    state_dir.mkdir(parents=True, exist_ok=True)
    target = state_dir / "visit_group.json"
    data = {
        "visit": visit_id,
        "group": group,
        "name": name,
        "src": "match",
        "fallback": fallback,
        "ts": now_s,
    }
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, target)


def find_recent_visit_for_person(
    conn: sqlite3.Connection,
    person_id: int,
    *,
    lookback_minutes: int = 15,
    now_dt: datetime | None = None,
) -> int | None:
    """Return the newest visit_id for person_id within the last lookback_minutes, or None."""
    now = now_dt if now_dt is not None else datetime.now(WIB)
    cutoff = (now - timedelta(minutes=lookback_minutes)).strftime("%Y-%m-%d %H:%M:%S")
    row = conn.execute(
        "SELECT visit_id FROM events "
        "WHERE (match_person_id = ? OR enrolled_person_id = ?) "
        "AND detected_at >= ? "
        "AND visit_id IS NOT NULL "
        "ORDER BY id DESC LIMIT 1",
        (person_id, person_id, cutoff),
    ).fetchone()
    if row is None or row["visit_id"] is None:
        return None
    try:
        vid = int(row["visit_id"])
    except (TypeError, ValueError):
        return None
    return vid if vid > 0 else None


def sync_active_visit_group(
    settings: Settings,
    visit_id: Any,
    name: str,
    category: str,
    *,
    max_age_s: float = 20.0,
    now_ts: datetime | float | int | None = None,
) -> bool:
    """If the visit is still active in motion logs, publish the known identity to
    <state_dir>/visit_group.json so motion updates the TV popup immediately.

    Returns True when the file was written. Never raises.
    """
    try:
        if visit_id is None:
            return False
        try:
            vid = int(visit_id)
        except (TypeError, ValueError):
            return False
        if vid <= 0:
            return False
        now_dt = _resolve_now_dt(now_ts)
        if not _visit_is_active(
            Path(settings.motion_events_path), vid, max_age_s=max_age_s, now_dt=now_dt
        ):
            return False
        _write_visit_group(
            Path(settings.state_dir),
            vid,
            category,
            name,
            fallback=False,
            now_s=now_dt.strftime("%Y-%m-%d %H:%M:%S"),
        )
        return True
    except Exception:
        return False


def sync_active_visit_for_person(
    settings: Settings,
    person_id: int,
    name: str | None = None,
    category: str | None = None,
    deleted: bool = False,
    *,
    max_age_s: float = 20.0,
    lookback_minutes: int = 15,
    now_ts: datetime | float | int | None = None,
    visit_id: Any = None,
    db_path: str | Path | None = None,
) -> bool:
    """Sync <state_dir>/visit_group.json when a person is edited or deleted during an active visit.

    On edit (deleted=False), writes the updated name/category with src='match', fallback=False.
    On delete (deleted=True), writes an admin downgrade marker (group='tidak_dikenal',
    name=None, src='match', fallback=False) so motion.VisitTracker.set_bot_group() accepts
    the downgrade instead of rejecting it under `elif fallback: win = False`.

    Returns True when the file was written. Never raises.
    """
    try:
        now_dt = _resolve_now_dt(now_ts)
        vid: int | None = None
        if visit_id is not None:
            try:
                parsed = int(visit_id)
            except (TypeError, ValueError):
                return False
            if parsed <= 0:
                return False
            vid = parsed
        else:
            target_db = Path(db_path if db_path is not None else settings.db_path)
            if not target_db.is_file():
                return False
            conn = sqlite3.connect(f"file:{target_db}?mode=ro", uri=True, timeout=2)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA busy_timeout=2000;")
                conn.execute("PRAGMA query_only=ON;")
                vid = find_recent_visit_for_person(
                    conn,
                    person_id,
                    lookback_minutes=lookback_minutes,
                    now_dt=now_dt,
                )
            finally:
                conn.close()
        if vid is None:
            return False
        if not _visit_is_active(
            Path(settings.motion_events_path), vid, max_age_s=max_age_s, now_dt=now_dt
        ):
            return False
        now_s = now_dt.strftime("%Y-%m-%d %H:%M:%S")
        if deleted:
            _write_visit_group(
                Path(settings.state_dir),
                vid,
                "tidak_dikenal",
                None,
                fallback=False,
                now_s=now_s,
            )
        else:
            if category is None:
                return False
            _write_visit_group(
                Path(settings.state_dir),
                vid,
                str(category),
                name,
                fallback=False,
                now_s=now_s,
            )
        return True
    except Exception:
        return False


def _as_positive_int(value: Any) -> int | None:
    """Return value as a positive int, or None for booleans/null/non-positive values."""
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def reconcile_stranger_for_event(
    conn: sqlite3.Connection,
    event_id: int,
    person_id: int | None = None,
) -> bool:
    """Link an event's stranger cluster to a known person if still unlinked.

    Never overwrites an existing non-null strangers.person_id. Returns True only
    when a row actually changed. Tolerates missing strangers table or column.
    """
    try:
        ev = conn.execute(
            "SELECT stranger_id, match_person_id, enrolled_person_id "
            "FROM events WHERE id = ?",
            (event_id,),
        ).fetchone()
        if ev is None:
            return False
        sid = _as_positive_int(ev["stranger_id"])
        if sid is None:
            return False

        pid = (
            _as_positive_int(person_id)
            or _as_positive_int(ev["enrolled_person_id"])
            or _as_positive_int(ev["match_person_id"])
        )
        if pid is None:
            return False

        person = conn.execute(
            "SELECT 1 FROM persons WHERE id = ? LIMIT 1",
            (pid,),
        ).fetchone()
        if person is None:
            return False

        cur = conn.execute(
            "UPDATE strangers SET person_id = ? WHERE id = ? AND person_id IS NULL",
            (pid, sid),
        )
        return cur.rowcount > 0
    except sqlite3.OperationalError:
        return False


def sync_person_denormalized_events(
    conn: sqlite3.Connection,
    person_id: int,
    name: str,
    category: str,
) -> None:
    """Update denormalized name/category fields on events referencing person_id."""
    conn.execute(
        "UPDATE events SET match_name = ?, match_category = ? WHERE match_person_id = ?",
        (name, category, person_id),
    )
    conn.execute(
        "UPDATE events SET match_name = ?, match_category = ? WHERE enrolled_person_id = ?",
        (name, category, person_id),
    )
    conn.execute(
        "UPDATE events SET suggest_name = ? WHERE suggest_person_id = ?",
        (name, person_id),
    )


def append_dashboard_audit(
    audit_file: Path,
    *,
    action: str,
    target: dict[str, Any],
    changes: dict[str, Any] | None = None,
    result: str = "ok",
    note: str | None = None,
) -> dict[str, Any]:
    """Append a structured dashboard audit entry to the JSONL file (dir 0700, file 0600)."""
    ts = now_wib()
    entry_id = f"{ts.replace(' ', 'T').replace(':', '')}-{uuid.uuid4().hex[:8]}"
    entry: dict[str, Any] = {
        "id": entry_id,
        "ts": ts,
        "actor": "dashboard",
        "action": action,
        "target": target,
        "changes": changes or {},
        "result": result,
        "note": note,
    }
    audit_file.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(audit_file.parent, 0o700)
    except OSError:
        pass

    line = json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n"
    fd = os.open(str(audit_file), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, line.encode("utf-8"))
    finally:
        os.close(fd)
    try:
        os.chmod(audit_file, 0o600)
    except OSError:
        pass
    return entry


def read_dashboard_audit(
    audit_file: Path,
    limit: int = DEFAULT_AUDIT_LIMIT,
) -> list[dict[str, Any]]:
    """Read newest-first dashboard audit JSONL entries (limit clamped to 1..200)."""
    clamped = max(1, min(MAX_AUDIT_LIMIT, limit))
    if not audit_file.is_file():
        return []
    entries: list[dict[str, Any]] = []
    try:
        raw_lines = audit_file.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for raw_line in raw_lines:
        text = raw_line.strip()
        if not text:
            continue
        try:
            item = json.loads(text)
        except ValueError:
            continue
        if isinstance(item, dict):
            entries.append(item)
    entries.reverse()
    return entries[:clamped]


def extract_score(raw_quality: Any) -> float:
    """Return numeric score from quality JSON/float, defaulting to 0.0."""
    parsed = parse_face_score(raw_quality)
    return parsed if parsed is not None else 0.0
