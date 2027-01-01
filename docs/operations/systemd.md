# Systemd user services

Examples are in `deploy/systemd/*.example`. Copy to `~/.config/systemd/user/`
(remove `.example`) and adjust paths/user/env files. All repos paths below use
the `/opt/cctv` layout; systemd `%h`/other roots work if you update paths/env.

| Unit | What it does |
|---|---|
| `cctv-dash.service` | FastAPI/uvicorn dashboard on `CCTV_DASH_HOST:CCTV_DASH_PORT` |
| `cctv-motion.service` | capture, motion/visit detection, popup dispatch |
| `cctv-bot.service` | face matching + Telegram notifications + retention |
| `cctv-go2rtc.service` | optional RTSP/WebRTC relay (`go2rtc` + ffmpeg) |
| `cctv-pipup-guard.service/.timer` | optional PiPup watchdog (HTTP + ADB) |
| `cctv-bitrate-guard.service/.timer` | optional ONVIF bitrate guard |

```bash
mkdir -p ~/.config/systemd/user
cp deploy/systemd/*.example ~/.config/systemd/user/   # rename .example → real unit
systemctl --user daemon-reload
systemctl --user enable --now cctv-dash cctv-motion cctv-bot
systemctl --user enable --now cctv-pipup-guard.timer cctv-bitrate-guard.timer
systemctl --user list-timers --all | grep cctv
```

## Logs & health
- `journalctl --user -u cctv-dash -u cctv-motion -u cctv-bot -f`
- `curl -fsS http://127.0.0.1:8787/api/health`
- Pipeline logs live in `/opt/cctv/cctv-motion/logs/` (`events.jsonl`,
  `tv_events.jsonl`, `popup_targets.jsonl`, `pipup_guard.jsonl`) and
  `/opt/cctv/cctv-bot/logs/` (`service.jsonl`, `status.json`).
- Audit logs: `/opt/cctv/.config/cctv/*_audit.jsonl` (append-only JSONL).

## Backup & rollback
- Back up `/opt/cctv/.config/cctv/`, `/opt/cctv/.config/cctv-dash/`,
  `/opt/cctv/cctv-bot/data/gallery.sqlite` and captures before upgrades.
- Config stores create timestamped backups (`settings.backups/`,
  `popup.backups/`) with bounded retention; restore by copying the desired
  backup file or using dashboard rollback (guarded, audited).
- Code rollback: `git checkout <previous tag>` and restart affected units.
