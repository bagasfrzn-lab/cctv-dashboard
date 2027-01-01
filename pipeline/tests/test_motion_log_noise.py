"""Offline tests for P3 motion log noise reduction.

Verifies:
- group_update is emitted only when the applied (group, name, src, fallback) tuple changes
- Changing any of group, name, src, or fallback logs a new group_update
- Closing a visit and starting a new visit resets group_update deduplication
- motion_no_person is emitted only on person -> no-person transition (and resets on person / visit end)
- Popup and visit timeout behavior remains unchanged
"""

from __future__ import annotations

import pytest


def _setup_motion_hooks(motion_mod, monkeypatch: pytest.MonkeyPatch, tmp_path):
    """Monkeypatch log_event, popup hooks, tv_state, and LOG_DIR to stay fully offline."""
    logged: list[dict] = []
    popups: list[tuple[str, int]] = []
    cancels: list[bool] = []

    monkeypatch.setattr(motion_mod, "LOG_DIR", str(tmp_path))
    monkeypatch.setattr(motion_mod, "log_event", lambda ev: logged.append(dict(ev)))
    monkeypatch.setattr(motion_mod, "tv_state", lambda: {"screenOn": True, "dreaming": False})
    monkeypatch.setattr(motion_mod, "notify_popup", lambda group, dur: (popups.append((group, dur)) or 200))
    monkeypatch.setattr(motion_mod, "cancel_popup", lambda: (cancels.append(True) or 200))
    return logged, popups, cancels


def test_group_update_dedup_identical_polls(motion_mod, monkeypatch, tmp_path) -> None:
    logged, _, _ = _setup_motion_hooks(motion_mod, monkeypatch, tmp_path)
    tracker = motion_mod.VisitTracker()
    t0 = 1_800_000_000.0
    tracker.on_detection(t0, "teman", can_show=True)

    # First bot decision applies and logs group_update once.
    acts1 = tracker.set_bot_group(t0 + 1, "pengawasan", "Sam", "match", False)
    assert acts1
    assert tracker.log_group_update("pengawasan", "Sam", "match", False, acts1) is True

    # Repeated identical polls via set_bot_group return no actions and log nothing.
    for dt in (2, 3, 4):
        acts = tracker.set_bot_group(t0 + dt, "pengawasan", "Sam", "match", False)
        assert acts == []
        assert tracker.log_group_update("pengawasan", "Sam", "match", False, acts) is False

    # Even when actions are non-empty (e.g., repeated alert poll when popup is inactive),
    # log_group_update must suppress duplicate rows for the identical tuple.
    assert tracker.log_group_update("pengawasan", "Sam", "match", False, ["alert_tv_off"]) is False

    group_logs = [e for e in logged if e["type"] == "group_update"]
    assert len(group_logs) == 1
    assert group_logs[0]["visit"] == int(t0)
    assert group_logs[0]["group"] == "pengawasan"
    assert group_logs[0]["name"] == "Sam"
    assert group_logs[0]["src"] == "match"


def test_group_update_logs_on_tuple_field_change(motion_mod, monkeypatch, tmp_path) -> None:
    logged, _, _ = _setup_motion_hooks(motion_mod, monkeypatch, tmp_path)
    tracker = motion_mod.VisitTracker()
    t0 = 1_800_000_100.0
    tracker.on_detection(t0, "teman", can_show=True)

    # Initial tuple
    assert tracker.log_group_update("teman", "Alex", "match", False, ["group:teman"]) is True
    # Same tuple with src=None normalizes to "match" -> deduplicated
    assert tracker.log_group_update("teman", "Alex", None, False, ["group:teman"], log_src=None) is False
    # Change group
    assert tracker.log_group_update("pengawasan", "Alex", "match", False, ["group:pengawasan"]) is True
    # Change name
    assert tracker.log_group_update("pengawasan", "Jordan", "match", False, ["group:pengawasan"]) is True
    # Change src
    assert tracker.log_group_update("pengawasan", "Jordan", "suggest", False, ["popup_alert:200"]) is True
    # Change fallback
    assert tracker.log_group_update("pengawasan", "Jordan", "suggest", True, ["popup_alert:200"]) is True
    # Repeat exact latest tuple -> suppressed
    assert tracker.log_group_update("pengawasan", "Jordan", "suggest", True, ["popup_alert:200"]) is False

    group_logs = [e for e in logged if e["type"] == "group_update"]
    assert len(group_logs) == 5
    assert [(e["group"], e["name"], e["src"]) for e in group_logs] == [
        ("teman", "Alex", "match"),
        ("pengawasan", "Alex", "match"),
        ("pengawasan", "Jordan", "match"),
        ("pengawasan", "Jordan", "suggest"),
        ("pengawasan", "Jordan", "suggest"),
    ]


def test_group_update_resets_on_new_visit(motion_mod, monkeypatch, tmp_path) -> None:
    logged, _, _ = _setup_motion_hooks(motion_mod, monkeypatch, tmp_path)
    tracker = motion_mod.VisitTracker()
    t0 = 1_800_000_200.0

    _, vid1 = tracker.on_detection(t0, "teman", can_show=True)
    acts1 = tracker.set_bot_group(t0 + 1, "keluarga", "Casey", "match", False)
    assert tracker.log_group_update("keluarga", "Casey", "match", False, acts1) is True
    assert tracker.log_group_update("keluarga", "Casey", "match", False, acts1) is False

    # Close visit 1 and start visit 2
    tracker.close_visit(t0 + 30, "still_timeout")
    _, vid2 = tracker.on_detection(t0 + 60, "teman", can_show=True)
    assert vid2 != vid1

    # Same group/name/src/fallback must log again for the new visit.
    acts2 = tracker.set_bot_group(t0 + 61, "keluarga", "Casey", "match", False)
    assert tracker.log_group_update("keluarga", "Casey", "match", False, acts2) is True

    group_logs = [e for e in logged if e["type"] == "group_update"]
    assert len(group_logs) == 2
    assert group_logs[0]["visit"] == vid1
    assert group_logs[1]["visit"] == vid2


