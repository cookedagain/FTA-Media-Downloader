# FTA - Media Downloader

FTA is a free, open-source (GPL-3.0-or-later) media downloader for Windows. It
is portable: unzip it anywhere (including a USB drive) and run `FTA.bat`. On
first launch the setup wizard downloads FTA's helper tools into `bin\`; nothing
binary ships in the repository.

Paste a link into the link box and press **Download**: FTA identifies the
service and region, selects the best stream, and saves it into a single
library folder. The default **Simple mode** keeps the everyday flow to a few
clicks and hides expert tools until you switch to Advanced mode. No installer,
no account, no telemetry.

The desktop application is the primary interface. A command line
(`python -m fta.cli`) provides the same core operations for scripting and
automation.

## Tutorial: your first download in 5 steps

1. **Download and unzip.** Get the latest zip from [Releases](../../releases)
   and unzip it into its own folder anywhere (for example `FTA` on your
   Desktop). Keep everything inside that folder together.
2. **Start it.** Double-click `FTA.bat`. The first launch opens the setup
   wizard, downloads FTA's helper tools into `bin\`, picks your download
   folder and offers a desktop shortcut. Wait until setup finishes.
3. **Paste a link.** Copy a show, season or episode link from a supported
   service (or type a title) and paste it into the link box. In Simple mode,
   use **Paste link and Download** on the Home tab.
4. **Choose what to download.** A single episode link is ready to go. For a
   show, season, playlist or channel, FTA asks which episodes to queue. Set
   quality, audio and subtitle options in Settings if you want something
   other than the defaults.
