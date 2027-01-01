#!/usr/bin/env python3
"""Shared settings loader (Phase 2A).

Reads /opt/cctv/.config/cctv/settings.json (written by the dashboard settings store),
validates each editable key against its schema and returns effective values.
Missing/invalid file or values silently fall back to code defaults — never raises.
Set CCTV_SETTINGS_SOURCE=code to ignore the file completely (instant rollback).
"""
from __future__ import annotations

import json
import math
import os

DEFAULTS = {
    # bot
    "KNOWN_SIM": 0.50,
    "KNOWN_MARGIN": 0.12,
    "AUTO_LEARN_SIM": 0.65,
    "AUTO_LEARN_MARGIN": 0.15,
    "SUGGEST_LOW": 0.40,
    "SUGGEST_MARGIN": 0.10,
    "AUTO_TEMPLATE_MAX": 25,
    "UNKNOWN_REPEAT": 120,
    "UNKNOWN_SCORE_JUMP": 0.10,
    "KNOWN_REPEAT": 300,
    "SUGGEST_REPEAT": 300,
    "MAX_FACES_PER_WINDOW": 5,
    # motion
    "STILL_TIMEOUT_UNKNOWN": 180,
    "STILL_TIMEOUT_KNOWN": 600,
    "PERSIST_POLL": 8,
    "PERSIST_EMPTY_STOP": 2,
    "COOLDOWN": 120,
    "POPUP_W": 320,
    "POPUP_H": 180,
    "POPUP_TITLE_SIZE": 11,
    "POPUP_CORNER_RADIUS": 12,
    "MIN_RATIO": 0.006,
    "YOLO_CONF": 0.35,
    "DEBOUNCE_FRAMES": 2,
}

# key -> (kind, min, max): kind "float" or "int"
SPECS = {
    "KNOWN_SIM": ("float", 0.35, 0.85),
    "KNOWN_MARGIN": ("float", 0.05, 0.30),
    "AUTO_LEARN_SIM": ("float", 0.50, 0.90),
    "AUTO_LEARN_MARGIN": ("float", 0.05, 0.30),
    "SUGGEST_LOW": ("float", 0.30, 0.60),
    "SUGGEST_MARGIN": ("float", 0.05, 0.25),
    "AUTO_TEMPLATE_MAX": ("int", 5, 50),
    "UNKNOWN_REPEAT": ("int", 30, 600),
    "UNKNOWN_SCORE_JUMP": ("float", 0.05, 0.30),
    "KNOWN_REPEAT": ("int", 60, 900),
    "SUGGEST_REPEAT": ("int", 60, 900),
    "MAX_FACES_PER_WINDOW": ("int", 1, 10),
    "STILL_TIMEOUT_UNKNOWN": ("int", 60, 600),
    "STILL_TIMEOUT_KNOWN": ("int", 120, 1800),
    "PERSIST_POLL": ("int", 3, 25),
    "PERSIST_EMPTY_STOP": ("int", 1, 5),
    "COOLDOWN": ("int", 30, 600),
    "POPUP_W": ("int", 240, 640),
    "POPUP_H": ("int", 135, 360),
    "POPUP_TITLE_SIZE": ("int", 9, 20),
    "POPUP_CORNER_RADIUS": ("int", 0, 24),
    "MIN_RATIO": ("float", 0.002, 0.050),
    "YOLO_CONF": ("float", 0.20, 0.60),
    "DEBOUNCE_FRAMES": ("int", 1, 5),
}

DEFAULT_PATH = "/opt/cctv/.config/cctv/settings.json"


def _valid(key, val):
    kind, lo, hi = SPECS[key]
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    if kind == "float":
        f = float(val)
        if not math.isfinite(f) or f < lo or f > hi:
            return None
        return f
    f = float(val)
    if not math.isfinite(f) or not f.is_integer():
        return None
    i = int(f)
    if i < lo or i > hi:
        return None
    return i


def load_settings(path=None, source=None):
    """Return dict of effective settings for all editable keys (never raises)."""
    out = dict(DEFAULTS)
    src = (source if source is not None else os.environ.get("CCTV_SETTINGS_SOURCE") or "file")
    if str(src).strip().lower() == "code":
        return out
    p = path or os.environ.get("CCTV_SETTINGS_FILE") or DEFAULT_PATH
    try:
        with open(p, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        values = data.get("values") if isinstance(data, dict) else None
        if not isinstance(values, dict):
            return out
    except Exception:
        return out
    for key, val in values.items():
        if key not in SPECS:
            continue
        v = _valid(key, val)
        if v is not None:
            out[key] = v
    # cross-field safety (mirror dashboard validation): invalid combos -> leave defaults
    if not (out["SUGGEST_LOW"] <= out["KNOWN_SIM"] < out["AUTO_LEARN_SIM"]):
        out["KNOWN_SIM"] = DEFAULTS["KNOWN_SIM"]
        out["AUTO_LEARN_SIM"] = DEFAULTS["AUTO_LEARN_SIM"]
        out["SUGGEST_LOW"] = DEFAULTS["SUGGEST_LOW"]
    if out["STILL_TIMEOUT_KNOWN"] < out["STILL_TIMEOUT_UNKNOWN"]:
        out["STILL_TIMEOUT_KNOWN"] = DEFAULTS["STILL_TIMEOUT_KNOWN"]
        out["STILL_TIMEOUT_UNKNOWN"] = DEFAULTS["STILL_TIMEOUT_UNKNOWN"]
    return out


if __name__ == "__main__":
    import pprint
    pprint.pprint(load_settings())
