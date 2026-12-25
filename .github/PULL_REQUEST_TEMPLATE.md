## What this changes

<!-- One or two sentences on the user-visible effect. -->

## How it was tested

- [ ] `python -m pyflakes fta fta_app.py tests tools`
- [ ] `python -X utf8 -m unittest tests.test_fta`
- [ ] `python -X utf8 tools/gui_smoke.py` (with a throwaway `FTA_HOME`)
- [ ] `python -X utf8 tools/make_release.py` (only if ship files changed)

## Checklist

- [ ] No secrets, cookies, device files, personal paths or binaries included.
- [ ] Runtime changes stay standard-library only; new `fta/` modules are in
      `fta/MANIFEST.txt`.
- [ ] US spelling in UI and docs (`behavior`, `canceled`, `color`, ...).
- [ ] No version bump or release tag in this PR (releases need maintainer
      approval).
