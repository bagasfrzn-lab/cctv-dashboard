"""Phase 7 tests: popup config v2, targets probe, per-target health/preview/test (T44)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.addons import popup_probe, popup_tv as ptv
from app.config import load_settings
from app.main import create_app

CSRF_HEADER = {"X-CCTV-CSRF": "1"}

EXPECTED_PROBE_KEYS = {
    "probed_at",
    "target_id",
    "name",
    "kind",
    "candidates",
    "selected_url",
    "pipup",
    "android",
    "permissions",
    "dependencies",
    "raw",
}


def _make_client(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    *,
    allow_writes: bool = True,
) -> tuple[TestClient, TestClient, Any]:
    cfg_dir = tmp_path / "cfg"
    env = {
        **fixture_env["env"],
        "CCTV_DASH_ALLOW_ADDON_WRITES": "1" if allow_writes else "0",
        "CCTV_DASH_POPUP_CONFIG_FILE": str(cfg_dir / "popup.json"),
        "CCTV_DASH_POPUP_AUDIT_FILE": str(cfg_dir / "popup_audit.jsonl"),
        "CCTV_DASH_POPUP_BACKUP_DIR": str(cfg_dir / "popup.backups"),
        "CCTV_DASH_MOTION_URL": "http://192.0.2.13:8099",
        "CCTV_DASH_PIPUP_URL": "http://192.0.2.31:7979",
        "CCTV_DASH_SITE_NAME": "Test Home",
    }
    settings = load_settings(env)
    app = create_app(settings)
    unauth = TestClient(app)
    auth = TestClient(app)
    assert auth.post("/api/login", json={"password": fixture_env["password"]}).status_code == 204
    return unauth, auth, settings


def _v2_two_target_config(settings: Any) -> dict[str, Any]:
    cfg = ptv.default_popup_config(settings)
    cfg["targets"] = [
        {
            "id": "tv",
            "name": "Living Room TV",
            "kind": "pipup",
            "enabled": True,
            "candidates": [
                {"url": "http://192.0.2.31:7979", "media_base": "http://192.0.2.13:8099"}
            ],
            "timeout_s": 2.0,
            "allow_dreaming": True,
            "wake_when_off": False,
            "adb_serial": "192.0.2.31:5555",
            "appearance": None,
        },
        {
            "id": "tablet",
            "name": "Android Tablet",
            "kind": "pipup",
            "enabled": True,
            "candidates": [
                {"url": "http://192.0.2.23:7979", "media_base": "http://192.0.2.13:8099"},
                {"url": "http://100.64.0.23:7979", "media_base": "http://100.64.0.13:8099"},
            ],
            "timeout_s": 1.5,
            "allow_dreaming": False,
            "wake_when_off": False,
            "adb_serial": "192.0.2.23:46399",
            "appearance": {
                "layout": {"width": 480, "height": 270, "opacity": 0.9},
                "groups": {
                    "teman": {"title_en": "Tablet Visitor: {name}", "duration_s": 12},
                    "tidak_dikenal": {"duration_s": 40},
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
# Config v2 defaults, v1 migration, validation
# ---------------------------------------------------------------------------


def test_default_config_v2_and_v1_migration(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    _, auth, settings = _make_client(fixture_env, tmp_path)

    # Default config is v2 with synthesized TV target
    defaults = ptv.default_popup_config(settings)
    assert defaults["version"] == 2
    assert len(defaults["targets"]) == 1
    tv = defaults["targets"][0]
    assert tv == {
        "id": "tv",
        "name": "TV",
        "kind": "pipup",
        "enabled": True,
        "candidates": [
            {"url": "http://192.0.2.31:7979", "media_base": "http://192.0.2.13:8099"}
        ],
        "timeout_s": 2.0,
        "allow_dreaming": True,
        "wake_when_off": False,
        "adb_serial": None,
        "appearance": None,
    }

    # Legacy v1 file on disk auto-synthesizes default TV target in memory on GET
    v1_cfg = copy.deepcopy(defaults)
    v1_cfg["version"] = 1
    v1_cfg["provider"]["base_url"] = "http://10.20.30.40:7979"
    del v1_cfg["targets"]
    settings.popup_config_file.parent.mkdir(parents=True, exist_ok=True)
    settings.popup_config_file.write_text(json.dumps(v1_cfg), encoding="utf-8")

    r_get = auth.get("/api/addons/popup_tv/config")
    assert r_get.status_code == 200
    body = r_get.json()["config"]
    assert body["version"] == 2
    assert len(body["targets"]) == 1
    assert body["targets"][0]["id"] == "tv"
    assert body["targets"][0]["candidates"][0]["url"] == "http://10.20.30.40:7979"
    assert body["targets"][0]["candidates"][0]["media_base"] == "http://192.0.2.13:8099"

    # Saving v1 upgrades persisted file to v2
    r_save = auth.post("/api/addons/popup_tv/config", json=v1_cfg, headers=CSRF_HEADER)
    assert r_save.status_code == 200
    saved = r_save.json()["config"]
    assert saved["version"] == 2
    assert saved["targets"][0]["id"] == "tv"
    persisted = json.loads(settings.popup_config_file.read_text(encoding="utf-8"))
    assert persisted["version"] == 2
    assert len(persisted["targets"]) == 1


@pytest.mark.parametrize(
    "mutator",
    [
        lambda c: c.__setitem__("version", 3),
        lambda c: c.__setitem__("targets", []),
        lambda c: c.__setitem__("targets", [copy.deepcopy(c["targets"][0])] * 17),
        lambda c: c["targets"][0].__setitem__("id", "Bad ID!"),
        lambda c: c["targets"][1].__setitem__("id", "tv"),  # duplicate id
        lambda c: c["targets"][0].__setitem__("name", ""),
        lambda c: c["targets"][0].__setitem__("name", "x" * 65),
        lambda c: c["targets"][0].__setitem__("kind", "webhook"),
        lambda c: c["targets"][0].__setitem__("enabled", "yes"),
        lambda c: c["targets"][0].__setitem__("unknown_key", 1),
        lambda c: c["targets"][0].__setitem__("candidates", []),
        lambda c: c["targets"][0].__setitem__(
            "candidates",
            [{"url": "http://10.0.0.1:7979", "media_base": "http://10.0.0.2:8099"}] * 9,
        ),
        lambda c: c["targets"][0]["candidates"][0].__setitem__(
            "url", "http://10.0.0.1:7979/notify"
        ),
        lambda c: c["targets"][0]["candidates"][0].__setitem__(
            "media_base", "ftp://10.0.0.2:8099"
        ),
        lambda c: c["targets"][0]["candidates"][0].__setitem__("extra", "nope"),
        lambda c: c["targets"][0].__setitem__("timeout_s", 0.4),
        lambda c: c["targets"][0].__setitem__("timeout_s", 5.1),
        lambda c: c["targets"][0].__setitem__("timeout_s", True),
        lambda c: c["targets"][0].__setitem__("allow_dreaming", 1),
        lambda c: c["targets"][0].__setitem__("wake_when_off", "true"),
        lambda c: c["targets"][0].__setitem__("adb_serial", "10.0.0.1; rm -rf /"),
        lambda c: c["targets"][0].__setitem__("adb_serial", "x" * 101),
        lambda c: c["targets"][1].__setitem__("appearance", "bad"),
        lambda c: c["targets"][1]["appearance"].__setitem__("extra", {}),
        lambda c: c["targets"][1]["appearance"]["layout"].__setitem__("opacity", 1.5),
        lambda c: c["targets"][1]["appearance"]["layout"].__setitem__("unknown", 1),
        lambda c: c["targets"][1]["appearance"]["groups"].__setitem__("stranger", {}),
        lambda c: c["targets"][1]["appearance"]["groups"]["teman"].__setitem__(
            "mode", "persist"
        ),
        lambda c: c["targets"][1]["appearance"]["groups"]["teman"].__setitem__(
            "title_en", "Bad {foo}"
        ),
        lambda c: c["targets"][1]["appearance"]["groups"]["teman"].__setitem__("extra", 1),
    ],
)
def test_v2_target_and_appearance_validation_errors(
    fixture_env: dict[str, Any], tmp_path: Path, mutator: Any
) -> None:
    _, auth, settings = _make_client(fixture_env, tmp_path)
    cfg = _v2_two_target_config(settings)
    mutator(cfg)
    resp = auth.post("/api/addons/popup_tv/config", json=cfg, headers=CSRF_HEADER)
    assert resp.status_code == 400
    body = resp.json()
    assert body["detail"] == "validation failed"
    assert isinstance(body["errors"], list) and len(body["errors"]) >= 1
    assert "field" in body["errors"][0] and "error" in body["errors"][0]


def test_effective_appearance_merge_partial_and_non_mutating(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    _, auth, settings = _make_client(fixture_env, tmp_path)
    cfg = _v2_two_target_config(settings)
    r_save = auth.post("/api/addons/popup_tv/config", json=cfg, headers=CSRF_HEADER)
    assert r_save.status_code == 200
    saved = r_save.json()["config"]
    # Persist group duration_s in appearance override is forced to 0
    assert saved["targets"][1]["appearance"]["groups"]["tidak_dikenal"]["duration_s"] == 0

    snapshot_before = copy.deepcopy(saved)
    merged = ptv.effective_popup_config(saved, saved["targets"][1])
    assert saved == snapshot_before
    # Overridden layout keys
    assert merged["layout"]["width"] == 480
    assert merged["layout"]["height"] == 270
    assert merged["layout"]["opacity"] == 0.9
    # Inherited layout keys
    assert merged["layout"]["position"] == saved["layout"]["position"]
    assert merged["layout"]["animation"] == saved["layout"]["animation"]
    # Overridden group keys
    assert merged["groups"]["teman"]["title_en"] == "Tablet Visitor: {name}"
    assert merged["groups"]["teman"]["duration_s"] == 12
    # Inherited group keys
    assert merged["groups"]["teman"]["title_id"] == saved["groups"]["teman"]["title_id"]
    assert merged["groups"]["keluarga"] == saved["groups"]["keluarga"]


# ---------------------------------------------------------------------------
# popup_probe unit tests (pure helpers + mocked HTTP/ADB)
# ---------------------------------------------------------------------------


def test_probe_helpers_parse_wm_and_getprop_and_serial() -> None:
    assert popup_probe.validate_adb_serial("192.0.2.23:46399") is True
    assert popup_probe.validate_adb_serial("emulator-5554") is True
    assert popup_probe.validate_adb_serial("[::1]:5555") is True
    assert popup_probe.validate_adb_serial("192.0.2.23; id") is False
    assert popup_probe.validate_adb_serial("bad serial") is False
    assert popup_probe.validate_adb_serial("") is False
    assert popup_probe.validate_adb_serial(None) is False

    assert popup_probe.parse_wm_size("Physical size: 1920x1080\n") == (1920, 1080)
    assert popup_probe.parse_wm_size(
        "Physical size: 2880x1800\nOverride size: 1920x1200\n"
    ) == (1920, 1200)
    assert popup_probe.parse_wm_size("unexpected") == (None, None)

    assert popup_probe.parse_wm_density("Physical density: 320\n") == (320, None)
    assert popup_probe.parse_wm_density(
        "Physical density: 440\nOverride density: 360\n"
    ) == (440, 360)
    assert popup_probe.parse_wm_density("unexpected") == (None, None)

    props = popup_probe.parse_getprop(
        "[ro.product.model]: [Android Tablet]\n"
        "[ro.build.version.sdk]: [35]\n"
        "garbage line\n"
    )
    assert props == {"ro.product.model": "Android Tablet", "ro.build.version.sdk": "35"}

    deps = popup_probe.parse_dependencies(
        {"version": "1.5.0"},
        {"pipup_version": "1.5.0"},
        {
            "overlay": True,
            "notifications": False,
            "auto_start": None,
            "accessibility": False,
            "battery_whitelist": True,
            "adb_authorized": None,
        },
    )
    by_key = {d["key"]: d for d in deps}
    assert by_key["pipup"]["status"] == "ok"
    assert by_key["overlay"]["status"] == "ok"
    assert by_key["notifications"]["status"] == "missing"
    assert by_key["accessibility"]["status"] == "warn"
    assert by_key["battery_whitelist"]["status"] == "ok"
    assert by_key["adb"]["status"] == "unknown"


def test_probe_target_http_failover_and_mocked_adb(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    _, _, settings = _make_client(fixture_env, tmp_path)
    target = {
        "id": "tablet",
        "name": "Android Tablet",
        "kind": "pipup",
        "candidates": [
            {"url": "http://192.0.2.23:7979", "media_base": "http://192.0.2.13:8099"},
            {"url": "http://100.64.0.23:7979", "media_base": "http://100.64.0.13:8099"},
        ],
        "timeout_s": 1.5,
        "adb_serial": "192.0.2.23:46399",
    }

    http_calls: list[tuple[str, float]] = []

    def fake_http(url: str, timeout: float) -> tuple[int, dict[str, Any] | None, str | None]:
        http_calls.append((url, timeout))
        if "192.0.2.23" in url:
            raise httpx.ConnectError("refused")
        return (
            200,
            {
                "app": "pipup",
                "version": "1.5.0",
                "source": "tablet",
                "device": {"model": "Android Pad", "manufacturer": "Xiaomi", "android": "15"},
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
                "uptime": 1234,
                "popupsShown": 5,
                "watchdogCleanups": 0,
            },
            None,
        )

    adb_calls: list[list[str]] = []
    state_polls = {"n": 0}

    def fake_adb(args: list[str], timeout: float) -> tuple[int, str, str]:
        assert timeout <= 3.0
        assert isinstance(args, list)
        adb_calls.append(args)
        cmd = args[1:]
        if cmd[-1] == "get-state":
            state_polls["n"] += 1
            return (1, "offline", "device offline") if state_polls["n"] == 1 else (0, "device", "")
        if "connect" in cmd:
            return 0, "connected to 192.0.2.23:46399", ""
        if "getprop" in cmd:
            return (
                0,
                "[ro.product.model]: [Android Tablet]\n"
                "[ro.product.brand]: [Android]\n"
                "[ro.build.version.release]: [15]\n"
                "[ro.build.version.sdk]: [35]\n"
                "[ro.build.display.id]: [UKQ1.240116]\n"
                "[ro.mi.os.version.name]: [OS2.0]\n"
                "[ro.product.cpu.abi]: [arm64-v8a]\n"
                "[ro.serialno]: [ABC123]\n",
                "",
            )
        if cmd[-2:] == ["wm", "size"]:
            return 0, "Physical size: 2880x1800\n", ""
        if cmd[-2:] == ["wm", "density"]:
            return 0, "Physical density: 440\nOverride density: 380\n", ""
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
            return (
                0,
                "1: lo: inet 127.0.0.1/8\n2: wlan0: inet 192.0.2.23/24\n",
                "",
            )
        return 1, "", "unexpected command"

    res = popup_probe.probe_target(target, settings, http_get=fake_http, adb_runner=fake_adb)
    assert set(res.keys()) == EXPECTED_PROBE_KEYS
    assert res["target_id"] == "tablet"
    assert res["name"] == "Android Tablet"
    assert res["selected_url"] == "http://100.64.0.23:7979"
    assert len(res["candidates"]) == 2
    assert res["candidates"][0]["reachable"] is False
    assert res["candidates"][1]["reachable"] is True
    assert res["pipup"]["version"] == "1.5.0"
    assert res["android"]["model"] == "Android Tablet"
    assert res["android"]["sdk"] == 35
    assert res["android"]["screen"] == {
        "width": 2880,
        "height": 1800,
        "density": 440,
        "override_density": 380,
    }
    assert res["android"]["wakefulness"] == "Awake"
    assert res["android"]["ip_primary"] == "192.0.2.23"
    assert res["android"]["overlay_allowed"] is True
    assert res["android"]["notifications_granted"] is True
    assert res["android"]["accessibility_enabled"] is True
    assert res["android"]["battery_whitelisted"] is True
    assert res["permissions"]["adb_authorized"] is True
    assert res["raw"]["adb_error"] is None
    assert all(d["status"] == "ok" for d in res["dependencies"])
    assert any("connect" in c for c in adb_calls)
    assert all(t <= 2.0 for _, t in http_calls)


def test_parse_mdns_services_filters_and_deduplicates() -> None:
    output = (
        "List of discovered mdns services\n"
        "adb-TAB-1\t_adb-tls-connect._tcp\t192.0.2.23:45945\n"
        "adb-TAB-2\t_adb-tls-connect._tcp.\t192.0.2.23:46399\n"
        "adb-TAB-DUP\t_adb-tls-connect._tcp\t192.0.2.23:45945\n"
        "adb-OTHER\t_adb-tls-connect._tcp\t192.0.2.99:41000\n"
        "adb-LEGACY\t_adb._tcp\t192.0.2.23:5555\n"
        "adb-PAIR\t_adb-tls-pairing._tcp\t192.0.2.23:39111\n"
        "adb-BAD\t_adb-tls-connect._tcp\t192.0.2.23:notaport\n"
        "adb-EMPTY\t_adb-tls-connect._tcp\t192.0.2.23;id\n"
        "\n"
    )
    assert popup_probe._parse_mdns_services(output, "192.0.2.23") == [
        "192.0.2.23:45945",
        "192.0.2.23:46399",
    ]
    assert popup_probe._parse_mdns_services(output, "192.0.2.99") == ["192.0.2.99:41000"]
    assert popup_probe._parse_mdns_services(output, "192.0.2.1") == []
    assert popup_probe._parse_mdns_services("", "192.0.2.23") == []


def test_probe_target_mdns_discovery_success(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    _, _, settings = _make_client(fixture_env, tmp_path)
    old_serial = "192.0.2.23:46399"
    new_serial = "192.0.2.23:45945"
    target = {
        "id": "tablet",
        "name": "Android Tablet",
        "kind": "pipup",
        "candidates": [
            {"url": "http://192.0.2.23:7979", "media_base": "http://192.0.2.13:8099"}
        ],
        "adb_serial": old_serial,
    }

    def ok_http(url: str, timeout: float) -> tuple[int, dict[str, Any] | None, str | None]:
        return 200, {"app": "pipup", "version": "1.5.0", "screenOn": True}, None

    adb_calls: list[list[str]] = []

    def fake_adb(args: list[str], timeout: float) -> tuple[int, str, str]:
        adb_calls.append(args)
        cmd = args[1:]
        if cmd == ["mdns", "services"]:
            return (
                0,
                "List of discovered mdns services\n"
                f"adb-TAB-OLD\t_adb-tls-connect._tcp\t{old_serial}\n"
                f"adb-TAB-NEW\t_adb-tls-connect._tcp\t{new_serial}\n"
                "adb-OTHER\t_adb-tls-connect._tcp\t192.0.2.99:40000\n",
                "",
            )
        if cmd == ["connect", old_serial]:
            return 1, "", f"failed to connect to {old_serial}"
        if cmd == ["connect", new_serial]:
            return 0, f"connected to {new_serial}", ""
        if cmd == ["-s", old_serial, "get-state"]:
            return 1, "", f"device '{old_serial}' not found"
        if cmd == ["-s", new_serial, "get-state"]:
            return 0, "device\n", ""
        if cmd[:3] == ["-s", new_serial, "shell"]:
            shell_cmd = cmd[3:]
            if shell_cmd == ["getprop"]:
                return 0, "[ro.product.model]: [Android Tablet]\n[ro.build.version.sdk]: [35]\n", ""
            if shell_cmd == ["wm", "size"]:
                return 0, "Physical size: 2880x1800\n", ""
            if shell_cmd == ["wm", "density"]:
                return 0, "Physical density: 440\nOverride density: 380\n", ""
            return 0, "", ""
        return 1, "", f"unexpected: {cmd}"

    res = popup_probe.probe_target(target, settings, http_get=ok_http, adb_runner=fake_adb)
    assert res["permissions"]["adb_authorized"] is True
    assert res["raw"]["adb_error"] is None
    assert res["raw"]["adb_serial_used"] == new_serial
    assert res["raw"]["adb_discovered"] is True
    assert res["android"]["screen"] == {
        "width": 2880,
        "height": 1800,
        "density": 440,
        "override_density": 380,
    }
    shell_calls = [c for c in adb_calls if "shell" in c]
    assert shell_calls
    assert all(c[1:3] == ["-s", new_serial] for c in shell_calls)


def test_probe_target_mdns_discovery_failure_keeps_original_error(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    _, _, settings = _make_client(fixture_env, tmp_path)
    old_serial = "192.0.2.23:46399"
    target = {
        "id": "tablet",
        "name": "Android Tablet",
        "kind": "pipup",
        "candidates": [
            {"url": "http://192.0.2.23:7979", "media_base": "http://192.0.2.13:8099"}
        ],
        "adb_serial": old_serial,
    }

    def ok_http(url: str, timeout: float) -> tuple[int, dict[str, Any] | None, str | None]:
        return 200, {"app": "pipup", "version": "1.5.0"}, None

    def fake_adb(args: list[str], timeout: float) -> tuple[int, str, str]:
        cmd = args[1:]
        if cmd == ["mdns", "services"]:
            return (
                0,
                "List of discovered mdns services\n"
                "adb-TAB-STALE\t_adb-tls-connect._tcp\t192.0.2.23:41111\n",
                "",
            )
        if cmd[0] == "connect":
            return 1, "", "connection refused"
        if cmd[-1] == "get-state":
            return 1, "", f"device '{cmd[1]}' not found"
        return 1, "", "unexpected"

    res = popup_probe.probe_target(target, settings, http_get=ok_http, adb_runner=fake_adb)
    assert res["android"] is None
    assert res["permissions"]["adb_authorized"] is False
    assert f"device '{old_serial}' not found" in (res["raw"]["adb_error"] or "")
    assert res["raw"]["adb_serial_used"] == old_serial
    assert res["raw"]["adb_discovered"] is False


def test_probe_target_adb_failure_never_raises(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    _, _, settings = _make_client(fixture_env, tmp_path)
    target = {
        "id": "tv",
        "name": "TV",
        "kind": "pipup",
        "candidates": [{"url": "http://192.0.2.31:7979", "media_base": "http://192.0.2.13:8099"}],
        "adb_serial": "192.0.2.31:5555",
    }

    def fail_http(url: str, timeout: float) -> Any:
        raise TimeoutError("timed out")

    def fail_adb(args: list[str], timeout: float) -> Any:
        raise RuntimeError("adb exploded")

    res = popup_probe.probe_target(target, settings, http_get=fail_http, adb_runner=fail_adb)
    assert res["selected_url"] is None
    assert res["pipup"] is None
    assert res["android"] is None
    assert res["permissions"]["adb_authorized"] is False
    assert "adb exploded" in (res["raw"]["adb_error"] or "")


# ---------------------------------------------------------------------------
# POST /api/addons/popup_tv/targets/probe endpoint
# ---------------------------------------------------------------------------


def test_probe_endpoint_auth_validation_and_no_writes(
    fixture_env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unauth, auth, settings = _make_client(fixture_env, tmp_path, allow_writes=False)
    assert (
        unauth.post("/api/addons/popup_tv/targets/probe", json={"target_id": "tv"}).status_code
        == 401
    )

    # Neither / both -> 400
    assert auth.post("/api/addons/popup_tv/targets/probe", json={}).status_code == 400
    assert (
        auth.post(
            "/api/addons/popup_tv/targets/probe",
            json={
                "target_id": "tv",
                "candidates": [
                    {"url": "http://10.0.0.1:7979", "media_base": "http://10.0.0.2:8099"}
                ],
            },
        ).status_code
        == 400
    )

    # Unknown target -> 404
    assert (
        auth.post("/api/addons/popup_tv/targets/probe", json={"target_id": "missing"}).status_code
        == 404
    )

    # Invalid ad-hoc candidates / adb_serial -> 400
    r_bad = auth.post(
        "/api/addons/popup_tv/targets/probe",
        json={
            "candidates": [{"url": "http://10.0.0.1:7979/bad", "media_base": "http://10.0.0.2:8099"}],
            "adb_serial": "bad;cmd",
        },
    )
    assert r_bad.status_code == 400
    assert r_bad.json()["detail"] == "validation failed"

    captured: list[dict[str, Any]] = []

    def fake_probe(target: dict[str, Any], _settings: Any) -> dict[str, Any]:
        captured.append(target)
        return {
            "probed_at": "2027-01-01 10:00:00",
            "target_id": target.get("id"),
            "name": target.get("name"),
            "kind": "pipup",
            "candidates": [],
            "selected_url": None,
            "pipup": None,
            "android": None,
            "permissions": {
                "overlay": None,
                "notifications": None,
                "auto_start": None,
                "accessibility": None,
                "battery_whitelist": None,
                "adb_authorized": None,
            },
            "dependencies": [],
            "raw": {"adb_error": None},
        }

    monkeypatch.setattr(popup_probe, "probe_target", fake_probe)

    r_saved = auth.post("/api/addons/popup_tv/targets/probe", json={"target_id": "tv"})
    assert r_saved.status_code == 200
    assert r_saved.json()["target_id"] == "tv"

    r_adhoc = auth.post(
        "/api/addons/popup_tv/targets/probe",
        json={
            "candidates": [
                {"url": "http://192.0.2.23:7979", "media_base": "http://192.0.2.13:8099"}
            ],
            "adb_serial": "192.0.2.23:46399",
        },
    )
    assert r_adhoc.status_code == 200
    assert r_adhoc.json()["target_id"] is None
    assert captured[-1]["adb_serial"] == "192.0.2.23:46399"

    # Zero config or audit writes
    assert not settings.popup_config_file.exists()
    assert not settings.popup_audit_file.exists()


# ---------------------------------------------------------------------------
# Per-target health endpoint
# ---------------------------------------------------------------------------


def test_health_per_target_cache_logs_and_404(
    fixture_env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, auth, settings = _make_client(fixture_env, tmp_path)
    cfg = _v2_two_target_config(settings)
    assert auth.post("/api/addons/popup_tv/config", json=cfg, headers=CSRF_HEADER).status_code == 200

    # Unknown target -> 404
    assert auth.get("/api/addons/popup_tv/health?target=nope").status_code == 404

    clock = {"mono": 100.0}
    probed: list[str] = []

    async def fake_state(base_url: str, timeout: float = 2.0) -> dict[str, Any]:
        probed.append(base_url)
        if "192.0.2.23" in base_url:
            raise httpx.ConnectError("lan down")
        return {"screenOn": True, "dreaming": False, "visible": False, "popups": []}

    monkeypatch.setattr(ptv, "_probe_pipup_state", fake_state)
    monkeypatch.setattr(ptv, "_health_monotonic", lambda: clock["mono"])

    # TV logs in tv_events.jsonl; tablet logs in popup_targets.jsonl
    (settings.motion_logs_dir / "tv_events.jsonl").write_text(
        json.dumps({"type": "popup_notify", "ts": "2027-01-01 09:00:00"}) + "\n",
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
                        "ts": "2027-01-01 09:10:00",
                    }
                ),
                json.dumps(
                    {
                        "target": "tablet",
                        "type": "target_error",
                        "ok": False,
                        "error": "timeout",
                        "ts": "2027-01-01 09:12:00",
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    r_tv = auth.get("/api/addons/popup_tv/health").json()
    assert r_tv["target_id"] == "tv"
    assert r_tv["target_name"] == "Living Room TV"
    assert r_tv["url"] == "http://192.0.2.31:7979"
    assert r_tv["cached"] is False
    assert r_tv["last_popup_at"] == "2027-01-01 09:00:00"
    assert r_tv["last_error_active"] is False

    # Tablet is NOT served from TV cache; fails over to second candidate URL
    r_tab = auth.get("/api/addons/popup_tv/health?target=tablet").json()
    assert r_tab["target_id"] == "tablet"
    assert r_tab["target_name"] == "Android Tablet"
    assert r_tab["url"] == "http://100.64.0.23:7979"
    assert r_tab["reachable"] is True
    assert r_tab["cached"] is False
    assert r_tab["last_popup_at"] == "2027-01-01 09:10:00"
    assert r_tab["last_error"] == {
        "ts": "2027-01-01 09:12:00",
        "type": "target_error",
        "message": "timeout",
    }
    assert r_tab["last_error_active"] is True

    # Cached tablet hit within 10s
    clock["mono"] = 105.0
    assert auth.get("/api/addons/popup_tv/health?target=tablet").json()["cached"] is True

    # fresh=1 bypasses cache
    assert auth.get("/api/addons/popup_tv/health?target=tablet&fresh=1").json()["cached"] is False


# ---------------------------------------------------------------------------
# Preview / Test target_id, appearance merge, candidate resolution
# ---------------------------------------------------------------------------


def test_preview_and_test_target_id_appearance_and_failover(
    fixture_env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, auth, settings = _make_client(fixture_env, tmp_path)
    cfg = _v2_two_target_config(settings)
    assert auth.post("/api/addons/popup_tv/config", json=cfg, headers=CSRF_HEADER).status_code == 200

    # Unknown target_id -> 404 on both /preview and /test
    assert (
        auth.post(
            "/api/addons/popup_tv/preview", json={"group": "teman", "target_id": "ghost"}
        ).status_code
        == 404
    )
    assert (
        auth.post(
            "/api/addons/popup_tv/test",
            json={"group": "teman", "target_id": "ghost"},
            headers=CSRF_HEADER,
        ).status_code
        == 404
    )

    # Preview applies tablet appearance overrides
    r_prev = auth.post(
        "/api/addons/popup_tv/preview",
        json={"group": "teman", "name": "Budi", "language": "en", "target_id": "tablet"},
    )
    assert r_prev.status_code == 200
    p = r_prev.json()["payload"]
    assert p["title"] == "Tablet Visitor: Budi"
    assert p["duration"] == 12
    assert p["opacity"] == 0.9
    assert p["media"]["web"]["width"] == 480
    assert p["media"]["web"]["height"] == 270

    # Test with multi-candidate tablet probes in order and picks second reachable candidate
    probe_calls: list[str] = []
    sent: list[tuple[str, dict[str, Any]]] = []

    async def fake_probe(url: str, timeout: float = 2.0) -> dict[str, Any]:
        probe_calls.append(url)
        if "192.0.2.23" in url:
            raise httpx.ConnectError("down")
        return {"screenOn": True}

    async def fake_send(url: str, payload: dict[str, Any]) -> int:
        sent.append((url, payload))
        return 200

    monkeypatch.setattr(ptv, "_probe_pipup_state", fake_probe)
    monkeypatch.setattr(ptv, "_send_pipup_test", fake_send)

    r_test = auth.post(
        "/api/addons/popup_tv/test",
        json={"group": "teman", "name": "Budi", "language": "en", "target_id": "tablet"},
        headers=CSRF_HEADER,
    )
    assert r_test.status_code == 200
    assert probe_calls == ["http://192.0.2.23:7979", "http://100.64.0.23:7979"]
    assert sent[0][0] == "http://100.64.0.23:7979"
    assert sent[0][1]["title"] == "Tablet Visitor: Budi"
    assert sent[0][1]["media"]["web"]["uri"] == "http://100.64.0.13:8099/tv.html"

    # Single-candidate TV skips /state probe and sends directly
    probe_calls.clear()
    ptv._TEST_LAST["ts"] = 0.0
    r_tv = auth.post(
        "/api/addons/popup_tv/test",
        json={"group": "teman", "name": "Budi", "language": "en", "target_id": "tv"},
        headers=CSRF_HEADER,
    )
    assert r_tv.status_code == 200
    assert probe_calls == []
    assert sent[-1][0] == "http://192.0.2.31:7979"

    # All candidates unreachable -> 502 JSON
    ptv._TEST_LAST["ts"] = 0.0

    async def all_down(url: str, timeout: float = 2.0) -> dict[str, Any]:
        raise httpx.ConnectError("all down")

    monkeypatch.setattr(ptv, "_probe_pipup_state", all_down)
    r_502 = auth.post(
        "/api/addons/popup_tv/test",
        json={"group": "teman", "target_id": "tablet"},
        headers=CSRF_HEADER,
    )
    assert r_502.status_code == 502
    assert r_502.json()["detail"] == "PiPup unreachable"


# ---------------------------------------------------------------------------
# /test honors target.wake_when_off
# ---------------------------------------------------------------------------


def test_test_popup_wake_when_off_success(
    fixture_env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, auth, settings = _make_client(fixture_env, tmp_path)
    cfg = _v2_two_target_config(settings)
    cfg["targets"][1]["candidates"] = [
        {"url": "http://192.0.2.23:7979", "media_base": "http://192.0.2.13:8099"}
    ]
    cfg["targets"][1]["wake_when_off"] = True
    assert auth.post("/api/addons/popup_tv/config", json=cfg, headers=CSRF_HEADER).status_code == 200

    monkeypatch.setattr(ptv, "WAKE_POLL_INTERVAL_S", 0)
    power_calls: list[str] = []
    probe_calls: list[str] = []
    sent: list[tuple[str, dict[str, Any]]] = []

    states = iter([{"screenOn": False, "dreaming": False}, {"screenOn": False, "dreaming": False}, {"screenOn": True, "dreaming": False}])

    async def fake_probe(url: str, timeout: float = 2.0) -> dict[str, Any]:
        probe_calls.append(url)
        return next(states)

    async def fake_power_on(url: str) -> None:
        power_calls.append(url)

    async def fake_send(url: str, payload: dict[str, Any]) -> int:
        sent.append((url, payload))
        return 200

    monkeypatch.setattr(ptv, "_probe_pipup_state", fake_probe)
    monkeypatch.setattr(ptv, "_send_pipup_power_on", fake_power_on)
    monkeypatch.setattr(ptv, "_send_pipup_test", fake_send)

    resp = auth.post(
        "/api/addons/popup_tv/test",
        json={"group": "teman", "target_id": "tablet"},
        headers=CSRF_HEADER,
    )
    assert resp.status_code == 200
    assert power_calls == ["http://192.0.2.23:7979"]
    assert len(probe_calls) == 3
    assert len(sent) == 1
    assert sent[0][0] == "http://192.0.2.23:7979"

    audit = auth.get("/api/addons/popup_tv/audit").json()["items"]
    assert audit[0]["action"] == "test_popup"
    assert audit[0]["result"] == "ok"
    assert "target=tablet" in audit[0]["note"]


def test_test_popup_wake_when_off_fails_returns_502_without_notify(
    fixture_env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, auth, settings = _make_client(fixture_env, tmp_path)
    cfg = _v2_two_target_config(settings)
    cfg["targets"][1]["candidates"] = [
        {"url": "http://192.0.2.23:7979", "media_base": "http://192.0.2.13:8099"}
    ]
    cfg["targets"][1]["wake_when_off"] = True
    assert auth.post("/api/addons/popup_tv/config", json=cfg, headers=CSRF_HEADER).status_code == 200

    monkeypatch.setattr(ptv, "WAKE_POLL_INTERVAL_S", 0)
    monkeypatch.setattr(ptv, "WAKE_POLL_ATTEMPTS", 2)
    power_calls: list[str] = []
    probe_calls: list[str] = []
    sent: list[tuple[str, dict[str, Any]]] = []

    async def fake_probe(url: str, timeout: float = 2.0) -> dict[str, Any]:
        probe_calls.append(url)
        return {"screenOn": False, "dreaming": False}

    async def fake_power_on(url: str) -> None:
        power_calls.append(url)

    async def fake_send(url: str, payload: dict[str, Any]) -> int:
        sent.append((url, payload))
        return 200

    monkeypatch.setattr(ptv, "_probe_pipup_state", fake_probe)
    monkeypatch.setattr(ptv, "_send_pipup_power_on", fake_power_on)
    monkeypatch.setattr(ptv, "_send_pipup_test", fake_send)

    resp = auth.post(
        "/api/addons/popup_tv/test",
        json={"group": "teman", "target_id": "tablet"},
        headers=CSRF_HEADER,
    )
    assert resp.status_code == 502
    assert resp.json() == {"detail": "PiPup wake failed", "error": "screen did not wake"}
    assert power_calls == ["http://192.0.2.23:7979"]
    assert len(probe_calls) == 3  # 1 initial + 2 polls
    assert sent == []

    audit = auth.get("/api/addons/popup_tv/audit").json()["items"]
    assert audit[0]["action"] == "test_popup"
    assert audit[0]["result"] == "failed"
    assert "err=WakeFailed" in audit[0]["note"]
    assert "target=tablet" in audit[0]["note"]


def test_test_popup_wake_when_off_initial_probe_error_returns_502(
    fixture_env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, auth, settings = _make_client(fixture_env, tmp_path)
    cfg = _v2_two_target_config(settings)
    cfg["targets"][1]["candidates"] = [
        {"url": "http://192.0.2.23:7979", "media_base": "http://192.0.2.13:8099"}
    ]
    cfg["targets"][1]["wake_when_off"] = True
    assert auth.post("/api/addons/popup_tv/config", json=cfg, headers=CSRF_HEADER).status_code == 200

    sent: list[tuple[str, dict[str, Any]]] = []

    async def fail_probe(url: str, timeout: float = 2.0) -> dict[str, Any]:
        raise httpx.ConnectError("down")

    async def fail_power(url: str) -> None:
        raise AssertionError("power-on should not be called when initial probe fails")

    async def fake_send(url: str, payload: dict[str, Any]) -> int:
        sent.append((url, payload))
        return 200

    monkeypatch.setattr(ptv, "_probe_pipup_state", fail_probe)
    monkeypatch.setattr(ptv, "_send_pipup_power_on", fail_power)
    monkeypatch.setattr(ptv, "_send_pipup_test", fake_send)

    resp = auth.post(
        "/api/addons/popup_tv/test",
        json={"group": "teman", "target_id": "tablet"},
        headers=CSRF_HEADER,
    )
    assert resp.status_code == 502
    assert resp.json()["detail"] == "PiPup wake failed"
    assert sent == []

    audit = auth.get("/api/addons/popup_tv/audit").json()["items"]
    assert audit[0]["action"] == "test_popup"
    assert audit[0]["result"] == "failed"
    assert "err=WakeFailed" in audit[0]["note"]


def test_test_popup_wake_when_off_false_skips_probe_and_power(
    fixture_env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, auth, settings = _make_client(fixture_env, tmp_path)
    cfg = _v2_two_target_config(settings)
    cfg["targets"][1]["candidates"] = [
        {"url": "http://192.0.2.23:7979", "media_base": "http://192.0.2.13:8099"}
    ]
    cfg["targets"][1]["wake_when_off"] = False
    assert auth.post("/api/addons/popup_tv/config", json=cfg, headers=CSRF_HEADER).status_code == 200

    sent: list[tuple[str, dict[str, Any]]] = []

    async def no_probe(url: str, timeout: float = 2.0) -> dict[str, Any]:
        raise AssertionError("probe should not be called when wake_when_off is false")

    async def no_power(url: str) -> None:
        raise AssertionError("power-on should not be called when wake_when_off is false")

    async def fake_send(url: str, payload: dict[str, Any]) -> int:
        sent.append((url, payload))
        return 200

    monkeypatch.setattr(ptv, "_probe_pipup_state", no_probe)
    monkeypatch.setattr(ptv, "_send_pipup_power_on", no_power)
    monkeypatch.setattr(ptv, "_send_pipup_test", fake_send)

    resp = auth.post(
        "/api/addons/popup_tv/test",
        json={"group": "teman", "target_id": "tablet"},
        headers=CSRF_HEADER,
    )
    assert resp.status_code == 200
    assert len(sent) == 1
    assert sent[0][0] == "http://192.0.2.23:7979"
