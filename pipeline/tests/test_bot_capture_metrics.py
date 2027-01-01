"""Offline unit tests for P4 presence scan capture-quality metrics."""

from __future__ import annotations

import numpy as np


def _make_fake_frame() -> np.ndarray:
    return np.zeros((1080, 1920, 3), dtype=np.uint8)


def _make_fake_bot(bot_mod, engine):
    bot = object.__new__(bot_mod.Bot)
    bot.engine = engine
    bot.qlock = bot_mod.threading.Lock()
    bot.queue = bot_mod.deque()
    return bot


class _FakeEngine:
    def __init__(self, steps):
        self._steps = list(steps)

    def detect(self, frame, region=None, max_side=640, conf=0.5):
        dets, _, _ = self._steps[0]
        return dets

    def embed_face(self, frame, det):
        _, emb, _ = self._steps[0]
        return emb, object() if emb is not None else None

    def quality(self, frame, det, aligned=None):
        _, _, q = self._steps[0]
        return q


def test_constants_defined(bot_mod):
    assert bot_mod.PRESENCE_STATS_INTERVAL == 30.0
    assert bot_mod.PRESENCE_MIN_FACE_PX == 40.0


def test_classify_scan_reason(bot_mod):
    assert bot_mod.classify_scan_reason(10.0, usable=True) is None
    assert bot_mod.classify_scan_reason(100.0, usable=True) is None
    assert bot_mod.classify_scan_reason(None, usable=False) == "too_small"
    assert bot_mod.classify_scan_reason(0.0, usable=False) == "too_small"
    assert bot_mod.classify_scan_reason(39.9, usable=False) == "too_small"
    assert bot_mod.classify_scan_reason(40.0, usable=False) == "quality_low"
    assert bot_mod.classify_scan_reason(85.0, usable=False) == "quality_low"


def test_metrics_aggregation_and_max_tracking(bot_mod):
    rows = []
    m = bot_mod.PresenceScanMetrics(visit=101, started_at=1000.0, log_fn=rows.append)

    m.record_frame(usable=False, reason="no_face")
    m.record_frame(usable=False, reason="too_small", px_h=28.4, score=0.21)
    m.record_frame(usable=False, reason="quality_low", px_h=64.0, score=0.45)
    m.record_slow_gap()
    m.record_slow_gap()

    assert rows == []
    assert m.frames == 3
    assert m.usable == 0
    assert m.reasons == {
        "no_face": 1,
        "too_small": 1,
        "quality_low": 1,
        "slow_gap": 2,
    }
    assert m.max_px_h == 64.0
    assert m.max_score == 0.45

    flushed = m.maybe_flush(1030.0)
    assert flushed is not None
    assert len(rows) == 1
    assert flushed == {
        "type": "presence_scan_stats",
        "visit": 101,
        "window_s": 30.0,
        "frames": 3,
        "usable": 0,
        "reasons": {
            "no_face": 1,
            "too_small": 1,
            "quality_low": 1,
            "slow_gap": 2,
        },
        "max_px_h": 64.0,
        "max_score": 0.45,
    }


def test_metrics_throttling_and_reset_with_fake_clock(bot_mod):
    rows = []
    t = 5000.0
    m = bot_mod.PresenceScanMetrics(visit=202, started_at=t, log_fn=rows.append)

    # Rapid frames inside 30 s window must produce zero intermediate log rows.
    for i in range(25):
        m.record_frame(usable=False, reason="no_face")
        assert m.maybe_flush(t + i * 1.0) is None
    assert len(rows) == 0

    # Reaching exactly 30 s emits exactly one row and resets counters.
    emitted = m.maybe_flush(t + 30.0)
    assert emitted is not None
    assert len(rows) == 1
    assert emitted["frames"] == 25
    assert emitted["usable"] == 0
    assert emitted["reasons"]["no_face"] == 25
    assert emitted["max_px_h"] == 0.0
    assert emitted["max_score"] == 0.0

    # Counters are reset after flush.
    assert m.frames == 0
    assert m.usable == 0
    assert all(v == 0 for v in m.reasons.values())
    assert m.max_px_h == 0.0
    assert m.max_score == 0.0

    # Immediate re-flush with no activity emits nothing.
    assert m.maybe_flush(t + 31.0) is None
    assert m.maybe_flush(t + 65.0) is None
    assert len(rows) == 1

    # Session end with trailing activity flushes remaining partial window.
    m.record_frame(usable=False, reason="too_small", px_h=33.0, score=0.18)
    end_row = m.maybe_flush(t + 72.5, force=True)
    assert end_row is not None
    assert len(rows) == 2
    assert end_row["frames"] == 1
    assert end_row["reasons"]["too_small"] == 1
    assert end_row["max_px_h"] == 33.0
    assert end_row["window_s"] == 7.5

    # Forced flush again with no new activity does nothing.
    assert m.maybe_flush(t + 73.0, force=True) is None
    assert len(rows) == 2


