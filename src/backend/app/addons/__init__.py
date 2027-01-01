"""Add-on registry and router wiring for CCTV Dashboard (Phase 2D)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, FastAPI

from app.auth import require_auth
from app.config import Settings, get_settings

ADDONS: list[str] = ["popup_tv"]

ADDON_REGISTRY: dict[str, dict[str, str]] = {
    "popup_tv": {
        "id": "popup_tv",
        "title_en": "Popup",
        "title_id": "Popup",
        "view": "popup_tv",
        "icon": "tv",
    },
}

router = APIRouter()


@router.get("/api/addons")
def list_addons(
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> list[dict[str, Any]]:
    """Return metadata for enabled add-ons (unknown IDs safely ignored)."""
    result: list[dict[str, Any]] = []
    for addon_id in settings.addons_enabled:
        meta = ADDON_REGISTRY.get(addon_id)
        if meta is not None:
            result.append(dict(meta))
    return result


def include_addon_routers(app: FastAPI) -> None:
    """Mount the add-on registry endpoint and every known add-on router."""
    app.include_router(router)
    from app.addons import popup_tv

    app.include_router(popup_tv.router)
