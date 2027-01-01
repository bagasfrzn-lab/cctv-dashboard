# Reference — Phase 2A Settings Store (editable subset, guarded)

Owner-approved plan: make a *safe subset* of settings editable from the dashboard, via a single settings file that `cctv-bot` and `cctv-motion` read at startup. Everything else stays read-only. All writes sit behind a feature flag, validation, audit log, backups, restart-with-healthcheck and automatic rollback. `bot.py` / `motion.py` defaults remain in code as fallback — invalid/missing settings file must NEVER prevent a service from starting.

## Settings store file (single source of truth)

Path: `/opt/cctv/.config/cctv/settings.json` (env `CCTV_SETTINGS_FILE` for services, `CCTV_DASH_SETTINGS_FILE` for dashboard). Created on first save; before that, bundled defaults apply.

```json
{
  "version": 1,
  "updated_at": "2026-12-31 18:55:00",
  "updated_by": "dashboard",
  "values": {"KNOWN_SIM": 0.52, "PERSIST_POLL": 10}
}
```
- `values` may contain any subset of editable keys; missing keys = code default.
- Services load via `/opt/cctv/cctv-settings/settings_loader.py` (implemented by operator on dell): env `CCTV_SETTINGS_SOURCE=file|code` (default `file`; `code` = ignore file → instant rollback to current behaviour). Invalid value/type/out-of-range → that key falls back to code default; unknown keys ignored; file error never crashes.
- Recommended rollback drill: set `CCTV_SETTINGS_SOURCE=code` in both units → restart → identical to pre-Phase-2A behavior.

## Editable keys (Phase 2A subset) + service + ranges

`bot` = applies after restarting `cctv-bot.service`; `motion` = `cctv-motion.service`.

### Bot keys (service `cctv-bot`)

| key | type | default | min–max step | cross-field |
|---|---|---|---|---|
| `KNOWN_SIM` | number | 0.50 | 0.35–0.85 / 0.01 | `SUGGEST_LOW <= KNOWN_SIM < AUTO_LEARN_SIM` |
| `KNOWN_MARGIN` | number | 0.12 | 0.05–0.30 / 0.01 | |
| `AUTO_LEARN_SIM` | number | 0.65 | 0.50–0.90 / 0.01 | `> KNOWN_SIM` |
| `AUTO_LEARN_MARGIN` | number | 0.15 | 0.05–0.30 / 0.01 | |
| `SUGGEST_LOW` | number | 0.40 | 0.30–0.60 / 0.01 | `<= KNOWN_SIM` |
| `SUGGEST_MARGIN` | number | 0.10 | 0.05–0.25 / 0.01 | |
| `AUTO_TEMPLATE_MAX` | count | 25 | 5–50 / 1 | |
| `UNKNOWN_REPEAT` | time | 120 | 30–600 / 10 | |
| `UNKNOWN_SCORE_JUMP` | number | 0.10 | 0.05–0.30 / 0.01 | |
| `KNOWN_REPEAT` | time | 300 | 60–900 / 30 | |
| `SUGGEST_REPEAT` | time | 300 | 60–900 / 30 | |
| `MAX_FACES_PER_WINDOW` | count | 5 | 1–10 / 1 | |

### Motion keys (service `cctv-motion`)

| key | type | default | min–max step | notes |
|---|---|---|---|---|
| `STILL_TIMEOUT_UNKNOWN` | time | 180 | 60–600 / 30 | |
| `STILL_TIMEOUT_KNOWN` | time | 600 | 120–1800 / 60 | must be >= `STILL_TIMEOUT_UNKNOWN` |
| `PERSIST_POLL` | time | 8 | 3–25 / 1 | |
| `PERSIST_EMPTY_STOP` | count | 2 | 1–5 / 1 | |
| `COOLDOWN` | time | 120 | 30–600 / 30 | |
| `POPUP_W` | count | 320 | 240–640 / 20 | |
| `POPUP_H` | count | 180 | 135–360 / 15 | |
| `POPUP_TITLE_SIZE` | count | 11 | 9–20 / 1 | |
| `POPUP_CORNER_RADIUS` | count | 12 | 0–24 / 1 | |
| `MIN_RATIO` | number | 0.006 | 0.002–0.050 / 0.001 | |
| `YOLO_CONF` | number | 0.35 | 0.20–0.60 / 0.05 | |
| `DEBOUNCE_FRAMES` | count | 2 | 1–5 / 1 | |

All other items in `settings-schema.md` (`ROI`, `CAPTURE_MODE`, `QUIET_HOURS`, `RETENTION_DAYS`, `STRANGER_RETENTION_DAYS`, `PRESENCE_LINGER`, `LIVE_YOLO_GAP`, `AUTOQ_*`, `TEMPLATE_DEDUPE_SIM`, etc.) remain **read-only** in Phase 2A (`editable: false`).

## Dashboard backend additions (worker T10)

Env (defaults):
- `CCTV_DASH_SETTINGS_FILE=/opt/cctv/.config/cctv/settings.json`
- `CCTV_DASH_SETTINGS_BACKUP_DIR=/opt/cctv/.config/cctv/settings.backups`
- `CCTV_DASH_SETTINGS_AUDIT_FILE=/opt/cctv/.config/cctv/settings_audit.jsonl`
- `CCTV_DASH_ALLOW_WRITES=0` (feature flag; `1` enables apply/rollback)

