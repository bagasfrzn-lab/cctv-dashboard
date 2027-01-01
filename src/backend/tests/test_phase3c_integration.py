"""Phase 3C integration tests, Node route-module tests, and static audit (T35).

Covers:
- Backend `stranger_cluster` integration on `GET /api/events/{id}`:
  - 401 auth wall.
  - Deterministic reason precedence (`clustered` unnamed & named, `known` match &
    enrolled, `suggest` with detail, `no_face`, `too_small` for Event #241-like
    `px_h=50.9`, `low_quality` for frontal/sharp/conf failures and missing/malformed
    quality JSON, `not_clustered` when all gates pass with `stranger_id` NULL).
  - Env threshold overrides (`CCTV_DASH_STRANGER_MIN_PX=40`) and invalid env
    fallback to defaults.
  - Regression of existing `GET /api/events/{id}` keys (`stranger_id`,
    `stranger_hits`, `match`, `suggest`, `actions`, `handled_by`, `tg_reason`)
    and zero embedding leakage.
- Node pure route-module test (`src/frontend/js/routes.js` via
  `node --input-type=module`): EN/ID slugs, legacy & cross-language aliases,
  round-trips, add-on passthrough, unknown slug -> null.
- Static frontend Phase 3C audit: `app.js` imports/uses `routes.js` helpers,
  zero hardcoded Indonesian hash anchors in `app.js`/`views/`/`components/`,
  `eventModal.js` handles all reason codes and uses `hashForRoute`, 100% EN/ID
  key parity across all 6 locale pairs, CSP safety, `node --check` on all 29 JS
  modules, and `GET /js/routes.js` returns HTTP 200.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.config import load_settings
from app.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[3]
REAL_FRONTEND_DIR = REPO_ROOT / "src" / "frontend"
ROUTES_JS = REAL_FRONTEND_DIR / "js" / "routes.js"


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
            ") VALUES (?, '2027-01-01 03:00:00', ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'sent')",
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
    hits: int = 2,
    person_id: int | None = None,
    event_id: int | None = None,
) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO strangers ("
            "  id, embedding, hits, first_seen, last_seen, person_id, event_id"
            ") VALUES (?, X'01020304', ?, '2027-01-01 02:30:00', '2027-01-01 03:00:00', ?, ?)",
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


def _parse_locale_keys(path: Path) -> set[str]:
    text = path.read_text(encoding="utf-8")
    return set(re.findall(r'^\s*"([^"]+)"\s*:', text, flags=re.MULTILINE))


def _build_client_with_env(
    fixture_env: dict[str, Any], extra_env: dict[str, str] | None = None
) -> TestClient:
    env = dict(fixture_env["env"])
    if extra_env:
        env.update(extra_env)
    app = create_app(load_settings(env))
    return TestClient(app)


# ---------------------------------------------------------------------------
# 1. Backend stranger_cluster integration tests
# ---------------------------------------------------------------------------


def test_stranger_cluster_auth_wall(fixture_env: dict[str, Any]) -> None:
    with _build_client_with_env(fixture_env) as client:
        resp = client.get("/api/events/1")
        assert resp.status_code == 401
        assert resp.json() == {"detail": "not authenticated"}


def test_stranger_cluster_all_reason_branches_and_regression(
    auth_client: TestClient, fixture_env: dict[str, Any]
) -> None:
    db_path: Path = fixture_env["db_path"]

    # clustered (unnamed)
    _insert_stranger(db_path, 5, hits=3, person_id=None, event_id=501)
    _insert_event(db_path, 501, stranger_id=5, stranger_hits=3)

    # clustered (named)
    _insert_stranger(db_path, 6, hits=8, person_id=1, event_id=502)
    _insert_event(db_path, 502, stranger_id=6, stranger_hits=8)

    # known (match)
    _insert_event(
        db_path,
        503,
        match_person_id=1,
        match_name="Alice",
        match_category="keluarga",
        quality={"px_h": 40.0},
    )

    # known (enrolled only)
    _insert_event(
        db_path,
        504,
        enroll_status="enrolled",
        enrolled_person_id=1,
        quality={"px_h": 40.0},
    )

    # suggest (with detail)
    _insert_event(
        db_path,
        505,
        suggest_person_id=2,
        suggest_name="Bob",
        quality={"px_h": 40.0},
    )

    # no_face
    _insert_event(db_path, 506, face_found=0, quality=None)

    # too_small (Event #241-like: px_h 50.9 < 60.0, other gates pass)
    _insert_event(
        db_path,
        241,
        quality={"px_h": 50.9, "frontal": 0.80, "sharp": 0.85, "conf": 0.82},
    )

    # low_quality (frontal/sharp/conf fail)
    _insert_event(
        db_path,
        507,
        quality={"px_h": 75.0, "frontal": 0.40, "sharp": 0.45, "conf": 0.60},
    )

    # low_quality (malformed & missing quality)
    _insert_event(db_path, 508, quality="{invalid-json")
    _insert_event(db_path, 509, quality=None)

    # not_clustered (all gates pass, stranger_id NULL)
    _insert_event(
        db_path,
        510,
        quality={"px_h": 80.0, "frontal": 0.82, "sharp": 0.90, "conf": 0.88},
    )

    d_unnamed = auth_client.get("/api/events/501").json()
    _assert_no_embedding_key(d_unnamed)
    assert d_unnamed["stranger_cluster"] == {
        "linked": True,
        "id": 5,
        "label": "tamu-05",
        "hits": 3,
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
    for key in (
        "stranger_id",
        "stranger_hits",
        "match",
        "suggest",
        "actions",
        "handled_by",
        "tg_reason",
    ):
        assert key in d_unnamed

    sc_named = auth_client.get("/api/events/502").json()["stranger_cluster"]
    assert sc_named["linked"] is True
    assert sc_named["named"] is True
    assert sc_named["reason"] == "clustered"
    assert sc_named["label"] == "tamu-06"
    assert sc_named["hits"] == 8

    for eid in (503, 504):
        sc_known = auth_client.get(f"/api/events/{eid}").json()["stranger_cluster"]
        assert sc_known["linked"] is False
        assert sc_known["reason"] == "known"
        assert sc_known["detail"] is None

    sc_suggest = auth_client.get("/api/events/505").json()["stranger_cluster"]
    assert sc_suggest["linked"] is False
    assert sc_suggest["reason"] == "suggest"
    assert sc_suggest["detail"] == "Bob"

    sc_no_face = auth_client.get("/api/events/506").json()["stranger_cluster"]
    assert sc_no_face["linked"] is False
    assert sc_no_face["reason"] == "no_face"
    assert sc_no_face["detail"] is None

    d_241 = auth_client.get("/api/events/241").json()
    _assert_no_embedding_key(d_241)
    assert d_241["stranger_id"] is None
    assert d_241["stranger_cluster"]["reason"] == "too_small"
    assert "px_h 50.9 < 60.0" in d_241["stranger_cluster"]["detail"]

    sc_low = auth_client.get("/api/events/507").json()["stranger_cluster"]
    assert sc_low["reason"] == "low_quality"
    assert "frontal 0.40 < 0.50" in sc_low["detail"]
    assert "sharp 0.45 < 0.50" in sc_low["detail"]
    assert "conf 0.60 < 0.65" in sc_low["detail"]

    for eid in (508, 509):
        sc_unavail = auth_client.get(f"/api/events/{eid}").json()["stranger_cluster"]
        assert sc_unavail["reason"] == "low_quality"
        assert sc_unavail["detail"] == "quality unavailable"

    sc_not_clustered = auth_client.get("/api/events/510").json()["stranger_cluster"]
    assert sc_not_clustered["linked"] is False
    assert sc_not_clustered["reason"] == "not_clustered"
    assert sc_not_clustered["detail"] is None


def test_stranger_cluster_env_override_and_invalid_fallback(
    fixture_env: dict[str, Any],
) -> None:
    db_path: Path = fixture_env["db_path"]
    _insert_event(
        db_path,
        241,
        quality={"px_h": 50.9, "frontal": 0.80, "sharp": 0.85, "conf": 0.82},
    )

    with _build_client_with_env(
        fixture_env, {"CCTV_DASH_STRANGER_MIN_PX": "40"}
    ) as client:
        assert client.post("/api/login", json={"password": fixture_env["password"]}).status_code == 204
        sc = client.get("/api/events/241").json()["stranger_cluster"]
        assert sc["reason"] == "not_clustered"
        assert sc["detail"] is None
        assert sc["thresholds"]["px_h_min"] == 40.0

    with _build_client_with_env(
        fixture_env,
        {
            "CCTV_DASH_STRANGER_MIN_PX": "not-a-number",
            "CCTV_DASH_STRANGER_MIN_FRONTAL": "NaN",
            "CCTV_DASH_STRANGER_MIN_SHARP": "inf",
            "CCTV_DASH_STRANGER_MIN_CONF": "",
        },
    ) as client:
        assert client.post("/api/login", json={"password": fixture_env["password"]}).status_code == 204
        sc = client.get("/api/events/241").json()["stranger_cluster"]
        assert sc["reason"] == "too_small"
        assert sc["thresholds"] == {
            "px_h_min": 60.0,
            "frontal_min": 0.5,
            "sharp_min": 0.5,
            "conf_min": 0.65,
        }


# ---------------------------------------------------------------------------
# 2. Node pure route-module test
# ---------------------------------------------------------------------------


def test_node_routes_module_pure_helpers() -> None:
    node = shutil.which("node")
    assert node, "node is required to test src/frontend/js/routes.js"

    script = f"""
