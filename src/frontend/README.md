# CCTV Dashboard Frontend (Bilingual EN/ID)

Pure static HTML, CSS, and vanilla ES modules served directly by FastAPI from `src/frontend/`.
No npm, build step, external CDNs, Google Fonts, or third-party chart libraries are used.
UI copy is **bilingual** (**English default**, **Indonesian** toggle); source code and documentation are in **English**.

## File Structure

```text
src/frontend/
├── index.html                  # SPA shell (links app.css, config.css, live.css)
├── assets/
│   └── favicon.svg             # Local SVG favicon
├── css/
│   ├── app.css                 # Dark-first responsive stylesheet (mobile ~390px, desktop ~1440px)
│   ├── config.css              # Config view styles (T7)
│   ├── live.css                # Overview live view styles (T8)
│   ├── camera.css              # Camera view styles (Phase 2B/2C)
│   └── addons.css              # Add-on & TV Popup styles (Phase 2D)
└── js/
    ├── app.js                  # Session bootstrap, site branding, add-on loader, hash router, shell
    ├── addons/
    │   ├── popup_tv.js         # TV Popup add-on view (Phase 2D)
    │   ├── popup_tv.en.js      # TV Popup English locale dictionary
    │   └── popup_tv.id.js      # TV Popup Indonesian locale dictionary
    ├── api.js                  # Same-origin fetch wrapper & global 401 handler
    ├── dom.js                  # Safe DOM builder (textContent, no raw innerHTML) & formatters
    ├── i18n.js                 # Bilingual ES-module loader (EN default / ID)
    ├── icons.js                # Local SVG icon factory via createElementNS
    ├── routes.js               # Pure language-aware hash route module (zero DOM/i18n imports)
    ├── locales/
    │   ├── en.js               # Core English dictionary
    │   ├── id.js               # Core Indonesian dictionary
    │   ├── config.en.js        # Per-view English extensions for Config (owned by T7)
    │   ├── config.id.js        # Per-view Indonesian extensions for Config (owned by T7)
    │   ├── overview.en.js      # Per-view English extensions for Overview (owned by T8)
    │   └── overview.id.js      # Per-view Indonesian extensions for Overview (owned by T8)
    ├── components/
    │   └── eventModal.js       # Read-only event detail modal
    └── views/
        ├── login.js            # Login form (includes EN | ID toggle)
        ├── overview.js         # Overview / Ringkasan
        ├── events.js           # Events / Kejadian
        ├── people.js           # People / Orang Dikenal
        ├── strangers.js        # Unknown / Tamu
        ├── reports.js          # Reports / Laporan
        ├── logs.js             # Logs / Log (raw lines never translated)
        └── config.js           # Config / Konfigurasi (read-only)
```

## i18n Contract (for T7 & T8)

- **Loader**: `src/frontend/js/i18n.js`
- **Core dictionaries**: `locales/en.js` (default) and `locales/id.js`
- **Per-view extensions (auto-merged at load time)**:
  - T7 adds Config keys exclusively to `locales/config.en.js` and `locales/config.id.js`.
  - T8 adds Overview/Live keys exclusively to `locales/overview.en.js` and `locales/overview.id.js`.
  - `i18n.js` merges `{ ...coreEn, ...configEn, ...overviewEn }` and `{ ...coreId, ...configId, ...overviewId }`.
  - Do **not** edit `locales/en.js` or `locales/id.js` from T7/T8 unless required; keep parallel edits conflict-free.
- **Persistence**: `localStorage` key `cctv_lang` (`"en"` or `"id"`, defaults to `"en"` when unset or when storage is unavailable).
- **Exports**:
  - `SUPPORTED_LANGS = ["en", "id"]`
  - `DEFAULT_LANG = "en"`
  - `STORAGE_KEY = "cctv_lang"`
  - `registerLocale(lang, dict)` — runtime merge helper
  - `getLang()` — reads and validates active language
  - `setLang(lang)` — persists language, updates `document.documentElement.lang`, notifies subscribers
  - `t(key, vars = {})` — active language lookup with fallback to English then key; supports `{var}` interpolation
  - `categoryLabel(category)` — maps raw API category values (`keluarga`, `teman`, `service`, `pengawasan`, `diabaikan`, `tidak_dikenal`) to localised labels while keeping raw values for logic
  - `formatNumber(val, digits = 0)` — formats numbers via `en-US` or `id-ID`
  - `onLangChange(listener)` — subscribe/unsubscribe for reactive UI updates
  - `langToggleControl()` — reusable accessible **EN | ID** segmented toggle control (rendered on both topbar and Login card)
