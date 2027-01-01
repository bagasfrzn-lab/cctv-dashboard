# Development & testing

## Tests
```bash
# backend (536 tests)
python3 -m venv /tmp/cctv-dash-venv
/tmp/cctv-dash-venv/bin/pip install -r src/backend/requirements.txt
/tmp/cctv-dash-venv/bin/python -m pytest src/backend/tests -q

# pipeline offline tests (stubs heavy deps; no camera/network)
python3 -m venv /tmp/cctv-pipeline-venv
/tmp/cctv-pipeline-venv/bin/pip install pytest numpy
/tmp/cctv-pipeline-venv/bin/python -m pytest pipeline/tests -q

# frontend syntax
for f in src/frontend/js/*.js src/frontend/js/**/*.js; do node --check "$f"; done
```

## Conventions
- Branch from `main`: `feat/<name>`, `fix/<name>`; PR + CI required.
- Backend tests use synthetic fixtures from `docs/reference/fixtures/` (never
  live data or LAN calls). Pipeline tests stub requests/cv2/onnxruntime/etc.
- Keep guarded-write, CSRF, backup/audit and rollback semantics intact; add
  negative tests for permission/config/probe failures.
- Frontend is CSP-safe DOM (no `innerHTML`); keep EN/ID locale keys in parity.
- Do not commit secrets, real IPs/chat ids, face captures or DB files.

## Release process
1. Update `CHANGELOG.md`; ensure CI green on `main`.
2. Tag SemVer (`v1.0.1`) and create a GitHub Release with notes.
3. Deploy the tagged commit; back up config/DB before migrations/deploy.
