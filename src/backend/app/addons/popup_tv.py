"""TV Popup add-on backend API (Phase 2D)."""

from __future__ import annotations

import copy
import json
import math
import os
import re
import secrets
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import anyio
import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from app.addons import popup_probe
from app.auth import require_auth
from app.config import Settings, get_settings

router = APIRouter()

CONFIG_VERSION = 2
MAX_BACKUPS = 5
MAX_TARGETS = 16
MAX_CANDIDATES = 8
DEFAULT_AUDIT_LIMIT = 50
MAX_AUDIT_LIMIT = 200
MAX_TEMPLATE_LEN = 200
POPUP_ID = "cctv"
TEST_POPUP_ID = "cctv-test"
TEST_COOLDOWN_S = 3.0
_TEST_LAST = {"ts": 0.0}
HEALTH_CACHE_TTL_S = 10.0
WAKE_POLL_ATTEMPTS = 6
WAKE_POLL_INTERVAL_S = 0.5
TV_EVENTS_TAIL_BYTES = 128 * 1024
_HEALTH_CACHE: dict[str, Any] = {"base_url": None, "checked_mono": None, "result": None}
_HEALTH_CACHE_BY_TARGET: dict[str, dict[str, Any]] = {}


def _health_monotonic() -> float:
    """Monotonic clock helper for popup health caching (test-mockable)."""
    return time.monotonic()


async def _probe_pipup_state(base_url: str, timeout: float = 2.0) -> dict[str, Any]:
    """GET {base_url}/state with timeout <= 2.0 s (test-mockable)."""
    safe_timeout = min(2.0, max(0.1, float(timeout)))
    url = f"{base_url.rstrip('/')}/state"
    async with httpx.AsyncClient(timeout=safe_timeout) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        data = resp.json()
    if not isinstance(data, dict):
        raise ValueError("unexpected PiPup state payload")
    return data


async def _send_pipup_power_on(base_url: str) -> None:
    """POST {base_url}/power?state=on with timeout 3.0 s (test-mockable)."""
    url = f"{base_url.rstrip('/')}/power"
    async with httpx.AsyncClient(timeout=3.0) as client:
        resp = await client.post(url, params={"state": "on"})
        resp.raise_for_status()


async def _wake_pipup_if_needed(base_url: str, target: dict[str, Any] | None) -> bool:
    """Wake target screen before test notify when target.wake_when_off is True; never raises."""
    if not target or target.get("wake_when_off") is not True:
        return True

    allow_dreaming = bool(target.get("allow_dreaming"))

    def _is_showable(state: dict[str, Any]) -> bool:
        return state.get("screenOn") is True and (allow_dreaming or not state.get("dreaming"))

    try:
        state = await _probe_pipup_state(base_url, timeout=2.0)
        if _is_showable(state):
            return True
        if state.get("screenOn") is not False:
            return False

        await _send_pipup_power_on(base_url)
        for _ in range(WAKE_POLL_ATTEMPTS):
            if WAKE_POLL_INTERVAL_S > 0:
                await anyio.sleep(WAKE_POLL_INTERVAL_S)
            state = await _probe_pipup_state(base_url, timeout=2.0)
            if _is_showable(state):
                return True
        return False
    except Exception:  # noqa: BLE001 — fail closed so /test returns 502 without notifying
        return False


async def _send_pipup_test(base_url: str, payload: dict[str, Any]) -> int:
    """POST a test popup payload to PiPup; returns HTTP status code (test-mockable)."""
    async with httpx.AsyncClient(timeout=5.0) as client:
        resp = await client.post(f"{base_url.rstrip('/')}/notify", json=payload)
    return resp.status_code

ALLOWED_ANIMATIONS: frozenset[str] = frozenset(
    {"slide_left", "slide_right", "fade_in", "none"}
)
ALLOWED_PLACEHOLDERS: frozenset[str] = frozenset(
    {"name", "category", "time", "date", "site"}
)
HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
PLACEHOLDER_RE = re.compile(r"\{([^{}]*)\}")

GROUP_ORDER: tuple[str, ...] = (
    "keluarga",
    "teman",
    "service",
    "tidak_dikenal",
    "pengawasan",
    "diabaikan",
)

GROUP_MODES: dict[str, str] = {
    "keluarga": "once",
    "teman": "once",
    "service": "once",
    "tidak_dikenal": "persist",
    "pengawasan": "persist",
    "diabaikan": "none",
}

GROUP_LABELS: dict[str, dict[str, str]] = {
    "keluarga": {"en": "Family", "id": "Keluarga"},
    "teman": {"en": "Visitor", "id": "Tamu"},
    "service": {"en": "Service", "id": "Petugas"},
    "tidak_dikenal": {"en": "Unknown", "id": "Tidak dikenal"},
    "pengawasan": {"en": "Monitored", "id": "Pengawasan"},
    "diabaikan": {"en": "Ignored", "id": "Diabaikan"},
}

GROUP_DEFAULTS: dict[str, dict[str, Any]] = {
    "keluarga": {
        "enabled": True,
        "mode": "once",
        "duration_s": 30,
        "title_en": "Family detected",
        "title_id": "Keluarga terdeteksi",
        "message_en": "",
        "message_id": "",
    },
    "teman": {
        "enabled": True,
        "mode": "once",
        "duration_s": 30,
        "title_en": "Visitor detected",
        "title_id": "Tamu terdeteksi",
        "message_en": "",
        "message_id": "",
    },
    "service": {
        "enabled": True,
        "mode": "once",
        "duration_s": 30,
        "title_en": "Service detected",
        "title_id": "Petugas terdeteksi",
        "message_en": "",
        "message_id": "",
    },
    "tidak_dikenal": {
        "enabled": True,
        "mode": "persist",
        "duration_s": 0,
        "title_en": "Unknown person",
        "title_id": "Orang tidak dikenal",
        "message_en": "",
        "message_id": "",
    },
    "pengawasan": {
        "enabled": True,
        "mode": "persist",
        "duration_s": 0,
        "title_en": "Security alert",
        "title_id": "Peringatan keamanan",
        "message_en": "",
        "message_id": "",
    },
    "diabaikan": {
        "enabled": False,
        "mode": "none",
        "duration_s": 0,
        "title_en": "",
        "title_id": "",
        "message_en": "",
        "message_id": "",
    },
}

LAYOUT_INT_BOUNDS: dict[str, tuple[int, int]] = {
    "position": (0, 4),
    "padding": (0, 64),
    "cornerRadius": (0, 40),
    "width": (160, 960),
    "height": (90, 540),
    "duration_s": (0, 600),
    "titleSize": (6, 48),
    "messageSize": (0, 36),
}

LAYOUT_COLOR_KEYS: tuple[str, ...] = (
    "titleColor",
    "messageColor",
    "backgroundColor",
)

