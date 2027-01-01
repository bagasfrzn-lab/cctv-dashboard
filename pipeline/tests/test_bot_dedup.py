"""Offline unit tests for P1 per-face dedup, burst cap, and sticky admin reset."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np


def _unit_vec(*vals: float) -> np.ndarray:
    v = np.array(vals, dtype=np.float32)
    return v / np.linalg.norm(v)


def _emb_bytes(v: np.ndarray) -> bytes:
    return v.astype(np.float32).tobytes()


def _vec_with_cos(base: np.ndarray, target_cos: float) -> np.ndarray:
    """Return a unit vector whose cosine similarity with `base` is `target_cos`."""
    orth = np.zeros_like(base)
    idx = 0 if abs(base[0]) < 0.9 else 1
    orth[idx] = 1.0
    orth = orth - float(np.dot(orth, base)) * base
    orth = orth / np.linalg.norm(orth)
    s = float(np.sqrt(max(0.0, 1.0 - target_cos * target_cos)))
    return (target_cos * base + s * orth).astype(np.float32)


def _row(emb: bytes, *, match_name=None, suggest_name=None, score=0.70) -> dict:
    return {
        "match_name": match_name,
        "suggest_name": suggest_name,
        "embedding": emb,
        "quality": json.dumps({"score": score}),
    }


def _good_q(score: float = 0.70) -> dict:
    return {"score": score, "sharp": 0.80, "conf": 0.90, "px_h": 120.0}


def test_p1_constants(bot_mod) -> None:
    assert bot_mod.SAME_FACE_SIM == 0.35
    assert bot_mod.UNKNOWN_REPEAT == 120.0
    assert bot_mod.UNKNOWN_BURST_MAX == 3
    assert bot_mod.UNKNOWN_BURST_WINDOW == 300.0


def test_missing_or_empty_embedding_returns_no_face(bot_mod) -> None:
    st = {"recent": []}
    assert bot_mod.Bot.notify_decision(st, None, b"", 1000.0, q=_good_q()) == (False, "no_face")
    assert bot_mod.Bot.notify_decision(st, None, None, 1000.0, q=_good_q()) == (False, "no_face")


def test_same_unknown_face_suppressed_within_repeat_window(bot_mod) -> None:
    base = _unit_vec(1.0, 0.0, 0.0, 0.0)
    near = _vec_with_cos(base, 0.90)
    assert abs(bot_mod._emb_cos(base, near) - 0.90) < 1e-4

    st = {"recent": []}
    t0 = 1000.0
    assert bot_mod.Bot.notify_decision(st, None, _emb_bytes(base), t0, q=_good_q(0.70)) == (
        True,
        "unknown",
    )
    bot_mod.Bot.record_notified(st, _row(_emb_bytes(base), score=0.70), t0)

    # Cosine ~0.90 within 120 s -> suppressed
    assert bot_mod.Bot.notify_decision(st, None, _emb_bytes(near), t0 + 30.0, q=_good_q(0.72)) == (
        False,
        "unknown_repeat_wait",
    )
    # Score jump >= UNKNOWN_SCORE_JUMP (0.10) overrides suppression
    assert bot_mod.Bot.notify_decision(st, None, _emb_bytes(near), t0 + 30.0, q=_good_q(0.85)) == (
        True,
        "unknown",
    )
    # After UNKNOWN_REPEAT expires -> allowed
    assert bot_mod.Bot.notify_decision(st, None, _emb_bytes(near), t0 + 125.0, q=_good_q(0.70)) == (
        True,
        "unknown",
    )


def test_different_unknown_face_allowed_within_repeat_window(bot_mod) -> None:
    face_a = _unit_vec(1.0, 0.0, 0.0, 0.0)
    face_b = _vec_with_cos(face_a, 0.05)
    assert abs(bot_mod._emb_cos(face_a, face_b) - 0.05) < 1e-4

    st = {"recent": []}
    t0 = 1000.0
    assert bot_mod.Bot.notify_decision(st, None, _emb_bytes(face_a), t0, q=_good_q()) == (
        True,
        "unknown",
    )
    bot_mod.Bot.record_notified(st, _row(_emb_bytes(face_a)), t0)

    # Different face (cos ~0.05 < 0.35) within 120 s -> allowed
    assert bot_mod.Bot.notify_decision(st, None, _emb_bytes(face_b), t0 + 20.0, q=_good_q()) == (
        True,
        "unknown",
    )


def test_unknown_lowq_repeat_guard(bot_mod) -> None:
    face_a = _unit_vec(1.0, 0.0, 0.0, 0.0)
    face_b = _unit_vec(0.0, 1.0, 0.0, 0.0)
    st = {"recent": []}
    t0 = 1000.0
    bot_mod.Bot.record_notified(st, _row(_emb_bytes(face_a), score=0.60), t0)

    low_q = {"score": 0.62, "sharp": 0.15, "conf": 0.90, "px_h": 100.0}
    assert bot_mod.Bot.notify_decision(st, None, _emb_bytes(face_b), t0 + 20.0, q=low_q) == (
        False,
        "unknown_lowq_repeat",
    )
    # Score jump overrides low-q guard
    jump_q = {"score": 0.75, "sharp": 0.15, "conf": 0.90, "px_h": 100.0}
    assert bot_mod.Bot.notify_decision(st, None, _emb_bytes(face_b), t0 + 20.0, q=jump_q) == (
        True,
        "unknown",
    )


def test_unknown_matches_recent_suggest_embedding_suppressed(bot_mod) -> None:
    face_a = _unit_vec(1.0, 0.0, 0.0, 0.0)
    near_a = _vec_with_cos(face_a, 0.92)
    st = {"recent": []}
    t0 = 1000.0
    bot_mod.Bot.record_notified(st, _row(_emb_bytes(face_a), suggest_name="Ken", score=0.70), t0)

    assert bot_mod.Bot.notify_decision(st, None, _emb_bytes(near_a), t0 + 25.0, q=_good_q(0.70)) == (
        False,
        "unknown_repeat_wait",
    )


def test_unknown_burst_cap_and_window_expiry(bot_mod) -> None:
    faces = [
        _unit_vec(1.0, 0.0, 0.0, 0.0),
        _unit_vec(0.0, 1.0, 0.0, 0.0),
        _unit_vec(0.0, 0.0, 1.0, 0.0),
        _unit_vec(0.0, 0.0, 0.0, 1.0),
    ]
    st = {"recent": []}
    t0 = 1000.0

    # First 3 distinct unknown faces within 300 s -> allowed
    for i in range(3):
        t = t0 + i * 10.0
        assert bot_mod.Bot.notify_decision(st, None, _emb_bytes(faces[i]), t, q=_good_q()) == (
            True,
            "unknown",
        )
        bot_mod.Bot.record_notified(st, _row(_emb_bytes(faces[i])), t)

    # 4th distinct unknown face within 300 s -> burst capped
    assert bot_mod.Bot.notify_decision(st, None, _emb_bytes(faces[3]), t0 + 30.0, q=_good_q()) == (
        False,
        "unknown_burst_cap",
    )

    # After rolling 300 s window expires for the earliest entry -> allowed again
    assert bot_mod.Bot.notify_decision(st, None, _emb_bytes(faces[3]), t0 + 301.0, q=_good_q()) == (
        True,
        "unknown",
    )

    # A new visit state starts fresh -> allowed
    new_visit_st = {"recent": []}
    assert bot_mod.Bot.notify_decision(
        new_visit_st, None, _emb_bytes(faces[3]), t0 + 30.0, q=_good_q()
    ) == (True, "unknown")


def test_suggest_repeat_and_score_jump_override(bot_mod) -> None:
    face = _unit_vec(1.0, 0.0, 0.0, 0.0)
    st = {"recent": []}
    t0 = 1000.0

    assert bot_mod.Bot.notify_decision(
        st, None, _emb_bytes(face), t0, q=_good_q(0.65), suggest_person_id=1, suggest_name="Ken"
    ) == (True, "suggest")
    bot_mod.Bot.record_notified(st, _row(_emb_bytes(face), suggest_name="Ken", score=0.65), t0)

    # Same suggested person within SUGGEST_REPEAT -> suppressed
    assert bot_mod.Bot.notify_decision(
        st,
        None,
        _emb_bytes(face),
        t0 + 60.0,
        q=_good_q(0.68),
        suggest_person_id=1,
        suggest_name="Ken",
    ) == (False, "suggest_repeat")

    # Score jump >= 0.10 overrides suggest_repeat
    assert bot_mod.Bot.notify_decision(
        st,
        None,
        _emb_bytes(face),
        t0 + 60.0,
        q=_good_q(0.80),
        suggest_person_id=1,
        suggest_name="Ken",
    ) == (True, "suggest")

    # Different suggested person -> allowed
    assert bot_mod.Bot.notify_decision(
        st,
        None,
        _emb_bytes(face),
        t0 + 60.0,
        q=_good_q(0.65),
        suggest_person_id=2,
        suggest_name="Alex",
    ) == (True, "suggest")


def test_known_and_stranger_repeat_preserved(bot_mod) -> None:
    face = _unit_vec(1.0, 0.0, 0.0, 0.0)
    st = {"recent": []}
    t0 = 1000.0

    assert bot_mod.Bot.notify_decision(st, "Ken", _emb_bytes(face), t0, q=_good_q()) == (
        True,
        "known",
    )
    bot_mod.Bot.record_notified(st, _row(_emb_bytes(face), match_name="Ken"), t0)
    assert bot_mod.Bot.notify_decision(st, "Ken", _emb_bytes(face), t0 + 100.0, q=_good_q()) == (
        False,
        "known_repeat",
    )

    stranger = {"id": 7, "hits": 2, "last_notified_epoch": t0 - 60.0}
    assert bot_mod.Bot.notify_decision(
        {"recent": []}, None, _emb_bytes(face), t0, q=_good_q(), stranger=stranger
    ) == (False, "stranger_repeat")


def test_publish_visit_group_sticky_admin_reset(bot_mod, monkeypatch, tmp_path: Path) -> None:
    state_file = tmp_path / "visit_group.json"
    monkeypatch.setattr(bot_mod, "GROUP_STATE_FILE", str(state_file))
    bot_mod._GROUP_KNOWN.clear()

    visit_id = 1798749999
    # Initial known match is sticky in memory and on disk.
    bot_mod.publish_visit_group(visit_id, "teman", name="Ken", src="match", fallback=False)
    assert bot_mod._GROUP_KNOWN[visit_id] == {"group": "teman", "name": "Ken"}

    # Dashboard deletes Ken and writes admin downgrade marker to disk (fallback=False
    # so motion.VisitTracker.set_bot_group() accepts the downgrade over an existing match).
    state_file.write_text(
        json.dumps(
            {
                "visit": visit_id,
                "group": "tidak_dikenal",
                "name": None,
                "src": "match",
                "fallback": False,
                "ts": "2027-01-01 02:55:00",
            }
        ),
        encoding="utf-8",
    )

    # Next suggest write must clear sticky memory state and preserve downgrade marker.
    bot_mod.publish_visit_group(visit_id, "tidak_dikenal", name=None, src="suggest", fallback=False)
    assert visit_id not in bot_mod._GROUP_KNOWN
    data = json.loads(state_file.read_text(encoding="utf-8"))
    assert data["visit"] == visit_id
    assert data["group"] == "tidak_dikenal"
    assert data["name"] is None
    assert data["src"] == "match"
    assert data["fallback"] is False

    # Subsequent unknown write remains downgraded and does not re-adopt old known state.
    bot_mod.publish_visit_group(visit_id, "tidak_dikenal", name=None, src="unknown", fallback=False)
    assert visit_id not in bot_mod._GROUP_KNOWN
    data = json.loads(state_file.read_text(encoding="utf-8"))
    assert data["group"] == "tidak_dikenal"
    assert data["name"] is None
    assert data["src"] == "match"
    assert data["fallback"] is False

    # A genuinely new known match can still establish sticky state afterward.
    bot_mod.publish_visit_group(visit_id, "keluarga", name="Budi", src="match", fallback=False)
    assert bot_mod._GROUP_KNOWN[visit_id] == {"group": "keluarga", "name": "Budi"}
    data = json.loads(state_file.read_text(encoding="utf-8"))
    assert data["group"] == "keluarga"
    assert data["name"] == "Budi"
    assert data["src"] == "match"
    assert data["fallback"] is False


def test_motion_accepts_admin_downgrade_marker(motion_mod, monkeypatch) -> None:
    """Verify motion.VisitTracker.set_bot_group() accepts admin downgrade only when fallback=False.

    When a visit already has a known bot_group (cur_bg != None), motion rejects any
    update with fallback=True (`elif fallback: win = False`). Setting fallback=False on
    the admin downgrade marker ({group: "tidak_dikenal", name: None, src: "match", fallback: False})
    allows motion to downgrade the active visit and update the live TV popup.
    """
    popups: list[tuple[str, int]] = []
    monkeypatch.setattr(motion_mod, "log_event", lambda obj: None)
    monkeypatch.setattr(motion_mod, "tv_state", lambda: {"screenOn": True, "dreaming": False})
    monkeypatch.setattr(motion_mod, "tv_can_show", lambda st: True)
    monkeypatch.setattr(motion_mod, "cancel_popup", lambda: None)

    def _fake_notify(group, duration):
        popups.append((group, duration))
        return 200

    monkeypatch.setattr(motion_mod, "notify_popup", _fake_notify)

    tracker = motion_mod.VisitTracker()
    # Use a daytime WIB timestamp (12:00) so quiet hours do not block popups.
    now = 1_798_780_800.0
    tracker.new_visit(now, "tidak_dikenal")
    actions_known = tracker.set_bot_group(now + 1.0, "teman", name="Ken", src="match", fallback=False)
    assert "group:teman" in actions_known
    assert tracker.visit["bot_group"] == "teman"
    assert tracker.visit["group"] == "teman"

    # Regression check: fallback=True is rejected by motion when cur_bg is already set.
    rejected = tracker.set_bot_group(
        now + 2.0, "tidak_dikenal", name=None, src="match", fallback=True
    )
    assert rejected == []
    assert tracker.visit["group"] == "teman"
    assert tracker.visit["bot_group"] == "teman"

    # Admin downgrade marker with fallback=False is accepted and updates the live TV popup.
    accepted = tracker.set_bot_group(
        now + 3.0, "tidak_dikenal", name=None, src="match", fallback=False
    )
    assert "group:tidak_dikenal" in accepted
    assert tracker.visit["group"] == "tidak_dikenal"
    assert tracker.visit["bot_group"] == "tidak_dikenal"
    assert tracker.visit["bot_name"] is None
    assert tracker.visit["bot_fallback"] is False
    assert ("tidak_dikenal", 0) in popups
