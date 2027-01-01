# Reference — Settings Description Schema (Phase 1.1, read-only)

Backend serves `GET /api/settings/current` with the existing top-level fields **plus** `settings: [SettingItem, ...]` (see schema below). Values come from the bundled JSON (`src/backend/config/current_settings.json`) so Phase 1 stays read-only. All descriptions are provided in **both English and Indonesian**; UI shows the active language from the i18n toggle.

## `SettingItem` shape

```json
{
  "key": "KNOWN_SIM",
  "label_en": "Known threshold",
  "label_id": "Ambang dikenal",
  "category": "face",
  "type": "number",                 // number | time | count | select | text | polygon
  "unit": "",                       // "" | "s" | "days" | "faces"
  "min": 0.35, "max": 0.85, "step": 0.01,
  "default": 0.50,
  "current": 0.50,
  "description_en": "...",
  "description_id": "...",
  "effect_low_en": "...", "effect_low_id": "...",
  "effect_high_en": "...", "effect_high_id": "...",
  "restart_required": true,
  "advanced": false
}
```
For `select`: `options: [{"value":"presence","label_en":"Presence scanning","label_id":"Scanning kehadiran"}, ...]`, no min/max. For `polygon`: `value`: array of points, `note`. `restart_required` = whether changing it would need a service restart (all true for now; shown as a chip in read-only view).

## Items (values = current 2026-12-31; ranges recommended)

| key | type | current | min–max step | cats | label EN / ID |
|---|---|---|---|---|---|
| `KNOWN_SIM` | number | 0.50 | 0.35–0.85 / 0.01 | face | Known threshold / Ambang dikenal |
| `KNOWN_MARGIN` | number | 0.12 | 0.05–0.30 / 0.01 | face | Known margin / Margin dikenal |
| `AUTO_LEARN_SIM` | number | 0.65 | 0.50–0.90 / 0.01 | face | Auto-template threshold / Ambang auto-template |
| `AUTO_LEARN_MARGIN` | number | 0.15 | 0.05–0.30 / 0.01 | face | Auto-template margin / Margin auto-template |
| `SUGGEST_LOW` | number | 0.40 | 0.30–0.60 / 0.01 | face | Suggest lower bound / Batas bawah "Mirip X" |
| `SUGGEST_MARGIN` | number | 0.10 | 0.05–0.25 / 0.01 | face | Suggest margin / Margin suggest |
| `AUTO_TEMPLATE_MAX` | count | 25 | 5–50 / 1 | face | Max templates per person / Maks template per orang |
| `TEMPLATE_DEDUPE_SIM` | number | 0.92 | 0.85–0.99 / 0.01 | face | Template duplicate cutoff / Ambang template duplikat |
| `AUTOQ_FRONTAL` | number | 0.60 | 0.30–0.95 / 0.05 | face | Auto-template min frontal / Frontal minimum auto-template |
| `AUTOQ_SHARP` | number | 0.50 | 0.20–0.95 / 0.05 | face | Auto-template min sharpness / Ketajaman minimum auto-template |
| `UNKNOWN_REPEAT` | time | 120 | 30–600 / 10 | notifications | Unknown repeat interval / Jeda ulang unknown |
| `UNKNOWN_SCORE_JUMP` | number | 0.10 | 0.05–0.30 / 0.01 | notifications | Early unknown re-notify score jump / Lonjakan skor notif ulang |
| `KNOWN_REPEAT` | time | 300 | 60–900 / 30 | notifications | Known repeat interval / Jeda ulang dikenal |
| `SUGGEST_REPEAT` | time | 300 | 60–900 / 30 | notifications | Suggest repeat interval / Jeda ulang suggest |
| `STILL_TIMEOUT_UNKNOWN` | time | 180 | 60–600 / 30 | visits | Unknown visit timeout / Timeout visit tak dikenal |
| `STILL_TIMEOUT_KNOWN` | time | 600 | 120–1800 / 60 | visits | Known visit timeout / Timeout visit dikenal |
| `PERSIST_POLL` | time | 8 | 3–25 / 1 | tv | Persist popup poll interval / Interval poll popup persisten |
| `PERSIST_EMPTY_STOP` | count | 2 | 1–5 / 1 | tv | Empty polls to cancel popup / Poll kosong sebelum tutup |
| `COOLDOWN` | time | 120 | 30–600 / 30 | tv | Popup cooldown / Jeda antar popup sekali |
| `QUIET_HOURS` | text | "21:00–07:00" | — | tv | Quiet hours / Jam tenang |
| `POPUP_W` | count | 320 | 240–640 / 20 | tv | Popup width / Lebar popup |
| `POPUP_H` | count | 180 | 135–360 / 15 | tv | Popup height / Tinggi popup |
| `POPUP_TITLE_SIZE` | count | 11 | 9–20 / 1 | tv | Popup title size / Ukuran judul popup |
| `POPUP_CORNER_RADIUS` | count | 12 | 0–24 / 1 | tv | Popup corner radius / Radius sudut popup |
| `PRESENCE_LINGER` | time | 120 | 30–300 / 30 | capture | Presence linger / Presence bertahan |
| `MAX_FACES_PER_WINDOW` | count | 5 | 1–10 / 1 | capture | Max faces per frame / Maks wajah per frame |
| `CAPTURE_MODE` | select | presence | presence/window | capture | Capture mode / Mode capture |
| `YOLO_CONF` | number | 0.35 | 0.20–0.60 / 0.05 | detection | YOLO confidence / Confidence YOLO |
| `MIN_RATIO` | number | 0.006 | 0.002–0.050 / 0.001 | detection | Motion gate threshold / Ambang gerak |
| `DEBOUNCE_FRAMES` | count | 2 | 1–5 / 1 | detection | Motion debounce frames / Debounce gerakan |
| `LIVE_YOLO_GAP` | time | 0.8 | 0.4–2.0 / 0.1 | detection | Live overlay YOLO interval / Interval YOLO live |
| `ROI` | polygon | 4 points | — | detection | Detection ROI polygon / Poligon ROI deteksi |
| `RETENTION_DAYS` | count | 7 | 1–30 / 1 | storage | Capture/event retention (days) / Retensi capture (hari) |
| `STRANGER_RETENTION_DAYS` | count | 30 | 1–90 / 1 | storage | Unknown cluster retention (days) / Retensi tamu (hari) |

