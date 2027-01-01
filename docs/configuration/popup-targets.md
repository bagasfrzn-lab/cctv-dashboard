# Popup targets configuration

The canonical source is `popup.json` (version 2), read by both the dashboard and
`pipeline/motion.py` (`CCTV_DASH_POPUP_CONFIG_FILE` /
`CCTV_POPUP_CONFIG_FILE`, default `/opt/cctv/.config/cctv/popup.json`).

```json
{
  "version": 2,
  "enabled": true,
  "provider": {"type": "pipup", "base_url": "http://192.0.2.31:7979"},
  "layout": {"position": 0, "opacity": 0.9, "width": 320, "height": 180},
  "groups": {"teman": {"enabled": true, "title_en": "Visitor detected"}},
  "targets": [
    {"id": "tv", "name": "TV", "kind": "pipup", "enabled": true,
     "allow_dreaming": true, "wake_when_off": false, "timeout_s": 2.0,
     "adb_serial": null, "appearance": null,
     "candidates": [{"url": "http://192.0.2.31:7979", "media_base": "http://192.0.2.13:8099"}]},
    {"id": "tablet", "name": "Android Tablet", "kind": "pipup", "enabled": true,
     "allow_dreaming": false, "wake_when_off": false, "timeout_s": 1.5,
     "adb_serial": null, "appearance": null,
     "candidates": [
       {"url": "http://192.0.2.23:7979", "media_base": "http://192.0.2.13:8099"},
       {"url": "http://100.64.0.23:7979", "media_base": "http://100.64.0.13:8099"}
     ]}
  ]
}
```

## Target behaviour
- `candidates` are tried in order (e.g. LAN first, then Tailscale); the first
  reachable `/state` is used and the payload media URI is rewritten to that
  candidate's `media_base` + `/tv.html`.
- `allow_dreaming`: TV-style `screenOn or dreaming` gate; tablet-style active
  gate uses `screenOn and not dreaming` when false.
- `wake_when_off`: when true and the target is reachable but `screenOn=false`,
  motion/test API sends `POST /power?state=on` and polls `/state` (≤3 s) before
  `/notify`; if wake fails, test returns 502 `PiPup wake failed` and no popup is
  sent. Default `false`.
- `appearance`: optional `{ "layout": {...partial...}, "groups": { ...partial... } }`
  merged over global defaults for that target only. Dashboard target subpage
  **Appearance** supports inherit vs override.
- `adb_serial` is optional; the dashboard probe runs read-only ADB commands.
  Wireless debugging ports may rotate after adbd restarts; the probe falls back
  to `adb mdns services` for `_adb-tls-connect._tcp` matching the same host and
  reports `raw.adb_serial_used` / `raw.adb_discovered`. Remote Tailscale ADB is
  not supported by default (ADB wireless is LAN-bound); clear `adb_serial` or
  update it when the device is on a reachable network.

## Dashboard Popup page
- Add/probe targets, inspect dependencies (PiPup version, overlay, notification,
  battery whitelist, accessibility, ADB), edit candidates/behavior/appearance,
  preview/test per target. All config writes require auth, CSRF, write flag,
  backups and audit.

## Lock-screen limitation
Android hides application overlays while the lock screen (keyguard) is shown.
`wake_when_off` wakes the screen, but a PiPup overlay is usually not visible
until the device is unlocked. Keep `wake_when_off: false` if locked devices must
receive no popups; unlock/trusted-device/lock-screen activity designs are
deployment-specific.

For bilingual (EN/ID) popup title/message templates and Telegram examples, see
[notifications-bilingual.md](notifications-bilingual.md).
