# Reference — Popup targets config (Phase 7)

Canonical single source of truth for popup target devices. Stored in `/opt/cctv/.config/cctv/popup.json`
(written by dashboard guarded config API; read by dashboard + motion). No hardcoded target IDs/IPs in code.

## Schema (version 2)
```json
{
  "version": 2,
  "updated_at": null,
  "enabled": true,
  "provider": {"type": "pipup", "base_url": "http://192.0.2.31:7979"},
  "layout": { "...global default layout fields..." },
  "groups": { "teman": { "...global default group fields..." } },
  "targets": [
    {
      "id": "tv", "name": "TV", "kind": "pipup", "enabled": true,
      "candidates": [{"url": "http://192.0.2.31:7979", "media_base": "http://192.0.2.13:8099"}],
      "timeout_s": 2.0, "allow_dreaming": true, "wake_when_off": false,
      "adb_serial": "192.0.2.31:5555",
      "appearance": null
    },
    {
      "id": "tablet", "name": "Android Tablet", "kind": "pipup", "enabled": true,
      "candidates": [
        {"url": "http://192.0.2.23:7979", "media_base": "http://192.0.2.13:8099"},
        {"url": "http://100.64.0.23:7979", "media_base": "http://100.64.0.13:8099"}
      ],
      "timeout_s": 1.5, "allow_dreaming": false, "wake_when_off": false,
      "adb_serial": "192.0.2.23:46399",
      "appearance": null
    }
  ]
}
```
Rules:
- `targets`: 1..16 entries; `id` unique `^[a-z0-9_][a-z0-9_-]{0,31}$`; `name` 1..64; `kind` `"pipup"`; `enabled` bool.
- `candidates`: 1..8 entries `{url, media_base}` both valid http/https base URLs (scheme+host, no credentials/query/fragment; reuse backend URL validator); order = failover priority (LAN then Tailscale).
- `timeout_s`: number 0.5..5.0 (default 1.5); `allow_dreaming` bool (default false); `wake_when_off` bool (default false); `adb_serial` null or `^[A-Za-z0-9._:\[\]-]{1,100}$`; `appearance` null or object with only optional `layout` (partial allowed layout keys with same ranges) and `groups` (partial per-group allowed fields, group keys must exist in GROUP_ORDER); reject unknown keys/fields/types with 400 validation error format.
- Legacy v1 (no `targets`): GET/validate/preview/test synthesize one default target:
  `id:"tv", name:"TV", kind:"pipup", enabled:true, candidates:[{url: provider.base_url || settings.pipup_url, media_base: settings.motion_url}], timeout_s:2.0, allow_dreaming:true, wake_when_off:false, adb_serial:null, appearance:null`.
  Saves persist `version: 2` with targets. Existing API response fields (`writable`, `config`, `defaults`, `groups`) stay; `config.targets` is new.
- Effective appearance per target: merge base `layout` with `appearance.layout` partial; merge each base group with `appearance.groups[key]` partial (other groups inherit base). Motion and backend must produce identical merged layout/groups for preview/test/dispatch.

## Probe API (dashboard)
`POST /api/addons/popup_tv/targets/probe` (auth required, read-only, no config writes, bounded timeouts):
- Body: `{"target_id":"tv"}` OR `{"candidates":[{url,media_base}], "adb_serial?":"..."}` (400 if neither/both, 404 unknown target_id).
- Response (keys):
  `probed_at`, `target_id` (null if ad-hoc), `name` (or null), `kind` (`"pipup"`), `candidates` list `{url, media_base, reachable, status_code, error}` (first reachable selected), `selected_url`, `pipup` (subset of `/state`: app, version, source, device{model,manufacturer,android}, screenOn, dreaming, visible, permissions{overlay,notifications,autoStart,installPackages,accessibility,usage}, power{canWake}, id/name, uptime, popupsShown, watchdogCleanups; null if none), `android` (from optional ADB read-only: model, brand, release, sdk, build_display, hyperos, miui, abi, serial, screen{width,height,density,override_density}, uptime_s, wakefulness, ip_primary, pipup_version, oom_score_adj, overlay_allowed, notifications_granted, accessibility_enabled, battery_whitelisted) or null, `permissions` summary (`overlay`, `notifications`, `auto_start`, `accessibility`, `battery_whitelist`, `adb_authorized`; each bool or null), `dependencies` list `{key,label,status("ok"|"warn"|"missing"|"unknown"),detail}`, `raw` (`adb_error` or null).
- HTTP candidate probe: `GET {url}/state` timeout ≤2 s each; any exception/status !=200 → reachable false; select first reachable.
- ADB probe optional/read-only only if `adb_serial` provided: validate serial; `ADB_BIN` env `CCTV_DASH_ADB_BIN` default `/opt/cctv/.local/opt/platform-tools/adb`; if `get-state` != device and serial contains `:` try `adb connect <serial>` then re-poll `get-state` ≤2 s; only if `device` run **whitelisted read-only** commands (no shell interpolation of user strings; subprocess list args with timeout ≤3 s): getprop fields, `wm size`, `wm density`, `dumpsys power` (parse mWakefulness), `dumpsys package nl.rogro82.pipup` versionName, `cmd appops get nl.rogro82.pipup SYSTEM_ALERT_WINDOW`, `settings get secure enabled_accessibility_services`, `dumpsys deviceidle whitelist`, `ip -4 addr`. Never raise; failure → `android:null`, `raw.adb_error` bounded. Tests inject fake HTTP/ADB runners (no real network/ADB).
- Dependency checklist derived: pipup reachable/version, overlay, notifications, accessibility keep-alive (warn if Android TV/Android TV and missing; or missing always warn), battery whitelist, adb authorized; unknown when field null.

