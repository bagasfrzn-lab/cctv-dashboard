"""Read-only report endpoints aggregating SQLite events and JSONL logs."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query

from app.auth import require_auth
from app.config import Settings, get_settings

WIB = ZoneInfo("Asia/Jakarta")
MAX_RANGE_DAYS = 90
DEFAULT_SUMMARY_DAYS = 7
DEFAULT_DAILY_DAYS = 14
TV_RECENT_TYPES = frozenset({"popup_notify", "popup_cancel", "tv_unreachable"})

router = APIRouter()


def _now_wib() -> datetime:
    return datetime.now(WIB)


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def _parse_wib_bound(raw: str | None, *, is_end: bool) -> datetime | None:
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    if len(text) == 10:
        try:
            d = datetime.strptime(text, "%Y-%m-%d").date()
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail=f"invalid date format: {text}"
            ) from exc
        if is_end:
            return datetime(d.year, d.month, d.day, 23, 59, 59)
        return datetime(d.year, d.month, d.day, 0, 0, 0)
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=f"invalid timestamp format: {text}"
        ) from exc


def _resolve_range(
    from_raw: str | None,
    to_raw: str | None,
    *,
    default_days: int = DEFAULT_SUMMARY_DAYS,
    max_days: int = MAX_RANGE_DAYS,
) -> tuple[str, str]:
    now_date = _now_wib().date()
    to_dt = _parse_wib_bound(to_raw, is_end=True)
    if to_dt is None:
        to_dt = datetime(now_date.year, now_date.month, now_date.day, 23, 59, 59)

    from_dt = _parse_wib_bound(from_raw, is_end=False)
    if from_dt is None:
        start_date = to_dt.date() - timedelta(days=default_days - 1)
        from_dt = datetime(start_date.year, start_date.month, start_date.day, 0, 0, 0)

    if from_dt > to_dt:
        raise HTTPException(
            status_code=400, detail="invalid date range: from must be <= to"
        )

    if (to_dt.date() - from_dt.date()).days > max_days:
        clamped_date = to_dt.date() - timedelta(days=max_days)
        from_dt = datetime(clamped_date.year, clamped_date.month, clamped_date.day, 0, 0, 0)

    return from_dt.strftime("%Y-%m-%d %H:%M:%S"), to_dt.strftime("%Y-%m-%d %H:%M:%S")


def _safe_log_file(base_dir: Path, filename: str) -> Path | None:
    base_real = os.path.realpath(base_dir)
    target_real = os.path.realpath(base_dir / filename)
    try:
        if os.path.commonpath([base_real, target_real]) != base_real:
            return None
    except ValueError:
        return None
    path = Path(target_real)
    return path if path.is_file() else None


def _iter_jsonl_in_range(
    path: Path | None,
    from_ts: str,
    to_ts: str,
) -> list[dict[str, Any]]:
    if path is None:
        return []
    records: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict):
                    continue
                ts = rec.get("ts")
                if not isinstance(ts, str):
                    continue
                if from_ts <= ts <= to_ts:
                    records.append(rec)
    except OSError:
        return []
    return records


def _open_readonly_db(db_path: Path) -> sqlite3.Connection | None:
    if not db_path.is_file():
        return None
    quoted = quote(str(db_path.resolve()), safe="/")
    conn = sqlite3.connect(f"file:{quoted}?mode=ro", uri=True, timeout=2)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=2000;")
    conn.execute("PRAGMA query_only=ON;")
    return conn


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _fetch_events_rows(
    db_path: Path,
    from_ts: str,
    to_ts: str,
) -> list[sqlite3.Row]:
    conn: sqlite3.Connection | None = None
    try:
        conn = _open_readonly_db(db_path)
        if conn is None:
            return []
        cur = conn.execute(
            """
            SELECT id, detected_at, match_name, suggest_name,
                   tg_status, confirm_status, enroll_status
            FROM events
            WHERE detected_at >= ? AND detected_at <= ?
            ORDER BY detected_at ASC, id ASC
            """,
            (from_ts, to_ts),
        )
        return cur.fetchall()
    except (sqlite3.Error, OSError):
        return []
    finally:
        if conn is not None:
            conn.close()


@router.get("/api/reports/summary")
def report_summary(
    from_ts_raw: str | None = Query(default=None, alias="from"),
    to_ts_raw: str | None = Query(default=None, alias="to"),
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Return aggregated event, enrollment, and TV popup metrics for a date range."""
    from_ts, to_ts = _resolve_range(from_ts_raw, to_ts_raw)

    rows = _fetch_events_rows(settings.db_path, from_ts, to_ts)

    events_count = len(rows)
    sent = 0
    suppressed = 0
    known = 0
    suggest = 0
    unknown = 0
    confirmed = 0
    enrolled_event_ids: set[int] = set()
    enrolled_no_id = 0
    by_hour = [0] * 24
    by_day_map: dict[str, dict[str, Any]] = {}

    for row in rows:
        detected_at = row["detected_at"] or ""
        tg_status = row["tg_status"]
        match_name = row["match_name"]
        suggest_name = row["suggest_name"]
        confirm_status = row["confirm_status"]
        enroll_status = row["enroll_status"]

        is_sent = tg_status == "sent"
        is_suppressed = tg_status == "suppressed"
        is_known = match_name is not None
        is_suggest = suggest_name is not None and match_name is None
        is_unknown = match_name is None and suggest_name is None

        if is_sent:
            sent += 1
        if is_suppressed:
            suppressed += 1
        if is_known:
            known += 1
        if is_suggest:
            suggest += 1
        if is_unknown:
            unknown += 1
        if confirm_status == "confirmed":
            confirmed += 1
        if enroll_status == "enrolled":
            enrolled_event_ids.add(int(row["id"]))

        if len(detected_at) >= 13:
            try:
                hour = int(detected_at[11:13])
                if 0 <= hour <= 23:
                    by_hour[hour] += 1
            except ValueError:
                pass

        if len(detected_at) >= 10:
            day_key = detected_at[:10]
            bucket = by_day_map.get(day_key)
            if bucket is None:
                bucket = {
                    "date": day_key,
                    "events": 0,
                    "sent": 0,
                    "suppressed": 0,
                    "known": 0,
                    "suggest": 0,
                    "unknown": 0,
                }
                by_day_map[day_key] = bucket
            bucket["events"] += 1
            if is_sent:
                bucket["sent"] += 1
            if is_suppressed:
                bucket["suppressed"] += 1
            if is_known:
                bucket["known"] += 1
            if is_suggest:
                bucket["suggest"] += 1
            if is_unknown:
                bucket["unknown"] += 1

    service_path = _safe_log_file(settings.bot_logs_dir, "service.jsonl")
    for rec in _iter_jsonl_in_range(service_path, from_ts, to_ts):
        if rec.get("type") != "enrolled":
            continue
        event_id = rec.get("event")
        if isinstance(event_id, int) and not isinstance(event_id, bool):
            enrolled_event_ids.add(event_id)
        else:
            enrolled_no_id += 1

    tv_path = _safe_log_file(settings.motion_logs_dir, "tv_events.jsonl")
    notify_ok = 0
    notify_failed = 0
    cancels = 0
    first_frame_values: list[float] = []

    for rec in _iter_jsonl_in_range(tv_path, from_ts, to_ts):
        rtype = rec.get("type")
        if rtype == "popup_notify":
            if rec.get("code") == 200:
                notify_ok += 1
            else:
                notify_failed += 1
        elif rtype == "popup_cancel":
            cancels += 1
        elif rtype == "tv_state":
            ff_ms = rec.get("firstFrameMs")
            if rec.get("visible") is True and _is_number(ff_ms):
                first_frame_values.append(float(ff_ms))

    ff_samples = len(first_frame_values)
    ff_avg = round(sum(first_frame_values) / ff_samples) if ff_samples > 0 else None

    by_day = [by_day_map[k] for k in sorted(by_day_map.keys())]

    return {
        "from": from_ts,
        "to": to_ts,
        "events": events_count,
        "sent": sent,
        "suppressed": suppressed,
        "known": known,
        "suggest": suggest,
        "unknown": unknown,
        "confirmed": confirmed,
        "enrolled": len(enrolled_event_ids) + enrolled_no_id,
        "tv": {
            "notify_ok": notify_ok,
            "notify_failed": notify_failed,
            "cancels": cancels,
            "first_frame_avg_ms": ff_avg,
            "first_frame_samples": ff_samples,
        },
        "by_hour": by_hour,
        "by_day": by_day,
    }


