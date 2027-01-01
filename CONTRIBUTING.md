# Contributing

1. Open an issue describing the bug/feature.
2. Create a branch from `main`: `feat/<short-name>` or `fix/<short-name>`.
3. Keep changes focused; add/update tests (backend `pytest`, pipeline offline tests).
4. Run `python -m pytest src/backend/tests -q` and
   `python -m pytest pipeline/tests -q`; run `node --check` on changed JS.
5. Open a PR with a clear description, test evidence and any config/migration
   notes. Do not include secrets, personal data or screenshots with real faces.
6. Releases use SemVer tags (`v1.0.0`, `v1.0.1`, …) and GitHub Releases.

By contributing you agree your contributions are licensed under the MIT License.
