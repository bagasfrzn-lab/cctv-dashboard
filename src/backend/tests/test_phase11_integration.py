"""Phase 1.1 end-to-end integration tests and static frontend audits."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import load_settings
from app.main import create_app
from app.routers import live as live_router
from app.routers import status as status_router
from app.routers import tv as tv_router
from app.upstream import UpstreamError
from tests.conftest import MINIMAL_JPEG

REPO_ROOT = Path(__file__).resolve().parents[3]
REAL_FRONTEND_DIR = REPO_ROOT / "src" / "frontend"

EXPECTED_SETTING_KEYS = {
    # face
    "KNOWN_SIM",
    "KNOWN_MARGIN",
    "AUTO_LEARN_SIM",
    "AUTO_LEARN_MARGIN",
    "SUGGEST_LOW",
    "SUGGEST_MARGIN",
    "AUTO_TEMPLATE_MAX",
    "TEMPLATE_DEDUPE_SIM",
    "AUTOQ_FRONTAL",
    "AUTOQ_SHARP",
    # notifications
    "UNKNOWN_REPEAT",
    "UNKNOWN_SCORE_JUMP",
    "KNOWN_REPEAT",
    "SUGGEST_REPEAT",
    # visits
    "STILL_TIMEOUT_UNKNOWN",
    "STILL_TIMEOUT_KNOWN",
    # tv
    "PERSIST_POLL",
    "PERSIST_EMPTY_STOP",
    "COOLDOWN",
    "QUIET_HOURS",
    "POPUP_W",
    "POPUP_H",
    "POPUP_TITLE_SIZE",
    "POPUP_CORNER_RADIUS",
    # capture
    "PRESENCE_LINGER",
    "MAX_FACES_PER_WINDOW",
    "CAPTURE_MODE",
    # detection
    "YOLO_CONF",
    "MIN_RATIO",
    "DEBOUNCE_FRAMES",
    "LIVE_YOLO_GAP",
    "ROI",
    # storage
    "RETENTION_DAYS",
    "STRANGER_RETENTION_DAYS",
}

REQUIRED_SETTING_TEXT_FIELDS = (
    "label_en",
    "label_id",
    "description_en",
    "description_id",
    "effect_low_en",
    "effect_low_id",
    "effect_high_en",
    "effect_high_id",
)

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


def _build_client(
    fixture_env: dict[str, Any],
    *,
    frontend_dir: Path | None = None,
    boxes_path: Path | None = None,
    motion_url: str = "http://127.0.0.1:19997",
    authenticate: bool = True,
) -> TestClient:
    env = dict(fixture_env["env"])
    if frontend_dir is not None:
        env["CCTV_DASH_FRONTEND_DIR"] = str(frontend_dir)
    if boxes_path is not None:
        env["CCTV_DASH_LIVE_BOXES"] = str(boxes_path)
    env["CCTV_DASH_MOTION_URL"] = motion_url
    app = create_app(load_settings(env))
    tc = TestClient(app)
    if authenticate:
        resp = tc.post("/api/login", json={"password": fixture_env["password"]})
        assert resp.status_code == 204
    return tc


def _parse_locale_keys(file_path: Path) -> set[str]:
    """Parse exported object keys from an ES-module locale file via node or regex."""
    node = shutil.which("node")
    if node:
        script = (
            "import(process.argv[1]).then(m => {"
            "  console.log(JSON.stringify(Object.keys(m.default || {})));"
            "}).catch(err => { console.error(err); process.exit(1); });"
        )
        proc = subprocess.run(
            [node, "--input-type=module", "-e", script, file_path.resolve().as_uri()],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"node failed for {file_path}: {proc.stderr}"
        keys = json.loads(proc.stdout)
        assert isinstance(keys, list)
        return set(keys)

    text = file_path.read_text(encoding="utf-8")
    return set(re.findall(r'"([^"]+)"\s*:', text))


@pytest.mark.parametrize(
    "path",
    (
        "/api/live/mjpeg",
        "/api/live/boxes",
        "/api/settings/current",
    ),
)
def test_phase11_auth_wall(client: TestClient, path: str) -> None:
    """New Phase 1.1 routes and settings endpoint require a valid session cookie."""
    resp = client.get(path)
    assert resp.status_code == 401
    assert resp.json() == {"detail": "not authenticated"}


def test_live_boxes_lifecycle_and_throttled_ping(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Integration check for /api/live/boxes: fresh, stale, missing, malformed, and ping throttle."""
    ping_calls: list[tuple[str, int, float]] = []

    async def fake_ping(url: str, ttl: int = 15, timeout: float = 1.0) -> bool:
        ping_calls.append((url, ttl, timeout))
        return True

    monkeypatch.setattr(live_router, "ping_motion_live", fake_ping)

    boxes_path = tmp_path / "live_boxes.json"

    # 1. Missing file -> live=False, null ts/age_ms
    tc = _build_client(fixture_env, boxes_path=boxes_path)
    missing = tc.get("/api/live/boxes")
    assert missing.status_code == 200
    assert missing.json() == {
        "ts": None,
        "age_ms": None,
        "live": False,
        "boxes": [],
        "motion_reachable": False,
    }
    assert len(ping_calls) == 1
    assert ping_calls[0][0] == "http://127.0.0.1:19997"
    assert ping_calls[0][1] == 15

    # 2. Fresh payload (within 2500 ms) -> live=True with boxes; ping stays throttled
    now_ts = time.time()
    boxes_path.write_text(
        json.dumps(
            {
                "ts": now_ts,
                "ts_wib": "2026-12-31 18:10:00",
                "boxes": [
                    {
                        "x1": 0.52,
                        "y1": 0.24,
                        "x2": 0.68,
                        "y2": 0.72,
                        "score": 0.93,
                        "in_roi": 0.42,
                        "px_h": 173,
                    }
                ],
                "yolo_ms": 102.4,
            }
        ),
        encoding="utf-8",
    )
    fresh = tc.get("/api/live/boxes")
    assert fresh.status_code == 200
    fresh_data = fresh.json()
    assert fresh_data["live"] is True
    assert 0 <= fresh_data["age_ms"] <= 2500
    assert fresh_data["motion_reachable"] is True
    assert len(fresh_data["boxes"]) == 1
    assert fresh_data["boxes"][0]["score"] == 0.93
    assert len(ping_calls) == 1  # Throttled within 5 s window

    # 3. Stale payload (> 2500 ms) -> live=False, boxes=[]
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
                        "y2": 0.8,
                        "score": 0.81,
                        "in_roi": 0.3,
                        "px_h": 110,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    stale = tc.get("/api/live/boxes")
    assert stale.status_code == 200
    stale_data = stale.json()
    assert stale_data["live"] is False
    assert stale_data["boxes"] == []
    assert stale_data["age_ms"] > 2500
    assert len(ping_calls) == 1

    # 4. Malformed JSON -> graceful 200 with live=False
    boxes_path.write_text("{corrupt-json", encoding="utf-8")
    malformed = tc.get("/api/live/boxes")
    assert malformed.status_code == 200
    assert malformed.json() == {
        "ts": None,
        "age_ms": None,
        "live": False,
        "boxes": [],
        "motion_reachable": False,
    }
    assert len(ping_calls) == 1