import assert from "node:assert/strict";
import {{ pathToFileURL }} from "node:url";

const mod = await import(pathToFileURL({json.dumps(str(ROUTES_JS))}).href);
const {{
  CORE_ROUTE_IDS,
  ROUTE_SLUGS,
  ROUTE_ALIASES,
  slugForRoute,
  routeIdForSlug,
  hashForRoute,
  parseHashRoute,
}} = mod;

const expectedEn = {{
  overview: "overview",
  camera: "camera",
  events: "events",
  people: "people",
  strangers: "unknown",
  reports: "reports",
  logs: "logs",
  config: "config",
}};
const expectedId = {{
  overview: "ringkasan",
  camera: "kamera",
  events: "kejadian",
  people: "orang-dikenal",
  strangers: "tamu",
  reports: "laporan",
  logs: "log",
  config: "konfigurasi",
}};

assert.deepEqual(CORE_ROUTE_IDS, Object.keys(expectedEn));

for (const id of CORE_ROUTE_IDS) {{
  assert.equal(ROUTE_SLUGS[id].en, expectedEn[id]);
  assert.equal(ROUTE_SLUGS[id].id, expectedId[id]);
  assert.equal(slugForRoute(id, "en"), expectedEn[id]);
  assert.equal(slugForRoute(id, "id"), expectedId[id]);
  const enHash = hashForRoute(id, "en");
  const idHash = hashForRoute(id, "id");
  assert.equal(enHash, `#${{expectedEn[id]}}`);
  assert.equal(idHash, `#${{expectedId[id]}}`);
  assert.equal(parseHashRoute(enHash), id);
  assert.equal(parseHashRoute(idHash), id);
  assert.equal(routeIdForSlug(expectedEn[id]), id);
  assert.equal(routeIdForSlug(expectedId[id]), id);
}}

