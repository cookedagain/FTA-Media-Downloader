# Security & privacy

FTA is a local desktop tool. It has no server, no telemetry and no accounts of
its own.

## Where your data lives

Everything is written under the FTA folder (or `FTA_HOME`):

- `config/settings.json` - preferences
- `config/cookies/<service-id>.txt` - **your browser sessions** (Netscape cookie
  files). Treat these like passwords: anyone with these files can act as you on
  that service until the cookies expire. They are never uploaded, never
  bundled, and never sent through a free public relay (FTA strips cookies and
  auth headers when a free relay is selected).
- `config/cdm/` - the user-supplied device file (`.wvd` or decoded from
  `device.b64`), plus `FTA_CDM` / `FTA_CDM_B64` if you set them
- `config/relays.json`, `config/relay_routes.json` - relay profiles you added
- `config/licenses.json` - license endpoints you added
- `data/history.jsonl`, `data/keys.json`, `data/free_relays.json` - history,
  cached content keys and cached free-relay checks
- `logs/fta.log` - plain text log (URLs you opened, no cookie values)

## Browser cookie import

Browser cookie databases are read only after an explicit click for one service
(guided sign-in, **From browser**, `fta cookies from-browser`, or the
login-required error bar's **Import cookies & retry**). FTA never scans
browsers at startup, in the background, or for other services. It reads the
databases read-only via a temporary copy and writes only the matching hosts to
`config/cookies/<id>.txt`. On Windows, classic v10 Chromium cookies are
decrypted with the local DPAPI-protected key on your machine; modern v20
app-bound cookies are not supported and are reported with guidance to use
Firefox or paste cookies manually. FTA never launches, debugs, or injects into
a browser. Nothing leaves the machine.

## Free public relays

Free relays are third-party proxies operated by others and are **off by
default**. They are only used when you enable "Use free public relays" in
Settings (or `fta relay free` / `use_free_relays` in settings). When enabled, FTA
only routes region-locked service traffic through them (split tunnel),
verifies the exit country over HTTPS before caching, and never sends cookie
files or auth headers (`Cookie`, `Authorization`, token/API-key/session
headers) through them. Relays you add yourself and `FTA_PROXY` are treated as
trusted, user-configured routes. For anything you rely on, use your own relay
(`tools/relay_server.py` on a server you control).

## Hosted CDM service

If you do not supply your own device file (`.wvd` / `device.b64`), Settings
offers a third-party hosted CDM service, **off by default**. With it enabled, license challenges are
sent to that third-party endpoint; your cookies still stay on your machine and
are used directly against the streaming service. Disable it to keep everything
local, and add your own device file when you can.

## First-run downloads and updates

- All first-run tool downloads (`yt-dlp`, `ffmpeg`, `N_m3u8DL-RE`, portable
  Python) go over HTTPS with certificate verification and are refused if a
  URL is plain HTTP.
- Every downloaded tool is checked against the publisher's SHA-256 digest
  before it is written into `bin/` (GitHub release asset digests, or
  gyan.dev's `.sha256` sidecar). A missing or mismatched digest aborts the
  setup with an error; nothing unverified is installed.
- "Check for updates" only reads release metadata from the GitHub API. FTA
  does not download or run an update by itself; the release page shows the
  asset SHA-256 and the release zip is scripts only (no binaries).
- Release zips carry `SHA256SUMS.txt`; verify it before running a build you
  did not compile yourself.
- The optional post-download command runs a command you type yourself against
  each finished file. Leave it empty unless you trust the command.

TLS certificates are always verified (using the certifi CA bundle installed
with the runtime libraries in `libs/`); there is no insecure opt-out.
Exported logs (Tools > Export redacted log...) are redacted: tokens and
signed URL parameters, `Cookie`/`Set-Cookie`/`Authorization` headers, bearer
tokens, proxy credentials and Windows usernames are replaced with `***`.

## Reporting

Open an issue at <https://github.com/cookedagain/FTA-Media-Downloader/issues>
with reproduction steps (no cookie values, no device files, no keys).