## Description content requirement (EN + ID, precise)

For every item write: `description` (what it does, one sentence), `effect_low` (what happens at low/small end), `effect_high` (at high/large end). Examples (use same style for all):

- `KNOWN_SIM`: desc EN "Cosine similarity needed to call a face a known person." Low EN "Lower = more people recognized, but look-alike false matches become more likely." High EN "Higher = stricter matching; familiar faces may fall into 'Mirip X' or unknown." (ID equivalents: "Nilai kemiripan (cosine) agar wajah disebut orang dikenal." / "Lebih kecil = lebih banyak orang dikenali, tapi risiko salah kenal orang mirip naik." / "Lebih besar = lebih ketat; wajah familiar bisa masuk 'Mirip X' atau unknown.")
- `AUTO_LEARN_SIM`: desc "Similarity needed (plus margin) before a confident match is auto-added as a new template." Low "More templates are learned, but weak/blurry templates can pollute the gallery." High "Only very strong matches auto-learn; gallery learns slower."
- `STILL_TIMEOUT_UNKNOWN` / `STILL_TIMEOUT_KNOWN`: desc "How long a visit stays open after the last person detection before it resets." Low "Visits reset quickly: returning visitors are treated as new (more popups/notifications)." High "Visits stay open longer: fewer duplicate popups, but a new arrival within the window shares the visit."
- `PERSIST_POLL`: desc "How often the persistent 'Unknown person' popup checks whether a person is still present." Low "Popup closes faster after people leave, slightly more polling." High "Popup lingers longer after leaving."
- `COOLDOWN`: desc "Minimum gap between two one-time popups (Family/Visitor/Service)." Low "Popups can appear for back-to-back arrivals." High "Some arrivals may be silent after a recent popup."
- `UNKNOWN_REPEAT` / `UNKNOWN_SCORE_JUMP`: desc "Minimum gap between unknown-person notifications, bypassed when the new face score is better than the last by UNKNOWN_SCORE_JUMP." Low "More notification chatter for the same stranger." High "Fewer unknown messages; a much better photo still re-notifies via score jump."
- `AUTO_TEMPLATE_MAX`: desc "Maximum face templates stored per person." Low "Gallery fills fast; new captures replace lowest-scoring template sooner." High "More variety covered; match matrix larger (tiny cost) and more old templates kept."
- `TEMPLATE_DEDUPE_SIM`: desc "Cosine above which a new template is considered a duplicate and skipped." Low "More duplicates allowed (gallery grows)." High "Only very different faces are added."
- `ROI`: desc "Normalised polygon (x,y pairs) on the 640×360 sub-stream where person detection is accepted."
- `RETENTION_DAYS` / `STRANGER_RETENTION_DAYS`: desc "Days before captures/events (or unnamed visitor clusters) are pruned." Low "Saves disk, shorter history." High "Longer history, more disk used."
- `YOLO_CONF` / `MIN_RATIO` / `DEBOUNCE_FRAMES`: desc detection sensitivity; low "More detections, more false positives from shadows/leaves"; high "Fewer false triggers, may miss small/partial people".
- `LIVE_YOLO_GAP`: desc "Seconds between YOLO runs while the dashboard live view is open (only then; auto-stops 15 s after leaving)." Low "Smoother boxes, ~10–20% one CPU core"; high "Lighter CPU, boxes refresh slower".

## Frontend config view (worker T7, after T6 i18n merge)

- Group items by category (Kategori: Wajah / Face, Notifikasi / Notifications, Visit, TV, Capture, Deteksi / Detection, Penyimpanan / Storage) with readable section headers.
- Each item rendered as a clickable card/row showing label + current value; clicking expands (details/accordion) to show:
  - description paragraph
  - `effect_low` and `effect_high` (two side boxes: "Nilai kecil / Low" and "Nilai besar / High") using active language
  - range `min – max` (+ unit) and default
  - a **slider input** (`<input type="range" min max step value=current disabled>`) with the value displayed — read-only Phase 1 (disabled, label "Read-only — editing comes in Phase 2" / "Baca-saja — edit tersedia di Fase 2")
  - chip "butuh restart / restart required" if restart_required
  - advanced items collapsed under an "Advanced / Lanjutan" toggle; search box optional nice-to-have (filter by key/label).
- Must be fully localised EN/ID via the i18n dictionary from T6 (no hardcoded strings in the view).