5. **Download and find it.** Press `Enter` or **Download**. The Queue tab
   shows progress; finished files land in `downloads\` (or your chosen
   folder) and appear in the Library tab with **Play** and **Show in folder**.

If a download fails, the error bar says why in plain language and offers
**Import cookies & retry**, **Sign in**, **Retry**, **Details** or
**Dismiss**. Login-required services can be signed in from their service
tile; see [Access](#access) and [Troubleshooting](#troubleshooting).

## Quick start

- **Get it:** download the latest zip from [Releases](../../releases), unzip
  anywhere, double-click `FTA.bat`. The first launch downloads the helper
  tools into `bin\` (see [Troubleshooting](#troubleshooting) if that fails).
- **Use it:** paste a link and press `Enter` or **Download**. Click
  **Advanced mode** in the top bar for the full services list, cookies,
  relays and other expert tools. Downloads go to `downloads\` by default;
  change that with **Choose folder...** or Settings > Save downloads to.
- **Shortcuts:** press `F1` in the app or see
  [Keyboard shortcuts](#keyboard-shortcuts) below.
- **What's new:** see [CHANGELOG.md](CHANGELOG.md) and the
  [Releases](../../releases) page.
- **Build a standalone exe:** double-click `build-fta-exe.bat` (see
  [Development](#development)).
- **Something not working?** Check [Troubleshooting](#troubleshooting), or
  use `Help > Open log file` / `Tools > Export redacted log...` when reporting
  a problem.

**Contents:**
[Tutorial](#tutorial-your-first-download-in-5-steps) ·
[Quick start](#quick-start) ·
[Screenshots](#screenshots) ·
[Keyboard shortcuts](#keyboard-shortcuts) ·
[Features](#features) ·
[Settings](#settings) ·
[Command line](#command-line) ·
[Files and configuration](#files-and-configuration) ·
[Troubleshooting](#troubleshooting) ·
[Services](#services) ·
[Releases](#releases) ·
[Development](#development) ·
[License](#license) ·
[Security and privacy](#security-and-privacy)

## Screenshots

Simple Home tab with one-click download, popular service tiles and recent
downloads:

![FTA Home tab](docs/screenshots/main-window.png)

![FTA Queue tab](docs/screenshots/queue-tab.png)

![FTA Library tab](docs/screenshots/library-tab.png)

![FTA simple Settings](docs/screenshots/settings.png)

Guided sign-in helper:

![Guided sign-in](docs/screenshots/guided-signin.png)

Advanced mode restores the full services table and expert tools:

![Advanced services](docs/screenshots/services-advanced.png)

## Keyboard shortcuts

Press `F1` in the app for this list. Shortcuts work from anywhere in the main
window unless noted.

| Shortcut | Action |
|---|---|
| `Ctrl+L` | Focus the link box |
| `Enter` / `Ctrl+Enter` | Fetch links in the link box |
| `Ctrl+V` | Paste a copied link (outside text boxes) |
| `Esc` | Clear the link box / close a dialog |
| `Ctrl+F` | Focus the current tab's filter (Queue, Library, Services), or the link box on Home/Log |
| `Ctrl+1` … `Ctrl+5` | Switch tabs: Home, Queue, Library, Services, Log |
| `F5` | Refresh Library and Services |
| `Delete` | Remove the selected queue item |
| `Enter` / double-click | Reveal the selected file in Explorer or open the service site |
| `Ctrl+C` | Copy the selected service link or library source link |
| `Ctrl+,` | Open Settings |
| `Ctrl+O` | Open the downloads folder |
| `Ctrl+Q` | Quit (asks when downloads are active) |
| Close (`X`) | With system-tray mode on, hides FTA to the notification area; downloads continue |
| Tray icon | Double-click to reopen; right-click for Open FTA, Open downloads folder, Check for updates and Quit FTA |
| `F1` | Show the shortcut list |
| Right-click | Context menu on Queue, Library and Services rows (open, copy link, retry, cancel, remove) |

## Features

### Simple by default

- **Home tab** with a big **Paste link and Download** button, popular service
  tiles, recent downloads with **Play** / **Show in folder**, and a
  detected-link strip with **Follow this show**, **Subscribe** and
  **Schedule live** (shown once a link is ready).
- **Simple / Advanced mode** toggle in the top bar (or Tools). Simple mode is
  the default: just the link box and **Download** button, Home/Queue/Library
  tabs, and compact settings; Advanced mode restores the quick toolbar
  (Paste, Audio only, Watch clipboard), the full services table and Log tab.
- **Guided sign-in**: click a service tile to open its sign-in page, then
  import cookies for that one service from your browser, check the saved
  session, or paste cookies manually. Chrome/Edge v20 app-bound cookies are
  not supported; use Firefox or paste manually. On a login-required error the
  error bar offers **Import cookies & retry** for that service only and
  retries the download once automatically. Tiles show Ready / Signed in /
  Sign in / Region. 10 Play is different: its account tokens live in browser
  local storage, so its button says **Import session & retry** and reads only
  those tokens from Firefox after you sign in to 10.com.au.
- **Cross-service search (Plex-style)**: type a show or movie title into the
  Home box, or open **Find a show or movie...**, to see every streaming
  provider carrying it in AU, NZ, UK, US or CA (YouTube excluded). Each
  result lists providers with Free / Subscription / Rent / Buy labels and
  links; FTA-native sources (ABC iView, 7plus, 9Now, 10 Play, SBS, TVNZ+,
  ThreeNow, Pluto, Xumo, CBC Gem) can be queued directly, while other
  providers open in the browser. TVmaze metadata and local library/watchlist
  matches stay included.
- **First-run wizard** installs the helper tools with progress and verified
  SHA-256 checks, picks the download folder, and offers a desktop shortcut.
- **Friendly errors**: failed downloads show plain-language messages with
  one-click **Import cookies & retry**, **Sign in**, **Retry**, **Details**
  and **Dismiss** actions.
- **Quality-of-life**: drag links or files (`.url` shortcuts, text link lists,
  `.m3u`/`.m3u8` playlists) onto the window, taskbar flash when downloads
  finish, start minimized, optional **system-tray mode** (closing the window
  hides FTA while downloads continue; a tray notification appears when the
  queue finishes), and text-size scaling (85%-150%). Option presets live in
  the Advanced toolbar; the Queue has a Start later button, a Size estimate
  column (`size_estimates`), and a When the queue is done choice (Sleep/
  Hibernate or Shut down after a 60-second cancelable countdown, skipped
  after failures or cancellations); FTA remembers the window, column,
  library-sort and open-tab layout between runs and allows one copy per
  folder (`.running` lock).
- **Updates**: Help > Check for updates (beta channel optional under
  `beta_updates`, skip a version with `skipped_version`), Help > Install a
  different version... for stable releases (settings backed up to
  `settings.json.pre-rollback`), Help > Check the installation to repair
  corrupt state, 0-byte tool stubs, a stale `FTA.bat` or missing shipped
  files from the release zip, plus weekly helper-tool update checks
  (`tools_autoupdate`).

### Downloads

- **Omnibox** accepts a single link, a list of links (one per line), or a
  title (which opens title search).
- **1028 curated services** in the registry (`fta/data/services.json`; full
  list in [`docs/SERVICES.md`](docs/SERVICES.md)) plus a bundled generated
  catalogue of every yt-dlp extractor (1,753 entries in
  `fta/data/ytdlp_extractors.json`, shown as the `yt-dlp catalogue` source in
  Services), and direct media URLs (`.m3u8`, `.mpd`, `.mp4`, `.mp3`, ...).
  Curated services always win when both match a link; hosts discovered from a
  successful yt-dlp extraction are remembered in `data/ytdlp_hosts.json`.
- **Optional extra tools**: install Streamlink, Lux, ytarchive, aria2c and
  Deno on demand from the Setup wizard, Advanced Settings, Tools > Install
  optional extras or `fta update --extras` (SHA-256 verified where upstream
  publishes checksums). Streamlink and Lux are extraction fallbacks after
  yt-dlp, aria2c can download for yt-dlp, and Deno gives yt-dlp a JavaScript
  runtime; `use_extras` can turn the fallbacks off. yt-dlp options such as
  extractor args, impersonation, X-Forwarded-For, browser cookies and
  downloader are configurable in Advanced Settings.
- **Episode selection** for shows, seasons, playlists and channels: FTA asks
  which episodes to queue (Settings > Ask which episodes to queue). Whole
  seasons and playlists fan out into one queue item per episode.
- **Quality and format**: quality cap (`best`, `2160p`, `1080p`, `720p`,
  `480p`), container (`auto`, `mp4`, `mkv`), audio-only extraction (`mp3`,
  `m4a`, `flac`, `opus`, `vorbis`, `wav`), audio track preference (`auto`,
  `ec-3`, `ac-3`, `aac`, `opus`), audio language, subtitle handling (`embed`,
  `srt`, `none`), subtitle languages, and fragment threading (1-16).
- **Queue** with live progress, speed and ETA, filter box, multi-select
  cancel/retry/remove, retry-all-failed, pause/resume, duplicate suppression
  and automatic retries (`auto_retry`). Cancel terminates the engine process.
  Downloads run in parallel (configurable); closing the app with active
  downloads asks first. An optional bandwidth limit (`bandwidth_limit_kbps`,
  KB/s) caps yt-dlp downloads.
- **Watch clipboard** fills copied links into the omnibox.

### Library and metadata

- **History** records every finished download (`data/history.jsonl`) and is
  shown in the Library tab with a filter box, sortable columns, play in the
  default player, and CSV export (`Export list...`, honoring the active filter).
  The `fta history` command lists/searches history with `--json`, `--csv` and
  `--stats` output, plus `--ok`/`--failed`, `--service`, `--since` and `--days`
  filters (`--stats --json` for scripts).
- **M3U8 playlists**: export the existing library files as an extended M3U8
  playlist for VLC, Kodi or other players (`Export playlist...` in the Library
  tab, or `fta playlist` with optional `--search`/`--service` filters; the
  Library tab export honors the active filter box).
- **Provenance sidecar** `<file>.fta.json` records title, service, source page,
  UTC timestamp, stream choices, file sizes, SHA-256 and a canonical
  `metadata_sha256`.
- **Metadata**: yt-dlp saves `.info.json`, thumbnail and embedded tags; TVmaze
  enriches titles; Kodi/Jellyfin `.nfo` files are written per video.
- **Folder layouts**: `flat`, `plex`, `jellyfin` or `kodi`
  (e.g. `Show/Season 01/Show S01E02 - Title.mp4`).
- **Library tools**: verify hashes, repair missing/corrupt files (corrupt
  copies kept as `.corrupt`), organize into folders, remove duplicate copies.
- **Create torrent**: after a successful download FTA asks whether you would
  like it as a torrent; answering Yes opens your torrent client's own Create
  Torrent window (qBittorrent, Transmission or Deluge auto-detected, or a
  client path set in Advanced settings) with the file path copied to the
  clipboard. Right-click a library item > Create torrent in client... does the
  same. FTA does not embed a torrent engine, upload, seed or open ports.
  Toggle the prompt in Settings (`torrent_prompt`, `torrent_client`).
- **Archive mode**: also saves the source page as `<file>.source.html` with a
  size and SHA-256 in the sidecar.
- **Internet Archive** search, native archive.org item downloads, and Wayback
  Machine snapshot lookup.

### Automation

- **Watchlists**: follow a show page; new episodes are queued automatically
  when checked (optionally including the existing back catalog).
- **Subscriptions**: RSS/Atom/podcast feeds, YouTube channels/playlists, and
  OPML import. Each subscription supports newest-N per check, keep-latest
  retention and audio-only.
- **Scheduled recordings (DVR)**: one-off or recurring (daily, weekly,
  weekdays) recordings of live channels, with start/end padding and a live
  channel guide for CBC Gem, Xumo Play, Pluto TV and SBS On Demand. Missed
  windows reschedule; interrupted jobs recover.
- **Off-peak taping**: run watchlist/subscription checks and recordings daily
  at a chosen hour.

### Access

- **Per-service cookies**: paste a cookies.txt, `Set-Cookie:` lines, a
  `name=value; ...` header, or click **From browser** to import only the
  selected service from installed Firefox-family or Chromium-family browsers.
  Browsers are read only on that click — never at startup or in the
  background. Modern Chrome/Edge v20 app-bound cookies are **not supported**:
  use Firefox (read automatically) or paste cookies manually. Includes a
  saved-session check and an "Open sign-in page" shortcut. When a download
  says login is required, the error bar offers **Import cookies & retry** for
  that service only: it imports once and retries the download once
  automatically. For 10 Play, sign in to 10.com.au in Firefox and use
  **Import session & retry** instead: 10 Play uses local-storage JWTs rather
  than cookies, stored locally at `config/sessions/10play.json`.
- **Region relays**: split-tunnel routing for region-locked services, with
  user relays (HTTP/SOCKS5/Tor, or the bundled `tools/relay_server.py`),
  per-service route overrides and `FTA_PROXY`. Free public relay pools (run by
  third parties) are available but **off by default**; enable them explicitly
  in Settings > Behavior. Login cookies and auth headers are never sent through
  free public relays.
- **Protected streams**: Widevine key layer supporting a user-supplied device
  file (`.wvd` or base64), cached title keys and manual `KID:KEY` entries. A
  third-party hosted CDM service is available as an **opt-in** fallback when
  no device file is installed (Tools > Set up device file). Protection data
  is read from manifests (PSSH, KID, LaURL) and license endpoints can be
  learned or configured per service.
- **Generic fallback**: pages outside the registry are scanned for `og:video`,
  JSON-LD video data, `<video>`/`<source>` elements, embedded player iframes
  and linked RSS/Atom feeds.

### Interface

- **Themes**: Dark, Light, or System (follows the Windows app mode), applied
  immediately to all open windows via Settings > Downloads > Appearance.
- **Keyboard shortcuts**: full reference in [Keyboard shortcuts](#keyboard-shortcuts)
  below, or press `F1` in the app.
- **Context menus** on Queue, Library and Services rows (open file/folder,
  copy source link, retry, cancel, remove; open service site, copy site link,
  copy service ID).
- **Services tab** with region and source (curated / yt-dlp catalogue)
  filters, debounced search, and a live health check sweep that reports
  progress and can be stopped.
- **Settings** grouped into Downloads, Quality and tracks, Library, yt-dlp and
  extra tools, Behavior and Post-download command, with Restore defaults.
- **Tools menu**: in Simple mode, everyday items (Settings, Find a show or
  movie, download folder, desktop shortcut) with an **Advanced tools** submenu
  for cookies, device file, content keys, relays, watchlists, subscriptions,
  DVR, library tools, archive search, backup/restore and redacted log export.
  Advanced mode shows them all directly.
- **Help menu**: App checkup, Check for updates (offers one-click install of
  a newer portable release after verifying its SHA-256 digest), Keyboard
  shortcuts, About FTA and Open log file.
- Completion sound (once when the queue drains), keep-awake during downloads,
  2 MB log rotation with a tailing Log tab, and high-DPI awareness on Windows.
- **Safety defaults**: all first-run tool downloads are HTTPS + SHA-256
  verified, log export is redacted, and free relays / hosted CDM are opt-in.
  See [`SECURITY.md`](SECURITY.md).

## Settings

All preferences live in `config/settings.json` and are editable from
**Tools > Settings...**:

| Section | Options |
|---|---|
| Downloads | download folder, parallel downloads, appearance (dark/light/system), bandwidth limit (KB/s), auto-retry failed items |
| Quality and tracks | quality cap, container, audio format, audio track, audio language, subtitle mode, threads, subtitle languages |
| Library | folder layout, episode naming, NFO, sidecar, metadata, archive mode |
| yt-dlp and extra tools | impersonate client, X-Forwarded-For, downloader (`aria2c`), extractor args, explicit cookies-from-browser, Install optional extras (Streamlink, Lux, ytarchive, aria2c, Deno) with live status |
| Behavior | audio only, watch clipboard, system tray, free relays, notification sound, taskbar flash, keep awake, update check, beta updates, size estimates, weekly tool auto-update, use optional extra tools, When the queue is done (Nothing/Sleep/Shut down), off-peak taping hour, idle auto-check interval, episode picker, simple mode, start minimized, text size |
| Post-download command | optional command run per file with `{file}`, `{title}`, `{service}` placeholders |

The default Settings dialog is a compact simple view (save folder, quality,
theme, audio only, subtitles, text size, start minimized, system tray,
desktop shortcut); click **Advanced settings...** for the full table above.

## Command line

Run `python -m fta.cli <command>`; `python -m fta.cli --help` lists every
option.

```
probe <url> [--json]                show service, streams and notes for a link
get <url> [--json] [--out DIR] [--audio] [--duration N] [--archive] [--hook CMD]
    [--quality best|2160p|1080p|720p|480p] [--container auto|mp4|mkv]
    [--audio-format mp3|m4a|flac|opus|vorbis|wav]
    [--audio-codec auto|ec-3|ac-3|aac|opus] [--audio-lang LANG]
    [--subs embed|srt|none] [--sub-langs LANGS] [--threads N] [--rate-limit KBPS]
