"""Tests for read-only live MJPEG streaming proxy and AI bounding-box endpoints."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import load_settings
from app.main import create_app
from app.routers import live as live_router
from app.upstream import UpstreamError


def _make_live_client(
    fixture_env: dict[str, Any],
    boxes_path: Path,
    *,
    motion_url: str = "http://127.0.0.1:19997",
    authenticate: bool = True,
) -> TestClient:
    env = dict(fixture_env["env"])
    env["CCTV_DASH_LIVE_BOXES"] = str(boxes_path)
    env["CCTV_DASH_MOTION_URL"] = motion_url
    app = create_app(load_settings(env))
    tc = TestClient(app)
    if authenticate:
        resp = tc.post("/api/login", json={"password": fixture_env["password"]})
        assert resp.status_code == 204
    return tc


def test_live_endpoints_require_auth(client: TestClient) -> None:
    """Both /api/live/mjpeg and /api/live/boxes must return 401 when unauthenticated."""
    for path in ("/api/live/mjpeg", "/api/live/boxes"):
        resp = client.get(path)
        assert resp.status_code == 401
        assert resp.json() == {"detail": "not authenticated"}


def test_live_boxes_fresh_and_sanitized(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fresh live_boxes.json returns live=True, age_ms<=2500, and sanitized boxes."""
    calls: list[tuple[str, int]] = []

    async def fake_ping(url: str, ttl: int = 15, timeout: float = 1.0) -> bool:
        calls.append((url, ttl))
        return True

    monkeypatch.setattr(live_router, "ping_motion_live", fake_ping)

    boxes_path = tmp_path / "live_boxes.json"
    now_ts = time.time()
    boxes_path.write_text(
        json.dumps(
            {
                "ts": now_ts,
                "ts_wib": "2026-12-31 18:07:40",
                "boxes": [
                    {
                        "x1": 0.55,
                        "y1": 0.22,
                        "x2": 0.62,
                        "y2": 0.55,
                        "score": 0.91,
                        "in_roi": 0.4,
                        "px_h": 120,
                    },
                    # Out-of-bounds values get clamped cleanly
                    {
                        "x1": -0.1,
                        "y1": 0.1,
                        "x2": 1.4,
                        "y2": 0.8,
                        "score": 1.5,
                        "in_roi": -0.2,
                        "px_h": 88.6,
                    },
                    # Degenerate/invalid box is dropped
                    {"x1": 0.5, "y1": 0.5, "x2": 0.5, "y2": 0.9, "score": 0.8},
                    {"x1": "bad", "y1": 0.1, "x2": 0.2, "y2": 0.3},
                ],
                "yolo_ms": 104.9,
            }
        ),
        encoding="utf-8",
    )

    tc = _make_live_client(fixture_env, boxes_path)
    resp = tc.get("/api/live/boxes")
    assert resp.status_code == 200
    data = resp.json()
    assert data["live"] is True
    assert data["ts"] == pytest.approx(now_ts, abs=0.001)
    assert isinstance(data["age_ms"], int)
    assert 0 <= data["age_ms"] <= 2500
    assert data["motion_reachable"] is True
    assert len(data["boxes"]) == 2
    assert data["boxes"][0] == {
        "x1": 0.55,
        "y1": 0.22,
        "x2": 0.62,
        "y2": 0.55,
        "score": 0.91,
        "in_roi": 0.4,
        "px_h": 120,
    }
    assert data["boxes"][1] == {
        "x1": 0.0,
        "y1": 0.1,
        "x2": 1.0,
        "y2": 0.8,
        "score": 1.0,
        "in_roi": 0.0,
        "px_h": 89,
    }
    assert len(calls) == 1
    assert calls[0] == ("http://127.0.0.1:19997", 15)


