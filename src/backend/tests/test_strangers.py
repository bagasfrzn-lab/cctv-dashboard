"""Tests for read-only /api/strangers endpoints."""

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


def test_strangers_require_auth(client: TestClient) -> None:
    for path in ("/api/strangers", "/api/strangers/1/photo"):
        resp = client.get(path)
        assert resp.status_code == 401
        assert resp.json() == {"detail": "not authenticated"}


def test_list_strangers_include_named_filter(
    auth_client: TestClient, fixture_env: dict[str, Any]
) -> None:
    # Add a promoted stranger row (person_id IS NOT NULL) to verify include_named.
    conn = sqlite3.connect(fixture_env["db_path"])
    try:
        conn.execute(
            "INSERT INTO strangers("
            "id, embedding, quality, first_seen, last_seen, hits, event_id, person_id, last_notified"
            ") VALUES (2, zeroblob(2048), '{\"score\": 0.88}', "
            "'2026-12-31 13:00:00', '2026-12-31 13:05:00', 3, 4, 1, '2026-12-31 13:05:00')"
        )
        conn.commit()
    finally:
        conn.close()

    default_resp = auth_client.get("/api/strangers")
    assert default_resp.status_code == 200
    default_data = default_resp.json()
    _assert_no_embedding_key(default_data)
    assert [item["id"] for item in default_data["items"]] == [1]

    s1 = default_data["items"][0]
    assert s1["label"] == "tamu-01"
    assert s1["hits"] == 2
    assert s1["first_seen"] == "2026-12-31 09:05:00"
    assert s1["last_seen"] == "2026-12-31 12:10:00"
    assert s1["person_id"] is None
    assert s1["last_notified"] == "2026-12-31 09:05:03"
    assert s1["quality_score"] == pytest.approx(0.72)
    assert s1["event_id"] == 2
    assert s1["thumb_url"] == "/api/strangers/1/photo"

    all_resp = auth_client.get("/api/strangers", params={"include_named": "true"})
    assert all_resp.status_code == 200
    all_data = all_resp.json()
    _assert_no_embedding_key(all_data)
    # Ordered by last_seen DESC -> id 2 then id 1.
    assert [item["id"] for item in all_data["items"]] == [2, 1]
    assert all_data["items"][0]["label"] == "tamu-02"
    assert all_data["items"][0]["person_id"] == 1
    # Event 4 has no photo -> thumb_url must be None.
    assert all_data["items"][0]["thumb_url"] is None


def test_stranger_photo_and_traversal_block(
    auth_client: TestClient, fixture_env: dict[str, Any], tmp_path: Path
) -> None:
    ok_resp = auth_client.get("/api/strangers/1/photo")
    assert ok_resp.status_code == 200
    assert ok_resp.headers["content-type"].startswith("image/jpeg")
    assert ok_resp.content.startswith(b"\xff\xd8")

    assert auth_client.get("/api/strangers/999/photo").status_code == 404

    outside_file = tmp_path / "escape_stranger.jpg"
    outside_file.write_bytes(b"\xff\xd8\xff\xd9")

    conn = sqlite3.connect(fixture_env["db_path"])
    try:
        conn.execute(
            "UPDATE events SET photo_path = ? WHERE id = 2",
            (str(outside_file),),
        )
        conn.commit()
    finally:
        conn.close()

    assert auth_client.get("/api/strangers/1/photo").status_code == 404
    items = auth_client.get("/api/strangers").json()["items"]
    assert items[0]["thumb_url"] is None
