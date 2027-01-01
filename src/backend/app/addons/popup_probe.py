"""Read-only HTTP and optional ADB target probing for PiPup devices (Phase 7).

Pure, testable, zero config writes, zero shell interpolation, bounded timeouts.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import httpx

DEFAULT_ADB_BIN = "/opt/cctv/.local/opt/platform-tools/adb"
PIPUP_PACKAGE = "nl.rogro82.pipup"
CANDIDATE_TIMEOUT_S = 2.0
ADB_CMD_TIMEOUT_S = 3.0
ADB_CONNECT_TIMEOUT_S = 2.0
ADB_TOTAL_BUDGET_S = 8.0
MAX_ERROR_LEN = 200

ADB_SERIAL_RE = re.compile(r"^[A-Za-z0-9._:\[\]-]{1,100}$")
_GETPROP_RE = re.compile(r"^\[([^\]]+)\]:\s*\[(.*)\]$")
_WM_OVERRIDE_SIZE_RE = re.compile(r"Override size:\s*(\d+)x(\d+)", re.IGNORECASE)
_WM_PHYSICAL_SIZE_RE = re.compile(r"Physical size:\s*(\d+)x(\d+)", re.IGNORECASE)
_WM_OVERRIDE_DENSITY_RE = re.compile(r"Override density:\s*(\d+)", re.IGNORECASE)
_WM_PHYSICAL_DENSITY_RE = re.compile(r"Physical density:\s*(\d+)", re.IGNORECASE)
_WAKEFULNESS_RE = re.compile(r"mWakefulness=([A-Za-z]+)")
_VERSION_NAME_RE = re.compile(r"versionName=([^\s]+)")
_IPV4_RE = re.compile(r"\binet\s+(\d{1,3}(?:\.\d{1,3}){3})/")
_POST_NOTIF_GRANTED_RE = re.compile(
    r"POST_NOTIFICATIONS:.*?\bgranted=(true|false)\b", re.IGNORECASE
)

HttpGetFn = Callable[[str, float], Any]
AdbRunnerFn = Callable[[list[str], float], Any]


def validate_adb_serial(serial: Any) -> bool:
    """Return True if serial is a safe, valid ADB serial string."""
    return isinstance(serial, str) and bool(ADB_SERIAL_RE.match(serial))


def get_adb_bin() -> str:
    """Return configured ADB binary path from CCTV_DASH_ADB_BIN or default."""
    return os.environ.get("CCTV_DASH_ADB_BIN") or DEFAULT_ADB_BIN


def _now_site_str(settings: Any) -> str:
    offset = getattr(settings, "site_utc_offset_hours", 7)
    try:
        tz = timezone(timedelta(hours=int(offset)))
    except (TypeError, ValueError):
        tz = timezone.utc
    return datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S")


def _truncate_err(msg: Any) -> str:
    text = str(msg).strip() if msg is not None else ""
    if len(text) > MAX_ERROR_LEN:
        return text[:MAX_ERROR_LEN]
    return text


def _default_http_get(url: str, timeout: float) -> tuple[int, dict[str, Any] | None, str | None]:
    safe_timeout = min(CANDIDATE_TIMEOUT_S, max(0.1, float(timeout)))
    with httpx.Client(timeout=safe_timeout) as client:
        resp = client.get(url)
    code = int(resp.status_code)
    if code != 200:
        return code, None, f"http {code}"
    data = resp.json()
    if not isinstance(data, dict):
        return code, None, "invalid state payload"
    return code, data, None


def _normalize_http_result(result: Any) -> tuple[int | None, dict[str, Any] | None, str | None]:
    """Normalize injected http_get return values (tuple, dict, or Response-like)."""
    if isinstance(result, tuple):
        if len(result) == 3:
            code, data, err = result
            return (
                int(code) if code is not None else None,
                data if isinstance(data, dict) else None,
                _truncate_err(err) if err else None,
            )
        if len(result) == 2:
            code, data = result
            code_int = int(code) if code is not None else None
            if code_int == 200 and isinstance(data, dict):
                return code_int, data, None
            return code_int, None, f"http {code_int}" if code_int != 200 else "invalid state payload"

    if hasattr(result, "status_code") and hasattr(result, "json"):
        code_int = int(result.status_code)
        if code_int != 200:
            return code_int, None, f"http {code_int}"
        data = result.json()
        if not isinstance(data, dict):
            return code_int, None, "invalid state payload"
        return code_int, data, None

    if isinstance(result, dict):
        return 200, result, None

    return None, None, "invalid http response"


def _default_adb_runner(args: list[str], timeout: float) -> tuple[int, str, str]:
    proc = subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=timeout,
        shell=False,
        check=False,
    )
    return int(proc.returncode), proc.stdout or "", proc.stderr or ""


def _normalize_adb_result(result: Any) -> tuple[int, str, str]:
    if isinstance(result, subprocess.CompletedProcess):
        return int(result.returncode), str(result.stdout or ""), str(result.stderr or "")
    if isinstance(result, tuple) and len(result) == 3:
        rc, out, err = result
        return int(rc), str(out or ""), str(err or "")
    if isinstance(result, str):
        return 0, result, ""
    if hasattr(result, "returncode"):
        return (
            int(result.returncode),
            str(getattr(result, "stdout", "") or ""),
            str(getattr(result, "stderr", "") or ""),
        )
    return 1, "", "invalid adb runner result"


def parse_getprop(output: str) -> dict[str, str]:
    """Parse `adb shell getprop` output into a key->value dict."""
    props: dict[str, str] = {}
    for line in output.splitlines():
        match = _GETPROP_RE.match(line.strip())
        if match:
            props[match.group(1).strip()] = match.group(2).strip()
    return props


def parse_wm_size(output: str) -> tuple[int | None, int | None]:
    """Parse `wm size` output, preferring Override size over Physical size."""
    match = _WM_OVERRIDE_SIZE_RE.search(output) or _WM_PHYSICAL_SIZE_RE.search(output)
    if not match:
        return None, None
    try:
        return int(match.group(1)), int(match.group(2))
    except ValueError:
        return None, None


def parse_wm_density(output: str) -> tuple[int | None, int | None]:
    """Parse `wm density` output into (physical_density, override_density)."""
    phys_m = _WM_PHYSICAL_DENSITY_RE.search(output)
    over_m = _WM_OVERRIDE_DENSITY_RE.search(output)
    physical = int(phys_m.group(1)) if phys_m else None
    override = int(over_m.group(1)) if over_m else None
    return physical, override


def _parse_primary_ipv4(output: str) -> str | None:
    for match in _IPV4_RE.finditer(output):
        ip = match.group(1)
        if not ip.startswith("127."):
            return ip
    return None


def _parse_overlay_appops(output: str) -> bool | None:
    text = output.strip().lower()
    if not text:
        return None
    if "allow" in text:
        return True
    if any(tok in text for tok in ("ignore", "deny", "errored")):
        return False
    return None


def _parse_accessibility(output: str) -> bool | None:
    text = output.strip()
    if not text:
        return None
    if text.lower() == "null":
        return False
    return PIPUP_PACKAGE in text


def _parse_battery_whitelist(output: str) -> bool | None:
    if not output.strip():
        return None
    return PIPUP_PACKAGE in output


def _parse_mdns_services(output: str, host: str) -> list[str]:
    """Parse `adb mdns services` output for `_adb-tls-connect._tcp` matching host."""
    target_host = host.strip() if isinstance(host, str) else ""
    if not target_host or not isinstance(output, str):
        return []
    seen: set[str] = set()
    candidates: list[str] = []
    for line in output.splitlines():
        if "_adb-tls-connect._tcp" not in line:
            continue
        tokens = line.strip().split()
        if not tokens:
            continue
        cand = tokens[-1]
        if ":" not in cand or not validate_adb_serial(cand):
            continue
        cand_host, port_str = cand.rsplit(":", 1)
        if cand_host != target_host or not port_str.isdigit():
            continue
        port = int(port_str)
        if not (1 <= port <= 65535):
            continue
        if cand not in seen:
            seen.add(cand)
            candidates.append(cand)
    return candidates


def _discover_adb_serial(
    serial: str,
    adb_bin: str,
    run: Callable[..., tuple[int, str, str]],
) -> str | None:
    """Discover a rotated wireless debugging TLS port for serial's host via mDNS."""
    try:
        if ":" not in serial:
            return None
        host = serial.rsplit(":", 1)[0]
        if not host:
            return None
        rc, out, _ = run([adb_bin, "mdns", "services"], cap_timeout=ADB_CONNECT_TIMEOUT_S)
        if rc != 0 or not out:
            return None
        for cand in _parse_mdns_services(out, host):
            if cand == serial:
                continue
            rc_c, _, _ = run([adb_bin, "connect", cand], cap_timeout=ADB_CONNECT_TIMEOUT_S)
            if rc_c == 124:
                break
            rc_s, out_s, _ = run(
                [adb_bin, "-s", cand, "get-state"], cap_timeout=ADB_CONNECT_TIMEOUT_S
            )
            if rc_s == 0 and out_s.strip() == "device":
                return cand
            if rc_s == 124:
                break
        return None
    except Exception:  # noqa: BLE001 — discovery must never raise
        return None


