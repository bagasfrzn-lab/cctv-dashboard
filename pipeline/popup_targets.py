#!/usr/bin/env python3
"""Multi-target PiPup popup dispatcher (TV + tablet; LAN-first / Tailscale-fallback).

Reads $CCTV_TARGETS_FILE (default /opt/cctv/.config/cctv/targets.json).
Defensive parsing/validation: missing or invalid config falls back to a single
legacy TV target built from (legacy_url, legacy_media_base). Never raises.
"""
from __future__ import annotations

import copy
import json
import os
import re
import time
from typing import Any, Callable
from urllib.parse import urlparse

DEFAULT_TIMEOUT_S = 1.5
MIN_TIMEOUT_S = 0.5
MAX_TIMEOUT_S = 5.0
MAX_TARGETS = 16
MAX_CANDIDATES = 8
WAKE_POLL_MAX_S = 3.0
WAKE_POLL_INTERVAL_S = 0.5
TARGETS_FILE = os.environ.get("CCTV_TARGETS_FILE") or "/opt/cctv/.config/cctv/targets.json"
_TARGET_ID_RE = re.compile(r"^[a-z0-9_][a-z0-9_-]{0,31}$")
_ADB_SERIAL_RE = re.compile(r"^[A-Za-z0-9._:\[\]-]{1,100}$")


def _valid_http_url(val: Any) -> str | None:
    if not isinstance(val, str):
        return None
    s = val.strip()
    if not (s.startswith("http://") or s.startswith("https://")):
        return None
    parsed = urlparse(s)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    if parsed.query or parsed.fragment:
        return None
    return s.rstrip("/")


def _clamp_timeout(val: Any) -> float:
    if val is None or isinstance(val, bool):
        return DEFAULT_TIMEOUT_S
    try:
        t = float(val)
    except Exception:
        return DEFAULT_TIMEOUT_S
    return max(MIN_TIMEOUT_S, min(MAX_TIMEOUT_S, t))


def is_tv_target(target: dict[str, Any] | None) -> bool:
    if not isinstance(target, dict):
        return False
    return target.get("kind") == "tv" or target.get("id") == "tv"


def _legacy_targets(legacy_url: str, legacy_media_base: str) -> list[dict[str, Any]]:
    url = str(legacy_url or "").strip().rstrip("/")
    media_base = str(legacy_media_base or "").strip().rstrip("/")
    return [
        {
            "id": "tv",
            "name": "TV",
            "kind": "tv",
            "enabled": True,
            "allow_dreaming": True,
            "wake_when_off": False,
            "timeout_s": 2.0,
            "appearance": None,
            "candidates": [{"url": url, "media_base": media_base}],
        }
    ]


