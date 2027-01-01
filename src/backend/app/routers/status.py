"""Health and system status endpoints (read-only)."""

from __future__ import annotations

import json
import math
import os
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends

from app.auth import require_auth
from app.config import Settings, get_settings
from app.db import open_ro_db
from app.upstream import SYSTEMD_UNITS, fetch_pipup_state, query_systemd_units

WIB = ZoneInfo("Asia/Jakarta")
MOTION_EVENTS_TAIL_BYTES = 256 * 1024
VISIT_ACTIVE_WINDOW_S = 20.0

router = APIRouter()


def _now_wib() -> str:
    return datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")


def _now_site_dt(settings: Settings) -> datetime:
    """Return current datetime in the configured site timezone (test-mockable)."""
    tz = timezone(timedelta(hours=settings.site_utc_offset_hours))
    return datetime.now(tz)


def _read_meminfo() -> tuple[float | None, int | None]:
    meminfo = Path("/proc/meminfo")
    if not meminfo.is_file():
        return None, None
    try:
        values: dict[str, int] = {}
        for line in meminfo.read_text(encoding="utf-8").splitlines():
            if ":" not in line:
                continue
            key, rest = line.split(":", 1)
            parts = rest.strip().split()
            if parts and parts[0].isdigit():
                values[key.strip()] = int(parts[0])
        total_kb = values.get("MemTotal")
        avail_kb = values.get("MemAvailable")
        if not total_kb or avail_kb is None:
            return None, None
        used_pct = round(((total_kb - avail_kb) / total_kb) * 100.0, 1)
        avail_mb = avail_kb // 1024
        return used_pct, avail_mb
    except OSError:
        return None, None


def _read_host_stats(settings: Settings) -> dict[str, Any]:
    try:
        load1: float | None = round(os.getloadavg()[0], 2)
    except OSError:
        load1 = None

    mem_used_pct, mem_avail_mb = _read_meminfo()

    disk_target = settings.captures_dir if settings.captures_dir.exists() else Path("/")
    try:
        disk_free_gb: float | None = round(shutil.disk_usage(disk_target).free / (1024**3), 1)
    except OSError:
        disk_free_gb = None

    return {
        "load1": load1,
        "mem_used_pct": mem_used_pct,
        "mem_avail_mb": mem_avail_mb,
        "disk_free_gb": disk_free_gb,
    }


def _read_bot_status(bot_logs_dir: Path) -> dict[str, Any] | None:
    status_file = bot_logs_dir / "status.json"
    if not status_file.is_file():
        return None
    try:
        data = json.loads(status_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _read_db_counts(db_path: Path) -> dict[str, int]:
    zeros = {
        "events_total": 0,
        "persons_total": 0,
        "faces_total": 0,
        "strangers_total": 0,
    }
    if not db_path.is_file():
        return zeros

    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2)
        conn.execute("PRAGMA busy_timeout=2000;")
        conn.execute("PRAGMA query_only=ON;")
        counts = dict(zeros)
        for key, table in (
            ("events_total", "events"),
            ("persons_total", "persons"),
            ("faces_total", "faces"),
            ("strangers_total", "strangers"),
        ):
            row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
            counts[key] = int(row[0]) if row else 0
        return counts
    except (sqlite3.Error, OSError):
        return zeros
    finally:
        if conn is not None:
            conn.close()


@router.get("/api/health")
def health() -> dict[str, str]:
    """Unauthenticated liveness probe returning current WIB timestamp."""
    return {"status": "ok", "time": _now_wib()}


