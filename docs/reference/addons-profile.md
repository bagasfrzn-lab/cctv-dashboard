# Reference — Phase 2D: TV Popup add-on module + portable site profile

Two deliverables: (A) an **add-on "TV Popup"** (own backend module + frontend page + own config file, validated/audited) so popup look/position/timing/text is configurable; (B) a **site profile** (`~/.config/cctv/site.json`) removing hardcoded destinations/paths so the same dashboard + services can be deployed at a second home (parents) by editing config only. Backward compatible: if files are missing, all defaults equal today's behaviour.

## A. Popup config file — `/opt/cctv/.config/cctv/popup.json`

Env for dashboard `CCTV_DASH_POPUP_CONFIG_FILE`; env for services `CCTV_POPUP_CONFIG_FILE`. Atomic write (0600, dir 0700), backup last 5 (`popup.backups/`), audit `CCTV_DASH_POPUP_AUDIT_FILE` default `/opt/cctv/.config/cctv/popup_audit.jsonl`.

```json
{
  "version": 1,
  "updated_at": "2026-12-31 20:15:00",
  "enabled": true,
  "provider": {"type": "pipup", "base_url": "http://192.0.2.31:7979"},
  "layout": {
    "position": 0, "opacity": 0.6, "padding": 0, "animation": "slide_left",
    "cornerRadius": 12, "width": 320, "height": 180,
    "duration_s": 30, "titleSize": 11, "messageSize": 11,
    "titleColor": "", "messageColor": "", "backgroundColor": "",
    "dismiss_screensaver": true
  },
  "groups": {
    "keluarga":      {"enabled": true,  "mode": "once",    "duration_s": 30, "title_en": "Family detected",  "title_id": "Keluarga terdeteksi", "message_en": "", "message_id": ""},
    "teman":         {"enabled": true,  "mode": "once",    "duration_s": 30, "title_en": "Visitor detected", "title_id": "Tamu terdeteksi",     "message_en": "", "message_id": ""},
    "service":       {"enabled": true,  "mode": "once",    "duration_s": 30, "title_en": "Service detected", "title_id": "Petugas terdeteksi",  "message_en": "", "message_id": ""},
    "tidak_dikenal": {"enabled": true,  "mode": "persist", "duration_s": 0,  "title_en": "Unknown person",    "title_id": "Orang tidak dikenal", "message_en": "", "message_id": ""},
    "pengawasan":    {"enabled": true,  "mode": "persist", "duration_s": 0,  "title_en": "Security alert",    "title_id": "Peringatan keamanan", "message_en": "", "message_id": ""},
    "diabaikan":     {"enabled": false, "mode": "none",    "duration_s": 0,  "title_en": "", "title_id": "", "message_en": "", "message_id": ""}
  }
}
```

Rules:
- `mode` is fixed per group (`once` / `persist` / `none`, as in motion GROUPS) — UI shows it read-only; editable: `enabled`, `duration_s` (0–600; for `persist` forced 0), `title_*`, `message_*`.
- Templates: max 200 chars; allowed placeholders `{name}`, `{category}`, `{time}`, `{date}`, `{site}`; reject unknown `{...}` tokens → 400. Language chosen by site profile `site.language` (`en` default / `id`).
- Layout validation: `position` int 0–4 (0 top-right, 1 top-left, 2 bottom-right, 3 bottom-left, 4 center — PiPup enum); `opacity` 0.1–1.0; `padding` 0–64; `cornerRadius` 0–40; `width` 160–960; `height` 90–540; `duration_s` 0–600; `titleSize` 6–48; `messageSize` 0–36; colors `""` or `#RRGGBB`; `animation` one of `slide_left|slide_right|fade_in|none`; `dismiss_screensaver` bool.
- `provider.type` only `pipup`; `provider.base_url` must be `http://` or `https://` host[:port] (no userinfo/path/query) — validated.

