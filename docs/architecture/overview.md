# Architecture overview

## Components

| Component | Code | Reads/Writes | Notes |
|---|---|---|---|
| Dashboard API/UI | `src/backend`, `src/frontend` | SQLite read-only by default; guarded writes to config stores/audit | FastAPI + vanilla JS; auth cookie + CSRF; no Node runtime |
| Motion/visit pipeline | `pipeline/motion.py`, `pipeline/popup_targets.py` | camera/events state; writes `events.jsonl`, state files, popup targets | OpenCV capture, motion/visit grouping; popup fan-out |
| Face/bot pipeline | `pipeline/face.py`, `pipeline/bot.py` | `gallery.sqlite` (read/write), captures, Telegram API | Face matching/enrollment, Telegram notifications, retention |
| Guards | `pipeline/pipup_guard.py`, `onvif_bitrate_guard.py` | PiPup HTTP + ADB; camera ONVIF | systemd timers; no secrets in code |
| Popup targets | PiPup on Android TV/tablet | HTTP `/state`, `/notify`, `/cancel`, `/power` | fan-out with LAN/Tailscale candidate fallback |

## Data flow

```text
RTSP/ONVIF camera ──► go2rtc (optional) ──► motion.py ──► events.jsonl / state
                                      └──► MJPEG/poster HTTP (dashboard live view)
motion/face events ──► bot.py ──► gallery.sqlite, captures, Telegram
face data (gallery.sqlite) ──► dashboard API ──► browser (EN/ID)
motion/visit state ──► popup_targets.py ──► PiPup notify on TV/tablet
```

## Trust boundaries & security

- **Network:** LAN or private Tailscale tailnet only. Dashboard, ONVIF, PiPup
  and ADB must not be exposed publicly. Use a reverse proxy with TLS if remote
  browser access is required.
- **Dashboard writes:** disabled by default (`CCTV_DASH_ALLOW_*`); require auth
  cookie, `X-CCTV-CSRF: 1` + Origin, backups and append-only audit logs.
- **Secrets:** mode-`0600` env files outside git (`auth.env`, `telegram.env`,
  `camera.env`); never log/return passwords/tokens.
- **Probe/ADB:** read-only whitelisted commands with fixed timeouts; no shell
  interpolation of user input; optional/local network only.
- **Filesystem:** `gallery.sqlite`, captures, config backups and audit logs stay
  on the host; `.gitignore` excludes runtime data and secrets.

## Paths & ports (defaults in this repo)

| Path / port | Purpose |
|---|---|
| `/opt/cctv/.config/cctv/site.json` | portable site profile (`CCTV_SITE_CONFIG`) |
| `/opt/cctv/.config/cctv/popup.json` | popup targets + appearance (`CCTV_DASH_POPUP_CONFIG_FILE`) |
| `/opt/cctv/.config/cctv-dash/auth.env` | dashboard password hash + session secret |
| `/opt/cctv/cctv-bot/data/gallery.sqlite` | events/people/stranger DB |
| `/opt/cctv/cctv-motion/logs/events.jsonl` | motion events consumed by dashboard/bot |
| `/opt/cctv/cctv-motion/logs/popup_targets.jsonl` | per-target popup outcomes |
| `8787/tcp` | FastAPI dashboard |
| `8099/tcp` | motion poster/MJPEG HTTP |
| `1984/tcp` | go2rtc API (optional) |
| `7979/tcp` | PiPup target HTTP API |

All paths are overridable with environment variables (see
`docs/configuration/environment.md` and `docs/configuration/site-profile.md`).
