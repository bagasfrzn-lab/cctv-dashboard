#!/usr/bin/env python3
"""PiPup overlay watchdog for Android TV TV via ADB (stdlib only).

Probes PiPup GET {base}/state. When down and the TV is ADB-reachable and awake,
attempts a cooldown-gated foreground service restart via a fixed ADB command.
Never raises on log/state IO errors and always exits 0 (systemd oneshot timer).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_PIPUP_URL = "http://192.0.2.31:7979"
DEFAULT_ADB_SERIAL = "192.0.2.31:5555"
DEFAULT_ADB_BIN = "/opt/cctv/.local/opt/platform-tools/adb"
DEFAULT_LOG_PATH = "/opt/cctv/cctv-motion/logs/pipup_guard.jsonl"
DEFAULT_STATE_PATH = "/opt/cctv/cctv-motion/state/pipup_guard.json"
DEFAULT_RETRY_S = 120.0

PROBE_TIMEOUT_S = 2.0
ADB_TIMEOUT_S = 5.0
START_TIMEOUT_S = 10.0
POLL_TIMEOUT_S = 6.0
POLL_INTERVAL_S = 1.0
CONNECT_POLL_TIMEOUT_S = 3.0
CONNECT_POLL_INTERVAL_S = 0.5
MAX_ERROR_LEN = 200

PIPUP_START_CMD = "am start-foreground-service -n nl.rogro82.pipup/.PiPupService"
TV_POWER_CMD = "dumpsys power"
AWAKE_MARKER = "mWakefulness=Awake"


def _utc_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


def _bound_error(text: str, limit: int = MAX_ERROR_LEN) -> str:
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 3] + "..."


def resolve_pipup_url() -> str:
    """Resolve PiPup base URL: CCTV_PIPUP_URL > site_profile > default."""
    env_url = (os.environ.get("CCTV_PIPUP_URL") or "").strip()
    if env_url:
        return env_url.rstrip("/")

    try:
        if "/opt/cctv/cctv-settings" not in sys.path:
            sys.path.insert(0, "/opt/cctv/cctv-settings")
        from site_profile import load_site_profile  # type: ignore[import-not-found]

        profile = load_site_profile()
        if isinstance(profile, dict):
            url = ((profile.get("urls") or {}).get("pipup") or "").strip()
            if url:
                return url.rstrip("/")
    except Exception:
        pass

    return DEFAULT_PIPUP_URL.rstrip("/")


def load_config() -> dict[str, Any]:
    """Build runtime configuration from environment variables and defaults."""
    retry_raw = os.environ.get("CCTV_PIPUP_GUARD_RETRY_S", "")
    try:
        retry_s = float(retry_raw) if retry_raw.strip() else DEFAULT_RETRY_S
        if retry_s < 0:
            retry_s = DEFAULT_RETRY_S
    except ValueError:
        retry_s = DEFAULT_RETRY_S

    return {
        "pipup_url": resolve_pipup_url(),
        "adb_serial": (os.environ.get("CCTV_TV_ADB_SERIAL") or DEFAULT_ADB_SERIAL).strip(),
        "adb_bin": (os.environ.get("CCTV_ADB_BIN") or DEFAULT_ADB_BIN).strip(),
        "log_path": (os.environ.get("CCTV_PIPUP_GUARD_LOG") or DEFAULT_LOG_PATH).strip(),
        "state_path": (os.environ.get("CCTV_PIPUP_GUARD_STATE") or DEFAULT_STATE_PATH).strip(),
        "retry_s": retry_s,
    }


def probe_pipup(base_url: str, timeout: float = PROBE_TIMEOUT_S) -> bool:
    """Return True iff GET {base_url}/state returns HTTP 200 and a JSON object."""
    url = f"{base_url.rstrip('/')}/state"
    req = urllib.request.Request(url, method="GET")
    eff_timeout = min(float(timeout), PROBE_TIMEOUT_S)
    try:
        with urllib.request.urlopen(req, timeout=eff_timeout) as resp:
            if getattr(resp, "status", None) != 200:
                return False
            raw = resp.read().decode("utf-8", errors="replace")
        data = json.loads(raw)
        return isinstance(data, dict)
    except Exception:
        return False


def _run_adb(adb_bin: str, serial: str, args: list[str], timeout: float) -> tuple[int, str, str]:
    """Execute ADB without a shell. Returns (returncode, stdout, stderr)."""
    cmd = [adb_bin, "-s", serial, *args]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired:
        return 124, "", f"adb timeout after {timeout}s"
    except Exception as exc:
        return 127, "", _bound_error(repr(exc))


def adb_get_state(adb_bin: str, serial: str, timeout: float = ADB_TIMEOUT_S) -> str:
    """Return stripped `adb get-state` output, or empty string on error."""
    rc, stdout, _stderr = _run_adb(adb_bin, serial, ["get-state"], timeout=timeout)
    if rc != 0:
        return ""
    return stdout.strip()


def adb_connect(adb_bin: str, serial: str, timeout: float = ADB_TIMEOUT_S) -> tuple[bool, str]:
    """Run `adb connect <serial>` without `-s`. Returns (ok, detail)."""
    cmd = [adb_bin, "connect", serial]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()
        if proc.returncode == 0:
            return True, _bound_error(stdout)
        return False, _bound_error(stderr or stdout or f"adb exit {proc.returncode}")
    except subprocess.TimeoutExpired:
        return False, f"adb timeout after {timeout}s"
    except Exception as exc:
        return False, _bound_error(repr(exc))


def adb_is_awake(adb_bin: str, serial: str, timeout: float = ADB_TIMEOUT_S) -> bool:
    """Return True iff `dumpsys power` reports mWakefulness=Awake."""
    rc, stdout, _stderr = _run_adb(adb_bin, serial, ["shell", TV_POWER_CMD], timeout=timeout)
    if rc != 0:
        return False
    return AWAKE_MARKER in stdout


def adb_start_pipup(adb_bin: str, serial: str, timeout: float = START_TIMEOUT_S) -> tuple[bool, str]:
    """Run the fixed PiPup foreground service start command via ADB."""
    rc, stdout, stderr = _run_adb(adb_bin, serial, ["shell", PIPUP_START_CMD], timeout=timeout)
    if rc == 0:
        return True, ""
    detail = stderr.strip() or stdout.strip() or f"adb exit {rc}"
    return False, _bound_error(detail)


def load_state(state_path: str | Path) -> dict[str, Any]:
    """Load watchdog JSON state; return empty dict on missing/corrupt/IO error."""
    try:
        p = Path(state_path)
        if not p.exists():
            return {}
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_state(state_path: str | Path, state: dict[str, Any]) -> None:
    """Persist watchdog JSON state, creating parent dirs; never raises."""
    try:
        p = Path(state_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(state, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(p)
    except Exception:
        pass


def append_log(log_path: str | Path, event: str, ts: float, **fields: Any) -> None:
    """Append one JSONL record, creating parent dirs; never raises."""
    record: dict[str, Any] = {"ts": _utc_iso(ts), "event": event}
    record.update(fields)
    try:
        p = Path(log_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, sort_keys=True) + "\n")
    except Exception:
        pass


def run_once(config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run a single watchdog check/recovery cycle and return the outcome dict."""
    cfg = config if config is not None else load_config()
    base_url = str(cfg["pipup_url"]).rstrip("/")
    serial = str(cfg["adb_serial"])
    adb_bin = str(cfg["adb_bin"])
    log_path = cfg["log_path"]
    state_path = cfg["state_path"]
    retry_s = float(cfg["retry_s"])

    now = float(time.time())
    state = load_state(state_path)
    prev_status = state.get("status")
    last_ok_ts = state.get("last_ok_ts")
    last_attempt_ts = state.get("last_attempt_ts")

    if probe_pipup(base_url, timeout=PROBE_TIMEOUT_S):
        if prev_status != "up":
            append_log(log_path, "pipup_ok", now, pipup_url=base_url)
        new_state: dict[str, Any] = {
            "status": "up",
            "last_check_ts": now,
            "last_ok_ts": now,
            "last_attempt_ts": last_attempt_ts,
            "last_error": None,
        }
        save_state(state_path, new_state)
        return {"action": "pipup_ok", "status": "up"}

    adb_state = adb_get_state(adb_bin, serial, timeout=ADB_TIMEOUT_S)
    if adb_state != "device":
        connect_ok, _connect_detail = adb_connect(adb_bin, serial, timeout=ADB_TIMEOUT_S)
        if connect_ok:
            waited = 0.0
            while waited < CONNECT_POLL_TIMEOUT_S:
                adb_state = adb_get_state(adb_bin, serial, timeout=ADB_TIMEOUT_S)
                if adb_state == "device":
                    break
                step = min(CONNECT_POLL_INTERVAL_S, CONNECT_POLL_TIMEOUT_S - waited)
                time.sleep(step)
                waited += step
            else:
                adb_state = adb_get_state(adb_bin, serial, timeout=ADB_TIMEOUT_S)
    if adb_state != "device":
        if prev_status != "tv_adb_unreachable":
            append_log(
                log_path,
                "tv_adb_unreachable",
                now,
                adb_serial=serial,
                adb_state=adb_state or "unknown",
            )
        new_state = {
            "status": "tv_adb_unreachable",
            "last_check_ts": now,
            "last_ok_ts": last_ok_ts,
            "last_attempt_ts": last_attempt_ts,
            "last_error": f"adb_state={adb_state or 'unknown'}",
        }
        save_state(state_path, new_state)
        return {"action": "tv_adb_unreachable", "status": "tv_adb_unreachable"}

    if not adb_is_awake(adb_bin, serial, timeout=ADB_TIMEOUT_S):
        if prev_status != "tv_asleep_skip":
            append_log(log_path, "tv_asleep_skip", now, adb_serial=serial)
        new_state = {
            "status": "tv_asleep_skip",
            "last_check_ts": now,
            "last_ok_ts": last_ok_ts,
            "last_attempt_ts": last_attempt_ts,
            "last_error": None,
        }
        save_state(state_path, new_state)
        return {"action": "tv_asleep_skip", "status": "tv_asleep_skip"}

    if last_attempt_ts is not None and (now - float(last_attempt_ts)) < retry_s:
        new_state = {
            "status": prev_status or "pipup_recover_failed",
            "last_check_ts": now,
            "last_ok_ts": last_ok_ts,
            "last_attempt_ts": last_attempt_ts,
            "last_error": state.get("last_error"),
        }
        save_state(state_path, new_state)
        return {"action": "cooldown_skip", "status": new_state["status"]}

    ok, start_err = adb_start_pipup(adb_bin, serial, timeout=START_TIMEOUT_S)
    attempt_ts = now
    waited = 0.0
    recovered = False

    if ok:
        while waited < POLL_TIMEOUT_S:
            step = min(POLL_INTERVAL_S, POLL_TIMEOUT_S - waited)
            time.sleep(step)
            waited += step
            if probe_pipup(base_url, timeout=PROBE_TIMEOUT_S):
                recovered = True
                break

    if recovered:
        waited_s = round(waited, 2)
        append_log(
            log_path,
            "pipup_recovered",
            float(time.time()),
            pipup_url=base_url,
            waited_s=waited_s,
        )
        new_state = {
            "status": "up",
            "last_check_ts": now,
            "last_ok_ts": float(time.time()),
            "last_attempt_ts": attempt_ts,
            "last_error": None,
        }
        save_state(state_path, new_state)
        return {"action": "pipup_recovered", "status": "up", "waited_s": waited_s}

    err_msg = _bound_error(start_err if not ok else f"pipup still down after {waited:.1f}s")
    waited_s = round(waited, 2)
    append_log(
        log_path,
        "pipup_recover_failed",
        float(time.time()),
        pipup_url=base_url,
        waited_s=waited_s,
        error=err_msg,
    )
    new_state = {
        "status": "pipup_recover_failed",
        "last_check_ts": now,
        "last_ok_ts": last_ok_ts,
        "last_attempt_ts": attempt_ts,
        "last_error": err_msg,
    }
    save_state(state_path, new_state)
    return {"action": "pipup_recover_failed", "status": "pipup_recover_failed", "error": err_msg}


def main() -> int:
    try:
        run_once()
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
