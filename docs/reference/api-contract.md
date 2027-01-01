# Reference — Phase 1 API Contract (read-only)

Base: same origin as dashboard, prefix `/api`. JSON responses; timestamps are WIB `"YYYY-MM-DD HH:MM:SS"` strings as stored (no timezone conversion). Errors: HTTP 4xx/5xx `{"detail": "message"}`.

Auth: session cookie `cctv_session` (HttpOnly, SameSite=Strict, Path=/) set by login. Every `/api/*` except `GET /api/health` and `POST /api/login` returns **401** `{"detail":"not authenticated"}` when no valid session.

## Auth

- `POST /api/login` body `{"password": "..."}` → `204` + Set-Cookie; wrong → `401`; rate-limit ≥5/min/IP → `429`.
- `POST /api/logout` → `204`, clears cookie.
- `GET /api/me` → `200 {"authenticated": true, "user": "admin"}` (401 if not logged in).

## Health & status

- `GET /api/health` (no auth) → `200 {"status":"ok","time":"YYYY-MM-DD HH:MM:SS"}`.
- `GET /api/status` → `200`:
```json
{
  "generated_at": "2026-12-31 17:30:00",
  "services": [
    {"name": "cctv-bot.service", "active": true, "sub": "running"},
    {"name": "cctv-motion.service", "active": true, "sub": "running"},
    {"name": "cctv-go2rtc.service", "active": true, "sub": "running"},
    {"name": "cctv-bitrate-guard.timer", "active": true, "sub": "waiting"},
    {"name": "cctv-bot-backup.timer", "active": true, "sub": "waiting"}
  ],
  "host": {"load1": 0.8, "mem_used_pct": 25.0, "mem_avail_mb": 8500, "disk_free_gb": 68.0},
  "bot": { "...copy of status.json if readable, else null..." },
  "tv": {"reachable": true, "screenOn": true, "dreaming": false, "visible": false, "popupsShown": 129},
  "events_total": 152, "persons_total": 5, "faces_total": 39, "strangers_total": 16
}
```
All upstream failures degrade to null/false fields, never 500.

## Events

- `GET /api/events?from=&to=&status=&q=&limit=50&offset=0`
  - `from`/`to`: `YYYY-MM-DD HH:MM:SS` (inclusive; optional; default: last 7 days by `detected_at`).
  - `status`: `all` (default) | `known` (match_name not null) | `unknown` (match & suggest null) | `suggest` (suggest_name not null and match null) | `suppressed` (tg_status=suppressed) | `confirmed` (confirm_status=confirmed).
  - `q`: case-insensitive substring on `match_name` / `suggest_name` / `stranger_id` (`tamu-01`).
  - `limit` 1..200 (default 50), `offset` ≥0.
  - Response: `{"total": 152, "limit": 50, "offset": 0, "items": [EventSummary...]}` ordered by `id DESC`.
  - EventSummary: `{id, detected_at, visit_id, face_found(bool), match: {name, category, sim} | null, suggest: {name, sim} | null, confirm_status, enroll_status, tg_status, stranger_id, stranger_hits, quality: {score,px_h,frontal,sharp,conf} | null, has_photo, has_capture}` (never `embedding`).
- `GET /api/events/{id}` → full event detail: EventSummary + `attempt`, `tg_message_id`, `tg_sent_at`, `other_sim`, `photo_url` (`/api/events/{id}/photo` if file exists else null), `capture_url` (…/capture if exists else null), `captured_at`. 404 if not found.
- `GET /api/events/{id}/photo` → JPEG (`image/jpeg`), from `photo_path`; 404 if missing.
- `GET /api/events/{id}/capture` → JPEG from `capture_path`; 404 if missing.
  - Both validate file path is inside `CCTV_DASH_CAPTURES` (resolve/realpath); reject traversal; no caching headers needed.

## Persons

- `GET /api/persons` → `{"items":[{id, name, category, created_at, updated_at, face_count, last_seen, last_tg_sent_at}]}` ordered by name.
  - `face_count`: count faces; `last_seen`: max(events.detected_at) where match_person_id=id; `last_tg_sent_at`: max events.tg_sent_at for that person.
