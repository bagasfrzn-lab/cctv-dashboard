"""Known persons and face template endpoints (reads RO, writes guarded RW)."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse

from app.auth import require_auth
from app.config import Settings, get_settings
from app.db import open_ro_db, parse_face_score, safe_image_path
from app.gallery_ops import (
    append_dashboard_audit,
    apply_template_rules,
    build_conflict_payload,
    extract_score,
    find_recent_visit_for_person,
    get_latest_handled_action,
    insert_event_action,
    now_wib,
    open_rw_db,
    reconcile_stranger_for_event,
    require_people_write_guard,
    sync_active_visit_for_person,
    sync_person_denormalized_events,
    validate_category,
    validate_name,
)

router = APIRouter()

_PERSON_SUMMARY_SELECT = (
    "SELECT "
    "  p.id, p.name, p.category, p.created_at, p.updated_at, "
    "  (SELECT COUNT(*) FROM faces f WHERE f.person_id = p.id) AS face_count, "
    "  (SELECT MAX(e.detected_at) FROM events e WHERE e.match_person_id = p.id) AS last_seen, "
    "  (SELECT MAX(e.tg_sent_at) FROM events e WHERE e.match_person_id = p.id) AS last_tg_sent_at "
    "FROM persons p"
)


def _row_to_person(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "category": row["category"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "face_count": int(row["face_count"] or 0),
        "last_seen": row["last_seen"],
        "last_tg_sent_at": row["last_tg_sent_at"],
    }


@router.get("/api/persons")
def list_persons(
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """List known persons ordered alphabetically with face counts and last seen times."""
    with open_ro_db(settings.db_path) as conn:
        rows = conn.execute(
            f"{_PERSON_SUMMARY_SELECT} ORDER BY p.name COLLATE NOCASE ASC"
        ).fetchall()
    return {
        "writes_enabled": bool(settings.allow_people_writes),
        "items": [_row_to_person(row) for row in rows],
    }


@router.get("/api/persons/{person_id}")
def get_person(
    person_id: int,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Return a single person and their face template metadata (never embeddings)."""
    with open_ro_db(settings.db_path) as conn:
        person_row = conn.execute(
            f"{_PERSON_SUMMARY_SELECT} WHERE p.id = ?",
            (person_id,),
        ).fetchone()
        if person_row is None:
            raise HTTPException(status_code=404, detail="person not found")

        face_rows = conn.execute(
            "SELECT "
            "  f.id, f.created_at, f.quality, f.event_id, "
            "  e.detected_at AS event_detected_at, "
            "  e.photo_path AS event_photo_path "
            "FROM faces f "
            "LEFT JOIN events e ON e.id = f.event_id "
            "WHERE f.person_id = ? "
            "ORDER BY f.id DESC",
            (person_id,),
        ).fetchall()

    faces: list[dict[str, Any]] = []
    for row in face_rows:
        has_thumb = safe_image_path(row["event_photo_path"], settings.captures_dir) is not None
        faces.append(
            {
                "id": row["id"],
                "created_at": row["created_at"],
                "quality_score": parse_face_score(row["quality"]),
                "event_id": row["event_id"],
                "event_detected_at": row["event_detected_at"],
                "thumb_url": f"/api/faces/{row['id']}/thumb" if has_thumb else None,
            }
        )

    return {
        "writes_enabled": bool(settings.allow_people_writes),
        "person": _row_to_person(person_row),
        "faces": faces,
    }


