#!/usr/bin/env python3
"""Shared portable site profile loader (Phase 2D).

Reads $CCTV_SITE_CONFIG (default /opt/cctv/.config/cctv/site.json), merges with
built-in defaults (equal to this installation's previous hardcoded values), never raises.
Precedence for consumers: env var > site.json > defaults.
"""
from __future__ import annotations

import copy
import json
import os

DEFAULT_PATH = "/opt/cctv/.config/cctv/site.json"

DEFAULTS = {
    "version": 1,
    "site": {
        "name": "Example Homelab",
        "subtitle_en": "Garage · Local",
        "subtitle_id": "Garasi · Lokal",
        "timezone": "Asia/Jakarta",
        "utc_offset_hours": 7,
        "language": "en",
    },
    "urls": {
        "motion": "http://192.0.2.13:8099",
        "snapshot": "http://192.0.2.13:8099/poster.jpg",
        "go2rtc": "http://192.0.2.13:1984",
        "pipup": "http://192.0.2.31:7979",
        "camera_onvif": "http://192.0.2.41:8000/onvif/",
        "camera_host": "192.0.2.41",
        "camera_rtsp_port": 8554,
    },
    "telegram": {"chat_id": 0},
    "paths": {
        "config_dir": "/opt/cctv/.config/cctv",
        "bot_base": "/opt/cctv/cctv-bot",
        "motion_base": "/opt/cctv/cctv-motion",
    },
}


def _deep_merge(base, over):
    out = copy.deepcopy(base)
    if isinstance(over, dict):
        for k, v in over.items():
            if isinstance(v, dict) and isinstance(out.get(k), dict):
                out[k] = _deep_merge(out[k], v)
            elif v is not None:
                out[k] = v
    return out


def load_site_profile(path=None):
    """Return merged site profile dict (never raises; missing/invalid -> defaults)."""
    p = path or os.environ.get("CCTV_SITE_CONFIG") or DEFAULT_PATH
    try:
        with open(p, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            return copy.deepcopy(DEFAULTS)
        merged = _deep_merge(DEFAULTS, data)
    except Exception:
        merged = copy.deepcopy(DEFAULTS)
    # sanitize: language + utc offset
    site = merged.get("site") or {}
    if site.get("language") not in ("en", "id"):
        site["language"] = "en"
    try:
        off = float(site.get("utc_offset_hours"))
        if not (-12 <= off <= 14):
            off = 7.0
    except Exception:
        off = 7.0
    site["utc_offset_hours"] = off
    merged["site"] = site
    return merged


def get_profile():
    return load_site_profile()


if __name__ == "__main__":
    import pprint
    pprint.pprint(load_site_profile())
