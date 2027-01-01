"""Event listing, detail, image, audit, and guarded Phase 2B action endpoints."""

from __future__ import annotations

import json
import math
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse

from app.auth import require_auth
from app.config import Settings, get_settings
from app.db import (
    WIB,
    format_stranger_label,
    open_ro_db,
    parse_quality_json,
    safe_image_path,
)
from app.gallery_ops import (
    DEFAULT_AUDIT_LIMIT,
    append_dashboard_audit,
    apply_template_rules,
    build_conflict_payload,
    extract_score,
    get_handled_event_ids,
    get_latest_handled_action,
    get_recent_event_actions,
    has_table,
    insert_event_action,
    now_wib,
    open_rw_db,
    read_dashboard_audit,
    reconcile_stranger_for_event,
    require_people_write_guard,
    sync_active_visit_group,
    sync_person_denormalized_events,
    validate_category,
    validate_name,
)

router = APIRouter()

_SUMMARY_COLUMNS = (
    "e.id, e.detected_at, e.visit_id, e.face_found, "
    "COALESCE(e.match_name, ep.name) AS match_name, "
    "COALESCE(e.match_category, ep.category) AS match_category, "
    "e.match_sim, "
    "e.suggest_name, e.suggest_sim, "
    "e.confirm_status, e.enroll_status, e.tg_status, "
    "e.stranger_id, e.stranger_hits, e.quality, "
    "e.photo_path, e.capture_path"
)

_DETAIL_COLUMNS = (
    f"{_SUMMARY_COLUMNS}, e.attempt, e.tg_message_id, e.tg_sent_at, e.other_sim, "
    "e.captured_at, e.match_person_id, e.enrolled_person_id, e.suggest_person_id"
)

_EVENTS_FROM_JOIN = "events e LEFT JOIN persons ep ON ep.id = e.enrolled_person_id"

_STATUS_FILTERS: dict[str, str] = {
    "all": "",
    "known": "COALESCE(e.match_name, ep.name) IS NOT NULL",
    "unknown": "COALESCE(e.match_name, ep.name) IS NULL AND e.suggest_name IS NULL",
    "suggest": "e.suggest_name IS NOT NULL AND COALESCE(e.match_name, ep.name) IS NULL",
    "suppressed": "e.tg_status = 'suppressed'",
    "confirmed": "e.confirm_status = 'confirmed'",
}


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _has_column(conn: sqlite3.Connection, table_name: str, column_name: str) -> bool:
    """Return True if column_name exists on table_name."""
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return any(row["name"] == column_name for row in rows)


