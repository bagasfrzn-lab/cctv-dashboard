"""Phase 2B camera info, PTZ (guarded with auto-return), encoder/imaging, and audit endpoints."""

from __future__ import annotations

import hashlib
import re
import time
from collections import deque
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from app.auth import require_auth
from app.camera_onvif import (
    DEFAULT_AUDIT_LIMIT,
    DEFAULT_PROFILE_TOKEN,
    DEFAULT_VIDEO_SOURCE_TOKEN,
    MAX_AUDIT_LIMIT,
    STREAM_TO_ENCODER_TOKEN,
    CameraManager,
    CameraRejectedError,
    CameraUnreachableError,
    validate_roi_polygon,
)
from app.config import Settings, get_settings

router = APIRouter()

PTZ_RATE_LIMIT = 30
PTZ_RATE_WINDOW_SECONDS = 60.0

DIRECTIONS: dict[str, tuple[float, float, float]] = {
    "left": (-1.0, 0.0, 0.0),
    "right": (1.0, 0.0, 0.0),
    "up": (0.0, 1.0, 0.0),
    "down": (0.0, -1.0, 0.0),
    "zoom_in": (0.0, 0.0, 1.0),
    "zoom_out": (0.0, 0.0, -1.0),
}

PRESET_NAME_RE = re.compile(r"^[A-Za-z0-9 _-]+$")

ENCODER_ALLOWED_KEYS: frozenset[str] = frozenset(
    {"stream", "bitrate_kbps", "fps", "gov_length", "quality"}
)
ENCODER_FIELD_BOUNDS: dict[str, tuple[int, int]] = {
    "bitrate_kbps": (256, 8192),
    "fps": (1, 30),
    "gov_length": (10, 100),
    "quality": (0, 100),
}
ENCODER_NOTE = (
    "gov_length accepted but firmware may ignore (observed keyframe ~4s); "
    "resolution read-only in 2B"
)

IMAGING_INT_BOUNDS: dict[str, tuple[int, int]] = {
    "brightness": (0, 100),
    "contrast": (0, 100),
    "saturation": (0, 100),
    "sharpness": (0, 100),
    "wdr_level": (0, 100),
    "max_exposure_time": (10, 320000),
    "max_gain": (0, 100),
}
IMAGING_ENUMS: dict[str, frozenset[str]] = {
    "backlight": frozenset({"ON", "OFF"}),
    "wdr": frozenset({"ON", "OFF"}),
    "ir_cut": frozenset({"ON", "OFF", "AUTO"}),
    "white_balance": frozenset({"AUTO"}),
}
IMAGING_ALLOWED_KEYS: frozenset[str] = frozenset(
    set(IMAGING_INT_BOUNDS.keys()) | set(IMAGING_ENUMS.keys())
)
IMAGING_NOTE = "WDR/backlight accepted but no visual effect observed on this firmware"


