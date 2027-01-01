"""Offline regression tests for the 2027-01-01 pipeline baseline fixes.

Covers:
- Presence of canonical pipeline Python modules and valid Python syntax
- bot.py post-cap presence constants, _emb_cos, sticky publish_visit_group,
  on-disk match adoption, and forget_visit_group reset
- motion.py MAX_VISIT_SECONDS and VisitTracker max_age split behavior
"""

from __future__ import annotations

import json
import py_compile
from pathlib import Path

import numpy as np

PIPELINE_DIR = Path(__file__).resolve().parent.parent
EXPECTED_MODULES = (
    "bot.py",
    "face.py",
    "motion.py",
    "onvif_bitrate_guard.py",
    "settings_loader.py",
    "site_profile.py",
)


def test_expected_pipeline_modules_exist_and_compile() -> None:
    for name in EXPECTED_MODULES:
        path = PIPELINE_DIR / name
        assert path.is_file(), f"Missing canonical module: {path}"
        py_compile.compile(str(path), doraise=True)


def test_bot_post_cap_and_sticky_symbols_exist(bot_mod) -> None:
    assert bot_mod.PRESENCE_MAX_EVENTS == 16
    assert bot_mod.PRESENCE_POST_CAP_MAX > 0
    assert bot_mod.PRESENCE_CAP_WINDOW > 0
    assert 0.0 < bot_mod.PRESENCE_DISTINCT_SIM < 1.0
    assert bot_mod.PRESENCE_CAP_SAME_WAIT > 0
    assert isinstance(bot_mod._GROUP_KNOWN, dict)
    assert callable(bot_mod._emb_cos)
    assert callable(bot_mod.forget_visit_group)
    assert callable(bot_mod.publish_visit_group)
    assert hasattr(bot_mod.Bot, "sync_group_on_enroll")


def test_emb_cos_identical_and_orthogonal(bot_mod) -> None:
    v1 = np.array([1.0, 0.0, 0.0], dtype=np.float32)
    v2 = np.array([0.0, 1.0, 0.0], dtype=np.float32)
    assert abs(bot_mod._emb_cos(v1, v1) - 1.0) < 1e-6
    assert abs(bot_mod._emb_cos(v1, v2) - 0.0) < 1e-6
    assert bot_mod._emb_cos(np.zeros(3, dtype=np.float32), v1) == 0.0


def test_publish_visit_group_sticky_and_forget(bot_mod, monkeypatch, tmp_path: Path) -> None:
    state_file = tmp_path / "visit_group.json"
    monkeypatch.setattr(bot_mod, "GROUP_STATE_FILE", str(state_file))
    bot_mod._GROUP_KNOWN.clear()

    visit_id = 1798742061
    # Known match is recorded and persisted.
    bot_mod.publish_visit_group(visit_id, "teman", name="Ken", src="match", fallback=False)
    data = json.loads(state_file.read_text(encoding="utf-8"))
    assert data["visit"] == visit_id
    assert data["group"] == "teman"
    assert data["name"] == "Ken"
    assert data["src"] == "match"
    assert data["fallback"] is False

    # Later suggest must NOT downgrade sticky match.
    bot_mod.publish_visit_group(visit_id, "tidak_dikenal", name=None, src="suggest", fallback=True)
    data = json.loads(state_file.read_text(encoding="utf-8"))
    assert data["group"] == "teman"
    assert data["name"] == "Ken"
    assert data["src"] == "match"
    assert data["fallback"] is False

    # Clearing in-memory cache should still adopt on-disk match record.
    bot_mod._GROUP_KNOWN.clear()
    bot_mod.publish_visit_group(visit_id, "tidak_dikenal", name=None, src="unknown", fallback=True)
    data = json.loads(state_file.read_text(encoding="utf-8"))
    assert data["group"] == "teman"
    assert data["name"] == "Ken"
    assert data["src"] == "match"
    assert data["fallback"] is False

    # forget_visit_group clears sticky state so a subsequent non-match write succeeds.
    bot_mod.forget_visit_group(visit_id)
    state_file.unlink()
    bot_mod.publish_visit_group(visit_id, "tidak_dikenal", name=None, src="suggest", fallback=True)
    data = json.loads(state_file.read_text(encoding="utf-8"))
    assert data["group"] == "tidak_dikenal"
    assert data["name"] is None
    assert data["src"] == "suggest"
    assert data["fallback"] is True


def test_motion_visit_tracker_splits_on_max_age(motion_mod, monkeypatch) -> None:
    assert motion_mod.MAX_VISIT_SECONDS == 1800

    logged: list[dict] = []
    monkeypatch.setattr(motion_mod, "log_event", lambda ev: logged.append(ev))
    monkeypatch.setattr(motion_mod, "notify_popup", lambda *a, **kw: 200)
    monkeypatch.setattr(motion_mod, "cancel_popup", lambda *a, **kw: None)

    tracker = motion_mod.VisitTracker()
    t0 = 1_800_000_000.0
    actions1, vid1 = tracker.on_detection(t0, "teman", can_show=False)
    assert "visit_start" in actions1
    assert vid1 == int(t0)

    # Keep the visit alive within STILL_TIMEOUT_UNKNOWN until just before max age.
    step = 100.0
    t = t0 + step
    while t < t0 + motion_mod.MAX_VISIT_SECONDS - 10:
        _, vid_mid = tracker.on_detection(t, "teman", can_show=False)
        assert vid_mid == vid1
        t += step

    t_mid = t0 + motion_mod.MAX_VISIT_SECONDS - 10
    _, vid_mid = tracker.on_detection(t_mid, "teman", can_show=False)
    assert vid_mid == vid1

    # At/after max age -> old visit closes with reason='max_age' and a new visit opens.
    t_after = t0 + motion_mod.MAX_VISIT_SECONDS + 5
    actions2, vid2 = tracker.on_detection(t_after, "teman", can_show=False)
    assert "visit_start" in actions2
    assert vid2 != vid1
    assert vid2 == int(t_after)

    end_events = [e for e in logged if e.get("type") == "visit_end"]
    assert len(end_events) == 1
    assert end_events[0]["visit"] == vid1
    assert end_events[0]["reason"] == "max_age"