def _extract_finite_float(value: Any) -> float | None:
    """Parse a finite numeric value while rejecting booleans."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        fval = float(value)
        return fval if math.isfinite(fval) else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            fval = float(text)
        except ValueError:
            return None
        return fval if math.isfinite(fval) else None
    return None


def _build_stranger_cluster(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    settings: Settings,
) -> dict[str, Any]:
    """Explain whether and why an event is linked to a stranger cluster (read-only)."""
    thresholds = {
        "px_h_min": float(settings.stranger_min_px),
        "frontal_min": float(settings.stranger_min_frontal),
        "sharp_min": float(settings.stranger_min_sharp),
        "conf_min": float(settings.stranger_min_conf),
    }
    base: dict[str, Any] = {
        "linked": False,
        "id": None,
        "label": None,
        "hits": None,
        "named": False,
        "reason": "not_clustered",
        "detail": None,
        "thresholds": thresholds,
    }

    stranger_id = row["stranger_id"]
    if stranger_id is not None:
        sid = int(stranger_id)
        named = False
        if has_table(conn, "strangers"):
            srow = conn.execute(
                "SELECT person_id FROM strangers WHERE id = ?",
                (sid,),
            ).fetchone()
            if srow is not None and srow["person_id"] is not None:
                named = True
        base.update(
            {
                "linked": True,
                "id": sid,
                "label": format_stranger_label(sid),
                "hits": row["stranger_hits"],
                "named": named,
                "reason": "clustered",
                "detail": None,
            }
        )
        return base

    if (
        row["match_person_id"] is not None
        or row["match_name"] is not None
        or row["enrolled_person_id"] is not None
        or row["enroll_status"] == "enrolled"
    ):
        base["reason"] = "known"
        base["detail"] = None
        return base

    if row["suggest_name"] is not None or row["suggest_person_id"] is not None:
        base["reason"] = "suggest"
        base["detail"] = row["suggest_name"] if row["suggest_name"] is not None else None
        return base

    if not row["face_found"]:
        base["reason"] = "no_face"
        base["detail"] = None
        return base

    raw_quality = row["quality"]
    parsed_quality: Any = None
    if isinstance(raw_quality, str) and raw_quality.strip():
        try:
            parsed_quality = json.loads(raw_quality)
        except (TypeError, ValueError):
            parsed_quality = None

    if not isinstance(parsed_quality, dict):
        base["reason"] = "low_quality"
        base["detail"] = "quality unavailable"
        return base

    failed_parts: list[str] = []
    px_failed = False

    px_h = _extract_finite_float(parsed_quality.get("px_h"))
    if px_h is None:
        px_failed = True
        failed_parts.append("px_h missing")
    elif px_h < thresholds["px_h_min"]:
        px_failed = True
        failed_parts.append(f"px_h {px_h:.1f} < {thresholds['px_h_min']:.1f}")

    for key, min_key in (
        ("frontal", "frontal_min"),
        ("sharp", "sharp_min"),
        ("conf", "conf_min"),
    ):
        val = _extract_finite_float(parsed_quality.get(key))
        min_val = thresholds[min_key]
        if val is None:
            failed_parts.append(f"{key} missing")
        elif val < min_val:
            failed_parts.append(f"{key} {val:.2f} < {min_val:.2f}")

    if px_failed:
        base["reason"] = "too_small"
        base["detail"] = ", ".join(failed_parts)
        return base

    if failed_parts:
        base["reason"] = "low_quality"
        base["detail"] = ", ".join(failed_parts)
        return base

    base["reason"] = "not_clustered"
    base["detail"] = None
    return base


def _row_to_summary(
    row: sqlite3.Row,
    settings: Settings,
    *,
    has_tg_reason: bool = False,
) -> dict[str, Any]:
    match_name = row["match_name"]
    suggest_name = row["suggest_name"]
    has_photo = safe_image_path(row["photo_path"], settings.captures_dir) is not None
    has_capture = safe_image_path(row["capture_path"], settings.captures_dir) is not None

    return {
        "id": row["id"],
        "detected_at": row["detected_at"],
        "visit_id": row["visit_id"],
        "face_found": bool(row["face_found"]),
        "match": (
            {
                "name": match_name,
                "category": row["match_category"],
                "sim": row["match_sim"],
            }
            if match_name is not None
            else None
        ),
        "suggest": (
            {
                "name": suggest_name,
                "sim": row["suggest_sim"],
            }
            if suggest_name is not None
            else None
        ),
        "confirm_status": row["confirm_status"],
        "enroll_status": row["enroll_status"],
        "tg_status": row["tg_status"],
        "tg_reason": row["tg_reason"] if has_tg_reason else None,
        "stranger_id": row["stranger_id"],
        "stranger_hits": row["stranger_hits"],
        "quality": parse_quality_json(row["quality"]),
        "has_photo": has_photo,
        "has_capture": has_capture,
    }


def _serve_event_image(event_id: int, column: str, settings: Settings) -> FileResponse:
    if column not in {"photo_path", "capture_path"}:
        raise HTTPException(status_code=404, detail="not found")
    with open_ro_db(settings.db_path) as conn:
        row = conn.execute(
            f"SELECT {column} FROM events WHERE id = ?",
            (event_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="event not found")
    safe_path = safe_image_path(row[column], settings.captures_dir)
    if safe_path is None:
        raise HTTPException(status_code=404, detail="image not found")
    return FileResponse(safe_path, media_type="image/jpeg")


@router.get("/api/events")
def list_events(
    from_dt: str | None = Query(default=None, alias="from"),
    to_dt: str | None = Query(default=None, alias="to"),
    status: str = Query(default="all"),
    category: str | None = Query(default=None),
    q: str | None = Query(default=None),
    limit: int = Query(default=50),
    offset: int = Query(default=0),
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """List events with WIB date range, status, category, text search, and pagination."""
    clamped_limit = max(1, min(limit, 200))
    clamped_offset = max(0, offset)

    status_key = (status or "all").strip().lower()
    if status_key not in _STATUS_FILTERS:
        raise HTTPException(status_code=400, detail="invalid status filter")

    from_val = from_dt.strip() if from_dt else None
    to_val = to_dt.strip() if to_dt else None
    if not from_val and not to_val:
        now = datetime.now(WIB)
        from_val = (now - timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
        to_val = now.strftime("%Y-%m-%d %H:%M:%S")

    clauses: list[str] = []
    params: list[Any] = []

    if from_val:
        clauses.append("e.detected_at >= ?")
        params.append(from_val)
    if to_val:
        clauses.append("e.detected_at <= ?")
        params.append(to_val)

    status_clause = _STATUS_FILTERS[status_key]
    if status_clause:
        clauses.append(status_clause)

    category_val = category.strip() if category else ""
    if category_val:
        clauses.append("LOWER(COALESCE(e.match_category, ep.category, '')) = LOWER(?)")
        params.append(category_val)

    query_text = q.strip().lower() if q else ""
    if query_text:
        like_pattern = f"%{_escape_like(query_text)}%"
        clauses.append(
            "("
            "LOWER(COALESCE(e.match_name, ep.name, '')) LIKE ? ESCAPE '\\' "
            "OR LOWER(COALESCE(e.suggest_name, '')) LIKE ? ESCAPE '\\' "
            "OR (e.stranger_id IS NOT NULL AND ("
            "LOWER(printf('tamu-%02d', e.stranger_id)) LIKE ? ESCAPE '\\' "
            "OR CAST(e.stranger_id AS TEXT) LIKE ? ESCAPE '\\'"
            "))"
            ")"
        )
        params.extend([like_pattern, like_pattern, like_pattern, like_pattern])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

    with open_ro_db(settings.db_path) as conn:
        has_tg_reason = _has_column(conn, "events", "tg_reason")
        select_cols = (
            f"{_SUMMARY_COLUMNS}, e.tg_reason" if has_tg_reason else _SUMMARY_COLUMNS
        )
        total_row = conn.execute(
            f"SELECT COUNT(*) AS cnt FROM {_EVENTS_FROM_JOIN} {where_sql}",
            params,
        ).fetchone()
        total = int(total_row["cnt"]) if total_row else 0

        rows = conn.execute(
            f"SELECT {select_cols} FROM {_EVENTS_FROM_JOIN} {where_sql} "
            "ORDER BY e.id DESC LIMIT ? OFFSET ?",
            [*params, clamped_limit, clamped_offset],
        ).fetchall()
        event_actions_exists = has_table(conn, "event_actions")
        handled_ids = (
            get_handled_event_ids(conn, [int(row["id"]) for row in rows])
            if event_actions_exists
            else set()
        )

    items: list[dict[str, Any]] = []
    for row in rows:
        item = _row_to_summary(row, settings, has_tg_reason=has_tg_reason)
        if event_actions_exists:
            item["handled"] = int(row["id"]) in handled_ids
        items.append(item)

    return {
        "total": total,
        "limit": clamped_limit,
        "offset": clamped_offset,
        "writes_enabled": bool(settings.allow_people_writes),
        "items": items,
    }


@router.get("/api/events/{event_id}")
def get_event(
    event_id: int,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Return full detail for a single event including Phase 2B action history."""
    with open_ro_db(settings.db_path) as conn:
        has_tg_reason = _has_column(conn, "events", "tg_reason")
        detail_cols = (
            f"{_DETAIL_COLUMNS}, e.tg_reason" if has_tg_reason else _DETAIL_COLUMNS
        )
        row = conn.execute(
            f"SELECT {detail_cols} FROM {_EVENTS_FROM_JOIN} WHERE e.id = ?",
            (event_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="event not found")
        actions = get_recent_event_actions(conn, event_id, limit=10)
        latest_handled = get_latest_handled_action(conn, event_id)
        stranger_cluster = _build_stranger_cluster(conn, row, settings)

    detail = _row_to_summary(row, settings, has_tg_reason=has_tg_reason)
    detail.update(
        {
            "attempt": row["attempt"],
            "tg_message_id": row["tg_message_id"],
            "tg_sent_at": row["tg_sent_at"],
            "other_sim": row["other_sim"],
            "photo_url": f"/api/events/{event_id}/photo" if detail["has_photo"] else None,
            "capture_url": (
                f"/api/events/{event_id}/capture" if detail["has_capture"] else None
            ),
            "captured_at": row["captured_at"],
            "writes_enabled": bool(settings.allow_people_writes),
            "actions": actions,
            "handled_by": latest_handled["actor"] if latest_handled is not None else None,
            "handled_action": (
                latest_handled["action"] if latest_handled is not None else None
            ),
            "handled_at": (
                latest_handled["created_at"] if latest_handled is not None else None
            ),
            "stranger_cluster": stranger_cluster,
        }
    )
    return detail


@router.get("/api/events/{event_id}/photo")
def get_event_photo(
    event_id: int,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> FileResponse:
    """Serve the face crop JPEG for an event if safely inside captures_dir."""
    return _serve_event_image(event_id, "photo_path", settings)


@router.get("/api/events/{event_id}/capture")
def get_event_capture(
    event_id: int,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> FileResponse:
    """Serve the full frame capture JPEG for an event if safely inside captures_dir."""
    return _serve_event_image(event_id, "capture_path", settings)


async def _parse_optional_json(request: Request) -> dict[str, Any]:
    raw = await request.body()
    if not raw or not raw.strip():
        return {}
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="invalid JSON body")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="invalid JSON body")
    return payload


@router.post("/api/events/{event_id}/confirm")
async def confirm_event(
    event_id: int,
    request: Request,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> Any:
    """Confirm/enroll an event to an existing or new person with conflict checks."""
    require_people_write_guard(request, settings)
    payload = await _parse_optional_json(request)
    force = bool(payload.get("force", False))
    ts = now_wib()

    with open_rw_db(settings.db_path) as conn:
        event = conn.execute(
            "SELECT id, visit_id, face_found, embedding, quality, match_person_id, match_sim, "
            "suggest_person_id, suggest_sim, stranger_id "
            "FROM events WHERE id = ?",
            (event_id,),
        ).fetchone()
        if event is None:
            raise HTTPException(status_code=404, detail="event not found")
        if not event["face_found"] or not event["embedding"]:
            raise HTTPException(status_code=400, detail="no face to enroll")

        latest = get_latest_handled_action(conn, event_id)
        if latest is not None and not force:
            if latest["actor"] == "telegram":
                return JSONResponse(
                    status_code=409,
                    content=build_conflict_payload(
                        latest, "already handled via Telegram"
                    ),
                )
            if latest["actor"] == "dashboard":
                reconciled = reconcile_stranger_for_event(
                    conn, event_id, latest["person_id"]
                )
                return {
                    "ok": True,
                    "already": True,
                    "event_id": event_id,
                    "handled_by": "dashboard",
                    "handled_action": latest["action"],
                    "person_id": latest["person_id"],
                    "person_name": latest["person_name"],
                    "category": latest["category"],
                    "face_id": latest["face_id"],
                    "at": latest["created_at"],
                    "stranger_reconciled": reconciled,
                }

        person_id_raw = payload.get("person_id")
        name_raw = payload.get("name")
        category_raw = payload.get("category")

        if person_id_raw is not None:
            if isinstance(person_id_raw, bool) or not isinstance(person_id_raw, int):
                raise HTTPException(status_code=400, detail="invalid person_id")
            person = conn.execute(
                "SELECT id, name, category FROM persons WHERE id = ?",
                (person_id_raw,),
            ).fetchone()
            if person is None:
                raise HTTPException(status_code=404, detail="person not found")
            pid = int(person["id"])
            pname = str(person["name"])
            pcat = str(person["category"])
        elif name_raw is not None:
            pname = validate_name(name_raw)
            existing = conn.execute(
                "SELECT id, name, category FROM persons WHERE name = ? COLLATE NOCASE LIMIT 1",
                (pname,),
            ).fetchone()
            if existing is not None:
                pid = int(existing["id"])
                pname = str(existing["name"])
                pcat = str(existing["category"])
                if category_raw is not None:
                    new_cat = validate_category(category_raw)
                    if new_cat != pcat:
                        pcat = new_cat
                        conn.execute(
                            "UPDATE persons SET category = ?, updated_at = ? WHERE id = ?",
                            (pcat, ts, pid),
                        )
                        sync_person_denormalized_events(conn, pid, pname, pcat)
            else:
                if category_raw is None:
                    raise HTTPException(status_code=400, detail="category is required")
                pcat = validate_category(category_raw)
                cur = conn.execute(
                    "INSERT INTO persons (name, category, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?)",
                    (pname, pcat, ts, ts),
                )
                pid = int(cur.lastrowid)
        else:
            default_pid = event["suggest_person_id"] or event["match_person_id"]
            if default_pid is None:
                raise HTTPException(
                    status_code=400, detail="person_id or name required"
                )
            person = conn.execute(
                "SELECT id, name, category FROM persons WHERE id = ?",
                (int(default_pid),),
            ).fetchone()
            if person is None:
                raise HTTPException(status_code=404, detail="person not found")
            pid = int(person["id"])
            pname = str(person["name"])
            pcat = str(person["category"])

        score = extract_score(event["quality"])
        face_id, tmpl_result = apply_template_rules(
            conn,
            person_id=pid,
            embedding=bytes(event["embedding"]),
            score=score,
            event_id=event_id,
            created_at=ts,
        )

        new_match_sim = event["match_sim"]
        if new_match_sim is None and event["suggest_sim"] is not None:
            new_match_sim = event["suggest_sim"]

        conn.execute(
            "UPDATE events SET "
            "  match_person_id = ?, "
            "  match_name = ?, "
            "  match_category = ?, "
            "  match_sim = ?, "
            "  confirm_status = 'confirmed', "
            "  enroll_status = 'enrolled', "
            "  enrolled_person_id = ? "
            "WHERE id = ?",
            (pid, pname, pcat, new_match_sim, pid, event_id),
        )
        insert_event_action(
            conn,
            action="confirm",
            event_id=event_id,
            person_id=pid,
            person_name=pname,
            category=pcat,
            face_id=face_id,
            detail=tmpl_result,
            created_at=ts,
        )
        reconcile_stranger_for_event(conn, event_id, pid)

    append_dashboard_audit(
        settings.dashboard_audit_file,
        action="confirm",
        target={"event_id": event_id, "person_id": pid, "face_id": face_id},
        changes={
            "person_name": pname,
            "category": pcat,
            "template": tmpl_result,
            "force": force,
        },
        result="ok",
    )
    sync_active_visit_group(settings, event["visit_id"], pname, pcat)
    return {
        "ok": True,
        "event_id": event_id,
        "person_id": pid,
        "person_name": pname,
        "category": pcat,
        "face_id": face_id,
        "template": tmpl_result,
        "already": False,
    }


@router.post("/api/events/{event_id}/reject")
async def reject_event(
    event_id: int,
    request: Request,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> Any:
    """Reject an event with Telegram conflict check and dashboard idempotency."""
    require_people_write_guard(request, settings)
    payload = await _parse_optional_json(request)
    force = bool(payload.get("force", False))
    ts = now_wib()

    with open_rw_db(settings.db_path) as conn:
        event = conn.execute("SELECT id FROM events WHERE id = ?", (event_id,)).fetchone()
        if event is None:
            raise HTTPException(status_code=404, detail="event not found")

        latest = get_latest_handled_action(conn, event_id)
        if latest is not None and not force:
            if latest["actor"] == "telegram":
                return JSONResponse(
                    status_code=409,
                    content=build_conflict_payload(
                        latest, "already handled via Telegram"
                    ),
                )
            if latest["actor"] == "dashboard":
                return {
                    "ok": True,
                    "already": True,
                    "event_id": event_id,
                    "handled_by": "dashboard",
                    "handled_action": latest["action"],
                    "person_id": latest["person_id"],
                    "person_name": latest["person_name"],
                    "category": latest["category"],
                    "face_id": latest["face_id"],
                    "at": latest["created_at"],
                }

        conn.execute(
            "UPDATE events SET confirm_status = 'rejected' WHERE id = ?",
            (event_id,),
        )
        insert_event_action(
            conn,
            action="reject",
            event_id=event_id,
            created_at=ts,
        )

    append_dashboard_audit(
        settings.dashboard_audit_file,
        action="reject",
        target={"event_id": event_id},
        changes={"force": force},
        result="ok",
    )
    return {"ok": True, "already": False, "event_id": event_id}


@router.post("/api/events/{event_id}/ignore")
async def ignore_event(
    event_id: int,
    request: Request,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> Any:
    """Ignore an event (records event_actions without modifying event columns)."""
    require_people_write_guard(request, settings)
    payload = await _parse_optional_json(request)
    force = bool(payload.get("force", False))
    ts = now_wib()

    with open_rw_db(settings.db_path) as conn:
        event = conn.execute("SELECT id FROM events WHERE id = ?", (event_id,)).fetchone()
        if event is None:
            raise HTTPException(status_code=404, detail="event not found")

        latest = get_latest_handled_action(conn, event_id)
        if latest is not None and not force:
            if latest["actor"] == "telegram":
                return JSONResponse(
                    status_code=409,
                    content=build_conflict_payload(
                        latest, "already handled via Telegram"
                    ),
                )
            if latest["actor"] == "dashboard":
                return {
                    "ok": True,
                    "already": True,
                    "event_id": event_id,
                    "handled_by": "dashboard",
                    "handled_action": latest["action"],
                    "person_id": latest["person_id"],
                    "person_name": latest["person_name"],
                    "category": latest["category"],
                    "face_id": latest["face_id"],
                    "at": latest["created_at"],
                }

        insert_event_action(
            conn,
            action="ignore",
            event_id=event_id,
            created_at=ts,
        )

    append_dashboard_audit(
        settings.dashboard_audit_file,
        action="ignore",
        target={"event_id": event_id},
        changes={"force": force},
        result="ok",
    )
    return {"ok": True, "already": False, "event_id": event_id}


@router.get("/api/audit")
def get_dashboard_audit(
    limit: int = Query(default=DEFAULT_AUDIT_LIMIT),
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Return newest-first dashboard gallery/event audit JSONL entries."""
    return {"items": read_dashboard_audit(settings.dashboard_audit_file, limit=limit)}