### Motion side (implemented by operator on dell)
- `notify_popup(group, duration)` builds payload via new pure function `build_popup_payload(group, duration, name=None)` reading popup.json (mtime cache; fallback current fixed behaviour when missing/invalid):
  - Use `provider.base_url` for PiPup calls (`/notify`, `/cancel`, `/state`) instead of hardcoded `PIPUP`.
  - Payload keys: `id` (current POPUP_ID), `duration` (group `duration_s` for `once` if >0 else passed duration; `0` for persist), `position`, `opacity`, `padding`, `animation`, `titleSize`, `cornerRadius`, `dismissScreensaver`; optional `title`, `message`, `titleColor`, `messageColor`, `backgroundColor` (only if non-empty); `media.web {uri: <motion public base>/tv.html, width: layout.width, height: layout.height, muted: true}` — URI derived from site profile (`urls.motion`/`CCTV_PUBLIC_BASE` fallback current `http://192.0.2.13:8099`).
  - Title/message from group templates (site language) with placeholders replaced from the current visit state (name/category/time/date/site name); if group `enabled` false → don't notify (return "disabled").
  - Defaults when popup.json absent: current payload & titles exactly as today.
- Keep old settings keys (`POPUP_W/H`, `POPUP_TITLE_SIZE`, `POPUP_CORNER_RADIUS`) working as fallback; popup.json takes precedence when present.

### Dashboard backend add-on module (worker T21)
- Add-on registry: `app/addons/__init__.py` with `ADDONS = ["popup_tv"]` (env `CCTV_DASH_ADDONS`, default `popup_tv`; empty disables); `GET /api/addons` (auth) → `[{"id":"popup_tv","title_en":"TV Popup","title_id":"Popup TV","view":"popup_tv","icon":"tv"}]`.
- Env: `CCTV_DASH_POPUP_CONFIG_FILE`, `CCTV_DASH_POPUP_AUDIT_FILE`, `CCTV_DASH_POPUP_BACKUP_DIR` (default `/opt/cctv/.config/cctv/popup.backups`), `CCTV_DASH_ALLOW_ADDON_WRITES` (default **0**; reuse CSRF+origin guards; 403 `settings writes disabled`-style `{"detail":"addon writes disabled"}`).
- `GET /api/addons/popup_tv/config` → `{"writable": bool, "config": <effective merged config>, "defaults": <defaults>, "groups": [{"key","mode"}...]}`.
- `POST /api/addons/popup_tv/config` (auth + `X-CCTV-CSRF:1` + origin + flag) body = full config object (ignore unknown top-level keys? reject unknown keys with 400 errors list): validate all rules above; atomic write 0600; backup previous (keep 5); audit entry `{id, ts, action:"config_update", result:"ok", note}`; 400 `{"detail":"validation failed","errors":[{"field","error"}]}`; 200 `{"ok":true,"config":...}`.
- `POST /api/addons/popup_tv/preview` body `{"group":"teman","name":"Budi","language":"en","config?":{...}}` → returns `{"payload": {...PiPup payload...}, "notes": [...]}` with zero network calls and no PiPup traffic.
  - Optional `config` (Phase 5): full popup config draft object. When present (not `null`), it is validated via `validate_popup_config` and the payload is built from the validated draft without reading or modifying `popup.json`, backups, or audit logs. Invalid `config` → HTTP 400 `{"detail":"validation failed","errors":[{"field","error"}]}`.
  - Fallback: when `config` is omitted or `null`, the endpoint uses the **stored** effective config (`load_effective_popup_config`). 404 unknown group; if disabled group → `payload: null, notes:["disabled"]`. Auth required (`require_auth`); read-only.
- `POST /api/addons/popup_tv/test` (auth + `CCTV_DASH_ALLOW_ADDON_WRITES=1` + `X-CCTV-CSRF:1` + origin + 3 s cooldown) body `{"group":"teman","name":"Budi","language":"en","duration_s":8,"config?":{...}}` → sends a real short test popup (`id: "cctv-test"`, `duration_s` clamped 1–30) to PiPup and logs `test_popup` audit.
  - Optional `config` (Phase 5): validated the same way via `validate_popup_config`; invalid → HTTP 400 validation shape with nothing sent. Uses the validated draft's `provider.base_url` (with existing `_validate_base_url` rules) and draft payload fields without persisting `popup.json` or creating backups.
  - Fallback: when `config` is omitted or `null`, uses the stored effective config. Disabled group → 400; flag off → 403; missing/bad CSRF → 403; cooldown → 429.
