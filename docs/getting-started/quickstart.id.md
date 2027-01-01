# Mulai cepat

**Bahasa:** [English](quickstart.md) | Bahasa Indonesia

Repositori ini memiliki dua bagian yang berdiri sendiri:

- **Dashboard** (`src/backend` + `src/frontend`) — FastAPI + vanilla JS, hanya
  membutuhkan Python 3.12+ (tanpa runtime Node, tanpa Docker).
- **Pipeline** (`pipeline/`) — layanan opsional capture/motion/face/Telegram
  yang menulis database SQLite dan log yang dibaca oleh dashboard.

## 1. Clone dan buat virtualenv

```bash
sudo mkdir -p /opt/cctv && sudo chown "$USER" /opt/cctv
git clone https://github.com/bagasfrzn-lab/cctv-dashboard.git /opt/cctv/cctv-dashboard
python3 -m venv /opt/cctv/cctv-dash-venv
/opt/cctv/cctv-dash-venv/bin/pip install -r /opt/cctv/cctv-dashboard/src/backend/requirements.txt
```

## 2. Buat rahasia (mode 0600)

```bash
mkdir -p /opt/cctv/.config/cctv-dash /opt/cctv/.config/cctv
chmod 700 /opt/cctv/.config/cctv-dash /opt/cctv/.config/cctv
cd /opt/cctv/cctv-dashboard/src/backend
/opt/cctv/cctv-dash-venv/bin/python -m app.auth hash-password
/opt/cctv/cctv-dash-venv/bin/python -m app.auth generate-secret
```

Simpan keluarannya ke `/opt/cctv/.config/cctv-dash/auth.env` (lihat
`config/examples/auth.env.example`), lalu jalankan `chmod 600` pada berkas
tersebut.

## 3. Konfigurasi profil situs

```bash
cp /opt/cctv/cctv-dashboard/config/examples/site.example.json /opt/cctv/.config/cctv/site.json
# edit URLs (camera/ONVIF/go2rtc/motion/PiPup), paths, timezone and chat_id
```

## 4. Jalankan

```bash
cd /opt/cctv/cctv-dashboard/src/backend
CCTV_DASH_AUTH_FILE=/opt/cctv/.config/cctv-dash/auth.env \
  /opt/cctv/cctv-dash-venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8787
```

Buka `http://127.0.0.1:8787` lalu masuk dengan kata sandi yang sudah Anda hash.

- Produksi/systemd: [installation/dashboard-only.md](../installation/dashboard-only.md)
- Stack lengkap kamera + bot + popup: [installation/full-stack.md](../installation/full-stack.md)
- Instalasi berbasis agen: [installation/agent-install.md](../installation/agent-install.md)
