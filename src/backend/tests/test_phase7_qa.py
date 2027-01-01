"""Phase 7 QA E2E tests: unified popup targets v2, probe, health, preview/test & pipeline (T46).

All tests are strictly offline using TestClient, fixture_env, temp paths, and fakes/mocks.
No live TV/tablet/ADB/PiPup/systemd/config calls are ever made.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.addons import popup_probe, popup_tv as ptv
from app.config import load_settings
from app.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[3]
PIPELINE_TARGETS_PY = REPO_ROOT / "pipeline" / "popup_targets.py"
CSRF_HEADER = {"X-CCTV-CSRF": "1"}


def _load_pipeline_targets_module() -> Any:
    spec = importlib.util.spec_from_file_location("pipeline_popup_targets_qa", PIPELINE_TARGETS_PY)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["pipeline_popup_targets_qa"] = mod
    spec.loader.exec_module(mod)
    return mod


def _make_clients(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    *,
    allow_addon_writes: bool = True,
) -> tuple[TestClient, TestClient, Any]:
    cfg_dir = tmp_path / "cfg"
    env = {
        **fixture_env["env"],
        "CCTV_DASH_ALLOW_ADDON_WRITES": "1" if allow_addon_writes else "0",
        "CCTV_DASH_POPUP_CONFIG_FILE": str(cfg_dir / "popup.json"),
        "CCTV_DASH_POPUP_AUDIT_FILE": str(cfg_dir / "popup_audit.jsonl"),
        "CCTV_DASH_POPUP_BACKUP_DIR": str(cfg_dir / "popup.backups"),
        "CCTV_DASH_MOTION_URL": "http://10.99.0.13:8099",
        "CCTV_DASH_PIPUP_URL": "http://10.99.0.31:7979",
        "CCTV_DASH_SITE_NAME": "QA Home",
    }
    settings = load_settings(env)
    app = create_app(settings)
    unauth = TestClient(app)
    auth = TestClient(app)
    assert auth.post("/api/login", json={"password": fixture_env["password"]}).status_code == 204
    return unauth, auth, settings


def _two_target_v2_config(settings: Any) -> dict[str, Any]:
    cfg = ptv.default_popup_config(settings)
    cfg["targets"] = [
        {
            "id": "tv",
            "name": "Living Room TV",
            "kind": "pipup",
            "enabled": True,
            "candidates": [
                {"url": "http://10.99.0.31:7979", "media_base": "http://10.99.0.13:8099"}
            ],
            "timeout_s": 2.0,
            "allow_dreaming": True,
            "wake_when_off": False,
            "adb_serial": "10.99.0.31:5555",
            "appearance": None,
        },
        {
            "id": "tablet",
            "name": "Android Tablet",
            "kind": "pipup",
            "enabled": True,
            "candidates": [
                {"url": "http://10.99.0.23:7979", "media_base": "http://10.99.0.13:8099"},
                {"url": "http://100.64.0.12:7979", "media_base": "http://100.64.0.13:8099"},
            ],
            "timeout_s": 1.5,
            "allow_dreaming": False,
            "wake_when_off": False,
            "adb_serial": "10.99.0.23:46399",
            "appearance": {
                "layout": {
                    "opacity": 0.85,
                    "backgroundColor": "#112233",
                    "titleColor": "#AABBCC",
                },
                "groups": {
                    "teman": {"title_en": "Tablet Guest: {name}", "duration_s": 15},
                },
            },
        },
    ]
    return cfg


@pytest.fixture(autouse=True)
def _reset_caches() -> None:
    ptv._HEALTH_CACHE.update({"base_url": None, "checked_mono": None, "result": None})
    ptv._HEALTH_CACHE_BY_TARGET.clear()
    ptv._TEST_LAST["ts"] = 0.0


# ---------------------------------------------------------------------------
# 1. Legacy v1 -> v2 migration journey
# ---------------------------------------------------------------------------


def test_qa_legacy_v1_config_migrates_in_memory_and_saves_v2(
    fixture_env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, auth, settings = _make_clients(fixture_env, tmp_path)

    legacy = ptv.default_popup_config(settings)
    legacy["version"] = 1
    legacy["provider"]["base_url"] = "http://10.99.0.45:7979"
    del legacy["targets"]
    settings.popup_config_file.parent.mkdir(parents=True, exist_ok=True)
    settings.popup_config_file.write_text(json.dumps(legacy), encoding="utf-8")

    # GET returns v2 with synthesized TV target
    r_get = auth.get("/api/addons/popup_tv/config")
    assert r_get.status_code == 200
    cfg = r_get.json()["config"]
    assert cfg["version"] == 2
    assert len(cfg["targets"]) == 1
    assert cfg["targets"][0]["id"] == "tv"
    assert cfg["targets"][0]["candidates"][0] == {
        "url": "http://10.99.0.45:7979",
        "media_base": "http://10.99.0.13:8099",
    }

    # Preview default (no target_id) works with synthesized TV target
    r_prev = auth.post(
        "/api/addons/popup_tv/preview",
        json={"group": "teman", "name": "Budi", "language": "en"},
    )
    assert r_prev.status_code == 200
    assert r_prev.json()["payload"]["media"]["web"]["uri"] == "http://10.99.0.13:8099/tv.html"

    # Test default (no target_id) works with mocked _send_pipup_test
    sent: list[tuple[str, dict[str, Any]]] = []

    async def fake_send(url: str, payload: dict[str, Any]) -> int:
        sent.append((url, payload))
        return 200

    monkeypatch.setattr(ptv, "_send_pipup_test", fake_send)
    r_test = auth.post(
        "/api/addons/popup_tv/test",
        json={"group": "teman", "name": "Budi", "language": "en"},
        headers=CSRF_HEADER,
    )
    assert r_test.status_code == 200
    assert sent[0][0] == "http://10.99.0.45:7979"

    # File on disk is still v1 until explicit save
    assert json.loads(settings.popup_config_file.read_text(encoding="utf-8"))["version"] == 1

    # Save writes v2 to disk with synthesized targets
    r_save = auth.post("/api/addons/popup_tv/config", json=legacy, headers=CSRF_HEADER)
    assert r_save.status_code == 200
    assert r_save.json()["config"]["version"] == 2
    persisted = json.loads(settings.popup_config_file.read_text(encoding="utf-8"))
    assert persisted["version"] == 2
    assert len(persisted["targets"]) == 1
    assert persisted["targets"][0]["id"] == "tv"


# ---------------------------------------------------------------------------
# 2. Save v2 with overrides, validation errors, probe preserves audit/backups
# ---------------------------------------------------------------------------


def test_qa_save_v2_overrides_preview_validation_and_probe_preserves_audit(
    fixture_env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, auth, settings = _make_clients(fixture_env, tmp_path)
    cfg = _two_target_v2_config(settings)

    # First save v2 baseline + tablet appearance overrides
    r_save = auth.post("/api/addons/popup_tv/config", json=cfg, headers=CSRF_HEADER)
    assert r_save.status_code == 200

    # GET reflects saved v2 config and tablet appearance override
    r_get = auth.get("/api/addons/popup_tv/config")
    assert r_get.status_code == 200
    saved = r_get.json()["config"]
    assert saved["version"] == 2
    assert [t["id"] for t in saved["targets"]] == ["tv", "tablet"]
    tab_app = saved["targets"][1]["appearance"]
    assert tab_app["layout"]["opacity"] == 0.85
    assert tab_app["layout"]["backgroundColor"] == "#112233"
    assert tab_app["groups"]["teman"]["title_en"] == "Tablet Guest: {name}"

    # Preview target_id=tablet reflects override; target_id=tv stays base
    r_tab_prev = auth.post(
        "/api/addons/popup_tv/preview",
        json={"group": "teman", "name": "Siti", "language": "en", "target_id": "tablet"},
    )
    assert r_tab_prev.status_code == 200
    tp = r_tab_prev.json()["payload"]
    assert tp["opacity"] == 0.85
    assert tp["backgroundColor"] == "#112233"
    assert tp["titleColor"] == "#AABBCC"
    assert tp["title"] == "Tablet Guest: Siti"
    assert tp["duration"] == 15

    r_tv_prev = auth.post(
        "/api/addons/popup_tv/preview",
        json={"group": "teman", "name": "Siti", "language": "en", "target_id": "tv"},
    )
    assert r_tv_prev.status_code == 200
    assert r_tv_prev.json()["payload"]["title"] != "Tablet Guest: Siti"

    # Invalid target / appearance / URL rejected with 400 validation shape
    bad_cases = []
    c1 = copy.deepcopy(cfg)
    c1["targets"][1]["id"] = "Invalid Target!"
    bad_cases.append(c1)

    c2 = copy.deepcopy(cfg)
    c2["targets"][1]["appearance"]["layout"]["opacity"] = 2.0
    bad_cases.append(c2)

    c3 = copy.deepcopy(cfg)
    c3["targets"][1]["appearance"]["layout"]["backgroundColor"] = "not-a-hex"
    bad_cases.append(c3)

    c4 = copy.deepcopy(cfg)
    c4["targets"][1]["candidates"][0]["url"] = "http://10.99.0.23:7979/notify?x=1"
    bad_cases.append(c4)

    for bad in bad_cases:
        resp = auth.post("/api/addons/popup_tv/config", json=bad, headers=CSRF_HEADER)
        assert resp.status_code == 400
        body = resp.json()
        assert body["detail"] == "validation failed"
        assert isinstance(body["errors"], list) and len(body["errors"]) >= 1
        assert {"field", "error"} <= set(body["errors"][0].keys())

    # Snapshot config, audit, backups before probe
    cfg_bytes = settings.popup_config_file.read_bytes()
    audit_bytes = settings.popup_audit_file.read_bytes()
    backups = (
        sorted(p.name for p in settings.popup_backup_dir.iterdir())
        if settings.popup_backup_dir.exists()
        else []
    )

    monkeypatch.setattr(
        popup_probe,
        "_default_http_get",
        lambda url, timeout: (200, {"app": "pipup", "version": "1.5.0", "screenOn": True}, None),
    )
    monkeypatch.setattr(
        popup_probe,
        "_default_adb_runner",
        lambda args, timeout: (1, "", "offline"),
    )

    r_probe = auth.post("/api/addons/popup_tv/targets/probe", json={"target_id": "tablet"})
    assert r_probe.status_code == 200
    assert settings.popup_config_file.read_bytes() == cfg_bytes
    assert settings.popup_audit_file.read_bytes() == audit_bytes
    backups_after = (
        sorted(p.name for p in settings.popup_backup_dir.iterdir())
        if settings.popup_backup_dir.exists()
        else []
    )
    assert backups_after == backups


# ---------------------------------------------------------------------------
# 3. POST /targets/probe auth, ad-hoc HTTP, unknown 404, mocked ADB (2136x3200/352, Android 16)
# ---------------------------------------------------------------------------


def test_qa_probe_endpoint_auth_404_adhoc_and_mocked_adb_android16(
    fixture_env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unauth, auth, settings = _make_clients(fixture_env, tmp_path)

    # Auth required
    assert (
        unauth.post("/api/addons/popup_tv/targets/probe", json={"target_id": "tv"}).status_code
        == 401
    )

    # Unknown target_id -> 404
    assert (
        auth.post("/api/addons/popup_tv/targets/probe", json={"target_id": "does-not-exist"}).status_code
        == 404
    )

    # Shell injection serial rejected 400
    r_inj = auth.post(
        "/api/addons/popup_tv/targets/probe",
        json={
            "candidates": [
                {"url": "http://10.99.0.23:7979", "media_base": "http://10.99.0.13:8099"}
            ],
            "adb_serial": "10.99.0.23:5555; rm -rf /",
        },
    )
    assert r_inj.status_code == 400
    assert r_inj.json()["detail"] == "validation failed"

    # Mocked HTTP + ADB (display 2136x3200 / density 352, Android 16, permissions)
    def fake_http(url: str, timeout: float) -> tuple[int, dict[str, Any] | None, str | None]:
        assert timeout <= 2.0
        return (
            200,
            {
                "app": "pipup",
                "version": "1.5.0",
                "source": "tablet",
                "device": {"model": "Android Tablet", "manufacturer": "Xiaomi", "android": "16"},
                "screenOn": True,
                "dreaming": False,
                "visible": False,
                "permissions": {
                    "overlay": True,
                    "notifications": True,
                    "autoStart": True,
                    "installPackages": False,
                    "accessibility": True,
                    "usage": False,
                },
                "power": {"canWake": True},
                "id": "cctv",
                "name": "tablet",
                "uptime": 420,
                "popupsShown": 12,
                "watchdogCleanups": 0,
            },
            None,
        )

    def fake_adb(args: list[str], timeout: float) -> tuple[int, str, str]:
        assert isinstance(args, list) and timeout <= 3.0
        cmd = args[1:]
        if cmd[-1] == "get-state":
            return 0, "device", ""
        if "getprop" in cmd:
            return (
                0,
                "[ro.product.model]: [Android Tablet]\n"
                "[ro.product.brand]: [Android]\n"
                "[ro.build.version.release]: [16]\n"
                "[ro.build.version.sdk]: [36]\n"
                "[ro.build.display.id]: [BP2A.250605.031]\n"
                "[ro.mi.os.version.name]: [OS3.0]\n"
                "[ro.product.cpu.abi]: [arm64-v8a]\n"
                "[ro.serialno]: [TAB16QA]\n",
                "",
            )
        if cmd[-2:] == ["wm", "size"]:
            return 0, "Physical size: 2136x3200\n", ""
        if cmd[-2:] == ["wm", "density"]:
            return 0, "Physical density: 352\n", ""
        if cmd[-2:] == ["dumpsys", "power"]:
            return 0, "  mWakefulness=Awake\n", ""
        if "package" in cmd:
            return (
                0,
                "    versionName=1.5.0\n"
                "      android.permission.POST_NOTIFICATIONS: granted=true\n",
                "",
            )
        if "appops" in cmd:
            return 0, "SYSTEM_ALERT_WINDOW: allow\n", ""
        if "enabled_accessibility_services" in cmd:
            return 0, "nl.rogro82.pipup/.KeepAliveService\n", ""
        if "whitelist" in cmd:
            return 0, "user,nl.rogro82.pipup,10321\n", ""
        if cmd[-3:] == ["ip", "-4", "addr"]:
            return 0, "2: wlan0: inet 10.99.0.23/24\n", ""
        return 1, "", "unexpected"

    monkeypatch.setattr(popup_probe, "_default_http_get", fake_http)
    monkeypatch.setattr(popup_probe, "_default_adb_runner", fake_adb)

    r_adhoc = auth.post(
        "/api/addons/popup_tv/targets/probe",
        json={
            "candidates": [
                {"url": "http://10.99.0.23:7979", "media_base": "http://10.99.0.13:8099"}
            ],
            "adb_serial": "10.99.0.23:46399",
        },
    )
    assert r_adhoc.status_code == 200
    data = r_adhoc.json()
    assert data["target_id"] is None
    assert data["selected_url"] == "http://10.99.0.23:7979"
    assert data["pipup"]["version"] == "1.5.0"
    assert data["android"]["release"] == "16"
    assert data["android"]["sdk"] == 36
    assert data["android"]["screen"] == {
        "width": 2136,
        "height": 3200,
        "density": 352,
        "override_density": None,
    }
    assert data["permissions"] == {
        "overlay": True,
        "notifications": True,
        "auto_start": True,
        "accessibility": True,
        "battery_whitelist": True,
        "adb_authorized": True,
    }
    assert {d["key"]: d["status"] for d in data["dependencies"]} == {
        "pipup": "ok",
        "overlay": "ok",
        "notifications": "ok",
        "accessibility": "ok",
        "battery_whitelist": "ok",
        "adb": "ok",
    }
    assert data["raw"]["adb_error"] is None
    assert not settings.popup_config_file.exists()
    assert not settings.popup_audit_file.exists()


# ---------------------------------------------------------------------------
# 4. Health default/TV vs target=tablet, ?fresh=1, unknown 404, unauth 401
# ---------------------------------------------------------------------------


def test_qa_health_tv_vs_tablet_fresh_404_and_auth(
    fixture_env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unauth, auth, settings = _make_clients(fixture_env, tmp_path)
    cfg = _two_target_v2_config(settings)
    assert auth.post("/api/addons/popup_tv/config", json=cfg, headers=CSRF_HEADER).status_code == 200

    assert unauth.get("/api/addons/popup_tv/health").status_code == 401
    assert unauth.get("/api/addons/popup_tv/health?target=tablet&fresh=1").status_code == 401
    assert auth.get("/api/addons/popup_tv/health?target=unknown").status_code == 404

    clock = {"mono": 500.0}

    async def fake_state(base_url: str, timeout: float = 2.0) -> dict[str, Any]:
        if "10.99.0.23" in base_url:
            raise httpx.ConnectError("lan unavailable")
        return {"screenOn": True, "dreaming": False, "visible": False, "popups": []}

    monkeypatch.setattr(ptv, "_probe_pipup_state", fake_state)
    monkeypatch.setattr(ptv, "_health_monotonic", lambda: clock["mono"])

    (settings.motion_logs_dir / "tv_events.jsonl").write_text(
        json.dumps({"type": "popup_notify", "ts": "2027-01-01 11:00:00"}) + "\n",
        encoding="utf-8",
    )
    (settings.motion_logs_dir / "popup_targets.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "target": "tablet",
                        "type": "popup_notify",
                        "ok": True,
                        "code": 200,
                        "ts": "2027-01-01 11:05:00",
                    }
                ),
                json.dumps(
                    {
                        "target": "tablet",
                        "type": "target_error",
                        "ok": False,
                        "error": "connect timeout",
                        "ts": "2027-01-01 11:07:00",
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    tv = auth.get("/api/addons/popup_tv/health").json()
    assert tv["target_id"] == "tv"
    assert tv["url"] == "http://10.99.0.31:7979"
    assert tv["last_popup_at"] == "2027-01-01 11:00:00"
    assert tv["last_error_active"] is False

    tab = auth.get("/api/addons/popup_tv/health?target=tablet").json()
    assert tab["target_id"] == "tablet"
    assert tab["target_name"] == "Android Tablet"
    assert tab["url"] == "http://100.64.0.12:7979"
    assert tab["reachable"] is True
    assert tab["cached"] is False
    assert tab["last_popup_at"] == "2027-01-01 11:05:00"
    assert tab["last_error"] == {
        "ts": "2027-01-01 11:07:00",
        "type": "target_error",
        "message": "connect timeout",
    }
    assert tab["last_error_active"] is True

    clock["mono"] = 504.0
    assert auth.get("/api/addons/popup_tv/health?target=tablet").json()["cached"] is True
    assert auth.get("/api/addons/popup_tv/health?target=tablet&fresh=1").json()["cached"] is False


# ---------------------------------------------------------------------------
# 5. /test target_id + draft appearance, guards, no persistence
# ---------------------------------------------------------------------------


def test_qa_test_target_id_draft_appearance_and_guards(
    fixture_env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, auth, settings = _make_clients(fixture_env, tmp_path, allow_addon_writes=True)
    cfg = _two_target_v2_config(settings)
    assert auth.post("/api/addons/popup_tv/config", json=cfg, headers=CSRF_HEADER).status_code == 200
    cfg_bytes_before = settings.popup_config_file.read_bytes()

    sent: list[tuple[str, dict[str, Any]]] = []

    async def fake_probe(url: str, timeout: float = 2.0) -> dict[str, Any]:
        return {"screenOn": True}

    async def fake_send(url: str, payload: dict[str, Any]) -> int:
        sent.append((url, payload))
        return 200

    monkeypatch.setattr(ptv, "_probe_pipup_state", fake_probe)
    monkeypatch.setattr(ptv, "_send_pipup_test", fake_send)

    draft = copy.deepcopy(cfg)
    draft["targets"][1]["appearance"]["layout"]["opacity"] = 0.55
    draft["targets"][1]["appearance"]["layout"]["backgroundColor"] = "#445566"
    draft["targets"][1]["appearance"]["groups"]["teman"]["title_en"] = "DRAFT TAB: {name}"

    r_ok = auth.post(
        "/api/addons/popup_tv/test",
        json={
            "group": "teman",
            "name": "Rina",
            "language": "en",
            "target_id": "tablet",
            "config": draft,
        },
        headers=CSRF_HEADER,
    )
    assert r_ok.status_code == 200
    assert len(sent) == 1
    assert sent[0][0] == "http://10.99.0.23:7979"
    assert sent[0][1]["opacity"] == 0.55
    assert sent[0][1]["backgroundColor"] == "#445566"
    assert sent[0][1]["title"] == "DRAFT TAB: Rina"
    assert settings.popup_config_file.read_bytes() == cfg_bytes_before

    # Missing CSRF -> 403
    r_no_csrf = auth.post(
        "/api/addons/popup_tv/test",
        json={"group": "teman", "target_id": "tablet", "config": draft},
    )
    assert r_no_csrf.status_code == 403

    # Flag off -> 403
    _, ro_auth, _ = _make_clients(fixture_env, tmp_path / "ro", allow_addon_writes=False)
    r_flag = ro_auth.post(
        "/api/addons/popup_tv/test",
        json={"group": "teman", "target_id": "tablet", "config": draft},
        headers=CSRF_HEADER,
    )
    assert r_flag.status_code == 403


# ---------------------------------------------------------------------------
# 6. Pipeline cross-module integration (load v2 targets, appearance merge, wake_when_off)
# ---------------------------------------------------------------------------


def test_qa_pipeline_loads_backend_v2_config_and_wake_when_off(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    pt = _load_pipeline_targets_module()
    _, auth, settings = _make_clients(fixture_env, tmp_path)
    cfg = _two_target_v2_config(settings)
    cfg["targets"][1]["wake_when_off"] = True
    assert auth.post("/api/addons/popup_tv/config", json=cfg, headers=CSRF_HEADER).status_code == 200
    persisted = json.loads(settings.popup_config_file.read_text(encoding="utf-8"))

    targets = pt.load_targets_from_config(
        persisted, "http://10.99.0.31:7979", "http://10.99.0.13:8099"
    )
    assert [t["id"] for t in targets] == ["tv", "tablet"]
    tab_target = targets[1]
    assert tab_target["wake_when_off"] is True

    merged = pt.effective_popup_config(persisted, tab_target)
    assert merged["layout"]["opacity"] == 0.85
    assert merged["layout"]["backgroundColor"] == "#112233"
    assert merged["groups"]["teman"]["title_en"] == "Tablet Guest: {name}"

    class _Resp:
        def __init__(self, code: int, data: dict[str, Any] | None = None) -> None:
            self.status_code = code
            self._data = data or {}

        def json(self) -> dict[str, Any]:
            return self._data

    class _FakeSession:
        def __init__(self) -> None:
            self.power_calls: list[str] = []
            self.notify_calls: list[tuple[str, dict[str, Any]]] = []
            self.tab_screen_on = False

        def get(self, url: str, timeout: float = 2.0) -> _Resp:
            if "10.99.0.31" in url:
                return _Resp(200, {"screenOn": True, "dreaming": False})
            if "10.99.0.23" in url:
                return _Resp(200, {"screenOn": self.tab_screen_on, "dreaming": False})
            return _Resp(503)

        def post(
            self,
            url: str,
            params: dict[str, Any] | None = None,
            json: dict[str, Any] | None = None,
            timeout: float = 3.0,
        ) -> _Resp:
            if url.endswith("/power") and params == {"state": "on"}:
                self.power_calls.append(url)
                self.tab_screen_on = True
                return _Resp(200, {"ok": True})
            if url.endswith("/notify") and json is not None:
                self.notify_calls.append((url, json))
                return _Resp(200, {"ok": True})
            return _Resp(500)

    sess = _FakeSession()

    def builder(target: dict[str, Any], cand: dict[str, Any]) -> dict[str, Any]:
        eff = pt.effective_popup_config(persisted, target)
        return {
            "id": "cctv-qa",
            "opacity": eff["layout"]["opacity"],
            "title": eff["groups"]["teman"]["title_en"].replace("{name}", "QA"),
            "media": {"web": {"uri": f"{cand['media_base']}/tv.html"}},
        }

    results = pt.dispatch_notify({}, targets, sess, payload_builder=builder)
    by_id = {r["target_id"]: r for r in results}
    assert by_id["tv"]["status"] == "ok"
    assert by_id["tablet"]["status"] == "ok"
    assert sess.power_calls == ["http://10.99.0.23:7979/power"]
    sent_by_url = dict(sess.notify_calls)
    assert sent_by_url["http://10.99.0.23:7979/notify"]["opacity"] == 0.85
    assert sent_by_url["http://10.99.0.23:7979/notify"]["title"] == "Tablet Guest: QA"
