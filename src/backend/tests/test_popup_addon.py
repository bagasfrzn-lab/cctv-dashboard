"""Tests for Phase 2D add-on registry and popup_tv add-on API."""

from __future__ import annotations

import copy
import json
import stat
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.addons.popup_tv import GROUP_MODES, GROUP_ORDER, default_popup_config
from app.config import load_settings
from app.main import create_app


def _make_client(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    *,
    allow_writes: bool = False,
    addons: str | None = None,
    motion_url: str = "http://127.0.0.1:19099",
    pipup_url: str = "http://127.0.0.1:19797",
    site_name: str = "Demo Site",
) -> tuple[TestClient, TestClient, dict[str, Path]]:
    config_dir = tmp_path / "popup_cfg"
    popup_file = config_dir / "popup.json"
    audit_file = config_dir / "popup_audit.jsonl"
    backup_dir = config_dir / "popup.backups"

    env = dict(fixture_env["env"])
    env["CCTV_DASH_ALLOW_ADDON_WRITES"] = "1" if allow_writes else "0"
    env["CCTV_DASH_POPUP_CONFIG_FILE"] = str(popup_file)
    env["CCTV_DASH_POPUP_AUDIT_FILE"] = str(audit_file)
    env["CCTV_DASH_POPUP_BACKUP_DIR"] = str(backup_dir)
    env["CCTV_DASH_MOTION_URL"] = motion_url
    env["CCTV_DASH_PIPUP_URL"] = pipup_url
    env["CCTV_DASH_SITE_NAME"] = site_name
    if addons is not None:
        env["CCTV_DASH_ADDONS"] = addons

    app = create_app(load_settings(env))
    unauth = TestClient(app)
    auth = TestClient(app)
    login = auth.post("/api/login", json={"password": fixture_env["password"]})
    assert login.status_code == 204
    return unauth, auth, {
        "config_file": popup_file,
        "audit_file": audit_file,
        "backup_dir": backup_dir,
    }


def _valid_payload(pipup_url: str = "http://127.0.0.1:19797") -> dict[str, Any]:
    return {
        "enabled": True,
        "provider": {"type": "pipup", "base_url": pipup_url},
        "layout": {
            "position": 2,
            "opacity": 0.8,
            "padding": 8,
            "animation": "fade_in",
            "cornerRadius": 16,
            "width": 400,
            "height": 225,
            "duration_s": 20,
            "titleSize": 14,
            "messageSize": 12,
            "titleColor": "#FFFFFF",
            "messageColor": "#EEEEEE",
            "backgroundColor": "#111111",
            "dismiss_screensaver": False,
        },
        "groups": {
            "keluarga": {
                "enabled": True,
                "mode": "once",
                "duration_s": 15,
                "title_en": "Hi {name}",
                "title_id": "Halo {name}",
                "message_en": "{category} at {site} ({time} {date})",
                "message_id": "{category} di {site} ({time} {date})",
            },
            "teman": {
                "enabled": True,
                "mode": "once",
                "duration_s": 25,
                "title_en": "Visitor: {name}",
                "title_id": "Tamu: {name}",
                "message_en": "At {site}",
                "message_id": "Di {site}",
            },
            "service": {
                "enabled": True,
                "mode": "once",
                "duration_s": 30,
                "title_en": "Service",
                "title_id": "Petugas",
                "message_en": "",
                "message_id": "",
            },
            "tidak_dikenal": {
                "enabled": True,
                "mode": "persist",
                "duration_s": 99,  # must be forced to 0
                "title_en": "Unknown",
                "title_id": "Tidak dikenal",
                "message_en": "Alert at {time}",
                "message_id": "Waspada {time}",
            },
            "pengawasan": {
                "enabled": True,
                "mode": "persist",
                "duration_s": 0,
                "title_en": "Security",
                "title_id": "Keamanan",
                "message_en": "",
                "message_id": "",
            },
            "diabaikan": {
                "enabled": False,
                "mode": "none",
                "duration_s": 10,  # must be forced to 0
                "title_en": "",
                "title_id": "",
                "message_en": "",
                "message_id": "",
            },
        },
    }


