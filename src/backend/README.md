# Backend (FastAPI)

FastAPI backend serving the `/api/*` endpoints and the static frontend from
`src/frontend/` without Docker or a Node runtime. See the top-level
[README](../../README.md) and the installation docs:

- [dashboard-only](../../docs/installation/dashboard-only.md)
- [full stack](../../docs/installation/full-stack.md)
- [environment variables](../../docs/configuration/environment.md)

## Local run
```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
# generate auth.env (mode 0600) with:
python -m app.auth hash-password
python -m app.auth generate-secret
python -m uvicorn app.main:app --host 127.0.0.1 --port 8787
```

## Tests
```bash
python -m pytest tests -q
```
Tests use synthetic fixtures from `docs/reference/fixtures/` and no network.
Write endpoints are disabled by default; enable only the needed
`CCTV_DASH_ALLOW_*` flags (see env docs).
