"""Shared synthetic pytest fixtures for CCTV Dashboard backend tests."""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth import generate_secret, hash_password
from app.config import Settings, load_settings
from app.main import create_app

FIXTURES_DIR = Path(__file__).resolve().parents[3] / "docs" / "reference" / "fixtures"
TEST_PASSWORD = "test-pass-123"

# Minimal valid JPEG (SOI + APP0 + DQT/SOF0/DHT/SOS omitted? Use full 1x1 JPEG bytes).
MINIMAL_JPEG = bytes.fromhex(
    "ffd8ffe000104a46494600010101004800480000"
    "ffdb004300030202030202030303030403030405"
    "0805050404050a070706080c0a0c0c0b0a0b0b0d"
    "0e12100d0e110e0b0b1016101113141515150c0f"
    "171816141812141514ffc0000b08000100010101"
    "1100ffc400140001000000000000000000000000"
    "00000009ffc40014100100000000000000000000"
    "000000000000ffda0008010100003f00d2cf20ffd9"
)

_CAPTURE_PATH_RE = re.compile(r"/data/captures/([^'\"]+)")


@pytest.fixture()
def fixture_env(tmp_path: Path) -> dict[str, Any]:
    """Build an isolated temp directory populated with synthetic fixtures."""
    captures_dir = tmp_path / "captures"
    bot_logs_dir = tmp_path / "bot_logs"
    motion_logs_dir = tmp_path / "motion_logs"
    state_dir = tmp_path / "state"
    frontend_dir = tmp_path / "frontend"
    db_path = tmp_path / "gallery.sqlite"
    auth_file = tmp_path / "auth.env"

    for directory in (captures_dir, bot_logs_dir, motion_logs_dir, state_dir, frontend_dir):
        directory.mkdir(parents=True, exist_ok=True)

    schema_sql = (FIXTURES_DIR / "schema.sql").read_text(encoding="utf-8")
    seed_sql_raw = (FIXTURES_DIR / "seed.sql").read_text(encoding="utf-8")

    # Create minimal valid JPEG files for every capture/photo referenced in seed.sql.
    for rel in set(_CAPTURE_PATH_RE.findall(seed_sql_raw)):
        img_path = captures_dir / rel
        img_path.parent.mkdir(parents=True, exist_ok=True)
        img_path.write_bytes(MINIMAL_JPEG)

    seed_sql = seed_sql_raw.replace("/data/captures", str(captures_dir))

    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(schema_sql)
        conn.executescript(seed_sql)
        conn.commit()
    finally:
        conn.close()

    for filename in ("service.jsonl", "status.json"):
        shutil.copy2(FIXTURES_DIR / filename, bot_logs_dir / filename)

    for filename in ("events.jsonl", "tv_events.jsonl", "metrics.csv"):
        shutil.copy2(FIXTURES_DIR / filename, motion_logs_dir / filename)

    tv_state = json.loads((FIXTURES_DIR / "tv_state.json").read_text(encoding="utf-8"))

    # Use fewer PBKDF2 iterations in tests for speed while exercising the exact algorithm.
    pw_hash = hash_password(TEST_PASSWORD, iterations=1000)
    session_secret = generate_secret(32)
    auth_file.write_text(
        f"# synthetic test auth file\n"
        f"CCTV_DASH_PASSWORD_HASH={pw_hash}\n"
        f"CCTV_DASH_SESSION_SECRET={session_secret}\n",
        encoding="utf-8",
    )

    (frontend_dir / "index.html").write_text(
        "<!doctype html><html><body>CCTV Dashboard Test</body></html>",
        encoding="utf-8",
    )
    (frontend_dir / "app.css").write_text("body { color: #fff; }\n", encoding="utf-8")

    env = {
        "CCTV_DASH_DB": str(db_path),
        "CCTV_DASH_CAPTURES": str(captures_dir),
        "CCTV_DASH_BOT_LOGS": str(bot_logs_dir),
        "CCTV_DASH_MOTION_LOGS": str(motion_logs_dir),
        "CCTV_DASH_MOTION_EVENTS": str(motion_logs_dir / "events.jsonl"),
        "CCTV_DASH_STATE": str(state_dir),
        "CCTV_DASH_PIPUP_URL": "http://127.0.0.1:19999",
        "CCTV_DASH_SNAPSHOT_URL": "http://127.0.0.1:19998/poster.jpg",
        "CCTV_DASH_AUTH_FILE": str(auth_file),
        "CCTV_DASH_FRONTEND_DIR": str(frontend_dir),
        "CCTV_DASH_COOKIE_SECURE": "false",
        "CCTV_DASH_POPUP_CONFIG_FILE": str(state_dir / "popup.json"),
        "CCTV_DASH_POPUP_AUDIT_FILE": str(state_dir / "popup_audit.jsonl"),
        "CCTV_DASH_POPUP_BACKUP_DIR": str(state_dir / "popup.backups"),
    }

    return {
        "env": env,
        "db_path": db_path,
        "captures_dir": captures_dir,
        "bot_logs_dir": bot_logs_dir,
        "motion_logs_dir": motion_logs_dir,
        "state_dir": state_dir,
        "frontend_dir": frontend_dir,
        "auth_file": auth_file,
        "password": TEST_PASSWORD,
        "tv_state": tv_state,
    }


@pytest.fixture()
def app_settings(fixture_env: dict[str, Any]) -> Settings:
    """Settings loaded from the isolated synthetic fixture environment."""
    return load_settings(fixture_env["env"])


@pytest.fixture()
def app_instance(app_settings: Settings) -> FastAPI:
    """Fresh FastAPI app instance backed by synthetic fixtures."""
    return create_app(app_settings)


@pytest.fixture()
def client(app_instance: FastAPI) -> TestClient:
    """Unauthenticated TestClient."""
    return TestClient(app_instance)


@pytest.fixture()
def auth_client(app_instance: FastAPI, fixture_env: dict[str, Any]) -> TestClient:
    """Authenticated TestClient with a valid cctv_session cookie."""
    tc = TestClient(app_instance)
    resp = tc.post("/api/login", json={"password": fixture_env["password"]})
    assert resp.status_code == 204
    return tc