@router.get("/api/status")
def status(
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Aggregated read-only status for services, host, bot, TV, and DB counts."""
    services = query_systemd_units(SYSTEMD_UNITS, timeout=2.0)
    host = _read_host_stats(settings)
    bot = _read_bot_status(settings.bot_logs_dir)
    tv_raw = fetch_pipup_state(settings.pipup_url, timeout=2.0)
    tv = {
        "reachable": bool(tv_raw.get("reachable", False)),
        "screenOn": tv_raw.get("screenOn"),
        "dreaming": tv_raw.get("dreaming"),
        "visible": tv_raw.get("visible"),
        "popupsShown": tv_raw.get("popupsShown"),
    }
    counts = _read_db_counts(settings.db_path)

    return {
        "generated_at": _now_wib(),
        "services": services,
        "host": host,
        "bot": bot,
        "tv": tv,
        **counts,
    }


def _read_tail_lines(path: Path, max_bytes: int) -> list[str]:
    """Read at most the last max_bytes from a text file, dropping a split first line."""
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


def _parse_ts_to_dt(value: Any, site_tz: timezone) -> tuple[datetime | None, str | None]:
    """Parse an epoch number or WIB/ISO timestamp string into (tz-aware dt, 'YYYY-MM-DD HH:MM:SS')."""
    if isinstance(value, bool) or value is None:
        return None, None
    if isinstance(value, (int, float)):
        num = float(value)
        if not math.isfinite(num):
            return None, None
        try:
            dt = datetime.fromtimestamp(num, tz=site_tz)
            return dt, dt.strftime("%Y-%m-%d %H:%M:%S")
        except (OverflowError, OSError, ValueError):
            return None, None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None, None
        try:
            dt = datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=site_tz)
            return dt, dt.strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            pass
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=site_tz)
            else:
                dt = dt.astimezone(site_tz)
            return dt, dt.strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None, None
    return None, None


def _read_json_dict(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _read_newest_event(
    db_path: Path,
    site_tz: timezone,
    now_dt: datetime,
) -> tuple[int | None, str | None, float | None]:
    """Read newest event (id, detected_at) strictly read-only."""
    if not db_path.is_file():
        return None, None, None
    try:
        with open_ro_db(db_path) as conn:
            row = conn.execute(
                "SELECT id, detected_at FROM events ORDER BY id DESC LIMIT 1"
            ).fetchone()
    except (sqlite3.Error, OSError):
        return None, None, None
    if row is None:
        return None, None, None
    event_id = int(row["id"])
    ev_dt, ev_str = _parse_ts_to_dt(row["detected_at"], site_tz)
    if ev_dt is None:
        return event_id, row["detected_at"] if isinstance(row["detected_at"], str) else None, None
    age_s = round(max(0.0, (now_dt - ev_dt).total_seconds()), 1)
    return event_id, ev_str, age_s


@router.get("/api/status/visit")
def visit_status(
    _user: str = Depends(require_auth),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Read-only live visit status combining motion tail, visit_group, bot status, and DB."""
    site_tz = timezone(timedelta(hours=settings.site_utc_offset_hours))
    now_dt = _now_site_dt(settings)
    stale_after_s = max(60, min(86400, int(settings.visit_stale_seconds)))

    lines = _read_tail_lines(settings.motion_events_path, MOTION_EVENTS_TAIL_BYTES)
    latest_start: tuple[int, dict[str, Any]] | None = None
    latest_end_idx = -1
    last_person_by_visit: dict[str, tuple[datetime, str]] = {}

    for idx, raw_line in enumerate(lines):
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        ev_type = obj.get("type")
        ts_dt, ts_str = _parse_ts_to_dt(obj.get("ts"), site_tz)
        if ev_type == "visit_start":
            latest_start = (
                idx,
                {
                    "visit": obj.get("visit"),
                    "group": obj.get("group") if isinstance(obj.get("group"), str) else None,
                    "ts_dt": ts_dt,
                    "ts_str": ts_str,
                },
            )
        elif ev_type == "visit_end":
            latest_end_idx = idx
        elif ev_type == "person" and obj.get("visit") is not None and ts_dt is not None and ts_str:
            key = str(obj.get("visit"))
            prev = last_person_by_visit.get(key)
            if prev is None or ts_dt >= prev[0]:
                last_person_by_visit[key] = (ts_dt, ts_str)

    active = False
    active_visit: Any = None
    visit_started_at: str | None = None
    last_person_at: str | None = None
    last_person_age_s: float | None = None
    group: str | None = None
    name: str | None = None

    if latest_start is not None and latest_start[0] > latest_end_idx:
        start_info = latest_start[1]
        vid = start_info["visit"]
        vid_key = str(vid) if vid is not None else ""
        person_entry = last_person_by_visit.get(vid_key)
        if person_entry is not None:
            latest_dt, latest_str = person_entry
        else:
            latest_dt, latest_str = start_info["ts_dt"], start_info["ts_str"]

        if latest_dt is not None:
            age_s = (now_dt - latest_dt).total_seconds()
            if age_s <= VISIT_ACTIVE_WINDOW_S:
                active = True
                active_visit = vid
                visit_started_at = start_info["ts_str"]
                last_person_at = latest_str
                last_person_age_s = round(max(0.0, age_s), 1)
                group = start_info["group"]

                vg = _read_json_dict(settings.state_dir / "visit_group.json")
                if vg is not None and vid is not None and str(vg.get("visit")) == vid_key:
                    vg_group = vg.get("group")
                    vg_name = vg.get("name")
                    if isinstance(vg_group, str):
                        group = vg_group
                    if isinstance(vg_name, str) or vg_name is None:
                        name = vg_name

    bot_status = _read_json_dict(settings.bot_status_path)
    presence_active = bool(bot_status.get("presence")) if bot_status is not None else False

    last_event_id, last_event_at, last_event_age_s = _read_newest_event(
        settings.db_path, site_tz, now_dt
    )
    stuck_warning = bool(
        (active or presence_active)
        and (last_event_age_s is not None)
        and (last_event_age_s >= stale_after_s)
    )

    return {
        "active": active,
        "active_visit": active_visit,
        "visit_started_at": visit_started_at,
        "last_person_at": last_person_at,
        "last_person_age_s": last_person_age_s,
        "group": group,
        "name": name,
        "presence_active": presence_active,
        "last_event_id": last_event_id,
        "last_event_at": last_event_at,
        "last_event_age_s": last_event_age_s,
        "stale_after_s": stale_after_s,
        "stuck_warning": stuck_warning,
    }