## Health API
`GET /api/addons/popup_tv/health?target=<id>&fresh=1` (auth unchanged; default target `tv` if present else first enabled; unknown → 404; cache per target 10 s, fresh bypasses):
- Existing keys kept (`reachable, screen_on, dreaming, visible, popup_id, checked_at, cached, last_error, last_error_active, last_popup_at`) + `target_id`, `target_name`, `url`.
- Probe selected/first candidate `/state`; errors map to unreachable.
- `last_error`/`last_error_active`/`last_popup_at`: for `target_id=="tv"` keep tv_events.jsonl semantics (Phase 4/5 behavior); for other targets summarize `logs/popup_targets.jsonl` newest line for target: last ok notify ts → last_popup_at; newest error line → last_error `{ts,type:"target_error",message}`; active = newest target line is error.

## Preview / test
- `/api/addons/popup_tv/preview` and `/test`: optional `target_id` (unknown → 404); resolve config = submitted `config` draft if present else stored config; synthesize default TV target for legacy configs; apply effective appearance for target before building payload; `/test` sends to target's candidates (single candidate → use directly; multiple → probe candidates in order with ≤2 s and use first reachable; none reachable → 502 error; keep flag/CSRF/cooldown/audit/duration clamp). Existing behavior without target_id preserved (defaults to tv/first target).
- Dashboard `/test` also honors target `wake_when_off`: when `wake_when_off` is `true`, `/test` probes `{url}/state` first; if `screenOn` is `false`, it sends `POST {url}/power?state=on` (timeout 3 s) and polls `/state` up to 6 times at 0.5 s intervals (3.0 s total) until `screenOn` is `true` and (`allow_dreaming` or not `dreaming`) before sending `/notify`. If wake fails (or the initial `/state` probe errors), `/test` does not send `/notify`, records audit `action=test_popup result=failed note="target=<id> group=<group> err=WakeFailed"`, and returns HTTP 502 `{"detail":"PiPup wake failed","error":"screen did not wake"}`. When `wake_when_off` is `false`, no wake probe/power call is made. Lock-screen visibility still depends on PiPup and Android overlay/keyguard behavior.

## Pipeline
- `pipeline/popup_targets.py`: load targets from popup config dict when `targets` non-empty (normalize same fields), else legacy `targets.json` fallback, else legacy single TV target. Add `effective_popup_config(cfg, target)` merging appearance; `dispatch_notify` supports `payload_builder(target, candidate)` optional for per-target payload building; wake_when_off: when resolved target has `wake_when_off` true and state `screenOn` false, POST `{url}/power` params `state=on` (timeout ≤3 s), poll `GET /state` up to 3 s (0.5 s) until `screenOn` true and not dreaming (or allow_dreaming), then re-evaluate `target_can_show`; if still not showable skip reason `wake_failed`; if wake_when_off false skip `inactive` as before. Default false; TV allow_dreaming behavior unchanged.
- `pipeline/motion.py`: `get_popup_targets()` prefers popup config targets; `notify_popup` builds per-target payload using effective config (group/layout overrides); per-target skip/error logging unchanged; TV events compatibility preserved.

## ADB wireless port rotation & mDNS auto-discovery (problem record)

Problem observed on Android Tablet (Android 16/HyperOS): Wireless debugging toggle stayed ON (`adb_wifi_enabled=1`) but after adbd restart (long screen lock / Wi-Fi power-save / service restart) the TLS port changed (`192.0.2.23:46399` -> `192.0.2.23:45945`). `adb mdns services` advertised **both** the stale old port and the new port; dashboard probe using stored `adb_serial` old port failed with `ADB error: device '...:46399' not found`, and UI showed ADB authorized No / Android Info unavailable / red Diagnostics. Toggle was never off and this is not a screen-lock timeout.

- AOSP `AdbDebuggingManager`: wireless debugging is disabled automatically only on Wi-Fi off, Wi-Fi disconnect, or BSSID/network change; adbd restart rotates the TLS port (random). `adb_allowed_connection_time` (default `604800000` ms = 7 days) is the "Always allow" key auto-authorization window — extended on tablet to `31536000000` ms (365 days) to avoid re-auth prompts; it does not prevent port rotation.
- Probe fix (Phase 8 fast-path `dc560ae`): when stored `adb_serial` fails (`get-state`/`connect`), `popup_probe._discover_adb_serial` runs read-only `adb mdns services`, parses `_adb-tls-connect._tcp` entries for the same host, tries `adb connect <host:port>` + `get-state` on candidates (skipping old serial), then runs the read-only ADB commands on the discovered serial. Probe response `raw` now includes `adb_serial_used` and `adb_discovered` (alongside `adb_error`). No config writes; target `adb_serial` may stay stale and probe still works; user can optionally update Connection serial for clarity.
- Screen off/locked: wireless ADB may be unreachable (expected); probe returns `android:null` + `adb_authorized:false`/warn until unlocked. `accessibility` dependency warns until PiPup accessibility keep-alive is enabled (needed on Android TV TV; optional on tablet).
