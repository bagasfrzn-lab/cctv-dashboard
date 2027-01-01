"""Environment-driven configuration for the CCTV Dashboard backend."""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from fastapi import Request

from app.site_profile import DEFAULT_SITE_CONFIG_PATH, VALID_LANGUAGES, load_site_profile

DEFAULT_FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"
DEFAULT_SITE_NAME = "CCTV Dashboard"
DEFAULT_SITE_SUBTITLE_EN = "Garage · Local"
DEFAULT_SITE_SUBTITLE_ID = "Garasi · Lokal"
DEFAULT_SITE_LANGUAGE = "en"
DEFAULT_SITE_TIMEZONE = "Asia/Jakarta"
DEFAULT_SITE_UTC_OFFSET_HOURS = 7
DEFAULT_ADDONS: tuple[str, ...] = ("popup_tv",)


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: str | None, default: int) -> int:
    if value is None or not value.strip():
        return default
    try:
        return int(value.strip())
    except ValueError:
        return default


def _parse_float(
    value: str | None,
    default: float,
    min_val: float,
    max_val: float,
) -> float:
    if value is None or not value.strip():
        return default
    try:
        parsed = float(value.strip())
    except ValueError:
        return default
    if not math.isfinite(parsed):
        return default
    return max(min_val, min(max_val, parsed))


def _parse_addons(value: str | None) -> tuple[str, ...]:
    if value is None:
        return DEFAULT_ADDONS
    items: list[str] = []
    for raw in value.split(","):
        addon_id = raw.strip()
        if addon_id and addon_id not in items:
            items.append(addon_id)
    return tuple(items)


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse simple KEY=VALUE lines from an env file, ignoring comments and blanks."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    try:
        content = path.read_text(encoding="utf-8")
    except OSError:
        return values

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
            val = val[1:-1]
        if key:
            values[key] = val
    return values