batch <file> [same download flags as get] [--skip-existing] [--dry-run] [--jobs N]
services [--region R] [--status S] [--search TEXT] [--origin curated|yt-dlp] [--check] [--json]
find <title> [--region R] [--json]
history [query] [--limit N] [--json] [--csv FILE] [--stats] [--ok | --failed]
    [--service SVC] [--since WHEN] [--days N]
playlist [--out FILE] [--root DIR] [--search TEXT] [--service SVC]
verify [--library DIR] [--json]
repair [--root DIR] [--dry-run] [--json]
organize [--layout plex|jellyfin|kodi|flat] [--root DIR] [--dry-run] [--json]
dupes [--root DIR] [--delete] [--json]
sub add <url> [--limit N] [--keep-latest N] [--audio] [--backlog]
sub list | remove <id> | check [id] | import <file.opml>
watch add <url> [--backlog] | list | remove <id> | check [id]
dvr add <url> --at WHEN [--duration D] [--recur daily|weekly|weekdays]
dvr list | remove <id> | cancel <id> | channels [service] | tick | run
archive search <query> [--rows N] [--mediatype T]
archive wayback <url> [--timestamp YYYYMMDD] [--download]
cookies list | import | remove | check | from-browser
cdm status | set <file|base64|@file> | remote on|off|URL
key list | add KID:KEY | remove KID | fetch <pssh|url> [license-url]
license list | set <service> <url> [--header K=V] | remove <service>
relay add|list|check|remove|route|free|speed|bench|best ...
backup [--out FILE] | restore <file> [--dry-run]
log export [FILE] | tail [-n N] [--redact]
settings list [--json] | get KEY | set KEY VALUE
update [--force] [--check] [--install] [--rollback VERSION] [--beta] [--self-check] [--tools] [--extras]
doctor [--json]
completion bash | powershell
```

`get` and `batch` accept the same quality, container, audio track/language,
subtitle, thread and rate-limit flags as Settings; flags you omit keep the
saved settings. `get --json`, `probe --json`, `find --json`, `history --json` (or
`--stats --json`), `services --json`, `doctor --json` and `--json` on the library maintenance
commands print machine-readable output for scripts. `batch --jobs N` downloads
up to N URLs in parallel; `batch --dry-run` previews a list and what
`--skip-existing` would skip. `services --search TEXT` filters the registry
by name, id, host, category, access or note; `--origin curated|yt-dlp` limits
it to curated services or the generated yt-dlp catalogue. `fta completion bash` and
`fta completion powershell` print completion scripts to load in your profile;
`fta log tail` shows the end of the app log (`--redact` masks tokens and
usernames). `fta settings list|get|set` reads or updates saved settings from
the command line. `fta update --install` checks for a newer portable release,
downloads and verifies it, and installs it (restarting FTA after the command
exits); `--rollback VERSION` installs a different stable release,
`--beta` includes pre-releases, `--self-check` repairs the installation,
`--tools` checks the helper tools for newer builds and `--extras` installs the
optional helper tools (Streamlink, Lux, ytarchive, aria2c, Deno). `fta settings set`
validates `when_done`, `presets` and `layout` values.

## Files and configuration

Everything is stored under the FTA folder (or the directory named by
`FTA_HOME`):

```
config/settings.json            preferences
config/cookies/<service>.txt    per-service browser cookies (sensitive)
config/cdm/                     device file (device.wvd or device.b64)
config/relays.json              relay profiles
config/relay_routes.json        per-service relay routes
config/licenses.json            license endpoint overrides
config/watchlists.json          watchlists
config/subscriptions.json       feed/playlist subscriptions
config/recordings.json          DVR schedule
data/history.jsonl              download history
data/keys.json                  cached content keys
data/service_status.json        health sweep results
data/ytdlp_hosts.json           hosts learned from yt-dlp extractions
downloads/                      default download folder
logs/fta.log                    application log (rotates at 2 MB)
```

## Troubleshooting

- **First launch fails or says tools are missing**: FTA downloads its helper
  tools on first run and needs an internet connection for that. Run the
  **Setup wizard...** from Tools; if the download is blocked, check
  `logs/fta.log`. `Help > App checkup` or `fta doctor` shows which tools are
  installed (`MISSING` means not fetched yet) and which optional extras are
  present; install extras from the Setup wizard, Advanced Settings or
  `fta update --extras`.
- **A service will not resolve**: click the service tile on Home and use the
  guided sign-in helper (or `Tools > Advanced tools > Import cookies...`) if
  it needs a sign-in, and set a region relay (Advanced
  `Tools > Region relays / free relays...` or `fta relay add ...`) if it is
  geo-locked. `fta probe <url>` prints service, streams and notes for a link.
- **A protected stream says a device file is needed**: supply your own device
  file in `Tools > Set up device file...`, add saved keys in
  `Tools > Content keys...`, or opt in to the third-party hosted CDM there.
- **Logs and privacy**: `logs/fta.log` rotates at 2 MB; use the Log tab or
  `Help > Open log file`. Share diagnostics with `Tools > Export redacted
  log...` (or `fta log export`), which strips tokens, cookies and paths.
- **Where is my data?**: everything lives under the FTA folder (or `FTA_HOME`);
  see "Files and configuration" above. Copying the folder to a USB drive keeps
  the app portable.
- **Reset settings**: `Settings... > Restore defaults` resets preferences only;
  cookies, device files, watchlists and downloads are untouched. Back up first
  with `Tools > Back up settings...`.
- **"Couldn't read the service list"**: the release folder is incomplete or
  `fta/data/services.json` is damaged; extract the release zip again.
- **Reporting a problem**: open an issue at
  <https://github.com/cookedagain/FTA-Media-Downloader/issues> with
  reproduction steps and a redacted log (no cookies, device files or keys).

## Services

The registry (`fta/data/services.json`) maps URLs to services and picks a
resolution path:

1. **Native yt-dlp extractors** for sites yt-dlp supports directly.
2. **Region resolvers** in `fta/resolvers/` for Australian, New Zealand and
   Canadian services, Pluto TV, and public preview layers (Netflix, Apple TV+,
   Paramount+, Plex, Stan).
3. **Your own sign-in**: for services that require an account, import your
   browser cookies for that service (Tools > Import cookies for a service,
   **From browser**, `fta cookies ...`, or the error bar's **Import cookies &
   retry**). FTA only reads browsers on that click, only uses cookies for that
   service's hosts, and reports v20 app-bound cookies as unsupported (use
   Firefox or paste manually). 10 Play instead imports its Firefox
   local-storage session tokens on the same explicit click.
4. **Generic page reader**: extracts media from pages outside the registry.
5. **Key layer**: handles protected streams found in manifests.

Adding a service is a data change: add a row to `fta/data/services.json` (id,
name, regions, hosts, home, category, resolver, engine, auth, access). Custom
resolvers are registered in `fta/resolvers/__init__.py`.

## Releases

The current release, `FTA-v1.1.6.zip`, has SHA-256
`bc5c9b5b00b03770b43c1a07442c2ef752f8e9826c3e25cb19ba37b0d659dc2b`.
VirusTotal: 0 of 66 security vendors flagged it as malicious (8 were unable
to process the file type) — [scan report](https://www.virustotal.com/gui/file/bc5c9b5b00b03770b43c1a07442c2ef752f8e9826c3e25cb19ba37b0d659dc2b/detection).

`python tools/make_release.py` builds `logs/rel<version digits>/FTA-v<version>.zip`
and `SHA256SUMS.txt` from an explicit file list (`CORE_FILES` plus
`fta/MANIFEST.txt`). The release zip contains only the scripts needed to run:
`FTA.bat`, `fta_app.py`, `requirements.txt`, `LICENSE` and the `fta/` runtime
package. Tests, docs, tools, internal notes and runtime state are not part of
the zip. The release build extracts the zip and imports FTA from it as a
verification step. `python tools/smoke_release.py` additionally checks the
`SHA256SUMS.txt` hash and runs the CLI and headless GUI smoke against the
extracted release. The CI workflow in `.github/workflows/ci.yml` (copy kept
in `docs/ci-workflow.yml`) runs pyflakes, the unit suite, the GUI smoke and
the release build on Python 3.12 and 3.14 for every push and pull request.

Versioning increments the patch number per release (`1.1.0` -> `1.1.1`),
rolling over at `.9` (`1.1.9` -> `1.2.0`).

## Development

```
python -m unittest tests.test_fta       unit test suite
python -m pyflakes fta fta_app.py tests tools
python tools/gui_smoke.py              headless GUI smoke test (optional FTA_HOME)
python tools/make_release.py           build and verify a release zip
python tools/smoke_release.py [zip]    check SHA256SUMS, CLI and GUI smoke on a release zip
build-fta-exe.bat                      optional standalone dist\FTA.exe (PyInstaller, Tk)
```

`build-fta-exe.bat` sets up Python if needed, creates an isolated
`build\exe-venv`, installs PyInstaller plus the runtime libraries, and bundles
Tkinter and `fta/data` into a windowed one-file `dist\FTA.exe`. The exe keeps
its config, data, downloads, logs and downloaded helper tools in the folder it
sits in, so it stays portable; the release zip remains scripts-only.

Environment variables: `FTA_HOME` (data/config root), `FTA_BIN` (tools
folder), `FTA_PROXY` (global proxy), `FTA_DEBUG` (debug logging). TLS
certificate verification is always on and cannot be disabled by environment.

Project layout:

```
FTA.bat                  portable launcher
fta_app.py               desktop app entry point
fta/                     runtime package (see fta/MANIFEST.txt)
  gui/app.py             main window
  gui/dialogs.py         tools dialogs, onboarding and guided sign-in
  gui/simple.py          simple-mode tiles, friendly errors, shortcut helper
  gui/dnd.py             native Windows drag-and-drop
  gui/theme.py           dark/light/system palettes and text scaling
  pipeline.py, engines.py, queue.py, registry.py, ...
  resolvers/             per-site resolvers
  data/services.json     service registry