@router.get("/api/faces/{face_id}/thumb")
def get_face_thumb(
    face_id: int,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> FileResponse:
    """Serve the linked event's face crop JPEG for a face template."""
    with open_ro_db(settings.db_path) as conn:
        row = conn.execute(
            "SELECT e.photo_path "
            "FROM faces f "
            "LEFT JOIN events e ON e.id = f.event_id "
            "WHERE f.id = ?",
            (face_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="face not found")
    safe_path = safe_image_path(row["photo_path"], settings.captures_dir)
    if safe_path is None:
        raise HTTPException(status_code=404, detail="thumbnail not found")
    return FileResponse(safe_path, media_type="image/jpeg")


@router.post("/api/persons", status_code=201)
async def create_person(
    request: Request,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> Any:
    """Create a new known person (guarded write)."""
    require_people_write_guard(request, settings)
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="invalid JSON body")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="invalid JSON body")

    name = validate_name(payload.get("name"))
    category = validate_category(payload.get("category"))
    ts = now_wib()

    with open_rw_db(settings.db_path) as conn:
        existing = conn.execute(
            "SELECT id FROM persons WHERE name = ? COLLATE NOCASE LIMIT 1",
            (name,),
        ).fetchone()
        if existing is not None:
            return JSONResponse(
                status_code=409,
                content={"detail": "name exists", "person_id": int(existing["id"])},
            )
        cur = conn.execute(
            "INSERT INTO persons (name, category, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (name, category, ts, ts),
        )
        pid = int(cur.lastrowid)
        insert_event_action(
            conn,
            action="add_person",
            event_id=None,
            person_id=pid,
            person_name=name,
            category=category,
            detail=None,
            created_at=ts,
        )

    append_dashboard_audit(
        settings.dashboard_audit_file,
        action="add_person",
        target={"person_id": pid},
        changes={"name": name, "category": category},
        result="ok",
    )
    return {"id": pid, "name": name, "category": category}


@router.patch("/api/persons/{person_id}")
async def update_person(
    person_id: int,
    request: Request,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> Any:
    """Update a person's name and/or category and sync denormalized event columns."""
    require_people_write_guard(request, settings)
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="invalid JSON body")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="invalid JSON body")

    has_name = "name" in payload and payload["name"] is not None
    has_category = "category" in payload and payload["category"] is not None
    if not has_name and not has_category:
        raise HTTPException(status_code=400, detail="no changes provided")

    new_name_in = validate_name(payload["name"]) if has_name else None
    new_category_in = validate_category(payload["category"]) if has_category else None
    ts = now_wib()

    with open_rw_db(settings.db_path) as conn:
        current = conn.execute(
            "SELECT id, name, category FROM persons WHERE id = ?",
            (person_id,),
        ).fetchone()
        if current is None:
            raise HTTPException(status_code=404, detail="person not found")

        old_name = str(current["name"])
        old_category = str(current["category"])
        new_name = new_name_in if new_name_in is not None else old_name
        new_category = new_category_in if new_category_in is not None else old_category

        if has_name:
            conflict = conn.execute(
                "SELECT id FROM persons WHERE name = ? COLLATE NOCASE AND id != ? LIMIT 1",
                (new_name, person_id),
            ).fetchone()
            if conflict is not None:
                return JSONResponse(
                    status_code=409,
                    content={"detail": "name exists", "person_id": int(conflict["id"])},
                )

        conn.execute(
            "UPDATE persons SET name = ?, category = ?, updated_at = ? WHERE id = ?",
            (new_name, new_category, ts, person_id),
        )
        if new_name != old_name or new_category != old_category:
            sync_person_denormalized_events(conn, person_id, new_name, new_category)

        changes = {
            "old_name": old_name,
            "new_name": new_name,
            "old_category": old_category,
            "new_category": new_category,
        }
        insert_event_action(
            conn,
            action="edit_person",
            event_id=None,
            person_id=person_id,
            person_name=new_name,
            category=new_category,
            detail=json.dumps(changes, ensure_ascii=False),
            created_at=ts,
        )
        updated_row = conn.execute(
            f"{_PERSON_SUMMARY_SELECT} WHERE p.id = ?",
            (person_id,),
        ).fetchone()

    append_dashboard_audit(
        settings.dashboard_audit_file,
        action="edit_person",
        target={"person_id": person_id},
        changes=changes,
        result="ok",
    )
    visit_group_synced = sync_active_visit_for_person(
        settings,
        person_id,
        name=new_name,
        category=new_category,
        deleted=False,
    )
    return {
        "ok": True,
        "person": _row_to_person(updated_row),
        "visit_group_synced": visit_group_synced,
    }


