"""End-to-end integration tests for the read-only CCTV Dashboard (Phase 1).

Exercises the complete API and real static frontend flow against synthetic
fixtures from ``docs/reference/fixtures/`` with all upstream LAN/systemd calls
mocked so zero external network calls occur.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import load_settings
from app.main import create_app
from app.routers import status as status_router
from app.routers import tv as tv_router
from app.upstream import UpstreamError
from tests.conftest import MINIMAL_JPEG

REPO_ROOT = Path(__file__).resolve().parents[3]
REAL_FRONTEND_DIR = REPO_ROOT / "src" / "frontend"
WIB_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
ASSET_ATTR_RE = re.compile(r"""(?:src|href)=["'](/[^"']+)["']""")

MOCK_SERVICES = [
    {"name": "cctv-bot.service", "active": True, "sub": "running"},
    {"name": "cctv-motion.service", "active": True, "sub": "running"},
    {"name": "cctv-go2rtc.service", "active": True, "sub": "running"},
    {"name": "cctv-bitrate-guard.timer", "active": True, "sub": "waiting"},
    {"name": "cctv-bot-backup.timer", "active": True, "sub": "waiting"},
]


def _make_integration_client(fixture_env: dict[str, Any]) -> TestClient:
    env = dict(fixture_env["env"])
    env["CCTV_DASH_FRONTEND_DIR"] = str(REAL_FRONTEND_DIR)
    return TestClient(create_app(load_settings(env)))


def test_full_end_to_end_flow(
    fixture_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Walk health -> login -> all read-only API routes -> real frontend -> logout."""
    tv_fixture = fixture_env["tv_state"]

    # Mock all upstream calls so zero network or systemctl access happens.
    monkeypatch.setattr(status_router, "query_systemd_units", lambda *a, **kw: MOCK_SERVICES)
    reachable_tv = {
        "reachable": True,
        "screenOn": tv_fixture["screenOn"],
        "dreaming": tv_fixture["dreaming"],
        "visible": tv_fixture["visible"],
        "popupsShown": tv_fixture["popupsShown"],
        "device": tv_fixture["device"],
        "last_popup": tv_fixture["lastPopup"],
        "error": None,
    }
    monkeypatch.setattr(status_router, "fetch_pipup_state", lambda *a, **kw: reachable_tv)
    monkeypatch.setattr(tv_router, "fetch_pipup_state", lambda *a, **kw: reachable_tv)
    monkeypatch.setattr(
        tv_router,
        "fetch_snapshot_bytes",
        lambda *a, **kw: (MINIMAL_JPEG, "image/jpeg"),
    )

    # Ensure a non-empty guard log exists for the 5-source check.
    guard_log: Path = fixture_env["motion_logs_dir"] / "bitrate_guard.log"
    guard_log.write_text(
        "2026-12-31 09:00:00 ok bitrate=4096\n"
        "2026-12-31 09:05:00 reapplied bitrate=4096\n",
        encoding="utf-8",
    )

    client = _make_integration_client(fixture_env)

    # 1. Health (unauthenticated)
    health_resp = client.get("/api/health")
    assert health_resp.status_code == 200
    health_body = health_resp.json()
    assert health_body["status"] == "ok"
    assert WIB_RE.match(health_body["time"])

    # 2. Login -> Me -> Status
    login_resp = client.post("/api/login", json={"password": fixture_env["password"]})
    assert login_resp.status_code == 204
    session_cookie = client.cookies.get("cctv_session")
    assert session_cookie

    me_resp = client.get("/api/me")
    assert me_resp.status_code == 200
    assert me_resp.json() == {"authenticated": True, "user": "admin"}

    status_resp = client.get("/api/status")
    assert status_resp.status_code == 200
    status_body = status_resp.json()
    assert WIB_RE.match(status_body["generated_at"])
    assert status_body["services"] == MOCK_SERVICES
    assert set(status_body["host"].keys()) == {
        "load1",
        "mem_used_pct",
        "mem_avail_mb",
        "disk_free_gb",
    }
    assert status_body["bot"]["events"] == 4
    assert status_body["bot"]["mode"] == "presence"
    assert status_body["tv"] == {
        "reachable": True,
        "screenOn": True,
        "dreaming": True,
        "visible": False,
        "popupsShown": 129,
    }
    assert status_body["events_total"] == 4
    assert status_body["persons_total"] == 2
    assert status_body["faces_total"] == 3
    assert status_body["strangers_total"] == 1

    # 3. Events (filters, pagination, detail, photo, capture, 404)
    day_range = {"from": "2026-12-31 00:00:00", "to": "2026-12-31 23:59:59"}
    ev_all = client.get("/api/events", params=day_range)
    assert ev_all.status_code == 200
    assert ev_all.json()["total"] == 4
    assert [i["id"] for i in ev_all.json()["items"]] == [4, 3, 2, 1]

    ev_known = client.get("/api/events", params={**day_range, "status": "known"})
    assert [i["id"] for i in ev_known.json()["items"]] == [1]

    ev_q = client.get("/api/events", params={**day_range, "q": "tamu-01"})
    assert [i["id"] for i in ev_q.json()["items"]] == [4, 3, 2]

    ev_page = client.get("/api/events", params={**day_range, "limit": 2, "offset": 1})
    assert ev_page.json()["total"] == 4
    assert ev_page.json()["limit"] == 2
    assert ev_page.json()["offset"] == 1
    assert [i["id"] for i in ev_page.json()["items"]] == [3, 2]

    ev1 = client.get("/api/events/1")
    assert ev1.status_code == 200
    ev1_body = ev1.json()
    assert ev1_body["photo_url"] == "/api/events/1/photo"
    assert ev1_body["capture_url"] == "/api/events/1/capture"

    photo_resp = client.get("/api/events/1/photo")
    assert photo_resp.status_code == 200
    assert photo_resp.headers["content-type"].startswith("image/jpeg")
    assert photo_resp.content.startswith(b"\xff\xd8")

    capture_resp = client.get("/api/events/1/capture")
    assert capture_resp.status_code == 200
    assert capture_resp.headers["content-type"].startswith("image/jpeg")
    assert capture_resp.content.startswith(b"\xff\xd8")

    assert client.get("/api/events/999").status_code == 404

    # 4. Persons & face thumb (including legacy JSON quality score on person 2)
    persons_resp = client.get("/api/persons")
    assert persons_resp.status_code == 200
    assert [p["name"] for p in persons_resp.json()["items"]] == ["Alice", "Bob"]

    p1 = client.get("/api/persons/1")
    assert p1.status_code == 200
    assert p1.json()["person"]["name"] == "Alice"
    assert len(p1.json()["faces"]) == 2

    p2 = client.get("/api/persons/2")
    assert p2.status_code == 200
    assert p2.json()["person"]["name"] == "Bob"
    assert p2.json()["faces"][0]["quality_score"] == pytest.approx(0.8)

    face_thumb = client.get("/api/faces/1/thumb")
    assert face_thumb.status_code == 200
    assert face_thumb.headers["content-type"].startswith("image/jpeg")
    assert face_thumb.content.startswith(b"\xff\xd8")

    # 5. Strangers & photo
    strangers_resp = client.get("/api/strangers")
    assert strangers_resp.status_code == 200
    strangers = strangers_resp.json()["items"]
    assert len(strangers) == 1
    assert strangers[0]["label"] == "tamu-01"
    assert strangers[0]["thumb_url"] == "/api/strangers/1/photo"

    stranger_photo = client.get("/api/strangers/1/photo")
    assert stranger_photo.status_code == 200
    assert stranger_photo.headers["content-type"].startswith("image/jpeg")
    assert stranger_photo.content.startswith(b"\xff\xd8")

    # 6. Reports (exact numbers from docs/reference/fixtures/README.md)
    summary_resp = client.get(
        "/api/reports/summary?from=2026-12-31%2000:00:00&to=2026-12-31%2023:59:59"
    )
    assert summary_resp.status_code == 200
    summary = summary_resp.json()
    assert summary["events"] == 4
    assert summary["sent"] == 2
    assert summary["suppressed"] == 2
    assert summary["known"] == 1
    assert summary["suggest"] == 1
    assert summary["unknown"] == 2
    assert summary["confirmed"] == 0
    assert summary["enrolled"] == 1
    assert summary["tv"]["notify_ok"] == 3
    assert summary["tv"]["notify_failed"] == 0
    assert summary["tv"]["first_frame_avg_ms"] == 850
    assert summary["tv"]["first_frame_samples"] == 2
    assert summary["by_day"] == [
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

    daily_resp = client.get("/api/reports/daily?days=14")
    assert daily_resp.status_code == 200
    assert len(daily_resp.json()["days"]) == 14

    tv_rep = client.get(
        "/api/reports/tv",
        params={"from": "2026-12-31 00:00:00", "to": "2026-12-31 23:59:59"},
    )
    assert tv_rep.status_code == 200
    assert tv_rep.json()["notify_ok"] == 3
    assert tv_rep.json()["notify_failed"] == 0
    assert len(tv_rep.json()["recent"]) >= 1

    # 7. Logs for all 5 whitelisted sources
    for source, expected_count in (
        ("service", 8),
        ("motion", 8),
        ("tv", 8),
        ("metrics", 4),
        ("guard", 2),
    ):
        log_resp = client.get(f"/api/logs/{source}")
        assert log_resp.status_code == 200
        log_body = log_resp.json()
        assert log_body["source"] == source
        assert log_body["count"] == expected_count
        assert len(log_body["lines"]) == expected_count

    # 8. TV state (reachable) & snapshot.jpg (200 + Cache-Control: no-store)
    tv_state_resp = client.get("/api/tv/state")
    assert tv_state_resp.status_code == 200
    assert tv_state_resp.json()["reachable"] is True
    assert tv_state_resp.json()["popupsShown"] == 129

    snap_resp = client.get("/api/snapshot.jpg")
    assert snap_resp.status_code == 200
    assert snap_resp.headers["content-type"].startswith("image/jpeg")
    assert snap_resp.headers["cache-control"] == "no-store"
    assert snap_resp.content == MINIMAL_JPEG

    # 9. Settings current (read_only: true)
    settings_resp = client.get("/api/settings/current")
    assert settings_resp.status_code == 200
    assert settings_resp.json()["read_only"] is True

    # 10. Real frontend static serving & unknown /api/* returns JSON 404
    index_resp = client.get("/")
    assert index_resp.status_code == 200
    assert "text/html" in index_resp.headers["content-type"]
    referenced_assets = ASSET_ATTR_RE.findall(index_resp.text)
    assert "/css/app.css" in referenced_assets
    assert "/js/app.js" in referenced_assets
    for asset_path in referenced_assets:
        asset_resp = client.get(asset_path)
        assert asset_resp.status_code == 200, f"Missing referenced asset: {asset_path}"

    unknown_api = client.get("/api/does-not-exist")
    assert unknown_api.status_code == 404
    assert unknown_api.headers["content-type"].startswith("application/json")
    assert unknown_api.json() == {"detail": "not found"}

    # 11. Logout -> verify old cookie is rejected with 401
    logout_resp = client.post("/api/logout")
    assert logout_resp.status_code == 204
    reused = client.get("/api/me", headers={"Cookie": f"cctv_session={session_cookie}"})
    assert reused.status_code == 401
    assert reused.json() == {"detail": "not authenticated"}


def test_upstream_degradation_tv_and_snapshot(
    fixture_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify /api/tv/state degrades to 200 reachable:false and /api/snapshot.jpg returns 502."""
    monkeypatch.setattr(
        tv_router,
        "fetch_pipup_state",
        lambda *a, **kw: {
            "reachable": False,
            "screenOn": None,
            "dreaming": None,
            "visible": None,
            "popupsShown": None,
            "device": None,
            "last_popup": None,
            "error": "connection refused",
        },
    )

    def _raise_upstream(*a: Any, **kw: Any) -> tuple[bytes, str]:
        raise UpstreamError("upstream timeout")

    monkeypatch.setattr(tv_router, "fetch_snapshot_bytes", _raise_upstream)

    client = _make_integration_client(fixture_env)
    assert client.post("/api/login", json={"password": fixture_env["password"]}).status_code == 204

    tv_resp = client.get("/api/tv/state")
    assert tv_resp.status_code == 200
    assert tv_resp.json()["reachable"] is False
    assert tv_resp.json()["error"] == "connection refused"

    snap_resp = client.get("/api/snapshot.jpg")
    assert snap_resp.status_code == 502
    assert "upstream timeout" in snap_resp.json()["detail"]