def test_metrics_emits_window_row_when_usable_faces_seen(bot_mod):
    rows = []
    m = bot_mod.PresenceScanMetrics(visit=303, started_at=2000.0, log_fn=rows.append)

    m.record_frame(usable=False, reason="no_face")
    m.record_frame(usable=True, px_h=92.5, score=0.81234)
    m.record_frame(usable=True, px_h=78.0, score=0.75)

    flushed = m.maybe_flush(2030.0)
    assert flushed is not None
    assert len(rows) == 1
    assert flushed["frames"] == 3
    assert flushed["usable"] == 2
    assert flushed["reasons"]["no_face"] == 1
    assert flushed["max_px_h"] == 92.5
    assert flushed["max_score"] == 0.8123


def test_presence_scan_frame_classifies_all_outcomes(bot_mod):
    rows = []
    stats = bot_mod.PresenceScanMetrics(visit=404, started_at=3000.0, log_fn=rows.append)
    session = {"visit": 404, "tracks": [], "next": 0, "emitted": 0, "stats": stats}
    frame = _make_fake_frame()
    emb = np.ones(512, dtype=np.float32)

    # 1. no detections -> no_face
    bot = _make_fake_bot(bot_mod, _FakeEngine([([], None, None)]))
    bot._presence_scan_frame(session, frame, 3001.0)

    # 2. face too small (px_h < 40) -> too_small
    det_small = {"box": [1000, 300, 1030, 330], "score": 0.52, "px_h": 30.0}
    q_small = {"usable": False, "px_h": 30.0, "score": 0.25, "frontal": 0.7}
    bot = _make_fake_bot(bot_mod, _FakeEngine([([det_small], emb, q_small)]))
    bot._presence_scan_frame(session, frame, 3002.0)

    # 3. face >= 40 px but non-usable & below TRACK_KEEP_SCORE -> quality_low
    det_lowq = {"box": [1000, 300, 1070, 380], "score": 0.51, "px_h": 80.0}
    q_lowq = {"usable": False, "px_h": 80.0, "score": 0.41, "frontal": 0.1}
    bot = _make_fake_bot(bot_mod, _FakeEngine([([det_lowq], emb, q_lowq)]))
    bot._presence_scan_frame(session, frame, 3003.0)

    # 4. embedding failed with px_h=35 -> too_small
    det_noemb = {"box": [1000, 300, 1030, 335], "score": 0.55, "px_h": 35.0}
    bot = _make_fake_bot(bot_mod, _FakeEngine([([det_noemb], None, None)]))
    bot._presence_scan_frame(session, frame, 3004.0)

    # 5. usable face -> usable incremented, max_px_h/max_score updated
    det_ok = {"box": [1000, 300, 1080, 395], "score": 0.91, "px_h": 95.0}
    q_ok = {"usable": True, "px_h": 95.0, "score": 0.82, "frontal": 0.9}
    bot = _make_fake_bot(bot_mod, _FakeEngine([([det_ok], emb, q_ok)]))
    bot._presence_scan_frame(session, frame, 3005.0)

    assert len(rows) == 0  # still inside 30 s window
    out = stats.maybe_flush(3030.0)
    assert out is not None
    assert out["frames"] == 5
    assert out["usable"] == 1
    assert out["reasons"] == {
        "no_face": 1,
        "too_small": 2,
        "quality_low": 1,
        "slow_gap": 0,
    }
    assert out["max_px_h"] == 95.0
    assert out["max_score"] == 0.82


def test_presence_scan_frame_tolerates_missing_stats(bot_mod):
    session = {"visit": 505, "tracks": [], "next": 0, "emitted": 0}
    bot = _make_fake_bot(bot_mod, _FakeEngine([([], None, None)]))
    bot._presence_scan_frame(session, _make_fake_frame(), 100.0)
    assert session["tracks"] == []
