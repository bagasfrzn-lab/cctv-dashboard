"""Tests for Phase 3C T33: stranger_cluster explanation on GET /api/events/{id}."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import load_settings
from app.main import create_app


def _insert_event(
    db_path: Path,
    event_id: int,
    *,
    face_found: int = 1,
    match_person_id: int | None = None,
    match_name: str | None = None,
    match_category: str | None = None,
    suggest_person_id: int | None = None,
    suggest_name: str | None = None,
    enroll_status: str | None = None,
    enrolled_person_id: int | None = None,
    stranger_id: int | None = None,
    stranger_hits: int | None = None,
    quality: str | dict[str, Any] | None = None,
) -> None:
    quality_val = json.dumps(quality) if isinstance(quality, dict) else quality
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO events ("
            "  id, detected_at, visit_id, attempt, face_found, "
            "  match_person_id, match_name, match_category, "
            "  suggest_person_id, suggest_name, "
            "  enroll_status, enrolled_person_id, "
            "  stranger_id, stranger_hits, quality, tg_status"
            ") VALUES (?, '2026-12-31 18:00:00', ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'sent')",
            (
                event_id,
                event_id,
                face_found,
                match_person_id,
                match_name,
                match_category,
                suggest_person_id,
                suggest_name,
                enroll_status,
                enrolled_person_id,
                stranger_id,
                stranger_hits,
                quality_val,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _insert_stranger(
    db_path: Path,
    stranger_id: int,
    *,
    hits: int = 3,
    person_id: int | None = None,
    event_id: int | None = None,
) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO strangers ("
            "  id, embedding, hits, first_seen, last_seen, person_id, event_id"
            ") VALUES (?, X'01020304', ?, '2026-12-31 17:00:00', '2026-12-31 18:00:00', ?, ?)",
            (stranger_id, hits, person_id, event_id),
        )
        conn.commit()
    finally:
        conn.close()


def _assert_no_embedding_key(payload: Any) -> None:
    if isinstance(payload, dict):
        assert "embedding" not in payload
        for value in payload.values():
            _assert_no_embedding_key(value)
    elif isinstance(payload, list):
        for item in payload:
            _assert_no_embedding_key(item)


def test_stranger_cluster_settings_defaults_clamp_and_invalid_fallback() -> None:
    defaults = load_settings({})
    assert defaults.stranger_min_px == 60.0
    assert defaults.stranger_min_frontal == 0.50
    assert defaults.stranger_min_sharp == 0.50
    assert defaults.stranger_min_conf == 0.65

    custom = load_settings(
        {
            "CCTV_DASH_STRANGER_MIN_PX": "40.5",
            "CCTV_DASH_STRANGER_MIN_FRONTAL": "0.6",
            "CCTV_DASH_STRANGER_MIN_SHARP": "0.55",
            "CCTV_DASH_STRANGER_MIN_CONF": "0.7",
        }
    )
    assert custom.stranger_min_px == pytest.approx(40.5)
    assert custom.stranger_min_frontal == pytest.approx(0.6)
    assert custom.stranger_min_sharp == pytest.approx(0.55)
    assert custom.stranger_min_conf == pytest.approx(0.7)

    clamped_low = load_settings(
        {
            "CCTV_DASH_STRANGER_MIN_PX": "-5",
            "CCTV_DASH_STRANGER_MIN_FRONTAL": "-0.5",
            "CCTV_DASH_STRANGER_MIN_SHARP": "-1",
            "CCTV_DASH_STRANGER_MIN_CONF": "-0.2",
        }
    )
    assert clamped_low.stranger_min_px == 1.0
    assert clamped_low.stranger_min_frontal == 0.0
    assert clamped_low.stranger_min_sharp == 0.0
    assert clamped_low.stranger_min_conf == 0.0

    clamped_high = load_settings(
        {
            "CCTV_DASH_STRANGER_MIN_PX": "5000",
            "CCTV_DASH_STRANGER_MIN_FRONTAL": "1.5",
            "CCTV_DASH_STRANGER_MIN_SHARP": "2.0",
            "CCTV_DASH_STRANGER_MIN_CONF": "9.9",
        }
    )
    assert clamped_high.stranger_min_px == 1000.0
    assert clamped_high.stranger_min_frontal == 1.0
    assert clamped_high.stranger_min_sharp == 1.0
    assert clamped_high.stranger_min_conf == 1.0

    for bad in ("abc", "NaN", "inf", "-inf", ""):
        fallback = load_settings(
            {
                "CCTV_DASH_STRANGER_MIN_PX": bad,
                "CCTV_DASH_STRANGER_MIN_FRONTAL": bad,
                "CCTV_DASH_STRANGER_MIN_SHARP": bad,
                "CCTV_DASH_STRANGER_MIN_CONF": bad,
            }
        )
        assert fallback.stranger_min_px == 60.0
        assert fallback.stranger_min_frontal == 0.50
        assert fallback.stranger_min_sharp == 0.50
        assert fallback.stranger_min_conf == 0.65


def test_stranger_cluster_linked_unnamed_and_named(
    auth_client: TestClient, fixture_env: dict[str, Any]
) -> None:
    db_path: Path = fixture_env["db_path"]
    _insert_stranger(db_path, 7, hits=4, person_id=None, event_id=301)
    _insert_event(db_path, 301, stranger_id=7, stranger_hits=4)

    _insert_stranger(db_path, 12, hits=9, person_id=1, event_id=302)
    _insert_event(db_path, 302, stranger_id=12, stranger_hits=9)

    r_unnamed = auth_client.get("/api/events/301")
    assert r_unnamed.status_code == 200
    d_unnamed = r_unnamed.json()
    _assert_no_embedding_key(d_unnamed)
    assert d_unnamed["stranger_id"] == 7
    assert d_unnamed["stranger_hits"] == 4
    assert d_unnamed["stranger_cluster"] == {
        "linked": True,
        "id": 7,
        "label": "tamu-07",
        "hits": 4,
        "named": False,
        "reason": "clustered",
        "detail": None,
        "thresholds": {
            "px_h_min": 60.0,
            "frontal_min": 0.5,
            "sharp_min": 0.5,
            "conf_min": 0.65,
        },
    }

    r_named = auth_client.get("/api/events/302")
    assert r_named.status_code == 200
    sc_named = r_named.json()["stranger_cluster"]
    assert sc_named["linked"] is True
    assert sc_named["id"] == 12
    assert sc_named["label"] == "tamu-12"
    assert sc_named["hits"] == 9
    assert sc_named["named"] is True
    assert sc_named["reason"] == "clustered"
    assert sc_named["detail"] is None


def test_stranger_cluster_event_241_too_small_and_low_quality(
    auth_client: TestClient, fixture_env: dict[str, Any]
) -> None:
    db_path: Path = fixture_env["db_path"]
    # Event #241-like: px_h below 60, all other gates pass.
    _insert_event(
        db_path,
        241,
        quality={"px_h": 50.9, "frontal": 0.80, "sharp": 0.85, "conf": 0.82},
    )
    # px_h passes, other three gates fail.
    _insert_event(
        db_path,
        242,
        quality={"px_h": 72.0, "frontal": 0.40, "sharp": 0.45, "conf": 0.60},
    )
    # Malformed and missing quality JSON.
    _insert_event(db_path, 243, quality="{bad-json")
    _insert_event(db_path, 244, quality=None)
    # Non-dict JSON.
    _insert_event(db_path, 245, quality="[1, 2, 3]")
    # All gates pass, stranger_id still NULL.
    _insert_event(
        db_path,
        246,
        quality={"px_h": 78.0, "frontal": 0.80, "sharp": 0.85, "conf": 0.82},
    )

    sc_241 = auth_client.get("/api/events/241").json()["stranger_cluster"]
    assert sc_241["linked"] is False
    assert sc_241["reason"] == "too_small"
    assert sc_241["detail"] == "px_h 50.9 < 60.0"

    sc_242 = auth_client.get("/api/events/242").json()["stranger_cluster"]
    assert sc_242["linked"] is False
    assert sc_242["reason"] == "low_quality"
    assert "frontal 0.40 < 0.50" in sc_242["detail"]
    assert "sharp 0.45 < 0.50" in sc_242["detail"]
    assert "conf 0.60 < 0.65" in sc_242["detail"]

    for eid in (243, 244, 245):
        sc = auth_client.get(f"/api/events/{eid}").json()["stranger_cluster"]
        assert sc["linked"] is False
        assert sc["reason"] == "low_quality"
        assert sc["detail"] == "quality unavailable"

    sc_246 = auth_client.get("/api/events/246").json()["stranger_cluster"]
    assert sc_246["linked"] is False
    assert sc_246["reason"] == "not_clustered"
    assert sc_246["detail"] is None


def test_stranger_cluster_precedence_known_suggest_no_face(
    auth_client: TestClient, fixture_env: dict[str, Any]
) -> None:
    db_path: Path = fixture_env["db_path"]
    # Match person id/name takes precedence even with small quality.
    _insert_event(
        db_path,
        401,
        match_person_id=1,
        match_name="Alice",
        match_category="keluarga",
        quality={"px_h": 30.0},
    )
    # Enrolled status without match_name still counts as known.
    _insert_event(
        db_path,
        402,
        enroll_status="enrolled",
        enrolled_person_id=1,
        quality={"px_h": 30.0},
    )
    # Suggestion event with name.
    _insert_event(
        db_path,
        403,
        suggest_person_id=1,
        suggest_name="Alice",
        quality={"px_h": 30.0},
    )
    # Suggestion event with id only.
    _insert_event(
        db_path,
        404,
        suggest_person_id=1,
        suggest_name=None,
        quality={"px_h": 30.0},
    )
    # No face found.
    _insert_event(db_path, 405, face_found=0, quality=None)

    assert auth_client.get("/api/events/401").json()["stranger_cluster"]["reason"] == "known"
    assert auth_client.get("/api/events/402").json()["stranger_cluster"]["reason"] == "known"

    sc_403 = auth_client.get("/api/events/403").json()["stranger_cluster"]
    assert sc_403["reason"] == "suggest"
    assert sc_403["detail"] == "Alice"

    sc_404 = auth_client.get("/api/events/404").json()["stranger_cluster"]
    assert sc_404["reason"] == "suggest"
    assert sc_404["detail"] is None

    sc_405 = auth_client.get("/api/events/405").json()["stranger_cluster"]
    assert sc_405["reason"] == "no_face"
    assert sc_405["detail"] is None


def test_stranger_cluster_env_override_and_list_unchanged(
    fixture_env: dict[str, Any],
) -> None:
    db_path: Path = fixture_env["db_path"]
    _insert_event(
        db_path,
        241,
        quality={"px_h": 50.9, "frontal": 0.80, "sharp": 0.85, "conf": 0.82},
    )

    override_env = dict(fixture_env["env"])
    override_env["CCTV_DASH_STRANGER_MIN_PX"] = "40"
    app = create_app(load_settings(override_env))
    with TestClient(app) as client:
        # Unauthenticated request remains 401.
        assert client.get("/api/events/241").status_code == 401

        login = client.post("/api/login", json={"password": fixture_env["password"]})
        assert login.status_code == 204

        detail = client.get("/api/events/241").json()
        sc = detail["stranger_cluster"]
        assert sc["reason"] == "not_clustered"
        assert sc["detail"] is None
        assert sc["thresholds"]["px_h_min"] == 40.0

        # Existing detail keys remain intact.
        for key in (
            "id",
            "stranger_id",
            "stranger_hits",
            "actions",
            "handled_by",
            "handled_action",
            "handled_at",
            "writes_enabled",
        ):
            assert key in detail

        # GET /api/events list items stay unchanged (no stranger_cluster key).
        listing = client.get(
            "/api/events",
            params={"from": "2026-12-31 00:00:00", "to": "2026-12-31 23:59:59"},
        )
        assert listing.status_code == 200
        for item in listing.json()["items"]:
            assert "stranger_cluster" not in item