def _extract_pipup_subset(data: dict[str, Any]) -> dict[str, Any]:
    raw_dev = data.get("device") if isinstance(data.get("device"), dict) else {}
    raw_perms = data.get("permissions") if isinstance(data.get("permissions"), dict) else {}
    raw_power = data.get("power") if isinstance(data.get("power"), dict) else {}

    def _opt_bool(d: dict[str, Any], key: str) -> bool | None:
        val = d.get(key)
        return val if isinstance(val, bool) else None

    return {
        "app": data.get("app"),
        "version": data.get("version"),
        "source": data.get("source"),
        "device": {
            "model": raw_dev.get("model"),
            "manufacturer": raw_dev.get("manufacturer"),
            "android": raw_dev.get("android"),
        }
        if raw_dev
        else None,
        "screenOn": data.get("screenOn") if isinstance(data.get("screenOn"), bool) else None,
        "dreaming": data.get("dreaming") if isinstance(data.get("dreaming"), bool) else None,
        "visible": data.get("visible") if isinstance(data.get("visible"), bool) else None,
        "permissions": {
            "overlay": _opt_bool(raw_perms, "overlay"),
            "notifications": _opt_bool(raw_perms, "notifications"),
            "autoStart": _opt_bool(raw_perms, "autoStart"),
            "installPackages": _opt_bool(raw_perms, "installPackages"),
            "accessibility": _opt_bool(raw_perms, "accessibility"),
            "usage": _opt_bool(raw_perms, "usage"),
        },
        "power": {
            "canWake": _opt_bool(raw_power, "canWake"),
        },
        "id": data.get("id"),
        "name": data.get("name"),
        "uptime": data.get("uptime"),
        "popupsShown": data.get("popupsShown"),
        "watchdogCleanups": data.get("watchdogCleanups"),
    }