- `GET /api/persons/{id}` → `{person: {...}, faces:[{id, created_at, quality_score, event_id, event_detected_at, thumb_url}]}` (thumb_url `/api/faces/{id}/thumb`; faces ordered by id DESC). 404 if not found.
- `GET /api/faces/{face_id}/thumb` → JPEG from the linked event's `photo_path`; 404 if none.
- Never return `faces.embedding`.

## Strangers (unknown clusters)

- `GET /api/strangers?include_named=false` → `{"items":[{id, label:"tamu-03", hits, first_seen, last_seen, person_id, last_notified, quality_score, event_id, thumb_url}]}` ordered by last_seen DESC; default excludes rows with person_id set; `thumb_url` = `/api/strangers/{id}/photo` or null if no event photo.
- `GET /api/strangers/{id}/photo` → JPEG from linked event `photo_path`; 404 if none.

## Reports

- `GET /api/reports/summary?from=&to=` (default last 7 days, max 90 days):
```json
{
  "from": "...", "to": "...",
  "events": 152, "sent": 60, "suppressed": 80, "known": 40, "suggest": 10,
  "unknown": 60, "confirmed": 12, "enrolled": 15,
  "tv": {"notify_ok": 90, "notify_failed": 0, "cancels": 70, "first_frame_avg_ms": 950, "first_frame_samples": 40},
  "by_hour": [0,0,1,...24 ints],
  "by_day": [{"date":"2026-12-31","events":20,"sent":8,"suppressed":10,"known":4,"suggest":1,"unknown":8}]
}
```
  - `tv.*` aggregated from `tv_events.jsonl` within the range (`popup_notify` code==200 → notify_ok; other code or missing → notify_failed; `firstFrameMs` non-null from tv_state / popup records if present; if impossible use 0/null — document).
- `GET /api/reports/daily?days=14` → `{"days":[{date, events, sent, suppressed, known, suggest, unknown, confirmed, tv_notify_ok, tv_notify_failed, tv_first_frame_avg_ms}]}` (ascending by date, includes zero days).
- `GET /api/reports/tv?from=&to=&limit=50` → `{"notify_ok": n, "notify_failed": n, "recent":[tv_events lines of type popup_notify/cancel/tv_unreachable, newest first]}`.

## Logs

- `GET /api/logs/{source}?lines=200&q=&from=&to=`
  - `source` ∈ `service` (bot service.jsonl) | `motion` (motion events.jsonl) | `tv` (tv_events.jsonl) | `metrics` (metrics.csv) | `guard` (bitrate_guard.log text). Whitelist only; unknown → 404.
  - `lines` default 200, max 1000 (tail N lines). `q` case-insensitive substring filter. `from`/`to` optional WIB string prefilter (works for JSONL `ts` and metrics/guard `ts` prefix).
  - Response: `{"source": "tv", "lines": ["raw line", ...], "count": n, "truncated": bool}` (newest last for jsonl/csv; document order: chronological tail).
  - Do not follow symlinks outside configured log dirs; never serve arbitrary paths.

## TV & camera media (read-only proxies)

- `GET /api/tv/state` → `{"reachable": true, "screenOn": true, "dreaming": false, "visible": false, "popupsShown": 129, "device": {...}, "last_popup": {...subset or null}, "error": null}`; unreachable → `reachable:false,error:"..."` with 200. Timeout 2 s.
- `GET /api/snapshot.jpg` → bytes proxy of `CCTV_DASH_SNAPSHOT_URL` (default `http://192.0.2.13:8099/poster.jpg`), `image/jpeg`, `Cache-Control: no-store`; upstream failure → 502 JSON. (Optional Phase 1: `GET /api/live/mjpeg` streaming proxy to `.../mjpeg`; only if implemented safely with client-disconnect handling and auth; otherwise skip.)

## Config (read-only view)

- `GET /api/settings/current` → read-only effective settings snapshot (thresholds/timeouts/popup/quiet hours/retention/mode/sources) from a bundled JSON file `src/backend/config/current_settings.json` (values from `docs/reference/settings-reference.md`) — no live config file mutation. Response shape free but include `read_only: true` and `note`.

## Security requirements checklist

