"""Whitelisted read-only log tail endpoint with symlink-escape protection."""

from __future__ import annotations

import json
import os
import re
from collections import deque
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from app.auth import require_auth
from app.config import Settings, get_settings

DEFAULT_LINES = 200
MAX_LINES = 1000
_TS_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}(?: \d{2}:\d{2}:\d{2})?)")

router = APIRouter()


def _resolve_source(source: str, settings: Settings) -> tuple[Path, Path]:
    if source == "service":
        return settings.bot_logs_dir, settings.bot_logs_dir / "service.jsonl"
    if source == "motion":
        motion_events = settings.motion_events_path
        motion_logs = settings.motion_logs_dir
        try:
            motion_events_parent = Path(os.path.abspath(motion_events)).parent
            motion_logs_abs = Path(os.path.abspath(motion_logs))
            base = motion_logs if motion_events_parent == motion_logs_abs else motion_events_parent
        except OSError:
            base = motion_logs
        return base, motion_events
    if source == "tv":
        return settings.motion_logs_dir, settings.motion_logs_dir / "tv_events.jsonl"
    if source == "metrics":
        return settings.motion_logs_dir, settings.motion_logs_dir / "metrics.csv"
    if source == "guard":
        return settings.motion_logs_dir, settings.motion_logs_dir / "bitrate_guard.log"
    raise HTTPException(status_code=404, detail="unknown log source")


def _normalize_filter_bound(raw: str | None, *, is_end: bool) -> str | None:
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    if len(text) == 10:
        return f"{text} 23:59:59" if is_end else f"{text} 00:00:00"
    return text


def _extract_line_ts(line: str, source: str) -> str | None:
    if line.startswith("{"):
        try:
            rec = json.loads(line)
            if isinstance(rec, dict) and isinstance(rec.get("ts"), str):
                return rec["ts"]
        except ValueError:
            pass
    if source == "metrics":
        first_col = line.split(",", 1)[0].strip()
        if _TS_PREFIX_RE.match(first_col):
            return first_col
        return None
    match = _TS_PREFIX_RE.match(line.lstrip())
    if match:
        return match.group(1)
    return None


@router.get("/api/logs/{source}")
def read_log_tail(
    source: str,
    lines: int = Query(default=DEFAULT_LINES),
    q: str = Query(default=""),
    from_raw: str | None = Query(default=None, alias="from"),
    to_raw: str | None = Query(default=None, alias="to"),
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Return the chronological tail of a whitelisted log file."""
    base_dir, candidate_path = _resolve_source(source, settings)

    base_real = os.path.realpath(base_dir)
    target_real = os.path.realpath(candidate_path)
    try:
        if os.path.commonpath([base_real, target_real]) != base_real:
            raise HTTPException(status_code=404, detail="log source unavailable")
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="log source unavailable") from exc

    if not os.path.isfile(target_real):
        return {"source": source, "lines": [], "count": 0, "truncated": False}

    clamped_lines = max(1, min(MAX_LINES, lines))
    query_lower = q.lower() if q else ""
    from_ts = _normalize_filter_bound(from_raw, is_end=False)
    to_ts = _normalize_filter_bound(to_raw, is_end=True)
    has_time_filter = from_ts is not None or to_ts is not None

    buf: deque[str] = deque(maxlen=clamped_lines)
    matched_count = 0

    try:
        with open(target_real, "r", encoding="utf-8", errors="replace") as fh:
            for raw_line in fh:
                line = raw_line.rstrip("\r\n")
                if query_lower and query_lower not in line.lower():
                    continue
                if has_time_filter:
                    ts = _extract_line_ts(line, source)
                    if ts is None:
                        continue
                    if len(ts) == 10:
                        ts = f"{ts} 00:00:00"
                    if from_ts is not None and ts < from_ts:
                        continue
                    if to_ts is not None and ts > to_ts:
                        continue
                matched_count += 1
                buf.append(line)
    except OSError:
        return {"source": source, "lines": [], "count": 0, "truncated": False}

    result_lines = list(buf)
    return {
        "source": source,
        "lines": result_lines,
        "count": len(result_lines),
        "truncated": matched_count > clamped_lines,
    }