def get_camera_manager(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> CameraManager:
    """Return the app's CameraManager instance, creating a default one if unset."""
    manager = getattr(request.app.state, "camera_manager", None)
    if manager is None:
        manager = CameraManager(settings)
        request.app.state.camera_manager = manager
    return manager


def _check_camera_control_enabled(settings: Settings) -> None:
    if not settings.allow_camera_control:
        raise HTTPException(status_code=403, detail="camera control disabled")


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


def _ptz_rate_key(request: Request, settings: Settings) -> str:
    cookie = request.cookies.get(settings.session_cookie_name)
    client_ip = request.client.host if request.client else "unknown"
    if cookie:
        cookie_hash = hashlib.sha256(cookie.encode("utf-8")).hexdigest()[:16]
        return f"{client_ip}:{cookie_hash}"
    return client_ip


def _check_ptz_rate_limit(request: Request, settings: Settings) -> None:
    buckets: dict[str, deque[float]] | None = getattr(
        request.app.state, "ptz_rate_limits", None
    )
    if buckets is None:
        buckets = {}
        request.app.state.ptz_rate_limits = buckets

    key = _ptz_rate_key(request, settings)
    now = time.monotonic()
    window_start = now - PTZ_RATE_WINDOW_SECONDS

    dq = buckets.get(key)
    if dq is None:
        dq = deque()
        buckets[key] = dq

    while dq and dq[0] <= window_start:
        dq.popleft()

    if len(dq) >= PTZ_RATE_LIMIT:
        raise HTTPException(status_code=429, detail="too many PTZ requests")

    dq.append(now)


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_strict_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _error_response_for_camera(exc: CameraUnreachableError | CameraRejectedError) -> JSONResponse:
    if isinstance(exc, CameraUnreachableError):
        return JSONResponse(status_code=502, content={"detail": "camera unreachable"})
    return JSONResponse(
        status_code=502,
        content={"detail": "camera rejected settings", "errors": exc.errors},
    )


async def _parse_json_object(request: Request) -> dict[str, Any] | None:
    try:
        payload = await request.json()
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    return payload


@router.get("/api/camera/info")
async def camera_info(
    _user: str = Depends(require_auth),
    manager: CameraManager = Depends(get_camera_manager),
) -> dict[str, Any]:
    """Return camera info, capabilities, presets, guard, and bitrate state (2 s cache)."""
    return await manager.get_info_cached()


@router.get("/api/camera/audit")
def camera_audit(
    limit: int = Query(default=DEFAULT_AUDIT_LIMIT),
    _user: str = Depends(require_auth),
    manager: CameraManager = Depends(get_camera_manager),
) -> dict[str, Any]:
    """Return newest-first camera audit entries (limit clamped to 1..200)."""
    clamped = max(1, min(MAX_AUDIT_LIMIT, limit))
    return {"items": manager.read_audit(limit=clamped)}


@router.post("/api/camera/ptz/move")
async def camera_ptz_move(
    request: Request,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
    manager: CameraManager = Depends(get_camera_manager),
) -> Any:
    """Move camera via ContinuousMove with guard active, Stop in finally, and auto-return."""
    _check_camera_control_enabled(settings)
    _check_csrf(request)
    _check_ptz_rate_limit(request, settings)

    payload = await _parse_json_object(request)
    if payload is None:
        return JSONResponse(status_code=400, content={"detail": "invalid JSON body"})

    unknown = sorted(set(payload.keys()) - {"direction", "speed", "duration_ms"})
    if unknown:
        return JSONResponse(
            status_code=400,
            content={"detail": f"unknown fields: {', '.join(unknown)}"},
        )

    direction = payload.get("direction")
    if not isinstance(direction, str) or direction not in DIRECTIONS:
        return JSONResponse(status_code=400, content={"detail": "invalid direction"})

    speed_raw = payload.get("speed", 0.5)
    if not _is_strict_number(speed_raw) or not (0.1 <= float(speed_raw) <= 1.0):
        return JSONResponse(status_code=400, content={"detail": "speed must be 0.1..1.0"})
    speed = float(speed_raw)

    duration_raw = payload.get("duration_ms", 400)
    if not _is_strict_int(duration_raw) or not (100 <= duration_raw <= 2000):
        return JSONResponse(
            status_code=400, content={"detail": "duration_ms must be integer 100..2000"}
        )
    duration_ms = int(duration_raw)

    dx, dy, dz = DIRECTIONS[direction]
    vx, vy, vz = dx * speed, dy * speed, dz * speed
    profile_token = DEFAULT_PROFILE_TOKEN

    auto_return = manager.read_auto_return()
    guard = manager.write_guard_active(auto_return=auto_return)
    move_err: CameraUnreachableError | CameraRejectedError | None = None
    try:
        await manager.client.continuous_move(profile_token, vx, vy, vz)
        await manager.sleep(duration_ms / 1000.0)
    except (CameraUnreachableError, CameraRejectedError) as exc:
        move_err = exc
    finally:
        try:
            await manager.client.ptz_stop(profile_token)
        except (CameraUnreachableError, CameraRejectedError) as stop_exc:
            if move_err is None:
                move_err = stop_exc

    if auto_return and guard["return_at"] is not None:
        manager.schedule_auto_return(profile_token, float(guard["return_at"]))
    else:
        manager.cancel_auto_return()

    if move_err is not None:
        manager.append_audit(
            "ptz_move",
            {"direction": direction, "speed": speed, "duration_ms": duration_ms},
            result="failed",
            note=str(move_err),
        )
        return _error_response_for_camera(move_err)

    manager.append_audit(
        "ptz_move",
        {"direction": direction, "speed": speed, "duration_ms": duration_ms},
        result="ok",
    )
    return {
        "ok": True,
        "direction": direction,
        "speed": speed,
        "duration_ms": duration_ms,
        "guard": guard,
    }


@router.post("/api/camera/ptz/stop")
async def camera_ptz_stop(
    request: Request,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
    manager: CameraManager = Depends(get_camera_manager),
) -> Any:
    """Send ONVIF PTZ Stop."""
    _check_camera_control_enabled(settings)
    _check_csrf(request)
    _check_ptz_rate_limit(request, settings)

    profile_token = DEFAULT_PROFILE_TOKEN
    try:
        await manager.client.ptz_stop(profile_token)
    except (CameraUnreachableError, CameraRejectedError) as exc:
        manager.append_audit("ptz_stop", {"profile": profile_token}, result="failed", note=str(exc))
        return _error_response_for_camera(exc)

    manager.append_audit("ptz_stop", {"profile": profile_token}, result="ok")
    return {"ok": True}


@router.post("/api/camera/ptz/preset/goto")
async def camera_preset_goto(
    request: Request,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
    manager: CameraManager = Depends(get_camera_manager),
) -> Any:
    """Move camera to a named or tokenized PTZ preset."""
    _check_camera_control_enabled(settings)
    _check_csrf(request)
    _check_ptz_rate_limit(request, settings)

    payload = await _parse_json_object(request)
    if payload is None:
        return JSONResponse(status_code=400, content={"detail": "invalid JSON body"})

    unknown = sorted(set(payload.keys()) - {"token", "name"})
    if unknown:
        return JSONResponse(
            status_code=400, content={"detail": f"unknown fields: {', '.join(unknown)}"}
        )

    token = payload.get("token")
    name = payload.get("name")
    if (not isinstance(token, str) or not token.strip()) and (
        not isinstance(name, str) or not name.strip()
    ):
        return JSONResponse(status_code=400, content={"detail": "token or name is required"})

    profile_token = DEFAULT_PROFILE_TOKEN
    try:
        presets = await manager.client.get_presets(profile_token)
    except (CameraUnreachableError, CameraRejectedError) as exc:
        manager.append_audit("preset_goto", payload, result="failed", note=str(exc))
        return _error_response_for_camera(exc)

    target: dict[str, str] | None = None
    if isinstance(token, str) and token.strip():
        want_token = token.strip()
        target = next((p for p in presets if p.get("token") == want_token), None)
    elif isinstance(name, str) and name.strip():
        want_name = name.strip().lower()
        target = next(
            (p for p in presets if p.get("name", "").strip().lower() == want_name),
            None,
        )

    if target is None:
        return JSONResponse(status_code=404, content={"detail": "preset not found"})

    is_home = target["name"].strip().lower() == settings.camera_home_preset.strip().lower()
    if is_home:
        auto_return = False
        guard = manager.read_guard()
    else:
        auto_return = manager.read_auto_return()
        guard = manager.write_guard_active(auto_return=auto_return)

    try:
        await manager.client.goto_preset(profile_token, target["token"])
    except (CameraUnreachableError, CameraRejectedError) as exc:
        manager.append_audit(
            "preset_goto",
            {"token": target["token"], "name": target["name"]},
            result="failed",
            note=str(exc),
        )
        return _error_response_for_camera(exc)

    if is_home:
        manager.schedule_home_clear()
    elif auto_return and guard["return_at"] is not None:
        manager.schedule_auto_return(profile_token, float(guard["return_at"]))
    else:
        manager.cancel_auto_return()

    manager.append_audit(
        "preset_goto",
        {"token": target["token"], "name": target["name"]},
        result="ok",
    )
    return {
        "ok": True,
        "token": target["token"],
        "name": target["name"],
        "guard": guard,
    }


@router.post("/api/camera/ptz/preset/save")
async def camera_preset_save(
    request: Request,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
    manager: CameraManager = Depends(get_camera_manager),
) -> Any:
    """Save the current camera position as a preset (reusing token if name exists)."""
    _check_camera_control_enabled(settings)
    _check_csrf(request)
    _check_ptz_rate_limit(request, settings)

    payload = await _parse_json_object(request)
    if payload is None:
        return JSONResponse(status_code=400, content={"detail": "invalid JSON body"})

    unknown = sorted(set(payload.keys()) - {"name"})
    if unknown:
        return JSONResponse(
            status_code=400, content={"detail": f"unknown fields: {', '.join(unknown)}"}
        )

    raw_name = payload.get("name")
    if not isinstance(raw_name, str):
        return JSONResponse(status_code=400, content={"detail": "invalid preset name"})
    name = raw_name.strip()
    if not (1 <= len(name) <= 30) or not PRESET_NAME_RE.match(name):
        return JSONResponse(
            status_code=400,
            content={"detail": "preset name must be 1..30 chars (alnum, space, _, -)"},
        )

    profile_token = DEFAULT_PROFILE_TOKEN
    try:
        presets = await manager.client.get_presets(profile_token)
        existing = next(
            (p for p in presets if p.get("name", "").strip().lower() == name.lower()),
            None,
        )
        token = await manager.client.set_preset(
            profile_token, name, existing_token=existing["token"] if existing else None
        )
    except (CameraUnreachableError, CameraRejectedError) as exc:
        manager.append_audit("preset_save", {"name": name}, result="failed", note=str(exc))
        return _error_response_for_camera(exc)

    manager.invalidate_cache()
    current_guard = manager.read_guard()
    if current_guard["active"]:
        guard = manager.write_guard_stay()
    else:
        guard = current_guard
    manager.append_audit("preset_save", {"token": token, "name": name}, result="ok")
    return {"ok": True, "token": token, "name": name, "guard": guard}


@router.post("/api/camera/ptz/preset/delete")
async def camera_preset_delete(
    request: Request,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
    manager: CameraManager = Depends(get_camera_manager),
) -> Any:
    """Delete a non-Home PTZ preset by token or name."""
    _check_camera_control_enabled(settings)
    _check_csrf(request)
    _check_ptz_rate_limit(request, settings)

    payload = await _parse_json_object(request)
    if payload is None:
        return JSONResponse(status_code=400, content={"detail": "invalid JSON body"})

    unknown = sorted(set(payload.keys()) - {"token", "name"})
    if unknown:
        return JSONResponse(
            status_code=400, content={"detail": f"unknown fields: {', '.join(unknown)}"}
        )

    token = payload.get("token")
    name = payload.get("name")
    if (not isinstance(token, str) or not token.strip()) and (
        not isinstance(name, str) or not name.strip()
    ):
        return JSONResponse(status_code=400, content={"detail": "token or name is required"})

    profile_token = DEFAULT_PROFILE_TOKEN
    try:
        presets = await manager.client.get_presets(profile_token)
    except (CameraUnreachableError, CameraRejectedError) as exc:
        manager.append_audit("preset_delete", payload, result="failed", note=str(exc))
        return _error_response_for_camera(exc)

    target: dict[str, str] | None = None
    if isinstance(token, str) and token.strip():
        want_token = token.strip()
        target = next((p for p in presets if p.get("token") == want_token), None)
    elif isinstance(name, str) and name.strip():
        want_name = name.strip().lower()
        target = next(
            (p for p in presets if p.get("name", "").strip().lower() == want_name),
            None,
        )

    if target is None:
        return JSONResponse(status_code=404, content={"detail": "preset not found"})

    if target["name"].strip().lower() == settings.camera_home_preset.strip().lower():
        return JSONResponse(status_code=400, content={"detail": "cannot delete home preset"})

    try:
        await manager.client.remove_preset(profile_token, target["token"])
    except (CameraUnreachableError, CameraRejectedError) as exc:
        manager.append_audit(
            "preset_delete",
            {"token": target["token"], "name": target["name"]},
            result="failed",
            note=str(exc),
        )
        return _error_response_for_camera(exc)

    manager.invalidate_cache()
    manager.append_audit(
        "preset_delete",
        {"token": target["token"], "name": target["name"]},
        result="ok",
    )
    return {"ok": True}


@router.post("/api/camera/ptz/home")
async def camera_ptz_home(
    request: Request,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
    manager: CameraManager = Depends(get_camera_manager),
) -> Any:
    """Return camera to the Home preset and clear the guard after settle delay."""
    _check_camera_control_enabled(settings)
    _check_csrf(request)
    _check_ptz_rate_limit(request, settings)

    profile_token = DEFAULT_PROFILE_TOKEN
    home_name = settings.camera_home_preset.strip().lower()
    try:
        presets = await manager.client.get_presets(profile_token)
    except (CameraUnreachableError, CameraRejectedError) as exc:
        manager.append_audit("return_home", {"home_preset": settings.camera_home_preset}, result="failed", note=str(exc))
        return _error_response_for_camera(exc)

    home_preset = next(
        (p for p in presets if p.get("name", "").strip().lower() == home_name),
        None,
    )
    if home_preset is None:
        return JSONResponse(status_code=400, content={"detail": "home preset missing"})

    try:
        await manager.client.goto_preset(profile_token, home_preset["token"])
    except (CameraUnreachableError, CameraRejectedError) as exc:
        manager.append_audit(
            "return_home",
            {"token": home_preset["token"], "name": home_preset["name"]},
            result="failed",
            note=str(exc),
        )
        return _error_response_for_camera(exc)

    manager.cancel_auto_return()
    manager._cancel_clear_task()
    await manager.sleep(manager._settle_seconds)
    guard = manager.write_guard_cleared(reason="home")

    manager.append_audit(
        "return_home",
        {"token": home_preset["token"], "name": home_preset["name"]},
        result="ok",
    )
    return {"ok": True, "guard": guard}


@router.post("/api/camera/guard/settings")
async def camera_guard_settings(
    request: Request,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
    manager: CameraManager = Depends(get_camera_manager),
) -> Any:
    """Persist CAMERA_AUTO_RETURN in camera.json and adjust any active guard."""
    _check_camera_control_enabled(settings)
    _check_csrf(request)

    payload = await _parse_json_object(request)
    if payload is None:
        return JSONResponse(status_code=400, content={"detail": "invalid JSON body"})

    unknown = sorted(set(payload.keys()) - {"auto_return"})
    if unknown:
        return JSONResponse(
            status_code=400, content={"detail": f"unknown fields: {', '.join(unknown)}"}
        )

    if "auto_return" not in payload or not isinstance(payload["auto_return"], bool):
        return JSONResponse(
            status_code=400, content={"detail": "auto_return must be a boolean"}
        )

    auto_return: bool = payload["auto_return"]
    manager.write_auto_return(auto_return)

    current_guard = manager.read_guard()
    if current_guard["active"]:
        if auto_return:
            guard = manager.write_guard_active(auto_return=True)
            manager.schedule_auto_return(DEFAULT_PROFILE_TOKEN, float(guard["return_at"]))
        else:
            guard = manager.write_guard_stay()
    else:
        guard = current_guard

    manager.append_audit(
        "guard_settings",
        {"auto_return": auto_return, "guard_active": bool(guard["active"])},
        result="ok",
    )
    return {"ok": True, "guard": guard}


@router.get("/api/camera/roi")
def camera_roi_get(
    _user: str = Depends(require_auth),
    manager: CameraManager = Depends(get_camera_manager),
) -> dict[str, Any]:
    """Return active ROI polygon from file or built-in default (never 500)."""
    return manager.read_roi()


@router.post("/api/camera/roi")
async def camera_roi_set(
    request: Request,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
    manager: CameraManager = Depends(get_camera_manager),
) -> Any:
    """Validate and atomically persist the normalized ROI polygon."""
    _check_camera_control_enabled(settings)
    _check_csrf(request)

    payload = await _parse_json_object(request)
    if payload is None:
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid roi", "errors": ["invalid JSON body"]},
        )

    unknown = sorted(set(payload.keys()) - {"polygon"})
    if unknown:
        return JSONResponse(
            status_code=400,
            content={
                "detail": "invalid roi",
                "errors": [f"unknown fields: {', '.join(unknown)}"],
            },
        )

    cleaned, errors = validate_roi_polygon(payload.get("polygon"))
    if errors or cleaned is None:
        return JSONResponse(
            status_code=400,
            content={"detail": "invalid roi", "errors": errors},
        )

    saved = manager.write_roi(cleaned)
    manager.append_audit(
        "roi_update",
        {"polygon": saved["polygon"], "updated_at": saved["updated_at"]},
        result="ok",
    )
    return {
        "ok": True,
        "polygon": saved["polygon"],
        "updated_at": saved["updated_at"],
    }