const aliasCases = [
  ["#kejadian", "events"],
  ["#ringkasan", "overview"],
  ["#orang-dikenal", "people"],
  ["#people-known", "people"],
  ["#tamu", "strangers"],
  ["#strangers", "strangers"],
  ["#camera", "camera"],
  ["#kamera", "camera"],
  ["#settings", "config"],
  ["#konfigurasi", "config"],
  ["#logs", "logs"],
  ["#log", "logs"],
  ["#laporan", "reports"],
  ["#reports", "reports"],
];
for (const [alias, expected] of aliasCases) {{
  assert.equal(parseHashRoute(alias), expected, `parseHashRoute(${{alias}})`);
  assert.equal(routeIdForSlug(alias), expected, `routeIdForSlug(${{alias}})`);
  assert.equal(routeIdForSlug(alias.slice(1)), expected, `routeIdForSlug(${{alias.slice(1)}})`);
}}

assert.ok(ROUTE_ALIASES["orang-dikenal"] === "people");

// Add-on passthrough
assert.equal(parseHashRoute("#addon/popup_tv"), "addon/popup_tv");
assert.equal(routeIdForSlug("addon/popup_tv"), "addon/popup_tv");
assert.equal(hashForRoute("addon/popup_tv", "en"), "#addon/popup_tv");
assert.equal(hashForRoute("addon/popup_tv", "id"), "#addon/popup_tv");

