"""Phase 2D end-to-end integration tests & frontend static audit (T23).

Covers:
- Portable site profile (site.json) loading, derived paths/URLs, env override
  precedence, missing/corrupt fallback, and public GET /api/site contract.
- Add-on registry (GET /api/addons) auth wall, default popup_tv, and empty env.
- popup_tv add-on end-to-end lifecycle: auth wall (401), flag OFF (403),
  CSRF/Origin guards (403), full validation matrix (400 with errors list,
  persist duration_s forced to 0), 6 sequential saves verifying atomic 0600
  in 0700 dir, backup rotation capped at 5 files, audit JSONL newest-first,
  and pure preview rendering with zero network calls.
- Frontend Phase 2D static audit: add-on assets served with 200, dynamic site
  and add-on loading in app.js, CSRF-guarded helpers in api.js, 100% EN/ID key
  parity across all 6 locale pairs, zero deprecated Phase 1 labels, CSP safety,
  and node --check on all 28 frontend JS modules.
"""

from __future__ import annotations

import copy
import json
import re
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.addons.popup_tv import default_popup_config
from app.config import (
    DEFAULT_SITE_LANGUAGE,
    DEFAULT_SITE_NAME,
    DEFAULT_SITE_SUBTITLE_EN,
    DEFAULT_SITE_SUBTITLE_ID,
    load_settings,
)
from app.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[3]
REAL_FRONTEND_DIR = REPO_ROOT / "src" / "frontend"

CSRF_HEADER = {"X-CCTV-CSRF": "1"}


def _parse_locale_keys(path: Path) -> set[str]:
    """Extract all top-level string keys from a flat ES module locale dictionary."""
    text = path.read_text(encoding="utf-8")
    return set(re.findall(r'^\s*"([^"]+)"\s*:', text, flags=re.MULTILINE))


def _login(app: Any, password: str) -> TestClient:
    tc = TestClient(app)
    resp = tc.post("/api/login", json={"password": password})
    assert resp.status_code == 204
    return tc


def _build_popup_app(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    *,
    allow_addon_writes: bool = True,
    extra_env: dict[str, str] | None = None,
) -> tuple[Any, Any]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    env: dict[str, str] = {
        **fixture_env["env"],
        "CCTV_DASH_ALLOW_ADDON_WRITES": "1" if allow_addon_writes else "0",
        "CCTV_DASH_POPUP_CONFIG_FILE": str(tmp_path / "cfg" / "popup.json"),
        "CCTV_DASH_POPUP_AUDIT_FILE": str(tmp_path / "cfg" / "popup_audit.jsonl"),
        "CCTV_DASH_POPUP_BACKUP_DIR": str(tmp_path / "cfg" / "popup.backups"),
        "CCTV_DASH_MOTION_URL": "http://10.99.0.10:8099",
        "CCTV_DASH_PIPUP_URL": "http://10.99.0.31:7979",
        "CCTV_DASH_SITE_NAME": "Parents House",
        "CCTV_DASH_SITE_LANGUAGE": "en",
    }
    if extra_env:
        env.update(extra_env)
    settings = load_settings(env)
    return create_app(settings), settings


# ---------------------------------------------------------------------------
# Site Profile & Precedence End-to-End Tests
# ---------------------------------------------------------------------------


