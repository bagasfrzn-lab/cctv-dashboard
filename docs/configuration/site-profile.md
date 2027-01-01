# Site profile (`site.json`)

Portable per-deployment configuration loaded by the dashboard and pipeline
(`CCTV_SITE_CONFIG`, default `/opt/cctv/.config/cctv/site.json`). Precedence:
environment override → `site.json` → built-in placeholder defaults.

```json
{
  "version": 1,
  "site": {
    "name": "Example Homelab",
    "subtitle_en": "Garage · Local",
    "subtitle_id": "Garasi · Lokal",
    "timezone": "Asia/Jakarta",
    "utc_offset_hours": 7,
    "language": "en"
  },
  "urls": {
    "motion": "http://192.0.2.13:8099",
    "snapshot": "http://192.0.2.13:8099/poster.jpg",
    "go2rtc": "http://192.0.2.13:1984",
    "pipup": "http://192.0.2.31:7979",
    "camera_onvif": "http://192.0.2.41:8000/onvif/",
    "camera_host": "192.0.2.41",
    "camera_rtsp_port": 8554
  },
  "telegram": {"chat_id": 0},
  "paths": {
    "config_dir": "/opt/cctv/.config/cctv",
    "bot_base": "/opt/cctv/cctv-bot",
    "motion_base": "/opt/cctv/cctv-motion"
  }
}
```

- `urls.motion` is the host:port where `motion.py` serves poster/MJPEG for the
  dashboard and popup media (`/tv.html`).
- `urls.camera_onvif` / `camera_host` / `camera_rtsp_port` point to your camera;
  RTSP credentials are not stored here.
- `telegram.chat_id` is your numeric chat id (`0` is a placeholder).
- `paths.*` map runtime dirs; keep secrets outside these dirs or mode `0600`.
- Example file: `config/examples/site.example.json`. There is no real personal
  data in the example.
