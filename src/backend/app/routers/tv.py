"""Read-only TV state and camera snapshot proxy endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response

from app.auth import require_auth
from app.config import Settings, get_settings
from app.upstream import UpstreamError, fetch_pipup_state, fetch_snapshot_bytes

router = APIRouter()

# Note: Optional /api/live/mjpeg proxy is intentionally omitted in Phase 1 to
# avoid continuous proxy overhead on the Intel i3-5005U host.


@router.get("/api/tv/state")
def tv_state(
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Proxy PiPup GET /state with a 2 s timeout, degrading gracefully on error."""
    return fetch_pipup_state(settings.pipup_url, timeout=2.0)


@router.get("/api/snapshot.jpg")
def snapshot_jpg(
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> Response:
    """Proxy camera snapshot JPEG with a 3 s timeout and no-store caching."""
    try:
        data, _content_type = fetch_snapshot_bytes(settings.snapshot_url, timeout=3.0)
    except UpstreamError as exc:
        raise HTTPException(
            status_code=502,
            detail=str(exc) or "upstream snapshot unavailable",
        ) from exc
    return Response(
        content=data,
        media_type="image/jpeg",
        headers={"Cache-Control": "no-store"},
    )
