"""Tests for /api/tv/state, /api/snapshot.jpg, and /api/settings/current."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.routers import tv as tv_router
from app.upstream import UpstreamError
from tests.conftest import MINIMAL_JPEG


def test_tv_and_settings_require_auth(client: TestClient) -> None:
    assert client.get("/api/tv/state").status_code == 401
    assert client.get("/api/snapshot.jpg").status_code == 401
    assert client.get("/api/settings/current").status_code == 401


def test_tv_state_reachable(
    auth_client: TestClient,
    fixture_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tv_fixture = fixture_env["tv_state"]

    def fake_fetch(pipup_url: str, timeout: float = 2.0) -> dict[str, Any]:
        assert timeout == 2.0
        return {
            "reachable": True,
            "screenOn": tv_fixture["screenOn"],
            "dreaming": tv_fixture["dreaming"],
            "visible": tv_fixture["visible"],
            "popupsShown": tv_fixture["popupsShown"],
            "device": tv_fixture["device"],
            "last_popup": tv_fixture["lastPopup"],
            "error": None,
        }

    monkeypatch.setattr(tv_router, "fetch_pipup_state", fake_fetch)

    resp = auth_client.get("/api/tv/state")
    assert resp.status_code == 200
    body = resp.json()
    assert body["reachable"] is True
    assert body["screenOn"] is True
    assert body["dreaming"] is True
    assert body["visible"] is False
    assert body["popupsShown"] == 129
    assert body["device"]["manufacturer"] == "Android TV"
    assert body["last_popup"]["firstFrameMs"] == 900
    assert body["error"] is None


def test_tv_state_unreachable_degrades_gracefully(
    auth_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_unreachable(pipup_url: str, timeout: float = 2.0) -> dict[str, Any]:
        return {
            "reachable": False,
            "screenOn": None,
            "dreaming": None,
            "visible": None,
            "popupsShown": None,
            "device": None,
            "last_popup": None,
            "error": "timed out",
        }

    monkeypatch.setattr(tv_router, "fetch_pipup_state", fake_unreachable)

    resp = auth_client.get("/api/tv/state")
    assert resp.status_code == 200
    body = resp.json()
    assert body["reachable"] is False
    assert body["error"] == "timed out"


def test_snapshot_jpg_success(
    auth_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_snapshot(snapshot_url: str, timeout: float = 3.0) -> tuple[bytes, str]:
        assert timeout == 3.0
        return MINIMAL_JPEG, "image/jpeg"

    monkeypatch.setattr(tv_router, "fetch_snapshot_bytes", fake_snapshot)

    resp = auth_client.get("/api/snapshot.jpg")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("image/jpeg")
    assert resp.headers["cache-control"] == "no-store"
    assert resp.content == MINIMAL_JPEG


def test_snapshot_jpg_upstream_error_returns_502(
    auth_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_error(snapshot_url: str, timeout: float = 3.0) -> tuple[bytes, str]:
        raise UpstreamError("connection refused")

    monkeypatch.setattr(tv_router, "fetch_snapshot_bytes", fake_error)

    resp = auth_client.get("/api/snapshot.jpg")
    assert resp.status_code == 502
    assert "connection refused" in resp.json()["detail"]


def test_settings_current_read_only_snapshot(auth_client: TestClient) -> None:
    resp = auth_client.get("/api/settings/current")
    assert resp.status_code == 200
    body = resp.json()
    assert body["read_only"] is True
    assert body["phase"] == 1
    assert "note" in body
    assert body["face_recognition"]["KNOWN_SIM"] == 0.50
    assert body["presence_and_visits"]["CCTV_CAPTURE_MODE"] == "presence"
    assert body["tv_popup"]["POPUP_W"] == 320
    assert body["camera_encoder"]["main_101"]["bitrate_limit_kbps"] == 4096
    assert body["ports_and_services"]["ports"]["dashboard"] == 8787
