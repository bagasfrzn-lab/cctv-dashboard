# Security Policy

## Reporting a vulnerability
Please email the maintainer privately (see the GitHub profile for contact) or
open a private security advisory on GitHub. Do not open a public issue for
exploitable vulnerabilities.

## Operational security notes
- This project is designed for a trusted LAN or a private Tailscale tailnet.
  Do not expose the dashboard, ONVIF control or PiPup/ADB ports to the public
  internet.
- Keep `auth.env`, `telegram.env`, `camera.env`, databases and captures in
  mode `0600` outside the repository.
- Write endpoints are disabled by default (`CCTV_DASH_ALLOW_WRITES=0`,
  `CCTV_DASH_ALLOW_CAMERA_CONTROL=0`, `CCTV_DASH_ALLOW_PEOPLE_WRITES=0`,
  `CCTV_DASH_ALLOW_ADDON_WRITES=0`). Enable only what you need.
- Use strong unique passwords and HTTPS (or a private network) for the UI.
- Never commit tokens, password hashes, private keys, camera captures or real
  personal data in issues/PRs/screenshots.
