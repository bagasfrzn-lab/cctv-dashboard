# Install: full stack (camera → pipeline → dashboard → popup)

The full stack is a set of independent services. Run only the parts you need;
each has its own venv/env and all paths can be overridden with env vars.

```text
Camera RTSP/ONVIF ──► go2rtc ──► motion.py ──► SQLite gallery + logs
                               │          ├──► face.py / bot.py (Telegram)
                               │          └──► PiPup targets (TV/tablet)
                               └──► poster/MJPEG ◄── dashboard (FastAPI)
```

## 0. Layout and prerequisites

Suggested root `/opt/cctv` (owned by your service user), with git repo at
`/opt/cctv/cctv-dashboard`:

```bash
sudo mkdir -p /opt/cctv/{cctv-bot/data,cctv-bot/logs,cctv-motion/logs,cctv-motion/state,cctv-settings}
sudo chown -R "$USER": /opt/cctv
mkdir -p /opt/cctv/.config/{cctv,cctv-dash} && chmod 700 /opt/cctv/.config/cctv /opt/cctv/.config/cctv-dash
git clone https://github.com/bagasfrzn-lab/cctv-dashboard.git /opt/cctv/cctv-dashboard
```

Install prerequisites: Python 3.12+, `ffmpeg` (and `go2rtc` binary if using
RTSP→WebRTC/relay), `adb` for Android PiPup guarding/probing, and network access
from the host to the camera RTSP/ONVIF endpoints and popup targets.
Camera-specific values (RTSP/ONVIF URL, credentials) belong in local files, not
the repo.

## 1. Database

Create the SQLite DB from the schema and migrations (back up before any
migration; never load `fixtures/seed.sql` in production — it is synthetic test
data):

```bash
DB=/opt/cctv/cctv-bot/data/gallery.sqlite
cp /opt/cctv/cctv-dashboard/docs/reference/fixtures/schema.sql /tmp/cctv-schema.sql
sqlite3 "$DB" < /tmp/cctv-schema.sql
sqlite3 "$DB" < /opt/cctv/cctv-dashboard/docs/reference/migrations/phase2b.sql
sqlite3 "$DB" < /opt/cctv/cctv-dashboard/pipeline/migrations/phase3_tg_reason.sql
sqlite3 "$DB" < /opt/cctv/cctv-dashboard/pipeline/migrations/phase3b_reconcile_strangers.sql
```

Migrations are documented/idempotent where practical; inspect each SQL file and
back up `gallery.sqlite` before applying. The dashboard opens SQLite read-only
by default; the bot/pipeline own writes.

## 2. Site profile / env files

```bash
cp config/examples/site.example.json /opt/cctv/.config/cctv/site.json
# edit URLs: motion (HTTP poster/MJPEG host), go2rtc, pipup, camera_onvif, camera_host
# edit paths and telegram.chat_id (your own numeric chat id; 0 is a placeholder)
```

Create mode-`0600` files (see `config/examples/`):
- `/opt/cctv/.config/cctv-dash/auth.env` — dashboard password hash + session secret
- `/opt/cctv/.config/cctv-dash/camera.env` — ONVIF username/password
- `/opt/cctv/.config/cctv/telegram.env` — `TELEGRAM_BOT_TOKEN=...` (bot)
- `/opt/cctv/.config/cctv/popup.json` — popup config v2 (start from `config/examples/popup.example.json`)
- `/opt/cctv/.config/cctv/settings.json` — copied/created by dashboard settings (optional initial)

## 3. Python environments

```bash
# shared pipeline venv (motion/bot/face/guards)
python3 -m venv /opt/cctv/cctv-motion/venv
/opt/cctv/cctv-motion/venv/bin/pip install -r /opt/cctv/cctv-dashboard/pipeline/requirements.txt
# dashboard venv
python3 -m venv /opt/cctv/cctv-dash-venv
/opt/cctv/cctv-dash-venv/bin/pip install -r /opt/cctv/cctv-dashboard/src/backend/requirements.txt
```

`pipeline/requirements.txt` lists the runtime libraries used by the capture/
face pipeline (OpenCV headless, NumPy, ONNX Runtime, InsightFace, Requests,
psutil). If you use a different face engine/model, install its extra
dependencies and point `face.py` to your local model directory.

Copy canonical pipeline sources to their runtime directories (the repo
contains sources, not live state):

```bash
cp /opt/cctv/cctv-dashboard/pipeline/{bot.py,face.py,settings_loader.py,site_profile.py} /opt/cctv/cctv-bot/
cp /opt/cctv/cctv-dashboard/pipeline/{motion.py,popup_targets.py,onvif_bitrate_guard.py,pipup_guard.py,settings_loader.py,site_profile.py} /opt/cctv/cctv-motion/
```

`cctv-bot` and `cctv-motion` add `/opt/cctv/cctv-settings` to `sys.path`; place
the shared `settings_loader.py`/`site_profile.py` there or adjust the path to
your checkout. Camera/face model files are deployment-specific and not in git.

## 4. Services (systemd user units)

Copy the examples from `deploy/systemd/` and adjust paths/user/ports:

| Unit | Purpose |
|---|---|
| `cctv-go2rtc.service` | optional RTSP/WebRTC relay (needs local `go2rtc` binary + config) |
| `cctv-motion.service` | capture + motion/visit logic + popup dispatch |
| `cctv-bot.service` | face matching/telegram notifications (reads events/logs) |
| `cctv-dash.service` | FastAPI dashboard + static frontend |
| `cctv-pipup-guard.{service,timer}` | optional watchdog to restart PiPup on Android TV after ADB/awake checks |
| `cctv-bitrate-guard.{service,timer}` | optional ONVIF bitrate re-apply |

```bash
mkdir -p ~/.config/systemd/user
cp /opt/cctv/cctv-dashboard/deploy/systemd/*.example ~/.config/systemd/user/
# remove .example suffix after editing paths/env files
systemctl --user daemon-reload
systemctl --user enable --now cctv-go2rtc cctv-motion cctv-bot cctv-dash
systemctl --user enable --now cctv-pipup-guard.timer cctv-bitrate-guard.timer
```

## 5. Popup targets (PiPup)

Install PiPup on each output device (Android TV / tablet), grant overlay and
notification permissions, and configure `targets[]` in
`/opt/cctv/.config/cctv/popup.json` (schema and examples in
[configuration/popup-targets.md](../configuration/popup-targets.md)). TV and
tablet target routes can list LAN then Tailscale candidates; the dispatcher
tries them in order and rewrites the media URL per target. The dashboard
**Popup** page can probe targets, show dependencies, and add/edit targets.

## 6. Verify end-to-end

1. `curl -fsS http://127.0.0.1:8787/api/health` → 200.
2. Dashboard login; Live view shows MJPEG/poster; Events/People/Reports read the DB.
3. Send a test popup from **Popup → target → Test** (guarded write flags + CSRF).
4. Check logs: `journalctl --user -u cctv-motion -u cctv-bot -u cctv-dash -f`.
5. Run `scripts/verify-install.sh http://127.0.0.1:8787`.

## Security / boundaries

- Never expose dashboard, ONVIF control, PiPup or ADB ports to the public
  internet. Use LAN or a private Tailscale tailnet.
- Keep write flags disabled unless needed; all writes are audited/backed up.
- Restrict `0600` secrets; do not put camera/Telegram tokens in git or issues.
