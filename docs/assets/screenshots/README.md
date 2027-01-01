# Dashboard Screenshots / Tangkapan Layar Dasbor

All screenshots in this directory were captured from the real FastAPI + vanilla JS dashboard running against **synthetic demo fixtures only** — no real faces, photos, names, private/Tailscale IPs, Telegram chat IDs, tokens, or live host paths are present.

Semua tangkapan layar di direktori ini diambil dari dasbor FastAPI + vanilla JS asli yang dijalankan hanya dengan **data demo sintetis** — tanpa wajah asli, foto asli, nama asli, IP privat/Tailscale, chat ID Telegram, token, maupun path host produksi.

## Index / Indeks

| File | Dimensions / Size | Caption (EN) | Keterangan (ID) |
| --- | --- | --- | --- |
| [`dashboard-overview.png`](./dashboard-overview.png) | 1425×1565 (258.6 KB) | **Overview (Main Dashboard)** — Post-login dark UI with EN/ID bilingual toggle, read-only badge, synthetic KPI totals, offline camera fallback, bot status metrics, and recent synthetic events. | **Ringkasan (Dasbor Utama)** — Antarmuka gelap setelah login dengan tombol bahasa EN/ID, mode baca-saja, ringkasan KPI sintetis, fallback kamera luring, metrik status bot, dan daftar kejadian sintetis terbaru. |
| [`dashboard-events.png`](./dashboard-events.png) | 1440×900 (145.7 KB) | **Events** — Filterable event log showing synthetic fixture identities (`Alice`, `Alice?`, `tamu-01`), geometric placeholder thumbnails, similarity/quality scores, and Telegram delivery badges. | **Kejadian** — Daftar kejadian yang dapat difilter menampilkan identitas fiktif (`Alice`, `Alice?`, `tamu-01`), gambar pengganti geometris, skor kemiripan/kualitas, dan status pengiriman Telegram. |
| [`dashboard-popup.png`](./dashboard-popup.png) | 1425×900 (275.4 KB) | **Popup Add-on & Targets** — Read-only static configuration view loaded from `config/examples/popup.example.json`, showing sanitized RFC 5737 (`192.0.2.x`) target endpoints (`TV`, `Android Tablet`) and target health status. | **Add-on Popup & Target** — Tampilan konfigurasi statis baca-saja dari `config/examples/popup.example.json`, menampilkan endpoint target tersanitasi RFC 5737 (`192.0.2.x`) (`TV`, `Android Tablet`) serta status kesehatan target. |

## Preview

### Overview / Ringkasan
![Dashboard Overview (synthetic demo data)](./dashboard-overview.png)

### Events / Kejadian
![Dashboard Events (synthetic demo data)](./dashboard-events.png)

### Popup Add-on / Add-on Popup
![Dashboard Popup Targets (synthetic demo data)](./dashboard-popup.png)

## How Captured Without a Live Camera / Cara Pengambilan Tanpa Kamera Aktif

1. **Isolated environment**: Created a temporary Python virtual environment and temporary data directory outside the repository so no live `/opt/cctv` paths were referenced.
2. **Synthetic fixtures**: Initialized a temporary SQLite database from `docs/reference/fixtures/schema.sql`, `docs/reference/migrations/phase2b.sql`, and `docs/reference/fixtures/seed.sql`; generated abstract geometric JPEG placeholders for the event thumbnail paths; copied `docs/reference/fixtures/status.json` for synthetic bot status metrics; and kept motion log/event/state directories empty.
3. **Sanitized configuration & read-only mode**: Used `config/examples/site.example.json` (with RFC 5737 `192.0.2.x` URLs and temporary local paths), `config/examples/popup.example.json`, a temporary PBKDF2 auth env file, and kept all `CCTV_DASH_ALLOW_*` write flags disabled (`0`). No camera, ADB, TV, Telegram, or external network endpoints were called.
4. **Local capture**: Started `uvicorn app.main:app` bound to `127.0.0.1` on an unprivileged port, signed in via a browser at `1440×900` viewport, captured the three views (downscaling the full-page Overview capture from 2× to 1× CSS pixels to stay crisp and under 400 KB), verified PNG integrity and dimensions with Pillow and `file`, and removed all temporary processes and files afterward.