`app/settings_store.py` (new): load/save/validate/backups/audit/restart+healthcheck. Rules:
- Atomic write (`tmp` + `os.replace`), dir 0700, file 0600.
- Before every change: copy current settings file (or a marker `{"initial": true}` snapshot when none) to backup dir as `<UTC/WIB timestamp>_<id>.json`; keep last 10, prune older.
- Append audit JSONL entry: `{id, ts (WIB), actor:"dashboard", action:"apply"|"rollback", changes:[{key, old, new}], services:[...], result:"ok"|"rolled_back"|"failed", backup_id, note}`.
- Validation: keys must be in editable table; number/bool reject NaN/inf; ints coerced only if integer-valued; range check; cross-field checks; unknown/read-only keys → 400 with per-key errors `{"detail":"validation failed","errors":[{"key","error"}]}`.
- Apply flow: validate → backup → write → restart affected services (unique in order bot then motion) via `systemctl --user restart <unit>` (subprocess, shell=False, timeout 20 s; unit whitelist `cctv-bot.service`, `cctv-motion.service`) → wait health (up to 20 s: `systemctl --user is-active` active for ≥2 consecutive checks AND for `cctv-bot` `logs/status.json` mtime newer than before restart; for `cctv-motion` `logs/events.jsonl` mtime newer or `capture_open` after restart within timeout) → success audit `result:ok`.
- On any restart/health failure or exception: restore previous settings file (or delete if none existed before) → restart affected services again → audit `result:rolled_back`, respond HTTP 502 `{"detail":"apply failed; rolled back","errors":[...],"rolled_back":true}`.
- Rollback endpoint restores a chosen backup, restarts services, healthcheck, audit; same failure policy (restore pre-rollback state).
- Write actions require CSRF guard: mutating `/api/settings/*` requests must include header `X-CCTV-CSRF: 1` (frontend sets it) AND same-origin `Origin`/`Referer` host match when present; else 403. Feature flag off → 403 `{"detail":"settings writes disabled"}`.
- Tests must not touch real systemd/paths: use tmp dirs and dependency injection/fake runner (`CCTV_DASH_SETTINGS_TEST_*` or constructor injection) — no real service restarts in pytest.

Endpoints (auth required):

- `GET /api/settings/current` — existing shape plus:
  - top-level: `"writes_enabled": bool`, `"settings_file": path`, `"store_version": int|null`.
  - each `settings[]` item additionally: `"editable": bool`, `"service": "cctv-bot"|"cctv-motion"|null`, `"source": "default"|"file"`.
  - `current` reflects effective value (file override if valid else default).
- `GET /api/settings/history?limit=50` (new, auth) → `{"items":[audit entries newest first]}` (limit 1..200).
- `POST /api/settings/apply` (new, auth, CSRF, writes flag) body `{"changes":{"KEY":value,...}}` → 200 `{"ok":true,"changed":[...],"backup_id":"...","restarted":["cctv-bot.service"],"audit_id":"..."}`; 400 validation; 403 flag/CSRF; 502 rolled back.
- `POST /api/settings/rollback` body `{"backup_id":"..."}` → same success/error shape (action rollback); 404 unknown backup.

## Frontend changes (worker T11)

Config page (`config.js` + locale files):
- When item is editable (api `editable:true`) and page `writes_enabled` is true: range slider + numeric value input become **active** (two-way bound, clipped to min/max/step); a "Changed" badge on modified items; a sticky action bar appears when there are pending changes: "Preview & Apply" button.
- Apply flow: click → modal listing each change (label, old → new), the services that will restart (`cctv-bot.service` / `cctv-motion.service`), warning that capture is interrupted a few seconds; Confirm → `POST /api/settings/apply` with `X-CCTV-CSRF: 1` header; on success toast + reload settings; on validation error show per-field errors inline without closing modal; on 502 rolled-back show clear error toast/message; on 403 show "writes disabled" notice.
- When `writes_enabled` is false (default): behave exactly like Phase 1.1 read-only (sliders disabled, banner explains writes are disabled).
- New "History & rollback" section (collapsible) at bottom: list audit entries (ts, action, changed keys old→new, result, services) newest first; for entries with `backup_id` a "Rollback ke backup ini" (Rollback to this backup) button with confirm dialog → `POST /api/settings/rollback`.
- All new strings in `js/locales/config.en.js` + `config.id.js` (EN default, ID toggle). No hardcoded user text.
- CSRF header for mutating calls only.
- Mobile responsive; sliders usable on touch.

## QA (worker T12)

- Backend tests: loader-equivalent validation matrix (each key out-of-range/low/high/invalid type/unknown/readonly rejected), cross-field constraints, backup creation + prune (keep 10), audit file entries, writes flag off → 403, missing CSRF → 403, apply happy path with fake systemctl+status, health fail → auto rollback & 502, rollback happy path, history ordering/limit, auth 401 on new endpoints, existing Phase 1/1.1 tests unchanged.
- Frontend static checks: CSRF header present on write calls, i18n keys present both languages, no external URLs.
- Integration: apply on fixture settings path; GET current reflects file values & editable/service/source flags.
- Docs: update README env table; docs/05-qa.md Phase 2A section.