tests/test_fta.py        unit tests
tools/                   build, smoke test and relay server scripts
docs/SERVICES.md         full service catalog
SECURITY.md              security and privacy notes
```

## Disclaimer and limitations

FTA is a personal-use downloader for media you are entitled to access. It is
provided as-is under GPL-3.0-or-later, without warranty; streaming services
and their formats can change at any time, so individual resolvers may stop
working until updated. Protected-stream support depends on your own device
file, keys or an opt-in third-party hosted CDM and is not guaranteed for every
title. Downloading may be subject to each service's terms and local copyright
law; respect them.

Known gaps in this release: CBC, Tubi, live relay routing and account-only
services have not been end-to-end verified by the maintainer; one-click
in-app updates cover the portable zip release (the optional standalone
FTA.exe still needs replacing manually); system-tray mode is Windows-only;
and Windows may show an unknown-publisher warning because the launcher
scripts are not code-signed.

## License

GPL-3.0-or-later; see `LICENSE`. Vendored libraries under `libs/` (including
`pywidevine`, GPL-3.0) keep their own licenses.

## Security and privacy

No telemetry, no accounts of its own, all state is local. See
[`SECURITY.md`](SECURITY.md). HTTPS certificates are always verified using
the certifi CA bundle installed with the runtime libraries in `libs/`.
