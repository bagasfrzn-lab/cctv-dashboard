"""Tests for auth, session revocation, rate limiting, security headers, health, and status."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.auth import generate_secret, hash_password, verify_password
from app.config import load_settings
from app.main import create_app
from app.routers import status as status_router

WIB_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")


def test_password_hash_and_verify() -> None:
    hashed = hash_password("s3cr3t-pw", iterations=1000)
    assert hashed.startswith("pbkdf2_sha256$1000$")
    assert verify_password("s3cr3t-pw", hashed) is True
    assert verify_password("wrong", hashed) is False
    assert verify_password("", hashed) is False
    assert verify_password("s3cr3t-pw", "invalid-format") is False


def test_generate_secret() -> None:
    secret = generate_secret(32)
    assert len(secret) == 64
    int(secret, 16)


def test_health_is_public_and_returns_wib_time(client: TestClient) -> None:
    resp = client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert WIB_RE.match(body["time"])


def test_security_headers_present(client: TestClient) -> None:
    resp = client.get("/api/health")
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"
    assert resp.headers["referrer-policy"] == "no-referrer"
    csp = resp.headers["content-security-policy"]
    assert "default-src 'self'" in csp
    assert "script-src 'self'" in csp


def test_protected_routes_require_auth(client: TestClient) -> None:
    for path in ("/api/me", "/api/status"):
        resp = client.get(path)
        assert resp.status_code == 401
        assert resp.json() == {"detail": "not authenticated"}


def test_login_success_sets_hardened_cookie(client: TestClient, fixture_env: dict[str, Any]) -> None:
    resp = client.post("/api/login", json={"password": fixture_env["password"]})
    assert resp.status_code == 204
    set_cookie = resp.headers.get("set-cookie", "")
    assert "cctv_session=" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "SameSite=strict" in set_cookie.lower().replace("samesite=strict", "SameSite=strict")
    assert "Path=/" in set_cookie

    me_resp = client.get("/api/me")
    assert me_resp.status_code == 200
    assert me_resp.json() == {"authenticated": True, "user": "admin"}


def test_login_wrong_and_empty_password_return_401(client: TestClient) -> None:
    for payload in ({"password": "wrong"}, {"password": ""}, {}):
        resp = client.post("/api/login", json=payload)
        assert resp.status_code == 401
        assert resp.json() == {"detail": "invalid credentials"}


def test_logout_revokes_session_cookie(client: TestClient, fixture_env: dict[str, Any]) -> None:
    login_resp = client.post("/api/login", json={"password": fixture_env["password"]})
    assert login_resp.status_code == 204
    old_token = client.cookies.get("cctv_session")
    assert old_token

    logout_resp = client.post("/api/logout")
    assert logout_resp.status_code == 204

    # Even if the old token is replayed explicitly, it must be rejected.
    replay_resp = client.get("/api/me", headers={"Cookie": f"cctv_session={old_token}"})
    assert replay_resp.status_code == 401
    assert replay_resp.json() == {"detail": "not authenticated"}


def test_login_rate_limit_429(client: TestClient) -> None:
    for _ in range(5):
        resp = client.post("/api/login", json={"password": "wrong"})
        assert resp.status_code == 401
    limited = client.post("/api/login", json={"password": "wrong"})
    assert limited.status_code == 429
    assert limited.json() == {"detail": "too many login attempts"}


def test_status_contract_shape_with_mocked_upstreams(
    auth_client: TestClient,
    fixture_env: dict[str, Any],
    monkeypatch: Any,
) -> None:
    mock_services = [
        {"name": "cctv-bot.service", "active": True, "sub": "running"},
        {"name": "cctv-motion.service", "active": True, "sub": "running"},
        {"name": "cctv-go2rtc.service", "active": True, "sub": "running"},
        {"name": "cctv-bitrate-guard.timer", "active": True, "sub": "waiting"},
        {"name": "cctv-bot-backup.timer", "active": True, "sub": "waiting"},
    ]
    tv = fixture_env["tv_state"]
    monkeypatch.setattr(status_router, "query_systemd_units", lambda *a, **kw: mock_services)
    monkeypatch.setattr(
        status_router,
        "fetch_pipup_state",
        lambda *a, **kw: {
            "reachable": True,
            "screenOn": tv["screenOn"],
            "dreaming": tv["dreaming"],
            "visible": tv["visible"],
            "popupsShown": tv["popupsShown"],
            "device": tv["device"],
            "last_popup": tv["lastPopup"],
            "error": None,
        },
    )

    resp = auth_client.get("/api/status")
    assert resp.status_code == 200
    body = resp.json()

    assert WIB_RE.match(body["generated_at"])
    assert body["services"] == mock_services
    assert set(body["host"].keys()) == {"load1", "mem_used_pct", "mem_avail_mb", "disk_free_gb"}
    assert body["bot"]["events"] == 4
    assert body["bot"]["mode"] == "presence"
    assert body["tv"] == {
        "reachable": True,
        "screenOn": True,
        "dreaming": True,
        "visible": False,
        "popupsShown": 129,
    }
    assert body["events_total"] == 4
    assert body["persons_total"] == 2
    assert body["faces_total"] == 3
    assert body["strangers_total"] == 1


def test_status_degrades_gracefully_when_upstreams_and_files_missing(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    env = {
        "CCTV_DASH_DB": str(tmp_path / "missing.sqlite"),
        "CCTV_DASH_CAPTURES": str(tmp_path / "missing_captures"),
        "CCTV_DASH_BOT_LOGS": str(tmp_path / "missing_bot_logs"),
        "CCTV_DASH_MOTION_LOGS": str(tmp_path / "missing_motion_logs"),
        "CCTV_DASH_MOTION_EVENTS": str(tmp_path / "missing_events.jsonl"),
        "CCTV_DASH_STATE": str(tmp_path / "missing_state"),
        "CCTV_DASH_AUTH_FILE": str(tmp_path / "missing_auth.env"),
        "CCTV_DASH_PASSWORD_HASH": hash_password("pw-ok", iterations=1000),
        "CCTV_DASH_SESSION_SECRET": generate_secret(32),
        "CCTV_DASH_FRONTEND_DIR": str(tmp_path / "missing_frontend"),
    }
    monkeypatch.setattr(
        status_router,
        "query_systemd_units",
        lambda *a, **kw: [{"name": "cctv-bot.service", "active": False, "sub": "unavailable"}],
    )
    monkeypatch.setattr(
        status_router,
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

    tc = TestClient(create_app(load_settings(env)))
    assert tc.post("/api/login", json={"password": "pw-ok"}).status_code == 204
    resp = tc.get("/api/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["bot"] is None
    assert body["tv"]["reachable"] is False
    assert body["events_total"] == 0
    assert body["persons_total"] == 0
    assert body["faces_total"] == 0
    assert body["strangers_total"] == 0


def test_unknown_api_route_returns_json_404(client: TestClient) -> None:
    resp = client.get("/api/does-not-exist")
    assert resp.status_code == 404
    assert resp.json() == {"detail": "not found"}


def test_spa_static_serving_and_fallback(client: TestClient) -> None:
    root_resp = client.get("/")
    assert root_resp.status_code == 200
    assert "CCTV Dashboard Test" in root_resp.text

    css_resp = client.get("/app.css")
    assert css_resp.status_code == 200
    assert "color: #fff;" in css_resp.text

    spa_resp = client.get("/events/123")
    assert spa_resp.status_code == 200
    assert "CCTV Dashboard Test" in spa_resp.text
