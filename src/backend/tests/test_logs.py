"""Tests for /api/logs/{source} endpoint using synthetic fixtures."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient


def test_logs_require_auth(client: TestClient) -> None:
    assert client.get("/api/logs/service").status_code == 401


def test_logs_unknown_source_returns_404(auth_client: TestClient) -> None:
    resp = auth_client.get("/api/logs/does-not-exist")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "unknown log source"


def test_logs_all_five_sources(
    auth_client: TestClient,
    fixture_env: dict[str, Any],
) -> None:
    # Missing guard log returns 200 with empty lines.
    guard_missing = auth_client.get("/api/logs/guard")
    assert guard_missing.status_code == 200
    assert guard_missing.json() == {
        "source": "guard",
        "lines": [],
        "count": 0,
        "truncated": False,
    }

    # Add a synthetic bitrate_guard.log to test non-empty guard source.
    guard_path: Path = fixture_env["motion_logs_dir"] / "bitrate_guard.log"
    guard_path.write_text(
        "2026-12-31 09:00:00 ok bitrate=4096\n"
        "2026-12-31 09:05:00 reapplied bitrate=4096\n",
        encoding="utf-8",
    )

    for source, expected_count in (
        ("service", 8),
        ("motion", 8),
        ("tv", 8),
        ("metrics", 4),
        ("guard", 2),
    ):
        resp = auth_client.get(f"/api/logs/{source}")
        assert resp.status_code == 200
        body = resp.json()
        assert body["source"] == source
        assert body["count"] == expected_count
        assert len(body["lines"]) == expected_count
        assert body["truncated"] is False


def test_logs_lines_clamp_and_truncation(
    auth_client: TestClient,
    fixture_env: dict[str, Any],
) -> None:
    guard_path: Path = fixture_env["motion_logs_dir"] / "bitrate_guard.log"
    many_lines = [f"2026-12-31 10:00:00 entry {i}" for i in range(1200)]
    guard_path.write_text("\n".join(many_lines) + "\n", encoding="utf-8")

    resp = auth_client.get("/api/logs/guard", params={"lines": 5000})
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 1000
    assert body["truncated"] is True
    assert body["lines"][0] == "2026-12-31 10:00:00 entry 200"
    assert body["lines"][-1] == "2026-12-31 10:00:00 entry 1199"

    resp_min = auth_client.get("/api/logs/guard", params={"lines": 0})
    assert resp_min.status_code == 200
    assert resp_min.json()["count"] == 1


def test_logs_query_and_time_filters(auth_client: TestClient) -> None:
    resp_q = auth_client.get("/api/logs/tv", params={"q": "UNREACHABLE"})
    assert resp_q.status_code == 200
    body_q = resp_q.json()
    assert body_q["count"] == 1
    assert "tv_unreachable" in body_q["lines"][0]

    resp_time = auth_client.get(
        "/api/logs/metrics",
        params={"from": "2026-12-31 09:30:00", "to": "2026-12-31 12:00:00"},
    )
    assert resp_time.status_code == 200
    body_time = resp_time.json()
    assert body_time["count"] == 2
    assert body_time["lines"][0].startswith("2026-12-31 09:30:00")
    assert body_time["lines"][1].startswith("2026-12-31 12:00:00")


def test_logs_symlink_escape_blocked(
    auth_client: TestClient,
    fixture_env: dict[str, Any],
    tmp_path: Path,
) -> None:
    outside_secret = tmp_path / "outside.log"
    outside_secret.write_text("secret-token-should-not-leak\n", encoding="utf-8")

    guard_symlink: Path = fixture_env["motion_logs_dir"] / "bitrate_guard.log"
    guard_symlink.symlink_to(outside_secret)

    resp = auth_client.get("/api/logs/guard")
    assert resp.status_code == 404
    assert "secret-token" not in resp.text