@router.get("/api/reports/daily")
def report_daily(
    days: int = Query(default=DEFAULT_DAILY_DAYS),
    end_date_raw: str | None = Query(default=None, alias="end_date"),
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Return daily ascending metrics including zero-count days (days clamped 1..90)."""
    clamped_days = _clamp(days, 1, MAX_RANGE_DAYS)

    if end_date_raw and end_date_raw.strip():
        try:
            end_d = datetime.strptime(end_date_raw.strip(), "%Y-%m-%d").date()
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail=f"invalid end_date format: {end_date_raw}"
            ) from exc
    else:
        end_d = _now_wib().date()

    start_d = end_d - timedelta(days=clamped_days - 1)
    from_ts = f"{start_d.isoformat()} 00:00:00"
    to_ts = f"{end_d.isoformat()} 23:59:59"

    day_map: dict[str, dict[str, Any]] = {}
    ff_by_day: dict[str, list[float]] = {}
    cur_d: date = start_d
    while cur_d <= end_d:
        key = cur_d.isoformat()
        day_map[key] = {
            "date": key,
            "events": 0,
            "sent": 0,
            "suppressed": 0,
            "known": 0,
            "suggest": 0,
            "unknown": 0,
            "confirmed": 0,
            "tv_notify_ok": 0,
            "tv_notify_failed": 0,
            "tv_first_frame_avg_ms": None,
        }
        ff_by_day[key] = []
        cur_d += timedelta(days=1)

    for row in _fetch_events_rows(settings.db_path, from_ts, to_ts):
        detected_at = row["detected_at"] or ""
        if len(detected_at) < 10:
            continue
        bucket = day_map.get(detected_at[:10])
        if bucket is None:
            continue
        bucket["events"] += 1
        if row["tg_status"] == "sent":
            bucket["sent"] += 1
        if row["tg_status"] == "suppressed":
            bucket["suppressed"] += 1
        if row["match_name"] is not None:
            bucket["known"] += 1
        elif row["suggest_name"] is not None:
            bucket["suggest"] += 1
        else:
            bucket["unknown"] += 1
        if row["confirm_status"] == "confirmed":
            bucket["confirmed"] += 1

    tv_path = _safe_log_file(settings.motion_logs_dir, "tv_events.jsonl")
    for rec in _iter_jsonl_in_range(tv_path, from_ts, to_ts):
        ts = rec["ts"]
        if len(ts) < 10:
            continue
        key = ts[:10]
        bucket = day_map.get(key)
        if bucket is None:
            continue
        rtype = rec.get("type")
        if rtype == "popup_notify":
            if rec.get("code") == 200:
                bucket["tv_notify_ok"] += 1
            else:
                bucket["tv_notify_failed"] += 1
        elif rtype == "tv_state":
            ff_ms = rec.get("firstFrameMs")
            if rec.get("visible") is True and _is_number(ff_ms):
                ff_by_day[key].append(float(ff_ms))

    result_days: list[dict[str, Any]] = []
    for key in sorted(day_map.keys()):
        bucket = day_map[key]
        samples = ff_by_day[key]
        if samples:
            bucket["tv_first_frame_avg_ms"] = round(sum(samples) / len(samples))
        result_days.append(bucket)

    return {"days": result_days}


@router.get("/api/reports/tv")
def report_tv(
    from_ts_raw: str | None = Query(default=None, alias="from"),
    to_ts_raw: str | None = Query(default=None, alias="to"),
    limit: int = Query(default=50),
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Return TV popup delivery counts and recent popup/unreachable entries."""
    from_ts, to_ts = _resolve_range(from_ts_raw, to_ts_raw)
    clamped_limit = _clamp(limit, 1, 200)

    tv_path = _safe_log_file(settings.motion_logs_dir, "tv_events.jsonl")
    notify_ok = 0
    notify_failed = 0
    recent: list[dict[str, Any]] = []

    for rec in _iter_jsonl_in_range(tv_path, from_ts, to_ts):
        rtype = rec.get("type")
        if rtype == "popup_notify":
            if rec.get("code") == 200:
                notify_ok += 1
            else:
                notify_failed += 1
        if rtype in TV_RECENT_TYPES:
            recent.append(rec)

    recent_newest_first = list(reversed(recent))
    return {
        "notify_ok": notify_ok,
        "notify_failed": notify_failed,
        "recent": recent_newest_first[:clamped_limit],
    }