- Session required on all endpoints listed except `/api/health` + `/api/login`.
- Login rate limiting; constant-time password compare; session cookie secret from env.
- No embedding `BLOB` ever serialized; no secret/token in responses; logs responses filtered? (raw logs are exposed to authenticated admin only — acceptable, document).
- Path traversal impossible in photo/capture/thumb/log endpoints; only rows + configured roots.
- Security headers on all responses; CSP `default-src 'self'` (allow `img-src 'self' data: blob:` if needed; `style-src 'self' 'unsafe-inline'` allowed; no remote fonts/scripts).
- All upstream HTTP calls have explicit timeouts; failures degrade gracefully.
- Pagination limits enforced server-side; `limit` >200 clamped to 200.

---

# Phase 1.1 additions

## Live overlay (see `live-overlay.md`)

- `GET /api/live/mjpeg` (auth) — streaming proxy of `{CCTV_DASH_MOTION_URL}/mjpeg`, `multipart/x-mixed-replace; boundary=frame`, no buffering, 502 on upstream failure.
- `GET /api/live/boxes` (auth) — reads `CCTV_DASH_LIVE_BOXES` (default `/opt/cctv/cctv-motion/state/live_boxes.json`); returns `{"ts": number|null, "age_ms": number|null, "live": bool, "boxes": [{"x1","y1","x2","y2","score","in_roi","px_h"}], "motion_reachable": bool}`; stale >2500 ms → `live:false, boxes:[]`; throttled non-blocking ping to `{CCTV_DASH_MOTION_URL}/live?ttl=15` at most every 5 s while polled.
- New env: `CCTV_DASH_MOTION_URL` (default `http://192.0.2.13:8099`), `CCTV_DASH_LIVE_BOXES` (default `/opt/cctv/cctv-motion/state/live_boxes.json`).

## Settings schema

- `GET /api/settings/current` (auth) — keeps existing fields (`read_only:true`, `phase`, `snapshot_date`, `note`, ...) and adds `settings: [SettingItem...]` exactly as described in `settings-schema.md` (key, label_en/id, category, type, unit, min/max/step, default, current, description_en/id, effect_low_en/id, effect_high_en/id, restart_required, advanced; `options` for select; `value` for polygon). Never exposes secrets.

## Localisation

- Frontend i18n: default `en`, toggle `id`, persisted in `localStorage` key `cctv_lang`; raw API values/categories mapped for display only; backend error `detail` strings and raw log lines are not translated. No contract change to API.

---

# Phase 2A additions (guarded editable settings store)

See `settings-store.md` for the full spec. Summary of API changes:

- `GET /api/settings/current` gains top-level `writes_enabled`, `settings_file`, `store_version`; each item gains `editable`, `service`, `source` (`default`|`file`); `current` reflects the settings-file override when valid.
- `GET /api/settings/history?limit=50` — audit entries newest first `{items:[...]}`.
- `POST /api/settings/apply` — body `{"changes":{KEY:value}}`; requires auth + `X-CCTV-CSRF: 1` + env `CCTV_DASH_ALLOW_WRITES=1`; validates editable subset/ranges/cross-field; backups, atomic write, restarts `cctv-bot.service`/`cctv-motion.service` as needed with healthcheck; auto-rollback + 502 on failure. Success: `{"ok":true,"changed":[...],"backup_id","restarted":[...],"audit_id"}`. Errors: 400 `{"detail":"validation failed","errors":[{"key","error"}]}`, 403 disabled/CSRF, 502 rolled back.
- `POST /api/settings/rollback` — body `{"backup_id"}`; same guards; restores backup + restart + healthcheck; 404 unknown backup.
- New env: `CCTV_DASH_SETTINGS_FILE` (`/opt/cctv/.config/cctv/settings.json`), `CCTV_DASH_SETTINGS_BACKUP_DIR` (`/opt/cctv/.config/cctv/settings.backups`), `CCTV_DASH_SETTINGS_AUDIT_FILE` (`/opt/cctv/.config/cctv/settings_audit.jsonl`), `CCTV_DASH_ALLOW_WRITES` (default `0`).
- Settings file format: `{"version":1,"updated_at":"...","updated_by":"dashboard","values":{...}}`; services read via `/opt/cctv/cctv-settings/settings_loader.py` with `CCTV_SETTINGS_SOURCE=file|code` (default `file`; `code` = rollback to code defaults).

---

# Phase 3A additions (hardening & observability)

See `phase3-hardening.md` for the full frozen contract. All existing auth, CSRF (`X-CCTV-CSRF: 1` + same-origin), and write-flag guards are unchanged.

