# Synthetic fixtures (no real data)

Used by backend tests and local frontend development. All names/timestamps/embeddings are fake.

- `schema.sql` — SQLite schema (same as live DB).
- `seed.sql` — tiny synthetic rows (2 persons, 3 faces, 4 events, 1 stranger). Embeddings are `zeroblob(2048)`.
- `events.jsonl`, `service.jsonl`, `tv_events.jsonl`, `metrics.csv`, `status.json`, `tv_state.json` — sample logs / state for API tests. Paths in DB rows point to `/data/captures/...` (tests should create fake image dirs and point `CCTV_DASH_CAPTURES` at it via env).
- Build a test DB: `sqlite3 tmp.sqlite < docs/reference/fixtures/schema.sql` then `sqlite3 tmp.sqlite < docs/reference/fixtures/seed.sql`.

Expected report numbers for the sample dataset (events 4):
- events=4; sent=2 (ids 1,2); suppressed=2 (ids 3,4); known=1; suggest=1 (id 3); unknown=2 (ids 2,4); confirmed=0; enrolled=1 (`enroll_status` none in seed; `service.jsonl` has 1 `enrolled` line).
- tv popups: notify_ok=3, notify_failed=0, tv_unreachable=1, firstFrameMs samples [800,900] avg 850.
- daily 2026-12-31: events=4, sent=2, suppressed=2, known=1, suggest=1, unknown=2.
