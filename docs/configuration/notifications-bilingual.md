# Bilingual notifications (EN / ID)

Concise English and Indonesian examples for PiPup overlay text (`popup.json`)
and Telegram bot captions/replies (`pipeline/bot.py`). All hosts, chat IDs, and
bot handles below are sanitized placeholders (`192.0.2.x`, `100.64.x.x`,
`chat_id: 0`, `@example_cctv_bot`).

## 1. Popup titles and messages (`popup.json`)

`pipeline/motion.py` selects `title_en` / `message_en` or `title_id` /
`message_id` from `popup.json` based on `site.language` (`"en"` or `"id"`) in
[site.json](site-profile.md).

Supported template variables: `{name}`, `{category}`, `{time}`, `{date}`,
`{site}`.

```json
{
  "groups": {
    "keluarga": {
      "enabled": true,
      "mode": "once",
      "duration_s": 30,
      "title_en": "Family detected: {name}",
      "title_id": "Keluarga terdeteksi: {name}",
      "message_en": "{site} · {time}",
      "message_id": "{site} · {time}"
    },
    "teman": {
      "enabled": true,
      "mode": "once",
      "duration_s": 30,
      "title_en": "Visitor detected: {name}",
      "title_id": "Tamu terdeteksi: {name}",
      "message_en": "Arrived at {time}",
      "message_id": "Tiba pukul {time}"
    },
    "service": {
      "enabled": true,
      "mode": "once",
      "duration_s": 30,
      "title_en": "Service detected",
      "title_id": "Petugas terdeteksi",
      "message_en": "{site} · {time}",
      "message_id": "{site} · {time}"
    },
    "tidak_dikenal": {
      "enabled": true,
      "mode": "persist",
      "duration_s": 0,
      "title_en": "Unknown person",
      "title_id": "Orang tidak dikenal",
      "message_en": "Check live view ({time})",
      "message_id": "Periksa kamera ({time})"
    },
    "pengawasan": {
      "enabled": true,
      "mode": "persist",
      "duration_s": 0,
      "title_en": "Monitored person: {name}",
      "title_id": "Orang pengawasan: {name}",
      "message_en": "Alert at {time} ({date})",
      "message_id": "Peringatan pukul {time} ({date})"
    },
    "diabaikan": {
      "enabled": false,
      "mode": "none",
      "duration_s": 0,
      "title_en": "Ignored",
      "title_id": "Diabaikan",
      "message_en": "",
      "message_id": ""
    }
  }
}
```

### Rendered output examples

| Group (`category`) | `site.language = "en"` | `site.language = "id"` |
|---|---|---|
| `keluarga` | `Family detected: Alex` / `Example Homelab · 08:15` | `Keluarga terdeteksi: Alex` / `Example Homelab · 08:15` |
| `teman` | `Visitor detected: Rina` / `Arrived at 14:20` | `Tamu terdeteksi: Rina` / `Tiba pukul 14:20` |
| `tidak_dikenal` | `Unknown person` / `Check live view (21:05)` | `Orang tidak dikenal` / `Periksa kamera (21:05)` |

Per-target overrides live under `targets[].appearance.groups` (for example,
shorter titles on an Android tablet at `http://100.64.0.23:7979` while keeping
full text on a TV at `http://192.0.2.31:7979`). See
[popup-targets.md](popup-targets.md).

## 2. Telegram captions and replies (`pipeline/bot.py`)

Configure Telegram with sanitized placeholders outside git:
- `site.json`: `"telegram": {"chat_id": 0}` (replace `0` locally with your chat ID)
- Mode-`0600` `telegram.env`: `TELEGRAM_BOT_TOKEN=<telegram-bot-token>` (for your bot, e.g. `@example_cctv_bot`)

### Event photo captions

`pipeline/bot.py` (`caption_for`) sends Indonesian captions by default; the
table below shows each default Indonesian caption alongside its English
equivalent:

| Case | Default Indonesian caption (`pipeline/bot.py`) | English equivalent |
|---|---|---|
| Known match | `✅ Dikenal: Alex — keluarga`<br>`08:15 WIB · Example Camera · match 0.84` | `✅ Known: Alex — keluarga`<br>`08:15 · Example Camera · match 0.84` |
| Suggested match | `❓ Mirip Rina (skor 0.62) — apakah benar Rina?`<br>`14:20 WIB · Example Camera`<br>`Reply: iya · atau: bukan, Nama, kategori` | `❓ Looks like Rina (score 0.62) — is this Rina?`<br>`14:20 · Example Camera`<br>`Reply: yes · or: bukan, Name, category` |
| Unknown face | `❓ Orang tidak dikenal · tamu-01 (ke-2)`<br>`21:05 WIB · Example Camera`<br>`Reply pesan ini: Nama, kategori`<br>`Kategori: keluarga \| teman \| service \| pengawasan \| diabaikan` | `❓ Unknown person · tamu-01 (#2)`<br>`21:05 · Example Camera`<br>`Reply to this message: Name, category`<br>`Categories: keluarga \| teman \| service \| pengawasan \| diabaikan` |
| No clear face | `👤 Orang terdeteksi — wajah tidak terlihat jelas`<br>`21:10 WIB · Example Camera`<br>`(tidak bisa didaftarkan dari capture ini)` | `👤 Person detected — face not clearly visible`<br>`21:10 · Example Camera`<br>`(cannot enroll from this capture)` |

### Reply examples (to `@example_cctv_bot` notifications)

Canonical category keys are always `keluarga`, `teman`, `service`,
`pengawasan`, and `diabaikan`.

| Action | Example user reply | Bot confirmation (default ID) | English meaning |
|---|---|---|---|
| Confirm suggestion | `iya` or `yes` (also `ya`, `betul`, `benar`) | `✅ Dikonfirmasi: Rina — teman (wajah #4)` | Confirmed `Rina` (`teman`), face template `#4` saved. |
| Reject suggestion & enroll | `bukan, Sari, service` | Enrolls `Sari` under `service` | Rejects the suggested match and enrolls `Sari` as `service`. |
| Enroll unknown person | `Alex, teman` | Enrolls `Alex` under `teman` | Creates/updates `Alex` in category `teman`. |
| Add face to existing person | `Alex` | Adds template to existing `Alex` | Reuses existing person `Alex` and their saved category. |

## Related docs

- [Popup targets configuration](popup-targets.md)
- [Site profile (`site.json`)](site-profile.md)
- [Environment variables](environment.md)
