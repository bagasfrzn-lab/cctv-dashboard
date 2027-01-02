"""Offline regression tests for visit group priority and downgrade protection.

Verifies:
- Known group priority orders keluarga > teman > service (without changing
  tidak_dikenal / pengawasan alert semantics)
- VisitTracker.on_detection never downgrades or overwrites v["group"] once a
  visit is known=True (bot matched a known person)
- set_bot_group rejects lower-priority known matches (teman/service) after a
  higher-priority known match (keluarga)
- Explicit dashboard/admin downgrade (src="match", group="tidak_dikenal",
  fallback=False) still overrides a known keluarga match
- Unknown/unmatched alert paths remain intact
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
    monkeypatch.setattr(motion_mod, "popup_can_show", lambda st=None: True)
    monkeypatch.setattr(motion_mod, "notify_popup", lambda group, dur: (popups.append((group, dur)) or 200))
    monkeypatch.setattr(motion_mod, "cancel_popup", lambda: (cancels.append(True) or 200))
    return logged, popups, cancels


def test_known_keluarga_not_downgraded_by_motion_detection(motion_mod, monkeypatch, tmp_path) -> None:
    logged, _, _ = _setup_motion_hooks(motion_mod, monkeypatch, tmp_path)
    tracker = motion_mod.VisitTracker()
    # Daytime timestamp (12:00 WIB) to avoid quiet hours
    t0 = 1_800_000_000.0

    tracker.on_detection(t0, "teman", can_show=True)
    assert tracker.visit["group"] == "teman"

    acts = tracker.set_bot_group(t0 + 1, "keluarga", "Ahlan", "match", False)
    assert "group:keluarga" in acts
    assert tracker.visit["group"] == "keluarga"
    assert tracker.visit["known"] is True

    # Subsequent default motion detection (teman) must not overwrite keluarga.
    tracker.on_detection(t0 + 2, "teman", can_show=True)
    assert tracker.visit["group"] == "keluarga"

    tracker.close_visit(t0 + 30, "still_timeout")
    visit_ends = [e for e in logged if e["type"] == "visit_end"]
    assert len(visit_ends) == 1
    assert visit_ends[0]["group"] == "keluarga"


def test_bot_group_does_not_downgrade_keluarga_to_teman_or_service(motion_mod, monkeypatch, tmp_path) -> None:
    _setup_motion_hooks(motion_mod, monkeypatch, tmp_path)
    tracker = motion_mod.VisitTracker()
    t0 = 1_800_000_100.0

    tracker.on_detection(t0, "teman", can_show=True)
    assert "group:keluarga" in tracker.set_bot_group(t0 + 1, "keluarga", "Ahlan", "match", False)
    assert tracker.visit["group"] == "keluarga"

    # Lower-priority known matches must not override keluarga.
    assert tracker.set_bot_group(t0 + 2, "teman", "Visitor", "match", False) == []
    assert tracker.visit["group"] == "keluarga"
    assert tracker.set_bot_group(t0 + 3, "service", "Courier", "match", False) == []
    assert tracker.visit["group"] == "keluarga"


def test_explicit_admin_downgrade_to_tidak_dikenal_after_keluarga(motion_mod, monkeypatch, tmp_path) -> None:
    _, popups, _ = _setup_motion_hooks(motion_mod, monkeypatch, tmp_path)
    tracker = motion_mod.VisitTracker()
    t0 = 1_800_000_200.0

    tracker.on_detection(t0, "teman", can_show=True)
    tracker.set_bot_group(t0 + 1, "keluarga", "Ahlan", "match", False)
    assert tracker.visit["group"] == "keluarga"
    assert tracker.visit["known"] is True

    acts = tracker.set_bot_group(t0 + 2, "tidak_dikenal", None, "match", False)
    assert "group:tidak_dikenal" in acts
    assert tracker.visit["group"] == "tidak_dikenal"
    assert tracker.visit["bot_group"] == "tidak_dikenal"
    assert popups[-1] == ("tidak_dikenal", 0)


def test_unknown_and_unmatched_alert_path_intact(motion_mod, monkeypatch, tmp_path) -> None:
    _, popups, _ = _setup_motion_hooks(motion_mod, monkeypatch, tmp_path)
    tracker = motion_mod.VisitTracker()
    t0 = 1_800_000_300.0

    # Non-known visit still upgrades from teman -> tidak_dikenal via unknown decision.
    tracker.on_detection(t0, "teman", can_show=True)
    acts_unknown = tracker.set_bot_group(t0 + 1, "tidak_dikenal", None, "unknown", False)
    assert "group:tidak_dikenal" in acts_unknown
    assert tracker.visit["group"] == "tidak_dikenal"
    assert popups[-1] == ("tidak_dikenal", 0)

    # Known keluarga visit receiving an unknown alert shows alert popup while preserving group.
    tracker.close_visit(t0 + 10, "still_timeout")
    tracker.on_detection(t0 + 20, "teman", can_show=True)
    tracker.set_bot_group(t0 + 21, "keluarga", "Ahlan", "match", False)
    acts_alert = tracker.set_bot_group(t0 + 22, "tidak_dikenal", None, "unknown", False)
    assert "popup_alert:200" in acts_alert
    assert tracker.visit["group"] == "keluarga"
    assert tracker.visit["alert"] is True
    assert popups[-1] == ("tidak_dikenal", 0)


def test_priority_order_known_groups(motion_mod) -> None:
    p = motion_mod.PRIORITY
    assert p.index("keluarga") > p.index("teman") > p.index("service")
    assert p.index("tidak_dikenal") > p.index("keluarga")
    assert p.index("pengawasan") > p.index("tidak_dikenal")


def test_lower_priority_match_clears_alert_without_downgrading_keluarga(motion_mod, monkeypatch, tmp_path) -> None:
    _, popups, _ = _setup_motion_hooks(motion_mod, monkeypatch, tmp_path)
    tracker = motion_mod.VisitTracker()
    t0 = 1_800_000_400.0

    tracker.on_detection(t0, "teman", can_show=True)
    tracker.set_bot_group(t0 + 1, "keluarga", "Ahlan", "match", False)
    assert tracker.visit["group"] == "keluarga"
    assert tracker.visit["bot_group"] == "keluarga"
    assert tracker.visit["bot_name"] == "Ahlan"

    # Unknown alert sets v["alert"] = True while preserving keluarga.
    acts_alert = tracker.set_bot_group(t0 + 2, "tidak_dikenal", None, "unknown", False)
    assert "popup_alert:200" in acts_alert
    assert tracker.visit["alert"] is True

    # Lower-priority known match clears the alert and restores keluarga popup
    # without downgrading group, bot_group, or bot_name.
    acts_clear = tracker.set_bot_group(t0 + 3, "teman", "Visitor", "match", False)
    assert "alert_clear" in acts_clear
    assert "group:teman" not in acts_clear
    assert tracker.visit["alert"] is False
    assert tracker.visit["group"] == "keluarga"
    assert tracker.visit["bot_group"] == "keluarga"
    assert tracker.visit["bot_name"] == "Ahlan"
    assert popups[-1] == ("keluarga", 30)
