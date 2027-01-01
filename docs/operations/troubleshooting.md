# Troubleshooting

## TV / Android PiPup device shows online but popup does not appear
1. Check the device `/state`: `curl http://<device>:7979/state` (`screenOn`,
   `dreaming`, `visible`, `permissions.overlay`).
2. Verify overlay permission and foreground service/ADB permissions; on TCL
   Android TV enable PiPup accessibility keep-alive (Settings → Developer /
   accessibility service `nl.rogro82.pipup/...PiPupAccessibilityService`) to
   stop the vendor freeze manager from freezing PiPup. Check
   `oom_score_adj` is lowered and `adb shell dumpsys power` shows Awake.
3. Watchdog `pipup_guard` probes `/state` and (when ADB device is present and
   awake) restarts `nl.rogro82.pipup/.PiPupService`; run its timer/log.

## ADB wireless "toggle is on" but probe fails (port rotation)
Wireless debugging uses a random TLS port that changes when `adbd` restarts
(lock/Wi-Fi power save/network changes); the toggle stays on
(`adb_wifi_enabled=1`). AOSP disables wireless debugging only on Wi-Fi off /
disconnect / BSSID change; `adb_allowed_connection_time` (default 7 days)
controls key auto-auth expiry. The dashboard probe auto-discovers the current
port via `adb mdns services` (`_adb-tls-connect._tcp` matching the same host)
and reports `raw.adb_serial_used` / `raw.adb_discovered`. If the device is on a
different network (e.g. Tailscale away), ADB wireless is usually unreachable —
the probe shows a red ADB timeout while PiPup/Tailscale routing still works.

## Popup works on LAN but not Tailscale
Ensure tablet Tailscale is on and the peer is reachable (`tailscale status`);
add both LAN and Tailscale candidates in `popup.json` with their respective
`media_base` (motion media must be reachable from the device's network). The
dashboard `/test`/motion tries candidates in order; check `logs/popup_targets.jsonl`
for `skipped unreachable` vs `ok`.

## Locked tablet wakes but no popup visible
Android hides `TYPE_APPLICATION_OVERLAY` while the lock screen is showing
(`mDreamingLockscreen=true`, focused `NotificationShade`) even if PiPup reports
`visible=true`. `wake_when_off` wakes the screen only; unlock the device (or use
trusted/smart-lock policy) for overlay visibility. Keep `wake_when_off=false`
to avoid waking locked devices.

## Dashboard API 401/403/429
- 401: missing/expired login cookie or `auth.env` wrong.
- 403 on writes: enable the matching `CCTV_DASH_ALLOW_*` flag and send
  `X-CCTV-CSRF: 1` + same-origin `Origin` header; confirm auth file permissions.
- 429 on `/test`: 3-second cooldown between test popups.

## Tests / dev
See `docs/development/testing.md`; pipeline tests are fully offline and stub
heavy modules (`cv2`, `onnxruntime`, `insightface`, `psutil`, `requests`,
`telegram`).
