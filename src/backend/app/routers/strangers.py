"""Unknown stranger cluster endpoints (reads RO, promote guarded RW)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse

from app.auth import require_auth
from app.config import Settings, get_settings
from app.db import (
    format_stranger_label,
    open_ro_db,
    parse_face_score,
    safe_image_path,
)
from app.gallery_ops import (
    append_dashboard_audit,
    apply_template_rules,
    build_conflict_payload,
    extract_score,
    get_latest_handled_action,
    insert_event_action,
    now_wib,
    open_rw_db,
    reconcile_stranger_for_event,
    require_people_write_guard,
    sync_active_visit_group,
    sync_person_denormalized_events,
    validate_category,
    validate_name,
)

router = APIRouter()


@router.get("/api/strangers")
def list_strangers(
    include_named: bool = Query(default=False),
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """List stranger clusters ordered by last_seen DESC (never embeddings)."""
    if include_named:
        where_sql = ""
    else:
        where_sql = (
            "WHERE s.person_id IS NULL "
            "AND NOT EXISTS ("
            "  SELECT 1 FROM events ev WHERE ev.id = s.event_id AND ("
            "    ev.enrolled_person_id IS NOT NULL "
            "    OR ev.match_person_id IS NOT NULL "
            "    OR ev.enroll_status = 'enrolled' "
            "    OR ev.confirm_status = 'confirmed'"
            "  )"
            ")"
        )
    with open_ro_db(settings.db_path) as conn:
        rows = conn.execute(
            "SELECT "
            "  s.id, s.hits, s.first_seen, s.last_seen, s.person_id, "
            "  s.last_notified, s.quality, s.event_id, "
            "  e.photo_path AS event_photo_path "
            "FROM strangers s "
            "LEFT JOIN events e ON e.id = s.event_id "
            f"{where_sql} "
            "ORDER BY s.last_seen DESC"
        ).fetchall()

    items: list[dict[str, Any]] = []
    for row in rows:
        has_thumb = safe_image_path(row["event_photo_path"], settings.captures_dir) is not None
        items.append(
            {
                "id": row["id"],
                "label": format_stranger_label(row["id"]),
                "hits": row["hits"],
                "first_seen": row["first_seen"],
                "last_seen": row["last_seen"],
                "person_id": row["person_id"],
                "last_notified": row["last_notified"],
                "quality_score": parse_face_score(row["quality"]),
                "event_id": row["event_id"],
                "thumb_url": f"/api/strangers/{row['id']}/photo" if has_thumb else None,
            }
        )

    return {
        "writes_enabled": bool(settings.allow_people_writes),
        "items": items,
    }


@router.get("/api/strangers/{stranger_id}/photo")
def get_stranger_photo(
    stranger_id: int,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> FileResponse:
    """Serve the linked event's face crop JPEG for a stranger cluster."""
    with open_ro_db(settings.db_path) as conn:
        row = conn.execute(
            "SELECT e.photo_path "
            "FROM strangers s "
            "LEFT JOIN events e ON e.id = s.event_id "
            "WHERE s.id = ?",
            (stranger_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="stranger not found")
    safe_path = safe_image_path(row["photo_path"], settings.captures_dir)
    if safe_path is None:
        raise HTTPException(status_code=404, detail="photo not found")
    return FileResponse(safe_path, media_type="image/jpeg")


@router.post("/api/strangers/{stranger_id}/promote")
async def promote_stranger(
    stranger_id: int,
    request: Request,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> Any:
    """Promote an unknown stranger cluster to a known person and confirm its event."""
    require_people_write_guard(request, settings)
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="invalid JSON body")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="invalid JSON body")

    name = validate_name(payload.get("name"))
    category_raw = payload.get("category")
    force = bool(payload.get("force", False))
    ts = now_wib()

    with open_rw_db(settings.db_path) as conn:
        stranger = conn.execute(
            "SELECT id, quality, event_id, person_id, last_seen FROM strangers WHERE id = ?",
            (stranger_id,),
        ).fetchone()
        if stranger is None:
            raise HTTPException(status_code=404, detail="stranger not found")

        if stranger["person_id"] is not None:
            existing_pid = int(stranger["person_id"])
            person_row = conn.execute(
                "SELECT name, category FROM persons WHERE id = ?",
                (existing_pid,),
            ).fetchone()
            handled_at = stranger["last_seen"]
            if stranger["event_id"] is not None:
                latest_existing = get_latest_handled_action(
                    conn, int(stranger["event_id"])
                )
                if latest_existing is not None and latest_existing["created_at"]:
                    handled_at = latest_existing["created_at"]
            return {
                "ok": True,
                "already": True,
                "reason": "already_promoted",
                "stranger_id": stranger_id,
                "event_id": stranger["event_id"],
                "person_id": existing_pid,
                "person_name": (
                    str(person_row["name"]) if person_row is not None else None
                ),
                "category": (
                    str(person_row["category"]) if person_row is not None else None
                ),
                "handled_by": "dashboard",
                "handled_action": "promote_stranger",
                "handled_at": handled_at,
            }

        event_id = stranger["event_id"]
        if event_id is None:
            raise HTTPException(status_code=400, detail="no face to enroll")

        event = conn.execute(
            "SELECT id, visit_id, face_found, embedding, quality, match_sim, suggest_sim "
            "FROM events WHERE id = ?",
            (int(event_id),),
        ).fetchone()
        if event is None or not event["face_found"] or not event["embedding"]:
            raise HTTPException(status_code=400, detail="no face to enroll")

        event_id_int = int(event["id"])
        latest = get_latest_handled_action(conn, event_id_int)
        if latest is not None and not force:
            if latest["actor"] == "dashboard":
                reconcile_stranger_for_event(
                    conn, event_id_int, latest["person_id"]
                )
                return {
                    "ok": True,
                    "already": True,
                    "handled_by": "dashboard",
                    "handled_action": latest["action"],
                    "person_id": latest["person_id"],
                    "person_name": latest["person_name"],
                    "category": latest["category"],
                    "face_id": latest["face_id"],
                    "at": latest["created_at"],
                    "event_id": event_id_int,
                    "stranger_id": stranger_id,
                }
            if latest["actor"] == "telegram":
                return JSONResponse(
                    status_code=409,
                    content=build_conflict_payload(
                        latest, "already handled via Telegram"
                    ),
                )

        existing = conn.execute(
            "SELECT id, name, category FROM persons WHERE name = ? COLLATE NOCASE LIMIT 1",
            (name,),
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
            pcat = (
                validate_category(category_raw)
                if category_raw is not None
                else "teman"
            )
            pname = name
            cur = conn.execute(
                "INSERT INTO persons (name, category, created_at, updated_at) "
                "VALUES (?, ?, ?, ?)",
                (pname, pcat, ts, ts),
            )
            pid = int(cur.lastrowid)

        stranger_score = parse_face_score(stranger["quality"])
        score = stranger_score if stranger_score is not None else extract_score(event["quality"])
        face_id, tmpl_result = apply_template_rules(
            conn,
            person_id=pid,
            embedding=bytes(event["embedding"]),
            score=score,
            event_id=event_id_int,
            created_at=ts,
        )

        new_match_sim = event["match_sim"]
        if new_match_sim is None and event["suggest_sim"] is not None:
            new_match_sim = event["suggest_sim"]

        conn.execute(
            "UPDATE strangers SET person_id = ? WHERE id = ?",
            (pid, stranger_id),
        )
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
            (pid, pname, pcat, new_match_sim, pid, event_id_int),
        )
        insert_event_action(
            conn,
            action="promote_stranger",
            event_id=event_id_int,
            person_id=pid,
            person_name=pname,
            category=pcat,
            face_id=face_id,
            detail=tmpl_result,
            created_at=ts,
        )
        reconcile_stranger_for_event(conn, event_id_int, pid)

    append_dashboard_audit(
        settings.dashboard_audit_file,
        action="promote_stranger",
        target={
            "stranger_id": stranger_id,
            "event_id": event_id_int,
            "person_id": pid,
            "face_id": face_id,
        },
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
        "stranger_id": stranger_id,
        "event_id": event_id_int,
        "person_id": pid,
        "person_name": pname,
        "category": pcat,
        "face_id": face_id,
        "template": tmpl_result,
        "already": False,
    }
