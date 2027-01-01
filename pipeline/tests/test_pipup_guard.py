"""Offline unit tests for pipeline/pipup_guard.py and its systemd reference units."""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

PIPELINE_DIR = Path(__file__).resolve().parent.parent


def _load_guard() -> types.ModuleType:
    path = PIPELINE_DIR / "pipup_guard.py"
    sys.modules.pop("pipup_guard_under_test", None)
    spec = importlib.util.spec_from_file_location("pipup_guard_under_test", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["pipup_guard_under_test"] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def guard() -> types.ModuleType:
    mod = _load_guard()
    yield mod
    sys.modules.pop("pipup_guard_under_test", None)


def _cfg(tmp_path: Path, retry_s: float = 120.0) -> dict:
    return {
        "pipup_url": "http://127.0.0.1:7979",
        "adb_serial": "127.0.0.1:5555",
        "adb_bin": "/nonexistent/adb",
        "log_path": str(tmp_path / "logs" / "pipup_guard.jsonl"),
        "state_path": str(tmp_path / "state" / "pipup_guard.json"),
        "retry_s": retry_s,
    }


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_pipup_up_never_calls_adb(guard: types.ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    adb_called = {"state": 0, "awake": 0, "start": 0}

    monkeypatch.setattr(guard.time, "time", lambda: 1000.0)
    monkeypatch.setattr(guard, "probe_pipup", lambda url, timeout=2.0: True)

    def _fail_state(*a, **kw):
        adb_called["state"] += 1
        return "device"

    def _fail_awake(*a, **kw):
        adb_called["awake"] += 1
        return True

    def _fail_start(*a, **kw):
        adb_called["start"] += 1
        return True, ""

    monkeypatch.setattr(guard, "adb_get_state", _fail_state)
    monkeypatch.setattr(guard, "adb_is_awake", _fail_awake)
    monkeypatch.setattr(guard, "adb_start_pipup", _fail_start)

    res = guard.run_once(cfg)
    assert res["action"] == "pipup_ok"
    assert res["status"] == "up"
    assert adb_called == {"state": 0, "awake": 0, "start": 0}

    state = json.loads(Path(cfg["state_path"]).read_text(encoding="utf-8"))
    assert state["status"] == "up"
    assert state["last_ok_ts"] == 1000.0

    # First transition logs pipup_ok; repeated up does not spam the log.
    logs_after_first = _read_jsonl(Path(cfg["log_path"]))
    assert [e["event"] for e in logs_after_first] == ["pipup_ok"]

    monkeypatch.setattr(guard.time, "time", lambda: 1060.0)
    res2 = guard.run_once(cfg)
    assert res2["status"] == "up"
    logs_after_second = _read_jsonl(Path(cfg["log_path"]))
    assert len(logs_after_second) == 1


def test_down_adb_unreachable_skips_start(guard: types.ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    start_calls = 0

    def _start(*a, **kw):
        nonlocal start_calls
        start_calls += 1
        return True, ""

    monkeypatch.setattr(guard.time, "time", lambda: 2000.0)
    monkeypatch.setattr(guard, "probe_pipup", lambda url, timeout=2.0: False)
    monkeypatch.setattr(guard, "adb_get_state", lambda adb, serial, timeout=5.0: "offline")
    monkeypatch.setattr(guard, "adb_start_pipup", _start)

    res = guard.run_once(cfg)
    assert res["action"] == "tv_adb_unreachable"
    assert start_calls == 0

    logs = _read_jsonl(Path(cfg["log_path"]))
    assert [e["event"] for e in logs] == ["tv_adb_unreachable"]

    # Repeated unreachable state does not emit duplicate transition log.
    monkeypatch.setattr(guard.time, "time", lambda: 2060.0)
    guard.run_once(cfg)
    assert len(_read_jsonl(Path(cfg["log_path"]))) == 1


def test_down_adb_device_asleep_skips_start(guard: types.ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    start_calls = 0

    def _start(*a, **kw):
        nonlocal start_calls
        start_calls += 1
        return True, ""

    monkeypatch.setattr(guard.time, "time", lambda: 3000.0)
    monkeypatch.setattr(guard, "probe_pipup", lambda url, timeout=2.0: False)
    monkeypatch.setattr(guard, "adb_get_state", lambda adb, serial, timeout=5.0: "device")
    monkeypatch.setattr(
        guard,
        "_run_adb",
        lambda adb, serial, args, timeout=5.0: (0, "Display Power: mWakefulness=Asleep\n", ""),
    )
    monkeypatch.setattr(guard, "adb_start_pipup", _start)

    res = guard.run_once(cfg)
    assert res["action"] == "tv_asleep_skip"
    assert start_calls == 0

    logs = _read_jsonl(Path(cfg["log_path"]))
    assert [e["event"] for e in logs] == ["tv_asleep_skip"]


def test_down_awake_recovers_pipup(guard: types.ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    probes = iter([False, True])
    start_calls = 0

    def _probe(url, timeout=2.0):
        return next(probes)

    def _start(adb, serial, timeout=10.0):
        nonlocal start_calls
        start_calls += 1
        return True, ""

    monkeypatch.setattr(guard.time, "time", lambda: 4000.0)
    monkeypatch.setattr(guard.time, "sleep", lambda _s: None)
    monkeypatch.setattr(guard, "probe_pipup", _probe)
    monkeypatch.setattr(guard, "adb_get_state", lambda adb, serial, timeout=5.0: "device")
    monkeypatch.setattr(guard, "adb_is_awake", lambda adb, serial, timeout=5.0: True)
    monkeypatch.setattr(guard, "adb_start_pipup", _start)

    res = guard.run_once(cfg)
    assert res["action"] == "pipup_recovered"
    assert res["status"] == "up"
    assert start_calls == 1

    state = json.loads(Path(cfg["state_path"]).read_text(encoding="utf-8"))
    assert state["status"] == "up"
    assert state["last_attempt_ts"] == 4000.0

    logs = _read_jsonl(Path(cfg["log_path"]))
    assert len(logs) == 1
    assert logs[0]["event"] == "pipup_recovered"
    assert logs[0]["waited_s"] == 1.0


def test_recovery_failure_respects_cooldown(guard: types.ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cfg = _cfg(tmp_path, retry_s=120.0)
    now = {"t": 5000.0}
    start_calls = 0

    def _start(adb, serial, timeout=10.0):
        nonlocal start_calls
        start_calls += 1
        return True, ""

    monkeypatch.setattr(guard.time, "time", lambda: now["t"])
    monkeypatch.setattr(guard.time, "sleep", lambda _s: None)
    monkeypatch.setattr(guard, "probe_pipup", lambda url, timeout=2.0: False)
    monkeypatch.setattr(guard, "adb_get_state", lambda adb, serial, timeout=5.0: "device")
    monkeypatch.setattr(guard, "adb_is_awake", lambda adb, serial, timeout=5.0: True)
    monkeypatch.setattr(guard, "adb_start_pipup", _start)

    # First run fails and records attempt timestamp.
    res1 = guard.run_once(cfg)
    assert res1["action"] == "pipup_recover_failed"
    assert start_calls == 1

    logs = _read_jsonl(Path(cfg["log_path"]))
    assert [e["event"] for e in logs] == ["pipup_recover_failed"]

    # Within cooldown: must NOT call start again.
    now["t"] = 5060.0
    res2 = guard.run_once(cfg)
    assert res2["action"] == "cooldown_skip"
    assert start_calls == 1

    # Past cooldown: allowed to attempt start again.
    now["t"] = 5121.0
    res3 = guard.run_once(cfg)
    assert res3["action"] == "pipup_recover_failed"
    assert start_calls == 2


def test_resolve_pipup_url_env_override_and_trailing_slash(
    guard: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CCTV_PIPUP_URL", "http://192.0.2.10:7979///")
    assert guard.resolve_pipup_url() == "http://192.0.2.10:7979"


def test_adb_connect_uses_configured_bin_without_serial_flag(
    guard: types.ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[list[str], float]] = []

    class _Proc:
        returncode = 0
        stdout = "connected to 192.0.2.31:5555\n"
        stderr = ""

    def _fake_run(cmd, capture_output, text, timeout, check):
        seen.append((list(cmd), timeout))
        return _Proc()

    monkeypatch.setattr(guard.subprocess, "run", _fake_run)
    ok, detail = guard.adb_connect("/custom/bin/adb", "192.0.2.31:5555", timeout=5.0)
    assert ok is True
    assert "connected" in detail
    assert seen == [(["/custom/bin/adb", "connect", "192.0.2.31:5555"], 5.0)]


def test_down_adb_unknown_reconnects_and_recovers(
    guard: types.ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg = _cfg(tmp_path)
    states = iter(["", "", "device"])
    probes = iter([False, True])
    connect_calls: list[tuple[str, str]] = []
    start_calls = 0

    def _get_state(adb, serial, timeout=5.0):
        return next(states)

    def _connect(adb, serial, timeout=5.0):
        connect_calls.append((adb, serial))
        return True, "connected to 127.0.0.1:5555"

    def _start(adb, serial, timeout=10.0):
        nonlocal start_calls
        start_calls += 1
        return True, ""

    monkeypatch.setattr(guard.time, "time", lambda: 6000.0)
    monkeypatch.setattr(guard.time, "sleep", lambda _s: None)
    monkeypatch.setattr(guard, "probe_pipup", lambda url, timeout=2.0: next(probes))
    monkeypatch.setattr(guard, "adb_get_state", _get_state)
    monkeypatch.setattr(guard, "adb_connect", _connect)
    monkeypatch.setattr(guard, "adb_is_awake", lambda adb, serial, timeout=5.0: True)
    monkeypatch.setattr(guard, "adb_start_pipup", _start)

    res = guard.run_once(cfg)
    assert res["action"] == "pipup_recovered"
    assert connect_calls == [(cfg["adb_bin"], cfg["adb_serial"])]
    assert start_calls == 1


def test_down_adb_connect_fails_logs_unreachable(
    guard: types.ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg = _cfg(tmp_path)
    connect_calls: list[tuple[str, str]] = []
    start_calls = 0

    def _connect(adb, serial, timeout=5.0):
        connect_calls.append((adb, serial))
        return False, "connection refused"

    def _start(adb, serial, timeout=10.0):
        nonlocal start_calls
        start_calls += 1
        return True, ""

    monkeypatch.setattr(guard.time, "time", lambda: 7000.0)
    monkeypatch.setattr(guard, "probe_pipup", lambda url, timeout=2.0: False)
    monkeypatch.setattr(guard, "adb_get_state", lambda adb, serial, timeout=5.0: "")
    monkeypatch.setattr(guard, "adb_connect", _connect)
    monkeypatch.setattr(guard, "adb_start_pipup", _start)

    res = guard.run_once(cfg)
    assert res["action"] == "tv_adb_unreachable"
    assert connect_calls == [(cfg["adb_bin"], cfg["adb_serial"])]
    assert start_calls == 0

    logs = _read_jsonl(Path(cfg["log_path"]))
    assert [e["event"] for e in logs] == ["tv_adb_unreachable"]


def test_down_adb_already_device_skips_connect(
    guard: types.ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cfg = _cfg(tmp_path)
    connect_calls = 0

    def _connect(*a, **kw):
        nonlocal connect_calls
        connect_calls += 1
        return True, ""

    monkeypatch.setattr(guard.time, "time", lambda: 8000.0)
    monkeypatch.setattr(guard, "probe_pipup", lambda url, timeout=2.0: False)
    monkeypatch.setattr(guard, "adb_get_state", lambda adb, serial, timeout=5.0: "device")
    monkeypatch.setattr(guard, "adb_connect", _connect)
    monkeypatch.setattr(guard, "adb_is_awake", lambda adb, serial, timeout=5.0: False)

    res = guard.run_once(cfg)
    assert res["action"] == "tv_asleep_skip"
    assert connect_calls == 0


def test_systemd_units_static_assertions() -> None:
    service = (PIPELINE_DIR / "units" / "cctv-pipup-guard.service").read_text(encoding="utf-8")
    timer = (PIPELINE_DIR / "units" / "cctv-pipup-guard.timer").read_text(encoding="utf-8")

    assert "Type=oneshot" in service
    assert "ExecStart=/opt/cctv/cctv-motion/venv/bin/python /opt/cctv/cctv-motion/pipup_guard.py" in service

    assert "OnBootSec=1min" in timer
    assert "OnUnitActiveSec=1min" in timer
    assert "AccuracySec=10s" in timer
    assert "Persistent=true" in timer
    assert "WantedBy=timers.target" in timer
