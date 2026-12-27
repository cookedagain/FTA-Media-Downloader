# Changelog

## 1.1.7 - 2026-12-27

- **Create torrent after downloads**: after a successful download FTA asks
  whether you would like it as a torrent; answering Yes opens your installed
  torrent client's own Create Torrent window (qBittorrent, Transmission or
  Deluge, or a client path set in Advanced settings) with the file path copied
  to the clipboard. FTA does not embed a torrent engine, generate generic
  `.torrent` files, upload, seed or open ports. Toggle the prompt in Settings
  (`torrent_prompt`), or use Library context menu > Create torrent in client...
  for any existing file.

## 1.1.6 - 2026-12-27

- **10 Play downloads**: fixed cached yt-dlp info selecting the synthetic
  `upgrade-attempt-1080p` `data:` playlist, which produced an empty download;
  such `__needs_testing` info is no longer reused via `--load-info-json`.
- **Fallback safety**: Lux results that point at the webpage itself (HTML) are
  rejected instead of becoming a fake MP4 stream.
- **SBS On Demand**: the rotated `auth.refresh-token` cookie returned on every
  token refresh is now saved back to the cookie file, so probes and downloads
  keep working after the first refresh.
- **Key layer**: compatible with pywidevine 1.9 (`get_license_challenge` +
  `get_keys` instead of the removed `generate_challenge`), so Widevine titles
  no longer crash before license exchange.
- **Cross-service search (Plex-style)**: the Find dialog and `fta find` now
  query JustWatch's public catalogue for the selected region (AU default) and
  list every provider carrying each matching title with Free / Subscription /
  Rent / Buy labels and direct provider links. YouTube is excluded. FTA-native
  providers show an **FTA queue** marker and can be queued straight from the
  dialog; other providers open in the browser. TVmaze network matches and
  local library/watchlist hits remain available.
- **9Now**: show pages now include shortform clips as well as full episodes,
  and `/show/season-N` pages use the API's `season=` parameter instead of
  falling through to yt-dlp's unsupported-URL error. Episode and clip titles
  come from 9Now's own cards.
- **10 Play**: show pages no longer queue the same episode twice or label it
  only with its `tpv...` ID; episode-card titles and canonical links are used.
- **10 Play sign-in**: fixed the recovery loop that imported cookies, claimed
  the service was signed in, then failed again. 10.com.au stores JWTs in
  browser local storage, so an explicit Import session click now reads those
  tokens from Firefox-family profiles, saves them under
  `config/sessions/10play.json`, refreshes them when needed and uses 10 Play's
  playback/DAI APIs for member-gated episodes. Other services keep the same
  cookie-import flow.
- **ABC iView / previews**: show pages now use the episode titles embedded in
  iView's data instead of raw video IDs; Netflix/Apple/Stan preview titles
  strip the leading "Watch " and Apple's trailing " - Show".
- **Tests**: made a history-filter test independent of the current date.

## 1.1.5 - 2026-12-26

Updates/rollback, queue quality-of-life, all yt-dlp services and optional extra tools.

- **Updates and rollback**: beta channel option (`beta_updates` / `fta update
  --beta`), skipped versions (`skipped_version`), "Install a different
  version..." for stable releases (with a `.pre-rollback` settings backup and
  restore on the next forward update), a pending-update marker finished on
  next start, and an installation self-check (first start of a version and
  Help > Check the installation) that cleans corrupt state files and 0-byte
  tool stubs and restores a stale/missing `FTA.bat` or shipped file from the
  release zip verified against `SHA256SUMS.txt` (`fta update --self-check`).
- **Queue quality-of-life**: option presets in the Advanced toolbar,
  Start later (pauses the queue and resumes it at the chosen time, with
  Cancel start), When the queue is done actions (Sleep/Hibernate or Shut
  down with a 60-second cancelable countdown, refused after failures or
  cancellations), file-size estimates in a new Queue Size column
  (`size_estimates`, `fta update --tools` and weekly helper-tool update
  checks), remembered window/column/sort/tab layout, and a single-instance
  folder lock (`.running`).
- **CLI**: `fta update --rollback VERSION`, `--beta`, `--self-check`,
  `--tools`, and `fta settings` validation for the new choices/preset/layout
  JSON.
- **All yt-dlp services**: a generated catalogue of every yt-dlp extractor
  (1,753 entries) is bundled as `fta/data/ytdlp_extractors.json` and merged
  after the 1,028 curated services; curated matches always win, hosts learned
  from successful extractions are remembered in `data/ytdlp_hosts.json`, and
  the Services tab / `fta services --origin curated|yt-dlp` can filter by
  source. yt-dlp calls now honour `ytdlp_extractor_args`, `ytdlp_impersonate`,
  `ytdlp_xff`, `ytdlp_cookies_from_browser` (explicit opt-in only),
  `ytdlp_downloader` (`aria2c`), a user plugin folder
  (`data/ytdlp-plugins/`), Deno as an optional `--js-runtimes` runtime and
  `--allow-unplayable-formats` so protected streams still expose formats.
