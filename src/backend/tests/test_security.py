"""Security verification tests for CCTV Dashboard Phase 1 (read-only)."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.db import get_conn
from app.routers import status as status_router
from app.routers import tv as tv_router
from tests.conftest import MINIMAL_JPEG

REPO_ROOT = Path(__file__).resolve().parents[3]
REAL_FRONTEND_DIR = REPO_ROOT / "src" / "frontend"

FORBIDDEN_SECRET_KEYS = frozenset(
    {
        "embedding",
        "password_hash",
        "session_secret",
        "secret",
        "bot_token",
        "api_key",
        "token",
    }
)

PROTECTED_ENDPOINTS: list[tuple[str, str]] = [
    ("GET", "/api/me"),
    ("POST", "/api/logout"),
    ("GET", "/api/status"),
    ("GET", "/api/events"),
    ("GET", "/api/events/1"),
    ("GET", "/api/events/1/photo"),
    ("GET", "/api/events/1/capture"),
    ("GET", "/api/persons"),
    ("GET", "/api/persons/1"),
    ("GET", "/api/faces/1/thumb"),
    ("GET", "/api/strangers"),
    ("GET", "/api/strangers/1/photo"),
    ("GET", "/api/reports/summary"),
    ("GET", "/api/reports/daily"),
    ("GET", "/api/reports/tv"),
    ("GET", "/api/logs/service"),
    ("GET", "/api/logs/motion"),
    ("GET", "/api/logs/tv"),
    ("GET", "/api/logs/metrics"),
    ("GET", "/api/logs/guard"),
    ("GET", "/api/tv/state"),
    ("GET", "/api/snapshot.jpg"),
    ("GET", "/api/settings/current"),
]


def _walk_forbidden_keys(payload: Any, path: str = "$") -> None:
    if isinstance(payload, dict):
        for key, value in payload.items():
            assert str(key).lower() not in FORBIDDEN_SECRET_KEYS, (
                f"Forbidden key {key!r} found at {path}"
            )
            _walk_forbidden_keys(value, f"{path}.{key}")
    elif isinstance(payload, list):
        for idx, item in enumerate(payload):
            _walk_forbidden_keys(item, f"{path}[{idx}]")


@pytest.mark.parametrize(("method", "path"), PROTECTED_ENDPOINTS)
def test_auth_wall_all_protected_endpoints(
    client: TestClient,
    method: str,
    path: str,
) -> None:
    """Every protected /api/* endpoint must reject unauthenticated requests with 401."""
    resp = client.request(method, path)
    assert resp.status_code == 401, f"{method} {path} returned {resp.status_code}"
    assert resp.json() == {"detail": "not authenticated"}


def test_login_rate_limit_enforced(client: TestClient) -> None:
    """Repeated login attempts from the same IP must be rate-limited with 429."""
    for _ in range(5):
        resp = client.post("/api/login", json={"password": "wrong-password"})
        assert resp.status_code == 401
    limited = client.post("/api/login", json={"password": "wrong-password"})
    assert limited.status_code == 429
    assert limited.json() == {"detail": "too many login attempts"}


def test_security_headers_on_api_and_static_responses(
    client: TestClient,
    auth_client: TestClient,
) -> None:
    """Security headers must be present on public API, auth API, and static responses."""
    for resp in (
        client.get("/api/health"),
        auth_client.get("/api/me"),
        client.get("/"),
        client.get("/app.css"),
    ):
        assert resp.headers.get("x-content-type-options") == "nosniff"
        assert resp.headers.get("x-frame-options") == "DENY"
        csp = resp.headers.get("content-security-policy", "")
        assert "default-src 'self'" in csp
        assert resp.headers.get("referrer-policy") == "no-referrer"


def test_path_traversal_and_symlink_escapes_blocked(
    auth_client: TestClient,
    fixture_env: dict[str, Any],
    tmp_path: Path,
) -> None:
    """Crafted DB paths and symlinks escaping configured roots must return 404."""
    captures_dir: Path = fixture_env["captures_dir"]
    outside_img = tmp_path / "secret.jpg"
    outside_img.write_bytes(MINIMAL_JPEG)

    escape_link = captures_dir / "escape_link.jpg"
    escape_link.symlink_to(outside_img)

    conn = sqlite3.connect(fixture_env["db_path"])
    try:
        conn.execute(
            "UPDATE events SET photo_path = ?, capture_path = ? WHERE id = 1",
            ("/etc/hosts", "../secret.jpg"),
        )
        conn.execute(
            "UPDATE events SET photo_path = ?, capture_path = ? WHERE id = 2",
            (str(escape_link), str(outside_img)),
        )
        conn.commit()
    finally:
        conn.close()

    # Event photo/capture traversal & symlink escapes
    assert auth_client.get("/api/events/1/photo").status_code == 404
    assert auth_client.get("/api/events/1/capture").status_code == 404
    assert auth_client.get("/api/events/2/photo").status_code == 404
    assert auth_client.get("/api/events/2/capture").status_code == 404

    # Face thumb points to event 1 photo_path (/etc/hosts)
    assert auth_client.get("/api/faces/1/thumb").status_code == 404

    # Stranger 1 photo points to event 2 photo_path (escape symlink)
    assert auth_client.get("/api/strangers/1/photo").status_code == 404

    # Log symlink escape and unknown log source
    outside_log = tmp_path / "outside.log"
    outside_log.write_text("SECRET_TOKEN=should_not_leak\n", encoding="utf-8")
    guard_link: Path = fixture_env["motion_logs_dir"] / "bitrate_guard.log"
    guard_link.symlink_to(outside_log)

    log_escape_resp = auth_client.get("/api/logs/guard")
    assert log_escape_resp.status_code == 404
    assert "should_not_leak" not in log_escape_resp.text

    assert auth_client.get("/api/logs/unknown-source").status_code == 404


def test_pagination_and_log_line_clamps(
    auth_client: TestClient,
    fixture_env: dict[str, Any],
) -> None:
    """Server must clamp oversized pagination limits and log tail counts."""
    ev_resp = auth_client.get(
        "/api/events",
        params={"from": "2026-12-31 00:00:00", "to": "2026-12-31 23:59:59", "limit": 999},
    )
    assert ev_resp.status_code == 200
    assert ev_resp.json()["limit"] <= 200

    # Seed 250 TV events to verify /api/reports/tv clamps limit=999 to <= 200.
    tv_log: Path = fixture_env["motion_logs_dir"] / "tv_events.jsonl"
    lines = [
        f'{{"type":"popup_notify","group":"teman","duration":10,"code":200,"ts":"2026-12-31 10:{i // 60:02d}:{i % 60:02d}"}}'
        for i in range(250)
    ]
    tv_log.write_text("\n".join(lines) + "\n", encoding="utf-8")

    tv_rep = auth_client.get(
        "/api/reports/tv",
        params={"from": "2026-12-31 00:00:00", "to": "2026-12-31 23:59:59", "limit": 999},
    )
    assert tv_rep.status_code == 200
    assert len(tv_rep.json()["recent"]) <= 200

    # Seed 1200 service lines to verify /api/logs/service clamps lines=5000 to <= 1000.
    service_log: Path = fixture_env["bot_logs_dir"] / "service.jsonl"
    svc_lines = [
        f'{{"type":"tick","i":{i},"ts":"2026-12-31 11:00:00"}}' for i in range(1200)
    ]
    service_log.write_text("\n".join(svc_lines) + "\n", encoding="utf-8")

    log_resp = auth_client.get("/api/logs/service", params={"lines": 5000})
    assert log_resp.status_code == 200
    assert log_resp.json()["count"] <= 1000
    assert len(log_resp.json()["lines"]) <= 1000
    assert log_resp.json()["truncated"] is True


def test_no_sensitive_keys_leaked_in_json_payloads(
    auth_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Walk JSON payloads from all data endpoints and verify zero secret/embedding keys."""
    monkeypatch.setattr(status_router, "query_systemd_units", lambda *a, **kw: [])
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
            "error": "offline",
        },
    )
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
            "error": "offline",
        },
    )

    urls = (
        "/api/status",
        "/api/events?from=2026-12-31%2000:00:00&to=2026-12-31%2023:59:59",
        "/api/events/1",
        "/api/persons",
        "/api/persons/1",
        "/api/persons/2",
        "/api/strangers?include_named=true",
        "/api/reports/summary?from=2026-12-31%2000:00:00&to=2026-12-31%2023:59:59",
        "/api/reports/daily?days=14",
        "/api/reports/tv?from=2026-12-31%2000:00:00&to=2026-12-31%2023:59:59",
        "/api/settings/current",
        "/api/tv/state",
    )
    for url in urls:
        resp = auth_client.get(url)
        assert resp.status_code == 200, f"{url} returned {resp.status_code}"
        _walk_forbidden_keys(resp.json(), path=url)


def test_sqlite_get_conn_is_strictly_read_only(fixture_env: dict[str, Any]) -> None:
    """app.db.get_conn() must reject INSERT, UPDATE, and DELETE with OperationalError."""
    conn = get_conn(fixture_env["db_path"])
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("INSERT INTO meta(key, value) VALUES ('rw_test', '1')")
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("UPDATE events SET confirm_status = 'confirmed' WHERE id = 1")
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM events WHERE id = 1")
    finally:
        conn.close()


def test_frontend_static_security_audit() -> None:
    """Frontend source must have no external URLs, inline scripts, or inline on*= handlers."""
    assert REAL_FRONTEND_DIR.is_dir()
    allowed_ns = "http://www.w3.org/2000/svg"
    external_attr_re = re.compile(
        r"""(?:src|href)\s*=\s*["']\s*(?:https?:)?//|url\(\s*["']?\s*(?:https?:)?//""",
        re.IGNORECASE,
    )
    raw_http_re = re.compile(r"https?://[^\s\"')<>]+", re.IGNORECASE)
    inline_script_re = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>", re.IGNORECASE)
    inline_handler_re = re.compile(r"""\bon[a-z]+\s*=\s*["']""", re.IGNORECASE)

    files = [
        p
        for p in REAL_FRONTEND_DIR.rglob("*")
        if p.is_file() and p.suffix.lower() in {".html", ".css", ".js", ".svg"}
    ]
    assert files, "No frontend source files found"

    for file_path in files:
        content = file_path.read_text(encoding="utf-8")
        rel = file_path.relative_to(REPO_ROOT)

        assert not external_attr_re.search(content), f"External src/href/url in {rel}"
        for match in raw_http_re.findall(content):
            assert match == allowed_ns, f"External URL {match!r} found in {rel}"

        if file_path.suffix.lower() == ".html":
            assert not inline_script_re.search(content), f"Inline <script> in {rel}"
            assert not inline_handler_re.search(content), f"Inline on*= handler in {rel}"
        elif file_path.suffix.lower() == ".svg":
            assert not inline_script_re.search(content), f"Inline <script> in {rel}"
            assert not inline_handler_re.search(content), f"Inline on*= handler in {rel}"