@router.post("/api/camera/settings/encoder")
async def camera_settings_encoder(
    request: Request,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
    manager: CameraManager = Depends(get_camera_manager),
) -> Any:
    """Validate and apply encoder settings with ONVIF readback verification."""
    _check_camera_control_enabled(settings)
    _check_csrf(request)

    payload = await _parse_json_object(request)
    if payload is None:
        return JSONResponse(status_code=400, content={"detail": "invalid JSON body"})

    unknown = sorted(set(payload.keys()) - ENCODER_ALLOWED_KEYS)
    if unknown:
        return JSONResponse(
            status_code=400,
            content={"detail": f"unknown or unsupported fields: {', '.join(unknown)}"},
        )

    stream = payload.get("stream")
    if stream not in STREAM_TO_ENCODER_TOKEN:
        return JSONResponse(
            status_code=400, content={"detail": "stream must be 'main' or 'sub'"}
        )

    updates: dict[str, int] = {}
    errors: list[str] = []
    for field, (low, high) in ENCODER_FIELD_BOUNDS.items():
        if field not in payload:
            continue
        val = payload[field]
        if not _is_strict_int(val):
            errors.append(f"{field} must be an integer")
            continue
        if not (low <= val <= high):
            errors.append(f"{field} must be in {low}..{high}")
            continue
        updates[field] = int(val)

    if errors:
        return JSONResponse(
            status_code=400, content={"detail": "validation failed", "errors": errors}
        )
    if not updates:
        return JSONResponse(
            status_code=400, content={"detail": "at least one encoder field is required"}
        )

    encoder_token = STREAM_TO_ENCODER_TOKEN[stream]
    try:
        result = await manager.client.set_encoder_config(encoder_token, updates)
    except (CameraUnreachableError, CameraRejectedError) as exc:
        manager.append_audit(
            "encoder_update",
            {"stream": stream, "encoder_token": encoder_token, "applied": updates},
            result="failed",
            note=str(exc) if isinstance(exc, CameraUnreachableError) else "; ".join(exc.errors),
        )
        return _error_response_for_camera(exc)

    manager.invalidate_cache()
    if stream == "main" and "bitrate_kbps" in updates:
        manager.write_bitrate_state(updates["bitrate_kbps"])

    manager.append_audit(
        "encoder_update",
        {
            "stream": stream,
            "encoder_token": encoder_token,
            "old": result["old"],
            "applied": result["applied"],
            "readback": result["readback"],
        },
        result="ok",
    )
    return {
        "ok": True,
        "stream": stream,
        "applied": result["applied"],
        "readback": result["readback"],
        "note": ENCODER_NOTE,
    }


