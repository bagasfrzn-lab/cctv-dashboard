#!/usr/bin/env bash
set -euo pipefail
BASE="${1:-http://127.0.0.1:8787}"
echo "checking $BASE"
code=$(curl -sS -o /dev/null -w '%{http_code}' "$BASE/api/health")
[ "$code" = "200" ] || { echo "health returned $code"; exit 1; }
code=$(curl -sS -o /dev/null -w '%{http_code}' "$BASE/api/events")
[ "$code" = "401" ] || { echo "expected 401 for unauthenticated /api/events, got $code"; exit 1; }
echo "OK: health 200, unauthenticated API protected (401)"
