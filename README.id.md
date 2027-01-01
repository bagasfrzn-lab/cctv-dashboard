<p align="center"><img src="docs/assets/logo.png" width="120" alt="Logo CCTV Dashboard"></p>

# CCTV Dashboard & Notification Pipeline

[![CI](https://github.com/bagasfrzn-lab/cctv-dashboard/actions/workflows/ci.yml/badge.svg)](https://github.com/bagasfrzn-lab/cctv-dashboard/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

**Bahasa:** [English](README.md) | Bahasa Indonesia

Dashboard CCTV self-hosted, pipeline deteksi wajah/kejadian, dan relay notifikasi
popup. Mengubah kamera RTSP lokal menjadi stack pemantauan privat berbasis LAN
dengan dashboard web dwibahasa (EN/ID), peringatan Telegram, dan popup PiPup di
Android TV serta tablet (failover LAN + Tailscale). Tanpa Docker, tanpa akun
cloud, dan tanpa akses publik.

## Fitur

- **Tampilan langsung & galeri kejadian** — halaman live MJPEG, snapshot poster,
  kejadian, orang dikenal, orang tidak dikenal, dan laporan berbasis database
  SQLite lokal.
- **Pipeline gerak + wajah** (`pipeline/`) — capture OpenCV, deteksi
  orang/wajah, pengelompokan kunjungan, notifikasi bot Telegram, dan pembersihan
  retensi.
- **Helper CCTV / ONVIF** — info kamera, preset/pengaturan PTZ (penulisan
  terjaga), dan penjaga bitrate.
- **Target popup** — fan-out HTTP PiPup ke banyak perangkat Android dengan
  fallback kandidat LAN/Tailscale, override tampilan per target,
  `wake_when_off`, dan pemeriksaan perangkat/ADB hanya-baca.
- **Utamakan keamanan** — flag penulisan terjaga (nonaktif secara bawaan),
  pemeriksaan CSRF/origin, cadangan berstempel waktu, log audit append-only,
  rollback, dan batasan keamanan eksplisit yang didokumentasikan di
  [Arsitektur](docs/architecture/overview.md).
- **Tanpa Docker / Tanpa runtime Node** — FastAPI + frontend vanilla JS;
  Python 3.12+ untuk backend, Python 3.10+ untuk pipeline.

## Tangkapan layar

> Data demo sintetis (*Synthetic demo data*) — contoh situs tersanitasi tanpa tayangan kamera atau data pribadi asli.

- **Ringkasan dashboard** — tampilan langsung, deteksi terbaru, dan status layanan.
  ![Ringkasan dashboard (Data demo sintetis)](docs/assets/screenshots/dashboard-overview.png)
- **Kejadian & galeri** — lini masa deteksi, orang dikenal, dan tinjauan orang tidak dikenal.
  ![Kejadian dan galeri (Data demo sintetis)](docs/assets/screenshots/dashboard-events.png)
- **Target popup** — pengiriman PiPup multi-target, pemeriksaan perangkat, dan override tampilan.
  ![Target popup (Data demo sintetis)](docs/assets/screenshots/dashboard-popup.png)

## Mulai cepat (khusus dashboard)

```bash
git clone https://github.com/bagasfrzn-lab/cctv-dashboard.git /opt/cctv/cctv-dashboard
python3 -m venv /opt/cctv/cctv-dash-venv
/opt/cctv/cctv-dash-venv/bin/pip install -r /opt/cctv/cctv-dashboard/src/backend/requirements.txt
cp /opt/cctv/cctv-dashboard/config/examples/auth.env.example /opt/cctv/.config/cctv-dash/auth.env
# buat hash dan secret dengan dua perintah terpisah:
#   python -m app.auth hash-password
#   python -m app.auth generate-secret
# edit paths/URLs in config/examples/site.example.json → /opt/cctv/.config/cctv/site.json
cd /opt/cctv/cctv-dashboard/src/backend
/opt/cctv/cctv-dash-venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8787
```

Buka `http://127.0.0.1:8787`. Panduan lengkap:
- [Instalasi khusus dashboard](docs/installation/dashboard-only.md)
- [Instalasi stack lengkap](docs/installation/full-stack.md)
- [Daftar periksa instalasi agen](docs/installation/agent-install.md)

## Arsitektur

```text
Camera (RTSP/ONVIF) ──► go2rtc ──► motion/face pipeline ──► gallery.sqlite
                               │              │
                               │              ├─► Telegram bot
                               │              └─► PiPup targets (TV / tablet)
                               └─► MJPEG / poster ◄── FastAPI dashboard (read/write)
                                                        └─► browser (EN/ID)
```

Lihat [docs/architecture/overview.md](docs/architecture/overview.md) untuk alur
data, port, path, dan batasan kepercayaan. Diagram tersedia di
[docs/assets/architecture.svg](docs/assets/architecture.svg).

## Struktur repositori

```text
src/backend/       FastAPI API + auth + guarded settings/popup/camera stores
src/frontend/      Vanilla JS SPA (EN/ID), CSS, dan aset statis
pipeline/          Capture/motion/face/Telegram/ONVIF/guards (sumber kanonis)
  migrations/      Migrasi SQLite untuk pipeline
deploy/systemd/    Contoh unit user systemd (path menggunakan /opt/cctv)
config/examples/   Contoh berkas konfigurasi dan env yang tersanitasi
docs/              Dokumentasi instalasi, konfigurasi, operasional, pengembangan
docs/reference/    Kontrak API, model data, skema pengaturan, fixture, migrasi
scripts/           Skrip bantu verifikasi
```

## Konfigurasi & operasional

- [Profil situs](docs/configuration/site-profile.md) — URL, path, zona waktu.
- [Variabel lingkungan](docs/configuration/environment.md) — env backend/pipeline.
- [Target popup](docs/configuration/popup-targets.md) — fan-out TV/tablet dan pemeriksaan perangkat.
- [Deployment systemd](docs/operations/systemd.md) — unit, timer, log.
- [Pemecahan masalah](docs/operations/troubleshooting.md) — keep-alive TV,
  rotasi port ADB/mDNS, Tailscale, keterbatasan overlay layar kunci.

Semua rahasia runtime disimpan dalam berkas env bermode `0600` di luar
repositori. Jangan pernah meng-commit `auth.env`, `telegram.env`, `camera.env`,
database, hasil tangkapan, atau token.

## Pengembangan & pengujian

```bash
# backend
/opt/cctv/cctv-dash-venv/bin/python -m pytest src/backend/tests -q
# pipeline (offline; heavy deps stubbed)
python3 -m venv /tmp/cctv-pipeline-venv
/tmp/cctv-pipeline-venv/bin/pip install pytest numpy
/tmp/cctv-pipeline-venv/bin/python -m pytest pipeline/tests -q
```

CI menjalankan kedua suite pengujian ditambah `node --check` pada JS frontend
(lihat `.github/workflows/ci.yml`). Lihat
[docs/development/testing.md](docs/development/testing.md).

## Keamanan

Laporkan kerentanan secara privat — lihat [SECURITY.md](SECURITY.md).
Endpoint tulis dinonaktifkan secara bawaan dan memerlukan flag
`CCTV_DASH_ALLOW_*` eksplisit, autentikasi, pemeriksaan CSRF/origin, cadangan,
dan log audit.

## Lisensi

[MIT](LICENSE) © 2027 bagasfrzn-lab
