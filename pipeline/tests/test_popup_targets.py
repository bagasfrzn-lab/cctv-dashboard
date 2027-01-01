"""Offline unit and integration tests for pipeline/popup_targets.py and motion.py fan-out."""

from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

PIPELINE_DIR = Path(__file__).resolve().parent.parent


def _load_popup_targets():
    path = PIPELINE_DIR / "popup_targets.py"
    spec = importlib.util.spec_from_file_location("popup_targets_under_test", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeResponse:
    def __init__(self, status_code: int = 200, json_data: Any = None) -> None:
        self.status_code = status_code
        self._json_data = json_data

    def json(self) -> Any:
        if isinstance(self._json_data, Exception):
            raise self._json_data
        return self._json_data


class FakeSession:
    """Scriptable offline HTTP session for GET /state and POST /notify or /cancel."""

    def __init__(
        self,
        get_map: dict[str, FakeResponse | Exception] | None = None,
        post_map: dict[str, FakeResponse | Exception] | None = None,
    ) -> None:
        self.get_map = get_map or {}
        self.post_map = post_map or {}
        self.gets: list[tuple[str, float | None]] = []
        self.posts: list[dict[str, Any]] = []

    def get(self, url: str, timeout: float | None = None) -> FakeResponse:
        self.gets.append((url, timeout))
        outcome = self.get_map.get(url)
        if outcome is None:
            raise ConnectionError(f"unmocked GET {url}")
        if isinstance(outcome, list):
            item = outcome.pop(0) if len(outcome) > 1 else outcome[0]
            if isinstance(item, Exception):
                raise item
            return item
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def post(
        self,
        url: str,
        json: Any = None,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> FakeResponse:
        self.posts.append({"url": url, "json": copy.deepcopy(json), "params": params, "timeout": timeout})
        outcome = self.post_map.get(url)
        if outcome is None:
            return FakeResponse(200, {"ok": True})
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _write_targets(path: Path, data: dict[str, Any]) -> str:
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


def _sample_targets_doc() -> dict[str, Any]:
    return {
        "version": 1,
        "targets": [
            {
                "id": "tv",
                "name": "TV",
                "kind": "tv",
                "enabled": True,
                "allow_dreaming": True,
                "timeout_s": 2.0,
                "candidates": [
                    {"url": "http://192.0.2.31:7979/", "media_base": "http://192.0.2.13:8099/"}
                ],
            },
            {
                "id": "tablet",
                "name": "Android Tablet",
                "kind": "tablet",
                "enabled": True,
                "allow_dreaming": False,
                "timeout_s": 1.5,
                "candidates": [
                    {"url": "http://192.0.2.23:7979", "media_base": "http://192.0.2.13:8099"},
                    {"url": "http://100.64.0.12:7979", "media_base": "http://100.64.0.13:8099"},
                ],
            },
        ],
    }


def _base_payload() -> dict[str, Any]:
    return {
        "id": "cctv",
        "duration": 30,
        "title": "Visitor detected",
        "media": {
            "web": {
                "uri": "http://192.0.2.13:8099/tv.html",
                "width": 320,
                "height": 180,
                "muted": True,
            }
        },
    }


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# ---- load_targets ---------------------------------------------------------


def test_load_targets_valid_and_normalized(tmp_path: Path) -> None:
    pt = _load_popup_targets()
    doc = _sample_targets_doc()
    doc["targets"][0]["timeout_s"] = 99.0  # clamped to 5.0
    doc["targets"][1]["timeout_s"] = 0.1   # clamped to 0.5
    doc["targets"][1]["candidates"].append({"url": "ftp://bad:7979", "media_base": "http://192.0.2.13:8099"})
    doc["targets"][1]["candidates"].append({"url": "http://192.0.2.24:7979", "media_base": "file:///etc/passwd"})

    targets = pt.load_targets(
        _write_targets(tmp_path / "targets.json", doc),
        "http://127.0.0.1:7979",
        "http://127.0.0.1:8099",
    )
    assert len(targets) == 2
    assert targets[0]["id"] == "tv"
    assert targets[0]["timeout_s"] == 5.0
    assert targets[0]["candidates"] == [
        {"url": "http://192.0.2.31:7979", "media_base": "http://192.0.2.13:8099"}
    ]
    assert targets[1]["id"] == "tablet"
    assert targets[1]["timeout_s"] == 0.5
    assert targets[1]["allow_dreaming"] is False
    # invalid candidates filtered out
    assert len(targets[1]["candidates"]) == 2


def test_load_targets_missing_and_invalid_fall_back_to_legacy(tmp_path: Path) -> None:
    pt = _load_popup_targets()
    legacy_url = "http://127.0.0.1:7979"
    legacy_media = "http://127.0.0.1:8099"

    def _assert_legacy(res: list[dict[str, Any]]) -> None:
        assert len(res) == 1
        assert res[0]["id"] == "tv"
        assert res[0]["kind"] == "tv"
        assert res[0]["enabled"] is True
        assert res[0]["allow_dreaming"] is True
        assert res[0]["candidates"] == [{"url": legacy_url, "media_base": legacy_media}]

    # Missing file
    _assert_legacy(pt.load_targets(str(tmp_path / "missing.json"), legacy_url, legacy_media))

    # Corrupt JSON
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    _assert_legacy(pt.load_targets(str(bad_json), legacy_url, legacy_media))

    # Missing target id
    _assert_legacy(
        pt.load_targets(
            _write_targets(tmp_path / "no_id.json", {"version": 1, "targets": [{"kind": "tv"}]}),
            legacy_url,
            legacy_media,
        )
    )

    # Duplicate target id
    dup_doc = {
        "version": 1,
        "targets": [
            {"id": "tv", "kind": "tv", "candidates": []},
            {"id": "tv", "kind": "tablet", "candidates": []},
        ],
    }
    _assert_legacy(pt.load_targets(_write_targets(tmp_path / "dup.json", dup_doc), legacy_url, legacy_media))

    # Wrong top-level type
    wrong_type = tmp_path / "list.json"
    wrong_type.write_text("[]", encoding="utf-8")
    _assert_legacy(pt.load_targets(str(wrong_type), legacy_url, legacy_media))

    # Wrong version
    _assert_legacy(
        pt.load_targets(
            _write_targets(tmp_path / "v2.json", {"version": 2, "targets": [{"id": "tv"}]}),
            legacy_url,
            legacy_media,
        )
    )


# ---- resolve_target -------------------------------------------------------


def test_resolve_target_first_ok_fallback_and_all_fail() -> None:
    pt = _load_popup_targets()
    tablet = _sample_targets_doc()["targets"][1]

    # First candidate succeeds
    s1 = FakeSession(get_map={"http://192.0.2.23:7979/state": FakeResponse(200, {"screenOn": True, "dreaming": False})})
    r1 = pt.resolve_target(tablet, s1)
    assert r1 is not None
    assert r1["candidate"]["url"] == "http://192.0.2.23:7979"
    assert len(s1.gets) == 1

    # First times out -> falls back to Tailscale candidate
    s2 = FakeSession(
        get_map={
            "http://192.0.2.23:7979/state": TimeoutError("lan timeout"),
            "http://100.64.0.12:7979/state": FakeResponse(200, {"screenOn": True, "dreaming": False}),
        }
    )
    r2 = pt.resolve_target(tablet, s2)
    assert r2 is not None
    assert r2["candidate"] == {"url": "http://100.64.0.12:7979", "media_base": "http://100.64.0.13:8099"}
    assert len(s2.gets) == 2

    # All candidates fail -> None
    s3 = FakeSession(
        get_map={
            "http://192.0.2.23:7979/state": ConnectionError("down"),
            "http://100.64.0.12:7979/state": FakeResponse(503, None),
        }
    )
    assert pt.resolve_target(tablet, s3) is None


# ---- target_can_show ------------------------------------------------------


def test_target_can_show_tv_vs_tablet() -> None:
    pt = _load_popup_targets()
    tv = {"allow_dreaming": True}
    tablet = {"allow_dreaming": False}

    assert pt.target_can_show(tv, {"screenOn": True, "dreaming": False}) is True
    assert pt.target_can_show(tv, {"screenOn": False, "dreaming": True}) is True
    assert pt.target_can_show(tv, {"screenOn": False, "dreaming": False}) is False
    assert pt.target_can_show(tv, None) is False

    assert pt.target_can_show(tablet, {"screenOn": True, "dreaming": False}) is True
    assert pt.target_can_show(tablet, {"screenOn": True, "dreaming": True}) is False
    assert pt.target_can_show(tablet, {"screenOn": False, "dreaming": True}) is False
    assert pt.target_can_show(tablet, {"screenOn": False, "dreaming": False}) is False


# ---- dispatch_notify ------------------------------------------------------


def test_dispatch_notify_fanout_and_media_uri_per_candidate(tmp_path: Path) -> None:
    pt = _load_popup_targets()
    targets = pt.load_targets(
        _write_targets(tmp_path / "targets.json", _sample_targets_doc()),
        "http://127.0.0.1:7979",
        "http://127.0.0.1:8099",
    )
    base = _base_payload()
    base_copy = copy.deepcopy(base)

    # Tablet resolves via Tailscale candidate
    session = FakeSession(
        get_map={
            "http://192.0.2.31:7979/state": FakeResponse(200, {"screenOn": True, "dreaming": False}),
            "http://192.0.2.23:7979/state": TimeoutError("lan down"),
            "http://100.64.0.12:7979/state": FakeResponse(200, {"screenOn": True, "dreaming": False}),
        }
    )
    results = pt.dispatch_notify(base, targets, session)
    assert base == base_copy  # base payload not mutated
    assert [(r["target_id"], r["status"], r["code"]) for r in results] == [
        ("tv", "ok", 200),
        ("tablet", "ok", 200),
    ]
    assert len(session.posts) == 2
    assert session.posts[0]["url"] == "http://192.0.2.31:7979/notify"
    assert session.posts[0]["json"]["media"]["web"]["uri"] == "http://192.0.2.13:8099/tv.html"
    assert session.posts[1]["url"] == "http://100.64.0.12:7979/notify"
    assert session.posts[1]["json"]["media"]["web"]["uri"] == "http://100.64.0.13:8099/tv.html"

    # Tablet resolves via LAN candidate -> LAN media_base
    lan_session = FakeSession(
        get_map={
            "http://192.0.2.31:7979/state": FakeResponse(200, {"screenOn": False, "dreaming": False}),
            "http://192.0.2.23:7979/state": FakeResponse(200, {"screenOn": True, "dreaming": False}),
        }
    )
    lan_results = pt.dispatch_notify(base, targets, lan_session)
    assert [(r["target_id"], r["status"], r["reason"]) for r in lan_results] == [
        ("tv", "skipped", "inactive"),
        ("tablet", "ok", "sent"),
    ]
    assert len(lan_session.posts) == 1
    assert lan_session.posts[0]["url"] == "http://192.0.2.23:7979/notify"
    assert lan_session.posts[0]["json"]["media"]["web"]["uri"] == "http://192.0.2.13:8099/tv.html"


# ---- motion.py integration ------------------------------------------------


def test_motion_tablet_only_active_with_tv_off(motion_mod, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    targets_file = _write_targets(tmp_path / "targets.json", _sample_targets_doc())
    log_dir = tmp_path / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    tv_log = log_dir / "tv_events.jsonl"

    session = FakeSession(
        get_map={
            "http://192.0.2.31:7979/state": FakeResponse(200, {"screenOn": False, "dreaming": False}),
            "http://192.0.2.23:7979/state": FakeResponse(200, {"screenOn": True, "dreaming": False}),
        }
    )
    monkeypatch.setattr(motion_mod, "TARGETS_FILE", targets_file)
    monkeypatch.setattr(motion_mod, "LOG_DIR", str(log_dir))
    monkeypatch.setattr(motion_mod, "TV_LOG", str(tv_log))
    monkeypatch.setattr(motion_mod, "S", session)
    motion_mod.LAST["popups"] = 0

    assert motion_mod.popup_can_show({"screenOn": False, "dreaming": False}) is True
    assert motion_mod.notify_popup("teman", 30) == 200
    assert motion_mod.LAST["popups"] == 1
    assert [p["url"] for p in session.posts] == ["http://192.0.2.23:7979/notify"]

    # TV was skipped, so tv_events.jsonl should NOT have popup_notify
    assert [e for e in _read_jsonl(tv_log) if e.get("type") == "popup_notify"] == []

    # popup_targets.jsonl records both TV skipped and tablet ok
    pt_events = _read_jsonl(log_dir / "popup_targets.jsonl")
    assert len(pt_events) == 2
    assert {(e["target"], e["status"], e["action"]) for e in pt_events} == {
        ("tv", "skipped", "notify"),
        ("tablet", "ok", "notify"),
    }


def test_motion_all_targets_inactive_or_unreachable(motion_mod, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    targets_file = _write_targets(tmp_path / "targets.json", _sample_targets_doc())
    log_dir = tmp_path / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    tv_log = log_dir / "tv_events.jsonl"

    session = FakeSession(
        get_map={
            "http://192.0.2.31:7979/state": FakeResponse(200, {"screenOn": False, "dreaming": False}),
            "http://192.0.2.23:7979/state": FakeResponse(200, {"screenOn": False, "dreaming": True}),
        }
    )
    monkeypatch.setattr(motion_mod, "TARGETS_FILE", targets_file)
    monkeypatch.setattr(motion_mod, "LOG_DIR", str(log_dir))
    monkeypatch.setattr(motion_mod, "TV_LOG", str(tv_log))
    monkeypatch.setattr(motion_mod, "S", session)

    assert motion_mod.popup_can_show({"screenOn": False, "dreaming": False}) is False
    assert motion_mod.notify_popup("teman", 30) == "off"
    assert session.posts == []


def test_motion_fanout_tv_events_and_cancel_all(motion_mod, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    targets_file = _write_targets(tmp_path / "targets.json", _sample_targets_doc())
    log_dir = tmp_path / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    tv_log = log_dir / "tv_events.jsonl"

    session = FakeSession(
        get_map={
            "http://192.0.2.31:7979/state": FakeResponse(200, {"screenOn": True, "dreaming": False}),
            "http://192.0.2.23:7979/state": FakeResponse(200, {"screenOn": True, "dreaming": False}),
        }
    )
    monkeypatch.setattr(motion_mod, "TARGETS_FILE", targets_file)
    monkeypatch.setattr(motion_mod, "LOG_DIR", str(log_dir))
    monkeypatch.setattr(motion_mod, "TV_LOG", str(tv_log))
    monkeypatch.setattr(motion_mod, "S", session)
    motion_mod.LAST["popups"] = 0

    assert motion_mod.notify_popup("tidak_dikenal", 0) == 200
    assert motion_mod.LAST["popups"] == 2

    tv_events = _read_jsonl(tv_log)
    notify_events = [e for e in tv_events if e.get("type") == "popup_notify"]
    assert len(notify_events) == 1
    assert notify_events[0]["group"] == "tidak_dikenal"
    assert notify_events[0]["code"] == 200

    session.posts.clear()
    assert motion_mod.cancel_popup() == 200
    assert [(p["url"], p["params"]) for p in session.posts] == [
        ("http://192.0.2.31:7979/cancel", {"id": motion_mod.POPUP_ID}),
        ("http://192.0.2.23:7979/cancel", {"id": motion_mod.POPUP_ID}),
    ]
    cancel_events = [e for e in _read_jsonl(tv_log) if e.get("type") == "popup_cancel"]
    assert len(cancel_events) == 1
    assert cancel_events[0]["code"] == 200


def test_build_popup_payload_media_base_override(motion_mod) -> None:
    default_payload = motion_mod.build_popup_payload("teman", 30)
    custom_payload = motion_mod.build_popup_payload("teman", 30, media_base="http://100.64.0.13:8099/")
    assert default_payload is not None and custom_payload is not None
    assert default_payload["media"]["web"]["uri"] == f"{motion_mod.MOTION_PUBLIC}/tv.html"
    assert custom_payload["media"]["web"]["uri"] == "http://100.64.0.13:8099/tv.html"


# ---- Phase 7: popup.json v2 config targets, appearance, wake_when_off ----


def _sample_v2_popup_cfg() -> dict[str, Any]:
    return {
        "version": 2,
        "enabled": True,
        "provider": {"type": "pipup", "base_url": "http://192.0.2.31:7979"},
        "layout": {
            "position": 0,
            "width": 320,
            "height": 180,
            "opacity": 0.6,
            "titleSize": 11,
        },
        "groups": {
            "teman": {"enabled": True, "duration_s": 30, "title_en": "Visitor (global)"},
            "keluarga": {"enabled": True, "duration_s": 30, "title_en": "Family (global)"},
        },
        "targets": [
            {
                "id": "tv",
                "name": "TV",
                "kind": "pipup",
                "enabled": True,
                "allow_dreaming": True,
                "wake_when_off": False,
                "timeout_s": 2.0,
                "adb_serial": "192.0.2.31:5555",
                "appearance": None,
                "candidates": [
                    {"url": "http://192.0.2.31:7979/", "media_base": "http://192.0.2.13:8099/"}
                ],
            },
            {
                "id": "tablet",
                "name": "Android Tablet",
                "kind": "pipup",
                "enabled": True,
                "allow_dreaming": False,
                "wake_when_off": True,
                "timeout_s": 9.0,  # clamped to 5.0
                "adb_serial": "192.0.2.23:46399",
                "appearance": {
                    "layout": {"position": 2, "width": 480},
                    "groups": {"teman": {"title_en": "Visitor (tablet)", "duration_s": 15}},
                },
                "candidates": [
                    {"url": "http://192.0.2.23:7979", "media_base": "http://192.0.2.13:8099"},
                    {"url": "http://100.64.0.12:7979", "media_base": "http://100.64.0.13:8099"},
                    # Rejected: credentials/query/fragment
                    {"url": "http://user:pass@192.0.2.25:7979", "media_base": "http://192.0.2.13:8099"},
                    {"url": "http://192.0.2.26:7979?x=1", "media_base": "http://192.0.2.13:8099"},
                    {"url": "http://192.0.2.27:7979#frag", "media_base": "http://192.0.2.13:8099"},
                ],
            },
        ],
    }


def test_load_targets_from_config_v2_and_fallbacks(tmp_path: Path) -> None:
    pt = _load_popup_targets()
    cfg = _sample_v2_popup_cfg()
    legacy_url = "http://127.0.0.1:7979"
    legacy_media = "http://127.0.0.1:8099"
    missing_file = str(tmp_path / "missing_targets.json")

    targets = pt.load_targets_from_config(cfg, legacy_url, legacy_media, targets_file=missing_file)
    assert len(targets) == 2
    assert targets[0]["id"] == "tv"
    assert targets[0]["kind"] == "pipup"
    assert targets[0]["allow_dreaming"] is True
    assert targets[0]["wake_when_off"] is False
    assert targets[0]["timeout_s"] == 2.0
    assert targets[0]["appearance"] is None
    assert targets[0]["candidates"] == [
        {"url": "http://192.0.2.31:7979", "media_base": "http://192.0.2.13:8099"}
    ]
    assert targets[1]["id"] == "tablet"
    assert targets[1]["wake_when_off"] is True
    assert targets[1]["timeout_s"] == 5.0
    assert len(targets[1]["candidates"]) == 2
    assert targets[1]["appearance"]["layout"] == {"position": 2, "width": 480}

    # Missing targets -> falls back to legacy targets.json
    tf = _write_targets(tmp_path / "targets.json", _sample_targets_doc())
    fb = pt.load_targets_from_config({"version": 1, "enabled": True}, legacy_url, legacy_media, targets_file=tf)
    assert [t["id"] for t in fb] == ["tv", "tablet"]
    assert fb[0]["kind"] == "tv"

    # Invalid targets (duplicate id) + missing targets.json -> falls back to legacy TV
    bad_cfg = {"version": 2, "targets": [cfg["targets"][0], cfg["targets"][0]]}
    legacy = pt.load_targets_from_config(bad_cfg, legacy_url, legacy_media, targets_file=missing_file)
    assert len(legacy) == 1
    assert legacy[0]["id"] == "tv"
    assert legacy[0]["candidates"] == [{"url": legacy_url, "media_base": legacy_media}]


def test_effective_popup_config_merges_partial_appearance() -> None:
    pt = _load_popup_targets()
    cfg = _sample_v2_popup_cfg()
    cfg_orig = copy.deepcopy(cfg)

    tv_eff = pt.effective_popup_config(cfg, cfg["targets"][0])
    assert tv_eff == cfg
    assert tv_eff is not cfg

    tab_eff = pt.effective_popup_config(cfg, cfg["targets"][1])
    assert cfg == cfg_orig  # base config never mutated
    assert tab_eff["layout"]["position"] == 2
    assert tab_eff["layout"]["width"] == 480
    assert tab_eff["layout"]["height"] == 180  # inherited
    assert tab_eff["layout"]["opacity"] == 0.6  # inherited
    assert tab_eff["groups"]["teman"]["title_en"] == "Visitor (tablet)"
    assert tab_eff["groups"]["teman"]["duration_s"] == 15
    assert tab_eff["groups"]["teman"]["enabled"] is True  # inherited
    assert tab_eff["groups"]["keluarga"]["title_en"] == "Family (global)"  # untouched


def test_dispatch_notify_payload_builder_and_wake_when_off(monkeypatch: pytest.MonkeyPatch) -> None:
    pt = _load_popup_targets()
    monkeypatch.setattr(pt.time, "sleep", lambda _s: None)

    tablet_wake = {
        "id": "tablet",
        "name": "Tablet",
        "kind": "pipup",
        "enabled": True,
        "allow_dreaming": False,
        "wake_when_off": True,
        "timeout_s": 1.5,
        "candidates": [{"url": "http://192.0.2.23:7979", "media_base": "http://192.0.2.13:8099"}],
    }

    # Case 1: wake_when_off=True, screenOff -> POST /power?state=on -> poll /state -> notify
    s_wake_ok = FakeSession(
        get_map={
            "http://192.0.2.23:7979/state": [
                FakeResponse(200, {"screenOn": False, "dreaming": False}),
                FakeResponse(200, {"screenOn": False, "dreaming": False}),
                FakeResponse(200, {"screenOn": True, "dreaming": False}),
            ]
        }
    )
    res_ok = pt.dispatch_notify(
        {},
        [tablet_wake],
        s_wake_ok,
        payload_builder=lambda _t, c: {"title": "Custom", "media": {"web": {"uri": f"{c['media_base']}/tv.html"}}},
    )
    assert [(r["target_id"], r["status"], r["code"]) for r in res_ok] == [("tablet", "ok", 200)]
    assert s_wake_ok.posts[0]["url"] == "http://192.0.2.23:7979/power"
    assert s_wake_ok.posts[0]["params"] == {"state": "on"}
    assert s_wake_ok.posts[0]["timeout"] <= 3.0
    assert s_wake_ok.posts[1]["url"] == "http://192.0.2.23:7979/notify"
    assert s_wake_ok.posts[1]["json"]["title"] == "Custom"

    # Case 2: wake_when_off=True, stays off after polling -> skipped wake_failed, no /notify
    s_wake_fail = FakeSession(
        get_map={
            "http://192.0.2.23:7979/state": FakeResponse(200, {"screenOn": False, "dreaming": False})
        }
    )
    res_fail = pt.dispatch_notify(_base_payload(), [tablet_wake], s_wake_fail)
    assert [(r["target_id"], r["status"], r["reason"]) for r in res_fail] == [
        ("tablet", "skipped", "wake_failed")
    ]
    assert [p["url"] for p in s_wake_fail.posts] == ["http://192.0.2.23:7979/power"]

    # Case 3: wake_when_off=False, screenOff -> skipped inactive, no /power
    tablet_no_wake = dict(tablet_wake, wake_when_off=False)
    s_no_wake = FakeSession(
        get_map={
            "http://192.0.2.23:7979/state": FakeResponse(200, {"screenOn": False, "dreaming": False})
        }
    )
    res_no_wake = pt.dispatch_notify(_base_payload(), [tablet_no_wake], s_no_wake)
    assert [(r["target_id"], r["status"], r["reason"]) for r in res_no_wake] == [
        ("tablet", "skipped", "inactive")
    ]
    assert s_no_wake.posts == []

    # Case 4: payload_builder returns None -> skipped disabled, no /notify
    tablet_on = dict(tablet_no_wake, id="tv", allow_dreaming=True)
    s_disabled = FakeSession(
        get_map={
            "http://192.0.2.23:7979/state": FakeResponse(200, {"screenOn": False, "dreaming": True})
        }
    )
    res_disabled = pt.dispatch_notify({}, [tablet_on], s_disabled, payload_builder=lambda _t, _c: None)
    assert [(r["target_id"], r["status"], r["reason"]) for r in res_disabled] == [
        ("tv", "skipped", "disabled")
    ]
    assert s_disabled.posts == []


def test_motion_popup_config_v2_appearance_and_group_override(
    motion_mod, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg = _sample_v2_popup_cfg()
    cfg_file = tmp_path / "popup.json"
    cfg_file.write_text(json.dumps(cfg), encoding="utf-8")
    log_dir = tmp_path / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    tv_log = log_dir / "tv_events.jsonl"

    session = FakeSession(
        get_map={
            "http://192.0.2.31:7979/state": FakeResponse(200, {"screenOn": False, "dreaming": True}),
            "http://192.0.2.23:7979/state": TimeoutError("lan down"),
            "http://100.64.0.12:7979/state": FakeResponse(200, {"screenOn": True, "dreaming": False}),
        }
    )
    monkeypatch.setattr(motion_mod, "POPUP_CONFIG_FILE", str(cfg_file))
    motion_mod._POPUP_CACHE["mtime"] = 0.0
    motion_mod._POPUP_CACHE["cfg"] = None
    monkeypatch.setattr(motion_mod, "TARGETS_FILE", str(tmp_path / "missing_targets.json"))
    monkeypatch.setattr(motion_mod, "LOG_DIR", str(log_dir))
    monkeypatch.setattr(motion_mod, "TV_LOG", str(tv_log))
    monkeypatch.setattr(motion_mod, "S", session)
    motion_mod.LAST["popups"] = 0

    assert motion_mod.notify_popup("teman", 30) == 200
    assert motion_mod.LAST["popups"] == 2
    assert len(session.posts) == 2

    tv_post, tab_post = session.posts
    assert tv_post["url"] == "http://192.0.2.31:7979/notify"
    assert tv_post["json"]["title"] == "Visitor (global)"
    assert tv_post["json"]["position"] == 0
    assert tv_post["json"]["duration"] == 30
    assert tv_post["json"]["media"]["web"]["uri"] == "http://192.0.2.13:8099/tv.html"

    assert tab_post["url"] == "http://100.64.0.12:7979/notify"
    assert tab_post["json"]["title"] == "Visitor (tablet)"
    assert tab_post["json"]["position"] == 2
    assert tab_post["json"]["duration"] == 15
    assert tab_post["json"]["media"]["web"]["width"] == 480
    assert tab_post["json"]["media"]["web"]["uri"] == "http://100.64.0.13:8099/tv.html"

    tv_events = [e for e in _read_jsonl(tv_log) if e.get("type") == "popup_notify"]
    assert len(tv_events) == 1
    assert tv_events[0]["code"] == 200
    assert tv_events[0]["duration"] == 30

    # Per-target disable override for tablet only
    cfg["targets"][1]["appearance"]["groups"]["teman"]["enabled"] = False
    cfg_file.write_text(json.dumps(cfg), encoding="utf-8")
    motion_mod._POPUP_CACHE["mtime"] = 0.0
    motion_mod._POPUP_CACHE["cfg"] = None
    session.posts.clear()
    session.get_map["http://192.0.2.23:7979/state"] = FakeResponse(200, {"screenOn": True, "dreaming": False})

    assert motion_mod.notify_popup("teman", 30) == 200
    assert [p["url"] for p in session.posts] == ["http://192.0.2.31:7979/notify"]
    pt_events = _read_jsonl(log_dir / "popup_targets.jsonl")
    assert any(e["target"] == "tablet" and e["status"] == "skipped" and e["reason"] == "disabled" for e in pt_events)
