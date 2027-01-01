"""Read-only SQLite helpers, defensive JSON parsers, and safe image path validation."""

from __future__ import annotations

import json
import math
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

WIB = ZoneInfo("Asia/Jakarta")
QUALITY_SAFE_KEYS: tuple[str, ...] = ("score", "px_h", "frontal", "sharp", "conf")


def get_conn(db_path: str | Path) -> sqlite3.Connection:
    """Open SQLite strictly in read-only mode with WAL-friendly timeouts."""
    uri = f"file:{Path(db_path)}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=2)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=2000;")
    conn.execute("PRAGMA query_only=ON;")
    return conn


@contextmanager
def open_ro_db(db_path: str | Path) -> Iterator[sqlite3.Connection]:
    """Context manager yielding a read-only SQLite connection and closing it cleanly."""
    conn = get_conn(db_path)
    try:
        yield conn
    finally:
        conn.close()


def format_stranger_label(stranger_id: int) -> str:
    """Format a stranger cluster ID as tamu-NN."""
    return f"tamu-{int(stranger_id):02d}"


def parse_quality_json(raw: str | None) -> dict[str, Any] | None:
    """Parse events.quality JSON and return only the safe numeric/metric subset."""
    if not raw or not isinstance(raw, str):
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    return {key: data.get(key) for key in QUALITY_SAFE_KEYS}


def _to_finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return num if math.isfinite(num) else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            num = float(text)
            return num if math.isfinite(num) else None
        except ValueError:
            return None
    return None


def parse_face_score(raw: Any) -> float | None:
    """Defensively parse faces.quality or strangers.quality into a float score.

    Supports floats, numeric strings, and legacy JSON object strings such as
    ``'{"score": 0.8000}'``.
    """
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return _to_finite_float(raw)
    if isinstance(raw, dict):
        return _to_finite_float(raw.get("score"))
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        direct = _to_finite_float(text)
        if direct is not None:
            return direct
        try:
            parsed = json.loads(text)
        except ValueError:
            return None
        if isinstance(parsed, dict):
            return _to_finite_float(parsed.get("score"))
        return _to_finite_float(parsed)
    return None


def safe_image_path(path: str | None, captures_root: str | Path) -> Path | None:
    """Resolve and validate that an image path lies strictly inside captures_root.

    Blocks ``..`` traversal, symlinks escaping the captures root, arbitrary
    absolute paths, directories, and missing files.
    """
    if not path or not isinstance(path, str) or "\x00" in path:
        return None
    if not captures_root:
        return None
    try:
        root = os.path.realpath(str(captures_root))
        target = os.path.realpath(path)
        common = os.path.commonpath([root, target])
    except (ValueError, OSError):
        return None
    if common != root or target == root:
        return None
    if not os.path.isfile(target):
        return None
    return Path(target)
