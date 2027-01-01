"""Read-only live MJPEG stream proxy and AI bounding-box state endpoints."""

from __future__ import annotations

import asyncio
import json
import math
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse

from app.auth import require_auth
from app.config import Settings, get_settings
from app.upstream import UpstreamError, open_mjpeg_stream, ping_motion_live

router = APIRouter()

LIVE_STALE_MS = 2500
LIVE_PING_INTERVAL_SECONDS = 5.0
LIVE_PING_TTL_SECONDS = 15
LIVE_PING_TIMEOUT_SECONDS = 1.0


def _as_finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    fval = float(value)
    return fval if math.isfinite(fval) else None


def _clamp(value: float, low: float, high: float) -> float:
    if value < low:
        return low
    if value > high:
        return high
    return value


def _sanitize_box(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    x1 = _as_finite_float(raw.get("x1"))
    y1 = _as_finite_float(raw.get("y1"))
    x2 = _as_finite_float(raw.get("x2"))
    y2 = _as_finite_float(raw.get("y2"))
    if x1 is None or y1 is None or x2 is None or y2 is None:
        return None

    x1 = _clamp(x1, 0.0, 1.0)
    y1 = _clamp(y1, 0.0, 1.0)
    x2 = _clamp(x2, 0.0, 1.0)
    y2 = _clamp(y2, 0.0, 1.0)
    if x2 <= x1 or y2 <= y1:
        return None

    score = _as_finite_float(raw.get("score"))
    in_roi = _as_finite_float(raw.get("in_roi"))
    px_h = _as_finite_float(raw.get("px_h"))

    return {
        "x1": round(x1, 4),
        "y1": round(y1, 4),
        "x2": round(x2, 4),
        "y2": round(y2, 4),
        "score": round(_clamp(score, 0.0, 1.0), 4) if score is not None else 0.0,
        "in_roi": round(_clamp(in_roi, 0.0, 1.0), 4) if in_roi is not None else 0.0,
        "px_h": max(0, int(round(px_h))) if px_h is not None else 0,
    }


def _read_boxes_payload(path: Path) -> tuple[float, list[dict[str, Any]]] | None:
    try:
        raw_text = path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except (OSError, ValueError, TypeError):
        return None

    if not isinstance(data, dict):
        return None
    ts = _as_finite_float(data.get("ts"))
    if ts is None:
        return None

    raw_boxes = data.get("boxes")
    sanitized: list[dict[str, Any]] = []
    if isinstance(raw_boxes, list):
        for item in raw_boxes:
            box = _sanitize_box(item)
            if box is not None:
                sanitized.append(box)
    return ts, sanitized


async def _run_live_ping(app: Any, motion_url: str) -> None:
    reachable = await ping_motion_live(
        motion_url,
        ttl=LIVE_PING_TTL_SECONDS,
        timeout=LIVE_PING_TIMEOUT_SECONDS,
    )
    app.state.motion_live_reachable = bool(reachable)


def _maybe_schedule_live_ping(app: Any, motion_url: str) -> None:
    now = time.monotonic()
    last_ping = getattr(app.state, "last_live_ping_ts", None)
    if last_ping is not None and (now - last_ping) < LIVE_PING_INTERVAL_SECONDS:
        return
    app.state.last_live_ping_ts = now

    tasks = getattr(app.state, "live_ping_tasks", None)
    if tasks is None:
        tasks = set()
        app.state.live_ping_tasks = tasks

    task = asyncio.create_task(_run_live_ping(app, motion_url))
    tasks.add(task)
    task.add_done_callback(tasks.discard)


@router.get("/api/live/mjpeg")
async def live_mjpeg(
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> Response:
    """Stream the upstream MJPEG substream without buffering."""
    try:
        media_type, stream_gen = await open_mjpeg_stream(settings.motion_url)
    except UpstreamError as exc:
        raise HTTPException(status_code=502, detail="live stream unavailable") from exc

    return StreamingResponse(
        stream_gen,
        media_type=media_type,
        headers={
            "Cache-Control": "no-store",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/api/live/boxes")
async def live_boxes(
    request: Request,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Return latest AI bounding boxes and trigger a throttled live-mode ping."""
    _maybe_schedule_live_ping(request.app, settings.motion_url)

    parsed = _read_boxes_payload(settings.live_boxes_path)
    if parsed is None:
        return {
            "ts": None,
            "age_ms": None,
            "live": False,
            "boxes": [],
            "motion_reachable": False,
        }

    ts, boxes = parsed
    age_ms = max(0, int(round((time.time() - ts) * 1000)))
    known_reachable = getattr(request.app.state, "motion_live_reachable", None)

    if age_ms > LIVE_STALE_MS:
        motion_reachable = bool(known_reachable) if known_reachable is not None else False
        return {
            "ts": ts,
            "age_ms": age_ms,
            "live": False,
            "boxes": [],
            "motion_reachable": motion_reachable,
        }

    motion_reachable = bool(known_reachable) if known_reachable is not None else True
    return {
        "ts": ts,
        "age_ms": age_ms,
        "live": True,
        "boxes": boxes,
        "motion_reachable": motion_reachable,
    }