def _build_permissions_summary(
    pipup: dict[str, Any] | None,
    android: dict[str, Any] | None,
    adb_authorized: bool | None,
) -> dict[str, bool | None]:
    p_perms = pipup.get("permissions", {}) if isinstance(pipup, dict) else {}

    def _pick(p_val: Any, a_val: Any) -> bool | None:
        if isinstance(p_val, bool):
            return p_val
        if isinstance(a_val, bool):
            return a_val
        return None

    return {
        "overlay": _pick(
            p_perms.get("overlay"),
            android.get("overlay_allowed") if android else None,
        ),
        "notifications": _pick(
            p_perms.get("notifications"),
            android.get("notifications_granted") if android else None,
        ),
        "auto_start": p_perms.get("autoStart") if isinstance(p_perms.get("autoStart"), bool) else None,
        "accessibility": _pick(
            p_perms.get("accessibility"),
            android.get("accessibility_enabled") if android else None,
        ),
        "battery_whitelist": (
            android.get("battery_whitelisted")
            if android and isinstance(android.get("battery_whitelisted"), bool)
            else None
        ),
        "adb_authorized": adb_authorized,
    }


def parse_dependencies(
    pipup: dict[str, Any] | None,
    android: dict[str, Any] | None,
    permissions: dict[str, bool | None],
) -> list[dict[str, str]]:
    """Derive dependency checklist from probed pipup/android state and permissions."""
    items: list[dict[str, str]] = []

    if pipup is not None:
        ver = pipup.get("version") or (android.get("pipup_version") if android else None)
        detail = f"v{ver}" if ver else "reachable"
        items.append({"key": "pipup", "label": "PiPup", "status": "ok", "detail": str(detail)})
    else:
        items.append(
            {
                "key": "pipup",
                "label": "PiPup",
                "status": "missing",
                "detail": "unreachable",
            }
        )

    overlay = permissions.get("overlay")
    items.append(
        {
            "key": "overlay",
            "label": "Draw over other apps",
            "status": "ok" if overlay is True else ("missing" if overlay is False else "unknown"),
            "detail": "allowed" if overlay is True else ("denied" if overlay is False else "unknown"),
        }
    )

    notifications = permissions.get("notifications")
    items.append(
        {
            "key": "notifications",
            "label": "Notifications",
            "status": "ok"
            if notifications is True
            else ("missing" if notifications is False else "unknown"),
            "detail": "granted"
            if notifications is True
            else ("denied" if notifications is False else "unknown"),
        }
    )

    accessibility = permissions.get("accessibility")
    items.append(
        {
            "key": "accessibility",
            "label": "Accessibility keep-alive",
            "status": "ok"
            if accessibility is True
            else ("warn" if accessibility is False else "unknown"),
            "detail": "enabled"
            if accessibility is True
            else ("disabled" if accessibility is False else "unknown"),
        }
    )

    battery_wl = permissions.get("battery_whitelist")
    items.append(
        {
            "key": "battery_whitelist",
            "label": "Battery optimization whitelist",
            "status": "ok" if battery_wl is True else ("warn" if battery_wl is False else "unknown"),
            "detail": "whitelisted"
            if battery_wl is True
            else ("not whitelisted" if battery_wl is False else "unknown"),
        }
    )

    adb_auth = permissions.get("adb_authorized")
    items.append(
        {
            "key": "adb",
            "label": "ADB authorized",
            "status": "ok" if adb_auth is True else ("warn" if adb_auth is False else "unknown"),
            "detail": "device"
            if adb_auth is True
            else ("unavailable" if adb_auth is False else "not configured"),
        }
    )

    return items


