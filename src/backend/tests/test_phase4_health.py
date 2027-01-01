"""Phase 4 tests for GET /api/addons/popup_tv/health clarity (T37)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.addons import popup_tv
from app.config import load_settings
from app.main import create_app


def _phase4_client(env: dict[str, Any], password: str) -> TestClient:
    tc = TestClient(create_app(load_settings(env)))
    assert tc.post("/api/login", json={"password": password}).status_code == 204
    return tc


def test_phase4_health_last_error_active_and_fresh(fixture_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    popup_tv._HEALTH_CACHE.update({"base_url": None, "checked_mono": None, "result": None})
    clock = {"mono": 100.0}
    calls = {"n": 0}

    async def fake_probe(base_url: str, timeout: float = 2.0) -> dict[str, Any]:
        calls["n"] += 1
        return {"screenOn": True, "dreaming": False, "visible": False, "popups": []}

    monkeypatch.setattr(popup_tv, "_probe_pipup_state", fake_probe)
    monkeypatch.setattr(popup_tv, "_health_monotonic", lambda: clock["mono"])

    tv_log = fixture_env["motion_logs_dir"] / "tv_events.jsonl"
    tv_log.write_text("\n".join([
        json.dumps({"type": "popup_notify", "group": "teman", "ts": "2027-01-01 22:00:00"}),
        json.dumps({"type": "tv_unreachable", "err": "connect refused", "ts": "2027-01-01 22:05:00"}),
        json.dumps({"type": "tv_state", "screenOn": True, "dreaming": False, "visible": False, "mediaError": None, "ts": "2027-01-01 22:06:00"}),
    ]) + "\n", encoding="utf-8")

    tc = _phase4_client(fixture_env["env"], fixture_env["password"])
    body = tc.get("/api/addons/popup_tv/health").json()
    assert body["reachable"] is True
    assert body["last_error"] is not None and body["last_error"]["type"] == "tv_unreachable"
    assert body["last_error_active"] is False

    clock["mono"] = 101.0
    fresh = tc.get("/api/addons/popup_tv/health?fresh=1").json()
    assert fresh["cached"] is False
    assert calls["n"] == 2

    unauth = TestClient(create_app(load_settings(fixture_env["env"])))
    assert unauth.get("/api/addons/popup_tv/health?fresh=1").status_code == 401


def test_phase4_health_unreachable_newest_error_is_active(
    fixture_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    popup_tv._HEALTH_CACHE.update({"base_url": None, "checked_mono": None, "result": None})

    async def fake_probe(base_url: str, timeout: float = 2.0) -> dict[str, Any]:
        return {"screenOn": True, "dreaming": False, "visible": False, "popups": []}

    monkeypatch.setattr(popup_tv, "_probe_pipup_state", fake_probe)

    tv_log = fixture_env["motion_logs_dir"] / "tv_events.jsonl"
    tv_log.write_text(
        "\n".join([
            json.dumps({"type": "tv_state", "screenOn": True, "mediaError": None, "ts": "2027-01-01 22:00:00"}),
            json.dumps({"type": "tv_unreachable", "err": "connect timeout", "ts": "2027-01-01 22:05:00"}),
        ]) + "\n",
        encoding="utf-8",
    )

    tc = _phase4_client(fixture_env["env"], fixture_env["password"])
    body = tc.get("/api/addons/popup_tv/health").json()
    assert body["last_error"] is not None
    assert body["last_error"]["type"] == "tv_unreachable"
    assert body["last_error_active"] is True


def test_phase4_health_media_error_historical_and_active(
    fixture_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    popup_tv._HEALTH_CACHE.update({"base_url": None, "checked_mono": None, "result": None})

    async def fake_probe(base_url: str, timeout: float = 2.0) -> dict[str, Any]:
        return {"screenOn": True, "dreaming": False, "visible": False, "popups": []}

    monkeypatch.setattr(popup_tv, "_probe_pipup_state", fake_probe)

    tv_log = fixture_env["motion_logs_dir"] / "tv_events.jsonl"
    # Active mediaError (no newer healthy tv_state)
    tv_log.write_text(
        "\n".join([
            json.dumps({"type": "tv_state", "mediaError": None, "ts": "2027-01-01 22:00:00"}),
            json.dumps({"type": "tv_state", "mediaError": "decode failed", "ts": "2027-01-01 22:01:00"}),
        ]) + "\n",
        encoding="utf-8",
    )
    tc = _phase4_client(fixture_env["env"], fixture_env["password"])
    b1 = tc.get("/api/addons/popup_tv/health?fresh=1").json()
    assert b1["last_error"] == {
        "ts": "2027-01-01 22:01:00",
        "type": "tv_state",
        "message": "decode failed",
    }
    assert b1["last_error_active"] is True

    # Recovered mediaError (newer healthy tv_state)
    tv_log.write_text(
        "\n".join([
            json.dumps({"type": "tv_state", "mediaError": "decode failed", "ts": "2027-01-01 22:01:00"}),
            json.dumps({"type": "tv_state", "mediaError": None, "ts": "2027-01-01 22:02:00"}),
        ]) + "\n",
        encoding="utf-8",
    )
    b2 = tc.get("/api/addons/popup_tv/health?fresh=1").json()
    assert b2["last_error"] == {
        "ts": "2027-01-01 22:01:00",
        "type": "tv_state",
        "message": "decode failed",
    }
    assert b2["last_error_active"] is False


def test_phase4_health_fresh_bypasses_cache_and_updates_it(
    fixture_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    popup_tv._HEALTH_CACHE.update({"base_url": None, "checked_mono": None, "result": None})
    clock = {"mono": 500.0}
    calls = {"n": 0}

    async def fake_probe(base_url: str, timeout: float = 2.0) -> dict[str, Any]:
        calls["n"] += 1
        return {"screenOn": True, "dreaming": False, "visible": calls["n"] >= 2, "popups": []}

    monkeypatch.setattr(popup_tv, "_probe_pipup_state", fake_probe)
    monkeypatch.setattr(popup_tv, "_health_monotonic", lambda: clock["mono"])

    tc = _phase4_client(fixture_env["env"], fixture_env["password"])

    r1 = tc.get("/api/addons/popup_tv/health").json()
    assert r1["cached"] is False
    assert r1["visible"] is False
    assert calls["n"] == 1

    # Default hit within 10s stays cached
    clock["mono"] = 502.0
    r2 = tc.get("/api/addons/popup_tv/health").json()
    assert r2["cached"] is True
    assert r2["visible"] is False
    assert calls["n"] == 1

    # fresh=true bypasses cache and writes new result
    clock["mono"] = 503.0
    r3 = tc.get("/api/addons/popup_tv/health?fresh=true").json()
    assert r3["cached"] is False
    assert r3["visible"] is True
    assert calls["n"] == 2

    # Subsequent default hit returns the newly cached result
    clock["mono"] = 504.0
    r4 = tc.get("/api/addons/popup_tv/health").json()
    assert r4["cached"] is True
    assert r4["visible"] is True
    assert calls["n"] == 2


def test_phase4_health_config_invalid_sets_last_error_active_true(
    fixture_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    popup_tv._HEALTH_CACHE.update({"base_url": None, "checked_mono": None, "result": None})

    async def fake_probe(base_url: str, timeout: float = 2.0) -> dict[str, Any]:
        return {}

    monkeypatch.setattr(popup_tv, "_probe_pipup_state", fake_probe)

    env = dict(fixture_env["env"])
    env["CCTV_DASH_PIPUP_URL"] = "http://127.0.0.1:7979/bad-path"
    tc = _phase4_client(env, fixture_env["password"])

    body = tc.get("/api/addons/popup_tv/health").json()
    assert body["reachable"] is False
    assert body["last_error"] is not None
    assert body["last_error"]["type"] == "config_invalid"
    assert body["last_error_active"] is True
