"""Phase 8 QA tests: General Popup UI, route alias, API wiring, overrides & i18n (T49).

Strictly offline: uses TestClient, fixture_env, temp paths, and Node syntax/module checks.
No live TV/tablet/ADB/PiPup/systemd/config calls are ever made.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.addons import ADDON_REGISTRY, popup_tv as ptv
from app.config import load_settings
from app.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[3]
FRONTEND_DIR = REPO_ROOT / "src" / "frontend"
JS_DIR = FRONTEND_DIR / "js"
ADDONS_JS_DIR = JS_DIR / "addons"

ROUTES_JS = JS_DIR / "routes.js"
API_JS = JS_DIR / "api.js"
POPUP_TV_JS = ADDONS_JS_DIR / "popup_tv.js"
POPUP_TARGETS_UI_JS = ADDONS_JS_DIR / "popup_targets_ui.js"
POPUP_EN_JS = ADDONS_JS_DIR / "popup_tv.en.js"
POPUP_ID_JS = ADDONS_JS_DIR / "popup_tv.id.js"

PHASE8_JS_FILES = [
    ROUTES_JS,
    API_JS,
    POPUP_TV_JS,
    POPUP_TARGETS_UI_JS,
    POPUP_EN_JS,
    POPUP_ID_JS,
]

NODE_BIN = shutil.which("node") or "/opt/homebrew/bin/node"
CSRF_HEADER = {"X-CCTV-CSRF": "1"}


def _strip_js_comments(source: str) -> str:
    """Remove // line comments and /* ... */ block comments (preserving URLs like http://)."""
    pattern = re.compile(
        r"(?<!:)(//[^\n]*)|(/\*[\s\S]*?\*/)",
        re.MULTILINE,
    )
    return pattern.sub("", source)


def _run_node(args: list[str]) -> subprocess.CompletedProcess[str]:
    if not Path(NODE_BIN).exists():
        pytest.skip(f"node not found at {NODE_BIN}")
    return subprocess.run(
        [NODE_BIN, *args],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )


def _make_auth_client(fixture_env: dict[str, Any], tmp_path: Path) -> tuple[TestClient, Any]:
    cfg_dir = tmp_path / "cfg"
    env = {
        **fixture_env["env"],
        "CCTV_DASH_ALLOW_ADDON_WRITES": "1",
        "CCTV_DASH_POPUP_CONFIG_FILE": str(cfg_dir / "popup.json"),
        "CCTV_DASH_POPUP_AUDIT_FILE": str(cfg_dir / "popup_audit.jsonl"),
        "CCTV_DASH_POPUP_BACKUP_DIR": str(cfg_dir / "popup.backups"),
        "CCTV_DASH_MOTION_URL": "http://10.99.0.13:8099",
        "CCTV_DASH_PIPUP_URL": "http://10.99.0.31:7979",
        "CCTV_DASH_SITE_NAME": "QA Home",
    }
    settings = load_settings(env)
    app = create_app(settings)
    client = TestClient(app)
    assert client.post("/api/login", json={"password": fixture_env["password"]}).status_code == 204
    return client, settings


@pytest.fixture(autouse=True)
def _reset_caches() -> None:
    ptv._HEALTH_CACHE.update({"base_url": None, "checked_mono": None, "result": None})
    ptv._HEALTH_CACHE_BY_TARGET.clear()
    ptv._TEST_LAST["ts"] = 0.0


# ---------------------------------------------------------------------------
# 1. Backend addon metadata & legacy compatibility
# ---------------------------------------------------------------------------