def test_live_boxes_stale(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Stale live_boxes.json (>2.5 s) returns live=False and empty boxes with ts/age_ms."""
    async def fake_ping(url: str, ttl: int = 15, timeout: float = 1.0) -> bool:
        return False

    monkeypatch.setattr(live_router, "ping_motion_live", fake_ping)

    boxes_path = tmp_path / "live_boxes.json"
    stale_ts = time.time() - 5.0
    boxes_path.write_text(
        json.dumps(
            {
                "ts": stale_ts,
                "boxes": [
                    {
                        "x1": 0.1,
                        "y1": 0.2,
                        "x2": 0.4,
                        "y2": 0.7,
                        "score": 0.88,
                        "in_roi": 0.5,
                        "px_h": 100,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    tc = _make_live_client(fixture_env, boxes_path)
    resp = tc.get("/api/live/boxes")
    assert resp.status_code == 200
    data = resp.json()
    assert data["live"] is False
    assert data["boxes"] == []
    assert data["ts"] == pytest.approx(stale_ts, abs=0.001)
    assert isinstance(data["age_ms"], int)
    assert data["age_ms"] > 2500


def test_live_boxes_missing_file(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing live_boxes.json returns null ts/age_ms, live=False, motion_reachable=False."""
    async def fake_ping(url: str, ttl: int = 15, timeout: float = 1.0) -> bool:
        return False

    monkeypatch.setattr(live_router, "ping_motion_live", fake_ping)

    missing_path = tmp_path / "does_not_exist.json"
    tc = _make_live_client(fixture_env, missing_path)
    resp = tc.get("/api/live/boxes")
    assert resp.status_code == 200
    assert resp.json() == {
        "ts": None,
        "age_ms": None,
        "live": False,
        "boxes": [],
        "motion_reachable": False,
    }


def test_live_boxes_corrupt_json(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Corrupt JSON in live_boxes.json degrades gracefully to 200 with live=False."""
    async def fake_ping(url: str, ttl: int = 15, timeout: float = 1.0) -> bool:
        return False

    monkeypatch.setattr(live_router, "ping_motion_live", fake_ping)

    corrupt_path = tmp_path / "live_boxes.json"
    corrupt_path.write_text("{not valid json", encoding="utf-8")

    tc = _make_live_client(fixture_env, corrupt_path)
    resp = tc.get("/api/live/boxes")
    assert resp.status_code == 200
    assert resp.json() == {
        "ts": None,
        "age_ms": None,
        "live": False,
        "boxes": [],
        "motion_reachable": False,
    }


def test_live_boxes_ping_throttled(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rapid calls to /api/live/boxes trigger the background ping at most once per 5 s."""
    calls: list[str] = []

    async def fake_ping(url: str, ttl: int = 15, timeout: float = 1.0) -> bool:
        calls.append(url)
        return True

    monkeypatch.setattr(live_router, "ping_motion_live", fake_ping)

    boxes_path = tmp_path / "live_boxes.json"
    boxes_path.write_text(json.dumps({"ts": time.time(), "boxes": []}), encoding="utf-8")

    tc = _make_live_client(fixture_env, boxes_path)
    for _ in range(4):
        resp = tc.get("/api/live/boxes")
        assert resp.status_code == 200

    assert len(calls) == 1


def test_live_mjpeg_streams_multipart_chunks(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """/api/live/mjpeg streams multipart frames with no-store header."""
    frame_chunk = (
        b"--frame\r\n"
        b"Content-Type: image/jpeg\r\n\r\n"
        b"\xff\xd8\xff\xd9\r\n"
    )
    closed = {"flag": False}

    async def fake_open_mjpeg_stream(
        motion_url: str,
        connect_timeout: float = 3.0,
        read_timeout: float = 15.0,
    ) -> tuple[str, AsyncIterator[bytes]]:
        assert motion_url == "http://127.0.0.1:19997"

        async def _gen() -> AsyncIterator[bytes]:
            try:
                yield frame_chunk
                yield frame_chunk
            finally:
                closed["flag"] = True

        return "multipart/x-mixed-replace; boundary=frame", _gen()

    monkeypatch.setattr(live_router, "open_mjpeg_stream", fake_open_mjpeg_stream)

    tc = _make_live_client(fixture_env, tmp_path / "live_boxes.json")
    resp = tc.get("/api/live/mjpeg")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("multipart/x-mixed-replace")
    assert "boundary=frame" in resp.headers["content-type"]
    assert resp.headers.get("cache-control") == "no-store"
    assert resp.headers.get("x-accel-buffering") == "no"
    assert resp.content == frame_chunk * 2
    assert closed["flag"] is True


def test_live_mjpeg_upstream_failure_returns_502(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Upstream connection failure on /api/live/mjpeg returns 502 JSON."""
    async def fake_open_mjpeg_stream(
        motion_url: str,
        connect_timeout: float = 3.0,
        read_timeout: float = 15.0,
    ) -> tuple[str, AsyncIterator[bytes]]:
        raise UpstreamError("connection refused")

    monkeypatch.setattr(live_router, "open_mjpeg_stream", fake_open_mjpeg_stream)

    tc = _make_live_client(fixture_env, tmp_path / "live_boxes.json")
    resp = tc.get("/api/live/mjpeg")
    assert resp.status_code == 502
    assert resp.json() == {"detail": "live stream unavailable"}