- **Optional extra tools**: Streamlink, Lux, ytarchive, aria2c and Deno can
  be installed on demand (`fta update --extras`, the Setup wizard, Advanced
  Settings, or Tools > Install optional extras) with SHA-256 verification
  where upstream provides checksums. Streamlink and Lux act as extraction
  fallbacks after yt-dlp, aria2c can be used as yt-dlp's downloader, Deno
  helps solve JS challenges, and `use_extras` turns fallbacks off. `fta
  doctor` now reports optional tool status.

## 1.1.4 - 2026-12-25

One-click in-app updates and Windows system-tray mode.

- **One-click in-app updates**: Help > Check for updates (or
  `fta update --install`) downloads the release zip, verifies its GitHub
  SHA-256 digest, stages it beside the app, swaps the runtime files after FTA
  closes, refreshes the runtime libraries if `requirements.txt` changed, and
  restarts the new version. Downloads, settings, cookies, device files, helper
  tools and libraries are preserved; a failure rolls back to the old files.
  The daily update-check notice now points at Help > Check for updates.
- **System-tray mode (Windows)**: new Settings option keeps FTA in the
  notification area. Closing the window hides FTA (downloads, schedules and
  watchlist checks keep running); double-click the tray icon to reopen, or
  right-click for Open FTA, Open downloads folder, Check for updates and
  Quit FTA. The tooltip shows
  active downloads, start-minimized hides straight to the tray, and
  Tools > Exit FTA / Ctrl+Q still quit fully (asking first if downloads are
  active). First-run library setup now uses the same dependency pins as
  `requirements.txt` when that file is missing. A tray notification announces
  when the queue finishes while the
  window is hidden, and the tray menu's Check for updates restores the window
  first; the daily check adds any newer version to the tooltip and notifies
  via the tray when hidden. Uses only the Windows API already in the Python
  standard library.

## 1.1.3 - 2026-12-25

Library and CLI additions plus a broad hardening pass.

- **Library playlists and history tools**: export existing library media as an
  extended `.m3u8` playlist (`Export playlist...` honoring the Library filter,
  or `fta playlist` with `--search`/`--service` filters), and
  list/search download history from the CLI with JSON, CSV, `--ok`/`--failed`
  and `--service` filters and per-service stats output (`fta history`,
  including `--stats --json`).
  `fta probe --json`
  prints machine-readable resolve results, `fta get --json`,
  `fta services --json`, `fta doctor --json` and `--json` reports on
  `verify`/`repair`/`organize`/`dupes` provide machine-readable output;
  `fta batch` accepts `.m3u8` playlists, `--jobs N` for parallel downloads and
  `--skip-existing` to skip URLs whose downloaded file is already present.
  Dropping an `.m3u`/`.m3u8` playlist onto the window queues its links.
  Library history filters no longer rebuild the Recent list unless history
  changed.
- **More CLI conveniences**: `fta history --since`/`--days` time filters,
  `fta services --search`, `fta batch --dry-run`, single-item
  `fta watch check ID`, `fta log tail [-n N] [--redact]`,
  `fta settings list|get|set`, and PowerShell shell completion.
- **Hardening pass**: fixed PlayReady system ID, manifest/HLS key detection,
  cookie domain/redirect/check-url/import edge cases and path-safe cookie
  files, per-hop relay cookie rebuilds, malformed redirect and compressed
  response handling, free-proxy/relay health/TTL handling, direct-route proxy
  semantics, cross-process state locking, atomic backup/restore (including
  duplicate zip entries), subscription link resolution/audio-only queue
  propagation/retention/concurrency, DVR completion idempotency, library
  duplicate/organize/repair edge cases, metadata/NFO naming, archiver status
  checks, resolver metadata/feed/channel fixes, queue
  restart/worker-size/dedupe handling, preview metadata parsing, registry
  status overlay and updater metadata robustness, wider log path redaction,
  MPD per-ContentProtection key/licence parsing, base64 CDM device precedence,
  DVR weekday/paused-queue recovery, watchlist concurrent-check guarding,
  malformed subscription/relay/archive/metadata/key-service responses,
  UTF-8 BOM cookie exports, malformed DVR numeric fields,
  UTF-16 dropped shortcut support,
  midnight schedule handling, engine timeout/output-prefix handling,
  history stats newest-first timestamps, Windows-separator backup entries,
  malformed free-relay cache entries and license placeholders,
  audio-only setting inheritance for `fta get`, and GUI
  dialog/onboarding/sweep/export edge cases plus a more resilient UI event
  pump.
- **Protected streams**: restored the Widevine key layer. Protected titles
  crack their content keys with a user-supplied `.wvd`/base64 device file,
  cached or manual `KID:KEY` entries, learned/configured license endpoints, or
  an opt-in third-party hosted CDM fallback when no device file is installed.
  Keyed DASH/HLS downloads now decrypt with the bundled ffmpeg when Bento4
  `mp4decrypt` is not installed (the old default made every protected download
  fail after the keys were already obtained). First-run setup installs
  `pywidevine` alongside the other runtime libraries.
