# Quick start

**Language:** English | [Bahasa Indonesia](quickstart.id.md)

This repository has two independent parts:

- **Dashboard** (`src/backend` + `src/frontend`) — FastAPI + vanilla JS, needs
  Python 3.12+ only (no Node runtime, no Docker).
- **Pipeline** (`pipeline/`) — optional capture/motion/face/Telegram services
  that write the SQLite database and logs the dashboard reads.

## 1. Clone and create a virtualenv

```bash
sudo mkdir -p /opt/cctv && sudo chown "$USER" /opt/cctv
git clone https://github.com/bagasfrzn-lab/cctv-dashboard.git /opt/cctv/cctv-dashboard
python3 -m venv /opt/cctv/cctv-dash-venv
/opt/cctv/cctv-dash-venv/bin/pip install -r /opt/cctv/cctv-dashboard/src/backend/requirements.txt
```

## 2. Create secrets (mode 0600)

```bash
mkdir -p /opt/cctv/.config/cctv-dash /opt/cctv/.config/cctv
chmod 700 /opt/cctv/.config/cctv-dash /opt/cctv/.config/cctv
cd /opt/cctv/cctv-dashboard/src/backend
/opt/cctv/cctv-dash-venv/bin/python -m app.auth hash-password
/opt/cctv/cctv-dash-venv/bin/python -m app.auth generate-secret
```

Put the outputs in `/opt/cctv/.config/cctv-dash/auth.env` (see
`config/examples/auth.env.example`), then `chmod 600` it.

## 3. Configure site profile

```bash
cp /opt/cctv/cctv-dashboard/config/examples/site.example.json /opt/cctv/.config/cctv/site.json
# edit URLs (camera/ONVIF/go2rtc/motion/PiPup), paths, timezone and chat_id
```

## 4. Run

```bash
cd /opt/cctv/cctv-dashboard/src/backend
CCTV_DASH_AUTH_FILE=/opt/cctv/.config/cctv-dash/auth.env \
  /opt/cctv/cctv-dash-venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8787
```

Open `http://127.0.0.1:8787` and log in with the password you hashed.

- Production/systemd: [installation/dashboard-only.md](../installation/dashboard-only.md)
- Full camera + bot + popup stack: [installation/full-stack.md](../installation/full-stack.md)
- Agent-driven install: [installation/agent-install.md](../installation/agent-install.md)