def test_live_mjpeg_streaming_and_upstream_failure(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Integration check for /api/live/mjpeg streaming 200 and 502 on upstream failure."""
    frame = (
        b"--frame\r\n"
        b"Content-Type: image/jpeg\r\n\r\n"
        + MINIMAL_JPEG
        + b"\r\n"
    )
    closed = {"done": False}

    async def fake_stream_ok(
        motion_url: str,
        connect_timeout: float = 3.0,
        read_timeout: float = 15.0,
    ) -> tuple[str, AsyncIterator[bytes]]:
        assert motion_url == "http://127.0.0.1:19997"

        async def _gen() -> AsyncIterator[bytes]:
            try:
                yield frame
                yield frame
            finally:
                closed["done"] = True

        return "multipart/x-mixed-replace; boundary=frame", _gen()

    monkeypatch.setattr(live_router, "open_mjpeg_stream", fake_stream_ok)
    tc = _build_client(fixture_env, boxes_path=tmp_path / "live_boxes.json")

    resp = tc.get("/api/live/mjpeg")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("multipart/x-mixed-replace")
    assert resp.headers.get("cache-control") == "no-store"
    assert resp.headers.get("x-accel-buffering") == "no"
    assert resp.content == frame * 2
    assert closed["done"] is True

    async def fake_stream_fail(
        motion_url: str,
        connect_timeout: float = 3.0,
        read_timeout: float = 15.0,
    ) -> tuple[str, AsyncIterator[bytes]]:
        raise UpstreamError("motion unreachable")

    monkeypatch.setattr(live_router, "open_mjpeg_stream", fake_stream_fail)
    err_resp = tc.get("/api/live/mjpeg")
    assert err_resp.status_code == 502
    assert err_resp.json() == {"detail": "live stream unavailable"}


def test_settings_current_full_phase11_schema(auth_client: TestClient) -> None:
    """Validate all 34 settings, bilingual fields, bounds, CAPTURE_MODE, ROI, and no secrets."""
    resp = auth_client.get("/api/settings/current")
    assert resp.status_code == 200
    body = resp.json()

    assert body["read_only"] is True
    _walk_forbidden_keys(body, path="/api/settings/current")

    items = body.get("settings")
    assert isinstance(items, list)
    assert len(items) == 34

    keys = [item["key"] for item in items]
    assert len(keys) == len(set(keys))
    assert set(keys) == EXPECTED_SETTING_KEYS

    by_key = {item["key"]: item for item in items}
    for item in items:
        key = item["key"]
        for field in REQUIRED_SETTING_TEXT_FIELDS:
            val = item.get(field)
            assert isinstance(val, str) and val.strip(), f"{key}: missing {field}"

        if item["type"] in {"number", "time", "count"}:
            assert item["min"] < item["max"], f"{key}: expected min < max"
            assert item["min"] <= item["current"] <= item["max"], (
                f"{key}: current {item['current']} outside [{item['min']}, {item['max']}]"
            )

    capture_mode = by_key["CAPTURE_MODE"]
    assert capture_mode["type"] == "select"
    assert [opt["value"] for opt in capture_mode["options"]] == ["presence", "window"]

    roi = by_key["ROI"]
    assert roi["type"] == "polygon"
    assert isinstance(roi["value"], list) and len(roi["value"]) == 4
    for pt in roi["value"]:
        assert isinstance(pt, list) and len(pt) == 2
        assert 0.0 <= pt[0] <= 1.0 and 0.0 <= pt[1] <= 1.0


def test_phase1_endpoints_regression(
    auth_client: TestClient,
    fixture_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Confirm core Phase 1 read-only endpoints remain intact alongside Phase 1.1."""
    def fake_pipup(url: str, timeout: float = 2.0) -> dict[str, Any]:
        return dict(fixture_env["tv_state"])

    def fake_snapshot(url: str, timeout: float = 3.0) -> tuple[bytes, str]:
        return MINIMAL_JPEG, "image/jpeg"

    def fake_systemd(
        units: tuple[str, ...] | list[str], timeout: float = 2.0
    ) -> list[dict[str, Any]]:
        return [{"name": unit, "active": True, "sub": "running"} for unit in units]

    monkeypatch.setattr(status_router, "fetch_pipup_state", fake_pipup)
    monkeypatch.setattr(status_router, "query_systemd_units", fake_systemd)
    monkeypatch.setattr(tv_router, "fetch_snapshot_bytes", fake_snapshot)

    health = auth_client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    for path in (
        "/api/status",
        "/api/events",
        "/api/persons",
        "/api/strangers",
        "/api/reports/summary",
        "/api/logs/service",
    ):
        resp = auth_client.get(path)
        assert resp.status_code == 200, f"{path} returned {resp.status_code}"
        _walk_forbidden_keys(resp.json(), path=path)

    snap = auth_client.get("/api/snapshot.jpg")
    assert snap.status_code == 200
    assert snap.headers["content-type"] == "image/jpeg"
    assert snap.content == MINIMAL_JPEG


def test_frontend_index_assets_and_locales_served(fixture_env: dict[str, Any]) -> None:
    """GET / serves real index.html (lang=en) and every referenced asset + locale returns 200."""
    tc = _build_client(fixture_env, frontend_dir=REAL_FRONTEND_DIR, authenticate=False)

    index_resp = tc.get("/")
    assert index_resp.status_code == 200
    html = index_resp.text
    assert re.search(r'<html[^>]*\blang="en"', html, re.IGNORECASE), (
        "index.html must declare lang=\"en\""
    )

    refs = re.findall(r"""(?:href|src)="(/[^"]+)" """, html) + re.findall(
        r"""(?:href|src)="(/[^"]+)"(?=[>\s/])""", html
    )
    asset_paths = sorted(
        {p for p in refs if p.startswith(("/css/", "/js/", "/assets/"))}
    )
    assert asset_paths, "No /css, /js, or /assets references found in index.html"

    required_modules = [
        "/js/i18n.js",
        "/js/locales/en.js",
        "/js/locales/id.js",
        "/js/locales/config.en.js",
        "/js/locales/config.id.js",
        "/js/locales/overview.en.js",
        "/js/locales/overview.id.js",
    ]
    for path in sorted(set(asset_paths + required_modules)):
        resp = tc.get(path)
        assert resp.status_code == 200, f"Asset {path} returned {resp.status_code}"


def test_frontend_i18n_key_parity() -> None:
    """Assert 100% EN/ID key parity across core, config, and overview locale modules."""
    locales_dir = REAL_FRONTEND_DIR / "js" / "locales"
    pairs = (
        ("en.js", "id.js"),
        ("config.en.js", "config.id.js"),
        ("overview.en.js", "overview.id.js"),
    )
    for en_name, id_name in pairs:
        en_keys = _parse_locale_keys(locales_dir / en_name)
        id_keys = _parse_locale_keys(locales_dir / id_name)
        assert en_keys, f"{en_name} produced no keys"
        assert id_keys, f"{id_name} produced no keys"
        only_en = sorted(en_keys - id_keys)
        only_id = sorted(id_keys - en_keys)
        assert not only_en and not only_id, (
            f"Locale mismatch between {en_name} and {id_name}: "
            f"only_en={only_en}, only_id={only_id}"
        )


def test_frontend_static_security_and_readonly_compliance() -> None:
    """Verify zero external URLs/inline scripts/handlers and strictly read-only config/api."""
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
    assert files

    for file_path in files:
        content = file_path.read_text(encoding="utf-8")
        rel = file_path.relative_to(REPO_ROOT)

        assert not external_attr_re.search(content), f"External src/href/url in {rel}"
        for match in raw_http_re.findall(content):
            assert match == allowed_ns, f"External URL {match!r} found in {rel}"

        if file_path.suffix.lower() in {".html", ".svg"}:
            assert not inline_script_re.search(content), f"Inline <script> in {rel}"
            assert not inline_handler_re.search(content), f"Inline on*= handler in {rel}"

    # Config.js uses range controls and disables non-editable/read-only controls
    config_js = (REAL_FRONTEND_DIR / "js" / "views" / "config.js").read_text(
        encoding="utf-8"
    )
    assert 'type: "range"' in config_js
    assert not re.search(r'\bmethod\s*:\s*["\'](?:POST|PUT|PATCH|DELETE)["\']', config_js, re.I)

    # Check api.js: only login/logout and CSRF-guarded helper functions use mutating methods
    api_js = (REAL_FRONTEND_DIR / "js" / "api.js").read_text(encoding="utf-8")
    mutating_methods = re.findall(
        r"""method\s*:\s*["'](POST|PUT|PATCH|DELETE)["']""",
        api_js,
        flags=re.IGNORECASE,
    )
    assert [m.upper() for m in mutating_methods] == [
        "POST",
        "PATCH",
        "DELETE",
        "POST",
        "POST",
    ], f"Unexpected mutating HTTP methods in api.js: {mutating_methods}"
    assert '"/api/login"' in api_js
    assert '"/api/logout"' in api_js
    assert '"X-CCTV-CSRF": "1"' in api_js
    assert 'postWithCsrf("/api/settings/apply"' in api_js
    assert 'postWithCsrf("/api/settings/rollback"' in api_js