- **Untranslated content**: raw log lines (`logs.js`), raw config keys (`config.js`), and backend API error `detail` strings (`api.js`).

## View Lifecycle Cleanup Hook (`app.js`)

For views that start timers, polling, or listeners (such as T8's live overlay polling in `overview.js`):

- A view's `render(container, ctx)` function may return a cleanup function `() => void` (either directly or resolved from its returned `Promise`).
- `app.js` stores the active view's cleanup callback and calls it automatically:
  1. Before rendering the next route in `navigate()`.
  2. Before re-rendering the active view on language toggle (`onLangChange`).
  3. On logout or session expiry (`showLogin()`).
- If an async view finishes resolving after the user already navigated away or logged out, `app.js` immediately invokes the stale cleanup function.

## CSS Extension Files

`index.html` pre-links two placeholder stylesheets right after `/css/app.css` so T7 and T8 can style independently without merge conflicts:

- `/css/config.css` (T7)
- `/css/live.css` (T8)

## View-to-API Mapping

| View | Route Hash (EN / ID) | API Endpoints |
|---|---|---|
| Login | (unauthenticated) | `GET /api/me`, `POST /api/login`, `POST /api/logout` |
| Overview / Ringkasan | `#overview` / `#ringkasan` | `GET /api/status`, `GET /api/status/visit`, `GET /api/events?limit=10`, `GET /api/snapshot.jpg?t=<ts>` |
| Events / Kejadian | `#events` / `#kejadian` | `GET /api/events`, `GET /api/events/{id}`, `GET /api/events/{id}/photo`, `GET /api/events/{id}/capture`, `POST /api/events/{id}/confirm`, `POST /api/events/{id}/reject`, `POST /api/events/{id}/ignore` |
| People / Orang Dikenal | `#people` / `#orang-dikenal` | `GET /api/persons`, `GET /api/persons/{id}`, `GET /api/faces/{id}/thumb`, `POST /api/persons`, `PATCH /api/persons/{id}`, `DELETE /api/persons/{id}?confirm_name=...`, `DELETE /api/faces/{id}`, `POST /api/persons/{id}/faces` |
| Unknown / Tamu | `#unknown` / `#tamu` | `GET /api/strangers?include_named=...`, `GET /api/strangers/{id}/photo`, `POST /api/strangers/{id}/promote` |
| Camera / Kamera | `#camera` / `#kamera` | `GET /api/live/mjpeg`, `GET /api/snapshot.jpg`, `GET /api/camera/info`, `GET /api/camera/roi`, `POST /api/camera/roi`, `GET /api/camera/audit`, `POST /api/camera/ptz/move`, `POST /api/camera/ptz/stop`, `POST /api/camera/ptz/home`, `POST /api/camera/guard/settings`, `POST /api/camera/ptz/preset/goto`, `POST /api/camera/ptz/preset/save`, `POST /api/camera/ptz/preset/delete`, `POST /api/camera/settings/encoder`, `POST /api/camera/settings/imaging` |
| Reports / Laporan | `#reports` / `#laporan` | `GET /api/reports/summary`, `GET /api/reports/daily?days=14`, `GET /api/reports/tv` |
| Logs / Log | `#logs` / `#log` | `GET /api/logs/{source}` (`service`, `motion`, `tv`, `metrics`, `guard`) |
| Config / Konfigurasi | `#config` / `#konfigurasi` | `GET /api/settings/current`, `GET /api/settings/history?limit=50`, `POST /api/settings/apply`, `POST /api/settings/rollback` |
| TV Popup / Popup TV (add-on) | `#addon/popup_tv` (`#popup_tv`) | `GET /api/addons`, `GET /api/addons/popup_tv/config`, `GET /api/addons/popup_tv/health`, `POST /api/addons/popup_tv/config`, `POST /api/addons/popup_tv/preview`, `GET /api/addons/popup_tv/audit?limit=20` |

All API requests use `credentials: "same-origin"`. Any `401` response clears UI state and returns to the Login view.

## Phase 3C — Language-Aware Hash Routes & EventModal `stranger_cluster` Explanation (T34)

- **Pure route module (`js/routes.js`)**: Zero DOM or `i18n.js` imports (importable directly from Node). Exports `CORE_ROUTE_IDS`, `ROUTE_SLUGS`, `ROUTE_ALIASES`, `slugForRoute(routeId, lang)`, `routeIdForSlug(slug)`, `hashForRoute(routeId, lang)`, and `parseHashRoute(hash)`. Accepts all EN, ID, and legacy aliases (`#ringkasan`, `#kamera`, `#kejadian`, `#orang-dikenal`, `#people-known`, `#tamu`, `#strangers`, `#laporan`, `#log`, `#settings`, `#konfigurasi`) plus `#addon/<id>` passthrough.
- **Language-aware hash wiring (`js/app.js`, `js/views/strangers.js`)**: Core routes use canonical IDs (`overview`, `camera`, `events`, `people`, `strangers`, `reports`, `logs`, `config`). `navigate()`, `onLangChange`, and `hashchange` normalize any legacy/localized alias to the active language slug via `history.replaceState` without double renders. Switching **EN ↔ ID** rewrites the URL hash in place (e.g. `#events` ↔ `#kejadian`) without leaving the current view. Hardcoded `#orang-dikenal` links are replaced with `hashForRoute("people", getLang())`.
- **EventModal `stranger_cluster` explanation (`components/eventModal.js`)**: Uses `ev.stranger_cluster` (with graceful fallback to legacy `ev.stranger_id` / `ev.stranger_hits`):
  - `linked === true`: displays `tamu-NN (Nx)` plus an **Open Unknown / Buka Tamu** link (`hashForRoute("strangers", getLang())`) when `named === false`, or a muted **Already linked to a known person / Sudah ditautkan ke orang dikenal** note when `named === true`.
  - `linked === false`: displays `—` plus a localized reason chip for `too_small`, `low_quality`, `suggest`, `known`, `no_face`, `not_clustered`, and fallback, omitting empty `detail` values cleanly.
  - Muted help line below the row explains that Unknown only stores quality-gated `tamu-NN` clusters (interpolating `sc.thresholds` when present, defaulting to `60 px`, `frontal >= 0.50`, `sharp >= 0.50`, `conf >= 0.65`) while unclustered unknown events can still be confirmed from the modal.
  - All new keys live in both `locales/en.js` and `locales/id.js` with 100% key parity.

## Phase 3B — Unknown Reconciliation UI (T31)

- **Promote `already` toast & reload (`views/strangers.js`)**: When `POST /api/strangers/{id}/promote` returns `already: true`, a warning toast is rendered using `p2b.strangers.promoteAlready` (`{label}`, `{name}`, `{action}`, `{at}` with safe fallbacks so `undefined` is never shown), followed by `await load()` so reconciled/excluded cards disappear immediately. Normal promote success also guards optional `res.template`.
- **Unknown view refresh safety (`views/strangers.js`)**: `load()` uses a sequence guard (`loadSeq`) to avoid stale overlapping renders, keeps `onUpdated: load` for `openEventModal`, and refreshes on `visibilitychange` / `window.focus` (throttled to ≥ 5 s) with full listener cleanup on unmount.
- **EventModal dashboard-handled clarity (`components/eventModal.js`)**: `handledBadge()` displays the handled actor, action, timestamp, and resolved person name when `ev.handled_by === "dashboard"`; confirm/reject/ignore `already: true` responses keep the localized warning toast (guarding `res.at || res.handled_at`) and always invoke `onUpdated()` so Unknown reloads after reconciliation.

## Phase 3A — Overview Live-Visit Banner & TV Popup Health (T25)

- **Events suppression reason badge (T27)**: Maps `ev.tg_reason` (`unknown_repeat_wait`, `unknown_burst_cap`, `unknown_lowq_repeat`, `suggest_repeat`, `known_repeat`, `stranger_repeat`, `no_face`, plus generic `Reason: {code}` / `Alasan: {code}` fallback for unknown codes) to localized EN/ID chips with tooltips in `views/events.js` and `components/eventModal.js` (suppressed when `null`/absent or when `tg_status === "sent"` with `tg_reason === "sent"`). Keys live in `locales/en.js` and `locales/id.js`.
- **Overview live-visit banner (`views/overview.js`)**: Polls `GET /api/status/visit` every 15 s while visible (paused on `document.hidden`, stopped on view cleanup). Displays a compact active-visit chip (localized group + name + visit ID + `last_person_age_s`) when `active === true`, and an amber warning banner when `stuck_warning === true` (`Math.floor(last_event_age_s / 60)` min). Stays hidden when inactive or on fetch error. Strings live in `locales/overview.{en,id}.js` and styles in `css/app.css`.
- **TV Popup health strip (`addons/popup_tv.js`)**: Polls `GET /api/addons/popup_tv/health` every 15 s while visible (paused on `document.hidden`, stopped on unmount) with a manual **Refresh** button. Works in read-only mode (`writable === false`, zero writes). Renders status pill (`TV Online` / `TV Off / Dreaming` / `TV Offline`, plus visible badge when `visible === true`), `last_popup_at`, `checked_at` (with cached indicator when `cached === true`), and `last_error` (`type`, `message`, `ts`) when present. Strings live in `addons/popup_tv.{en,id}.js` and styles in `css/addons.css`.

## Phase 2D — Site Branding & Generic Add-on Loader

- **Site branding & default language**: Before rendering the login screen or authenticated shell, `app.js` calls the public `GET /api/site` endpoint (fail-safe fallback to built-in `app.brandTitle` / `app.brandSub` defaults). `site.name` sets the sidebar heading, document title, and login page heading; `site.subtitle_en` / `site.subtitle_id` sets the subtitle matching the active language. `site.language` (`"en"` or `"id"`) is applied as the default language **only** when `localStorage.getItem("cctv_lang")` is unset so user choice always wins.
- **Generic add-on loader contract**: After authentication, `app.js` fetches `GET /api/addons` and, for each enabled entry `{ id, title_en, title_id, view, icon }`:
  1. Validates `id` against `/^[a-z0-9_]+$/` (unsafe or unknown IDs are skipped with `console.warn`).
  2. Dynamically imports `./addons/${id}.en.js`, `./addons/${id}.id.js` (merged into `i18n.js` via `registerLocale("en" | "id", mod.default)`), and `./addons/${id}.js` (expects a named `renderAddon(container, ctx)` or default function export).
  3. Registers hash routes `#addon/${id}` and `#${id}` under the sidebar **Add-ons / Add-on** section, displaying the localized title and `icon(addon.icon || "tv", 17)`.
  4. Waits for `loadAddons()` before resolving the initial route on reload/login so direct deep links (e.g. `#addon/popup_tv` or `#popup_tv`) resolve cleanly without falling back to Overview.
  5. Gracefully skips any add-on whose module import fails so the core dashboard shell keeps working.
- **TV Popup add-on (`js/addons/popup_tv.js`)**: Provides a read-only banner and disabled inputs when `writable === false` (preview remains active), a live reactive 16:9 TV mock screen, a collapsible JSON payload preview calling `POST /api/addons/popup_tv/preview`, provider/layout/per-group forms with client- and server-side validation, a save confirmation modal noting motion's ~1 s pickup with no restart, CSRF-guarded saves via `postWithCsrf(...)`, and the last 20 audit entries. All UI strings live in `popup_tv.en.js` and `popup_tv.id.js` with 100% key parity; styles live in `css/addons.css`.

## Phase 2C — Camera Live Preview, ROI Editor, Presets Delete, Auto-return & Dynamic Mode Badge

- **Dynamic mode badge**: The app shell (`app.js` topbar + sidebar) replaces the legacy static Phase 1 read-only pill with a dynamic badge driven by `GET /api/settings/current` → `writes_enabled` (`Write enabled` / `Mode tulis aktif` when `true`, `Read-only` / `Baca-saja` when `false`). While loading or on fetch failure, the badge stays hidden. The login screen displays a neutral tagline (`Private local CCTV dashboard` / `Dashboard CCTV lokal privat`).
- **Live Preview + ROI Overlay**: The Camera view mounts a persistent 16:9 `<img src="/api/live/mjpeg">` (aborting `src` on unmount to prevent lingering sockets) with `onerror` fallback to `/api/snapshot.jpg` + retry button, and an `<svg viewBox="0 0 1 1" preserveAspectRatio="none">` ROI overlay loaded from `GET /api/camera/roi`.
- **Interactive ROI Editor**: When camera control `writes_enabled === true`, users can drag vertices via Pointer Events (mouse + touch, `touch-action: none`), insert vertices along edge midpoints (up to 8), remove selected vertices (down to 3), reset to default, and save via `POST /api/camera/roi` after confirmation modal warning.
- **Presets Manager & Auto-return**: Non-Home presets include a delete button with confirmation dialog (`POST /api/camera/ptz/preset/delete`); Home delete is disabled with tooltip. Saving a preset cancels pending auto-return so the camera stays put. The **Auto-return to Home** toggle calls `POST /api/camera/guard/settings`, and the active guard banner always offers a **Return to Home** button (`POST /api/camera/ptz/home`).
- **CSRF**: All new mutating camera helpers in `src/frontend/js/api.js` route through `postWithCsrf(...)` (`X-CCTV-CSRF: 1`).

## Phase 2B — Guarded People, Events & Unknown Management

- **Locale registration without editing `i18n.js`**: Phase 2B strings live in `src/frontend/js/locales/people.en.js` (EN default) and `src/frontend/js/locales/people.id.js` (ID) with 100% key parity. Each consumer module (`views/people.js`, `views/events.js`, `views/strangers.js`, `components/eventModal.js`) calls `registerLocale("en", peopleEn)` and `registerLocale("id", peopleId)`.
- **Read-only fallback (`writes_enabled`)**: When `writes_enabled` is `false` or absent from `/api/persons`, `/api/events/{id}`, or `/api/strangers`, mutation buttons are hidden and the UI keeps its Phase 1.1 read-only behavior with a read-only badge.
- **CSRF header on ALL mutations**: `src/frontend/js/api.js` exposes `postWithCsrf`, `patchWithCsrf`, and `deleteWithCsrf`, attaching `X-CCTV-CSRF: 1` on every `POST`, `PATCH`, and `DELETE` call for gallery/people/events/strangers and settings writes — never on `GET` requests.
- **Telegram conflict UX**: When an event was handled via Telegram (`ev.handled_by === "telegram"` or HTTP `409` with `handled_by: "telegram"`), an amber conflict banner shows the prior decision and provides an explicit **Override Telegram decision (force)** checkbox to resubmit with `force: true`.
- **Audit endpoint**: `api.dashboardAudit(limit = 50)` wraps `GET /api/audit?limit=...`. Event detail modals always render `ev.handled_by` badges and the newest 10 `ev.actions` entries when present.

## Phase 2A — Guarded Settings Editing & CSRF

- **Read-only fallback (`writes_enabled`)**: When `GET /api/settings/current` returns `writes_enabled: false` (or omits it), the Config page stays 100% read-only (all sliders/inputs disabled, no sticky action bar, no rollback buttons, banner states writes are disabled).
- **Editable subset**: Even when `writes_enabled: true`, only items with `editable: true` render active two-way bound range sliders and numeric inputs. Non-editable items (`editable: false`, such as `ROI`, `CAPTURE_MODE`, `QUIET_HOURS`, `RETENTION_DAYS`) remain strictly disabled with a read-only note.
- **CSRF header**: `src/frontend/js/api.js` exposes `postWithCsrf(path, body)` which attaches `X-CCTV-CSRF: 1` **only** to mutating settings calls (`POST /api/settings/apply`, `POST /api/settings/rollback`). GET requests and auth calls never send this header.
- **Apply & History flow**:
  - Pending changes display a "Changed" badge, reset-field button, and a sticky bottom bar listing pending count and affected services (`cctv-bot.service`, `cctv-motion.service`).
  - Clicking **Preview & Apply** opens an accessible modal (`role="dialog"`, `aria-modal="true"`) showing `old → new` values and a restart interruption warning.
  - `400` validation errors keep the modal open and render per-key `err.data.errors` inline (also highlighting affected fields). `502` responses show a rolled-back error notice and reload settings and history.
  - The collapsible **History & Rollback** section at the bottom loads `GET /api/settings/history?limit=50` (handling `404`/empty gracefully) and renders newest-first audit entries with a confirmation dialog for **Rollback to this backup**.

## CSP & Security Compliance

The backend enforces:

```text
default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; script-src 'self'
```

- Zero inline `<script>` tags and zero inline `on*=` attributes in HTML.
- Zero external URLs (`http://`, `https://`, protocol-relative `//`) in HTML, CSS, or JS (only the `http://www.w3.org/2000/svg` namespace).
- DOM nodes are constructed via `document.createElement` / `document.createElementNS` and `textContent` — never raw `innerHTML` with API strings.
- Strictly read-only: no create/edit/delete/enroll/confirm/restart/popup controls.

## Smoke Check (No Build / No Browser Framework)

From repo root:

1. Check ES module syntax:
   ```bash
   for f in $(find src/frontend/js -name '*.js'); do node --check "$f"; done
   ```
2. Check EN/ID key parity:
   ```bash
   node --input-type=module -e '
     import en from "./src/frontend/js/locales/en.js";
     import id from "./src/frontend/js/locales/id.js";
     const ke = Object.keys(en).sort(), ki = Object.keys(id).sort();
     console.log("en:", ke.length, "id:", ki.length, "missingInId:", ke.filter(k => !(k in id)), "missingInEn:", ki.filter(k => !(k in en)));
   '
   ```
3. Run backend tests (includes static security audit and asset 200 checks):
   ```bash
   cd src/backend && pytest -v
   ```

## Local Preview

Serve together with the FastAPI backend from `src/backend/`:

```bash
cd src/backend
uvicorn app.main:app --host 127.0.0.1 --port 8787
```

Then open `http://127.0.0.1:8787` in a browser. Static files are served automatically with SPA fallback to `src/frontend/index.html`.
