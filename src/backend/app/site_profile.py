"""Portable site profile loader for CCTV Dashboard (Phase 2D)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.config import Settings

DEFAULT_SITE_CONFIG_PATH = "/opt/cctv/.config/cctv/site.json"
VALID_LANGUAGES: frozenset[str] = frozenset({"en", "id"})


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _clean_str_map(section: Any, allowed_keys: tuple[str, ...]) -> dict[str, str]:
    if not isinstance(section, dict):
        return {}
    cleaned: dict[str, str] = {}
    for key in allowed_keys:
        val = section.get(key)
        if isinstance(val, str) and val.strip():
            cleaned[key] = val.strip()
    return cleaned


def load_site_profile(path: Path | str | None = None) -> dict[str, Any]:
    """Load and defensively validate site.json.

    Missing, unreadable, malformed, or wrong-typed files return ``{}`` so callers
    always fall back cleanly to built-in defaults.
    """
    if path is None:
        return {}
    config_path = Path(path)
    try:
        if not config_path.is_file():
            return {}
        raw_text = config_path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except (OSError, ValueError):
        return {}

    if not isinstance(data, dict):
        return {}

    profile: dict[str, Any] = {}

    site_raw = data.get("site")
    if isinstance(site_raw, dict):
        site_clean: dict[str, Any] = _clean_str_map(
            site_raw,
            ("name", "subtitle_en", "subtitle_id", "timezone"),
        )
        lang_raw = site_raw.get("language")
        if isinstance(lang_raw, str):
            lang_norm = lang_raw.strip().lower()
            if lang_norm in VALID_LANGUAGES:
                site_clean["language"] = lang_norm
        offset_raw = site_raw.get("utc_offset_hours")
        if _is_strict_int(offset_raw) and -12 <= int(offset_raw) <= 14:
            site_clean["utc_offset_hours"] = int(offset_raw)
        if site_clean:
            profile["site"] = site_clean

    urls_raw = data.get("urls")
    if isinstance(urls_raw, dict):
        urls_clean: dict[str, Any] = _clean_str_map(
            urls_raw,
            ("motion", "snapshot", "go2rtc", "pipup", "camera_onvif", "camera_host"),
        )
        port_raw = urls_raw.get("camera_rtsp_port")
        if _is_strict_int(port_raw) and 1 <= int(port_raw) <= 65535:
            urls_clean["camera_rtsp_port"] = int(port_raw)
        if urls_clean:
            profile["urls"] = urls_clean

    paths_raw = data.get("paths")
    if isinstance(paths_raw, dict):
        paths_clean = _clean_str_map(
            paths_raw,
            ("config_dir", "bot_base", "motion_base"),
        )
        if paths_clean:
            profile["paths"] = paths_clean

    telegram_raw = data.get("telegram")
    if isinstance(telegram_raw, dict):
        chat_id_raw = telegram_raw.get("chat_id")
        if _is_strict_int(chat_id_raw):
            profile["telegram"] = {"chat_id": int(chat_id_raw)}

    return profile


def build_public_site_info(settings: Settings) -> dict[str, str]:
    """Return ONLY public branding fields safe for unauthenticated GET /api/site."""
    lang = settings.site_language if settings.site_language in VALID_LANGUAGES else "en"
    return {
        "name": settings.site_name,
        "subtitle_en": settings.site_subtitle_en,
        "subtitle_id": settings.site_subtitle_id,
        "language": lang,
    }