def test_addons_registry_auth_default_empty_and_unknown(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    unauth, auth, _ = _make_client(fixture_env, tmp_path / "default")
    assert unauth.get("/api/addons").status_code == 401
    resp = auth.get("/api/addons")
    assert resp.status_code == 200
    assert resp.json() == [
        {
            "id": "popup_tv",
            "title_en": "Popup",
            "title_id": "Popup",
            "view": "popup_tv",
            "icon": "tv",
        }
    ]

    _, auth_empty, _ = _make_client(fixture_env, tmp_path / "empty", addons="")
    assert auth_empty.get("/api/addons").json() == []

    _, auth_unknown, _ = _make_client(
        fixture_env, tmp_path / "unknown", addons="unknown_addon, popup_tv, other"
    )
    assert [a["id"] for a in auth_unknown.get("/api/addons").json()] == ["popup_tv"]


def test_popup_config_get_default_and_auth_wall(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    unauth, auth, paths = _make_client(fixture_env, tmp_path)
    assert unauth.get("/api/addons/popup_tv/config").status_code == 401
    assert unauth.get("/api/addons/popup_tv/audit").status_code == 401
    assert unauth.post("/api/addons/popup_tv/preview", json={"group": "teman"}).status_code == 401

    resp = auth.get("/api/addons/popup_tv/config")
    assert resp.status_code == 200
    data = resp.json()
    assert data["writable"] is False
    assert data["groups"] == [{"key": k, "mode": GROUP_MODES[k]} for k in GROUP_ORDER]
    assert data["config"]["provider"] == {
        "type": "pipup",
        "base_url": "http://127.0.0.1:19797",
    }
    assert data["config"] == data["defaults"]

    # Malformed popup.json falls back cleanly to defaults (never 500)
    paths["config_file"].parent.mkdir(parents=True, exist_ok=True)
    paths["config_file"].write_text("{corrupt", encoding="utf-8")
    fallback = auth.get("/api/addons/popup_tv/config")
    assert fallback.status_code == 200
    assert fallback.json()["config"] == fallback.json()["defaults"]


def test_popup_save_guards_flag_and_csrf(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    _, auth_ro, _ = _make_client(fixture_env, tmp_path / "ro", allow_writes=False)
    r_disabled = auth_ro.post(
        "/api/addons/popup_tv/config",
        json=_valid_payload(),
        headers={"X-CCTV-CSRF": "1"},
    )
    assert r_disabled.status_code == 403
    assert r_disabled.json() == {"detail": "addon writes disabled"}

    _, auth_rw, _ = _make_client(fixture_env, tmp_path / "rw", allow_writes=True)
    assert auth_rw.post("/api/addons/popup_tv/config", json=_valid_payload()).status_code == 403
    bad_origin = auth_rw.post(
        "/api/addons/popup_tv/config",
        json=_valid_payload(),
        headers={"X-CCTV-CSRF": "1", "Origin": "http://evil.example"},
    )
    assert bad_origin.status_code == 403


@pytest.mark.parametrize(
    "mutator",
    [
        lambda p: p.__setitem__("extra_top", 1),
        lambda p: p.__setitem__("enabled", "yes"),
        lambda p: p["provider"].__setitem__("type", "other"),
        lambda p: p["provider"].__setitem__("base_url", "ftp://10.0.0.1:7979"),
        lambda p: p["provider"].__setitem__("base_url", "http://user:pass@10.0.0.1:7979"),
        lambda p: p["provider"].__setitem__("base_url", "http://10.0.0.1:7979/notify"),
        lambda p: p["provider"].__setitem__("base_url", "http://10.0.0.1:7979?x=1"),
        lambda p: p["provider"].__setitem__("extra", "x"),
        lambda p: p["layout"].__setitem__("position", 5),
        lambda p: p["layout"].__setitem__("position", -1),
        lambda p: p["layout"].__setitem__("position", True),
        lambda p: p["layout"].__setitem__("opacity", 0.05),
        lambda p: p["layout"].__setitem__("opacity", 1.1),
        lambda p: p["layout"].__setitem__("padding", 65),
        lambda p: p["layout"].__setitem__("cornerRadius", 41),
        lambda p: p["layout"].__setitem__("width", 100),
        lambda p: p["layout"].__setitem__("width", 1000),
        lambda p: p["layout"].__setitem__("height", 80),
        lambda p: p["layout"].__setitem__("height", 600),
        lambda p: p["layout"].__setitem__("duration_s", 601),
        lambda p: p["layout"].__setitem__("titleSize", 5),
        lambda p: p["layout"].__setitem__("messageSize", 37),
        lambda p: p["layout"].__setitem__("titleColor", "red"),
        lambda p: p["layout"].__setitem__("messageColor", "#FFF"),
        lambda p: p["layout"].__setitem__("backgroundColor", "#GGGGGG"),
        lambda p: p["layout"].__setitem__("animation", "bounce"),
        lambda p: p["layout"].__setitem__("dismiss_screensaver", 1),
        lambda p: p["layout"].__setitem__("unknown_key", 1),
        lambda p: p["groups"].__setitem__("stranger", {"enabled": True}),
        lambda p: p["groups"]["teman"].__setitem__("mode", "persist"),
        lambda p: p["groups"]["teman"].__setitem__("extra", 1),
        lambda p: p["groups"]["teman"].__setitem__("title_en", "Hello {foo}"),
        lambda p: p["groups"]["teman"].__setitem__("message_id", "Broken {name"),
        lambda p: p["groups"]["teman"].__setitem__("title_en", "x" * 201),
        lambda p: p["groups"]["teman"].__setitem__("duration_s", 601),
    ],
)
def test_popup_validation_matrix(
    fixture_env: dict[str, Any], tmp_path: Path, mutator: Any
) -> None:
    _, auth, _ = _make_client(fixture_env, tmp_path, allow_writes=True)
    payload = _valid_payload()
    mutator(payload)
    resp = auth.post(
        "/api/addons/popup_tv/config",
        json=payload,
        headers={"X-CCTV-CSRF": "1"},
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["detail"] == "validation failed"
    assert isinstance(body["errors"], list) and len(body["errors"]) >= 1
    assert "field" in body["errors"][0] and "error" in body["errors"][0]


def test_popup_save_permissions_backup_rotation_and_audit(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    _, auth, paths = _make_client(fixture_env, tmp_path, allow_writes=True)

    # First save creates file (0600 in 0700 dir) and forces persist/none duration_s to 0
    first = _valid_payload()
    r1 = auth.post(
        "/api/addons/popup_tv/config",
        json=first,
        headers={"X-CCTV-CSRF": "1"},
    )
    assert r1.status_code == 200
    saved1 = r1.json()["config"]
    assert saved1["groups"]["tidak_dikenal"]["duration_s"] == 0
    assert saved1["groups"]["diabaikan"]["duration_s"] == 0
    assert paths["config_file"].is_file()
    assert stat.S_IMODE(paths["config_file"].stat().st_mode) == 0o600
    assert stat.S_IMODE(paths["config_file"].parent.stat().st_mode) == 0o700

    # Save 7 more times -> at most 5 backups retained
    for idx in range(7):
        payload = _valid_payload()
        payload["layout"]["padding"] = idx
        resp = auth.post(
            "/api/addons/popup_tv/config",
            json=payload,
            headers={"X-CCTV-CSRF": "1"},
        )
        assert resp.status_code == 200

    backups = list(paths["backup_dir"].glob("*.json"))
    assert len(backups) == 5
    assert stat.S_IMODE(paths["backup_dir"].stat().st_mode) == 0o700
    for b in backups:
        assert stat.S_IMODE(b.stat().st_mode) == 0o600

    # Audit newest-first and limit clamped
    audit_resp = auth.get("/api/addons/popup_tv/audit?limit=5")
    assert audit_resp.status_code == 200
    items = audit_resp.json()["items"]
    assert len(items) == 5
    assert all(item["action"] == "config_update" and item["result"] == "ok" for item in items)
    assert items[0]["note"].startswith("backup=")

    all_audit = auth.get("/api/addons/popup_tv/audit?limit=999").json()["items"]
    assert len(all_audit) == 8
    assert all_audit[-1]["note"] == "initial"


def test_popup_preview_payload_mapping_and_disabled_states(
    fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    # Preview works even when writes are disabled!
    _, auth_rw, paths = _make_client(
        fixture_env,
        tmp_path,
        allow_writes=True,
        motion_url="http://10.99.88.77:8099",
        site_name="Test Garage",
    )

    payload = _valid_payload()
    save_resp = auth_rw.post(
        "/api/addons/popup_tv/config",
        json=payload,
        headers={"X-CCTV-CSRF": "1"},
    )
    assert save_resp.status_code == 200

    # Read-only app pointing at the same config file can still preview
    env = dict(fixture_env["env"])
    env["CCTV_DASH_ALLOW_ADDON_WRITES"] = "0"
    env["CCTV_DASH_POPUP_CONFIG_FILE"] = str(paths["config_file"])
    env["CCTV_DASH_MOTION_URL"] = "http://10.99.88.77:8099"
    env["CCTV_DASH_SITE_NAME"] = "Test Garage"
    ro_app = create_app(load_settings(env))
    ro_auth = TestClient(ro_app)
    assert ro_auth.post("/api/login", json={"password": fixture_env["password"]}).status_code == 204

    r_kel = ro_auth.post(
        "/api/addons/popup_tv/preview",
        json={"group": "keluarga", "name": "Budi", "language": "en"},
    )
    assert r_kel.status_code == 200
    kel = r_kel.json()["payload"]
    assert kel["position"] == 2
    assert kel["opacity"] == 0.8
    assert kel["padding"] == 8
    assert kel["animation"] == "fade_in"
    assert kel["cornerRadius"] == 16
    assert kel["titleSize"] == 14
    assert kel["messageSize"] == 12
    assert kel["duration"] == 15
    assert kel["dismissScreensaver"] is False
    assert kel["title"] == "Hi Budi"
    assert kel["message"].startswith("Family at Test Garage (")
    assert kel["titleColor"] == "#FFFFFF"
    assert kel["messageColor"] == "#EEEEEE"
    assert kel["backgroundColor"] == "#111111"
    assert kel["media"] == {
        "web": {
            "uri": "http://10.99.88.77:8099/tv.html",
            "width": 400,
            "height": 225,
            "muted": True,
        }
    }

    # Persist group always has duration 0
    r_unk = ro_auth.post(
        "/api/addons/popup_tv/preview",
        json={"group": "tidak_dikenal", "language": "id"},
    )
    assert r_unk.status_code == 200
    assert r_unk.json()["payload"]["duration"] == 0
    assert r_unk.json()["payload"]["title"] == "Tidak dikenal"
    assert "persist" in r_unk.json()["notes"]

    # Disabled group returns payload None, notes ["disabled"]
    r_ign = ro_auth.post("/api/addons/popup_tv/preview", json={"group": "diabaikan"})
    assert r_ign.status_code == 200
    assert r_ign.json() == {"payload": None, "notes": ["disabled"]}

    # Unknown group returns 404
    r_404 = ro_auth.post("/api/addons/popup_tv/preview", json={"group": "nope"})
    assert r_404.status_code == 404
    assert r_404.json() == {"detail": "unknown group"}

    # Global enabled=False disables all previews
    disabled_cfg = copy.deepcopy(payload)
    disabled_cfg["enabled"] = False
    assert (
        auth_rw.post(
            "/api/addons/popup_tv/config",
            json=disabled_cfg,
            headers={"X-CCTV-CSRF": "1"},
        ).status_code
        == 200
    )
    r_off = ro_auth.post("/api/addons/popup_tv/preview", json={"group": "keluarga"})
    assert r_off.status_code == 200
    assert r_off.json() == {"payload": None, "notes": ["disabled"]}


def test_popup_test_endpoint_guards_send_cooldown_and_audit(
    fixture_env: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.addons import popup_tv as ptv

    # Flag off -> 403 even with CSRF
    _, auth_ro, _ = _make_client(fixture_env, tmp_path / "ro", allow_writes=False)
    r_ro = auth_ro.post(
        "/api/addons/popup_tv/test",
        json={"group": "teman"},
        headers={"X-CCTV-CSRF": "1"},
    )
    assert r_ro.status_code == 403

    _, auth, paths = _make_client(fixture_env, tmp_path / "rw", allow_writes=True)

    # Missing CSRF -> 403
    r_no_csrf = auth.post("/api/addons/popup_tv/test", json={"group": "teman"})
    assert r_no_csrf.status_code == 403

    # Save valid config
    save = auth.post(
        "/api/addons/popup_tv/config",
        json=_valid_payload(),
        headers={"X-CCTV-CSRF": "1"},
    )
    assert save.status_code == 200

    # Unknown group -> 404
    r_404 = auth.post(
        "/api/addons/popup_tv/test",
        json={"group": "nope"},
        headers={"X-CCTV-CSRF": "1"},
    )
    assert r_404.status_code == 404

    captured: dict[str, Any] = {}

    async def fake_send(base_url: str, payload: dict[str, Any]) -> int:
        captured["base_url"] = base_url
        captured["payload"] = payload
        return 200

    monkeypatch.setattr(ptv, "_send_pipup_test", fake_send)
    monkeypatch.setitem(ptv._TEST_LAST, "ts", 0.0)

    r = auth.post(
        "/api/addons/popup_tv/test",
        json={"group": "teman", "name": "Budi", "language": "en", "duration_s": 9},
        headers={"X-CCTV-CSRF": "1"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["status_code"] == 200
    assert body["payload"]["id"] == "cctv-test"
    assert body["payload"]["duration"] == 9
    assert body["payload"]["title"] == "Visitor: Budi"
    assert body["payload"]["message"] == "At Demo Site"
    assert body["payload"]["position"] == 2
    assert captured["base_url"] == "http://127.0.0.1:19797"
    assert captured["payload"]["id"] == "cctv-test"

    # Audit entry recorded
    audit_text = paths["audit_file"].read_text(encoding="utf-8")
    assert "test_popup" in audit_text
    assert "group=teman code=200" in audit_text

    # Cooldown -> 429 if called again immediately
    r_again = auth.post(
        "/api/addons/popup_tv/test",
        json={"group": "teman"},
        headers={"X-CCTV-CSRF": "1"},
    )
    assert r_again.status_code == 429
    assert r_again.json()["detail"] == "test popup rate limited"

    # Disabled group -> 400
    monkeypatch.setitem(ptv._TEST_LAST, "ts", 0.0)
    cfg = _valid_payload()
    cfg["groups"]["teman"]["enabled"] = False
    assert (
        auth.post(
            "/api/addons/popup_tv/config",
            json=cfg,
            headers={"X-CCTV-CSRF": "1"},
        ).status_code
        == 200
    )
    r_disabled = auth.post(
        "/api/addons/popup_tv/test",
        json={"group": "teman"},
        headers={"X-CCTV-CSRF": "1"},
    )
    assert r_disabled.status_code == 400
    assert r_disabled.json()["detail"] == "popup disabled for this group"

    # PiPup failure -> 502 + audit failed
    monkeypatch.setitem(ptv._TEST_LAST, "ts", 0.0)

    async def fake_fail(base_url: str, payload: dict[str, Any]) -> int:
        return 500

    monkeypatch.setattr(ptv, "_send_pipup_test", fake_fail)
    cfg["groups"]["teman"]["enabled"] = True
    assert (
        auth.post(
            "/api/addons/popup_tv/config",
            json=cfg,
            headers={"X-CCTV-CSRF": "1"},
        ).status_code
        == 200
    )
    r_fail = auth.post(
        "/api/addons/popup_tv/test",
        json={"group": "teman"},
        headers={"X-CCTV-CSRF": "1"},
    )
    assert r_fail.status_code == 502
    assert r_fail.json()["detail"] == "PiPup rejected test popup"
    audit_text = paths["audit_file"].read_text(encoding="utf-8")
    assert "test_popup" in audit_text
    assert "code=500" in audit_text