- **Simple mode polish**: simpler top bar (Paste, Audio only and Watch
  clipboard stay in Advanced mode; Watch clipboard moves to compact Settings),
  context-only Follow/Subscribe/Schedule strip, hidden-tab shortcuts ignored
  in Simple mode, and compact Settings now preserves 2160p and separate-SRT
  preferences. Refreshed README screenshots.

## 1.1.2 - 2026-12-24

Security hardening and simpler launchers.

- **Two simple bat files**: `FTA.bat` double-click starts the app (first run
  downloads a SHA-256-verified portable Python with curl/certutil);
  `build-fta-exe.bat` builds `dist\FTA.exe` with Tkinter through
  `tools/build_exe.py`. Desktop shortcuts use native ShellLink COM, and shell
  completion is bash-only.
- **Launcher reliability**: Python candidates must pass a Python 3.12+ and
  Tkinter check; a broken `bin\python` is replaced before extraction, download
  progress is shown, and `fta_app.py` logs startup failures and shows a
  plain-English error window instead of failing silently.
- **First-run setup on other drives**: pip's temporary folder is kept beside
  `libs/` so installing Python libraries no longer fails with WinError 17 when
  FTA is unzipped on a different drive (for example a USB stick).
- **Cookie import hardening**: browser cookies are read only on a per-service
  click (never at startup or in the background). Removed app-bound v20
  encryption/elevation and browser-debugging workarounds and unused v11
  handling; v20 cookies are reported as unsupported with guidance to use
  Firefox or paste cookies manually.
- **One-click login recovery**: a login-required error offers **Import cookies
  & retry** for that service only; after a successful import it retries the
  download once automatically.
- **Relay trust travels with the proxy**: `relay.ProxyRoute` carries whether a
  proxy is user-configured, free or unknown. Only explicit user relays and
  `FTA_PROXY` are trusted; free, unknown and resolver-supplied proxies never
  receive cookies or auth headers. Trust is never re-derived from the mutable
  free-relay cache.
- **Redirect hardening**: proxy and direct redirects drop cookie/auth headers
  when the target host changes; TLS verification stays on.
- **TLS always on**: removed the insecure TLS environment opt-out completely
  from code, docs and tests.
- **Protected streams**: Widevine key layer with a user-supplied device file
  (`.wvd` or base64), cached and manual content keys, manifest protection
  probing, learned/configured license endpoints and an opt-in hosted CDM
  fallback (Tools > Set up device file, Tools > Content keys, and `fta cdm`,
  `fta key`, `fta license` commands).

## 1.1.1 - 2026-12-24

Simple-mode interface and consumer-friendly first run.

### Simple by default

- **Home tab**: big **Paste link and Download** button, popular service tiles,
  recent downloads with **Play** / **Show in folder**, and a detected-link
  strip with **Follow this show**, **Subscribe** and **Schedule live** actions.
- **Simple / Advanced mode**: Simple mode is on by default and hides the
  1,028-row services table and Log tab; one click (top bar or Tools) brings
  all advanced tools back. Setting is remembered.
- **Guided sign-in**: clicking a service tile opens a helper that opens the
  service's own sign-in page, imports cookies from your browser, checks the
  saved session, or falls back to manual cookie import. Tiles show Ready /
  Signed in / Sign in / Region status.
- **Compact settings**: default Settings shows save folder, quality, theme,
  audio-only, subtitles, text size, start minimized and desktop shortcut;
  **Advanced settings...** opens the full dialog.

### First-run wizard and launcher

- **GUI onboarding**: welcome, automatic verified tool installation
  (yt-dlp, ffmpeg, N_m3u8DL-RE, Python libraries) with progress and status,
  download folder, simple-mode choice and optional desktop shortcut.
- **Faster launch**: normal `FTA.bat` launches no longer run the tool
  bootstrap on every start; the GUI wizard handles missing tools. **Create
  desktop shortcut** makes a direct `pythonw` shortcut.
- **Optional FTA.exe build**: `build-fta-exe.bat` builds a standalone windowed
  `dist\FTA.exe` with PyInstaller (Tkinter and runtime libraries bundled);
  config, data, downloads, logs and the downloaded tools stay portable beside
  the exe.
- **Plain-language errors**: failed downloads show a friendly message with
  one-click **Sign in**, **Retry**, **Details** and **Dismiss** actions in the
  Queue tab instead of raw engine text.

### Quality-of-life

- Drag a link, `.url` shortcut or text file onto the window to start a
  download (Windows WM_DROPFILES).
- Completion notification now includes a taskbar flash alongside the optional
  sound.
- **Text size** scaling (85%-150%), **Start minimized** option, and a
  **Create desktop shortcut** action in Tools/Settings.
- README quick start and screenshots refreshed for the simple flow.
