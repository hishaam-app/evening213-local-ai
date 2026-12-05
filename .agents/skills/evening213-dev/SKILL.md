---
name: evening213-dev
description: >-
  Use this skill when working on the evening213 local source code in this repository: running it,
  testing it, building the Windows app, cutting a release, or changing its interface.
---

# Working on evening213 local

## Commands (Windows, from the repository root)

- Run from source: `start.bat` (creates `.venv`, installs requirements, opens the app)
- Tests: `.venv\Scripts\python.exe -m unittest discover -s tests -v` (must stay green)
- Smoke test: `$env:E213_NO_AUTOLOAD="1"; .venv\Scripts\python.exe app\desktop.py --smoke-test` (prints `SMOKE_OK`)
- Build: close the running app, then `.venv\Scripts\python.exe build_app.py`
  (output: `dist\evening213 local\evening213 local.exe`)

## Releases and auto-update

Every push to `main` runs `.github/workflows/release.yml`: tests, build, then a GitHub release
`v<major.minor>.<run number>` with `evening213-local-windows.zip`. Installed apps find it through
`app/updater.py` (repository set in `app/version.py`, `GITHUB_REPO`) and install it when they close.
Never rename the zip asset or the exe: old installs look for those exact names.

## Design rules (do not break)

- Architectural-minimal: Satoshi + IBM Plex Mono, dark ink on cool paper (`--paper`, `--white`, `--ink`, `--line`).
- Hairlines instead of card boxes. Color only where it means something (`--wait`, `--ok`, `--bad`).
- No frameworks or build step in `web/`. Standard library only in `app/` except the provider SDKs.

## Architecture rules (enforced in `app/architecture.py` and `web/arch.js`)

- Claude, ChatGPT, Gemini and evening213 cloud can lead each other and every local model.
- A local / open-weight model never leads a cloud model.
- Only agents below an orchestrator can be nudged (whipped) or terminated (shot); orchestrators never.