def test_group_update_known_visit_unknown_alert_poll_no_spam(motion_mod, monkeypatch, tmp_path) -> None:
    logged, _, _ = _setup_motion_hooks(motion_mod, monkeypatch, tmp_path)
    tracker = motion_mod.VisitTracker()
    t0 = 1_800_000_300.0

    tracker.on_detection(t0, "teman", can_show=True)
    acts_known = tracker.set_bot_group(t0 + 1, "keluarga", "Casey", "match", False)
    assert tracker.log_group_update("keluarga", "Casey", "match", False, acts_known) is True

    # Unknown alert arrives while popup is not active (e.g. tv off): logs once for this tuple.
    monkeypatch.setattr(motion_mod, "tv_state", lambda: {"screenOn": False, "dreaming": False})
    for dt in (2, 3, 4):
        acts = tracker.set_bot_group(t0 + dt, "tidak_dikenal", None, "unknown", False)
        assert acts == ["alert_tv_off"]
        tracker.log_group_update("tidak_dikenal", None, "unknown", False, acts)

    group_logs = [e for e in logged if e["type"] == "group_update"]
    assert len(group_logs) == 2
    assert group_logs[0]["group"] == "keluarga"
    assert group_logs[1]["group"] == "tidak_dikenal"


def test_motion_no_person_logs_only_on_transition(motion_mod, monkeypatch, tmp_path) -> None:
    logged, _, _ = _setup_motion_hooks(motion_mod, monkeypatch, tmp_path)
    logger = motion_mod.MotionNoPersonLogger()

    # First no-person poll emits once; consecutive polls do not emit.
    assert logger.on_no_person(0.01234, 0.1111, 0) is True
    assert logger.on_no_person(0.01567, 0.2222, 0) is False
    assert logger.on_no_person(0.02000, 0.3333, 1) is False

    # Person detected resets transition state.
    logger.on_person()
    assert logger.on_no_person(0.01890, 0.1234, 0) is True
    assert logger.on_no_person(0.01900, 0.1234, 0) is False

    # Visit end resets transition state.
    logger.on_visit_end()
    assert logger.on_no_person(0.01000, 0.0500, 0) is True
    assert logger.on_no_person(0.01000, 0.0500, 0) is False

    no_person_logs = [e for e in logged if e["type"] == "motion_no_person"]
    assert len(no_person_logs) == 3
    assert no_person_logs[0] == {"type": "motion_no_person", "ratio": 0.0123, "yolo_s": 0.111, "n_persons": 0}
    assert no_person_logs[1] == {"type": "motion_no_person", "ratio": 0.0189, "yolo_s": 0.123, "n_persons": 0}
    assert no_person_logs[2] == {"type": "motion_no_person", "ratio": 0.01, "yolo_s": 0.05, "n_persons": 0}


def test_visit_popup_and_timeout_behavior_unchanged(motion_mod, monkeypatch, tmp_path) -> None:
    logged, popups, cancels = _setup_motion_hooks(motion_mod, monkeypatch, tmp_path)
    tracker = motion_mod.VisitTracker()
    # 12:00 WIB (outside quiet hours)
    t0 = 1_800_000_000.0
    # Pin is_quiet to False so test is deterministic regardless of epoch timezone
    monkeypatch.setattr(motion_mod.VisitTracker, "is_quiet", staticmethod(lambda _now: False))

    # Unknown visit starts with persist popup and times out after STILL_TIMEOUT_UNKNOWN.
    actions, vid1 = tracker.on_detection(t0, "tidak_dikenal", can_show=True)
    assert "visit_start" in actions
    assert "popup_persist:200" in actions
    assert tracker.popup_active is True
    assert popups == [("tidak_dikenal", 0)]

    assert tracker.tick(t0 + motion_mod.STILL_TIMEOUT_UNKNOWN) == []
    assert tracker.tick(t0 + motion_mod.STILL_TIMEOUT_UNKNOWN + 1) == ["visit_timeout"]
    assert tracker.visit is None
    assert tracker.popup_active is False
    assert len(cancels) == 1

    # Known visit keeps open past STILL_TIMEOUT_UNKNOWN and closes after STILL_TIMEOUT_KNOWN.
    t1 = t0 + motion_mod.STILL_TIMEOUT_UNKNOWN + motion_mod.COOLDOWN + 10
    actions2, vid2 = tracker.on_detection(t1, "teman", can_show=True)
    assert "visit_start" in actions2
    assert "popup_once:200" in actions2
    assert vid2 != vid1
    tracker.set_bot_group(t1 + 1, "keluarga", "Taylor", "match", False)
    assert tracker.visit["known"] is True
    assert tracker.tick(t1 + motion_mod.STILL_TIMEOUT_UNKNOWN + 10) == []
    assert tracker.tick(t1 + motion_mod.STILL_TIMEOUT_KNOWN + 2) == ["visit_timeout"]

    visit_starts = [e for e in logged if e["type"] == "visit_start"]
    visit_ends = [e for e in logged if e["type"] == "visit_end"]
    assert len(visit_starts) == 2
    assert len(visit_ends) == 2
    assert visit_ends[0]["reason"] == "still_timeout"
    assert visit_ends[1]["reason"] == "still_timeout"