@router.delete("/api/persons/{person_id}")
def delete_person(
    person_id: int,
    request: Request,
    confirm_name: str = Query(default=""),
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Delete a person and their face templates while preserving event name history."""
    require_people_write_guard(request, settings)
    ts = now_wib()

    with open_rw_db(settings.db_path) as conn:
        current = conn.execute(
            "SELECT id, name, category FROM persons WHERE id = ?",
            (person_id,),
        ).fetchone()
        if current is None:
            raise HTTPException(status_code=404, detail="person not found")

        person_name = str(current["name"])
        person_category = str(current["category"])
        if confirm_name.strip().lower() != person_name.strip().lower():
            raise HTTPException(status_code=400, detail="confirm_name mismatch")

        count_row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM faces WHERE person_id = ?",
            (person_id,),
        ).fetchone()
        deleted_faces = int(count_row["cnt"]) if count_row else 0

        candidate_visit_id = find_recent_visit_for_person(conn, person_id)

        conn.execute("DELETE FROM faces WHERE person_id = ?", (person_id,))
        conn.execute(
            "UPDATE events SET match_person_id = NULL WHERE match_person_id = ?",
            (person_id,),
        )
        conn.execute(
            "UPDATE events SET enrolled_person_id = NULL WHERE enrolled_person_id = ?",
            (person_id,),
        )
        conn.execute(
            "UPDATE events SET suggest_person_id = NULL WHERE suggest_person_id = ?",
            (person_id,),
        )
        conn.execute(
            "UPDATE strangers SET person_id = NULL WHERE person_id = ?",
            (person_id,),
        )
        conn.execute("DELETE FROM persons WHERE id = ?", (person_id,))
        insert_event_action(
            conn,
            action="delete_person",
            event_id=None,
            person_id=person_id,
            person_name=person_name,
            category=person_category,
            detail=f"deleted_faces={deleted_faces}",
            created_at=ts,
        )

    append_dashboard_audit(
        settings.dashboard_audit_file,
        action="delete_person",
        target={"person_id": person_id},
        changes={"name": person_name, "deleted_faces": deleted_faces},
        result="ok",
    )
    visit_group_synced = (
        sync_active_visit_for_person(
            settings,
            person_id,
            deleted=True,
            visit_id=candidate_visit_id,
        )
        if candidate_visit_id is not None
        else False
    )
    return {
        "ok": True,
        "deleted_faces": deleted_faces,
        "visit_group_synced": visit_group_synced,
    }


@router.delete("/api/faces/{face_id}")
def delete_face(
    face_id: int,
    request: Request,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Delete a single face template row."""
    require_people_write_guard(request, settings)
    ts = now_wib()

    with open_rw_db(settings.db_path) as conn:
        face = conn.execute(
            "SELECT f.id, f.person_id, f.event_id, p.name AS person_name, p.category "
            "FROM faces f "
            "LEFT JOIN persons p ON p.id = f.person_id "
            "WHERE f.id = ?",
            (face_id,),
        ).fetchone()
        if face is None:
            raise HTTPException(status_code=404, detail="face not found")

        conn.execute("DELETE FROM faces WHERE id = ?", (face_id,))
        insert_event_action(
            conn,
            action="delete_template",
            event_id=face["event_id"],
            person_id=face["person_id"],
            person_name=face["person_name"],
            category=face["category"],
            face_id=face_id,
            detail=None,
            created_at=ts,
        )

    append_dashboard_audit(
        settings.dashboard_audit_file,
        action="delete_template",
        target={"face_id": face_id, "person_id": face["person_id"]},
        changes={"event_id": face["event_id"]},
        result="ok",
    )
    return {"ok": True}


@router.post("/api/persons/{person_id}/faces")
async def add_face_template(
    person_id: int,
    request: Request,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> Any:
    """Add a face template from an event to an existing person."""
    require_people_write_guard(request, settings)
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="invalid JSON body")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="invalid JSON body")

    event_id = payload.get("event_id")
    if isinstance(event_id, bool) or not isinstance(event_id, int):
        raise HTTPException(status_code=400, detail="event_id is required")
    force = bool(payload.get("force", False))
    ts = now_wib()

    with open_rw_db(settings.db_path) as conn:
        person = conn.execute(
            "SELECT id, name, category FROM persons WHERE id = ?",
            (person_id,),
        ).fetchone()
        if person is None:
            raise HTTPException(status_code=404, detail="person not found")

        event = conn.execute(
            "SELECT id, face_found, embedding, quality, confirm_status, enroll_status, "
            "match_person_id, enrolled_person_id "
            "FROM events WHERE id = ?",
            (event_id,),
        ).fetchone()
        if event is None:
            raise HTTPException(status_code=404, detail="event not found")
        if not event["face_found"] or not event["embedding"]:
            raise HTTPException(status_code=400, detail="no face to enroll")

        latest = get_latest_handled_action(conn, event_id)
        if not force:
            if latest is not None and latest["actor"] == "telegram":
                return JSONResponse(
                    status_code=409,
                    content=build_conflict_payload(
                        latest, "already handled via Telegram"
                    ),
                )
            if (
                event["confirm_status"] == "confirmed"
                or event["enroll_status"] == "enrolled"
            ):
                return JSONResponse(
                    status_code=409,
                    content={
                        "detail": "event already enrolled",
                        "person_id": event["enrolled_person_id"]
                        or event["match_person_id"],
                    },
                )

        score = extract_score(event["quality"])
        face_id, tmpl_result = apply_template_rules(
            conn,
            person_id=person_id,
            embedding=bytes(event["embedding"]),
            score=score,
            event_id=event_id,
            created_at=ts,
        )
        insert_event_action(
            conn,
            action="add_template",
            event_id=event_id,
            person_id=person_id,
            person_name=str(person["name"]),
            category=str(person["category"]),
            face_id=face_id,
            detail=tmpl_result,
            created_at=ts,
        )
        reconcile_stranger_for_event(conn, event_id, person_id)

    append_dashboard_audit(
        settings.dashboard_audit_file,
        action="add_template",
        target={"person_id": person_id, "event_id": event_id, "face_id": face_id},
        changes={"template": tmpl_result, "force": force},
        result=tmpl_result,
    )
    return {"ok": True, "face_id": face_id, "template": tmpl_result}