// Unknown slugs return null
for (const bad of ["#does-not-exist", "unknown-slug", "", "#"]) {{
  assert.equal(parseHashRoute(bad), null, `parseHashRoute(${{bad}}) should be null`);
  assert.equal(routeIdForSlug(bad), null, `routeIdForSlug(${{bad}}) should be null`);
}}
console.log("ROUTES_OK");
"""
    proc = subprocess.run(
        [node, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Node route test failed:\n{proc.stderr}\n{proc.stdout}"
    assert "ROUTES_OK" in proc.stdout


# ---------------------------------------------------------------------------
# 3. Frontend Phase 3C static audit & static serving
# ---------------------------------------------------------------------------


def test_frontend_phase3c_app_and_modal_wiring() -> None:
    app_js = (REAL_FRONTEND_DIR / "js" / "app.js").read_text(encoding="utf-8")
    assert 'from "./routes.js"' in app_js
    assert "parseHashRoute(" in app_js
    assert "hashForRoute(" in app_js
    assert "routeIdForSlug(" in app_js

    # Zero hardcoded Indonesian hash anchors in app.js, views/, components/.
    forbidden_hashes = (
        "#orang-dikenal",
        "#kejadian",
        "#tamu",
        "#ringkasan",
        "#kamera",
        "#laporan",
        "#konfigurasi",
    )
    targets = [
        REAL_FRONTEND_DIR / "js" / "app.js",
        *sorted((REAL_FRONTEND_DIR / "js" / "views").rglob("*.js")),
        *sorted((REAL_FRONTEND_DIR / "js" / "components").rglob("*.js")),
    ]
    for path in targets:
        content = path.read_text(encoding="utf-8")
        rel = path.relative_to(REPO_ROOT)
        for bad in forbidden_hashes:
            assert bad not in content, f"Hardcoded hash {bad!r} found in {rel}"

    modal_js = (REAL_FRONTEND_DIR / "js" / "components" / "eventModal.js").read_text(
        encoding="utf-8"
    )
    assert 'from "../routes.js"' in modal_js
    assert 'hashForRoute("strangers"' in modal_js
    assert "sc.linked === true" in modal_js
    for reason in (
        "too_small",
        "low_quality",
        "suggest",
        "known",
        "no_face",
        "not_clustered",
    ):
        assert f'case "{reason}":' in modal_js, f"Missing reason handler for {reason!r}"


def test_frontend_phase3c_locale_parity() -> None:
    locales_dir = REAL_FRONTEND_DIR / "js" / "locales"
    addons_dir = REAL_FRONTEND_DIR / "js" / "addons"

    for en_path, id_path in (
        (locales_dir / "en.js", locales_dir / "id.js"),
        (locales_dir / "config.en.js", locales_dir / "config.id.js"),
        (locales_dir / "overview.en.js", locales_dir / "overview.id.js"),
        (locales_dir / "camera.en.js", locales_dir / "camera.id.js"),
        (locales_dir / "people.en.js", locales_dir / "people.id.js"),
        (addons_dir / "popup_tv.en.js", addons_dir / "popup_tv.id.js"),
    ):
        en_keys = _parse_locale_keys(en_path)
        id_keys = _parse_locale_keys(id_path)
        assert en_keys, f"No keys parsed from {en_path.name}"
        assert en_keys == id_keys, (
            f"Locale mismatch in {en_path.name} vs {id_path.name}: "
            f"only_en={sorted(en_keys - id_keys)}, only_id={sorted(id_keys - en_keys)}"
        )


def test_frontend_phase3c_csp_node_check_and_routes_served(
    fixture_env: dict[str, Any],
) -> None:
    banned_strings = (
        "readonlyPill",
        "Read-Only Mode (Phase 1)",
        "Mode Baca-Saja (Fase 1)",
        "login-readonly-note",
    )
    allowed_ns = "http://www.w3.org/2000/svg"
    inner_html_re = re.compile(r"\.innerHTML\s*=")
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
        for banned in banned_strings:
            assert banned not in content, f"Deprecated string {banned!r} found in {rel}"
        assert not inner_html_re.search(content), f"innerHTML assignment found in {rel}"
        assert not external_attr_re.search(content), f"External src/href/url in {rel}"
        for match in raw_http_re.findall(content):
            assert match == allowed_ns, f"External URL {match!r} in {rel}"
        if file_path.suffix.lower() in {".html", ".svg"}:
            assert not inline_script_re.search(content), f"Inline <script> in {rel}"
            assert not inline_handler_re.search(content), f"Inline on*= in {rel}"

    node = shutil.which("node")
    assert node, "node is required to syntax-check frontend ES modules"
    js_files = sorted((REAL_FRONTEND_DIR / "js").rglob("*.js"))
    assert len(js_files) == 30
    assert any(p.name == "popup_targets_ui.js" for p in js_files)
    for js_file in js_files:
        proc = subprocess.run(
            [node, "--check", str(js_file)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"node --check failed for {js_file}: {proc.stderr}"

    with _build_client_with_env(
        fixture_env, {"CCTV_DASH_FRONTEND_DIR": str(REAL_FRONTEND_DIR)}
    ) as client:
        resp = client.get("/js/routes.js")
        assert resp.status_code == 200
        assert "parseHashRoute" in resp.text
