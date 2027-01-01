"""Schema and contract tests for GET /api/settings/current (Phase 1.1)."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

EXPECTED_KEYS = {
    # face
    "KNOWN_SIM",
    "KNOWN_MARGIN",
    "AUTO_LEARN_SIM",
    "AUTO_LEARN_MARGIN",
    "SUGGEST_LOW",
    "SUGGEST_MARGIN",
    "AUTO_TEMPLATE_MAX",
    "TEMPLATE_DEDUPE_SIM",
    "AUTOQ_FRONTAL",
    "AUTOQ_SHARP",
    # notifications
    "UNKNOWN_REPEAT",
    "UNKNOWN_SCORE_JUMP",
    "KNOWN_REPEAT",
    "SUGGEST_REPEAT",
    # visits
    "STILL_TIMEOUT_UNKNOWN",
    "STILL_TIMEOUT_KNOWN",
    # tv
    "PERSIST_POLL",
    "PERSIST_EMPTY_STOP",
    "COOLDOWN",
    "QUIET_HOURS",
    "POPUP_W",
    "POPUP_H",
    "POPUP_TITLE_SIZE",
    "POPUP_CORNER_RADIUS",
    # capture
    "PRESENCE_LINGER",
    "MAX_FACES_PER_WINDOW",
    "CAPTURE_MODE",
    # detection
    "YOLO_CONF",
    "MIN_RATIO",
    "DEBOUNCE_FRAMES",
    "LIVE_YOLO_GAP",
    "ROI",
    # storage
    "RETENTION_DAYS",
    "STRANGER_RETENTION_DAYS",
}

VALID_CATEGORIES = {
    "face",
    "notifications",
    "visits",
    "tv",
    "capture",
    "detection",
    "storage",
}

VALID_TYPES = {"number", "time", "count", "select", "text", "polygon"}

REQUIRED_TEXT_FIELDS = (
    "label_en",
    "label_id",
    "description_en",
    "description_id",
    "effect_low_en",
    "effect_low_id",
    "effect_high_en",
    "effect_high_id",
)

FORBIDDEN_SECRET_KEYS = {
    "embedding",
    "password_hash",
    "session_secret",
    "secret",
    "bot_token",
    "api_key",
    "token",
}


def _assert_no_forbidden_keys(payload: Any, path: str = "$") -> None:
    if isinstance(payload, dict):
        for key, value in payload.items():
            assert str(key).lower() not in FORBIDDEN_SECRET_KEYS, (
                f"Forbidden key {key!r} found at {path}"
            )
            _assert_no_forbidden_keys(value, f"{path}.{key}")
    elif isinstance(payload, list):
        for idx, item in enumerate(payload):
            _assert_no_forbidden_keys(item, f"{path}[{idx}]")


def test_settings_current_requires_auth(client: TestClient) -> None:
    resp = client.get("/api/settings/current")
    assert resp.status_code == 401
    assert resp.json() == {"detail": "not authenticated"}


def test_settings_preserves_top_level_fields_and_has_all_34_items(
    auth_client: TestClient,
) -> None:
    resp = auth_client.get("/api/settings/current")
    assert resp.status_code == 200
    body = resp.json()

    assert body["read_only"] is True
    for field in (
        "phase",
        "snapshot_date",
        "note",
        "face_recognition",
        "presence_and_visits",
        "tv_popup",
        "camera_encoder",
        "ports_and_services",
        "settings",
    ):
        assert field in body, f"Missing top-level field: {field}"

    items = body["settings"]
    assert isinstance(items, list)
    keys = [item["key"] for item in items]
    assert len(keys) == len(set(keys)), "Duplicate keys found in settings"
    assert set(keys) == EXPECTED_KEYS
    assert len(items) == 34

    _assert_no_forbidden_keys(body)


def test_settings_items_schema_validity(auth_client: TestClient) -> None:
    resp = auth_client.get("/api/settings/current")
    assert resp.status_code == 200
    items = resp.json()["settings"]
    by_key = {item["key"]: item for item in items}

    for item in items:
        key = item["key"]
        for field in (
            "key",
            "category",
            "type",
            "unit",
            "default",
            "current",
            "restart_required",
            "advanced",
            *REQUIRED_TEXT_FIELDS,
        ):
            assert field in item, f"{key}: missing required field {field!r}"

        for field in REQUIRED_TEXT_FIELDS:
            val = item[field]
            assert isinstance(val, str) and val.strip(), (
                f"{key}: {field!r} must be a non-empty string"
            )

        assert item["category"] in VALID_CATEGORIES, f"{key}: invalid category"
        assert item["type"] in VALID_TYPES, f"{key}: invalid type"
        assert isinstance(item["unit"], str), f"{key}: unit must be a string"
        assert isinstance(item["restart_required"], bool), (
            f"{key}: restart_required must be bool"
        )
        assert isinstance(item["advanced"], bool), f"{key}: advanced must be bool"

        if item["type"] in {"number", "time", "count"}:
            lo = item["min"]
            hi = item["max"]
            step = item["step"]
            cur = item["current"]
            default = item["default"]
            assert isinstance(lo, (int, float)) and isinstance(hi, (int, float))
            assert isinstance(step, (int, float)) and step > 0
            assert lo < hi, f"{key}: min ({lo}) must be < max ({hi})"
            assert lo <= cur <= hi, f"{key}: current ({cur}) outside [{lo}, {hi}]"
            assert lo <= default <= hi, f"{key}: default ({default}) outside [{lo}, {hi}]"

        elif item["type"] == "select":
            options = item.get("options")
            assert isinstance(options, list) and len(options) > 0, (
                f"{key}: options must be a non-empty list"
            )
            option_values = []
            for opt in options:
                assert isinstance(opt, dict)
                assert isinstance(opt.get("value"), str) and opt["value"].strip()
                assert isinstance(opt.get("label_en"), str) and opt["label_en"].strip()
                assert isinstance(opt.get("label_id"), str) and opt["label_id"].strip()
                option_values.append(opt["value"])
            assert item["current"] in option_values
            assert item["default"] in option_values

        elif item["type"] == "polygon":
            pts = item.get("value")
            assert isinstance(pts, list) and len(pts) == 4, (
                f"{key}: polygon value must have 4 points"
            )
            for pt in pts:
                assert isinstance(pt, list) and len(pt) == 2
                x, y = pt
                assert isinstance(x, (int, float)) and 0.0 <= x <= 1.0
                assert isinstance(y, (int, float)) and 0.0 <= y <= 1.0

    # Spot-check key specific items
    capture_mode = by_key["CAPTURE_MODE"]
    assert [o["value"] for o in capture_mode["options"]] == ["presence", "window"]

    roi = by_key["ROI"]
    assert roi["value"] == [
        [0.5, 0.345],
        [1.0, 0.345],
        [1.0, 0.469],
        [0.5, 0.469],
    ]