def _run_adb_probe(
    serial: str,
    adb_runner: AdbRunnerFn,
) -> tuple[dict[str, Any] | None, bool | None, str | None, str | None]:
    """Run strictly whitelisted read-only ADB commands within a bounded budget."""
    if not validate_adb_serial(serial):
        return None, False, "invalid adb serial", serial

    adb_bin = get_adb_bin()
    deadline = time.monotonic() + ADB_TOTAL_BUDGET_S

    def _run(args: list[str], cap_timeout: float = ADB_CMD_TIMEOUT_S) -> tuple[int, str, str]:
        remaining = deadline - time.monotonic()
        if remaining <= 0.05:
            return 124, "", "adb budget exceeded"
        timeout = min(cap_timeout, remaining)
        return _normalize_adb_result(adb_runner(args, timeout))

    try:
        rc, out, err = _run([adb_bin, "-s", serial, "get-state"], cap_timeout=ADB_CONNECT_TIMEOUT_S)
        state = out.strip()
        if (rc != 0 or state != "device") and ":" in serial:
            _run([adb_bin, "connect", serial], cap_timeout=ADB_CONNECT_TIMEOUT_S)
            rc, out, err = _run(
                [adb_bin, "-s", serial, "get-state"], cap_timeout=ADB_CONNECT_TIMEOUT_S
            )
            state = out.strip()

        if (rc != 0 or state != "device") and ":" in serial:
            discovered = _discover_adb_serial(serial, adb_bin, _run)
            if discovered:
                serial = discovered
                rc, out, err = 0, "device", ""
                state = "device"

        if rc != 0 or state != "device":
            msg = _truncate_err(err or state or "adb device unavailable")
            return None, False, msg, serial

        props: dict[str, str] = {}
        rc_p, out_p, _ = _run([adb_bin, "-s", serial, "shell", "getprop"])
        if rc_p == 0 and out_p:
            props = parse_getprop(out_p)

        width: int | None = None
        height: int | None = None
        rc_s, out_s, _ = _run([adb_bin, "-s", serial, "shell", "wm", "size"])
        if rc_s == 0 and out_s:
            width, height = parse_wm_size(out_s)

        density: int | None = None
        override_density: int | None = None
        rc_d, out_d, _ = _run([adb_bin, "-s", serial, "shell", "wm", "density"])
        if rc_d == 0 and out_d:
            density, override_density = parse_wm_density(out_d)

        wakefulness: str | None = None
        rc_pw, out_pw, _ = _run([adb_bin, "-s", serial, "shell", "dumpsys", "power"])
        if rc_pw == 0 and out_pw:
            m_wake = _WAKEFULNESS_RE.search(out_pw)
            if m_wake:
                wakefulness = m_wake.group(1)

        pipup_version: str | None = None
        notifications_granted: bool | None = None
        rc_pkg, out_pkg, _ = _run(
            [adb_bin, "-s", serial, "shell", "dumpsys", "package", PIPUP_PACKAGE]
        )
        if rc_pkg == 0 and out_pkg:
            m_ver = _VERSION_NAME_RE.search(out_pkg)
            if m_ver:
                pipup_version = m_ver.group(1)
            m_notif = _POST_NOTIF_GRANTED_RE.search(out_pkg)
            if m_notif:
                notifications_granted = m_notif.group(1).lower() == "true"

        overlay_allowed: bool | None = None
        rc_ov, out_ov, _ = _run(
            [
                adb_bin,
                "-s",
                serial,
                "shell",
                "cmd",
                "appops",
                "get",
                PIPUP_PACKAGE,
                "SYSTEM_ALERT_WINDOW",
            ]
        )
        if rc_ov == 0 and out_ov:
            overlay_allowed = _parse_overlay_appops(out_ov)

        accessibility_enabled: bool | None = None
        rc_acc, out_acc, _ = _run(
            [
                adb_bin,
                "-s",
                serial,
                "shell",
                "settings",
                "get",
                "secure",
                "enabled_accessibility_services",
            ]
        )
        if rc_acc == 0:
            accessibility_enabled = _parse_accessibility(out_acc)

        battery_whitelisted: bool | None = None
        rc_bat, out_bat, _ = _run(
            [adb_bin, "-s", serial, "shell", "dumpsys", "deviceidle", "whitelist"]
        )
        if rc_bat == 0 and out_bat:
            battery_whitelisted = _parse_battery_whitelist(out_bat)

        ip_primary: str | None = None
        rc_ip, out_ip, _ = _run([adb_bin, "-s", serial, "shell", "ip", "-4", "addr"])
        if rc_ip == 0 and out_ip:
            ip_primary = _parse_primary_ipv4(out_ip)

        sdk_raw = props.get("ro.build.version.sdk")
        sdk: int | None = int(sdk_raw) if sdk_raw and sdk_raw.isdigit() else None

        android = {
            "model": props.get("ro.product.model") or None,
            "brand": props.get("ro.product.brand") or None,
            "release": props.get("ro.build.version.release") or None,
            "sdk": sdk,
            "build_display": props.get("ro.build.display.id") or None,
            "hyperos": props.get("ro.mi.os.version.name") or None,
            "miui": props.get("ro.miui.ui.version.name") or None,
            "abi": props.get("ro.product.cpu.abi") or None,
            "serial": props.get("ro.serialno") or serial,
            "screen": {
                "width": width,
                "height": height,
                "density": density,
                "override_density": override_density,
            },
            "uptime_s": None,
            "wakefulness": wakefulness,
            "ip_primary": ip_primary,
            "pipup_version": pipup_version,
            "oom_score_adj": None,
            "overlay_allowed": overlay_allowed,
            "notifications_granted": notifications_granted,
            "accessibility_enabled": accessibility_enabled,
            "battery_whitelisted": battery_whitelisted,
        }
        return android, True, None, serial
    except Exception as exc:  # noqa: BLE001 — probe must never raise
        return None, False, _truncate_err(f"{type(exc).__name__}: {exc}"), serial


