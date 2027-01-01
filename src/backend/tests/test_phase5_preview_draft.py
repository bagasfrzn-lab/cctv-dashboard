from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.addons import popup_tv as ptv
from app.config import load_settings
from app.main import create_app


def _p5_client(env: dict[str, Any], password: str) -> TestClient:
    tc = TestClient(create_app(load_settings(env)))
    assert tc.post("/api/login", json={"password": password}).status_code == 204
    return tc


def test_preview_uses_draft_config_without_persisting(fixture_env: dict[str, Any]) -> None:
    cfg_path = fixture_env["state_dir"] / "popup.json"
    if cfg_path.exists():
        cfg_path.unlink()
    tc = _p5_client(fixture_env["env"], fixture_env["password"])
    saved = tc.get("/api/addons/popup_tv/config").json()["config"]
    draft = json.loads(json.dumps(saved))
    draft["layout"]["opacity"] = 0.15
    draft["layout"]["cornerRadius"] = 30
    draft["groups"]["teman"]["title_en"] = "DRAFT TITLE"
    draft["groups"]["teman"]["message_en"] = "DRAFT MSG {name}"
    r = tc.post(
        "/api/addons/popup_tv/preview",
        json={"group": "teman", "name": "Budi", "language": "en", "config": draft},
    )
    assert r.status_code == 200
    p = r.json()["payload"]
    assert p["opacity"] == 0.15
    assert p["cornerRadius"] == 30
    assert p["title"] == "DRAFT TITLE"
    assert p["message"] == "DRAFT MSG Budi"
    assert not cfg_path.exists()

    bad = json.loads(json.dumps(draft))
    bad["layout"]["opacity"] = 2.0
    rb = tc.post(
        "/api/addons/popup_tv/preview",
        json={"group": "teman", "name": "Budi", "language": "en", "config": bad},
    )
    assert rb.status_code == 400
    assert rb.json().get("detail") == "validation failed"
    assert rb.json().get("errors")
    assert not cfg_path.exists()


def test_preview_without_config_uses_stored_config(fixture_env: dict[str, Any]) -> None:
    env = dict(fixture_env["env"])
    env["CCTV_DASH_ALLOW_ADDON_WRITES"] = "1"
    tc = _p5_client(env, fixture_env["password"])
    saved = tc.get("/api/addons/popup_tv/config").json()["config"]
    stored = json.loads(json.dumps(saved))
    stored["layout"]["opacity"] = 0.42
    stored["groups"]["teman"]["title_en"] = "STORED TITLE"
    save_r = tc.post(
        "/api/addons/popup_tv/config",
        json=stored,
        headers={"X-CCTV-CSRF": "1"},
    )
    assert save_r.status_code == 200

    # Omitted config uses stored config
    r_omitted = tc.post(
        "/api/addons/popup_tv/preview",
        json={"group": "teman", "name": "Budi", "language": "en"},
    )
    assert r_omitted.status_code == 200
    assert r_omitted.json()["payload"]["opacity"] == 0.42
    assert r_omitted.json()["payload"]["title"] == "STORED TITLE"

    # Explicit null config also uses stored config
    r_null = tc.post(
        "/api/addons/popup_tv/preview",
        json={"group": "teman", "name": "Budi", "language": "en", "config": None},
    )
    assert r_null.status_code == 200
    assert r_null.json()["payload"]["opacity"] == 0.42
    assert r_null.json()["payload"]["title"] == "STORED TITLE"


