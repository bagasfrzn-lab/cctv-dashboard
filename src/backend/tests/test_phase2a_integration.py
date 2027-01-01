"""Phase 2A end-to-end integration tests and static frontend audits."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import load_settings
from app.main import create_app
from app.settings_store import EDITABLE_SPECS, SettingsStore

REPO_ROOT = Path(__file__).resolve().parents[3]
REAL_FRONTEND_DIR = REPO_ROOT / "src" / "frontend"

CSRF_HEADERS = {"X-CCTV-CSRF": "1"}


def _build_phase2a_app(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    *,
    allow_writes: bool = True,
    restart_runner: Any = None,
    health_checker: Any = None,
) -> tuple[TestClient, dict[str, Path]]:
    """Create an isolated TestClient wired to tmp_path settings store and fake runners."""
    settings_dir = tmp_path / "cctv_settings"
    settings_file = settings_dir / "settings.json"
    backup_dir = settings_dir / "settings.backups"
    audit_file = settings_dir / "settings_audit.jsonl"

    env = dict(fixture_env["env"])
    env["CCTV_DASH_SETTINGS_FILE"] = str(settings_file)
    env["CCTV_DASH_SETTINGS_BACKUP_DIR"] = str(backup_dir)
    env["CCTV_DASH_SETTINGS_AUDIT_FILE"] = str(audit_file)
    env["CCTV_DASH_ALLOW_WRITES"] = "1" if allow_writes else "0"

    settings = load_settings(env)
    app = create_app(settings)
    app.state.settings_store = SettingsStore(
        settings,
        restart_runner=restart_runner or (lambda unit: (True, None)),
        health_checker=health_checker or (lambda unit, pre_mtime: (True, None)),
    )
    tc = TestClient(app)
    paths = {
        "dir": settings_dir,
        "settings_file": settings_file,
        "backup_dir": backup_dir,
        "audit_file": audit_file,
    }
    return tc, paths


def _login(tc: TestClient, password: str) -> None:
    resp = tc.post("/api/login", json={"password": password})
    assert resp.status_code == 204


def _parse_locale_keys(file_path: Path) -> set[str]:
    node = shutil.which("node")
    if node:
        script = (
            "import(process.argv[1]).then(m => {"
            "  console.log(JSON.stringify(Object.keys(m.default || {})));"
            "}).catch(err => { console.error(err); process.exit(1); });"
        )
        proc = subprocess.run(
            [node, "--input-type=module", "-e", script, file_path.resolve().as_uri()],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"node failed for {file_path}: {proc.stderr}"
        keys = json.loads(proc.stdout)
        assert isinstance(keys, list)
        return set(keys)

    text = file_path.read_text(encoding="utf-8")
    return set(re.findall(r'"([^"]+)"\s*:', text))


@pytest.mark.parametrize(
    ("method", "path", "json_body"),
    (
        ("GET", "/api/settings/history", None),
        ("POST", "/api/settings/apply", {"changes": {"KNOWN_SIM": 0.52}}),
        ("POST", "/api/settings/rollback", {"backup_id": "20261231T000000_aaaaaa"}),
    ),
)
def test_phase2a_endpoints_require_auth(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    method: str,
    path: str,
    json_body: dict[str, Any] | None,
) -> None:
    """All Phase 2A settings endpoints return 401 without a valid session cookie."""
    tc, _ = _build_phase2a_app(fixture_env, tmp_path, allow_writes=True)
    if method == "GET":
        resp = tc.get(path)
    else:
        resp = tc.post(path, json=json_body, headers=CSRF_HEADERS)
    assert resp.status_code == 401
    assert resp.json() == {"detail": "not authenticated"}


def test_writes_disabled_by_default(
    fixture_env: dict[str, Any],
    tmp_path: Path,
) -> None:
    """When CCTV_DASH_ALLOW_WRITES=0 (default), current is read-only and mutations return 403."""
    restarts: list[str] = []
    tc, paths = _build_phase2a_app(
        fixture_env,
        tmp_path,
        allow_writes=False,
        restart_runner=lambda u: (restarts.append(u) or True, None),
    )
    _login(tc, fixture_env["password"])

    cur = tc.get("/api/settings/current")
    assert cur.status_code == 200
    body = cur.json()
    assert body["writes_enabled"] is False
    assert body["read_only"] is True
    assert body["store_version"] is None
    assert body["settings_file"] == str(paths["settings_file"])

    apply_resp = tc.post(
        "/api/settings/apply",
        json={"changes": {"KNOWN_SIM": 0.55}},
        headers=CSRF_HEADERS,
    )
    assert apply_resp.status_code == 403
    assert apply_resp.json() == {"detail": "settings writes disabled"}

    rb_resp = tc.post(
        "/api/settings/rollback",
        json={"backup_id": "20261231T000000_aaaaaa"},
        headers=CSRF_HEADERS,
    )
    assert rb_resp.status_code == 403
    assert rb_resp.json() == {"detail": "settings writes disabled"}

    assert not paths["settings_file"].exists()
    assert restarts == []


def test_csrf_guard_blocks_missing_header_and_cross_origin(
    fixture_env: dict[str, Any],
    tmp_path: Path,
) -> None:
    """Missing X-CCTV-CSRF header or cross-origin Origin/Referer returns 403."""
    restarts: list[str] = []
    tc, paths = _build_phase2a_app(
        fixture_env,
        tmp_path,
        allow_writes=True,
        restart_runner=lambda u: (restarts.append(u) or True, None),
    )
    _login(tc, fixture_env["password"])

    # Missing CSRF header on apply
    r1 = tc.post("/api/settings/apply", json={"changes": {"KNOWN_SIM": 0.55}})
    assert r1.status_code == 403

    # Missing CSRF header on rollback
    r2 = tc.post("/api/settings/rollback", json={"backup_id": "20261231T000000_aaaaaa"})
    assert r2.status_code == 403

    # Cross-origin Origin header
    r3 = tc.post(
        "/api/settings/apply",
        json={"changes": {"KNOWN_SIM": 0.55}},
        headers={"X-CCTV-CSRF": "1", "Origin": "https://evil.example.com"},
    )
    assert r3.status_code == 403

    # Cross-origin Referer header
    r4 = tc.post(
        "/api/settings/rollback",
        json={"backup_id": "20261231T000000_aaaaaa"},
        headers={"X-CCTV-CSRF": "1", "Referer": "https://evil.example.com/page"},
    )
    assert r4.status_code == 403

    assert not paths["settings_file"].exists()
    assert restarts == []


@pytest.mark.parametrize(
    ("changes", "expected_error_key"),
    (
        ({"KNOWN_SIM": 0.99}, "KNOWN_SIM"),  # out of range high
        ({"KNOWN_SIM": 0.10}, "KNOWN_SIM"),  # out of range low
        ({"POPUP_W": True}, "POPUP_W"),  # bool rejected
        ({"POPUP_W": "320"}, "POPUP_W"),  # string rejected
        ({"NO_SUCH_KEY": 1}, "NO_SUCH_KEY"),  # unknown key
        ({"ROI": [[0, 0], [1, 0], [1, 1], [0, 1]]}, "ROI"),  # read-only
        ({"CAPTURE_MODE": "window"}, "CAPTURE_MODE"),  # read-only
        ({"RETENTION_DAYS": 30}, "RETENTION_DAYS"),  # read-only
        ({"SUGGEST_LOW": 0.55, "KNOWN_SIM": 0.50}, "SUGGEST_LOW"),  # cross-field
        ({"KNOWN_SIM": 0.65, "AUTO_LEARN_SIM": 0.65}, "KNOWN_SIM"),  # cross-field
        (
            {"STILL_TIMEOUT_UNKNOWN": 300, "STILL_TIMEOUT_KNOWN": 240},
            "STILL_TIMEOUT_KNOWN",
        ),  # cross-field
    ),
)
def test_validation_rejections_no_side_effects(
    fixture_env: dict[str, Any],
    tmp_path: Path,
    changes: dict[str, Any],
    expected_error_key: str,
) -> None:
    """Invalid changes return 400 with error list and never write files or restart."""
    restarts: list[str] = []
    tc, paths = _build_phase2a_app(
        fixture_env,
        tmp_path,
        allow_writes=True,
        restart_runner=lambda u: (restarts.append(u) or True, None),
    )
    _login(tc, fixture_env["password"])

    resp = tc.post("/api/settings/apply", json={"changes": changes}, headers=CSRF_HEADERS)
    assert resp.status_code == 400
    body = resp.json()
    assert body["detail"] == "validation failed"
    assert isinstance(body["errors"], list) and body["errors"]
    assert any(err["key"] == expected_error_key for err in body["errors"])

    assert not paths["settings_file"].exists()
    assert restarts == []


def test_validation_rejects_nan_json_body(
    fixture_env: dict[str, Any],
    tmp_path: Path,
) -> None:
    """Raw JSON containing NaN is rejected with 400 and produces no side effects."""
    restarts: list[str] = []
    tc, paths = _build_phase2a_app(
        fixture_env,
        tmp_path,
        allow_writes=True,
        restart_runner=lambda u: (restarts.append(u) or True, None),
    )
    _login(tc, fixture_env["password"])

    resp = tc.post(
        "/api/settings/apply",
        content='{"changes":{"KNOWN_SIM":NaN}}',
        headers={**CSRF_HEADERS, "Content-Type": "application/json"},
    )
    assert resp.status_code == 400
    body = resp.json()
    assert body["detail"] == "validation failed"
    assert body["errors"]
    assert not paths["settings_file"].exists()
    assert restarts == []


def test_apply_happy_path_permissions_and_current_reflection(
    fixture_env: dict[str, Any],
    tmp_path: Path,
) -> None:
    """Full apply flow writes 0600 file in 0700 dir, backs up, audits, restarts in order."""
    restarts: list[str] = []
    health_checks: list[str] = []

    def fake_restart(unit: str) -> tuple[bool, str | None]:
        restarts.append(unit)
        return True, None

    def fake_health(unit: str, pre_mtime: float | None) -> tuple[bool, str | None]:
        health_checks.append(unit)
        return True, None

    tc, paths = _build_phase2a_app(
        fixture_env,
        tmp_path,
        allow_writes=True,
        restart_runner=fake_restart,
        health_checker=fake_health,
    )
    _login(tc, fixture_env["password"])

    before = tc.get("/api/settings/current").json()
    assert before["writes_enabled"] is True
    assert before["read_only"] is False
    assert before["store_version"] is None
    before_by_key = {item["key"]: item for item in before["settings"]}
    assert len([i for i in before["settings"] if i["editable"]]) == len(EDITABLE_SPECS) == 24
    assert before_by_key["KNOWN_SIM"]["service"] == "cctv-bot"
    assert before_by_key["KNOWN_SIM"]["source"] == "default"
    assert before_by_key["PERSIST_POLL"]["service"] == "cctv-motion"
    assert before_by_key["ROI"]["editable"] is False
    assert before_by_key["ROI"]["service"] is None

    apply_resp = tc.post(
        "/api/settings/apply",
        json={"changes": {"KNOWN_SIM": 0.54, "PERSIST_POLL": 10}},
        headers=CSRF_HEADERS,
    )
    assert apply_resp.status_code == 200
    applied = apply_resp.json()
    assert applied["ok"] is True
    assert applied["restarted"] == ["cctv-bot.service", "cctv-motion.service"]
    assert applied["backup_id"]
    assert applied["audit_id"]
    assert {c["key"] for c in applied["changed"]} == {"KNOWN_SIM", "PERSIST_POLL"}
    assert restarts == ["cctv-bot.service", "cctv-motion.service"]
    assert health_checks == ["cctv-bot.service", "cctv-motion.service"]

    # Check permissions: 0700 dir, 0600 settings file
    if os.name == "posix":
        assert stat.S_IMODE(paths["dir"].stat().st_mode) == 0o700
        assert stat.S_IMODE(paths["settings_file"].stat().st_mode) == 0o600
        assert stat.S_IMODE(paths["audit_file"].stat().st_mode) == 0o600

    # Backup + audit JSONL created
    assert (paths["backup_dir"] / f"{applied['backup_id']}.json").is_file()
    assert paths["audit_file"].is_file()

    # Subsequent GET /api/settings/current reflects file overrides
    after = tc.get("/api/settings/current").json()
    assert after["store_version"] == 1
    after_by_key = {item["key"]: item for item in after["settings"]}
    assert after_by_key["KNOWN_SIM"]["source"] == "file"
    assert after_by_key["KNOWN_SIM"]["current"] == 0.54
    assert after_by_key["PERSIST_POLL"]["source"] == "file"
    assert after_by_key["PERSIST_POLL"]["current"] == 10
    assert after_by_key["KNOWN_MARGIN"]["source"] == "default"


def test_history_ordering_and_limit_clamping(
    fixture_env: dict[str, Any],
    tmp_path: Path,
) -> None:
    """GET /api/settings/history returns entries newest first and clamps limit 1..200."""
    tc, _ = _build_phase2a_app(fixture_env, tmp_path, allow_writes=True)
    _login(tc, fixture_env["password"])

    audit_ids: list[str] = []
    for val in (8, 9, 10, 11):
        r = tc.post(
            "/api/settings/apply",
            json={"changes": {"PERSIST_POLL": val}},
            headers=CSRF_HEADERS,
        )
        assert r.status_code == 200
        audit_ids.append(r.json()["audit_id"])

    full = tc.get("/api/settings/history?limit=500")
    assert full.status_code == 200
    items = full.json()["items"]
    assert [entry["id"] for entry in items] == list(reversed(audit_ids))

    one = tc.get("/api/settings/history?limit=1")
    assert one.status_code == 200
    assert len(one.json()["items"]) == 1
    assert one.json()["items"][0]["id"] == audit_ids[-1]

    zero = tc.get("/api/settings/history?limit=0")
    assert zero.status_code == 200
    assert len(zero.json()["items"]) == 1


def test_rollback_happy_path_initial_removal_and_traversal_404(
    fixture_env: dict[str, Any],
    tmp_path: Path,
) -> None:
    """Rollback restores previous values, removes file on initial backup, blocks traversal."""
    restarts: list[str] = []
    tc, paths = _build_phase2a_app(
        fixture_env,
        tmp_path,
        allow_writes=True,
        restart_runner=lambda u: (restarts.append(u) or True, None),
    )
    _login(tc, fixture_env["password"])

    # Unknown and traversal backup IDs -> 404
    for bad_id in ("does-not-exist", "../evil", "..\\evil", "foo/bar"):
        r_bad = tc.post(
            "/api/settings/rollback",
            json={"backup_id": bad_id},
            headers=CSRF_HEADERS,
        )
        assert r_bad.status_code == 404

    # First apply (captures initial pre-file backup)
    r1 = tc.post(
        "/api/settings/apply",
        json={"changes": {"PERSIST_POLL": 12}},
        headers=CSRF_HEADERS,
    )
    assert r1.status_code == 200
    initial_backup_id = r1.json()["backup_id"]

    # Second apply (captures backup with PERSIST_POLL=12)
    r2 = tc.post(
        "/api/settings/apply",
        json={"changes": {"PERSIST_POLL": 15}},
        headers=CSRF_HEADERS,
    )
    assert r2.status_code == 200
    second_backup_id = r2.json()["backup_id"]

    restarts.clear()
    # Rollback to second backup -> restores 12
    rb1 = tc.post(
        "/api/settings/rollback",
        json={"backup_id": second_backup_id},
        headers=CSRF_HEADERS,
    )
    assert rb1.status_code == 200
    rb1_data = rb1.json()
    assert rb1_data["ok"] is True
    assert rb1_data["restarted"] == ["cctv-motion.service"]
    assert restarts == ["cctv-motion.service"]

    cur_after_rb1 = {
        i["key"]: i for i in tc.get("/api/settings/current").json()["settings"]
    }
    assert cur_after_rb1["PERSIST_POLL"]["current"] == 12
    assert cur_after_rb1["PERSIST_POLL"]["source"] == "file"

    # Rollback to initial pre-file backup -> removes settings.json cleanly
    restarts.clear()
    rb2 = tc.post(
        "/api/settings/rollback",
        json={"backup_id": initial_backup_id},
        headers=CSRF_HEADERS,
    )
    assert rb2.status_code == 200
    assert rb2.json()["ok"] is True
    assert not paths["settings_file"].exists()
    assert restarts == ["cctv-motion.service"]

    cur_after_rb2 = {
        i["key"]: i for i in tc.get("/api/settings/current").json()["settings"]
    }
    assert cur_after_rb2["PERSIST_POLL"]["source"] == "default"

    # History contains rollback audit entries
    history = tc.get("/api/settings/history?limit=10").json()["items"]
    assert history[0]["action"] == "rollback"
    assert history[0]["result"] == "ok"


def test_healthcheck_failure_triggers_auto_rollback(
    fixture_env: dict[str, Any],
    tmp_path: Path,
) -> None:
    """When healthcheck fails after apply, file is restored, service restarted, audit rolled_back."""
    restarts: list[str] = []
    fail_health = {"enabled": False}

    def fake_restart(unit: str) -> tuple[bool, str | None]:
        restarts.append(unit)
        return True, None

    def fake_health(unit: str, pre_mtime: float | None) -> tuple[bool, str | None]:
        if fail_health["enabled"]:
            return False, f"simulated health timeout for {unit}"
        return True, None

    tc, paths = _build_phase2a_app(
        fixture_env,
        tmp_path,
        allow_writes=True,
        restart_runner=fake_restart,
        health_checker=fake_health,
    )
    _login(tc, fixture_env["password"])

    # Establish known good settings.json
    good = tc.post(
        "/api/settings/apply",
        json={"changes": {"KNOWN_SIM": 0.52}},
        headers=CSRF_HEADERS,
    )
    assert good.status_code == 200
    prev_content = paths["settings_file"].read_bytes()

    # Now fail healthcheck on next apply
    restarts.clear()
    fail_health["enabled"] = True
    bad = tc.post(
        "/api/settings/apply",
        json={"changes": {"KNOWN_SIM": 0.60}},
        headers=CSRF_HEADERS,
    )
    assert bad.status_code == 502
    bad_body = bad.json()
    assert bad_body["detail"] == "apply failed; rolled back"
    assert bad_body["rolled_back"] is True
    assert bad_body["errors"]

    # Previous settings.json restored verbatim, restarted twice (apply + rollback)
    assert paths["settings_file"].read_bytes() == prev_content
    assert restarts == ["cctv-bot.service", "cctv-bot.service"]

    history = tc.get("/api/settings/history?limit=5").json()["items"]
    assert history[0]["action"] == "apply"
    assert history[0]["result"] == "rolled_back"


def test_backup_pruning_keeps_strictly_ten(
    fixture_env: dict[str, Any],
    tmp_path: Path,
) -> None:
    """12 sequential applies leave strictly 10 backup files in backup dir."""
    tc, paths = _build_phase2a_app(fixture_env, tmp_path, allow_writes=True)
    _login(tc, fixture_env["password"])

    for idx in range(12):
        r = tc.post(
            "/api/settings/apply",
            json={"changes": {"PERSIST_POLL": 5 + idx}},
            headers=CSRF_HEADERS,
        )
        assert r.status_code == 200

    backups = sorted(p.name for p in paths["backup_dir"].glob("*.json"))
    assert len(backups) == 10


def test_frontend_phase2a_static_audit() -> None:
    """Verify api.js CSRF guards, EN/ID locale parity, zero external URLs, and node --check."""
    api_js = (REAL_FRONTEND_DIR / "js" / "api.js").read_text(encoding="utf-8")

    # Only login/logout + CSRF-guarded helpers (postWithCsrf, patchWithCsrf, deleteWithCsrf)
    mutating_methods = re.findall(
        r"""method\s*:\s*["'](POST|PUT|PATCH|DELETE)["']""",
        api_js,
        flags=re.IGNORECASE,
    )
    assert [m.upper() for m in mutating_methods] == [
        "POST",
        "PATCH",
        "DELETE",
        "POST",
        "POST",
    ]
    assert 'function postWithCsrf(' in api_js
    assert 'function patchWithCsrf(' in api_js
    assert 'function deleteWithCsrf(' in api_js

    assert '"/api/login"' in api_js
    assert '"/api/logout"' in api_js
    assert '"X-CCTV-CSRF": "1"' in api_js
    assert 'postWithCsrf("/api/settings/apply"' in api_js
    assert 'postWithCsrf("/api/settings/rollback"' in api_js

    # 100% EN/ID key parity across core, config, and overview
    locales_dir = REAL_FRONTEND_DIR / "js" / "locales"
    for en_name, id_name in (
        ("en.js", "id.js"),
        ("config.en.js", "config.id.js"),
        ("overview.en.js", "overview.id.js"),
    ):
        en_keys = _parse_locale_keys(locales_dir / en_name)
        id_keys = _parse_locale_keys(locales_dir / id_name)
        assert en_keys == id_keys, (
            f"Locale mismatch in {en_name} vs {id_name}: "
            f"only_en={sorted(en_keys - id_keys)}, only_id={sorted(id_keys - en_keys)}"
        )

    # Zero external URLs, zero inline <script>, zero inline on*= handlers
    allowed_ns = "http://www.w3.org/2000/svg"
    external_attr_re = re.compile(
        r"""(?:src|href)\s*=\s*["']\s*(?:https?:)?//|url\(\s*["']?\s*(?:https?:)?//""",
        re.IGNORECASE,
    )
    raw_http_re = re.compile(r"https?://[^\s\"')<>]+", re.IGNORECASE)
    inline_script_re = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>", re.IGNORECASE)
    inline_handler_re = re.compile(r"""\bon[a-z]+\s*=\s*["']""", re.IGNORECASE)

    for file_path in REAL_FRONTEND_DIR.rglob("*"):
        if not file_path.is_file() or file_path.suffix.lower() not in {
            ".html",
            ".css",
            ".js",
            ".svg",
        }:
            continue
        content = file_path.read_text(encoding="utf-8")
        rel = file_path.relative_to(REPO_ROOT)
        assert not external_attr_re.search(content), f"External src/href/url in {rel}"
        for match in raw_http_re.findall(content):
            assert match == allowed_ns, f"External URL {match!r} in {rel}"
        if file_path.suffix.lower() in {".html", ".svg"}:
            assert not inline_script_re.search(content), f"Inline <script> in {rel}"
            assert not inline_handler_re.search(content), f"Inline on*= in {rel}"

    # All JS modules pass node --check
    node = shutil.which("node")
    assert node, "node is required to syntax-check frontend ES modules"
    js_files = sorted((REAL_FRONTEND_DIR / "js").rglob("*.js"))
    assert len(js_files) >= 20
    for js_file in js_files:
        proc = subprocess.run(
            [node, "--check", str(js_file)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"node --check failed for {js_file}: {proc.stderr}"
