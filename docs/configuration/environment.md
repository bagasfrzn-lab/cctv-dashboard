# Environment variables

All paths shown are defaults; override with env files (`EnvironmentFile` in
systemd) or exports. Secrets belong only in mode-`0600` files.

## Dashboard core
| Variable | Default | Description |
|---|---|---|
| `CCTV_DASH_DB` | `/opt/cctv/cctv-bot/data/gallery.sqlite` | SQLite DB path (dashboard opens read-only by default) |
| `CCTV_DASH_CAPTURES` | `/opt/cctv/cctv-bot/data/captures` | capture JPEG root |
| `CCTV_DASH_BOT_LOGS` | `/opt/cctv/cctv-bot/logs` | bot logs/status dir |
| `CCTV_DASH_MOTION_LOGS` | `/opt/cctv/cctv-motion/logs` | motion logs dir |
| `CCTV_DASH_MOTION_EVENTS` | `…/logs/events.jsonl` | motion event file |
| `CCTV_DASH_STATE` | `/opt/cctv/cctv-motion/state` | visit/popup state dir |
| `CCTV_DASH_LIVE_BOXES` | `…/state/live_boxes.json` | live detection boxes |
| `CCTV_DASH_HOST` / `CCTV_DASH_PORT` | `0.0.0.0` / `8787` | bind address/port |
| `CCTV_DASH_AUTH_FILE` | `/opt/cctv/.config/cctv-dash/auth.env` | password hash + session secret |
| `CCTV_DASH_COOKIE_SECURE` | `false` | set `true` behind HTTPS |
| `CCTV_DASH_SITE_CONFIG` / `CCTV_SITE_CONFIG` | `…/site.json` | site profile path |
| `CCTV_DASH_PIPUP_URL`, `CCTV_DASH_MOTION_URL`, `CCTV_DASH_SNAPSHOT_URL` | site profile | upstream URLs (site.json overrides defaults) |
| `CCTV_DASH_GO2RTC_URL` | site profile | go2rtc API URL |

## Guarded writes (default off)
| Variable | Default | Enables |
|---|---|---|
| `CCTV_DASH_ALLOW_WRITES` | `0` | settings apply/rollback |
| `CCTV_DASH_ALLOW_CAMERA_CONTROL` | `0` | camera PTZ/presets/settings |
| `CCTV_DASH_ALLOW_PEOPLE_WRITES` | `0` | people/event/stranger mutations |
| `CCTV_DASH_ALLOW_ADDON_WRITES` | `0` | popup config writes/test popup |
| `CCTV_DASH_SETTINGS_FILE`, `..._BACKUP_DIR`, `..._AUDIT_FILE` | `/opt/cctv/.config/cctv/...` | settings store/backups/audit |
| `CCTV_DASH_POPUP_CONFIG_FILE`, `..._AUDIT_FILE`, `..._BACKUP_DIR` | `/opt/cctv/.config/cctv/popup*` | popup target config/audit/backups |
| `CCTV_DASH_CAMERA_ENV_FILE` | `/opt/cctv/.config/cctv-dash/camera.env` | ONVIF credentials (`0600`) |
| `CCTV_DASH_CAMERA_STATE_FILE`, `..._GUARD_FILE`, `..._AUDIT_FILE` | `/opt/cctv/.config/cctv/...` | camera state/guard/audit |
| `CCTV_DASH_POPUP_BACKUP_DIR` | `/opt/cctv/.config/cctv/popup.backups` | popup config backups |
| `CCTV_DASH_ADB_BIN` | `/usr/bin/adb` | optional ADB binary for target probe/guard |

## Pipeline
- `CCTV_DASH_DB` / `CCTV_CAPTURE_MODE` / camera capture settings are read by
  `pipeline/motion.py` and `pipeline/bot.py` via env and `site.json`.
- `CCTV_POPUP_CONFIG_FILE` (default `/opt/cctv/.config/cctv/popup.json`) —
  popup targets v2; `CCTV_TARGETS_FILE` (legacy fallback
  `/opt/cctv/.config/cctv/targets.json`) — legacy target list.
- `CCTV_PIPUP_URL`, `CCTV_TV_ADB_SERIAL`, `CCTV_ADB_BIN`,
  `CCTV_PIPUP_GUARD_LOG`, `CCTV_PIPUP_GUARD_STATE` — PiPup watchdog overrides.
- `CCTV_CAMERA_STATE_FILE`, `CCTV_CAMERA_AUDIT_FILE` — bitrate/camera guard.

See `.env.example` and `config/examples/` for sanitized templates.