- `GET /api/addons/popup_tv/audit?limit=50` → newest audit entries.
- `GET /api/addons/popup_tv/health` (auth required via `require_auth`, including `?fresh=1`/`?fresh=true`; read-only, no CSRF required):
  - Probes PiPup `GET {provider.base_url}/state` with timeout ≤ 2 s and summarizes the last 128 KB of `tv_events.jsonl`.
  - 10 s in-memory cache keyed by `base_url` (`cached: true` on hit, `cached: false` on live probe). Optional query `?fresh=1` (or `?fresh=true`) bypasses the cache read, performs a live probe, updates the cache, and returns `cached: false`.
  - Response fields:
    - `reachable`: `bool` (`false` on probe failure/timeout or invalid `provider.base_url`; always HTTP 200).
    - `screen_on`, `dreaming`, `visible`: `bool | null` from PiPup `/state` (`null` when unreachable).
    - `popup_id`: `str | null` from `lastPopup.id` or `popups[0].id`.
    - `checked_at`: site-local timestamp string of the probe.
    - `cached`: `bool` whether the probe result came from the 10 s cache.
    - `last_error`: `{"ts", "type", "message"} | null` — newest historical error from `tv_events.jsonl` (`tv_unreachable` or non-null `mediaError`), retained after recovery; for an invalid `provider.base_url`, synthesized with `type: "config_invalid"`.
    - `last_error_active`: `bool` — `true` iff `last_error` is non-null and no newer healthy `tv_state` event (`mediaError` null/absent) appears after it in `tv_events.jsonl` (also `true` for `config_invalid`); `false` when recovered or when no error exists.
    - `last_popup_at`: `str | null` — timestamp of the newest `popup_notify` event.
- Tests with tmp dirs (no network, no real PiPup): default config; validation matrix (ranges, bad colors, bad animation, unknown placeholder, bad URL, persist duration forced 0); save/backup/audit; flag off 403; CSRF 403; preview payload mapping for position/opacity/title/message/variables; addons list & registry env empty.

### Dashboard frontend add-on page (worker T22)
- Generic add-on loader: app.js fetches `/api/addons` after login; for each add-on dynamically loads locale `js/addons/<id>.en.js` / `.id.js` and view module `js/addons/<id>.js` (static `<script>` includes in index.html are acceptable alternative; document pattern in `src/frontend/README.md`); adds nav route with add-on title (localized) under a "Add-ons" section or after Kamera; unknown add-on id in API → skip with console warn.
- `popup_tv` page "TV Popup / Popup TV":
  1. **Preview visual**: TV mock panel (dark screen 16:9) mirroring PiPup v1.4.0 vertical layout (`popup_frame` then `popup_header`): DOM order places the media placeholder (`.addon-tv-overlay-media`, width 100%, `flex-shrink: 0`, inline `aspect-ratio: width / height`, labeled `media.web W×H`) **above** `.addon-tv-overlay-header` (title then message). `.addon-tv-overlay` uses `justify-content: flex-start` (no vertical centering) with height `auto`; overlay box width reflects media width + padding, positioned by `position` (top-right/top-left/bottom-right/bottom-left/center), opacity, corner radius, background color, and proportional title/message sizes. Updates live as form changes.
     - **Payload preview & TV test (Phase 5)**: `fetchPayloadPreview()` and `handleTestClick()` both include `config: buildPayloadConfig(state.draft)` so preview and test follow the unsaved draft without saving it. While the payload panel is open and a payload result exists, editing any draft field or preview control triggers a debounced auto-refresh (~280 ms, keeping the previous payload visible while loading and avoiding duplicate in-flight loops).
     - Phase 5 EN/ID copy keys in `popup_tv.en.js` / `popup_tv.id.js`: `addon.popup_tv.previewSubtitle` (mentions media frame above title/message like PiPup), `addon.popup_tv.payloadSubtitle` (payload rendered from current draft, no popup sent), `addon.popup_tv.payloadUnsavedHint` (preview/test use unsaved draft, do not auto-save; Save still required), and `addon.popup_tv.testConfirmBody` (test popup uses current draft/config + preview group/name without saving).
  2. **Provider/status**: enabled toggle, provider base_url (text), writable notice when addon writes disabled (form disabled).
  3. **Layout**: position select (5 options with labels), opacity slider 0.1–1.0, width/height, corner radius, padding, animation select, default duration, title size, message size, title/message/background color inputs (hex or empty), dismiss screensaver toggle.
  4. **Groups**: for each group key: mode badge (once/persist/none), enabled toggle, duration input (disabled for persist/none), title EN + title ID, message EN + message ID; placeholder help text (`{name} {category} {time} {date} {site}`).
  5. **Save**: validate client-side (mirror ranges) + server errors inline; confirm modal ("TV popup config applies to the next popup; motion picks it up within ~1 s; no service restart needed"); POST with CSRF; toast; audit history list below (last 20).
