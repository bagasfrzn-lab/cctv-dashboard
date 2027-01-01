"""Tests for /api/reports/* endpoints using synthetic fixtures."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient


def test_reports_require_auth(client: TestClient) -> None:
    assert client.get("/api/reports/summary").status_code == 401
    assert client.get("/api/reports/daily").status_code == 401
    assert client.get("/api/reports/tv").status_code == 401


def test_report_summary_fixture_math(auth_client: TestClient) -> None:
    resp = auth_client.get(
        "/api/reports/summary",
        params={"from": "2026-12-31", "to": "2026-12-31"},
    )
    assert resp.status_code == 200
    data = resp.json()

    assert data["from"] == "2026-12-31 00:00:00"
    assert data["to"] == "2026-12-31 23:59:59"
    assert data["events"] == 4
    assert data["sent"] == 2
    assert data["suppressed"] == 2
    assert data["known"] == 1
    assert data["suggest"] == 1
    assert data["unknown"] == 2
    assert data["confirmed"] == 0
    assert data["enrolled"] == 1

    assert data["tv"] == {
        "notify_ok": 3,
        "notify_failed": 0,
        "cancels": 1,
        "first_frame_avg_ms": 850,
        "first_frame_samples": 2,
    }

    assert isinstance(data["by_hour"], list)
    assert len(data["by_hour"]) == 24
    assert data["by_hour"][9] == 2
    assert data["by_hour"][12] == 2
    assert sum(data["by_hour"]) == 4

    assert data["by_day"] == [
        {
            "date": "2026-12-31",
            "events": 4,
            "sent": 2,
            "suppressed": 2,
            "known": 1,
            "suggest": 1,
            "unknown": 2,
        }
    ]


def test_report_summary_clamps_range_to_90_days(auth_client: TestClient) -> None:
    resp = auth_client.get(
        "/api/reports/summary",
        params={"from": "2026-01-01", "to": "2026-12-31"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["from"] == "2026-10-02 00:00:00"
    assert data["to"] == "2026-12-31 23:59:59"


def test_report_summary_invalid_range(auth_client: TestClient) -> None:
    resp = auth_client.get(
        "/api/reports/summary",
        params={"from": "2026-12-31", "to": "2026-12-30"},
    )
    assert resp.status_code == 400


def test_report_summary_enrolled_deduplication(
    auth_client: TestClient,
    fixture_env: dict[str, Any],
) -> None:
    db_path: Path = fixture_env["db_path"]
    conn = sqlite3.connect(db_path)
    try:
        # Mark event 3 as enrolled in DB as well; service.jsonl already has event 3.
        conn.execute("UPDATE events SET enroll_status = 'enrolled' WHERE id = 3")
        conn.commit()
    finally:
        conn.close()

    resp = auth_client.get(
        "/api/reports/summary",
        params={"from": "2026-12-31", "to": "2026-12-31"},
    )
    assert resp.status_code == 200
    assert resp.json()["enrolled"] == 1


def test_report_summary_zero_tv_samples_returns_null_avg(
    auth_client: TestClient,
    fixture_env: dict[str, Any],
) -> None:
    tv_log: Path = fixture_env["motion_logs_dir"] / "tv_events.jsonl"
    tv_log.write_text(
        json.dumps(
            {
                "type": "popup_notify",
                "group": "teman",
                "duration": 30,
                "code": 500,
                "ts": "2026-12-31 10:00:00",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    resp = auth_client.get(
        "/api/reports/summary",
        params={"from": "2026-12-31", "to": "2026-12-31"},
    )
    assert resp.status_code == 200
    tv = resp.json()["tv"]
    assert tv["notify_ok"] == 0
    assert tv["notify_failed"] == 1
    assert tv["first_frame_samples"] == 0
    assert tv["first_frame_avg_ms"] is None


def test_report_daily_ascending_with_zero_days(auth_client: TestClient) -> None:
    resp = auth_client.get(
        "/api/reports/daily",
        params={"days": 3, "end_date": "2026-12-31"},
    )
    assert resp.status_code == 200
    days = resp.json()["days"]
    assert len(days) == 3
    assert [d["date"] for d in days] == ["2026-12-29", "2026-12-30", "2026-12-31"]

    assert days[0] == {
        "date": "2026-12-29",
        "events": 0,
        "sent": 0,
        "suppressed": 0,
        "known": 0,
        "suggest": 0,
        "unknown": 0,
        "confirmed": 0,
        "tv_notify_ok": 0,
        "tv_notify_failed": 0,
        "tv_first_frame_avg_ms": None,
    }
    assert days[2] == {
        "date": "2026-12-31",
        "events": 4,
        "sent": 2,
        "suppressed": 2,
        "known": 1,
        "suggest": 1,
        "unknown": 2,
        "confirmed": 0,
        "tv_notify_ok": 3,
        "tv_notify_failed": 0,
        "tv_first_frame_avg_ms": 850,
    }


def test_report_daily_clamps_days_to_90(auth_client: TestClient) -> None:
    resp = auth_client.get("/api/reports/daily", params={"days": 500})
    assert resp.status_code == 200
    assert len(resp.json()["days"]) == 90

    resp_low = auth_client.get("/api/reports/daily", params={"days": 0})
    assert resp_low.status_code == 200
    assert len(resp_low.json()["days"]) == 1


def test_report_tv_newest_first_and_limit_clamp(auth_client: TestClient) -> None:
    resp = auth_client.get(
        "/api/reports/tv",
        params={"from": "2026-12-31", "to": "2026-12-31", "limit": 50},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["notify_ok"] == 3
    assert data["notify_failed"] == 0

    recent = data["recent"]
    assert len(recent) == 5
    assert [r["type"] for r in recent] == [
        "tv_unreachable",
        "popup_notify",
        "popup_cancel",
        "popup_notify",
        "popup_notify",
    ]
    assert recent[0]["ts"] == "2026-12-31 12:30:00"

    resp_limited = auth_client.get(
        "/api/reports/tv",
        params={"from": "2026-12-31", "to": "2026-12-31", "limit": 2},
    )
    assert resp_limited.status_code == 200
    assert len(resp_limited.json()["recent"]) == 2