@router.post("/api/camera/settings/imaging")
async def camera_settings_imaging(
    request: Request,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
    manager: CameraManager = Depends(get_camera_manager),
) -> Any:
    """Validate and merge imaging settings with ONVIF readback verification."""
    _check_camera_control_enabled(settings)
    _check_csrf(request)

    payload = await _parse_json_object(request)
    if payload is None:
        return JSONResponse(status_code=400, content={"detail": "invalid JSON body"})

    unknown = sorted(set(payload.keys()) - IMAGING_ALLOWED_KEYS)
    if unknown:
        return JSONResponse(
            status_code=400,
            content={"detail": f"unknown or unsupported fields: {', '.join(unknown)}"},
        )

    updates: dict[str, Any] = {}
    errors: list[str] = []
    for field, (low, high) in IMAGING_INT_BOUNDS.items():
        if field not in payload:
            continue
        val = payload[field]
        if not _is_strict_int(val):
            errors.append(f"{field} must be an integer")
            continue
        if not (low <= val <= high):
            errors.append(f"{field} must be in {low}..{high}")
            continue
        updates[field] = int(val)

    for field, allowed in IMAGING_ENUMS.items():
        if field not in payload:
            continue
        val = payload[field]
        if not isinstance(val, str) or val not in allowed:
            errors.append(f"{field} must be one of {sorted(allowed)}")
            continue
        updates[field] = val

    if errors:
        return JSONResponse(
            status_code=400, content={"detail": "validation failed", "errors": errors}
        )
    if not updates:
        return JSONResponse(
            status_code=400, content={"detail": "at least one imaging field is required"}
        )

    video_source_token = DEFAULT_VIDEO_SOURCE_TOKEN
    try:
        result = await manager.client.set_imaging_settings(video_source_token, updates)
    except (CameraUnreachableError, CameraRejectedError) as exc:
        manager.append_audit(
            "imaging_update",
            {"video_source": video_source_token, "applied": updates},
            result="failed",
            note=str(exc) if isinstance(exc, CameraUnreachableError) else "; ".join(exc.errors),
        )
        return _error_response_for_camera(exc)

    manager.invalidate_cache()
    manager.append_audit(
        "imaging_update",
        {
            "video_source": video_source_token,
            "old": result["old"],
            "applied": result["applied"],
            "readback": result["readback"],
        },
        result="ok",
    )
    return {
        "ok": True,
        "applied": result["applied"],
        "readback": result["readback"],
        "note": IMAGING_NOTE,
    }
