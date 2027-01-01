# Pipeline sources

Canonical Python sources for the capture, motion/visit, face/Telegram and guard
services. They are plain files copied to runtime directories (see
[docs/installation/full-stack.md](../docs/installation/full-stack.md)); no
runtime state, models, databases or secrets live in the repository.

| Source | Typical runtime dir | Purpose |
|---|---|---|
| `motion.py`, `popup_targets.py` | `/opt/cctv/cctv-motion/` | capture, motion/visit grouping, popup fan-out |
| `face.py`, `bot.py` | `/opt/cctv/cctv-bot/` | face matching/enrollment, Telegram notifications, retention |
| `onvif_bitrate_guard.py`, `pipup_guard.py` | `/opt/cctv/cctv-motion/` | optional systemd-timer guards |
| `settings_loader.py`, `site_profile.py` | `/opt/cctv/cctv-settings/` (or installed alongside) | shared config loaders |
| `migrations/*.sql` | DB maintenance | SQLite migrations (backup before apply) |

## Run offline tests
```bash
python3 -m venv /tmp/cctv-pipeline-venv
/tmp/cctv-pipeline-venv/bin/pip install pytest numpy
/tmp/cctv-pipeline-venv/bin/python -m pytest pipeline/tests -q
```
Heavy runtime modules (`cv2`, `onnxruntime`, `insightface`, `psutil`,
`requests`, `telegram`) are stubbed by the tests; runtime dependencies are in
`pipeline/requirements.txt`.

## Deployment notes
- Copy sources to their runtime dirs after reviewing a release; restart only
  the affected user units.
- `popup_targets.py` reads targets from `popup.json` (v2 `targets[]`) with
  legacy `targets.json` and single-provider fallback; see
  [configuration/popup-targets.md](../docs/configuration/popup-targets.md).
- Migrations: back up `gallery.sqlite` before applying files under
  `pipeline/migrations/` (see the SQL headers and full-stack install guide).
- Secrets (`telegram.env`, camera/ONVIF credentials) stay in mode-`0600` files
  outside git; never commit runtime data.
