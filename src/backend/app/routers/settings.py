"""Settings read and guarded Phase 2A write/rollback endpoints."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from app.auth import require_auth
from app.config import Settings, get_settings
from app.settings_store import (
    DEFAULT_AUDIT_LIMIT,
    EDITABLE_SPECS,
    MAX_AUDIT_LIMIT,
    ApplyRollbackError,
    BackupNotFoundError,
    SettingsStore,
    SettingsValidationError,
)

SETTINGS_SNAPSHOT_PATH = (
    Path(__file__).resolve().parents[2] / "config" / "current_settings.json"
)

router = APIRouter()


def get_settings_store(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> SettingsStore:
    """Return the app's SettingsStore instance, creating a default one if unset."""
    store = getattr(request.app.state, "settings_store", None)
    if store is None:
        store = SettingsStore(settings)
        request.app.state.settings_store = store
    return store


def _check_writes_enabled(settings: Settings) -> None:
    if not settings.allow_writes:
        raise HTTPException(status_code=403, detail="settings writes disabled")


def _check_csrf(request: Request) -> None:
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


@router.get("/api/settings/current")
def current_settings(
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
    store: SettingsStore = Depends(get_settings_store),
) -> dict[str, Any]:
    """Return the effective settings snapshot enriched with Phase 2A metadata."""
    try:
        raw = SETTINGS_SNAPSHOT_PATH.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError) as exc:
        raise HTTPException(
            status_code=500, detail="settings snapshot unavailable"
        ) from exc
    if not isinstance(data, dict):
        raise HTTPException(status_code=500, detail="invalid settings snapshot")
    if not isinstance(data.get("settings"), list):
        raise HTTPException(status_code=500, detail="invalid settings schema list")

    store_version, effective, sources = store.load_effective()

    enriched_items: list[dict[str, Any]] = []
    for item in data["settings"]:
        if not isinstance(item, dict):
            continue
        key = item.get("key")
        spec = EDITABLE_SPECS.get(key) if isinstance(key, str) else None
        if spec is not None:
            enriched_items.append(
                {
                    **item,
                    "editable": True,
                    "service": spec.service,
                    "source": sources.get(key, "default"),
                    "current": effective.get(key, item.get("current")),
                }
            )
        else:
            enriched_items.append(
                {
                    **item,
                    "editable": False,
                    "service": None,
                    "source": "default",
                }
            )

    return {
        **data,
        "read_only": not settings.allow_writes,
        "writes_enabled": bool(settings.allow_writes),
        "settings_file": str(settings.settings_file),
        "store_version": store_version,
        "settings": enriched_items,
    }


@router.get("/api/settings/history")
def settings_history(
    limit: int = Query(default=DEFAULT_AUDIT_LIMIT),
    _user: str = Depends(require_auth),
    store: SettingsStore = Depends(get_settings_store),
) -> dict[str, Any]:
    """Return newest-first settings audit history (limit clamped to 1..200)."""
    clamped = max(1, min(MAX_AUDIT_LIMIT, limit))
    return {"items": store.read_history(limit=clamped)}


@router.post("/api/settings/apply")
async def apply_settings(
    request: Request,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
    store: SettingsStore = Depends(get_settings_store),
) -> Any:
    """Validate and apply editable settings changes with backup, restart, and rollback."""
    _check_writes_enabled(settings)
    _check_csrf(request)

    try:
        payload = await request.json()
    except Exception:
        return JSONResponse(
            status_code=400,
            content={
                "detail": "validation failed",
                "errors": [{"key": "_all", "error": "invalid JSON body"}],
            },
        )

    changes = payload.get("changes") if isinstance(payload, dict) else None
    try:
        return store.apply(changes)
    except SettingsValidationError as exc:
        return JSONResponse(
            status_code=400,
            content={"detail": "validation failed", "errors": exc.errors},
        )
    except ApplyRollbackError as exc:
        return JSONResponse(
            status_code=502,
            content={
                "detail": "apply failed; rolled back",
                "errors": exc.errors,
                "rolled_back": exc.rolled_back,
            },
        )


@router.post("/api/settings/rollback")
async def rollback_settings(
    request: Request,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
    store: SettingsStore = Depends(get_settings_store),
) -> Any:
    """Restore settings from a stored backup, restart affected services, and audit."""
    _check_writes_enabled(settings)
    _check_csrf(request)

    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=404, detail="backup not found")

    backup_id = payload.get("backup_id") if isinstance(payload, dict) else None
    if not isinstance(backup_id, str):
        raise HTTPException(status_code=404, detail="backup not found")

    try:
        return store.rollback(backup_id)
    except BackupNotFoundError:
        raise HTTPException(status_code=404, detail="backup not found")
    except ApplyRollbackError as exc:
        return JSONResponse(
            status_code=502,
            content={
                "detail": "apply failed; rolled back",
                "errors": exc.errors,
                "rolled_back": exc.rolled_back,
            },
        )
