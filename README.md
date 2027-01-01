<p align="center"><img src="docs/assets/logo.png" width="120" alt="CCTV Dashboard logo"></p>

# CCTV Dashboard & Notification Pipeline

[![CI](https://github.com/bagasfrzn-lab/cctv-dashboard/actions/workflows/ci.yml/badge.svg)](https://github.com/bagasfrzn-lab/cctv-dashboard/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

**Language:** English | [Bahasa Indonesia](README.id.md)

Self-hosted CCTV dashboard, face/event pipeline and popup notification relay.
It turns a local RTSP camera into a private, LAN-first monitoring stack with a
bilingual (EN/ID) web dashboard, Telegram alerts, and PiPup popups on Android
TVs and tablets (LAN + Tailscale failover). No Docker, no cloud account, no
public ingress required.

## Features

- **Live view & event gallery** — MJPEG live page, poster snapshots, events,
  known people, strangers and reports powered by a local SQLite database.
- **Motion + face pipeline** (`pipeline/`) — OpenCV capture, person/face
  detection, visit grouping, Telegram bot notifications, retention cleanup.
- **CCTV / ONVIF helpers** — camera info, PTZ presets/settings (guarded
  writes), bitrate guard.
- **Popup targets** — PiPup HTTP fan-out to multiple Android devices with
  LAN/Tailscale candidate fallback, per-target appearance overrides,
  `wake_when_off`, and read-only device/ADB probing.
- **Safety first** — guarded write flags (default off), CSRF/origin checks,
  timestamped backups, append-only audit logs, rollback, and explicit security
  boundaries documented in [Architecture](docs/architecture/overview.md).
- **No Docker / No Node runtime** — FastAPI + vanilla JS frontend; Python 3.12+
  for backend, Python 3.10+ for the pipeline.

## Screenshots

> Synthetic demo data — sanitized example site with no real camera feeds or personal data.

- **Dashboard overview** — live view, recent detections, and service status.
  ![Dashboard overview (Synthetic demo data)](docs/assets/screenshots/dashboard-overview.png)
- **Events & gallery** — detection timeline, known people, and stranger review.
  ![Events and gallery (Synthetic demo data)](docs/assets/screenshots/dashboard-events.png)
- **Popup targets** — multi-target PiPup delivery, device probe, and appearance overrides.
  ![Popup targets (Synthetic demo data)](docs/assets/screenshots/dashboard-popup.png)

## Quick start (dashboard only)

```bash
git clone https://github.com/bagasfrzn-lab/cctv-dashboard.git /opt/cctv/cctv-dashboard
python3 -m venv /opt/cctv/cctv-dash-venv
/opt/cctv/cctv-dash-venv/bin/pip install -r /opt/cctv/cctv-dashboard/src/backend/requirements.txt
cp /opt/cctv/cctv-dashboard/config/examples/auth.env.example /opt/cctv/.config/cctv-dash/auth.env
# generate hash and secret with two separate commands:
#   python -m app.auth hash-password
#   python -m app.auth generate-secret
# edit paths/URLs in config/examples/site.example.json → /opt/cctv/.config/cctv/site.json
cd /opt/cctv/cctv-dashboard/src/backend
/opt/cctv/cctv-dash-venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8787
```

Open `http://127.0.0.1:8787`. Full instructions:
- [Dashboard-only installation](docs/installation/dashboard-only.md)
- [Full stack installation](docs/installation/full-stack.md)
- [Agent installation checklist](docs/installation/agent-install.md)

## Architecture

```text
Camera (RTSP/ONVIF) ──► go2rtc ──► motion/face pipeline ──► gallery.sqlite
                               │              │
                               │              ├─► Telegram bot
                               │              └─► PiPup targets (TV / tablet)
                               └─► MJPEG / poster ◄── FastAPI dashboard (read/write)
                                                        └─► browser (EN/ID)
```

See [docs/architecture/overview.md](docs/architecture/overview.md) for the data
flow, ports, paths and trust boundaries. A diagram is in
[docs/assets/architecture.svg](docs/assets/architecture.svg).

## Repository layout

```text
src/backend/       FastAPI API + auth + guarded settings/popup/camera stores
src/frontend/      Vanilla JS SPA (EN/ID), CSS and static assets
pipeline/          Capture/motion/face/Telegram/ONVIF/guards (canonical sources)
  migrations/      SQLite migrations for the pipeline
deploy/systemd/    Example user units (paths use /opt/cctv)
config/examples/   Sanitized example config and env files
docs/              Installation, configuration, operations, development docs
docs/reference/    API contract, data model, settings schema, fixtures, migrations
scripts/           Verification helpers
```

## Configuration & operations

- [Site profile](docs/configuration/site-profile.md) — URLs, paths, timezone.
- [Environment variables](docs/configuration/environment.md) — backend/pipeline env.
- [Popup targets](docs/configuration/popup-targets.md) — TV/tablet fan-out and probe.
- [Systemd deployment](docs/operations/systemd.md) — units, timers, logs.
- [Troubleshooting](docs/operations/troubleshooting.md) — TV keep-alive, ADB port
  rotation/mDNS, Tailscale, lock-screen overlay limitation.

All runtime secrets live in mode-`0600` env files outside the repo. Never commit
`auth.env`, `telegram.env`, `camera.env`, databases, captures or tokens.

## Development & tests

```bash
# backend
/opt/cctv/cctv-dash-venv/bin/python -m pytest src/backend/tests -q
# pipeline (offline; heavy deps stubbed)
python3 -m venv /tmp/cctv-pipeline-venv
/tmp/cctv-pipeline-venv/bin/pip install pytest numpy
/tmp/cctv-pipeline-venv/bin/python -m pytest pipeline/tests -q
```

CI runs both suites plus `node --check` on frontend JS (see
`.github/workflows/ci.yml`). See [docs/development/testing.md](docs/development/testing.md).

## Security

Please report vulnerabilities privately — see [SECURITY.md](SECURITY.md).
Write endpoints are disabled by default and require explicit `CCTV_DASH_ALLOW_*`
flags, authentication, CSRF/origin checks, backups and audit logs.

## License

[MIT](LICENSE) © 2027 bagasfrzn-lab
