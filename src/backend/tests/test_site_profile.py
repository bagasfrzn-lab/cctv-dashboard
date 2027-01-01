"""Tests for Phase 2D site profile loader, precedence, and public GET /api/site."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.config import load_settings
from app.main import create_app
from app.site_profile import load_site_profile


def test_missing_site_profile_uses_exact_builtin_defaults(tmp_path: Path) -> None:
    missing = tmp_path / "does-not-exist.json"
    assert load_site_profile(missing) == {}

    settings = load_settings({"CCTV_SITE_CONFIG": str(missing)})
    assert settings.site_name == "CCTV Dashboard"
    assert settings.site_subtitle_en == "Garage · Local"
    assert settings.site_subtitle_id == "Garasi · Lokal"
    assert settings.site_language == "en"
    assert settings.site_timezone == "Asia/Jakarta"
    assert settings.site_utc_offset_hours == 7
    assert settings.db_path == Path("/opt/cctv/cctv-bot/data/gallery.sqlite")
    assert settings.captures_dir == Path("/opt/cctv/cctv-bot/data/captures")
    assert settings.bot_logs_dir == Path("/opt/cctv/cctv-bot/logs")
    assert settings.motion_logs_dir == Path("/opt/cctv/cctv-motion/logs")
    assert settings.motion_events_path == Path("/opt/cctv/cctv-motion/logs/events.jsonl")
    assert settings.state_dir == Path("/opt/cctv/cctv-motion/state")
    assert settings.live_boxes_path == Path("/opt/cctv/cctv-motion/state/live_boxes.json")
    assert settings.camera_guard_file == Path("/opt/cctv/cctv-motion/state/camera_guard.json")
    assert settings.motion_url == "http://192.0.2.13:8099"
    assert settings.snapshot_url == "http://192.0.2.13:8099/poster.jpg"
    assert settings.go2rtc_url == "http://192.0.2.13:1984"
    assert settings.pipup_url == "http://192.0.2.31:7979"
    assert settings.camera_onvif_url == "http://192.0.2.41:8000/onvif/"
    assert settings.settings_file == Path("/opt/cctv/.config/cctv/settings.json")
    assert settings.settings_backup_dir == Path("/opt/cctv/.config/cctv/settings.backups")
    assert settings.settings_audit_file == Path("/opt/cctv/.config/cctv/settings_audit.jsonl")
    assert settings.camera_state_file == Path("/opt/cctv/.config/cctv/camera.json")
    assert settings.camera_roi_file == Path("/opt/cctv/.config/cctv/roi.json")
    assert settings.camera_audit_file == Path("/opt/cctv/.config/cctv/camera_audit.jsonl")
    assert settings.dashboard_audit_file == Path("/opt/cctv/.config/cctv/dashboard_audit.jsonl")
    assert settings.popup_config_file == Path("/opt/cctv/.config/cctv/popup.json")
    assert settings.popup_audit_file == Path("/opt/cctv/.config/cctv/popup_audit.jsonl")
    assert settings.popup_backup_dir == Path("/opt/cctv/.config/cctv/popup.backups")
    assert settings.addons_enabled == ("popup_tv",)
    assert settings.allow_addon_writes is False


def test_malformed_and_wrong_type_site_profile_falls_back(tmp_path: Path) -> None:
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    assert load_site_profile(bad_json) == {}

    non_dict = tmp_path / "list.json"
    non_dict.write_text('["a", "b"]', encoding="utf-8")
    assert load_site_profile(non_dict) == {}

    wrong_types = tmp_path / "wrong.json"
    wrong_types.write_text(
        json.dumps(
            {
                "site": {
                    "name": 123,
                    "language": "jp",
                    "utc_offset_hours": True,
                },
                "urls": {"pipup": ["not-a-url"], "camera_rtsp_port": 99999},
                "paths": "not-a-dict",
                "telegram": {"chat_id": "nope"},
            }
        ),
        encoding="utf-8",
    )
    assert load_site_profile(wrong_types) == {}

    settings = load_settings({"CCTV_SITE_CONFIG": str(wrong_types)})
    assert settings.site_name == "CCTV Dashboard"
    assert settings.site_language == "en"
    assert settings.site_utc_offset_hours == 7
    assert settings.pipup_url == "http://192.0.2.31:7979"


def test_site_profile_changes_derived_paths_urls_and_branding(tmp_path: Path) -> None:
    site_file = tmp_path / "site.json"
    site_file.write_text(
        json.dumps(
            {
                "version": 1,
                "site": {
                    "name": "Parents Home",
                    "subtitle_en": "Front Yard · Local",
                    "subtitle_id": "Halaman Depan · Lokal",
                    "timezone": "Asia/Makassar",
                    "utc_offset_hours": 8,
                    "language": "id",
                },
                "urls": {
                    "motion": "http://10.20.30.13:8100/",
                    "go2rtc": "http://10.20.30.13:1994/",
                    "pipup": "http://10.20.30.31:8080/",
                    "camera_onvif": "http://10.20.30.41:8000/onvif",
                },
                "telegram": {"chat_id": 999999999},
                "paths": {
                    "config_dir": "/opt/site2/config",
                    "bot_base": "/opt/site2/bot",
                    "motion_base": "/opt/site2/motion",
                },
            }
        ),
        encoding="utf-8",
    )

    settings = load_settings({"CCTV_SITE_CONFIG": str(site_file)})
    assert settings.site_name == "Parents Home"
    assert settings.site_subtitle_en == "Front Yard · Local"
    assert settings.site_subtitle_id == "Halaman Depan · Lokal"
    assert settings.site_language == "id"
    assert settings.site_timezone == "Asia/Makassar"
    assert settings.site_utc_offset_hours == 8
    assert settings.motion_url == "http://10.20.30.13:8100"
    assert settings.snapshot_url == "http://10.20.30.13:8100/poster.jpg"
    assert settings.go2rtc_url == "http://10.20.30.13:1994"
    assert settings.pipup_url == "http://10.20.30.31:8080"
    assert settings.camera_onvif_url == "http://10.20.30.41:8000/onvif/"
    assert settings.db_path == Path("/opt/site2/bot/data/gallery.sqlite")
    assert settings.captures_dir == Path("/opt/site2/bot/data/captures")
    assert settings.bot_logs_dir == Path("/opt/site2/bot/logs")
    assert settings.motion_logs_dir == Path("/opt/site2/motion/logs")
    assert settings.motion_events_path == Path("/opt/site2/motion/logs/events.jsonl")
    assert settings.state_dir == Path("/opt/site2/motion/state")
    assert settings.live_boxes_path == Path("/opt/site2/motion/state/live_boxes.json")
    assert settings.camera_guard_file == Path("/opt/site2/motion/state/camera_guard.json")
    assert settings.settings_file == Path("/opt/site2/config/settings.json")
    assert settings.camera_state_file == Path("/opt/site2/config/camera.json")
    assert settings.camera_roi_file == Path("/opt/site2/config/roi.json")
    assert settings.camera_audit_file == Path("/opt/site2/config/camera_audit.jsonl")
    assert settings.dashboard_audit_file == Path("/opt/site2/config/dashboard_audit.jsonl")
    assert settings.popup_config_file == Path("/opt/site2/config/popup.json")
    assert settings.popup_audit_file == Path("/opt/site2/config/popup_audit.jsonl")
    assert settings.popup_backup_dir == Path("/opt/site2/config/popup.backups")


def test_env_vars_override_site_profile(tmp_path: Path) -> None:
    site_file = tmp_path / "site.json"
    site_file.write_text(
        json.dumps(
            {
                "site": {"name": "Site From File", "language": "id"},
                "urls": {
                    "motion": "http://10.20.30.13:8100",
                    "snapshot": "http://10.20.30.13:8100/custom.jpg",
                    "pipup": "http://10.20.30.31:8080",
                    "camera_onvif": "http://10.20.30.41:8000/onvif/",
                },
                "paths": {
                    "config_dir": "/opt/site2/config",
                    "bot_base": "/opt/site2/bot",
                    "motion_base": "/opt/site2/motion",
                },
            }
        ),
        encoding="utf-8",
    )

    settings = load_settings(
        {
            "CCTV_SITE_CONFIG": str(site_file),
            "CCTV_DASH_DB": "/override/gallery.sqlite",
            "CCTV_DASH_PIPUP_URL": "http://127.0.0.1:7777/",
            "CCTV_DASH_SNAPSHOT_URL": "http://127.0.0.1:8888/snap.jpg",
            "CCTV_DASH_POPUP_CONFIG_FILE": "/override/popup.json",
            "CCTV_DASH_SITE_NAME": "Env Override Home",
            "CCTV_DASH_SITE_LANGUAGE": "en",
        }
    )
    assert settings.db_path == Path("/override/gallery.sqlite")
    assert settings.pipup_url == "http://127.0.0.1:7777"
    assert settings.snapshot_url == "http://127.0.0.1:8888/snap.jpg"
    assert settings.motion_url == "http://10.20.30.13:8100"
    assert settings.popup_config_file == Path("/override/popup.json")
    assert settings.site_name == "Env Override Home"
    assert settings.site_language == "en"


def test_get_api_site_is_public_and_exposes_only_branding_keys(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    site_file = tmp_path / "site.json"
    site_file.write_text(
        json.dumps(
            {
                "version": 1,
                "site": {
                    "name": "Demo Homelab",
                    "subtitle_en": "Driveway · Local",
                    "subtitle_id": "Halaman · Lokal",
                    "timezone": "Asia/Jakarta",
                    "utc_offset_hours": 7,
                    "language": "id",
                },
                "urls": {
                    "motion": "http://192.0.2.99:8099",
                    "pipup": "http://192.0.2.98:7979",
                    "camera_onvif": "http://192.0.2.97:8000/onvif/",
                },
                "telegram": {"chat_id": 123456789},
                "paths": {
                    "config_dir": "/secret/config",
                    "bot_base": "/secret/bot",
                    "motion_base": "/secret/motion",
                },
            }
        ),
        encoding="utf-8",
    )
    env = dict(fixture_env["env"])
    env["CCTV_SITE_CONFIG"] = str(site_file)
    app = create_app(load_settings(env))
    tc = TestClient(app)

    resp = tc.get("/api/site")
    assert resp.status_code == 200
    data = resp.json()
    assert set(data.keys()) == {"name", "subtitle_en", "subtitle_id", "language"}
    assert data == {
        "name": "Demo Homelab",
        "subtitle_en": "Driveway · Local",
        "subtitle_id": "Halaman · Lokal",
        "language": "id",
    }
    raw_text = resp.text
    assert "123456789" not in raw_text
    assert "10.10.10." not in raw_text
    assert "/secret/" not in raw_text
