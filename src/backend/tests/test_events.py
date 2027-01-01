"""Tests for read-only DB helpers and /api/events endpoints."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.db import open_ro_db, parse_face_score, parse_quality_json, safe_image_path


def _assert_no_embedding_key(payload: Any) -> None:
    if isinstance(payload, dict):
        assert "embedding" not in payload
        for value in payload.values():
            _assert_no_embedding_key(value)
    elif isinstance(payload, list):
        for item in payload:
            _assert_no_embedding_key(item)


def test_events_require_auth(client: TestClient) -> None:
    for path in (
        "/api/events",
        "/api/events/1",
        "/api/events/1/photo",
        "/api/events/1/capture",
    ):
        resp = client.get(path)
        assert resp.status_code == 401
        assert resp.json() == {"detail": "not authenticated"}


def test_db_connection_is_read_only(fixture_env: dict[str, Any]) -> None:
    db_path: Path = fixture_env["db_path"]
    with open_ro_db(db_path) as conn:
        row = conn.execute("SELECT COUNT(*) AS cnt FROM events").fetchone()
        assert row["cnt"] == 4
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM events WHERE id = 1")
        with pytest.raises(sqlite3.OperationalError):
            conn.execute(
                "INSERT INTO meta(key, value) VALUES ('should_fail', '1')"
            )


def test_quality_and_score_parsers() -> None:
    parsed = parse_quality_json(
        '{"score": 0.91, "px_h": 80.0, "frontal": 0.9, "sharp": 1.0, '
        '"conf": 0.82, "usable": true, "extra": "ignored"}'
    )
    assert parsed == {
        "score": 0.91,
        "px_h": 80.0,
        "frontal": 0.9,
        "sharp": 1.0,
        "conf": 0.82,
    }
    assert parse_quality_json(None) is None
    assert parse_quality_json("") is None
    assert parse_quality_json("{not-json") is None
    assert parse_quality_json("[1,2,3]") is None

    assert parse_face_score(0.9134) == pytest.approx(0.9134)
    assert parse_face_score("0.75") == pytest.approx(0.75)
    assert parse_face_score('{"score": 0.8000}') == pytest.approx(0.8)
    assert parse_face_score(None) is None
    assert parse_face_score(True) is None
    assert parse_face_score("invalid") is None
    assert parse_face_score('{"score": "bad"}') is None


def test_events_list_default_and_date_range(auth_client: TestClient) -> None:
    resp = auth_client.get(
        "/api/events",
        params={"from": "2026-12-31 00:00:00", "to": "2026-12-31 23:59:59"},
    )
    assert resp.status_code == 200
    data = resp.json()
    _assert_no_embedding_key(data)
    assert data["total"] == 4
    assert data["limit"] == 50
    assert data["offset"] == 0
    assert [item["id"] for item in data["items"]] == [4, 3, 2, 1]

    expected_keys = {
        "id",
        "detected_at",
        "visit_id",
        "face_found",
        "match",
        "suggest",
        "confirm_status",
        "enroll_status",
        "tg_status",
        "tg_reason",
        "stranger_id",
        "stranger_hits",
        "quality",
        "has_photo",
        "has_capture",
    }
    for item in data["items"]:
        assert set(item.keys()) == expected_keys
        assert isinstance(item["face_found"], bool)

    ev1 = next(item for item in data["items"] if item["id"] == 1)
    assert ev1["match"] == {"name": "Alice", "category": "keluarga", "sim": 0.61}
    assert ev1["suggest"] is None
    assert ev1["has_photo"] is True
    assert ev1["has_capture"] is True

    ev4 = next(item for item in data["items"] if item["id"] == 4)
    assert ev4["match"] is None
    assert ev4["suggest"] is None
    assert ev4["has_photo"] is False
    assert ev4["has_capture"] is False

    # Narrow time window inclusive bounds.
    narrow = auth_client.get(
        "/api/events",
        params={"from": "2026-12-31 09:05:00", "to": "2026-12-31 12:05:00"},
    )
    assert narrow.status_code == 200
    assert [item["id"] for item in narrow.json()["items"]] == [3, 2]

    # Default window (no from/to) executes cleanly without error.
    default_resp = auth_client.get("/api/events")
    assert default_resp.status_code == 200
    assert "items" in default_resp.json()


def test_events_status_filters(
    auth_client: TestClient, fixture_env: dict[str, Any]
) -> None:
    date_params = {"from": "2026-12-31 00:00:00", "to": "2026-12-31 23:59:59"}

    assert [
        i["id"]
        for i in auth_client.get(
            "/api/events", params={**date_params, "status": "all"}
        ).json()["items"]
    ] == [4, 3, 2, 1]
    assert [
        i["id"]
        for i in auth_client.get(
            "/api/events", params={**date_params, "status": "known"}
        ).json()["items"]
    ] == [1]
    assert [
        i["id"]
        for i in auth_client.get(
            "/api/events", params={**date_params, "status": "unknown"}
        ).json()["items"]
    ] == [4, 2]
    assert [
        i["id"]
        for i in auth_client.get(
            "/api/events", params={**date_params, "status": "suggest"}
        ).json()["items"]
    ] == [3]
    assert [
        i["id"]
        for i in auth_client.get(
            "/api/events", params={**date_params, "status": "suppressed"}
        ).json()["items"]
    ] == [4, 3]
    assert (
        auth_client.get(
            "/api/events", params={**date_params, "status": "confirmed"}
        ).json()["items"]
        == []
    )

    # Mark event 1 as confirmed directly in test fixture DB and re-check.
    conn = sqlite3.connect(fixture_env["db_path"])
    try:
        conn.execute("UPDATE events SET confirm_status = 'confirmed' WHERE id = 1")
        conn.commit()
    finally:
        conn.close()

    assert [
        i["id"]
        for i in auth_client.get(
            "/api/events", params={**date_params, "status": "confirmed"}
        ).json()["items"]
    ] == [1]

    invalid = auth_client.get("/api/events", params={"status": "bogus"})
    assert invalid.status_code == 400


def test_events_search_q(auth_client: TestClient) -> None:
    date_params = {"from": "2026-12-31 00:00:00", "to": "2026-12-31 23:59:59"}

    by_name = auth_client.get(
        "/api/events", params={**date_params, "q": "aLiC"}
    ).json()
    assert [item["id"] for item in by_name["items"]] == [3, 1]

    by_tamu = auth_client.get(
        "/api/events", params={**date_params, "q": "TAMU-01"}
    ).json()
    assert [item["id"] for item in by_tamu["items"]] == [4, 3, 2]

    by_num = auth_client.get(
        "/api/events", params={**date_params, "q": "1"}
    ).json()
    assert [item["id"] for item in by_num["items"]] == [4, 3, 2]


def test_events_pagination_and_limit_clamp(auth_client: TestClient) -> None:
    date_params = {"from": "2026-12-31 00:00:00", "to": "2026-12-31 23:59:59"}

    page = auth_client.get(
        "/api/events", params={**date_params, "limit": 2, "offset": 1}
    ).json()
    assert page["total"] == 4
    assert page["limit"] == 2
    assert page["offset"] == 1
    assert [item["id"] for item in page["items"]] == [3, 2]

    clamped_high = auth_client.get(
        "/api/events", params={**date_params, "limit": 500}
    ).json()
    assert clamped_high["limit"] == 200

    clamped_low = auth_client.get(
        "/api/events", params={**date_params, "limit": 0, "offset": -5}
    ).json()
    assert clamped_low["limit"] == 1
    assert clamped_low["offset"] == 0
    assert len(clamped_low["items"]) == 1


def test_event_detail_and_images(auth_client: TestClient) -> None:
    resp = auth_client.get("/api/events/1")
    assert resp.status_code == 200
    detail = resp.json()
    _assert_no_embedding_key(detail)
    assert detail["id"] == 1
    assert detail["attempt"] == 1
    assert detail["tg_message_id"] == 101
    assert detail["tg_sent_at"] == "2026-12-31 09:00:05"
    assert detail["captured_at"] == "2026-12-31 09:00:02"
    assert detail["photo_url"] == "/api/events/1/photo"
    assert detail["capture_url"] == "/api/events/1/capture"

    photo_resp = auth_client.get("/api/events/1/photo")
    assert photo_resp.status_code == 200
    assert photo_resp.headers["content-type"].startswith("image/jpeg")
    assert photo_resp.content.startswith(b"\xff\xd8")

    cap_resp = auth_client.get("/api/events/1/capture")
    assert cap_resp.status_code == 200
    assert cap_resp.headers["content-type"].startswith("image/jpeg")
    assert cap_resp.content.startswith(b"\xff\xd8")

    # Event 4 has no photo/capture paths.
    ev4 = auth_client.get("/api/events/4").json()
    assert ev4["photo_url"] is None
    assert ev4["capture_url"] is None
    assert auth_client.get("/api/events/4/photo").status_code == 404
    assert auth_client.get("/api/events/4/capture").status_code == 404

    # Missing event.
    assert auth_client.get("/api/events/999").status_code == 404
    assert auth_client.get("/api/events/999/photo").status_code == 404
    assert auth_client.get("/api/events/999/capture").status_code == 404


def test_path_traversal_blocked(
    auth_client: TestClient, fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    captures_dir: Path = fixture_env["captures_dir"]
    outside_file = tmp_path / "secret.jpg"
    outside_file.write_bytes(b"\xff\xd8\xff\xd9")

    # Symlink inside captures pointing outside captures_dir.
    escaping_link = captures_dir / "escape.jpg"
    escaping_link.symlink_to(outside_file)

    assert safe_image_path(str(outside_file), captures_dir) is None
    assert safe_image_path(str(captures_dir / ".." / "secret.jpg"), captures_dir) is None
    assert safe_image_path("../secret.jpg", captures_dir) is None
    assert safe_image_path(str(escaping_link), captures_dir) is None
    assert safe_image_path(str(captures_dir), captures_dir) is None

    # Inject crafted DB rows attempting traversal and symlink escape.
    conn = sqlite3.connect(fixture_env["db_path"])
    try:
        conn.execute(
            "UPDATE events SET photo_path = ?, capture_path = ? WHERE id = 2",
            (str(outside_file), str(captures_dir / ".." / "secret.jpg")),
        )
        conn.execute(
            "UPDATE events SET photo_path = ? WHERE id = 3",
            (str(escaping_link),),
        )
        conn.commit()
    finally:
        conn.close()

    assert auth_client.get("/api/events/2/photo").status_code == 404
    assert auth_client.get("/api/events/2/capture").status_code == 404
    assert auth_client.get("/api/events/3/photo").status_code == 404

    ev2 = auth_client.get("/api/events/2").json()
    assert ev2["has_photo"] is False
    assert ev2["has_capture"] is False
    assert ev2["photo_url"] is None
    assert ev2["capture_url"] is None


def test_events_fallback_to_enrolled_person_when_match_name_null(
    auth_client: TestClient, fixture_env: dict[str, Any]
) -> None:
    """Bug Wina defense: enrolled_person_id resolves name/category when match_name is NULL."""
    conn = sqlite3.connect(fixture_env["db_path"])
    try:
        conn.execute(
            "INSERT INTO persons (id, name, category, created_at, updated_at) "
            "VALUES (99, 'WinaFallback', 'keluarga', '2026-12-31 10:00:00', '2026-12-31 10:00:00')"
        )
        conn.execute(
            "INSERT INTO events ("
            "  id, detected_at, visit_id, attempt, face_found, "
            "  match_person_id, match_name, match_category, match_sim, "
            "  suggest_person_id, suggest_name, suggest_sim, "
            "  confirm_status, enroll_status, enrolled_person_id, tg_status"
            ") VALUES ("
            "  50, '2026-12-31 15:00:00', 50, 1, 1, "
            "  NULL, NULL, NULL, NULL, "
            "  99, 'WinaFallback', 0.55, "
            "  'confirmed', 'enrolled', 99, 'sent'"
            ")"
        )
        conn.commit()
    finally:
        conn.close()

    date_params = {"from": "2026-12-31 00:00:00", "to": "2026-12-31 23:59:59"}

    # status=known MUST include event 50 with resolved name and category
    known_items = auth_client.get(
        "/api/events", params={**date_params, "status": "known"}
    ).json()["items"]
    ev50 = next((i for i in known_items if i["id"] == 50), None)
    assert ev50 is not None
    assert ev50["match"] == {"name": "WinaFallback", "category": "keluarga", "sim": None}

    # status=unknown and status=suggest MUST NOT include event 50
    unknown_ids = [
        i["id"]
        for i in auth_client.get(
            "/api/events", params={**date_params, "status": "unknown"}
        ).json()["items"]
    ]
    assert 50 not in unknown_ids

    suggest_ids = [
        i["id"]
        for i in auth_client.get(
            "/api/events", params={**date_params, "status": "suggest"}
        ).json()["items"]
    ]
    assert 50 not in suggest_ids

    # category filter matches resolved category
    cat_ids = [
        i["id"]
        for i in auth_client.get(
            "/api/events", params={**date_params, "category": "keluarga"}
        ).json()["items"]
    ]
    assert 50 in cat_ids

    # q search matches resolved person name
    q_ids = [
        i["id"]
        for i in auth_client.get(
            "/api/events", params={**date_params, "q": "winafallback"}
        ).json()["items"]
    ]
    assert q_ids == [50]

    # GET /api/events/50 detail resolves match name & category
    detail = auth_client.get("/api/events/50")
    assert detail.status_code == 200
    assert detail.json()["match"] == {
        "name": "WinaFallback",
        "category": "keluarga",
        "sim": None,
    }