LAYOUT_ALLOWED_KEYS: frozenset[str] = frozenset(
    set(LAYOUT_INT_BOUNDS.keys())
    | set(LAYOUT_COLOR_KEYS)
    | {"opacity", "animation", "dismiss_screensaver"}
)

GROUP_ALLOWED_KEYS: frozenset[str] = frozenset(
    {"enabled", "mode", "duration_s", "title_en", "title_id", "message_en", "message_id"}
)

TARGET_ID_RE = re.compile(r"^[a-z0-9_][a-z0-9_-]{0,31}$")

TARGET_ALLOWED_KEYS: frozenset[str] = frozenset(
    {
        "id",
        "name",
        "kind",
        "enabled",
        "candidates",
        "timeout_s",
        "allow_dreaming",
        "wake_when_off",
        "adb_serial",
        "appearance",
    }
)

CANDIDATE_ALLOWED_KEYS: frozenset[str] = frozenset({"url", "media_base"})
APPEARANCE_ALLOWED_KEYS: frozenset[str] = frozenset({"layout", "groups"})

TOP_LEVEL_ALLOWED_KEYS: frozenset[str] = frozenset(
    {"version", "updated_at", "enabled", "provider", "layout", "groups", "targets"}
)


def default_target_from_provider(provider_base_url: str, motion_url: str) -> dict[str, Any]:
    """Synthesize the legacy default TV target from provider base_url and motion_url."""
    return {
        "id": "tv",
        "name": "TV",
        "kind": "pipup",
        "enabled": True,
        "candidates": [{"url": provider_base_url, "media_base": motion_url}],
        "timeout_s": 2.0,
        "allow_dreaming": True,
        "wake_when_off": False,
        "adb_serial": None,
        "appearance": None,
    }


def default_popup_config(settings: Settings) -> dict[str, Any]:
    """Return the built-in default popup.json structure for the active site settings."""
    return {
        "version": CONFIG_VERSION,
        "updated_at": None,
        "enabled": True,
        "provider": {
            "type": "pipup",
            "base_url": settings.pipup_url,
        },
        "layout": {
            "position": 0,
            "opacity": 0.6,
            "padding": 0,
            "animation": "slide_left",
            "cornerRadius": 12,
            "width": 320,
            "height": 180,
            "duration_s": 30,
            "titleSize": 11,
            "messageSize": 11,
            "titleColor": "",
            "messageColor": "",
            "backgroundColor": "",
            "dismiss_screensaver": True,
        },
        "groups": copy.deepcopy(GROUP_DEFAULTS),
        "targets": [default_target_from_provider(settings.pipup_url, settings.motion_url)],
    }


def _groups_metadata() -> list[dict[str, str]]:
    return [{"key": key, "mode": GROUP_MODES[key]} for key in GROUP_ORDER]


def _now_site_dt(settings: Settings) -> datetime:
    tz = timezone(timedelta(hours=settings.site_utc_offset_hours))
    return datetime.now(tz)


def _now_site_str(settings: Settings) -> str:
    return _now_site_dt(settings).strftime("%Y-%m-%d %H:%M:%S")