def test_addon_registry_metadata_title_is_popup(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    meta = ADDON_REGISTRY["popup_tv"]
    assert meta["id"] == "popup_tv"
    assert meta["view"] == "popup_tv"
    assert meta["title_en"] == "Popup"
    assert meta["title_id"] == "Popup"

    client, _settings = _make_auth_client(fixture_env, tmp_path)
    resp = client.get("/api/addons")
    assert resp.status_code == 200
    addons = resp.json()
    popup = next((item for item in addons if item["id"] == "popup_tv"), None)
    assert popup is not None
    assert popup["title_en"] == "Popup"
    assert popup["title_id"] == "Popup"
    assert popup["view"] == "popup_tv"


def test_backend_target_preview_reflects_override_and_inherit(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    client, settings = _make_auth_client(fixture_env, tmp_path)
    cfg = ptv.default_popup_config(settings)
    cfg["targets"] = [
        {
            "id": "screen_a",
            "name": "Screen A",
            "kind": "pipup",
            "enabled": True,
            "candidates": [
                {"url": "http://10.99.0.10:7979", "media_base": "http://10.99.0.13:8099"}
            ],
            "timeout_s": 2.0,
            "allow_dreaming": True,
            "wake_when_off": False,
            "adb_serial": None,
            "appearance": None,
        },
        {
            "id": "screen_b",
            "name": "Screen B",
            "kind": "pipup",
            "enabled": True,
            "candidates": [
                {"url": "http://10.99.0.20:7979", "media_base": "http://10.99.0.13:8099"}
            ],
            "timeout_s": 1.5,
            "allow_dreaming": False,
            "wake_when_off": True,
            "adb_serial": None,
            "appearance": {
                "layout": {"opacity": 0.9, "cornerRadius": 24},
                "groups": {"teman": {"title_en": "Custom B: {name}", "duration_s": 12}},
            },
        },
    ]

    r_inherit = client.post(
        "/api/addons/popup_tv/preview",
        headers=CSRF_HEADER,
        json={"target_id": "screen_a", "group": "teman", "name": "Budi", "language": "en", "config": cfg},
    )
    assert r_inherit.status_code == 200
    p_inherit = r_inherit.json()["payload"]
    assert p_inherit["opacity"] == cfg["layout"]["opacity"]
    assert p_inherit["cornerRadius"] == cfg["layout"]["cornerRadius"]

    r_override = client.post(
        "/api/addons/popup_tv/preview",
        headers=CSRF_HEADER,
        json={"target_id": "screen_b", "group": "teman", "name": "Budi", "language": "en", "config": cfg},
    )
    assert r_override.status_code == 200
    p_override = r_override.json()["payload"]
    assert p_override["opacity"] == 0.9
    assert p_override["cornerRadius"] == 24
    assert p_override["title"] == "Custom B: Budi"
    assert p_override["duration"] == 12


# ---------------------------------------------------------------------------
# 2. Route alias & JS syntax checks via Node
# ---------------------------------------------------------------------------


def test_routes_js_alias_addon_popup_parses_to_popup_tv() -> None:
    script = (
        f"import {{ routeIdForSlug, parseHashRoute, slugForRoute }} from {json.dumps(ROUTES_JS.as_uri())};"
        "console.log(JSON.stringify({"
        "  alias: routeIdForSlug('addon/popup'),"
        "  hashAlias: parseHashRoute('#addon/popup'),"
        "  upperSlash: parseHashRoute('#/ADDON/POPUP'),"
        "  canonical: routeIdForSlug('addon/popup_tv'),"
        "  slugAliasEn: slugForRoute('addon/popup', 'en'),"
        "  slugAliasId: slugForRoute('addon/popup', 'id'),"
        "  otherAddon: routeIdForSlug('addon/other_mod')"
        "}));"
    )
    res = _run_node(["--input-type=module", "-e", script])
    assert res.returncode == 0, f"node failed: {res.stderr}"
    data = json.loads(res.stdout)
    assert data["alias"] == "addon/popup_tv"
    assert data["hashAlias"] == "addon/popup_tv"
    assert data["upperSlash"] == "addon/popup_tv"
    assert data["canonical"] == "addon/popup_tv"
    assert data["slugAliasEn"] == "addon/popup_tv"
    assert data["slugAliasId"] == "addon/popup_tv"
    assert data["otherAddon"] == "addon/other_mod"


@pytest.mark.parametrize("js_path", PHASE8_JS_FILES, ids=lambda p: p.name)
def test_phase8_js_files_pass_node_syntax_check(js_path: Path) -> None:
    assert js_path.exists(), f"Missing JS file: {js_path}"
    res = _run_node(["--check", str(js_path)])
    assert res.returncode == 0, f"node --check failed for {js_path.name}: {res.stderr}"


# ---------------------------------------------------------------------------
# 3. API client wiring (api.js)
# ---------------------------------------------------------------------------


def test_api_js_contains_phase8_popup_methods_and_target_wiring() -> None:
    src = _strip_js_comments(API_JS.read_text(encoding="utf-8"))

    # Probe endpoint via CSRF-protected POST
    assert re.search(
        r"addonPopupTargetProbe\s*\(\s*payload\s*\)\s*\{\s*return\s+postWithCsrf\(\s*\"/api/addons/popup_tv/targets/probe\"\s*,\s*payload\s*\)",
        src,
    ), "api.js must export addonPopupTargetProbe POSTing to /api/addons/popup_tv/targets/probe"

    # Health endpoint with target + fresh query support
    assert "addonPopupHealth(" in src
    assert "target = null" in src
    assert "buildQuery({ target" in src
    assert "/api/addons/popup_tv/health" in src

    # Preview and test accept arbitrary payload (so target_id passes straight through)
    assert re.search(
        r"addonPopupPreview\s*\(\s*payload\s*\)\s*\{\s*return\s+postWithCsrf\(\s*\"/api/addons/popup_tv/preview\"\s*,\s*payload\s*\)",
        src,
    )
    assert re.search(
        r"addonPopupTest\s*\(\s*payload\s*\)\s*\{\s*return\s+postWithCsrf\(\s*\"/api/addons/popup_tv/test\"\s*,\s*payload\s*\)",
        src,
    )


# ---------------------------------------------------------------------------
# 4. popup_tv.js & popup_targets_ui.js static assertions
# ---------------------------------------------------------------------------


def test_popup_js_renders_targets_dynamically_with_no_hardcoded_devices() -> None:
    for path in (POPUP_TV_JS, POPUP_TARGETS_UI_JS):
        code = _strip_js_comments(path.read_text(encoding="utf-8"))

        # No hardcoded LAN/Tailscale device IPs
        for forbidden_ip in ("192.0.2.31", "192.0.2.23", "192.0.2.13", "100.64.0.23", "100.64.0.13"):
            assert forbidden_ip not in code, f"{path.name} must not hardcode IP {forbidden_ip}"

        # No hardcoded ['tv', 'tablet'] or ["tv", "tablet"] target list
        assert not re.search(r"""\[\s*['"]tv['"]\s*,\s*['"]tablet['"]\s*\]""", code), (
            f"{path.name} must not hardcode a tv/tablet target list"
        )
        assert not re.search(r"""\[\s*['"]tablet['"]\s*,\s*['"]tv['"]\s*\]""", code), (
            f"{path.name} must not hardcode a tablet/tv target list"
        )

    popup_tv_code = _strip_js_comments(POPUP_TV_JS.read_text(encoding="utf-8"))
    assert "state.draft.targets" in popup_tv_code
    assert "renderTargetsOverviewCard(" in popup_tv_code


def test_target_subpage_tabs_probe_dependencies_and_wake_when_off() -> None:
    targets_ui = _strip_js_comments(POPUP_TARGETS_UI_JS.read_text(encoding="utf-8"))
    popup_tv = _strip_js_comments(POPUP_TV_JS.read_text(encoding="utf-8"))

    # Four subpage tabs: info, connection, behavior, appearance
    for tab_id in ("info", "connection", "behavior", "appearance"):
        assert re.search(rf'id:\s*"{tab_id}"', targets_ui), f"Missing target subpage tab '{tab_id}'"

    # Probe rendering includes dependency checklist and status badges
    assert "export function renderProbeResult(" in targets_ui
    assert "probe.dependencies" in targets_ui
    assert "probeSectionDeps" in targets_ui
    assert "probeStatus_" in targets_ui

    # Probe API wiring in popup_tv.js
    assert "api.addonPopupTargetProbe(" in popup_tv

    # Behavior toggles: allow_dreaming and wake_when_off
    assert "target.allow_dreaming" in targets_ui
    assert "target.wake_when_off" in targets_ui
    assert "targetWakeWhenOffLabel" in targets_ui
    assert "targetAllowDreamingLabel" in targets_ui


def test_add_target_wizard_calls_probe_and_appends_to_draft_targets() -> None:
    targets_ui = _strip_js_comments(POPUP_TARGETS_UI_JS.read_text(encoding="utf-8"))
    popup_tv = _strip_js_comments(POPUP_TV_JS.read_text(encoding="utf-8"))

    assert "export function openAddTargetWizard(" in targets_ui
    assert "onProbe(" in targets_ui
    assert "onAdd(" in targets_ui
    assert "slugifyTargetId" in targets_ui
    assert "validateTargetDraft" in targets_ui

    # popup_tv.js passes probe API and pushes new target into state.draft.targets
    assert "onProbe: (payload) => api.addonPopupTargetProbe(payload)" in popup_tv
    assert "state.draft.targets.push(newTarget)" in popup_tv


def test_appearance_override_semantics_merge_helper_and_target_id_wiring() -> None:
    targets_ui = _strip_js_comments(POPUP_TARGETS_UI_JS.read_text(encoding="utf-8"))
    popup_tv = _strip_js_comments(POPUP_TV_JS.read_text(encoding="utf-8"))

    # Pure non-mutating mergeAppearance helper
    assert "export function mergeAppearance(baseCfg, target)" in targets_ui
    assert "export function hasAppearanceOverrides(target)" in targets_ui
    assert "JSON.parse(JSON.stringify(baseCfg" in targets_ui
    assert "appearance.layout" in targets_ui
    assert "appearance.groups" in targets_ui

    # Inherit (null) vs override object semantics
    assert "targetAppearanceInherit" in targets_ui
    assert "targetAppearanceOverride" in targets_ui
    assert "target.appearance = null" in targets_ui

    # popup_tv.js merges appearance for preview and passes target_id to preview and test
    assert "mergeAppearance(state.draft, activeTarget)" in popup_tv
    assert "body.target_id = activeTarget.id" in popup_tv
    assert "target_id: target.id" in popup_tv
    assert popup_tv.count("body.target_id = activeTarget.id") >= 2, (
        "Expected target_id to be wired in both fetchPayloadPreview and handleTestClick"
    )


# ---------------------------------------------------------------------------
# 5. EN / ID locale key parity
# ---------------------------------------------------------------------------


def test_popup_locale_en_id_key_parity_and_popup_title() -> None:
    script = (
        f"import en from {json.dumps(POPUP_EN_JS.as_uri())};"
        f"import id from {json.dumps(POPUP_ID_JS.as_uri())};"
        "const enKeys = Object.keys(en).sort();"
        "const idKeys = Object.keys(id).sort();"
        "console.log(JSON.stringify({"
        "  enOnly: enKeys.filter(k => !Object.prototype.hasOwnProperty.call(id, k)),"
        "  idOnly: idKeys.filter(k => !Object.prototype.hasOwnProperty.call(en, k)),"
        "  count: enKeys.length,"
        "  titleEn: en['addon.popup_tv.title'],"
        "  titleId: id['addon.popup_tv.title'],"
        "  hasWakeEn: Object.prototype.hasOwnProperty.call(en, 'addon.popup_tv.targetWakeWhenOffLabel'),"
        "  hasWakeId: Object.prototype.hasOwnProperty.call(id, 'addon.popup_tv.targetWakeWhenOffLabel')"
        "}));"
    )
    res = _run_node(["--input-type=module", "-e", script])
    assert res.returncode == 0, f"node failed: {res.stderr}"
    data = json.loads(res.stdout)
    assert data["enOnly"] == [], f"Keys missing from popup_tv.id.js: {data['enOnly']}"
    assert data["idOnly"] == [], f"Keys missing from popup_tv.en.js: {data['idOnly']}"
    assert data["count"] >= 200
    assert data["titleEn"] == "Popup"
    assert data["titleId"] == "Popup"
    assert data["hasWakeEn"] is True
    assert data["hasWakeId"] is True


# ---------------------------------------------------------------------------
# 6. CSP safety (no innerHTML / outerHTML / document.write)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("js_path", PHASE8_JS_FILES, ids=lambda p: p.name)
def test_phase8_js_files_are_strictly_csp_safe(js_path: Path) -> None:
    code = _strip_js_comments(js_path.read_text(encoding="utf-8"))
    for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert forbidden not in code, f"{js_path.name} contains forbidden DOM sink '{forbidden}'"
