"""Phase 5 QA E2E backend & frontend static assertions (T42).

Covers:
- Backend E2E: saved config vs draft config on /preview (no write to popup.json,
  backups, or audit), invalid draft 400 validation shape, fallback to stored
  config when config is omitted/null, /test with draft capturing outbound
  payload via stub while leaving stored config untouched, and preserving
  auth 401, flag-off 403, missing CSRF 403, and 3 s cooldown (429).
- Frontend static audit: fetchPayloadPreview and handleTestClick send
  config: buildPayloadConfig(state.draft), debounced auto-refresh exists and
  is wired from draft update handlers, preview DOM renders media before header
  and title/message, CSS .addon-tv-overlay uses justify-content: flex-start
  without center and defines .addon-tv-overlay-media, EN/ID locale parity and
  updated Phase 5 copy keys, and no innerHTML.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.addons import popup_tv as ptv
from app.config import load_settings
from app.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[3]
FRONTEND_DIR = REPO_ROOT / "src" / "frontend"
POPUP_JS = FRONTEND_DIR / "js" / "addons" / "popup_tv.js"
POPUP_EN_JS = FRONTEND_DIR / "js" / "addons" / "popup_tv.en.js"
POPUP_ID_JS = FRONTEND_DIR / "js" / "addons" / "popup_tv.id.js"
ADDONS_CSS = FRONTEND_DIR / "css" / "addons.css"

CSRF_HEADER = {"X-CCTV-CSRF": "1"}


def _parse_locale_dict(path: Path) -> dict[str, str]:
    text = path.read_text(encoding="utf-8")
    pairs = re.findall(r'^\s*"([^"]+)"\s*:\s*"((?:\\.|[^"\\])*)"\s*,?\s*$', text, flags=re.MULTILINE)
    return {k: v for k, v in pairs}


def _extract_js_function_body(src: str, signature_fragment: str) -> str:
    idx = src.find(signature_fragment)
    assert idx != -1, f"Could not find {signature_fragment!r}"
    brace_start = src.find("{", idx)
    assert brace_start != -1, f"No opening brace after {signature_fragment!r}"
    depth = 0
    for i in range(brace_start, len(src)):
        ch = src[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return src[brace_start : i + 1]
    raise AssertionError(f"Unclosed braces for {signature_fragment!r}")


def _extract_css_rule(src: str, selector: str) -> str:
    match = re.search(rf"{re.escape(selector)}\s*\{{([^}}]*)\}}", src)
    assert match is not None, f"CSS rule {selector!r} not found"
    return match.group(1)


def _setup_app(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    *,
    allow_addon_writes: bool = True,
) -> tuple[TestClient, Any]:
    env = {
        **fixture_env["env"],
        "CCTV_DASH_ALLOW_ADDON_WRITES": "1" if allow_addon_writes else "0",
        "CCTV_DASH_POPUP_CONFIG_FILE": str(tmp_path / "cfg" / "popup.json"),
        "CCTV_DASH_POPUP_AUDIT_FILE": str(tmp_path / "cfg" / "popup_audit.jsonl"),
        "CCTV_DASH_POPUP_BACKUP_DIR": str(tmp_path / "cfg" / "popup.backups"),
        "CCTV_DASH_MOTION_URL": "http://10.99.0.10:8099",
        "CCTV_DASH_PIPUP_URL": "http://10.99.0.31:7979",
    }
    settings = load_settings(env)
    tc = TestClient(create_app(settings))
    assert tc.post("/api/login", json={"password": fixture_env["password"]}).status_code == 204
    return tc, settings


# ---------------------------------------------------------------------------
# Backend E2E Tests
# ---------------------------------------------------------------------------


def test_qa_preview_saved_vs_draft_no_persistence_and_validation(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    tc, settings = _setup_app(fixture_env, tmp_path, allow_addon_writes=True)

    # Save a known baseline config first
    base = tc.get("/api/addons/popup_tv/config").json()["config"]
    saved = copy.deepcopy(base)
    saved["layout"]["opacity"] = 0.7
    saved["layout"]["width"] = 320
    saved["layout"]["height"] = 180
    saved["groups"]["teman"]["title_en"] = "SAVED TITLE"
    saved["groups"]["teman"]["message_en"] = "SAVED MSG {name}"
    sr = tc.post("/api/addons/popup_tv/config", json=saved, headers=CSRF_HEADER)
    assert sr.status_code == 200

    cfg_bytes_before = settings.popup_config_file.read_bytes()
    audit_bytes_before = settings.popup_audit_file.read_bytes()
    backups_before = (
        sorted(p.name for p in settings.popup_backup_dir.iterdir())
        if settings.popup_backup_dir.exists()
        else []
    )

    # Draft overrides layout/title/message without persisting
    draft = copy.deepcopy(saved)
    draft["layout"]["opacity"] = 0.2
    draft["layout"]["cornerRadius"] = 28
    draft["layout"]["width"] = 480
    draft["layout"]["height"] = 270
    draft["groups"]["teman"]["title_en"] = "QA DRAFT TITLE"
    draft["groups"]["teman"]["message_en"] = "QA DRAFT {name}"

    r_draft = tc.post(
        "/api/addons/popup_tv/preview",
        json={"group": "teman", "name": "Siti", "language": "en", "config": draft},
    )
    assert r_draft.status_code == 200
    payload = r_draft.json()["payload"]
    assert payload["opacity"] == 0.2
    assert payload["cornerRadius"] == 28
    assert payload["media"]["web"]["width"] == 480
    assert payload["media"]["web"]["height"] == 270
    assert payload["title"] == "QA DRAFT TITLE"
    assert payload["message"] == "QA DRAFT Siti"

    # Invalid draft returns 400 validation shape
    bad_draft = copy.deepcopy(draft)
    bad_draft["layout"]["opacity"] = 5.0
    bad_draft["groups"]["teman"]["title_en"] = "Bad {unknown_var}"
    r_bad = tc.post(
        "/api/addons/popup_tv/preview",
        json={"group": "teman", "name": "Siti", "language": "en", "config": bad_draft},
    )
    assert r_bad.status_code == 400
    bad_body = r_bad.json()
    assert bad_body.get("detail") == "validation failed"
    assert isinstance(bad_body.get("errors"), list) and len(bad_body["errors"]) >= 2

    # Preview without config (and with config=None) still uses stored config
    for extra in ({}, {"config": None}):
        r_saved = tc.post(
            "/api/addons/popup_tv/preview",
            json={"group": "teman", "name": "Siti", "language": "en", **extra},
        )
        assert r_saved.status_code == 200
        sp = r_saved.json()["payload"]
        assert sp["opacity"] == 0.7
        assert sp["media"]["web"]["width"] == 320
        assert sp["media"]["web"]["height"] == 180
        assert sp["title"] == "SAVED TITLE"
        assert sp["message"] == "SAVED MSG Siti"

    # Confirm preview never modified popup.json, audit log, or backups
    assert settings.popup_config_file.read_bytes() == cfg_bytes_before
    assert settings.popup_audit_file.read_bytes() == audit_bytes_before
    backups_after = (
        sorted(p.name for p in settings.popup_backup_dir.iterdir())
        if settings.popup_backup_dir.exists()
        else []
    )
    assert backups_after == backups_before


def test_qa_test_endpoint_draft_and_guards(
    fixture_env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tc, settings = _setup_app(fixture_env, tmp_path, allow_addon_writes=True)

    # Save a baseline config so we can assert it remains untouched
    base = tc.get("/api/addons/popup_tv/config").json()["config"]
    saved = copy.deepcopy(base)
    saved["provider"]["base_url"] = "http://192.0.2.31:7979"
    saved["layout"]["opacity"] = 0.65
    saved["groups"]["teman"]["title_en"] = "STORED TEST TITLE"
    assert tc.post("/api/addons/popup_tv/config", json=saved, headers=CSRF_HEADER).status_code == 200

    cfg_bytes_before = settings.popup_config_file.read_bytes()
    backups_before = (
        sorted(p.name for p in settings.popup_backup_dir.iterdir())
        if settings.popup_backup_dir.exists()
        else []
    )

    captured: list[tuple[str, dict[str, Any]]] = []

    async def fake_send(base_url: str, payload: dict[str, Any]) -> int:
        captured.append((base_url, payload))
        return 200

    monkeypatch.setattr(ptv, "_send_pipup_test", fake_send)
    monkeypatch.setitem(ptv._TEST_LAST, "ts", 0.0)

    draft = copy.deepcopy(saved)
    draft["provider"]["base_url"] = "http://10.77.66.55:7979"
    draft["targets"][0]["candidates"][0]["url"] = "http://10.77.66.55:7979"
    draft["layout"]["opacity"] = 0.35
    draft["groups"]["teman"]["title_en"] = "QA TEST DRAFT"
    draft["groups"]["teman"]["message_en"] = "Hello {name}"

    r_ok = tc.post(
        "/api/addons/popup_tv/test",
        json={
            "group": "teman",
            "name": "Adi",
            "language": "en",
            "duration_s": 99,
            "config": draft,
        },
        headers=CSRF_HEADER,
    )
    assert r_ok.status_code == 200
    assert len(captured) == 1
    sent_url, sent_payload = captured[0]
    assert sent_url == "http://10.77.66.55:7979"
    assert sent_payload["id"] == "cctv-test"
    assert sent_payload["duration"] == 30
    assert sent_payload["opacity"] == 0.35
    assert sent_payload["title"] == "QA TEST DRAFT"
    assert sent_payload["message"] == "Hello Adi"

    # Cooldown preserves 429 on immediate repeat
    r_cool = tc.post(
        "/api/addons/popup_tv/test",
        json={"group": "teman", "config": draft},
        headers=CSRF_HEADER,
    )
    assert r_cool.status_code == 429
    assert len(captured) == 1

    # Invalid draft returns 400 and does not send
    monkeypatch.setitem(ptv._TEST_LAST, "ts", 0.0)
    bad = copy.deepcopy(draft)
    bad["provider"]["base_url"] = "http://10.77.66.55:7979/notify"
    r_bad = tc.post(
        "/api/addons/popup_tv/test",
        json={"group": "teman", "config": bad},
        headers=CSRF_HEADER,
    )
    assert r_bad.status_code == 400
    assert r_bad.json().get("detail") == "validation failed"
    assert r_bad.json().get("errors")
    assert len(captured) == 1

    # Missing CSRF -> 403
    r_no_csrf = tc.post("/api/addons/popup_tv/test", json={"group": "teman", "config": draft})
    assert r_no_csrf.status_code == 403

    # Stored config file and backups remain untouched
    assert settings.popup_config_file.read_bytes() == cfg_bytes_before
    backups_after = (
        sorted(p.name for p in settings.popup_backup_dir.iterdir())
        if settings.popup_backup_dir.exists()
        else []
    )
    assert backups_after == backups_before

    # Flag off -> 403
    tc_ro, _ = _setup_app(fixture_env, tmp_path / "ro", allow_addon_writes=False)
    r_flag_off = tc_ro.post(
        "/api/addons/popup_tv/test",
        json={"group": "teman", "config": draft},
        headers=CSRF_HEADER,
    )
    assert r_flag_off.status_code == 403


def test_qa_unauthenticated_preview_and_test_return_401(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    env = {
        **fixture_env["env"],
        "CCTV_DASH_ALLOW_ADDON_WRITES": "1",
        "CCTV_DASH_POPUP_CONFIG_FILE": str(tmp_path / "cfg" / "popup.json"),
        "CCTV_DASH_POPUP_AUDIT_FILE": str(tmp_path / "cfg" / "popup_audit.jsonl"),
        "CCTV_DASH_POPUP_BACKUP_DIR": str(tmp_path / "cfg" / "popup.backups"),
    }
    tc = TestClient(create_app(load_settings(env)))
    assert tc.post("/api/addons/popup_tv/preview", json={"group": "teman"}).status_code == 401
    assert (
        tc.post(
            "/api/addons/popup_tv/test",
            json={"group": "teman"},
            headers=CSRF_HEADER,
        ).status_code
        == 401
    )


# ---------------------------------------------------------------------------
# Frontend Static Assertions
# ---------------------------------------------------------------------------


def test_qa_frontend_draft_wiring_and_debounce() -> None:
    src = POPUP_JS.read_text(encoding="utf-8")

    # No innerHTML usage in code (ignore doc comment mentioning "Zero innerHTML")
    code_only = re.sub(r"/\*.*?\*/|//[^\n]*", "", src, flags=re.DOTALL)
    assert "innerHTML" not in code_only

    fetch_body = _extract_js_function_body(src, "async function fetchPayloadPreview()")
    assert "api.addonPopupPreview(" in fetch_body
    assert "config: buildPayloadConfig(state.draft)" in fetch_body

    test_body = _extract_js_function_body(src, "function handleTestClick()")
    assert "api.addonPopupTest(" in test_body
    assert "config: buildPayloadConfig(state.draft)" in test_body

    # Debounced auto-refresh exists and is triggered from draft updates
    assert "PAYLOAD_REFRESH_DEBOUNCE_MS" in src
    debounce_body = _extract_js_function_body(src, "function schedulePayloadRefresh()")
    assert "setTimeout" in debounce_body
    assert "fetchPayloadPreview()" in debounce_body
    assert "PAYLOAD_REFRESH_DEBOUNCE_MS" in debounce_body
    assert src.count("schedulePayloadRefresh()") >= 6


def test_qa_frontend_pipup_mock_dom_order_and_css() -> None:
    js_src = POPUP_JS.read_text(encoding="utf-8")
    css_src = ADDONS_CSS.read_text(encoding="utf-8")

    # Preview DOM constructs media frame before header/title/message
    media_idx = js_src.find("addon-tv-overlay-media")
    header_idx = js_src.find("addon-tv-overlay-header")
    title_idx = js_src.find("const previewTitle = h(")
    assert media_idx != -1 and header_idx != -1 and title_idx != -1
    assert media_idx < title_idx
    assert media_idx < header_idx

    # Overlay append order places previewMedia before previewHeader
    overlay_idx = js_src.find('className: "addon-tv-overlay addon-pos-0"')
    assert overlay_idx != -1
    overlay_block = js_src[overlay_idx : overlay_idx + 220]
    assert overlay_block.find("previewMedia") != -1
    assert overlay_block.find("previewHeader") != -1
    assert overlay_block.find("previewMedia") < overlay_block.find("previewHeader")

    # CSS .addon-tv-overlay aligns content to flex-start (no vertical center)
    overlay_css = _extract_css_rule(css_src, ".addon-tv-overlay")
    assert "justify-content: flex-start" in overlay_css
    assert "justify-content: center" not in overlay_css

    # CSS defines .addon-tv-overlay-media placeholder rule
    media_css = _extract_css_rule(css_src, ".addon-tv-overlay-media")
    assert "width: 100%" in media_css
    assert "flex-shrink: 0" in media_css


def test_qa_frontend_locales_parity_and_updated_copy() -> None:
    en = _parse_locale_dict(POPUP_EN_JS)
    id_ = _parse_locale_dict(POPUP_ID_JS)

    assert set(en.keys()) == set(id_.keys())
    assert "innerHTML" not in POPUP_EN_JS.read_text(encoding="utf-8")
    assert "innerHTML" not in POPUP_ID_JS.read_text(encoding="utf-8")

    required_keys = (
        "addon.popup_tv.payloadSubtitle",
        "addon.popup_tv.payloadUnsavedHint",
        "addon.popup_tv.testConfirmBody",
        "addon.popup_tv.previewSubtitle",
    )
    for key in required_keys:
        assert key in en and en[key].strip()
        assert key in id_ and id_[key].strip()

    assert "draft" in en["addon.popup_tv.payloadSubtitle"].lower()
    assert "draft" in id_["addon.popup_tv.payloadSubtitle"].lower()
    assert "draft" in en["addon.popup_tv.payloadUnsavedHint"].lower()
    assert "draft" in id_["addon.popup_tv.payloadUnsavedHint"].lower()
    assert "draft" in en["addon.popup_tv.testConfirmBody"].lower()
    assert "draft" in id_["addon.popup_tv.testConfirmBody"].lower()
    assert "pipup" in en["addon.popup_tv.previewSubtitle"].lower()
    assert "pipup" in id_["addon.popup_tv.previewSubtitle"].lower()