def test_site_profile_derives_paths_urls_and_env_overrides(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    site_file = tmp_path / "site.json"
    site_data = {
        "version": 1,
        "site": {
            "name": "Parents Home",
            "subtitle_en": "Front Gate · Local",
            "subtitle_id": "Gerbang Depan · Lokal",
            "timezone": "Asia/Makassar",
            "utc_offset_hours": 8,
            "language": "id",
        },
        "urls": {
            "motion": "http://10.50.0.10:8099",
            "snapshot": "http://10.50.0.10:8099/custom.jpg",
            "go2rtc": "http://10.50.0.10:1984",
            "pipup": "http://10.50.0.31:7979",
            "camera_onvif": "http://10.50.0.41:8000/onvif/",
            "camera_host": "10.50.0.41",
            "camera_rtsp_port": 8554,
        },
        "telegram": {"chat_id": 99887766},
        "paths": {
            "config_dir": str(tmp_path / "cfg"),
            "bot_base": str(tmp_path / "bot"),
            "motion_base": str(tmp_path / "motion"),
        },
    }
    site_file.write_text(json.dumps(site_data), encoding="utf-8")

    # site.json drives branding, URLs, and derived paths
    settings = load_settings({"CCTV_SITE_CONFIG": str(site_file)})
    assert settings.site_name == "Parents Home"
    assert settings.site_subtitle_en == "Front Gate · Local"
    assert settings.site_subtitle_id == "Gerbang Depan · Lokal"
    assert settings.site_language == "id"
    assert settings.site_timezone == "Asia/Makassar"
    assert settings.site_utc_offset_hours == 8
    assert settings.motion_url == "http://10.50.0.10:8099"
    assert settings.snapshot_url == "http://10.50.0.10:8099/custom.jpg"
    assert settings.go2rtc_url == "http://10.50.0.10:1984"
    assert settings.pipup_url == "http://10.50.0.31:7979"
    assert settings.camera_onvif_url == "http://10.50.0.41:8000/onvif/"
    assert settings.db_path == tmp_path / "bot" / "data" / "gallery.sqlite"
    assert settings.captures_dir == tmp_path / "bot" / "data" / "captures"
    assert settings.bot_logs_dir == tmp_path / "bot" / "logs"
    assert settings.motion_logs_dir == tmp_path / "motion" / "logs"
    assert settings.motion_events_path == tmp_path / "motion" / "logs" / "events.jsonl"
    assert settings.state_dir == tmp_path / "motion" / "state"
    assert settings.live_boxes_path == tmp_path / "motion" / "state" / "live_boxes.json"
    assert settings.camera_guard_file == tmp_path / "motion" / "state" / "camera_guard.json"
    assert settings.settings_file == tmp_path / "cfg" / "settings.json"
    assert settings.camera_state_file == tmp_path / "cfg" / "camera.json"
    assert settings.camera_roi_file == tmp_path / "cfg" / "roi.json"
    assert settings.popup_config_file == tmp_path / "cfg" / "popup.json"
    assert settings.popup_audit_file == tmp_path / "cfg" / "popup_audit.jsonl"
    assert settings.popup_backup_dir == tmp_path / "cfg" / "popup.backups"

    # CCTV_DASH_* env vars override site.json
    overridden = load_settings(
        {
            "CCTV_SITE_CONFIG": str(site_file),
            "CCTV_DASH_SITE_NAME": "Override Site",
            "CCTV_DASH_SITE_LANGUAGE": "en",
            "CCTV_DASH_MOTION_URL": "http://10.77.0.10:9099",
            "CCTV_DASH_PIPUP_URL": "http://10.77.0.31:7979",
            "CCTV_DASH_POPUP_CONFIG_FILE": str(tmp_path / "override_popup.json"),
            "CCTV_DASH_DB": str(tmp_path / "override.sqlite"),
        }
    )
    assert overridden.site_name == "Override Site"
    assert overridden.site_language == "en"
    assert overridden.motion_url == "http://10.77.0.10:9099"
    assert overridden.pipup_url == "http://10.77.0.31:7979"
    assert overridden.popup_config_file == tmp_path / "override_popup.json"
    assert overridden.db_path == tmp_path / "override.sqlite"

    # GET /api/site is public (no auth) and exposes ONLY the 4 branding keys
    tc = TestClient(create_app(load_settings({**fixture_env["env"], "CCTV_SITE_CONFIG": str(site_file)})))
    resp = tc.get("/api/site")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == {"name", "subtitle_en", "subtitle_id", "language"}
    assert body == {
        "name": "Parents Home",
        "subtitle_en": "Front Gate · Local",
        "subtitle_id": "Gerbang Depan · Lokal",
        "language": "id",
    }
    raw_text = resp.text
    for leaked in ("10.50.0.10", "10.50.0.31", "10.50.0.41", "99887766", str(tmp_path)):
        assert leaked not in raw_text


def test_site_profile_missing_and_corrupt_fallback(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    missing = tmp_path / "does_not_exist.json"
    s_missing = load_settings({"CCTV_SITE_CONFIG": str(missing)})
    assert s_missing.site_name == DEFAULT_SITE_NAME
    assert s_missing.site_subtitle_en == DEFAULT_SITE_SUBTITLE_EN
    assert s_missing.site_subtitle_id == DEFAULT_SITE_SUBTITLE_ID
    assert s_missing.site_language == DEFAULT_SITE_LANGUAGE

    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not valid json", encoding="utf-8")
    s_corrupt = load_settings({"CCTV_SITE_CONFIG": str(corrupt)})
    assert s_corrupt.site_name == DEFAULT_SITE_NAME
    assert s_corrupt.site_language == DEFAULT_SITE_LANGUAGE

    tc = TestClient(create_app(load_settings({**fixture_env["env"], "CCTV_SITE_CONFIG": str(corrupt)})))
    resp = tc.get("/api/site")
    assert resp.status_code == 200
    assert set(resp.json().keys()) == {"name", "subtitle_en", "subtitle_id", "language"}


# ---------------------------------------------------------------------------
# Add-on Registry & popup_tv End-to-End Tests
# ---------------------------------------------------------------------------


def test_addons_registry_auth_default_and_empty_env(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    # Auth required
    app_default, _settings = _build_popup_app(fixture_env, tmp_path / "default")
    tc_unauth = TestClient(app_default)
    assert tc_unauth.get("/api/addons").status_code == 401

    # Authenticated default includes popup_tv
    tc_auth = _login(app_default, fixture_env["password"])
    r_list = tc_auth.get("/api/addons")
    assert r_list.status_code == 200
    addons = r_list.json()
    assert len(addons) == 1
    assert addons[0]["id"] == "popup_tv"
    assert addons[0]["view"] == "popup_tv"

    # CCTV_DASH_ADDONS="" disables all add-ons
    app_empty, _settings_empty = _build_popup_app(
        fixture_env, tmp_path / "empty", extra_env={"CCTV_DASH_ADDONS": ""}
    )
    tc_empty = _login(app_empty, fixture_env["password"])
    assert tc_empty.get("/api/addons").json() == []


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/api/addons/popup_tv/config", None),
        ("POST", "/api/addons/popup_tv/config", {"enabled": True}),
        ("POST", "/api/addons/popup_tv/preview", {"group": "teman"}),
        ("GET", "/api/addons/popup_tv/audit", None),
    ],
)
def test_popup_addon_auth_wall_401(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    method: str,
    path: str,
    body: dict[str, Any] | None,
) -> None:
    app, _settings = _build_popup_app(fixture_env, tmp_path)
    tc = TestClient(app)
    resp = tc.request(method, path, json=body, headers=CSRF_HEADER)
    assert resp.status_code == 401


def test_popup_addon_flag_off_and_csrf_guards(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    app_off, settings_off = _build_popup_app(
        fixture_env, tmp_path / "off", allow_addon_writes=False
    )
    tc_off = _login(app_off, fixture_env["password"])
    cfg_resp = tc_off.get("/api/addons/popup_tv/config")
    assert cfg_resp.status_code == 200
    assert cfg_resp.json()["writable"] is False

    save_resp = tc_off.post(
        "/api/addons/popup_tv/config",
        json=default_popup_config(settings_off),
        headers=CSRF_HEADER,
    )
    assert save_resp.status_code == 403
    assert save_resp.json()["detail"] == "addon writes disabled"
    assert not settings_off.popup_config_file.exists()

    # Flag ON -> missing CSRF or mismatched Origin returns 403
    app_on, settings_on = _build_popup_app(
        fixture_env, tmp_path / "on", allow_addon_writes=True
    )
    tc_on = _login(app_on, fixture_env["password"])
    payload = default_popup_config(settings_on)

    r_no_csrf = tc_on.post("/api/addons/popup_tv/config", json=payload)
    assert r_no_csrf.status_code == 403

    r_bad_origin = tc_on.post(
        "/api/addons/popup_tv/config",
        json=payload,
        headers={**CSRF_HEADER, "Origin": "https://evil.example"},
    )
    assert r_bad_origin.status_code == 403
    assert not settings_on.popup_config_file.exists()


def test_popup_addon_validation_matrix_and_persist_duration_forced_zero(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    app, settings = _build_popup_app(fixture_env, tmp_path, allow_addon_writes=True)
    tc = _login(app, fixture_env["password"])
    base = default_popup_config(settings)

    def _mutate(fn: Any) -> dict[str, Any]:
        c = copy.deepcopy(base)
        fn(c)
        return c

    invalid_cases = [
        ("position_high", _mutate(lambda c: c["layout"].__setitem__("position", 5))),
        ("opacity_low", _mutate(lambda c: c["layout"].__setitem__("opacity", 0.05))),
        ("padding_high", _mutate(lambda c: c["layout"].__setitem__("padding", 65))),
        ("corner_high", _mutate(lambda c: c["layout"].__setitem__("cornerRadius", 41))),
        ("width_low", _mutate(lambda c: c["layout"].__setitem__("width", 100))),
        ("height_high", _mutate(lambda c: c["layout"].__setitem__("height", 600))),
        ("duration_high", _mutate(lambda c: c["layout"].__setitem__("duration_s", 601))),
        ("title_size_low", _mutate(lambda c: c["layout"].__setitem__("titleSize", 5))),
        ("message_size_high", _mutate(lambda c: c["layout"].__setitem__("messageSize", 37))),
        ("bad_hex_color", _mutate(lambda c: c["layout"].__setitem__("titleColor", "red"))),
        ("bad_animation", _mutate(lambda c: c["layout"].__setitem__("animation", "bounce"))),
        (
            "unknown_placeholder",
            _mutate(lambda c: c["groups"]["teman"].__setitem__("title_en", "Hi {unknown}")),
        ),
        (
            "bad_provider_url_path",
            _mutate(
                lambda c: c["provider"].__setitem__(
                    "base_url", "http://10.99.0.31:7979/notify"
                )
            ),
        ),
        (
            "bad_provider_url_userinfo",
            _mutate(
                lambda c: c["provider"].__setitem__(
                    "base_url", "http://user:pass@10.99.0.31:7979"
                )
            ),
        ),
        ("unknown_top_key", _mutate(lambda c: c.__setitem__("unexpected", 123))),
    ]
    for case_name, bad_payload in invalid_cases:
        resp = tc.post(
            "/api/addons/popup_tv/config",
            json=bad_payload,
            headers=CSRF_HEADER,
        )
        assert resp.status_code == 400, f"Expected 400 for {case_name}, got {resp.status_code}"
        body = resp.json()
        assert body["detail"] == "validation failed"
        assert isinstance(body["errors"], list) and len(body["errors"]) >= 1

    # Persist group duration_s is forced to 0 on save
    persist_cfg = _mutate(lambda c: c["groups"]["tidak_dikenal"].__setitem__("duration_s", 45))
    r_ok = tc.post("/api/addons/popup_tv/config", json=persist_cfg, headers=CSRF_HEADER)
    assert r_ok.status_code == 200
    assert r_ok.json()["config"]["groups"]["tidak_dikenal"]["duration_s"] == 0


def test_popup_addon_save_lifecycle_permissions_backup_rotation_and_audit(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    app, settings = _build_popup_app(fixture_env, tmp_path, allow_addon_writes=True)
    tc = _login(app, fixture_env["password"])

    # 6 sequential saves -> 1st creates initial file, 2nd..6th create 5 backups (cap at 5)
    for i in range(6):
        cfg = default_popup_config(settings)
        cfg["layout"]["cornerRadius"] = 10 + i
        cfg["layout"]["padding"] = i
        resp = tc.post("/api/addons/popup_tv/config", json=cfg, headers=CSRF_HEADER)
        assert resp.status_code == 200
        assert resp.json()["ok"] is True

    # Verify atomic file & dir permissions
    assert settings.popup_config_file.is_file()
    assert stat.S_IMODE(settings.popup_config_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(settings.popup_config_file.parent.stat().st_mode) == 0o700

    # Verify backup rotation keeps at most 5 files
    backups = sorted(settings.popup_backup_dir.glob("*.json"))
    assert len(backups) == 5
    for b in backups:
        assert stat.S_IMODE(b.stat().st_mode) == 0o600

    # Verify audit JSONL is newest-first with 6 entries
    assert settings.popup_audit_file.is_file()
    assert stat.S_IMODE(settings.popup_audit_file.stat().st_mode) == 0o600
    audit_resp = tc.get("/api/addons/popup_tv/audit?limit=50")
    assert audit_resp.status_code == 200
    items = audit_resp.json()["items"]
    assert len(items) == 6
    assert items[-1]["note"] == "initial"
    assert items[0]["note"].startswith("backup=")
    assert all(item["action"] == "config_update" and item["result"] == "ok" for item in items)


def test_popup_addon_preview_interpolation_and_flag_off(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    app, settings = _build_popup_app(fixture_env, tmp_path, allow_addon_writes=True)
    tc = _login(app, fixture_env["password"])

    cfg = default_popup_config(settings)
    cfg["layout"]["position"] = 2
    cfg["layout"]["opacity"] = 0.8
    cfg["layout"]["titleColor"] = "#FFFFFF"
    cfg["layout"]["backgroundColor"] = "#112233"
    cfg["groups"]["teman"]["title_en"] = "{name} ({category}) at {site}"
    cfg["groups"]["teman"]["message_en"] = "Seen {date} {time}"
    cfg["groups"]["tidak_dikenal"]["duration_s"] = 50
    cfg["groups"]["diabaikan"]["enabled"] = False
    save_r = tc.post("/api/addons/popup_tv/config", json=cfg, headers=CSRF_HEADER)
    assert save_r.status_code == 200

    # Preview renders stored config with placeholder interpolation & motion_url web URI
    p_ok = tc.post(
        "/api/addons/popup_tv/preview",
        json={"group": "teman", "name": "Budi", "language": "en"},
        headers=CSRF_HEADER,
    )
    assert p_ok.status_code == 200
    payload = p_ok.json()["payload"]
    assert payload is not None
    assert payload["position"] == 2
    assert payload["opacity"] == 0.8
    assert payload["titleColor"] == "#FFFFFF"
    assert payload["backgroundColor"] == "#112233"
    assert payload["title"] == "Budi (Visitor) at Parents House"
    assert re.match(r"^Seen \d{4}-\d{2}-\d{2} \d{2}:\d{2}$", payload["message"])
    assert payload["media"]["web"]["uri"] == "http://10.99.0.10:8099/tv.html"

    # Persist group forces duration 0
    p_persist = tc.post(
        "/api/addons/popup_tv/preview",
        json={"group": "tidak_dikenal", "language": "en"},
        headers=CSRF_HEADER,
    )
    assert p_persist.status_code == 200
    assert p_persist.json()["payload"]["duration"] == 0
    assert "persist" in p_persist.json()["notes"]

    # Disabled group returns payload: None, notes: ["disabled"]
    p_disabled = tc.post(
        "/api/addons/popup_tv/preview",
        json={"group": "diabaikan", "language": "en"},
        headers=CSRF_HEADER,
    )
    assert p_disabled.status_code == 200
    assert p_disabled.json() == {"payload": None, "notes": ["disabled"]}

    # Unknown group returns 404
    p_unknown = tc.post(
        "/api/addons/popup_tv/preview",
        json={"group": "nonexistent", "language": "en"},
        headers=CSRF_HEADER,
    )
    assert p_unknown.status_code == 404

    # Preview still works when allow_addon_writes=False
    app_ro, _s_ro = _build_popup_app(
        fixture_env, tmp_path, allow_addon_writes=False
    )
    tc_ro = _login(app_ro, fixture_env["password"])
    p_ro = tc_ro.post(
        "/api/addons/popup_tv/preview",
        json={"group": "teman", "name": "Sari", "language": "en"},
        headers=CSRF_HEADER,
    )
    assert p_ro.status_code == 200
    assert p_ro.json()["payload"]["title"] == "Sari (Visitor) at Parents House"


# ---------------------------------------------------------------------------
# Frontend Phase 2D Static Audit
# ---------------------------------------------------------------------------


def test_real_frontend_phase2d_addon_assets_served(fixture_env: dict[str, Any]) -> None:
    """FastAPI serves all Phase 2D add-on JS/CSS assets with HTTP 200."""
    env = {
        **fixture_env["env"],
        "CCTV_DASH_FRONTEND_DIR": str(REAL_FRONTEND_DIR),
    }
    tc = TestClient(create_app(load_settings(env)))
    for path in (
        "/",
        "/css/addons.css",
        "/js/addons/popup_tv.js",
        "/js/addons/popup_tv.en.js",
        "/js/addons/popup_tv.id.js",
    ):
        resp = tc.get(path)
        assert resp.status_code == 200, f"Expected 200 for {path}, got {resp.status_code}"


def test_frontend_phase2d_static_audit() -> None:
    """Audit dynamic add-on loader, CSRF helpers, 6-pair i18n parity, CSP & 28 JS modules."""
    # 1. app.js fetches /api/site and /api/addons and dynamically registers add-on routes
    app_js = (REAL_FRONTEND_DIR / "js" / "app.js").read_text(encoding="utf-8")
    assert "api.siteInfo()" in app_js
    assert "api.addonsList()" in app_js
    assert "import(`./addons/${id}.js`)" in app_js
    assert "addonRouteMap" in app_js

    # 2. api.js uses postWithCsrf for popup_tv config & preview
    api_js = (REAL_FRONTEND_DIR / "js" / "api.js").read_text(encoding="utf-8")
    assert 'postWithCsrf("/api/addons/popup_tv/config"' in api_js
    assert 'postWithCsrf("/api/addons/popup_tv/preview"' in api_js

    # 3. 100% EN/ID key parity across ALL 6 locale pairs
    locales_dir = REAL_FRONTEND_DIR / "js" / "locales"
    addons_dir = REAL_FRONTEND_DIR / "js" / "addons"
    for en_path, id_path in (
        (locales_dir / "en.js", locales_dir / "id.js"),
        (locales_dir / "config.en.js", locales_dir / "config.id.js"),
        (locales_dir / "overview.en.js", locales_dir / "overview.id.js"),
        (locales_dir / "camera.en.js", locales_dir / "camera.id.js"),
        (locales_dir / "people.en.js", locales_dir / "people.id.js"),
        (addons_dir / "popup_tv.en.js", addons_dir / "popup_tv.id.js"),
    ):
        en_keys = _parse_locale_keys(en_path)
        id_keys = _parse_locale_keys(id_path)
        assert en_keys, f"No keys parsed from {en_path.name}"
        assert en_keys == id_keys, (
            f"Locale mismatch in {en_path.name} vs {id_path.name}: "
            f"only_en={sorted(en_keys - id_keys)}, only_id={sorted(id_keys - en_keys)}"
        )

    # 4. Zero deprecated Phase 1 strings
    banned_strings = (
        "readonlyPill",
        "Read-Only Mode (Phase 1)",
        "Mode Baca-Saja (Fase 1)",
        "login-readonly-note",
    )
    allowed_ns = "http://www.w3.org/2000/svg"
    external_attr_re = re.compile(
        r"""(?:src|href)\s*=\s*["']\s*(?:https?:)?//|url\(\s*["']?\s*(?:https?:)?//""",
        re.IGNORECASE,
    )
    raw_http_re = re.compile(r"https?://[^\s\"')<>]+", re.IGNORECASE)
    inline_script_re = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>", re.IGNORECASE)
    inline_handler_re = re.compile(r"""\bon[a-z]+\s*=\s*["']""", re.IGNORECASE)

    for file_path in REAL_FRONTEND_DIR.rglob("*"):
        if not file_path.is_file() or file_path.suffix.lower() not in {
            ".html",
            ".css",
            ".js",
            ".svg",
        }:
            continue
        content = file_path.read_text(encoding="utf-8")
        rel = file_path.relative_to(REPO_ROOT)
        for banned in banned_strings:
            assert banned not in content, f"Deprecated string {banned!r} found in {rel}"
        assert not external_attr_re.search(content), f"External src/href/url in {rel}"
        for match in raw_http_re.findall(content):
            assert match == allowed_ns, f"External URL {match!r} in {rel}"
        if file_path.suffix.lower() in {".html", ".svg"}:
            assert not inline_script_re.search(content), f"Inline <script> in {rel}"
            assert not inline_handler_re.search(content), f"Inline on*= in {rel}"

    # 5. All 28 frontend JS modules pass node --check
    node = shutil.which("node")
    assert node, "node is required to syntax-check frontend ES modules"
    js_files = sorted((REAL_FRONTEND_DIR / "js").rglob("*.js"))
    assert len(js_files) >= 28
    for js_file in js_files:
        proc = subprocess.run(
            [node, "--check", str(js_file)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"node --check failed for {js_file}: {proc.stderr}"
