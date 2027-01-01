"""Tests for sync_active_visit_group (live TV popup group update on enroll)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from app.config import load_settings
from app.db import WIB
from app.gallery_ops import sync_active_visit_group


def _settings_with_tmp(fixture_env: dict[str, Any], tmp_path: Path):
    events = tmp_path / "motion_events.jsonl"
    state_dir = tmp_path / "state"
    env = dict(fixture_env["env"])
    env["CCTV_DASH_MOTION_EVENTS"] = str(events)
    env["CCTV_DASH_STATE"] = str(state_dir)
    return load_settings(env), events, state_dir


def test_sync_updates_visit_group_for_fresh_person_line(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    settings, events, state_dir = _settings_with_tmp(fixture_env, tmp_path)
    now_s = datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")
    events.write_text(
        json.dumps({"ts": now_s, "type": "person", "visit": 123456, "group": "tidak_dikenal"})
        + "\n",
        encoding="utf-8",
    )
    assert sync_active_visit_group(settings, 123456, "Ken", "teman") is True
    target = state_dir / "visit_group.json"
    assert target.is_file()
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["visit"] == 123456
    assert data["group"] == "teman"
    assert data["name"] == "Ken"
    assert data["src"] == "match"
    assert data["fallback"] is False


def test_sync_ignores_stale_or_mismatched_visit(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    settings, events, state_dir = _settings_with_tmp(fixture_env, tmp_path)
    old_s = (datetime.now(WIB) - timedelta(seconds=120)).strftime("%Y-%m-%d %H:%M:%S")
    events.write_text(
        json.dumps({"ts": old_s, "type": "person", "visit": 111}) + "\n",
        encoding="utf-8",
    )
    assert sync_active_visit_group(settings, 111, "Old", "teman") is False
    assert not (state_dir / "visit_group.json").exists()

    now_s = datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")
    events.write_text(
        json.dumps({"ts": now_s, "type": "person", "visit": 222}) + "\n",
        encoding="utf-8",
    )
    assert sync_active_visit_group(settings, 333, "Other", "teman") is False
    assert not (state_dir / "visit_group.json").exists()

    # missing visit / missing file are safe no-ops
    assert sync_active_visit_group(settings, None, "X", "teman") is False
    events.unlink()
    assert sync_active_visit_group(settings, 222, "X", "teman") is False
