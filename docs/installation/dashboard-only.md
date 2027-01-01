# Install: dashboard only

Use this when the camera pipeline/database already exists or you only want to
run the web dashboard against an existing SQLite DB/logs. All paths below match
the built-in defaults after `/home` was replaced by the generic `/opt/cctv`
layout; override with env vars if you use another root.

## Prerequisites

- Linux with systemd user services (or macOS/Linux for foreground testing)
- Python **3.12+**, `python3-venv`, `git`
- Read access to the pipeline database/logs; write access to config dirs
- Optional: `adb` (for device probe), `node` (only to run frontend syntax checks)

## 1. Code and venv

```bash
sudo mkdir -p /opt/cctv && sudo chown "$USER" /opt/cctv
git clone https://github.com/bagasfrzn-lab/cctv-dashboard.git /opt/cctv/cctv-dashboard
python3 -m venv /opt/cctv/cctv-dash-venv
/opt/cctv/cctv-dash-venv/bin/pip install -r /opt/cctv/cctv-dashboard/src/backend/requirements.txt
```

## 2. Auth file (0600)

```bash
mkdir -p /opt/cctv/.config/cctv-dash && chmod 700 /opt/cctv/.config/cctv-dash
cd /opt/cctv/cctv-dashboard/src/backend
/opt/cctv/cctv-dash-venv/bin/python -m app.auth hash-password
/opt/cctv/cctv-dash-venv/bin/python -m app.auth generate-secret
```

Create `/opt/cctv/.config/cctv-dash/auth.env`:

```env
CCTV_DASH_PASSWORD_HASH=pbkdf2_sha256$310000$<salt_hex>$<hash_hex>
CCTV_DASH_SESSION_SECRET=<64-char-hex-secret>
```

`chmod 600 /opt/cctv/.config/cctv-dash/auth.env`. The password is never stored in
plaintext; do not commit this file.

## 3. Site profile and runtime env

```bash
cp /opt/cctv/cctv-dashboard/config/examples/site.example.json /opt/cctv/.config/cctv/site.json
cp /opt/cctv/cctv-dashboard/config/examples/cctv-dash.env.example /opt/cctv/.config/cctv-dash/cctv-dash.env
chmod 600 /opt/cctv/.config/cctv/site.json /opt/cctv/.config/cctv-dash/cctv-dash.env
```

Edit `site.json` URLs (`motion`, `snapshot`, `go2rtc`, `pipup`, camera ONVIF)
and paths (`config_dir`, `bot_base`, `motion_base`, Telegram `chat_id`). Edit
`cctv-dash.env` for DB/log paths and keep write flags **`0`** until you need
dashboard mutations. See [configuration/environment.md](../configuration/environment.md).

## 4. Run as a user systemd service

```bash
mkdir -p ~/.config/systemd/user
cp /opt/cctv/cctv-dashboard/deploy/systemd/cctv-dash.service.example ~/.config/systemd/user/cctv-dash.service
systemctl --user daemon-reload
systemctl --user enable --now cctv-dash.service
systemctl --user status cctv-dash.service --no-pager
```

The example unit runs `uvicorn app.main:app` with
`CCTV_DASH_AUTH_FILE=/opt/cctv/.config/cctv-dash/auth.env` and loads
`cctv-dash.env`. Adjust `User`, paths and port as needed. Keep the bind address
`127.0.0.1` unless you deliberately expose it on a trusted LAN/Tailscale
interface.

## 5. Verify

```bash
curl -fsS http://127.0.0.1:8787/api/health
# unauthenticated API must return 401
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8787/api/events
scripts/verify-install.sh http://127.0.0.1:8787
```

Open the browser UI, log in, check Live/Events/People/Reports/Status.
If `writes` are needed, enable only the relevant flag
(`CCTV_DASH_ALLOW_WRITES=1`, `CCTV_DASH_ALLOW_CAMERA_CONTROL=1`,
`CCTV_DASH_ALLOW_PEOPLE_WRITES=1`, `CCTV_DASH_ALLOW_ADDON_WRITES=1`) and restart.
All writes require CSRF (`X-CCTV-CSRF: 1` + Origin), create backups and audit logs.

## Rollback / backup

- Back up `/opt/cctv/.config/cctv/` and `auth.env` before changes.
- Dashboard settings/popup/camera stores keep timestamped backups under
  `settings.backups/`, `popup.backups/` (delete-by-retention configurable).
- To roll back code: checkout the previous release tag and restart the service.

## Uninstall

```bash
systemctl --user disable --now cctv-dash.service
rm -f ~/.config/systemd/user/cctv-dash.service
systemctl --user daemon-reload
```
