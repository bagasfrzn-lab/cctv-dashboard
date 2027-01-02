# Changelog

All notable changes to this project are documented here. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.0.0/) and
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.0.3] - 2027-01-02
### Fixed
- Prevented `keluarga` visits from being downgraded to `teman`/`service` by
  subsequent motion detections or lower-priority known matches in
  `pipeline/motion.py` (`PRIORITY` now orders `service < teman < keluarga`,
  and `VisitTracker.on_detection` preserves `known=True` visit groups).
  Explicit admin downgrades to `tidak_dikenal` (`src="match"`,
  `fallback=False`) and unknown alerts continue to work.

## [1.0.2] - 2027-01-01
### Added
- Brand assets in `docs/assets/`: `logo.svg`, `logo.png` (512×512), and
  `social-preview.png` (1280×640). Logo displayed in `README.md` and
  `README.id.md`.

### Fixed
- Clarified README quickstart auth command guidance as two separate commands
  (`python -m app.auth hash-password` and `python -m app.auth generate-secret`)
  instead of a pipe in both `README.md` and `README.id.md`.

### Removed
- Removed empty `exports/.gitkeep` placeholder directory.

## [1.0.1] - 2027-01-01
### Added
- Bilingual documentation (EN/ID): Indonesian translations of `README.id.md`
  and `docs/getting-started/quickstart.id.md` with cross-linked language
  switchers.
- Bilingual (EN/ID) notification examples in
  `docs/configuration/notifications-bilingual.md` covering PiPup popup
  titles/messages and Telegram captions/replies.
- Sanitized demo screenshots (`docs/assets/screenshots/`) linked from
  `README.md` and `README.id.md`.

## [1.0.0] - 2027-01-01
### Added
- Initial public release: CCTV dashboard, auth + guarded settings/people/camera/
  popup config, pipeline sources (motion, face, Telegram bot, ONVIF/bitrate and
  PiPup guards), multi-target popup fan-out (LAN/Tailscale, appearance override,
  `wake_when_off`, read-only probe), systemd templates, installation docs and CI.