def _normalize_appearance(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    out: dict[str, Any] = {}
    if isinstance(raw.get("layout"), dict):
        out["layout"] = copy.deepcopy(raw["layout"])
    if isinstance(raw.get("groups"), dict):
        groups_out: dict[str, Any] = {}
        for gkey, gval in raw["groups"].items():
            if isinstance(gkey, str) and isinstance(gval, dict):
                groups_out[gkey] = copy.deepcopy(gval)
        if groups_out:
            out["groups"] = groups_out
    return out or None


def load_targets_from_config(
    popup_cfg: dict[str, Any] | None,
    legacy_url: str,
    legacy_media_base: str,
    targets_file: str | None = None,
) -> list[dict[str, Any]]:
    """Load and normalize targets from popup.json v2 config dict.

    If popup_cfg["targets"] is missing or invalid, falls back to targets.json
    (via load_targets) and then to the legacy single TV target.
    """
    fallback_path = targets_file if targets_file is not None else TARGETS_FILE

    def _fallback() -> list[dict[str, Any]]:
        return load_targets(fallback_path, legacy_url, legacy_media_base)

    if not isinstance(popup_cfg, dict):
        return _fallback()
    raw_targets = popup_cfg.get("targets")
    if not isinstance(raw_targets, list) or not raw_targets or len(raw_targets) > MAX_TARGETS:
        return _fallback()

    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in raw_targets:
        if not isinstance(item, dict):
            return _fallback()
        raw_id = item.get("id")
        if not isinstance(raw_id, str):
            return _fallback()
        tid = raw_id.strip()
        if not _TARGET_ID_RE.match(tid) or tid in seen_ids:
            return _fallback()
        seen_ids.add(tid)

        raw_name = item.get("name")
        if isinstance(raw_name, str) and raw_name.strip():
            name = raw_name.strip()[:64]
        else:
            name = tid

        raw_kind = item.get("kind")
        kind = raw_kind.strip().lower() if isinstance(raw_kind, str) and raw_kind.strip() else "pipup"
        enabled = item["enabled"] if isinstance(item.get("enabled"), bool) else True
        allow_dreaming = (
            item["allow_dreaming"] if isinstance(item.get("allow_dreaming"), bool) else False
        )
        wake_when_off = (
            item["wake_when_off"] if isinstance(item.get("wake_when_off"), bool) else False
        )
        timeout_s = _clamp_timeout(item.get("timeout_s"))

        raw_serial = item.get("adb_serial")
        adb_serial = (
            raw_serial.strip()
            if isinstance(raw_serial, str) and _ADB_SERIAL_RE.match(raw_serial.strip())
            else None
        )

        raw_cands = item.get("candidates")
        if not isinstance(raw_cands, list) or not raw_cands:
            return _fallback()
        candidates: list[dict[str, str]] = []
        for cand in raw_cands[:MAX_CANDIDATES]:
            if not isinstance(cand, dict):
                continue
            url = _valid_http_url(cand.get("url"))
            media_base = _valid_http_url(cand.get("media_base"))
            if url and media_base:
                candidates.append({"url": url, "media_base": media_base})
        if not candidates:
            return _fallback()

        normalized.append(
            {
                "id": tid,
                "name": name,
                "kind": kind,
                "enabled": enabled,
                "allow_dreaming": allow_dreaming,
                "wake_when_off": wake_when_off,
                "timeout_s": timeout_s,
                "adb_serial": adb_serial,
                "appearance": _normalize_appearance(item.get("appearance")),
                "candidates": candidates,
            }
        )

    return normalized


def effective_popup_config(
    popup_cfg: dict[str, Any] | None,
    target: dict[str, Any] | None,
) -> dict[str, Any]:
    """Return deep copy of popup_cfg with target.appearance partial overrides merged."""
    base = copy.deepcopy(popup_cfg) if isinstance(popup_cfg, dict) else {}
    appearance = target.get("appearance") if isinstance(target, dict) else None
    if not isinstance(appearance, dict):
        return base

    app_layout = appearance.get("layout")
    if isinstance(app_layout, dict):
        layout = base.get("layout")
        if not isinstance(layout, dict):
            layout = {}
            base["layout"] = layout
        for key, val in app_layout.items():
            if val is not None:
                layout[key] = copy.deepcopy(val)

    app_groups = appearance.get("groups")
    if isinstance(app_groups, dict):
        groups = base.get("groups")
        if not isinstance(groups, dict):
            groups = {}
            base["groups"] = groups
        for gkey, goverride in app_groups.items():
            if not isinstance(goverride, dict):
                continue
            existing = groups.get(gkey)
            if not isinstance(existing, dict):
                existing = {}
                groups[gkey] = existing
            for key, val in goverride.items():
                if val is not None:
                    existing[key] = copy.deepcopy(val)

    return base


def load_targets(path: str | None, legacy_url: str, legacy_media_base: str) -> list[dict[str, Any]]:
    """Load and normalize targets.json; missing/invalid file returns legacy single TV target."""
    if not path:
        return _legacy_targets(legacy_url, legacy_media_base)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return _legacy_targets(legacy_url, legacy_media_base)

    if not isinstance(data, dict):
        return _legacy_targets(legacy_url, legacy_media_base)
    if "version" in data and data.get("version") != 1:
        return _legacy_targets(legacy_url, legacy_media_base)

    raw_targets = data.get("targets")
    if not isinstance(raw_targets, list) or not raw_targets:
        return _legacy_targets(legacy_url, legacy_media_base)

    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in raw_targets:
        if not isinstance(item, dict):
            return _legacy_targets(legacy_url, legacy_media_base)
        raw_id = item.get("id")
        if not isinstance(raw_id, str) or not raw_id.strip():
            return _legacy_targets(legacy_url, legacy_media_base)
        tid = raw_id.strip()
        if tid in seen_ids:
            return _legacy_targets(legacy_url, legacy_media_base)
        seen_ids.add(tid)

        raw_name = item.get("name")
        name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else tid
        raw_kind = item.get("kind")
        kind = (
            raw_kind.strip().lower()
            if isinstance(raw_kind, str) and raw_kind.strip()
            else ("tv" if tid == "tv" else "tablet")
        )
        enabled = item["enabled"] if isinstance(item.get("enabled"), bool) else True
        allow_dreaming = (
            item["allow_dreaming"] if isinstance(item.get("allow_dreaming"), bool) else False
        )
        timeout_s = _clamp_timeout(item.get("timeout_s"))

        candidates: list[dict[str, str]] = []
        raw_cands = item.get("candidates")
        if isinstance(raw_cands, list):
            for cand in raw_cands:
                if not isinstance(cand, dict):
                    continue
                url = _valid_http_url(cand.get("url"))
                media_base = _valid_http_url(cand.get("media_base"))
                if url and media_base:
                    candidates.append({"url": url, "media_base": media_base})

        normalized.append(
            {
                "id": tid,
                "name": name,
                "kind": kind,
                "enabled": enabled,
                "allow_dreaming": allow_dreaming,
                "wake_when_off": False,
                "timeout_s": timeout_s,
                "appearance": None,
                "candidates": candidates,
            }
        )

    return normalized


def resolve_target(target: dict[str, Any] | None, session: Any) -> dict[str, Any] | None:
    """Try candidates in order via GET {url}/state; return first HTTP 200 JSON dict or None."""
    if not isinstance(target, dict) or session is None:
        return None
    timeout_s = _clamp_timeout(target.get("timeout_s"))
    for cand in target.get("candidates") or []:
        if not isinstance(cand, dict):
            continue
        url = _valid_http_url(cand.get("url"))
        media_base = _valid_http_url(cand.get("media_base"))
        if not url or not media_base:
            continue
        try:
            resp = session.get(f"{url}/state", timeout=timeout_s)
            if getattr(resp, "status_code", None) != 200:
                continue
            state = resp.json()
            if isinstance(state, dict):
                return {
                    "target": target,
                    "candidate": {"url": url, "media_base": media_base},
                    "state": state,
                }
        except Exception:
            continue
    return None


def target_can_show(target: dict[str, Any] | None, state: dict[str, Any] | None) -> bool:
    """Return True if target can display a popup given its /state response."""
    if not isinstance(state, dict) or not state:
        return False
    screen_on = bool(state.get("screenOn"))
    dreaming = bool(state.get("dreaming"))
    allow_dreaming = bool((target or {}).get("allow_dreaming", False))
    if allow_dreaming:
        return screen_on or dreaming
    return screen_on and not dreaming


def build_target_payload(base_payload: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    """Deep-copy base payload and rewrite media.web.uri for the resolved candidate."""
    payload = copy.deepcopy(base_payload)
    media_base = str((candidate or {}).get("media_base") or "").strip().rstrip("/")
    if media_base:
        media = payload.get("media")
        if not isinstance(media, dict):
            media = {}
            payload["media"] = media
        web = media.get("web")
        if not isinstance(web, dict):
            web = {}
            media["web"] = web
        web["uri"] = f"{media_base}/tv.html"
    return payload


def _result(
    target: dict[str, Any] | None,
    status: str,
    reason: str,
    url: str | None = None,
    code: int | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    t = target if isinstance(target, dict) else {}
    return {
        "target_id": str(t.get("id") or ""),
        "kind": t.get("kind"),
        "status": status,
        "reason": reason,
        "url": url,
        "code": code,
        "error": error,
    }


def _try_wake_target(
    target: dict[str, Any],
    url: str,
    session: Any,
    timeout: float,
) -> dict[str, Any] | None:
    """POST {url}/power?state=on and poll GET {url}/state until target_can_show or timeout."""
    power_timeout = min(max(MIN_TIMEOUT_S, float(timeout)), 3.0)
    try:
        resp = session.post(f"{url}/power", params={"state": "on"}, timeout=power_timeout)
        if getattr(resp, "status_code", None) not in (200, 202, 204):
            return None
    except Exception:
        return None

    state_timeout = _clamp_timeout(target.get("timeout_s"))
    max_attempts = max(1, int(WAKE_POLL_MAX_S / WAKE_POLL_INTERVAL_S))
    deadline = time.monotonic() + WAKE_POLL_MAX_S
    for _ in range(max_attempts):
        time.sleep(WAKE_POLL_INTERVAL_S)
        try:
            st_resp = session.get(f"{url}/state", timeout=state_timeout)
            if getattr(st_resp, "status_code", None) == 200:
                new_state = st_resp.json()
                if isinstance(new_state, dict) and target_can_show(target, new_state):
                    return new_state
        except Exception:
            pass
        if time.monotonic() >= deadline:
            break
    return None


def dispatch_notify(
    base_payload: dict[str, Any],
    targets: list[dict[str, Any]],
    session: Any,
    timeout: float = 5.0,
    payload_builder: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any] | None] | None = None,
) -> list[dict[str, Any]]:
    """Resolve and POST /notify to every enabled, reachable, active target. Never raises."""
    results: list[dict[str, Any]] = []
    for target in targets or []:
        if not isinstance(target, dict):
            continue
        if not target.get("enabled", True):
            results.append(_result(target, "skipped", "disabled"))
            continue
        resolved = resolve_target(target, session)
        if resolved is None:
            results.append(_result(target, "skipped", "unreachable"))
            continue
        cand = resolved["candidate"]
        url = cand["url"]
        state = resolved["state"]
        if not target_can_show(target, state):
            if bool(target.get("wake_when_off", False)) and not bool(state.get("screenOn")):
                woke_state = _try_wake_target(target, url, session, timeout)
                if woke_state is None:
                    results.append(_result(target, "skipped", "wake_failed", url=url))
                    continue
                state = woke_state
            else:
                reason = "dreaming" if state.get("dreaming") else "inactive"
                results.append(_result(target, "skipped", reason, url=url))
                continue
        try:
            if payload_builder is not None:
                payload = payload_builder(target, cand)
                if payload is None:
                    results.append(_result(target, "skipped", "disabled", url=url))
                    continue
            else:
                payload = build_target_payload(base_payload, cand)
            resp = session.post(f"{url}/notify", json=payload, timeout=timeout)
            code = getattr(resp, "status_code", None)
            if code == 200:
                results.append(_result(target, "ok", "sent", url=url, code=code))
            else:
                results.append(_result(target, "error", "http_error", url=url, code=code))
        except Exception as exc:
            results.append(_result(target, "error", "exception", url=url, error=repr(exc)[:160]))
    return results


def dispatch_cancel(
    targets: list[dict[str, Any]],
    session: Any,
    popup_id: str,
    timeout: float = 5.0,
) -> list[dict[str, Any]]:
    """Resolve and POST /cancel?id=<popup_id> to every enabled, reachable target. Never raises."""
    results: list[dict[str, Any]] = []
    for target in targets or []:
        if not isinstance(target, dict):
            continue
        if not target.get("enabled", True):
            results.append(_result(target, "skipped", "disabled"))
            continue
        resolved = resolve_target(target, session)
        if resolved is None:
            results.append(_result(target, "skipped", "unreachable"))
            continue
        url = resolved["candidate"]["url"]
        try:
            resp = session.post(f"{url}/cancel", params={"id": popup_id}, timeout=timeout)
            code = getattr(resp, "status_code", None)
            if code == 200:
                results.append(_result(target, "ok", "cancelled", url=url, code=code))
            else:
                results.append(_result(target, "error", "http_error", url=url, code=code))
        except Exception as exc:
            results.append(_result(target, "error", "exception", url=url, error=repr(exc)[:160]))
    return results