@dataclass(frozen=True)
class Settings:
    """Runtime settings for the CCTV Dashboard."""

    site_config_file: Path = Path(DEFAULT_SITE_CONFIG_PATH)
    site_name: str = DEFAULT_SITE_NAME
    site_subtitle_en: str = DEFAULT_SITE_SUBTITLE_EN
    site_subtitle_id: str = DEFAULT_SITE_SUBTITLE_ID
    site_language: str = DEFAULT_SITE_LANGUAGE
    site_timezone: str = DEFAULT_SITE_TIMEZONE
    site_utc_offset_hours: int = DEFAULT_SITE_UTC_OFFSET_HOURS
    db_path: Path = Path("/opt/cctv/cctv-bot/data/gallery.sqlite")
    captures_dir: Path = Path("/opt/cctv/cctv-bot/data/captures")
    bot_logs_dir: Path = Path("/opt/cctv/cctv-bot/logs")
    bot_status_path: Path = Path("/opt/cctv/cctv-bot/logs/status.json")
    motion_logs_dir: Path = Path("/opt/cctv/cctv-motion/logs")
    motion_events_path: Path = Path("/opt/cctv/cctv-motion/logs/events.jsonl")
    state_dir: Path = Path("/opt/cctv/cctv-motion/state")
    pipup_url: str = "http://192.0.2.31:7979"
    go2rtc_url: str = "http://192.0.2.13:1984"
    snapshot_url: str = "http://192.0.2.13:8099/poster.jpg"
    motion_url: str = "http://192.0.2.13:8099"
    live_boxes_path: Path = Path("/opt/cctv/cctv-motion/state/live_boxes.json")
    settings_file: Path = Path("/opt/cctv/.config/cctv/settings.json")
    settings_backup_dir: Path = Path("/opt/cctv/.config/cctv/settings.backups")
    settings_audit_file: Path = Path("/opt/cctv/.config/cctv/settings_audit.jsonl")
    allow_writes: bool = False
    allow_people_writes: bool = False
    dashboard_audit_file: Path = Path(
        "/opt/cctv/.config/cctv/dashboard_audit.jsonl"
    )
    allow_camera_control: bool = False
    camera_env_file: Path = Path("/opt/cctv/.config/cctv-dash/camera.env")
    camera_onvif_url: str = "http://192.0.2.41:8000/onvif/"
    camera_user: str = ""
    camera_password: str = ""
    camera_guard_file: Path = Path("/opt/cctv/cctv-motion/state/camera_guard.json")
    camera_state_file: Path = Path("/opt/cctv/.config/cctv/camera.json")
    camera_roi_file: Path = Path("/opt/cctv/.config/cctv/roi.json")
    camera_audit_file: Path = Path("/opt/cctv/.config/cctv/camera_audit.jsonl")
    camera_return_seconds: int = 25
    camera_home_preset: str = "Home"
    addons_enabled: tuple[str, ...] = DEFAULT_ADDONS
    allow_addon_writes: bool = False
    popup_config_file: Path = Path("/opt/cctv/.config/cctv/popup.json")
    popup_audit_file: Path = Path("/opt/cctv/.config/cctv/popup_audit.jsonl")
    popup_backup_dir: Path = Path("/opt/cctv/.config/cctv/popup.backups")
    visit_stale_seconds: int = 600
    stranger_min_px: float = 60.0
    stranger_min_frontal: float = 0.50
    stranger_min_sharp: float = 0.50
    stranger_min_conf: float = 0.65
    host: str = "0.0.0.0"
    port: int = 8787
    auth_file: Path = Path("/opt/cctv/.config/cctv-dash/auth.env")
    cookie_secure: bool = False
    frontend_dir: Path = DEFAULT_FRONTEND_DIR
    password_hash: str = ""
    session_secret: str = ""
    session_cookie_name: str = "cctv_session"
    session_ttl_seconds: int = 86400 * 7
    login_rate_limit: int = 5
    login_rate_window_seconds: int = 60


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Load Settings with precedence: env var > site.json > built-in defaults."""
    source = os.environ if env is None else env

    site_config_file = Path(source.get("CCTV_SITE_CONFIG", DEFAULT_SITE_CONFIG_PATH))
    profile = load_site_profile(site_config_file)
    site_sec = profile.get("site", {})
    urls_sec = profile.get("urls", {})
    paths_sec = profile.get("paths", {})

    bot_base = Path(paths_sec.get("bot_base", "/opt/cctv/cctv-bot"))
    motion_base = Path(paths_sec.get("motion_base", "/opt/cctv/cctv-motion"))
    config_dir = Path(paths_sec.get("config_dir", "/opt/cctv/.config/cctv"))

    motion_url_default = str(urls_sec.get("motion", "http://192.0.2.13:8099")).rstrip("/")
    snapshot_url_default = str(urls_sec.get("snapshot") or f"{motion_url_default}/poster.jpg")
    go2rtc_url_default = str(urls_sec.get("go2rtc", "http://192.0.2.13:1984")).rstrip("/")
    pipup_url_default = str(urls_sec.get("pipup", "http://192.0.2.31:7979")).rstrip("/")
    camera_onvif_default = (
        str(urls_sec.get("camera_onvif", "http://192.0.2.41:8000/onvif/")).rstrip("/") + "/"
    )

    site_name = source.get("CCTV_DASH_SITE_NAME") or str(
        site_sec.get("name", DEFAULT_SITE_NAME)
    )
    site_subtitle_en = source.get("CCTV_DASH_SITE_SUBTITLE_EN") or str(
        site_sec.get("subtitle_en", DEFAULT_SITE_SUBTITLE_EN)
    )
    site_subtitle_id = source.get("CCTV_DASH_SITE_SUBTITLE_ID") or str(
        site_sec.get("subtitle_id", DEFAULT_SITE_SUBTITLE_ID)
    )
    raw_lang = source.get("CCTV_DASH_SITE_LANGUAGE") or str(
        site_sec.get("language", DEFAULT_SITE_LANGUAGE)
    )
    site_language = (
        raw_lang.strip().lower()
        if raw_lang.strip().lower() in VALID_LANGUAGES
        else DEFAULT_SITE_LANGUAGE
    )
    site_timezone = source.get("CCTV_DASH_SITE_TIMEZONE") or str(
        site_sec.get("timezone", DEFAULT_SITE_TIMEZONE)
    )
    site_utc_offset_default = site_sec.get("utc_offset_hours", DEFAULT_SITE_UTC_OFFSET_HOURS)
    site_utc_offset_hours = _parse_int(
        source.get("CCTV_DASH_SITE_UTC_OFFSET_HOURS"), int(site_utc_offset_default)
    )

    auth_file = Path(source.get("CCTV_DASH_AUTH_FILE", "/opt/cctv/.config/cctv-dash/auth.env"))
    auth_values = parse_env_file(auth_file)

    password_hash = source.get("CCTV_DASH_PASSWORD_HASH")
    if password_hash is None:
        password_hash = auth_values.get("CCTV_DASH_PASSWORD_HASH", "")

    session_secret = source.get("CCTV_DASH_SESSION_SECRET")
    if session_secret is None:
        session_secret = auth_values.get("CCTV_DASH_SESSION_SECRET", "")

    camera_env_file = Path(
        source.get("CCTV_DASH_CAMERA_ENV_FILE", "/opt/cctv/.config/cctv-dash/camera.env")
    )
    camera_env_values = parse_env_file(camera_env_file)

    camera_user = source.get("CCTV_DASH_CAMERA_USER")
    if camera_user is None:
        camera_user = camera_env_values.get("CCTV_DASH_CAMERA_USER", "")

    camera_password = source.get("CCTV_DASH_CAMERA_PASSWORD")
    if camera_password is None:
        camera_password = camera_env_values.get("CCTV_DASH_CAMERA_PASSWORD", "")

    camera_onvif_url = (
        source.get("CCTV_DASH_CAMERA_ONVIF_URL", camera_onvif_default).rstrip("/") + "/"
    )
    camera_return_seconds = max(1, _parse_int(source.get("CCTV_DASH_CAMERA_RETURN_SECONDS"), 25))
    visit_stale_seconds = max(
        60, min(86400, _parse_int(source.get("CCTV_DASH_VISIT_STALE_SECONDS"), 600))
    )
    stranger_min_px = _parse_float(
        source.get("CCTV_DASH_STRANGER_MIN_PX"), 60.0, 1.0, 1000.0
    )
    stranger_min_frontal = _parse_float(
        source.get("CCTV_DASH_STRANGER_MIN_FRONTAL"), 0.50, 0.0, 1.0
    )
    stranger_min_sharp = _parse_float(
        source.get("CCTV_DASH_STRANGER_MIN_SHARP"), 0.50, 0.0, 1.0
    )
    stranger_min_conf = _parse_float(
        source.get("CCTV_DASH_STRANGER_MIN_CONF"), 0.65, 0.0, 1.0
    )
    bot_logs_dir = Path(source.get("CCTV_DASH_BOT_LOGS", str(bot_base / "logs")))
    bot_status_path = Path(
        source.get("CCTV_DASH_BOT_STATUS_FILE", str(bot_logs_dir / "status.json"))
    )

    frontend_raw = source.get("CCTV_DASH_FRONTEND_DIR")
    frontend_dir = Path(frontend_raw) if frontend_raw else DEFAULT_FRONTEND_DIR

    return Settings(
        site_config_file=site_config_file,
        site_name=site_name,
        site_subtitle_en=site_subtitle_en,
        site_subtitle_id=site_subtitle_id,
        site_language=site_language,
        site_timezone=site_timezone,
        site_utc_offset_hours=site_utc_offset_hours,
        db_path=Path(source.get("CCTV_DASH_DB", str(bot_base / "data" / "gallery.sqlite"))),
        captures_dir=Path(
            source.get("CCTV_DASH_CAPTURES", str(bot_base / "data" / "captures"))
        ),
        bot_logs_dir=bot_logs_dir,
        bot_status_path=bot_status_path,
        motion_logs_dir=Path(
            source.get("CCTV_DASH_MOTION_LOGS", str(motion_base / "logs"))
        ),
        motion_events_path=Path(
            source.get("CCTV_DASH_MOTION_EVENTS", str(motion_base / "logs" / "events.jsonl"))
        ),
        state_dir=Path(source.get("CCTV_DASH_STATE", str(motion_base / "state"))),
        pipup_url=source.get("CCTV_DASH_PIPUP_URL", pipup_url_default).rstrip("/"),
        go2rtc_url=source.get("CCTV_DASH_GO2RTC_URL", go2rtc_url_default).rstrip("/"),
        snapshot_url=source.get("CCTV_DASH_SNAPSHOT_URL", snapshot_url_default),
        motion_url=source.get("CCTV_DASH_MOTION_URL", motion_url_default).rstrip("/"),
        live_boxes_path=Path(
            source.get(
                "CCTV_DASH_LIVE_BOXES",
                str(motion_base / "state" / "live_boxes.json"),
            )
        ),
        settings_file=Path(
            source.get(
                "CCTV_DASH_SETTINGS_FILE",
                str(config_dir / "settings.json"),
            )
        ),
        settings_backup_dir=Path(
            source.get(
                "CCTV_DASH_SETTINGS_BACKUP_DIR",
                str(config_dir / "settings.backups"),
            )
        ),
        settings_audit_file=Path(
            source.get(
                "CCTV_DASH_SETTINGS_AUDIT_FILE",
                str(config_dir / "settings_audit.jsonl"),
            )
        ),
        allow_writes=_parse_bool(source.get("CCTV_DASH_ALLOW_WRITES"), default=False),
        allow_people_writes=_parse_bool(
            source.get("CCTV_DASH_ALLOW_PEOPLE_WRITES"), default=False
        ),
        dashboard_audit_file=Path(
            source.get(
                "CCTV_DASH_DASHBOARD_AUDIT_FILE",
                str(config_dir / "dashboard_audit.jsonl"),
            )
        ),
        allow_camera_control=_parse_bool(
            source.get("CCTV_DASH_ALLOW_CAMERA_CONTROL"), default=False
        ),
        camera_env_file=camera_env_file,
        camera_onvif_url=camera_onvif_url,
        camera_user=camera_user,
        camera_password=camera_password,
        camera_guard_file=Path(
            source.get(
                "CCTV_DASH_CAMERA_GUARD_FILE",
                str(motion_base / "state" / "camera_guard.json"),
            )
        ),
        camera_state_file=Path(
            source.get(
                "CCTV_DASH_CAMERA_STATE_FILE",
                str(config_dir / "camera.json"),
            )
        ),
        camera_roi_file=Path(
            source.get(
                "CCTV_DASH_ROI_FILE",
                str(config_dir / "roi.json"),
            )
        ),
        camera_audit_file=Path(
            source.get(
                "CCTV_DASH_CAMERA_AUDIT_FILE",
                str(config_dir / "camera_audit.jsonl"),
            )
        ),
        camera_return_seconds=camera_return_seconds,
        camera_home_preset=source.get("CCTV_DASH_CAMERA_HOME_PRESET", "Home"),
        addons_enabled=_parse_addons(source.get("CCTV_DASH_ADDONS")),
        allow_addon_writes=_parse_bool(
            source.get("CCTV_DASH_ALLOW_ADDON_WRITES"), default=False
        ),
        popup_config_file=Path(
            source.get(
                "CCTV_DASH_POPUP_CONFIG_FILE",
                str(config_dir / "popup.json"),
            )
        ),
        popup_audit_file=Path(
            source.get(
                "CCTV_DASH_POPUP_AUDIT_FILE",
                str(config_dir / "popup_audit.jsonl"),
            )
        ),
        popup_backup_dir=Path(
            source.get(
                "CCTV_DASH_POPUP_BACKUP_DIR",
                str(config_dir / "popup.backups"),
            )
        ),
        visit_stale_seconds=visit_stale_seconds,
        stranger_min_px=stranger_min_px,
        stranger_min_frontal=stranger_min_frontal,
        stranger_min_sharp=stranger_min_sharp,
        stranger_min_conf=stranger_min_conf,
        host=source.get("CCTV_DASH_HOST", "0.0.0.0"),
        port=_parse_int(source.get("CCTV_DASH_PORT"), 8787),
        auth_file=auth_file,
        cookie_secure=_parse_bool(source.get("CCTV_DASH_COOKIE_SECURE"), default=False),
        frontend_dir=frontend_dir,
        password_hash=password_hash,
        session_secret=session_secret,
    )


def get_settings(request: Request) -> Settings:
    """FastAPI helper returning the active app's Settings instance."""
    return request.app.state.settings