## Live visit status

- `GET /api/status/visit` (auth, read-only, no network calls) → `200`:
```json
{
  "active": true,
  "active_visit": 1798742061,
  "visit_started_at": "2027-01-01 01:34:21",
  "last_person_at": "2027-01-01 01:43:10",
  "last_person_age_s": 12.4,
  "group": "teman",
  "name": "Ken",
  "presence_active": true,
  "last_event_id": 226,
  "last_event_at": "2027-01-01 02:02:01",
  "last_event_age_s": 901.0,
  "stale_after_s": 600,
  "stuck_warning": true
}
```
  - Tail-reads up to 256 KB of `CCTV_DASH_MOTION_EVENTS` (`events.jsonl`), overlays `group`/`name` from `state/visit_group.json` when `visit` matches, reads `presence` from bot `status.json`, and queries the newest DB event read-only.
  - `stuck_warning` is `true` when `(active || presence_active)` and `last_event_age_s >= stale_after_s`.
  - `stale_after_s` comes from `CCTV_DASH_VISIT_STALE_SECONDS` (default `600`, clamped `60..86400`).
  - Missing or corrupt files return HTTP `200` with safe defaults (`active: false`, nulls), never `500`.

## TV Popup add-on health

- `GET /api/addons/popup_tv/health` (auth, read-only) → `200`:
```json
{
  "reachable": true,
  "screen_on": true,
  "dreaming": false,
  "visible": true,
  "popup_id": "cctv",
  "checked_at": "2027-01-01 02:50:00",
  "cached": false,
  "last_error": null,
  "last_popup_at": "2026-12-31 22:09:06"
}
```
  - Probes `{provider.base_url}/state` (timeout ≤ 2 s, cached in-process for 10 s).
  - Unreachable, timeout, or invalid provider config returns HTTP `200` with `reachable: false` (never `500`).
  - `last_error` (`{ts, type, message}` or `null`) and `last_popup_at` are extracted from the last 128 KB of `tv_events.jsonl`.

## Events `tg_reason` field

- `GET /api/events` (each item in `items`) and `GET /api/events/{id}` now include `tg_reason` (`string | null`).
  - When `events.tg_reason` exists (after applying `pipeline/migrations/phase3_tg_reason.sql`), suppressed rows return the exact reason code (e.g. `unknown_repeat_wait`, `unknown_burst_cap`, `suggest_repeat`, `known_repeat`, `stranger_repeat`, `no_face`) and sent rows return `null`.
  - When the column is absent (pre-migration DB), both endpoints detect this via `PRAGMA table_info(events)` and return HTTP `200` with `tg_reason: null`.

## Person edit/delete active-visit sync

- `PATCH /api/persons/{id}` and `DELETE /api/persons/{id}?confirm_name=...` include `visit_group_synced` (`bool`) in their `200` JSON response.
  - Edit during an active visit updates `state/visit_group.json` with `{visit, group, name, src: "match", fallback: false, ts}` and sets `visit_group_synced: true`.
  - Delete during an active visit writes an admin downgrade marker `{visit, group: "tidak_dikenal", name: null, src: "match", fallback: false, ts}` and sets `visit_group_synced: true`.
  - When no matching visit is active (or files are missing), no write occurs and `visit_group_synced: false`.

---

# Phase 3B additions (unknown / stranger reconciliation)

See `phase3b-unknown-reconcile.md` for the full frozen contract. All existing auth, CSRF (`X-CCTV-CSRF: 1` + same-origin), and `CCTV_DASH_ALLOW_PEOPLE_WRITES` guards are unchanged.

## `GET /api/strangers` defensive filter

- `GET /api/strangers?include_named=false` (default) excludes both clusters with `s.person_id IS NOT NULL` and stale clusters whose linked event is already a known/enrolled/confirmed identity (`enrolled_person_id IS NOT NULL`, `match_person_id IS NOT NULL`, `enroll_status = 'enrolled'`, or `confirm_status = 'confirmed'`).
- `include_named=true` returns all rows (existing shape and `last_seen DESC` ordering unchanged).

## `POST /api/events/{id}/confirm` reconciliation

