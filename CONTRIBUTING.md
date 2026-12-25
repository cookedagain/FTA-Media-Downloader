# Contributing to FTA

Thanks for helping make FTA better for everyone. This project favors small,
testable, honest changes: scripts only, no telemetry, no bundled binaries, and
no hidden network behavior.

## Development setup

- Python 3.12 or 3.14 on Windows (the code also avoids OS-specific APIs where
  practical; Linux/macOS support is experimental and not yet supported).
- `python -m pip install pyflakes` for the static check.
- Tkinter is used for the desktop app (included in python.org builds).

Run the checks from the repository root:

```
python -m pyflakes fta fta_app.py tests tools
python -X utf8 -m unittest tests.test_fta
python -X utf8 tools/gui_smoke.py
python -X utf8 tools/make_release.py
python -X utf8 tools/smoke_release.py
```

`tools/gui_smoke.py` builds the main window withdrawn and needs a real display
session (works on a Windows desktop, not a headless service). Set `FTA_HOME`
to a throwaway folder so it never touches your real settings.

## What to change where

- `fta/resolvers/` - one module per service resolver.
- `fta/data/services.json` - the service registry (data-only changes; update
  `docs/SERVICES.md` if you keep the catalog in sync).
- `fta/pipeline.py` - resolve -> download flow, settings wiring, library
  naming.
- `fta/engines.py` - yt-dlp / N_m3u8DL-RE / ffmpeg command construction.
- `fta/gui/` - desktop UI (`app.py` main window, `dialogs.py` tools,
  `theme.py` palettes).
- `fta/cli.py` - command line interface and flags.
- `tests/test_fta.py` - unit tests (standard library `unittest` only; pytest
  is not required).
- `docs/ci-workflow.yml` - CI workflow template (install as
  `.github/workflows/ci.yml`); runs the same checks on Python 3.12 and 3.14.

## Expectations for pull requests

1. Keep the change focused and explain the user-visible effect.
2. Add or update tests for behavior changes; keep the existing suite green on
   both Python 3.12 and 3.14.
3. Keep pyflakes clean across `fta`, `fta_app.py`, `tests` and `tools`.
4. Follow the existing style: standard library only in the runtime package,
   US spelling in UI/docs (`behavior`, `canceled`, `color`, ...), no personal
   paths or secrets in code, tests or screenshots.
5. If you add or change a runtime module in `fta/`, update
   `fta/MANIFEST.txt` so it ships in the release zip.
6. Do not commit `bin/`, `libs/`, `config/`, `data/`, `logs/`, cookies, device
   files, or anything under `recon/`.
7. A maintainer publishes releases only after explicit approval and a checksum
   verification pass; contributors should not bump versions or tag releases
   in a pull request.

## Reporting bugs and security issues

Use the issue templates for bugs and feature requests. Never paste cookie
values, device files, content keys, license URLs with tokens, or exported logs
that have not been redacted (use **Tools > Export redacted log...**).

For security/privacy problems, follow [SECURITY.md](SECURITY.md) and keep the
report free of secrets.

## Service health and registry rows

Registry rows carry a `status` field (`ok`, `blocked`, `dead`, or empty).
When a service stops resolving, include the URL you tried and what FTA showed
(diagnostics via **Help > App checkup** or `fta doctor` without secrets).
Removing a dead row should also update `docs/SERVICES.md` and any test pinning
the registry count.

## License

By contributing you agree that your contributions are licensed under
GPL-3.0-or-later (see `LICENSE`).
