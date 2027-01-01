# Agent installation checklist

Deterministic runbook for an AI agent or scripting assistant. Do not invent
credentials or overwrite user files; ask the owner when a value is unknown.

## Inputs
- `REPO_URL=https://github.com/bagasfrzn-lab/cctv-dashboard.git`
- `ROOT=/opt/cctv` (or an owner-approved directory)
- `BIND=127.0.0.1`, `PORT=8787`
- Owner-provided: dashboard password (pass via stdin/secret store, never logs),
  camera/ONVIF URL+credentials, Telegram bot token/chat_id, optional Tailscale/PiPup hosts.

## Preconditions (verify first)
1. `python3 --version` ≥ 3.12; `git --version`; optional `sqlite3`, `ffmpeg`, `adb`, `node`.
2. Check port 8787 is free (`ss -ltnp | grep :8787`).
3. Check target dir does not already contain unrelated data; back up existing
   `/opt/cctv/.config/cctv*` before editing.
4. Never print or commit secrets; use `chmod 600` and `install -d -m 700`.

## Steps (dashboard-only)
1. `git clone "$REPO_URL" "$ROOT/cctv-dashboard"` (or pull existing tag).
2. `python3 -m venv "$ROOT/cctv-dash-venv" && "$ROOT/cctv-dash-venv/bin/pip" install -r src/backend/requirements.txt`.
3. Generate auth: `cd src/backend && "$ROOT/cctv-dash-venv/bin/python" -m app.auth hash-password` (pipe password via stdin) and `generate-secret`; write `auth.env` mode 0600.
4. Copy `config/examples/site.example.json` → `$ROOT/.config/cctv/site.json`; replace placeholder IPs/paths/chat_id with owner values.
5. Copy `config/examples/cctv-dash.env.example` → `$ROOT/.config/cctv-dash/cctv-dash.env`; keep all `CCTV_DASH_ALLOW_*=0` unless owner asks.
6. Install systemd example (adjust user/paths); `systemctl --user daemon-reload && enable --now cctv-dash.service`.
7. Verify: `/api/health` 200; unauthenticated `/api/events` 401; `scripts/verify-install.sh`.
8. Report created paths, service status, and any skipped optional component.

## Full stack (only if owner requested)
Follow `docs/installation/full-stack.md`; create DB from schema + migrations
(never `seed.sql` in production); install pipeline requirements; copy pipeline
sources to runtime dirs; provide camera model files locally; enable units one at
a time and verify logs. Do not contact live cameras/TV/tablet unless the owner
authorised it.

## Verification commands
```bash
systemctl --user is-active cctv-dash.service
curl -fsS "http://127.0.0.1:8787/api/health"
curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:8787/api/events"   # expect 401
"$ROOT/cctv-dash-venv/bin/python" -m pytest "$ROOT/cctv-dashboard/src/backend/tests" -q
"$ROOT/cctv-motion/venv/bin/python" -m pytest "$ROOT/cctv-dashboard/pipeline/tests" -q
```