- **TV Health UI strip** (read-only, polls automatically):
  - Status badges (EN / ID keys in `popup_tv.en.js` and `popup_tv.id.js`): `addon.popup_tv.healthOnline` ("TV Online" / "TV Aktif"), `addon.popup_tv.healthStandby` ("TV Off / Dreaming" / "TV Mati / Screensaver"), `addon.popup_tv.healthOffline` ("PiPup unreachable" / "PiPup tidak terjangkau"), `addon.popup_tv.healthVisible` ("Popup visible" / "Popup terlihat"), `addon.popup_tv.healthCached` ("cached" / "cache").
  - When `reachable === false`, displays `addon.popup_tv.healthOfflineHint` ("The TV may still be on — the PiPup overlay service is not answering on port 7979." / "TV mungkin masih menyala — service overlay PiPup tidak menjawab di port 7979.").
  - Error banner (`addon.popup_tv.healthLastError`) is rendered **only when active** (`data.last_error && data.last_error_active !== false`), suppressing stale historical errors after a healthy `tv_state`.
  - **Refresh** button (`addon.popup_tv.healthRefresh` / `addon.popup_tv.healthRefreshing`) calls `api.addonPopupHealth({ fresh: true })` → `?fresh=1` to bypass the 10 s cache; automatic polling calls the default cached endpoint.
- All strings EN/ID; responsive; no external assets.

## B. Site profile — `/opt/cctv/.config/cctv/site.json`

