"""Phase 4 QA end-to-end & static contract tests (T38).

Covers the owner-visible journey across:
- Dashboard backend API: GET /api/addons/popup_tv/health (unreachable -> recovered,
  last_error_active semantics, ?fresh=1 cache bypass, 10 s cache hit, 401 auth wall).
- Dashboard frontend static contract: api.js fresh query wiring, EN/ID locale parity
  and updated offline strings, popup_tv.js active-error-only gating and offline hint,
  CSP-safe DOM (zero innerHTML).
- Pipeline watchdog static contract: test_pipup_guard.py scenario coverage and
  systemd unit references (pipup_guard.py + 1-minute timer).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.addons import popup_tv
from app.config import load_settings
from app.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[3]
FRONTEND_DIR = REPO_ROOT / "src" / "frontend"
PIPELINE_DIR = REPO_ROOT / "pipeline"

EXPECTED_HEALTH_KEYS = {
    "target_id",
    "target_name",
    "url",
    "reachable",
    "screen_on",
    "dreaming",
    "visible",
    "popup_id",
    "checked_at",
    "cached",
    "last_error",
    "last_error_active",
    "last_popup_at",
}


def _reset_health_cache() -> None:
    popup_tv._HEALTH_CACHE.update({"base_url": None, "checked_mono": None, "result": None})


def _auth_client(env: dict[str, Any], password: str) -> TestClient:
    tc = TestClient(create_app(load_settings(env)))
    assert tc.post("/api/login", json={"password": password}).status_code == 204
    return tc


def _parse_locale_keys(path: Path) -> set[str]:
    text = path.read_text(encoding="utf-8")
    return set(re.findall(r'^\s*"([^"]+)"\s*:', text, flags=re.MULTILINE))


def test_phase4_qa_e2e_unreachable_then_recovered_and_fresh_cache(
    fixture_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reset_health_cache()
    clock = {"mono": 1000.0}
    probe_calls = {"n": 0}
    site_times = iter(
        [
            "2027-01-01 22:05:10",
            "2027-01-01 22:06:10",
            "2027-01-01 22:06:12",
        ]
    )

    monkeypatch.setattr(popup_tv, "_health_monotonic", lambda: clock["mono"])
    monkeypatch.setattr(popup_tv, "_now_site_str", lambda _s: next(site_times))

    # Step 1: PiPup unreachable with tv_unreachable as newest event in tv_events.jsonl.
    tv_log = fixture_env["motion_logs_dir"] / "tv_events.jsonl"
    error_ts = "2027-01-01 22:05:00"
    tv_log.write_text(
        "\n".join(
            [
                json.dumps({"type": "popup_notify", "group": "teman", "ts": "2027-01-01 22:00:00"}),
                json.dumps({"type": "tv_unreachable", "err": "connect refused", "ts": error_ts}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    async def fake_probe_down(base_url: str, timeout: float = 2.0) -> dict[str, Any]:
        probe_calls["n"] += 1
        assert timeout <= 2.0
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(popup_tv, "_probe_pipup_state", fake_probe_down)

    tc = _auth_client(fixture_env["env"], fixture_env["password"])
    r1 = tc.get("/api/addons/popup_tv/health")
    assert r1.status_code == 200
    b1 = r1.json()
    assert set(b1.keys()) == EXPECTED_HEALTH_KEYS
    assert b1["reachable"] is False
    assert b1["last_error_active"] is True
    assert b1["last_error"] is not None
    assert b1["last_error"]["ts"] == error_ts
    assert b1["last_error"]["type"] == "tv_unreachable"
    assert b1["last_popup_at"] == "2027-01-01 22:00:00"
    assert b1["checked_at"] == "2027-01-01 22:05:10"
    assert b1["cached"] is False
    assert probe_calls["n"] == 1

    # Step 2: Append healthy tv_state after the error and simulate PiPup recovery (200).
    with tv_log.open("a", encoding="utf-8") as fh:
        fh.write(
            json.dumps(
                {
                    "type": "tv_state",
                    "screenOn": True,
                    "dreaming": False,
                    "visible": False,
                    "mediaError": None,
                    "ts": "2027-01-01 22:06:00",
                }
            )
            + "\n"
        )

    async def fake_probe_up(base_url: str, timeout: float = 2.0) -> dict[str, Any]:
        probe_calls["n"] += 1
        assert timeout <= 2.0
        return {"screenOn": True, "dreaming": False, "visible": False, "popups": []}

    monkeypatch.setattr(popup_tv, "_probe_pipup_state", fake_probe_up)

    # Inside the 10s cache window, ?fresh=1 forces a new probe.
    clock["mono"] = 1002.0
    r2 = tc.get("/api/addons/popup_tv/health?fresh=1")
    assert r2.status_code == 200
    b2 = r2.json()
    assert b2["reachable"] is True
    assert b2["cached"] is False
    assert b2["checked_at"] == "2027-01-01 22:06:10"
    assert b2["last_error"] is not None
    assert b2["last_error"]["ts"] == error_ts
    assert b2["last_error"]["type"] == "tv_unreachable"
    assert b2["last_error_active"] is False
    assert probe_calls["n"] == 2

    # Next default call inside the 10s cache window uses cache.
    clock["mono"] = 1005.0
    r3 = tc.get("/api/addons/popup_tv/health")
    assert r3.status_code == 200
    b3 = r3.json()
    assert b3["reachable"] is True
    assert b3["cached"] is True
    assert b3["checked_at"] == "2027-01-01 22:06:10"
    assert b3["last_error_active"] is False
    assert probe_calls["n"] == 2

    # Unauthenticated ?fresh=1 remains 401.
    unauth = TestClient(create_app(load_settings(fixture_env["env"])))
    assert unauth.get("/api/addons/popup_tv/health?fresh=1").status_code == 401


def test_phase4_qa_frontend_static_contracts() -> None:
    api_js = (FRONTEND_DIR / "js" / "api.js").read_text(encoding="utf-8")
    popup_js = (FRONTEND_DIR / "js" / "addons" / "popup_tv.js").read_text(encoding="utf-8")
    en_path = FRONTEND_DIR / "js" / "addons" / "popup_tv.en.js"
    id_path = FRONTEND_DIR / "js" / "addons" / "popup_tv.id.js"
    en_js = en_path.read_text(encoding="utf-8")
    id_js = id_path.read_text(encoding="utf-8")

    # api.js sends ?target=<id>&fresh=1 for addonPopupHealth({ fresh, target }).
    assert "addonPopupHealth({ fresh = false, target = null } = {})" in api_js
    assert 'buildQuery({ target, ...(fresh ? { fresh: "1" } : {}) })' in api_js
    assert 'request(fresh ? "/api/addons/popup_tv/health?fresh=1" : "/api/addons/popup_tv/health")' in api_js

    # EN/ID locales contain healthOfflineHint, updated healthOffline, and full key parity.
    assert '"addon.popup_tv.healthOffline": "PiPup unreachable"' in en_js
    assert '"addon.popup_tv.healthOfflineHint":' in en_js
    assert "port 7979" in en_js

    assert '"addon.popup_tv.healthOffline": "PiPup tidak terjangkau"' in id_js
    assert '"addon.popup_tv.healthOfflineHint":' in id_js
    assert "port 7979" in id_js

    assert _parse_locale_keys(en_path) == _parse_locale_keys(id_path)

    # popup_tv.js gates error block on last_error_active, renders hint when unreachable,
    # uses fresh refresh, and avoids innerHTML.
    assert "api.addonPopupHealth({ fresh: force === true })" in popup_js
    assert "loadHealth(true)" in popup_js
    assert "if (lastErr && data.last_error_active !== false)" in popup_js
    assert "if (!reachable)" in popup_js
    assert 't("addon.popup_tv.healthOfflineHint")' in popup_js
    assert ".innerHTML" not in popup_js
    assert "innerHTML" not in api_js


def test_phase4_qa_pipeline_watchdog_static_contracts() -> None:
    guard_tests = (PIPELINE_DIR / "tests" / "test_pipup_guard.py").read_text(encoding="utf-8")
    service = (PIPELINE_DIR / "units" / "cctv-pipup-guard.service").read_text(encoding="utf-8")
    timer = (PIPELINE_DIR / "units" / "cctv-pipup-guard.timer").read_text(encoding="utf-8")

    # Ensure pipeline test suite covers all required watchdog scenarios.
    for marker in (
        "pipup_ok",
        "tv_adb_unreachable",
        "tv_asleep_skip",
        "pipup_recovered",
        "pipup_recover_failed",
        "cooldown_skip",
        "mWakefulness=Asleep",
    ):
        assert marker in guard_tests, f"Missing watchdog scenario marker: {marker}"

    # Unit files reference pipup_guard.py and a 1-minute timer.
    assert "Type=oneshot" in service
    assert "pipup_guard.py" in service
    assert "OnBootSec=1min" in timer
    assert "OnUnitActiveSec=1min" in timer
    assert "WantedBy=timers.target" in timer
