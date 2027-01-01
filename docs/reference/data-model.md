# Reference — Data Model, Logs, Fixtures

## SQLite schema (`gallery.sqlite`)

```sql
CREATE TABLE events (
    id INTEGER PRIMARY KEY, visit_id INTEGER, detected_at TEXT, captured_at TEXT,
    face_found INTEGER DEFAULT 0, quality TEXT, match_person_id INTEGER,
    match_name TEXT, match_category TEXT, match_sim REAL, other_sim REAL,
    embedding BLOB, capture_path TEXT, photo_path TEXT,
    tg_status TEXT DEFAULT 'pending', tg_attempts INTEGER DEFAULT 0,
    tg_message_id INTEGER, tg_chat_id INTEGER, tg_sent_at TEXT,
    enroll_status TEXT, enrolled_person_id INTEGER, attempt INTEGER DEFAULT 1,
    tg_last_try TEXT, suggest_person_id INTEGER, suggest_name TEXT, suggest_sim REAL,
    stranger_id INTEGER, stranger_hits INTEGER, confirm_status TEXT);
CREATE TABLE faces (
    id INTEGER PRIMARY KEY, person_id INTEGER NOT NULL, embedding BLOB NOT NULL,
    quality REAL, event_id INTEGER, created_at TEXT);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE persons (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE,
    category TEXT NOT NULL, created_at TEXT, updated_at TEXT);
CREATE TABLE strangers (
    id INTEGER PRIMARY KEY, embedding BLOB NOT NULL, quality TEXT,
    first_seen TEXT, last_seen TEXT, hits INTEGER DEFAULT 1,
    event_id INTEGER, person_id INTEGER, last_notified TEXT);
```

### Field notes

- **events**: one row per capture attempt. `quality` JSON: `score` (0–1), `px_h` (face height px in main frame), `frontal`, `sharp`, `conf`, `bright`, `usable`, `great`. `match_*` set when recognized (known zone), `suggest_*` when in doubtful zone, both NULL = unknown. `other_sim` = runner-up person similarity. `embedding` BLOB (512 float32) — **never** send to frontend. `capture_path`/`photo_path` absolute paths on dell. `tg_status` values: `sent`, `suppressed`, `pending`, `deciding`, `failed`, `dryrun`. `confirm_status`: NULL/`confirmed`/`rejected`; `enroll_status`: NULL/`enrolled`.
- **faces**: templates. `quality` float score (legacy row may be JSON string `{"score":..}` — parse defensively). `event_id` links to source event (for thumbnail via `events.photo_path`).
- **persons**: `category` in `keluarga | teman | service | pengawasan | diabaikan`.
- **strangers**: unknown-face clusters (`tamu-NN` displayed as `tamu-01` etc.), `person_id` set when promoted to person. `quality` JSON string of the best capture.

## Capture files

- Root: `/opt/cctv/cctv-bot/data/captures/<YYYY-MM-DD>/`
- Files: `<HHMMSS>_v<visit>_p<attempt>_face.jpg` (face crop) and `…_full.jpg` (frame downscaled to 1280 wide).
- Serve only if path resolves inside the configured captures dir and belongs to the DB row.

## Log JSONL formats (all lines have `ts` `"YYYY-MM-DD HH:MM:SS"` and `type`)

### bot `service.jsonl`
Types include: `start`, `backup`, `prune`, `live_open`, `live_read_fail`, `presence_on` (`visit`, `max_px_h`), `presence_start`, `presence_capture` (`visit`, `seq`, `px_h`, `frontal`, `score`, `track`, `lag_ms`), `presence_emit_skip`, `presence_reemit`, `presence_end` (`visit`, `emitted`, `scanned`, `seconds`), `event_saved` (`event`, `visit`, `attempt`, `quality`, `match`, `sim`, `suggest`, `stranger`), `tg_sent` (`event`, `message_id`, `known`, `face`), `send_suppressed` (`event`, `visit`, `attempt`, `why`), `confirm_yes`, `enrolled`, `auto_template`, `error`.

### motion `events.jsonl`
Types: `capture_open` (`ok`), `capture_lost`, `visit_start` (`visit`, `group`), `visit_end` (`visit`, `group`, `duration_s`, `reason` `still_timeout|presence_lost`), `person` (`visit`, `group`, `ratio`, `yolo_s`, `hits` [{`score`,`box`,`in_roi`,`px_h`}], `tv`, `actions`, `snap`), `motion_no_person` (`ratio`, `yolo_s`, `n_persons`), `light_change` (`shift`), `group_update` (`visit`, `group`, `name`, `src` `noface_start|match|suggest|unknown`, `actions`), `poll` (`visit`, `present`, `empty`), `error`.

### motion `tv_events.jsonl`
Types: `tv_state` (`screenOn`, `dreaming`, `visible`, `popup_id`, `firstFrameMs`, `mediaError`, `popup_age_s`), `popup_notify` (`group`, `duration`, `code`), `popup_cancel` (`code`), `tv_unreachable` (`err`).

### motion `metrics.csv`
Header: `ts,cpu_pct,load1,mem_used_pct,mem_avail_mb,motion_rss_mb,go2rtc_rss_mb,tv,frames,motion_hits,yolo_calls,persons,popups,skipped_off,visits` (`tv` ∈ on/dream/off/unreachable).

### bot `status.json`
`{ts,pid,rss_mb,queue,last_event_at,live_frames,live_age_s,poll_age_s,events,pending,persons,faces,dry_run,mode,presence}`.

### `visit_group.json`
`{visit, group, name, src, fallback, ts}` — latest bot decision for TV popup.

### PiPup `GET /state` (subset)
`{app,version,name,visible,screenOn,dreaming,popupsShown,uptime,device:{model,manufacturer,android},popups:[...],lastPopup?:{id,duration,firstFrameMs,mediaError,secondsAgo,...},power:{canWake,canSleep},control:{...}}`.

## Fixtures (synthetic only)

`docs/reference/fixtures/` contains a tiny synthetic dataset used for tests and local development:
- `schema.sql` — the schema above.
- `gallery_fixture.sqlite` is **not** committed; tests build it from `schema.sql` + `seed.sql` (or code) with fake names (Alice/Bob/Carol) and tiny random 512-d embeddings (zero/random bytes, never real).
- `events.jsonl`, `service.jsonl`, `tv_events.jsonl`, `metrics.csv`, `status.json`, `tv_state.json` — synthetic samples with fake names/times. No real family data or secrets.
