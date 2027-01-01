"""Tests for read-only /api/persons and /api/faces/{id}/thumb endpoints."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient


def _assert_no_embedding_key(payload: Any) -> None:
    if isinstance(payload, dict):
        assert "embedding" not in payload
        for value in payload.values():
            _assert_no_embedding_key(value)
    elif isinstance(payload, list):
        for item in payload:
            _assert_no_embedding_key(item)


def test_persons_require_auth(client: TestClient) -> None:
    for path in ("/api/persons", "/api/persons/1", "/api/faces/1/thumb"):
        resp = client.get(path)
        assert resp.status_code == 401
        assert resp.json() == {"detail": "not authenticated"}


def test_list_persons(auth_client: TestClient) -> None:
    resp = auth_client.get("/api/persons")
    assert resp.status_code == 200
    data = resp.json()
    _assert_no_embedding_key(data)

    items = data["items"]
    assert [p["name"] for p in items] == ["Alice", "Bob"]

    alice = items[0]
    assert alice == {
        "id": 1,
        "name": "Alice",
        "category": "keluarga",
        "created_at": "2026-12-30 08:00:00",
        "updated_at": "2026-12-30 08:00:00",
        "face_count": 2,
        "last_seen": "2026-12-31 09:00:02",
        "last_tg_sent_at": "2026-12-31 09:00:05",
    }

    bob = items[1]
    assert bob == {
        "id": 2,
        "name": "Bob",
        "category": "teman",
        "created_at": "2026-12-30 09:00:00",
        "updated_at": "2026-12-30 09:00:00",
        "face_count": 1,
        "last_seen": None,
        "last_tg_sent_at": None,
    }


def test_person_detail_and_legacy_json_quality(auth_client: TestClient) -> None:
    alice_resp = auth_client.get("/api/persons/1")
    assert alice_resp.status_code == 200
    alice_data = alice_resp.json()
    _assert_no_embedding_key(alice_data)
    assert alice_data["person"]["name"] == "Alice"
    assert [f["id"] for f in alice_data["faces"]] == [2, 1]
    assert alice_data["faces"][0]["quality_score"] == pytest.approx(0.7)
    assert alice_data["faces"][0]["thumb_url"] == "/api/faces/2/thumb"
    assert alice_data["faces"][1]["quality_score"] == pytest.approx(0.9134)
    assert alice_data["faces"][1]["thumb_url"] == "/api/faces/1/thumb"

    # Bob owns face id=3 whose quality column is legacy JSON '{"score": 0.8000}'.
    bob_resp = auth_client.get("/api/persons/2")
    assert bob_resp.status_code == 200
    bob_data = bob_resp.json()
    _assert_no_embedding_key(bob_data)
    assert len(bob_data["faces"]) == 1
    face3 = bob_data["faces"][0]
    assert face3["id"] == 3
    assert face3["quality_score"] == pytest.approx(0.8)
    assert face3["event_id"] == 1
    assert face3["event_detected_at"] == "2026-12-31 09:00:02"
    assert face3["thumb_url"] == "/api/faces/3/thumb"

    assert auth_client.get("/api/persons/999").status_code == 404


def test_face_thumb_endpoint_and_traversal_block(
    auth_client: TestClient, fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    ok_resp = auth_client.get("/api/faces/1/thumb")
    assert ok_resp.status_code == 200
    assert ok_resp.headers["content-type"].startswith("image/jpeg")
    assert ok_resp.content.startswith(b"\xff\xd8")

    assert auth_client.get("/api/faces/999/thumb").status_code == 404

    outside_file = tmp_path / "outside.jpg"
    outside_file.write_bytes(b"\xff\xd8\xff\xd9")

    conn = sqlite3.connect(fixture_env["db_path"])
    try:
        conn.execute(
            "UPDATE events SET photo_path = ? WHERE id = 3",
            (str(outside_file),),
        )
        conn.commit()
    finally:
        conn.close()

    assert auth_client.get("/api/faces/2/thumb").status_code == 404
    alice_data = auth_client.get("/api/persons/1").json()
    face2 = next(f for f in alice_data["faces"] if f["id"] == 2)
    assert face2["thumb_url"] is None
