# Contributor / agent guide

This repository is the public CCTV dashboard + pipeline project. Follow these
rules when editing it as a human or an AI agent:

## Ground rules
- Work on a branch, open a PR to `main`, wait for CI; never force-push/delete
  protected branches or rewrite published history.
- Never commit secrets, real IP addresses, chat ids, tokens, password hashes,
  captures or database files. Use RFC 5737 (`192.0.2.x`) / `100.64.x.x` examples.
- Backend write endpoints stay disabled by default; do not weaken auth, CSRF,
  guarded-write flags, backups, audit or rollback behaviour.
- Keep EN/ID locale keys in parity; frontend uses CSP-safe DOM (no `innerHTML`).
- Pipeline tests must stay offline (no real camera/network/ADB/TV/tablet calls).

## Commands
```bash
python -m venv .venv && .venv/bin/pip install -r src/backend/requirements.txt
.venv/bin/python -m pytest src/backend/tests -q
python -m venv /tmp/cctv-pipeline-venv && /tmp/cctv-pipeline-venv/bin/pip install pytest numpy
/tmp/cctv-pipeline-venv/bin/python -m pytest pipeline/tests -q
find src/frontend/js -name '*.js' -print0 | xargs -0 -n1 node --check
```

## Docs to read
- `docs/installation/` (dashboard-only, full-stack, agent-install)
- `docs/architecture/overview.md`
- `docs/configuration/` (site profile, environment, popup targets)
- `docs/operations/` (systemd, troubleshooting)
- `docs/development/testing.md`
