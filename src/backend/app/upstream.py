"""Read-only upstream helpers for PiPup, camera snapshots, and systemd user units."""

from __future__ import annotations

import subprocess
from collections.abc import AsyncIterator
from typing import Any, Sequence

import httpx

SYSTEMD_UNITS: tuple[str, ...] = (
    "cctv-bot.service",
    "cctv-motion.service",
    "cctv-go2rtc.service",
    "cctv-bitrate-guard.timer",
    "cctv-bot-backup.timer",
)

_ALLOWED_UNITS = frozenset(SYSTEMD_UNITS)


class UpstreamError(Exception):
    """Raised when an upstream LAN fetch fails."""


def fetch_pipup_state(pipup_url: str, timeout: float = 2.0) -> dict[str, Any]:
    """Fetch and normalize PiPup GET /state without raising on failure."""
    url = f"{pipup_url.rstrip('/')}/state"
    try:
        resp = httpx.get(url, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict):
            raise ValueError("unexpected PiPup state payload")
        last_popup = data.get("lastPopup")
        if last_popup is None and "last_popup" in data:
            last_popup = data.get("last_popup")
        return {
            "reachable": True,
            "screenOn": data.get("screenOn"),
            "dreaming": data.get("dreaming"),
            "visible": data.get("visible"),
            "popupsShown": data.get("popupsShown"),
            "device": data.get("device"),
            "last_popup": last_popup,
            "error": None,
        }
    except Exception as exc:  # noqa: BLE001 — degrade gracefully on any upstream issue
        return {
            "reachable": False,
            "screenOn": None,
            "dreaming": None,
            "visible": None,
            "popupsShown": None,
            "device": None,
            "last_popup": None,
            "error": str(exc),
        }


def fetch_snapshot_bytes(
    snapshot_url: str,
    timeout: float = 3.0,
) -> tuple[bytes, str]:
    """Fetch camera snapshot bytes and content type, raising UpstreamError on failure."""
    try:
        resp = httpx.get(snapshot_url, timeout=timeout)
        resp.raise_for_status()
        content_type = resp.headers.get("content-type", "image/jpeg")
        return resp.content, content_type
    except (httpx.HTTPError, ValueError) as exc:
        raise UpstreamError(str(exc)) from exc


DEFAULT_MJPEG_MEDIA_TYPE = "multipart/x-mixed-replace; boundary=frame"


async def open_mjpeg_stream(
    motion_url: str,
    connect_timeout: float = 3.0,
    read_timeout: float = 15.0,
) -> tuple[str, AsyncIterator[bytes]]:
    """Open an async MJPEG stream to {motion_url}/mjpeg.

    Establishes the upstream connection and verifies HTTP status before
    returning so callers can respond with 502 on failure. The returned
    async generator closes both response and client on exit/cancellation.
    """
    url = f"{motion_url.rstrip('/')}/mjpeg"
    timeout = httpx.Timeout(
        connect=connect_timeout,
        read=read_timeout,
        write=connect_timeout,
        pool=connect_timeout,
    )
    client = httpx.AsyncClient(timeout=timeout)
    resp: httpx.Response | None = None
    try:
        req = client.build_request("GET", url)
        resp = await client.send(req, stream=True)
        resp.raise_for_status()
    except (httpx.HTTPError, OSError, ValueError) as exc:
        if resp is not None:
            await resp.aclose()
        await client.aclose()
        raise UpstreamError(str(exc)) from exc

    raw_ct = resp.headers.get("content-type", "")
    if "multipart/x-mixed-replace" in raw_ct.lower() and "boundary=" in raw_ct.lower():
        media_type = raw_ct
    else:
        media_type = DEFAULT_MJPEG_MEDIA_TYPE

    async def _iter_chunks() -> AsyncIterator[bytes]:
        try:
            async for chunk in resp.aiter_bytes():
                if chunk:
                    yield chunk
        except (httpx.HTTPError, OSError):
            return
        finally:
            try:
                await resp.aclose()
            finally:
                await client.aclose()

    return media_type, _iter_chunks()


async def ping_motion_live(
    motion_url: str,
    ttl: int = 15,
    timeout: float = 1.0,
) -> bool:
    """Send a non-blocking read-only live-mode ping to {motion_url}/live?ttl={ttl}."""
    safe_ttl = max(1, min(120, int(ttl)))
    url = f"{motion_url.rstrip('/')}/live"
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(url, params={"ttl": safe_ttl})
            return 200 <= resp.status_code < 300
    except Exception:  # noqa: BLE001 — degrade silently on any ping error
        return False


def query_systemd_units(
    units: Sequence[str] | None = None,
    timeout: float = 2.0,
) -> list[dict[str, Any]]:
    """Query whitelisted systemd user units read-only with shell=False."""
    requested = list(SYSTEMD_UNITS) if units is None else list(units)
    results: list[dict[str, Any]] = []

    for unit in requested:
        if unit not in _ALLOWED_UNITS:
            continue
        try:
            proc = subprocess.run(
                [
                    "systemctl",
                    "--user",
                    "show",
                    unit,
                    "-p",
                    "ActiveState",
                    "-p",
                    "SubState",
                ],
                shell=False,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            if proc.returncode != 0:
                results.append({"name": unit, "active": False, "sub": "unavailable"})
                continue
            props: dict[str, str] = {}
            for line in proc.stdout.splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    props[k.strip()] = v.strip()
            active_state = props.get("ActiveState", "")
            sub_state = props.get("SubState", "") or "unknown"
            results.append(
                {
                    "name": unit,
                    "active": active_state == "active",
                    "sub": sub_state,
                }
            )
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
            results.append({"name": unit, "active": False, "sub": "unavailable"})

    return results