def probe_target(
    target: dict[str, Any],
    settings: Any,
    *,
    http_get: HttpGetFn | None = None,
    adb_runner: AdbRunnerFn | None = None,
) -> dict[str, Any]:
    """Probe a target's HTTP candidates and optional read-only ADB properties.

    Never raises; returns the exact Phase 7 probe response contract.
    """
    http_fn = http_get or _default_http_get
    adb_fn = adb_runner or _default_adb_runner

    raw_candidates = target.get("candidates")
    candidates_in = raw_candidates if isinstance(raw_candidates, list) else []
    candidate_timeout = float(target.get("timeout_s") or CANDIDATE_TIMEOUT_S)
    candidate_timeout = min(CANDIDATE_TIMEOUT_S, max(0.1, candidate_timeout))

    candidate_results: list[dict[str, Any]] = []
    selected_url: str | None = None
    selected_state: dict[str, Any] | None = None

    for cand in candidates_in:
        if not isinstance(cand, dict):
            continue
        url = str(cand.get("url") or "").rstrip("/")
        media_base = str(cand.get("media_base") or "")
        state_url = f"{url}/state"
        status_code: int | None = None
        data: dict[str, Any] | None = None
        err: str | None = None
        try:
            raw_res = http_fn(state_url, candidate_timeout)
            status_code, data, err = _normalize_http_result(raw_res)
        except Exception as exc:  # noqa: BLE001 — never raise on unreachable candidate
            err = _truncate_err(f"{type(exc).__name__}: {exc}")

        reachable = status_code == 200 and isinstance(data, dict)
        candidate_results.append(
            {
                "url": url,
                "media_base": media_base,
                "reachable": reachable,
                "status_code": status_code,
                "error": None if reachable else (err or "unreachable"),
            }
        )
        if reachable and selected_url is None:
            selected_url = url
            selected_state = data

    pipup = _extract_pipup_subset(selected_state) if isinstance(selected_state, dict) else None

    adb_serial = target.get("adb_serial")
    android: dict[str, Any] | None = None
    adb_authorized: bool | None = None
    adb_error: str | None = None
    adb_serial_used: str | None = None
    adb_discovered = False
    if isinstance(adb_serial, str) and adb_serial.strip():
        requested_serial = adb_serial.strip()
        android, adb_authorized, adb_error, adb_serial_used = _run_adb_probe(
            requested_serial, adb_fn
        )
        adb_discovered = bool(adb_serial_used and adb_serial_used != requested_serial)

    permissions = _build_permissions_summary(pipup, android, adb_authorized)
    dependencies = parse_dependencies(pipup, android, permissions)

    return {
        "probed_at": _now_site_str(settings),
        "target_id": target.get("id"),
        "name": target.get("name"),
        "kind": target.get("kind") or "pipup",
        "candidates": candidate_results,
        "selected_url": selected_url,
        "pipup": pipup,
        "android": android,
        "permissions": permissions,
        "dependencies": dependencies,
        "raw": {
            "adb_error": adb_error,
            "adb_serial_used": adb_serial_used,
            "adb_discovered": adb_discovered,
        },
    }