def test_test_endpoint_uses_draft_config_without_persisting(
    fixture_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_path = fixture_env["state_dir"] / "popup.json"
    if cfg_path.exists():
        cfg_path.unlink()

    env = dict(fixture_env["env"])
    env["CCTV_DASH_ALLOW_ADDON_WRITES"] = "1"
    tc = _p5_client(env, fixture_env["password"])
    saved = tc.get("/api/addons/popup_tv/config").json()["config"]
    draft = json.loads(json.dumps(saved))
    draft["provider"]["base_url"] = "http://10.88.77.66:7979"
    draft["targets"][0]["candidates"][0]["url"] = "http://10.88.77.66:7979"
    draft["layout"]["opacity"] = 0.25
    draft["groups"]["teman"]["title_en"] = "TEST DRAFT TITLE"

    captured: dict[str, Any] = {}

    async def fake_send(base_url: str, payload: dict[str, Any]) -> int:
        captured["base_url"] = base_url
        captured["payload"] = payload
        return 200

    monkeypatch.setattr(ptv, "_send_pipup_test", fake_send)
    monkeypatch.setitem(ptv._TEST_LAST, "ts", 0.0)

    r = tc.post(
        "/api/addons/popup_tv/test",
        json={
            "group": "teman",
            "name": "Budi",
            "language": "en",
            "duration_s": 50,
            "config": draft,
        },
        headers={"X-CCTV-CSRF": "1"},
    )
    assert r.status_code == 200
    assert captured["base_url"] == "http://10.88.77.66:7979"
    assert captured["payload"]["opacity"] == 0.25
    assert captured["payload"]["title"] == "TEST DRAFT TITLE"
    assert captured["payload"]["duration"] == 30  # clamped 1..30
    assert captured["payload"]["id"] == "cctv-test"
    assert not cfg_path.exists()

    # Invalid draft -> 400 and does not persist or send
    monkeypatch.setitem(ptv._TEST_LAST, "ts", 0.0)
    bad = json.loads(json.dumps(draft))
    bad["layout"]["opacity"] = 2.0
    rb = tc.post(
        "/api/addons/popup_tv/test",
        json={"group": "teman", "name": "Budi", "language": "en", "config": bad},
        headers={"X-CCTV-CSRF": "1"},
    )
    assert rb.status_code == 400
    assert rb.json().get("detail") == "validation failed"
    assert rb.json().get("errors")
    assert not cfg_path.exists()


def test_test_endpoint_draft_invalid_base_url_returns_400(
    fixture_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = dict(fixture_env["env"])
    env["CCTV_DASH_ALLOW_ADDON_WRITES"] = "1"
    tc = _p5_client(env, fixture_env["password"])
    saved = tc.get("/api/addons/popup_tv/config").json()["config"]
    bad = json.loads(json.dumps(saved))
    bad["provider"]["base_url"] = "http://10.88.77.66:7979/notify"

    called = False

    async def fake_send(base_url: str, payload: dict[str, Any]) -> int:
        nonlocal called
        called = True
        return 200

    monkeypatch.setattr(ptv, "_send_pipup_test", fake_send)
    monkeypatch.setitem(ptv._TEST_LAST, "ts", 0.0)

    r = tc.post(
        "/api/addons/popup_tv/test",
        json={"group": "teman", "config": bad},
        headers={"X-CCTV-CSRF": "1"},
    )
    assert r.status_code == 400
    assert r.json().get("detail") == "validation failed"
    assert r.json().get("errors")
    assert not called


def test_preview_and_test_guards_unchanged(fixture_env: dict[str, Any]) -> None:
    # Unauthenticated -> 401
    env_ro = dict(fixture_env["env"])
    env_ro["CCTV_DASH_ALLOW_ADDON_WRITES"] = "0"
    unauth = TestClient(create_app(load_settings(env_ro)))
    assert unauth.post("/api/addons/popup_tv/preview", json={"group": "teman"}).status_code == 401
    assert (
        unauth.post(
            "/api/addons/popup_tv/test",
            json={"group": "teman"},
            headers={"X-CCTV-CSRF": "1"},
        ).status_code
        == 401
    )

    # Flag off -> 403 on /test
    tc_ro = _p5_client(env_ro, fixture_env["password"])
    assert (
        tc_ro.post(
            "/api/addons/popup_tv/test",
            json={"group": "teman"},
            headers={"X-CCTV-CSRF": "1"},
        ).status_code
        == 403
    )

    # Missing CSRF -> 403 on /test when flag on
    env_rw = dict(fixture_env["env"])
    env_rw["CCTV_DASH_ALLOW_ADDON_WRITES"] = "1"
    tc_rw = _p5_client(env_rw, fixture_env["password"])
    assert tc_rw.post("/api/addons/popup_tv/test", json={"group": "teman"}).status_code == 403