Env `CCTV_SITE_CONFIG` (services & dashboard; default path). Precedence everywhere: **env var > site.json > built-in default (today's values)**. Missing file = current behaviour exactly.

```json
{
  "version": 1,
  "site": {
    "name": "Example Homelab",
    "subtitle_en": "Garage · Local",
    "subtitle_id": "Garasi · Lokal",
    "timezone": "Asia/Jakarta",
    "utc_offset_hours": 7,
    "language": "en"
  },
  "urls": {
    "motion": "http://192.0.2.13:8099",
    "snapshot": "http://192.0.2.13:8099/poster.jpg",
    "go2rtc": "http://192.0.2.13:1984",
    "pipup": "http://192.0.2.31:7979",
    "camera_onvif": "http://192.0.2.41:8000/onvif/",
    "camera_host": "192.0.2.41",
    "camera_rtsp_port": 8554
  },
  "telegram": {"chat_id": 0},
  "paths": {
    "config_dir": "/opt/cctv/.config/cctv",
    "bot_base": "/opt/cctv/cctv-bot",
    "motion_base": "/opt/cctv/cctv-motion"
  }
}
```
(derived paths: db=`<bot_base>/data/gallery.sqlite`, captures=`<bot_base>/data/captures`, logs=`<...>/logs`, state=`<motion_base>/state`, settings/camera/roi/popup/site files under `config_dir` unless explicitly present in `paths`.)

### Dashboard (worker T21)
- `app/site_profile.py`: load + validate JSON (bad/missing → `{}` + defaults, never crash); merge into `Settings` **before** env overrides: add fields `site_name`, `site_subtitle_en`, `site_subtitle_id`, `site_language` (en|id), `site_timezone`; paths/URLs default from profile (`urls.motion` → motion_url/snapshot/live_boxes; `urls.pipup`; `urls.camera_onvif`; `paths.bot_base`/`motion_base`/`config_dir` → db/logs/settings/camera/roi/popup files). Existing `CCTV_DASH_*` env vars still highest priority (tests keep working with env/tmp paths).
- `GET /api/site` (**public**, no secrets): `{"name": ..., "subtitle_en": ..., "subtitle_id": ..., "language": "en"}` from profile.
- Tests: temp site.json changes defaults (paths/URLs/branding); env overrides site; missing/bad file falls back; `/api/site` works unauthenticated and exposes only those keys.

## C. Phase 7 — Unified popup targets (config v2), probe API & per-target health

Canonical schema and contract: [`popup-targets.md`](popup-targets.md).

### Config v2 schema & v1→v2 migration
- `popup.json` uses `version: 2` and adds a `targets` array (1–16 entries) defining every popup target device (no hardcoded target IDs/IPs in code).
- Each target entry supports: `id` (`^[a-z0-9_][a-z0-9_-]{0,31}$`, unique), `name` (1–64 chars), `kind` (`"pipup"`), `enabled` (`bool`), `candidates` (1–8 `{url, media_base}` failover pairs using the existing HTTP/HTTPS base URL validator), `timeout_s` (`0.5–5.0`, default `1.5`), `allow_dreaming` (`bool`, default `false`), `wake_when_off` (`bool`, default `false`), `adb_serial` (`null` or `^[A-Za-z0-9._:\[\]-]{1,100}$`), and `appearance` (`null` or partial `{layout?, groups?}` overrides). Unknown keys/fields/types return HTTP 400 `{"detail":"validation failed","errors":[{"field","error"}]}`.
- **Effective appearance:** `effective_popup_config(cfg, target)` merges `appearance.layout` over base `layout` and `appearance.groups[key]` over base `groups[key]` (non-mutating; other groups inherit base). Both backend and `pipeline/popup_targets.py` implement identical merge semantics.
- **v1→v2 migration:** Legacy `popup.json` files without `targets` automatically synthesize a single default TV target in memory on `GET /api/addons/popup_tv/config`, validation, preview, and test:
  `id:"tv"`, `name:"TV"`, `kind:"pipup"`, `enabled:true`, `candidates:[{url: provider.base_url || settings.pipup_url, media_base: settings.motion_url}]`, `timeout_s:2.0`, `allow_dreaming:true`, `wake_when_off:false`, `adb_serial:null`, `appearance:null`.
  Explicit `POST /api/addons/popup_tv/config` persists `version: 2` with `targets`. Existing response keys (`writable`, `config`, `defaults`, `groups`) are unchanged; `config.targets` is added.

### Target Probe API (`POST /api/addons/popup_tv/targets/probe`)
- Implemented in `src/backend/app/addons/popup_probe.py`. Auth required (`require_auth`); read-only (zero writes to `popup.json`, backups, or audit logs); bounded timeouts.
- Body accepts **either** `{"target_id": "tv"}` **or** `{"candidates": [{"url", "media_base"}], "adb_serial?": "..."}` (400 if neither or both; 404 for unknown `target_id`; 400 validation error for invalid candidates/serial).
- Probes each candidate via `GET {url}/state` (timeout ≤ 2 s each) and selects the first HTTP 200 reachable candidate.
- Response keys: `probed_at`, `target_id`, `name`, `kind`, `candidates`, `selected_url`, `pipup`, `android`, `permissions`, `dependencies`, `raw` (`adb_error`, `adb_serial_used`, `adb_discovered`).
- **ADB read-only whitelist & security:** Optional, runs only when `adb_serial` is supplied and matches `ADB_SERIAL_RE` (`^[A-Za-z0-9._:\[\]-]{1,100}$`). Uses `CCTV_DASH_ADB_BIN` (default `/opt/cctv/.local/opt/platform-tools/adb`) with `subprocess.run(..., shell=False)` and fixed list arguments (no shell interpolation). Wireless serials containing `:` may trigger `adb connect <serial>` if `get-state` is not `device`; if that retry also fails, read-only `adb mdns services` auto-discovery runs (see Troubleshooting below). When authorized (`device`), only fixed read-only commands run (each ≤ 3 s, total budget ≤ 8 s): `getprop`, `wm size`, `wm density`, `dumpsys power`, `dumpsys package nl.rogro82.pipup`, `cmd appops get nl.rogro82.pipup SYSTEM_ALERT_WINDOW`, `settings get secure enabled_accessibility_services`, `dumpsys deviceidle whitelist`, and `ip -4 addr`. Failures never raise; they return `android: null` with bounded `raw.adb_error`.

### Troubleshooting — ADB wireless port rotation
- **Symptom:** Probe reports ADB unavailable (`device '<ip>:<port>' not found` / connection refused) even though Wireless Debugging is still ON (`adb_wifi_enabled=1`) on the device.
- **Cause:** Whenever `adbd` restarts (for example after screen lock, Wi-Fi power-save, or device reboot), Android assigns a new random TLS port (e.g. `192.0.2.23:46399` → `192.0.2.23:45945`). mDNS often advertises both the old stale entry and the new active port simultaneously, so probing only the stored `target.adb_serial` fails.
- **Probe auto-discovery (read-only):** When the initial `get-state` and `adb connect <serial>` retry fail for a `host:port` serial, `popup_probe.py` runs `adb mdns services` (bounded by the existing 8 s ADB budget), filters `_adb-tls-connect._tcp` entries matching the same host IP (excluding the failed serial and ignoring `_adb._tcp` / `_adb-tls-pairing._tcp`), and tries `connect` + `get-state` on each candidate in order. The first candidate reporting `device` is used for all subsequent read-only shell commands.
  - `raw.adb_serial_used`: the serial actually used (discovered `host:port` on success, original serial on failure, or `null` when no `adb_serial` is configured).
  - `raw.adb_discovered`: `true` when mDNS discovery found a different working port, otherwise `false`.
  - No config writes occur automatically; you can optionally update the target's `adb_serial` in the UI to match `raw.adb_serial_used` to avoid the initial retry delay.
- **AOSP wireless debugging behavior:**
  - Android automatically turns Wireless Debugging OFF only on Wi-Fi off, Wi-Fi disconnect, or BSSID change — not on screen lock alone.
  - `adb_allowed_connection_time` (default `604800000` ms / 7 days) controls the authorized key auto-revocation window, **not** port stability; it can be extended on the device if desired.
  - When the device is screen-off or locked, ADB being temporarily unavailable is expected behavior until it wakes.

### Per-target health (`GET /api/addons/popup_tv/health?target=<id>&fresh=1`)
- Auth required (including `?fresh=1`). Defaults to `tv` if present, else the first enabled target; unknown `target` returns 404.
- Uses a 10 s in-memory cache keyed **per target**; `?fresh=1` (or `?fresh=true`) bypasses the cache read and updates it.
- Retains all existing health fields (`reachable`, `screen_on`, `dreaming`, `visible`, `popup_id`, `checked_at`, `cached`, `last_error`, `last_error_active`, `last_popup_at`) and adds `target_id`, `target_name`, and `url`.
- Log summary semantics: `target_id == "tv"` keeps `tv_events.jsonl` semantics (Phase 4/5). Non-TV targets summarize `logs/popup_targets.jsonl` for that target: newest successful notify sets `last_popup_at`, newest error sets `last_error` (`type: "target_error"`), and `last_error_active` is `true` iff the newest entry for that target is an error.

### Preview & test with `target_id`
- `POST /api/addons/popup_tv/preview` and `/test` accept optional `target_id` (unknown → 404). The effective config uses the optional `config` draft if provided, otherwise the stored config; target appearance overrides are merged before building the payload.
- `/test` resolves candidate URLs for the target: single candidate sends directly; multiple candidates probe `/state` in order (≤ 2 s each) and send to the first reachable candidate (502 `{"detail":"PiPup unreachable"}` if none respond). Write flag (`CCTV_DASH_ALLOW_ADDON_WRITES`), CSRF, 3 s cooldown, duration clamp (1–30 s), and audit logging remain enforced; drafts are never persisted.

### Backward compatibility & pipeline
- Legacy v1 `popup.json` works seamlessly without manual edits via the synthesized TV target.
- Existing dashboard API endpoints and frontend calls without `target_id` / `?target=` continue to target TV (or the first enabled target) and ignore added response fields.
- On the pipeline side, `pipeline/popup_targets.py` (`load_targets_from_config`) prefers `popup.json` v2 `targets`, falls back to legacy `targets.json`, and finally to a single legacy TV target. `dispatch_notify` supports per-target `payload_builder` (for effective appearance overrides) and opt-in `wake_when_off` (`POST {url}/power?state=on`, poll `/state` up to 3 s; skip reason `wake_failed` if still unshowable).

### Services (implemented by operator on dell)
- `/opt/cctv/cctv-settings/site_profile.py` loader (same precedence); `motion.py` & `bot.py` load destinations/paths/timezone offset/site name/language from it with exact current defaults:
  - motion: `BASE`, `PIPUP`, `POSTER_URI`/tv.html URI (public base from `urls.motion`), `GROUP_FILE`/state, `ROI_FILE`, `GUARD_FILE`, `LIVE_BOXES_FILE`, `POPUP_CONFIG_FILE`, timezone offset (TZ), camera RTSP/ONVIF host/port from `urls.camera_host` etc (existing cred env files unchanged), site name/language for popup templates.
  - bot: `BASE`, `DB_PATH`, `CHAT_ID`, camera host/ONVIF/RTSP/go2rtc URLs, timezone offset, site name; BWS/token env paths unchanged.
- Second-site guide: `docs/DEPLOYMENT.md` (worker T23 writes, operator reviews): copy repo, create `site.json` from `docs/reference/examples/site.example.json`, `popup.json` optional, auth/camera credential env files, camera.json/roi.json optional, install venv + systemd units with same paths or customized `paths`, set flags; zero code edits required. Mention what stays manual (camera onboarding, PiPup TV app, Telegram bot token/chat id, BWS secrets).

## Frontend branding (worker T22)
- Fetch `/api/site` on boot (before login render and shell); use `name` as brand title and `subtitle_en/id` as brand subtitle (fallback existing `app.brandTitle`/"Garage · Local" strings if empty); default language from `site.language` when no `cctv_lang` in localStorage; login page shows site name. Do not expose other config.

## QA (worker T23)
- Backend: popup config validation/save/backup/audit/preview tests, addons registry tests, site profile tests; static checks (popup addon page & locales registered, CSRF on popup save, all new i18n keys in both languages); full pytest; `docs/05-qa.md` append Phase 2D; `docs/DEPLOYMENT.md` written; README env table updated.

## D. Phase 8 — General Popup dashboard UI

The Phase 8 UI replaces TV-specific labels with a general, data-driven **Popup** management interface backed by the Phase 7 config v2, probe, per-target health, and target-aware preview/test APIs.

### Metadata, route alias & backward compatibility
- Backend registry (`src/backend/app/addons/__init__.py`) keeps `id: "popup_tv"` and `view: "popup_tv"` while setting `title_en: "Popup"` and `title_id: "Popup"`.
- Hash routing (`src/frontend/js/routes.js`) adds the alias `addon/popup` resolving to canonical `addon/popup_tv` (case-insensitive, leading `#`/`/` stripped). The legacy route `addon/popup_tv` continues to work identically.
- No target IDs or device IPs are hardcoded in the frontend; all target cards and subpages are rendered dynamically from `config.targets`.
- Legacy v1 `popup.json` files continue to work via the backend's synthesized default target, and existing API calls without `target_id` / `?target=` still resolve to the default target.

### API client wiring (`src/frontend/js/api.js`)
- `api.addonPopupTargetProbe(payload)` — CSRF-protected `POST /api/addons/popup_tv/targets/probe` (read-only).
- `api.addonPopupHealth({ fresh = false, target = null })` — `GET /api/addons/popup_tv/health` with optional `?target=<id>` and `?fresh=1`.
- `api.addonPopupPreview(payload)` / `api.addonPopupTest(payload)` — forward optional `target_id` alongside `config` draft, `group`, `name`, and `language`.

### Targets overview & add-target wizard (`popup_tv.js`, `popup_targets_ui.js`)
- **Targets overview cards:** One card per entry in `state.draft.targets`, showing name, ID, kind badge, enabled badge, candidate count/URLs summary, and live status fetched from `/health?target=<id>` (online/standby/unreachable, screen on/off, dreaming, cached, checked time, last popup time). Cards expose **Configure** and **Info** buttons to open the target subpage, plus **Refresh status** and **Add target** actions.
- **Add-target wizard (`openAddTargetWizard`):** Modal collecting name, editable unique slug ID (auto-generated via `slugifyTargetId`), candidate rows (`url` + `media_base`, 1–8 failover entries validated as HTTP/HTTPS base URLs), `timeout_s` (0.5–5.0), `allow_dreaming`, `wake_when_off`, and optional `adb_serial`.
  - **Probe** calls `POST /api/addons/popup_tv/targets/probe` (read-only) and renders PiPup info, Android info, permissions summary, network candidate reachability, dependency checklist, and any bounded ADB error.
  - **Add to config** validates locally (rejecting duplicate IDs or invalid candidates inline) and appends the new target to `state.draft.targets`, marking the form dirty. Persistence still requires the existing **Save Configuration** confirm modal (write flag + CSRF + backup + audit).

### Target subpage (in-page state, 4 tabs)
Selecting a target opens `renderTargetSubpage` with a **Back to Targets** button, per-target health strip, target test action, and four tabs:
1. **Info & Dependencies (`info`):** Automatically probes the saved target via `POST /targets/probe` (with a **Probe device** refresh button and an unsaved-changes hint when candidates/`adb_serial` were edited). Displays dependency checklist badges (`ok` / `warn` / `missing` / `unknown`), candidate reachability, PiPup state/permissions, Android/device info, and bounded ADB diagnostics. Data-driven so unknown extra fields do not crash the UI.
2. **Connection (`connection`):** Edits target `name`, `enabled`, failover `candidates` rows (add/remove, LAN → Tailscale priority order), `timeout_s` (0.5–5.0 s), and optional `adb_serial`. All edits mutate `state.draft.targets` and mark the page dirty.
3. **Behavior (`behavior`):** Edits `allow_dreaming` (allow popups while dreaming/screensaver) and `wake_when_off` (when screen is off, call PiPup `/power?state=on` and re-check `/state` before sending the popup), with bilingual EN/ID explanations.
4. **Appearance (`appearance`):** Controls per-target appearance overrides (see below).

### Per-target appearance overrides & `mergeAppearance`
- Each target switches between:
  - **Use shared appearance** (`target.appearance = null`) — inherits all layout and per-group template settings from the shared Appearance sections on the main Popup page.
  - **Override for this target** (`target.appearance = { layout?: {...}, groups?: {...} }`) — edits partial overrides for layout fields (`position`, `opacity`, `padding`, `animation`, `cornerRadius`, `width`, `height`, `duration_s`, `titleSize`, `messageSize`, `titleColor`, `messageColor`, `backgroundColor`, `dismiss_screensaver`) and per-group fields (`enabled`, `mode` read-only, `duration_s`, `title_en`, `title_id`, `message_en`, `message_id`). Individual fields and groups can be reset to inherit shared defaults; switching back to **Use shared appearance** clears `target.appearance` to `null`.
- `mergeAppearance(baseCfg, target)` (in `popup_targets_ui.js`) mirrors backend `effective_popup_config(cfg, target)`: deep-clones `baseCfg` without mutating either input, applies `appearance.layout` over base `layout`, and merges each `appearance.groups[key]` over base `groups[key]` (forcing `duration_s: 0` for `persist`/`none` modes).
- Editing shared appearance updates inherited targets while overridden fields on customized targets remain preserved.

### Target-aware preview & test
- The 16:9 visual preview mock, JSON payload preview, and **Send test popup** actions all resolve the active target (`resolveActivePreviewTarget()`), apply `mergeAppearance(state.draft, activeTarget)`, and include `target_id` plus `config: buildPayloadConfig(state.draft)` in `/preview` and `/test` requests.
- Debounced auto-refresh while the payload panel is open is preserved. When no target is selected on the main page, preview/test fall back to the default target. The test confirmation modal explicitly names the target receiving the test popup.
- EN/ID copy maintains 100% key parity between `popup_tv.en.js` and `popup_tv.id.js`. All Phase 8 JS modules are strictly CSP-safe (no `innerHTML`/`outerHTML`/`document.write`, no external assets).