def _now_backup_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_strict_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _ensure_dir_0700(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def _atomic_write_bytes(path: Path, data: bytes, mode: int = 0o600) -> None:
    _ensure_dir_0700(path.parent)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _check_addon_writes_enabled(settings: Settings) -> None:
    if not settings.allow_addon_writes:
        raise HTTPException(status_code=403, detail="addon writes disabled")


def _check_csrf(request: Request) -> None:
    if request.headers.get("X-CCTV-CSRF") != "1":
        raise HTTPException(status_code=403, detail="csrf validation failed")

    host = request.headers.get("host", "").lower()
    origin = request.headers.get("origin")
    if origin:
        if urlsplit(origin).netloc.lower() != host:
            raise HTTPException(status_code=403, detail="csrf origin mismatch")
        return

    referer = request.headers.get("referer")
    if referer:
        if urlsplit(referer).netloc.lower() != host:
            raise HTTPException(status_code=403, detail="csrf origin mismatch")


async def _parse_json_object(request: Request) -> dict[str, Any] | None:
    try:
        payload = await request.json()
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    return payload


def _validate_base_url(value: Any) -> tuple[str | None, str | None]:
    if not isinstance(value, str) or not value:
        return None, "must be a non-empty URL string"
    if value != value.strip():
        return None, "must not contain leading or trailing whitespace"
    try:
        parts = urlsplit(value)
        _ = parts.port
    except ValueError:
        return None, "invalid URL or port"

    if parts.scheme not in {"http", "https"}:
        return None, "scheme must be http or https"
    if not parts.hostname:
        return None, "missing host"
    if parts.username is not None or parts.password is not None:
        return None, "userinfo is not allowed"
    if parts.path != "":
        return None, "path is not allowed"
    if parts.query != "" or parts.fragment != "":
        return None, "query and fragment are not allowed"
    return value, None


def _validate_template(value: Any) -> str | None:
    if not isinstance(value, str):
        return "must be a string"
    if len(value) > MAX_TEMPLATE_LEN:
        return f"must be at most {MAX_TEMPLATE_LEN} characters"

    stripped = PLACEHOLDER_RE.sub("", value)
    if "{" in stripped or "}" in stripped:
        return "malformed placeholder braces"

    for match in PLACEHOLDER_RE.finditer(value):
        token = match.group(1)
        if token not in ALLOWED_PLACEHOLDERS:
            return f"unknown placeholder '{{{token}}}'"
    return None


def _validate_layout_fields(
    layout_raw: Any,
    errors: list[dict[str, str]],
    *,
    prefix: str,
    base_layout: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate layout object (full when base_layout is provided, partial when None)."""
    out = copy.deepcopy(base_layout) if base_layout is not None else {}
    if not isinstance(layout_raw, dict):
        errors.append({"field": prefix, "error": "must be an object"})
        return out

    for key in sorted(set(layout_raw.keys()) - LAYOUT_ALLOWED_KEYS):
        errors.append({"field": f"{prefix}.{key}", "error": "unknown field"})

    for field, (low, high) in LAYOUT_INT_BOUNDS.items():
        if field not in layout_raw:
            continue
        val = layout_raw[field]
        if not _is_strict_int(val):
            errors.append({"field": f"{prefix}.{field}", "error": "must be an integer"})
        elif not (low <= val <= high):
            errors.append(
                {"field": f"{prefix}.{field}", "error": f"must be in {low}..{high}"}
            )
        else:
            out[field] = int(val)

    if "opacity" in layout_raw:
        op = layout_raw["opacity"]
        if not _is_strict_number(op) or not math.isfinite(float(op)):
            errors.append({"field": f"{prefix}.opacity", "error": "must be a number"})
        elif not (0.1 <= float(op) <= 1.0):
            errors.append({"field": f"{prefix}.opacity", "error": "must be in 0.1..1.0"})
        else:
            out["opacity"] = round(float(op), 4)

    if "animation" in layout_raw:
        anim = layout_raw["animation"]
        if not isinstance(anim, str) or anim not in ALLOWED_ANIMATIONS:
            errors.append(
                {
                    "field": f"{prefix}.animation",
                    "error": "must be one of slide_left, slide_right, fade_in, none",
                }
            )
        else:
            out["animation"] = anim

    for color_key in LAYOUT_COLOR_KEYS:
        if color_key not in layout_raw:
            continue
        cval = layout_raw[color_key]
        if not isinstance(cval, str) or (cval != "" and not HEX_COLOR_RE.match(cval)):
            errors.append(
                {
                    "field": f"{prefix}.{color_key}",
                    "error": "must be empty or #RRGGBB",
                }
            )
        else:
            out[color_key] = cval

    if "dismiss_screensaver" in layout_raw:
        ds = layout_raw["dismiss_screensaver"]
        if not isinstance(ds, bool):
            errors.append({"field": f"{prefix}.dismiss_screensaver", "error": "must be a boolean"})
        else:
            out["dismiss_screensaver"] = ds

    return out


def _validate_group_fields(
    gkey: str,
    g_raw: Any,
    errors: list[dict[str, str]],
    *,
    prefix: str,
    base_group: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate a single group config object (full or partial override)."""
    out = copy.deepcopy(base_group) if base_group is not None else {}
    if not isinstance(g_raw, dict):
        errors.append({"field": prefix, "error": "must be an object"})
        return out

    for field in sorted(set(g_raw.keys()) - GROUP_ALLOWED_KEYS):
        errors.append({"field": f"{prefix}.{field}", "error": "unknown field"})

    fixed_mode = GROUP_MODES[gkey]
    if "mode" in g_raw and g_raw["mode"] != fixed_mode:
        errors.append(
            {
                "field": f"{prefix}.mode",
                "error": f"mode is fixed to '{fixed_mode}'",
            }
        )
    if base_group is not None or "mode" in g_raw:
        out["mode"] = fixed_mode

    if "enabled" in g_raw:
        gen = g_raw["enabled"]
        if not isinstance(gen, bool):
            errors.append({"field": f"{prefix}.enabled", "error": "must be a boolean"})
        else:
            out["enabled"] = gen

    if "duration_s" in g_raw:
        dur = g_raw["duration_s"]
        if not _is_strict_int(dur):
            errors.append({"field": f"{prefix}.duration_s", "error": "must be an integer"})
        elif not (0 <= dur <= 600):
            errors.append({"field": f"{prefix}.duration_s", "error": "must be in 0..600"})
        else:
            out["duration_s"] = 0 if fixed_mode in {"persist", "none"} else int(dur)
    elif base_group is not None and fixed_mode in {"persist", "none"}:
        out["duration_s"] = 0

    for text_key in ("title_en", "title_id", "message_en", "message_id"):
        if text_key not in g_raw:
            continue
        tval = g_raw[text_key]
        terr = _validate_template(tval)
        if terr is not None:
            errors.append({"field": f"{prefix}.{text_key}", "error": terr})
        else:
            out[text_key] = tval

    return out


def _validate_candidates(
    candidates_raw: Any,
    errors: list[dict[str, str]],
    *,
    prefix: str,
) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    if not isinstance(candidates_raw, list):
        errors.append({"field": prefix, "error": "must be a list"})
        return out
    if not (1 <= len(candidates_raw) <= MAX_CANDIDATES):
        errors.append(
            {"field": prefix, "error": f"must contain 1..{MAX_CANDIDATES} candidates"}
        )
        return out

    for idx, cand in enumerate(candidates_raw):
        cprefix = f"{prefix}[{idx}]"
        if not isinstance(cand, dict):
            errors.append({"field": cprefix, "error": "must be an object"})
            continue
        for key in sorted(set(cand.keys()) - CANDIDATE_ALLOWED_KEYS):
            errors.append({"field": f"{cprefix}.{key}", "error": "unknown field"})
        clean_url, url_err = _validate_base_url(cand.get("url"))
        if url_err is not None or clean_url is None:
            errors.append({"field": f"{cprefix}.url", "error": url_err or "invalid url"})
        clean_media, media_err = _validate_base_url(cand.get("media_base"))
        if media_err is not None or clean_media is None:
            errors.append(
                {"field": f"{cprefix}.media_base", "error": media_err or "invalid url"}
            )
        if clean_url is not None and clean_media is not None:
            out.append({"url": clean_url, "media_base": clean_media})
    return out


def _validate_appearance(
    appearance_raw: Any,
    errors: list[dict[str, str]],
    *,
    prefix: str,
) -> dict[str, Any] | None:
    if appearance_raw is None:
        return None
    if not isinstance(appearance_raw, dict):
        errors.append({"field": prefix, "error": "must be an object or null"})
        return None

    for key in sorted(set(appearance_raw.keys()) - APPEARANCE_ALLOWED_KEYS):
        errors.append({"field": f"{prefix}.{key}", "error": "unknown field"})

    out: dict[str, Any] = {}
    if "layout" in appearance_raw:
        out["layout"] = _validate_layout_fields(
            appearance_raw["layout"],
            errors,
            prefix=f"{prefix}.layout",
            base_layout=None,
        )

    if "groups" in appearance_raw:
        groups_raw = appearance_raw["groups"]
        if not isinstance(groups_raw, dict):
            errors.append({"field": f"{prefix}.groups", "error": "must be an object"})
        else:
            for gkey in sorted(set(groups_raw.keys()) - set(GROUP_ORDER)):
                errors.append({"field": f"{prefix}.groups.{gkey}", "error": "unknown group"})
            g_out: dict[str, Any] = {}
            for gkey in GROUP_ORDER:
                if gkey not in groups_raw:
                    continue
                g_out[gkey] = _validate_group_fields(
                    gkey,
                    groups_raw[gkey],
                    errors,
                    prefix=f"{prefix}.groups.{gkey}",
                    base_group=None,
                )
            out["groups"] = g_out

    return out


def _validate_targets(
    targets_raw: Any,
    errors: list[dict[str, str]],
) -> list[dict[str, Any]]:
    if not isinstance(targets_raw, list):
        errors.append({"field": "targets", "error": "must be a list"})
        return []
    if not (1 <= len(targets_raw) <= MAX_TARGETS):
        errors.append({"field": "targets", "error": f"must contain 1..{MAX_TARGETS} targets"})
        return []

    seen_ids: set[str] = set()
    targets_out: list[dict[str, Any]] = []
    for idx, item in enumerate(targets_raw):
        prefix = f"targets[{idx}]"
        if not isinstance(item, dict):
            errors.append({"field": prefix, "error": "must be an object"})
            continue
        for key in sorted(set(item.keys()) - TARGET_ALLOWED_KEYS):
            errors.append({"field": f"{prefix}.{key}", "error": "unknown field"})

        tid = item.get("id")
        if not isinstance(tid, str) or not TARGET_ID_RE.match(tid):
            errors.append(
                {"field": f"{prefix}.id", "error": "must match ^[a-z0-9_][a-z0-9_-]{0,31}$"}
            )
            tid_valid = False
        elif tid in seen_ids:
            errors.append({"field": f"{prefix}.id", "error": "duplicate target id"})
            tid_valid = False
        else:
            seen_ids.add(tid)
            tid_valid = True

        name = item.get("name")
        if not isinstance(name, str) or not (1 <= len(name.strip()) <= 64) or len(name) > 64:
            errors.append({"field": f"{prefix}.name", "error": "must be string length 1..64"})
            clean_name = ""
        else:
            clean_name = name.strip()

        kind = item.get("kind", "pipup")
        if kind != "pipup":
            errors.append({"field": f"{prefix}.kind", "error": "must be 'pipup'"})

        enabled = item.get("enabled", True)
        if not isinstance(enabled, bool):
            errors.append({"field": f"{prefix}.enabled", "error": "must be a boolean"})

        candidates = _validate_candidates(
            item.get("candidates"), errors, prefix=f"{prefix}.candidates"
        )

        timeout_raw = item.get("timeout_s", 1.5)
        timeout_s = 1.5
        if not _is_strict_number(timeout_raw) or not math.isfinite(float(timeout_raw)):
            errors.append({"field": f"{prefix}.timeout_s", "error": "must be a number"})
        elif not (0.5 <= float(timeout_raw) <= 5.0):
            errors.append({"field": f"{prefix}.timeout_s", "error": "must be in 0.5..5.0"})
        else:
            timeout_s = round(float(timeout_raw), 2)

        allow_dreaming = item.get("allow_dreaming", False)
        if not isinstance(allow_dreaming, bool):
            errors.append({"field": f"{prefix}.allow_dreaming", "error": "must be a boolean"})

        wake_when_off = item.get("wake_when_off", False)
        if not isinstance(wake_when_off, bool):
            errors.append({"field": f"{prefix}.wake_when_off", "error": "must be a boolean"})

        adb_serial_raw = item.get("adb_serial", None)
        adb_serial: str | None = None
        if adb_serial_raw is None:
            adb_serial = None
        elif popup_probe.validate_adb_serial(adb_serial_raw):
            adb_serial = adb_serial_raw
        else:
            errors.append(
                {
                    "field": f"{prefix}.adb_serial",
                    "error": "must be null or match ^[A-Za-z0-9._:\\[\\]-]{1,100}$",
                }
            )

        appearance = None
        if "appearance" in item:
            appearance = _validate_appearance(
                item["appearance"], errors, prefix=f"{prefix}.appearance"
            )

        if tid_valid:
            targets_out.append(
                {
                    "id": tid,
                    "name": clean_name,
                    "kind": "pipup",
                    "enabled": enabled if isinstance(enabled, bool) else True,
                    "candidates": candidates,
                    "timeout_s": timeout_s,
                    "allow_dreaming": allow_dreaming if isinstance(allow_dreaming, bool) else False,
                    "wake_when_off": wake_when_off if isinstance(wake_when_off, bool) else False,
                    "adb_serial": adb_serial,
                    "appearance": appearance,
                }
            )

    return targets_out


def validate_popup_config(
    payload: Any,
    settings: Settings,
) -> tuple[dict[str, Any] | None, list[dict[str, str]]]:
    """Validate a full popup_tv config payload strictly (supports v1 auto-upgrade to v2)."""
    if not isinstance(payload, dict):
        return None, [{"field": "_root", "error": "config must be a JSON object"}]

    errors: list[dict[str, str]] = []
    defaults = default_popup_config(settings)

    for key in sorted(set(payload.keys()) - TOP_LEVEL_ALLOWED_KEYS):
        errors.append({"field": str(key), "error": "unknown field"})

    if "version" in payload:
        ver = payload["version"]
        if not _is_strict_int(ver) or ver not in {1, CONFIG_VERSION}:
            errors.append({"field": "version", "error": f"must be 1 or {CONFIG_VERSION}"})

    if "updated_at" in payload:
        upd = payload["updated_at"]
        if upd is not None and not isinstance(upd, str):
            errors.append({"field": "updated_at", "error": "must be string or null"})

    enabled = payload.get("enabled", defaults["enabled"])
    if not isinstance(enabled, bool):
        errors.append({"field": "enabled", "error": "must be a boolean"})

    # Provider
    provider_out = copy.deepcopy(defaults["provider"])
    if "provider" in payload:
        provider_raw = payload["provider"]
        if not isinstance(provider_raw, dict):
            errors.append({"field": "provider", "error": "must be an object"})
        else:
            for key in sorted(set(provider_raw.keys()) - {"type", "base_url"}):
                errors.append({"field": f"provider.{key}", "error": "unknown field"})

            ptype = provider_raw.get("type", defaults["provider"]["type"])
            if ptype != "pipup":
                errors.append({"field": "provider.type", "error": "must be 'pipup'"})
            else:
                provider_out["type"] = ptype

            base_url_raw = provider_raw.get("base_url", defaults["provider"]["base_url"])
            clean_url, url_err = _validate_base_url(base_url_raw)
            if url_err is not None or clean_url is None:
                errors.append(
                    {"field": "provider.base_url", "error": url_err or "invalid url"}
                )
            else:
                provider_out["base_url"] = clean_url

    # Layout
    if "layout" in payload:
        layout_out = _validate_layout_fields(
            payload["layout"],
            errors,
            prefix="layout",
            base_layout=defaults["layout"],
        )
    else:
        layout_out = copy.deepcopy(defaults["layout"])

    # Groups
    groups_out = copy.deepcopy(defaults["groups"])
    if "groups" in payload:
        groups_raw = payload["groups"]
        if not isinstance(groups_raw, dict):
            errors.append({"field": "groups", "error": "must be an object"})
        else:
            for gkey in sorted(set(groups_raw.keys()) - set(GROUP_ORDER)):
                errors.append({"field": f"groups.{gkey}", "error": "unknown group"})

            for gkey in GROUP_ORDER:
                if gkey not in groups_raw:
                    continue
                groups_out[gkey] = _validate_group_fields(
                    gkey,
                    groups_raw[gkey],
                    errors,
                    prefix=f"groups.{gkey}",
                    base_group=defaults["groups"][gkey],
                )

    # Targets (v2) or auto-synthesize legacy default TV target (v1 / omitted)
    if "targets" in payload:
        targets_out = _validate_targets(payload["targets"], errors)
    else:
        base_url = provider_out.get("base_url") or settings.pipup_url
        targets_out = [default_target_from_provider(base_url, settings.motion_url)]

    if errors:
        return None, errors

    return (
        {
            "version": CONFIG_VERSION,
            "updated_at": _now_site_str(settings),
            "enabled": enabled,
            "provider": provider_out,
            "layout": layout_out,
            "groups": groups_out,
            "targets": targets_out,
        },
        [],
    )


def resolve_target(
    config: dict[str, Any], target_id: str | None = None
) -> dict[str, Any] | None:
    """Resolve a target by explicit target_id, or default ('tv' else first enabled else first)."""
    targets = config.get("targets")
    if not isinstance(targets, list) or not targets:
        return None
    if target_id is not None:
        for item in targets:
            if isinstance(item, dict) and item.get("id") == target_id:
                return item
        return None
    for item in targets:
        if isinstance(item, dict) and item.get("id") == "tv":
            return item
    for item in targets:
        if isinstance(item, dict) and item.get("enabled", True):
            return item
    return targets[0] if isinstance(targets[0], dict) else None


def effective_popup_config(
    config: dict[str, Any], target: dict[str, Any] | None
) -> dict[str, Any]:
    """Merge target.appearance partial overrides onto base layout/groups without mutating input."""
    merged = copy.deepcopy(config)
    if not isinstance(target, dict):
        return merged
    appearance = target.get("appearance")
    if not isinstance(appearance, dict):
        return merged

    layout_override = appearance.get("layout")
    if isinstance(layout_override, dict):
        merged["layout"].update(copy.deepcopy(layout_override))

    groups_override = appearance.get("groups")
    if isinstance(groups_override, dict):
        for gkey, g_patch in groups_override.items():
            if gkey in merged["groups"] and isinstance(g_patch, dict):
                merged["groups"][gkey].update(copy.deepcopy(g_patch))
                if merged["groups"][gkey].get("mode") in {"persist", "none"}:
                    merged["groups"][gkey]["duration_s"] = 0

    return merged


def load_effective_popup_config(settings: Settings) -> dict[str, Any]:
    """Load popup.json and merge safely onto defaults; never raises on bad/missing file."""
    defaults = default_popup_config(settings)
    cfg_path = settings.popup_config_file
    if not cfg_path.is_file():
        return defaults

    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return defaults

    if not isinstance(raw, dict):
        return defaults

    validated, errors = validate_popup_config(raw, settings)
    if errors or validated is None:
        return defaults

    # Preserve stored updated_at if present.
    stored_updated = raw.get("updated_at")
    if isinstance(stored_updated, str) or stored_updated is None:
        validated["updated_at"] = stored_updated
    return validated


def _create_backup(settings: Settings) -> str | None:
    if not settings.popup_config_file.is_file():
        return None
    backup_dir = settings.popup_backup_dir
    _ensure_dir_0700(backup_dir)
    backup_id = f"{_now_backup_stamp()}_{secrets.token_hex(3)}"
    backup_path = backup_dir / f"{backup_id}.json"
    content = settings.popup_config_file.read_bytes()
    _atomic_write_bytes(backup_path, content, mode=0o600)
    _prune_backups(backup_dir)
    return backup_id


def _prune_backups(backup_dir: Path) -> None:
    if not backup_dir.is_dir():
        return
    candidates: list[tuple[int, str, Path]] = []
    for entry in backup_dir.iterdir():
        if not entry.is_file() or entry.is_symlink() or entry.suffix != ".json":
            continue
        try:
            mtime_ns = entry.stat().st_mtime_ns
        except OSError:
            continue
        candidates.append((mtime_ns, entry.name, entry))

    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    for _mtime, _name, old_path in candidates[MAX_BACKUPS:]:
        try:
            old_path.unlink()
        except OSError:
            pass


def _append_audit(
    settings: Settings,
    *,
    action: str,
    result: str,
    note: str = "",
) -> dict[str, Any]:
    audit_file = settings.popup_audit_file
    _ensure_dir_0700(audit_file.parent)
    entry = {
        "id": secrets.token_hex(6),
        "ts": _now_site_str(settings),
        "action": action,
        "result": result,
        "note": note,
    }
    line = (json.dumps(entry, separators=(",", ":")) + "\n").encode("utf-8")
    fd = os.open(str(audit_file), os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)
    try:
        os.chmod(audit_file, 0o600)
    except OSError:
        pass
    return entry


def _read_audit(audit_file: Path, limit: int = DEFAULT_AUDIT_LIMIT) -> list[dict[str, Any]]:
    clamped = max(1, min(MAX_AUDIT_LIMIT, int(limit)))
    if not audit_file.is_file():
        return []
    try:
        lines = audit_file.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []

    entries: list[dict[str, Any]] = []
    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            item = json.loads(stripped)
        except ValueError:
            continue
        if isinstance(item, dict):
            entries.append(item)
    entries.reverse()
    return entries[:clamped]


def _render_template(template: str, ctx: dict[str, str]) -> str:
    if not template:
        return ""
    return PLACEHOLDER_RE.sub(lambda m: ctx.get(m.group(1), ""), template)


def build_popup_preview_payload(
    config: dict[str, Any],
    settings: Settings,
    *,
    group: str,
    name: str | None = None,
    language: str | None = None,
    media_base: str | None = None,
) -> tuple[dict[str, Any] | None, list[str]]:
    """Pure PiPup payload builder matching the cctv-motion popup contract."""
    group_cfg = config["groups"][group]
    mode = group_cfg["mode"]
    if not config["enabled"] or not group_cfg["enabled"] or mode == "none":
        return None, ["disabled"]

    lang = language if language in {"en", "id"} else settings.site_language
    if lang not in {"en", "id"}:
        lang = "en"

    layout = config["layout"]
    now_dt = _now_site_dt(settings)
    category_label = GROUP_LABELS[group][lang]
    resolved_name = name.strip() if isinstance(name, str) and name.strip() else category_label
    ctx = {
        "name": resolved_name,
        "category": category_label,
        "time": now_dt.strftime("%H:%M"),
        "date": now_dt.strftime("%Y-%m-%d"),
        "site": settings.site_name,
    }

    title_tpl = group_cfg[f"title_{lang}"]
    message_tpl = group_cfg[f"message_{lang}"]
    title = _render_template(title_tpl, ctx)
    message = _render_template(message_tpl, ctx)

    if mode == "persist":
        duration = 0
    else:
        group_dur = int(group_cfg["duration_s"])
        duration = group_dur if group_dur > 0 else int(layout["duration_s"])

    resolved_media_base = (media_base or settings.motion_url).rstrip("/")
    payload: dict[str, Any] = {
        "id": POPUP_ID,
        "duration": duration,
        "position": layout["position"],
        "opacity": layout["opacity"],
        "padding": layout["padding"],
        "animation": layout["animation"],
        "titleSize": layout["titleSize"],
        "cornerRadius": layout["cornerRadius"],
        "dismissScreensaver": layout["dismiss_screensaver"],
        "media": {
            "web": {
                "uri": f"{resolved_media_base}/tv.html",
                "width": layout["width"],
                "height": layout["height"],
                "muted": True,
            }
        },
    }

    if title:
        payload["title"] = title
    if message:
        payload["message"] = message
        if int(layout["messageSize"]) > 0:
            payload["messageSize"] = int(layout["messageSize"])
    for color_key in LAYOUT_COLOR_KEYS:
        if layout[color_key]:
            payload[color_key] = layout[color_key]

    notes: list[str] = []
    if mode == "persist":
        notes.append("persist")
    return payload, notes


@router.get("/api/addons/popup_tv/config")
def get_popup_config(
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Return effective popup_tv config, defaults, writable flag, and fixed group modes."""
    return {
        "writable": settings.allow_addon_writes,
        "config": load_effective_popup_config(settings),
        "defaults": default_popup_config(settings),
        "groups": _groups_metadata(),
    }


@router.post("/api/addons/popup_tv/config")
async def save_popup_config(
    request: Request,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> Any:
    """Validate and atomically persist popup.json with backup rotation and audit."""
    _check_addon_writes_enabled(settings)
    _check_csrf(request)

    body = await _parse_json_object(request)
    if body is None:
        return JSONResponse(
            status_code=400,
            content={
                "detail": "validation failed",
                "errors": [{"field": "_root", "error": "invalid JSON body"}],
            },
        )

    validated, errors = validate_popup_config(body, settings)
    if errors or validated is None:
        return JSONResponse(
            status_code=400,
            content={"detail": "validation failed", "errors": errors},
        )

    backup_id = _create_backup(settings)
    serialized = (json.dumps(validated, indent=2) + "\n").encode("utf-8")
    _atomic_write_bytes(settings.popup_config_file, serialized, mode=0o600)

    note = f"backup={backup_id}" if backup_id else "initial"
    _append_audit(settings, action="config_update", result="ok", note=note)

    return {"ok": True, "config": validated}


@router.post("/api/addons/popup_tv/preview")
async def preview_popup_payload(
    request: Request,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> Any:
    """Render a PiPup payload preview from draft or stored config with zero network calls."""
    body = await _parse_json_object(request)
    if body is None:
        return JSONResponse(status_code=400, content={"detail": "invalid JSON body"})

    group = body.get("group")
    if not isinstance(group, str) or group not in GROUP_MODES:
        return JSONResponse(status_code=404, content={"detail": "unknown group"})

    name_raw = body.get("name")
    name = name_raw if isinstance(name_raw, str) else None

    lang_raw = body.get("language")
    language = lang_raw.strip().lower() if isinstance(lang_raw, str) else None

    target_id_raw = body.get("target_id")
    if target_id_raw is not None and not isinstance(target_id_raw, str):
        return JSONResponse(
            status_code=400,
            content={
                "detail": "validation failed",
                "errors": [{"field": "target_id", "error": "must be a string or null"}],
            },
        )
    target_id = target_id_raw.strip() if isinstance(target_id_raw, str) else None
    if target_id == "":
        target_id = None

    draft = body.get("config")
    if draft is not None:
        config, errors = validate_popup_config(draft, settings)
        if errors or config is None:
            return JSONResponse(
                status_code=400,
                content={"detail": "validation failed", "errors": errors},
            )
    else:
        config = load_effective_popup_config(settings)

    target = resolve_target(config, target_id)
    if target_id is not None and target is None:
        return JSONResponse(status_code=404, content={"detail": "unknown target"})

    eff_config = effective_popup_config(config, target)
    media_base: str | None = None
    if isinstance(target, dict):
        cands = target.get("candidates")
        if isinstance(cands, list) and cands and isinstance(cands[0], dict):
            media_base = cands[0].get("media_base")

    payload, notes = build_popup_preview_payload(
        eff_config,
        settings,
        group=group,
        name=name,
        language=language,
        media_base=media_base,
    )
    return {"payload": payload, "notes": notes}


@router.post("/api/addons/popup_tv/test")
async def send_test_popup(
    request: Request,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> Any:
    """Send a real short test popup to a target via PiPup (flag + CSRF + cooldown)."""
    _check_addon_writes_enabled(settings)
    _check_csrf(request)

    body = await _parse_json_object(request)
    if body is None:
        body = {}

    group_raw = body.get("group")
    group = group_raw if isinstance(group_raw, str) else "teman"
    if group not in GROUP_MODES:
        return JSONResponse(status_code=404, content={"detail": "unknown group"})

    name_raw = body.get("name")
    name = name_raw if isinstance(name_raw, str) else None
    lang_raw = body.get("language")
    language = lang_raw.strip().lower() if isinstance(lang_raw, str) else None

    target_id_raw = body.get("target_id")
    if target_id_raw is not None and not isinstance(target_id_raw, str):
        return JSONResponse(
            status_code=400,
            content={
                "detail": "validation failed",
                "errors": [{"field": "target_id", "error": "must be a string or null"}],
            },
        )
    target_id = target_id_raw.strip() if isinstance(target_id_raw, str) else None
    if target_id == "":
        target_id = None

    draft = body.get("config")
    if draft is not None:
        config, errors = validate_popup_config(draft, settings)
        if errors or config is None:
            return JSONResponse(
                status_code=400,
                content={"detail": "validation failed", "errors": errors},
            )
    else:
        config = load_effective_popup_config(settings)

    target = resolve_target(config, target_id)
    if target_id is not None and target is None:
        return JSONResponse(status_code=404, content={"detail": "unknown target"})

    eff_config = effective_popup_config(config, target)
    candidates: list[dict[str, str]] = []
    if isinstance(target, dict) and isinstance(target.get("candidates"), list):
        candidates = [c for c in target["candidates"] if isinstance(c, dict)]

    selected_media_base = candidates[0].get("media_base") if candidates else None
    payload, _notes = build_popup_preview_payload(
        eff_config,
        settings,
        group=group,
        name=name,
        language=language,
        media_base=selected_media_base,
    )
    if payload is None:
        return JSONResponse(
            status_code=400,
            content={"detail": "popup disabled for this group"},
        )

    try:
        duration = int(body.get("duration_s") or 8)
    except (TypeError, ValueError):
        duration = 8
    duration = max(1, min(30, duration))
    payload["duration"] = duration
    payload["id"] = TEST_POPUP_ID

    now = time.monotonic()
    elapsed = now - _TEST_LAST["ts"]
    if elapsed < TEST_COOLDOWN_S:
        wait = round(TEST_COOLDOWN_S - elapsed, 1)
        return JSONResponse(
            status_code=429,
            content={"detail": "test popup rate limited", "retry_after_s": wait},
        )
    _TEST_LAST["ts"] = now

    resolved_target_id = target.get("id") if isinstance(target, dict) else "tv"
    if len(candidates) == 1:
        base_url = candidates[0]["url"]
        selected_media_base = candidates[0]["media_base"]
    elif len(candidates) > 1:
        base_url = None
        for cand in candidates:
            cand_url = cand["url"]
            try:
                await _probe_pipup_state(cand_url, timeout=2.0)
                base_url = cand_url
                selected_media_base = cand["media_base"]
                break
            except Exception:  # noqa: BLE001 — try next candidate
                continue
        if base_url is None:
            _append_audit(
                settings,
                action="test_popup",
                result="failed",
                note=f"target={resolved_target_id} group={group} err=NoReachableCandidate",
            )
            return JSONResponse(
                status_code=502,
                content={"detail": "PiPup unreachable", "error": "no reachable candidate"},
            )
    else:
        base_url = config["provider"]["base_url"]

    if selected_media_base:
        payload["media"]["web"]["uri"] = f"{selected_media_base.rstrip('/')}/tv.html"

    woke = await _wake_pipup_if_needed(base_url, target)
    if not woke:
        _append_audit(
            settings,
            action="test_popup",
            result="failed",
            note=f"target={resolved_target_id} group={group} err=WakeFailed",
        )
        return JSONResponse(
            status_code=502,
            content={"detail": "PiPup wake failed", "error": "screen did not wake"},
        )

    try:
        code = await _send_pipup_test(base_url, payload)
    except Exception as exc:
        _append_audit(
            settings,
            action="test_popup",
            result="failed",
            note=f"target={resolved_target_id} group={group} err={type(exc).__name__}",
        )
        return JSONResponse(
            status_code=502,
            content={"detail": "PiPup unreachable", "error": str(exc)[:160]},
        )

    ok = code == 200
    _append_audit(
        settings,
        action="test_popup",
        result="ok" if ok else "failed",
        note=f"target={resolved_target_id} group={group} code={code}",
    )
    if not ok:
        return JSONResponse(
            status_code=502,
            content={"detail": "PiPup rejected test popup", "status_code": code},
        )
    return {"ok": True, "status_code": code, "payload": payload}


@router.post("/api/addons/popup_tv/targets/probe")
async def probe_popup_target(
    request: Request,
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> Any:
    """Read-only probe of a saved target (target_id) or ad-hoc candidates (+ optional adb_serial)."""
    body = await _parse_json_object(request)
    if body is None:
        return JSONResponse(
            status_code=400,
            content={
                "detail": "validation failed",
                "errors": [{"field": "_root", "error": "invalid JSON body"}],
            },
        )

    has_target_id = "target_id" in body and body["target_id"] is not None
    has_candidates = "candidates" in body and body["candidates"] is not None
    if has_target_id == has_candidates:
        return JSONResponse(
            status_code=400,
            content={"detail": "provide either target_id or candidates"},
        )

    if has_target_id:
        extra_keys = sorted(set(body.keys()) - {"target_id"})
        if extra_keys:
            return JSONResponse(
                status_code=400,
                content={
                    "detail": "validation failed",
                    "errors": [{"field": k, "error": "unknown field"} for k in extra_keys],
                },
            )
        tid = body["target_id"]
        if not isinstance(tid, str) or not tid.strip():
            return JSONResponse(
                status_code=400,
                content={
                    "detail": "validation failed",
                    "errors": [{"field": "target_id", "error": "must be a non-empty string"}],
                },
            )
        config = load_effective_popup_config(settings)
        target = resolve_target(config, tid.strip())
        if target is None:
            return JSONResponse(status_code=404, content={"detail": "unknown target"})
        return await anyio.to_thread.run_sync(popup_probe.probe_target, target, settings)

    extra_keys = sorted(set(body.keys()) - {"candidates", "adb_serial"})
    errors: list[dict[str, str]] = [
        {"field": k, "error": "unknown field"} for k in extra_keys
    ]
    candidates = _validate_candidates(body["candidates"], errors, prefix="candidates")
    adb_serial_raw = body.get("adb_serial", None)
    adb_serial: str | None = None
    if adb_serial_raw is not None:
        if popup_probe.validate_adb_serial(adb_serial_raw):
            adb_serial = adb_serial_raw
        else:
            errors.append(
                {
                    "field": "adb_serial",
                    "error": "must be null or match ^[A-Za-z0-9._:\\[\\]-]{1,100}$",
                }
            )
    if errors:
        return JSONResponse(
            status_code=400,
            content={"detail": "validation failed", "errors": errors},
        )

    adhoc_target: dict[str, Any] = {
        "id": None,
        "name": None,
        "kind": "pipup",
        "candidates": candidates,
        "timeout_s": 2.0,
        "adb_serial": adb_serial,
    }
    return await anyio.to_thread.run_sync(popup_probe.probe_target, adhoc_target, settings)


@router.get("/api/addons/popup_tv/audit")
def get_popup_audit(
    limit: int = Query(default=DEFAULT_AUDIT_LIMIT),
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Return newest-first popup_tv audit JSONL entries (limit clamped to 1..200)."""
    clamped = max(1, min(MAX_AUDIT_LIMIT, limit))
    return {"items": _read_audit(settings.popup_audit_file, limit=clamped)}


def _read_tail_lines(path: Path, max_bytes: int) -> list[str]:
    if not path.is_file():
        return []
    try:
        size = path.stat().st_size
        if size <= 0:
            return []
        with path.open("rb") as handle:
            start = max(0, size - max_bytes)
            handle.seek(start)
            raw = handle.read()
        if start > 0:
            nl = raw.find(b"\n")
            if nl == -1:
                return []
            raw = raw[nl + 1 :]
        return raw.decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []


def _read_tv_events_summary(log_path: Path) -> tuple[dict[str, Any] | None, bool, str | None]:
    """Extract newest (last_error, last_error_active, last_popup_at) from the last 128 KB of tv_events.jsonl."""
    lines = _read_tail_lines(log_path, TV_EVENTS_TAIL_BYTES)
    last_error: dict[str, Any] | None = None
    last_error_active = False
    seen_healthy_tv_state = False
    last_popup_at: str | None = None

    for raw_line in reversed(lines):
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            row = json.loads(stripped)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue

        ev_type = row.get("type")
        ts = row.get("ts") if isinstance(row.get("ts"), str) else None

        if last_popup_at is None and ev_type == "popup_notify" and ts:
            last_popup_at = ts

        if last_error is None:
            if ev_type == "tv_unreachable":
                msg = row.get("err") or row.get("error") or row.get("message") or "tv unreachable"
                last_error = {"ts": ts, "type": "tv_unreachable", "message": str(msg)}
                last_error_active = not seen_healthy_tv_state
            elif row.get("mediaError") is not None:
                last_error = {
                    "ts": ts,
                    "type": str(ev_type or "media_error"),
                    "message": str(row.get("mediaError")),
                }
                last_error_active = not seen_healthy_tv_state
            elif ev_type == "tv_state":
                seen_healthy_tv_state = True

        if last_error is not None and last_popup_at is not None:
            break

    return last_error, last_error_active, last_popup_at


def _read_target_events_summary(
    log_path: Path, target_id: str
) -> tuple[dict[str, Any] | None, bool, str | None]:
    """Extract newest (last_error, last_error_active, last_popup_at) for a non-TV target from popup_targets.jsonl."""
    lines = _read_tail_lines(log_path, TV_EVENTS_TAIL_BYTES)
    last_error: dict[str, Any] | None = None
    last_error_active = False
    last_popup_at: str | None = None
    seen_newest_for_target = False

    for raw_line in reversed(lines):
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            row = json.loads(stripped)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue

        row_tid = row.get("target") or row.get("target_id")
        if row_tid != target_id:
            continue

        ts = row.get("ts") if isinstance(row.get("ts"), str) else None
        ev_type = str(row.get("type") or "")
        err_val = row.get("err") or row.get("error") or row.get("message")
        is_error = (
            "error" in ev_type
            or "unreachable" in ev_type
            or ev_type in {"fail", "failed"}
            or row.get("ok") is False
            or (err_val is not None and row.get("ok") is not True and "notify" not in ev_type)
            or (row.get("code") is not None and row.get("code") != 200)
        )
        is_ok_notify = (
            not is_error
            and ev_type in {"popup_notify", "notify", "target_notify", "ok"}
            and (row.get("ok") is not False)
        ) or (not is_error and row.get("ok") is True and "cancel" not in ev_type)

        if not seen_newest_for_target:
            seen_newest_for_target = True
            last_error_active = is_error

        if last_error is None and is_error:
            msg = err_val or ev_type or "target error"
            last_error = {"ts": ts, "type": "target_error", "message": str(msg)}

        if last_popup_at is None and is_ok_notify and ts:
            last_popup_at = ts

        if last_error is not None and last_popup_at is not None:
            break

    return last_error, last_error_active, last_popup_at


def _get_health_cache_entry(target_id: str) -> dict[str, Any]:
    if target_id == "tv":
        return _HEALTH_CACHE
    entry = _HEALTH_CACHE_BY_TARGET.get(target_id)
    if entry is None:
        entry = {"base_url": None, "checked_mono": None, "result": None}
        _HEALTH_CACHE_BY_TARGET[target_id] = entry
    return entry


@router.get("/api/addons/popup_tv/health")
async def get_popup_health(
    target: str | None = Query(default=None),
    fresh: bool = Query(default=False),
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> Any:
    """Probe target PiPup /state (cached 10 s per target, timeout <= 2 s) and summarize logs."""
    config = load_effective_popup_config(settings)
    target_id_param = target.strip() if isinstance(target, str) and target.strip() else None
    resolved_target = resolve_target(config, target_id_param)
    if target_id_param is not None and resolved_target is None:
        return JSONResponse(status_code=404, content={"detail": "unknown target"})

    target_id = str(resolved_target["id"]) if isinstance(resolved_target, dict) else "tv"
    target_name = str(resolved_target["name"]) if isinstance(resolved_target, dict) else "TV"

    if target_id == "tv":
        last_error_log, last_error_active, last_popup_at = _read_tv_events_summary(
            settings.motion_logs_dir / "tv_events.jsonl"
        )
    else:
        last_error_log, last_error_active, last_popup_at = _read_target_events_summary(
            settings.motion_logs_dir / "popup_targets.jsonl", target_id
        )

    candidates: list[dict[str, str]] = []
    if isinstance(resolved_target, dict) and isinstance(resolved_target.get("candidates"), list):
        candidates = [c for c in resolved_target["candidates"] if isinstance(c, dict)]

    base_url_raw = (
        candidates[0].get("url")
        if candidates
        else config.get("provider", {}).get("base_url")
    )
    base_url, url_err = _validate_base_url(base_url_raw)
    if url_err is not None or base_url is None:
        checked_at = _now_site_str(settings)
        return {
            "target_id": target_id,
            "target_name": target_name,
            "url": base_url_raw if isinstance(base_url_raw, str) else None,
            "reachable": False,
            "screen_on": None,
            "dreaming": None,
            "visible": None,
            "popup_id": None,
            "checked_at": checked_at,
            "cached": False,
            "last_error": {
                "ts": checked_at,
                "type": "config_invalid",
                "message": url_err or "invalid provider base_url",
            },
            "last_error_active": True,
            "last_popup_at": last_popup_at,
        }

    cache_entry = _get_health_cache_entry(target_id)
    now_mono = _health_monotonic()
    cached_mono = cache_entry.get("checked_mono")
    cached_result = cache_entry.get("result")
    if (
        not fresh
        and cache_entry.get("base_url") == base_url
        and isinstance(cached_result, dict)
        and isinstance(cached_mono, (int, float))
        and (now_mono - cached_mono) < HEALTH_CACHE_TTL_S
    ):
        return {
            **cached_result,
            "target_id": target_id,
            "target_name": target_name,
            "cached": True,
            "last_error": last_error_log,
            "last_error_active": last_error_active,
            "last_popup_at": last_popup_at,
        }

    checked_at = _now_site_str(settings)
    probe_urls: list[str] = [base_url]
    for cand in candidates[1:]:
        cand_url, cand_err = _validate_base_url(cand.get("url"))
        if cand_err is None and cand_url is not None and cand_url not in probe_urls:
            probe_urls.append(cand_url)

    selected_url = base_url
    probe_result: dict[str, Any] = {
        "url": selected_url,
        "reachable": False,
        "screen_on": None,
        "dreaming": None,
        "visible": None,
        "popup_id": None,
        "checked_at": checked_at,
    }
    for cand_url in probe_urls:
        try:
            data = await _probe_pipup_state(cand_url, timeout=2.0)
            popup_id: str | None = None
            last_popup = data.get("lastPopup")
            if isinstance(last_popup, dict) and last_popup.get("id") is not None:
                popup_id = str(last_popup.get("id"))
            else:
                popups = data.get("popups")
                if isinstance(popups, list) and popups and isinstance(popups[0], dict):
                    if popups[0].get("id") is not None:
                        popup_id = str(popups[0].get("id"))
            selected_url = cand_url
            probe_result = {
                "url": selected_url,
                "reachable": True,
                "screen_on": data.get("screenOn"),
                "dreaming": data.get("dreaming"),
                "visible": data.get("visible"),
                "popup_id": popup_id,
                "checked_at": checked_at,
            }
            break
        except Exception:  # noqa: BLE001 — never 500 when device is unreachable
            continue

    cache_entry["base_url"] = base_url
    cache_entry["checked_mono"] = now_mono
    cache_entry["result"] = probe_result

    return {
        **probe_result,
        "target_id": target_id,
        "target_name": target_name,
        "cached": False,
        "last_error": last_error_log,
        "last_error_active": last_error_active,
        "last_popup_at": last_popup_at,
    }