- On normal confirm (existing person, new person, suggest/match default, and `force=true`), `reconcile_stranger_for_event(conn, event_id, pid)` updates `strangers.person_id` when `NULL` (never overwrites an existing non-null link).
- On the dashboard idempotency branch (`already: true`), `reconcile_stranger_for_event(conn, event_id, latest["person_id"])` runs **before** returning so stale clusters are repaired without creating duplicate `faces`/`event_actions`/audit entries. Response includes `"stranger_reconciled": bool`.
- Reject and ignore paths do **not** reconcile stranger clusters.

## `POST /api/strangers/{id}/promote` idempotency

- If `strangers.person_id` is already non-NULL: returns HTTP `200` `{"ok": true, "already": true, "reason": "already_promoted", "stranger_id", "event_id", "person_id", "person_name", "category", "handled_by": "dashboard", "handled_action": "promote_stranger", "handled_at"}` with zero DB/audit mutations.
- If the linked event's latest handled action has `actor == "dashboard"` and `force` is false: reconciles `strangers.person_id` when valid and returns HTTP `200` `{"ok": true, "already": true, "handled_by": "dashboard", "handled_action", "person_id", "person_name", "category", "face_id", "at", "event_id", "stranger_id"}` with zero duplicate faces/actions/audit entries.
- If the linked event's latest handled action has `actor == "telegram"` and `force` is false: preserves HTTP `409` conflict payload with no DB mutation.
- Normal promote and `force=true` return `"already": false` and reconcile `strangers.person_id`.

## `POST /api/persons/{id}/faces` reconciliation

- When enrolling a face template from an event, `reconcile_stranger_for_event(conn, event_id, person_id)` links any unlinked stranger cluster associated with that event.

---

# Phase 3C additions (event stranger-cluster explanation)

See `phase3c-ux-routes.md` for the full frozen contract. All existing auth guards and `GET /api/events/{id}` keys (`stranger_id`, `stranger_hits`, `match`, `suggest`, `actions`, `handled_by`, `handled_action`, `handled_at`, `tg_reason`) remain intact; `GET /api/events` list items are unchanged.

## `GET /api/events/{id}` additive `stranger_cluster` object

```json
"stranger_cluster": {
  "linked": false,
  "id": null,
  "label": null,
  "hits": null,
  "named": false,
  "reason": "too_small",
  "detail": "px_h 50.9 < 60.0",
  "thresholds": {
    "px_h_min": 60.0,
    "frontal_min": 0.5,
    "sharp_min": 0.5,
    "conf_min": 0.65
  }
}
```

### Reason precedence (deterministic, read-only)

1. `clustered` — `stranger_id` is non-NULL (`linked: true`, `id`, `label: "tamu-NN"`, `hits: stranger_hits`, `named: true` if linked `strangers.person_id IS NOT NULL`, `detail: null`).
2. `known` — `match_person_id` / `match_name` / `enrolled_person_id` is set or `enroll_status = 'enrolled'` (`detail: null`).
3. `suggest` — `suggest_name` or `suggest_person_id` is set (`detail: suggest_name` or `null`).
4. `no_face` — `face_found` is false (`detail: null`).
5. `too_small` — `quality.px_h` is missing or `< px_h_min` (`detail` lists all failed metrics vs minima, e.g. `"px_h 50.9 < 60.0"`).
6. `low_quality` — `quality` JSON is missing/malformed (`detail: "quality unavailable"`), or `px_h` passes while `frontal`, `sharp`, or `conf` is missing or below threshold (e.g. `"frontal 0.40 < 0.50, sharp 0.45 < 0.50"`).
7. `not_clustered` — all quality gates pass but `stranger_id` is `NULL` (`detail: null`).

### Threshold environment variables

| Variable | Default | Bounds | Notes |
|---|---|---|---|
| `CCTV_DASH_STRANGER_MIN_PX` | `60.0` | `1.0..1000.0` | Minimum face pixel height (`px_h`); invalid values fall back to default |
| `CCTV_DASH_STRANGER_MIN_FRONTAL` | `0.50` | `0.0..1.0` | Minimum frontal score; invalid values fall back to default |
| `CCTV_DASH_STRANGER_MIN_SHARP` | `0.50` | `0.0..1.0` | Minimum sharpness score; invalid values fall back to default |
| `CCTV_DASH_STRANGER_MIN_CONF` | `0.65` | `0.0..1.0` | Minimum detection confidence; invalid values fall back to default |
