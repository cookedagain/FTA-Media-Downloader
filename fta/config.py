"""Paths and persistent state for FTA.

Everything lives under the install folder (portable, USB-stick friendly):
  config/settings.json   user preferences
  config/cookies/        optional per-service cookie files (Netscape format)
  config/cdm/            key-layer device files (optional)
  data/history.jsonl     one JSON record per completed download
  data/keys.json         cached content keys
  downloads/             default output folder
  logs/                  app log
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

from . import VERSION


def _is_frozen() -> bool:
    """True inside a PyInstaller-built FTA.exe."""
    return bool(getattr(sys, "frozen", False))


def install_dir() -> Path:
    env = os.environ.get("FTA_HOME")
    if env:
        return Path(env)
    if _is_frozen():
        # Portable data/config/bin/downloads live next to FTA.exe (not in the
        # temporary one-file extraction dir).
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def config_dir() -> Path:
    return install_dir() / "config"


def data_dir() -> Path:
    return install_dir() / "data"


def logs_dir() -> Path:
    return install_dir() / "logs"


def bin_dir() -> Path:
    env = os.environ.get("FTA_BIN")
    if env:
        return Path(env)
    return install_dir() / "bin"


def code_dir() -> Path:
    if _is_frozen():
        # Bundled data files are unpacked under PyInstaller's _MEIPASS.
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parent.parent


def libs_dir() -> Path:
    """Vendored runtime libraries: beside the app (or FTA_HOME), falling back
    to the code tree when FTA_HOME is pointed elsewhere (tests, portable data)."""
    p = install_dir() / "libs"
    if p.is_dir():
        return p
    return code_dir() / "libs"


def downloads_dir() -> Path:
    raw = str(settings().get("download_dir") or "").strip()
    if not raw:
        return install_dir() / "downloads"
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = install_dir() / p
    return p


DEFAULTS = {
    "download_dir": "",
    "max_concurrent": 2,
    "window_geometry": "",
    "first_run": True,
    "onboarded": False,             # first-run wizard has been completed
    "simple_mode": True,            # default simple UI; False = advanced mode
    "start_minimized": False,
    "tray_mode": False,             # keep FTA in the system tray; close hides it
    "ui_scale": 1.0,                # 0.75 .. 2.0 font scale
    "theme": "dark",                # dark | light | system
    "use_free_relays": False,       # third-party public proxies: opt-in only
    "audio_only": False,
    "watch_clipboard": True,
    "archive_metadata": True,
    "archive_mode": False,
    "write_sidecar": True,
    "write_nfo": True,
    "episode_naming": True,
    "library_layout": "flat",
    "subtitle_langs": "en.*,en",
    "notify_sound": True,
    "notify_flash": True,
    "keep_awake": True,
    "check_updates": False,
    "schedule_enabled": False,
    "schedule_hour": 3,
    "watch_interval_minutes": 240,
    "post_hook": "",
    "remote_cdm": False,             # third-party hosted CDM: opt-in only
    "key_service_url": "",
    "quality_preference": "best",   # best | 2160p | 1080p | 720p | 480p
    "container_preference": "",     # "" auto | mp4 | mkv
    "audio_format": "mp3",          # mp3 | m4a | flac | opus | vorbis | wav
    "ask_episodes": True,           # ask which episodes to queue on show links
    "subtitle_mode": "embed",       # embed | srt | none
    "audio_language": "",           # preferred audio track language, e.g. "en"
    "audio_codec": "",              # "" auto | ec-3 (EAC3 5.1) | ac-3 | aac
    "download_threads": 4,          # concurrent fragment downloads (0/1 = off)
    "bandwidth_limit_kbps": 0,      # 0 = unlimited; applied to yt-dlp downloads
    "auto_retry": 0,                # automatic retries for failed queue items
    "beta_updates": False,          # also offer GitHub pre-releases when checking for updates
    "skipped_version": "",          # release version the user chose to skip
    "running_beta": False,          # this install came from a pre-release
    "layout": "{}",                 # remembered window/table layout (JSON object)
    "when_done": "Nothing",         # when the queue finishes: Nothing | Sleep | Shut down
    "size_estimates": True,         # estimate each queued row's size (nothing downloaded)
    "torrent_prompt": True,         # ask after downloads whether to open the torrent client
    "torrent_client": "",           # optional torrent client exe path (blank = auto-detect)
    "tools_autoupdate": True,       # weekly background check for newer helper tools
    "ytdlp_extractor_args": "",     # extra --extractor-args entries (;-separated)
    "ytdlp_impersonate": "",        # --impersonate CLIENT[:OS] (needs curl_cffi)
    "ytdlp_xff": "",                # --xff VALUE (e.g. US or default)
    "ytdlp_cookies_from_browser": "",  # explicit --cookies-from-browser name (off by default)
    "ytdlp_downloader": "",         # "" auto | "aria2c" (when aria2c is installed)
    "use_extras": True,             # use optional helper tools when installed
}

# Option keys captured by a preset. The save folder (and window state) stay out:
# presets travel between machines and a path from another PC would be wrong.
PRESET_KEYS = ("max_concurrent", "audio_only", "archive_metadata", "archive_mode",
               "write_sidecar", "write_nfo", "episode_naming", "library_layout",
               "subtitle_langs", "quality_preference", "container_preference",
               "audio_format", "ask_episodes", "subtitle_mode", "audio_language",
               "audio_codec", "download_threads", "bandwidth_limit_kbps",
               "auto_retry")

WHEN_DONE_CHOICES = ("Nothing", "Sleep", "Shut down")
PRESET_ACTIONS = ("Save current options as ...", "Rename", "Delete")


def _preset_base():
    """Defaults for PRESET_KEYS in preset-value shape (str or bool only)."""
    out = {}
    for k in PRESET_KEYS:
        v = DEFAULTS.get(k)
        out[k] = v if isinstance(v, (str, bool)) else str(v)
    return out


def _starter_presets():
    base = _preset_base()
    return {
        "Best quality (MKV)": dict(base, quality_preference="best",
                                   container_preference="mkv"),
        "Audio only": dict(base, audio_only=True, audio_format="m4a",
                           subtitle_mode="none"),
    }


DEFAULTS["presets"] = json.dumps(_starter_presets())


def valid_presets(value) -> bool:
    """True when |value| (JSON text or parsed object) is a valid preset map:
    name -> {option: str|bool}."""
    data = value
    if isinstance(value, str):
        try:
            data = json.loads(value)
        except (ValueError, TypeError):
            return False
    if not isinstance(data, dict):
        return False
    for name, preset in data.items():
        if not (isinstance(name, str) and name.strip()):
            return False
        if not isinstance(preset, dict):
            return False
        for key, val in preset.items():
            if not isinstance(key, str) or not isinstance(val, (str, bool)):
                return False
    return True


def presets_from_settings(cfg=None) -> dict:
    """The saved option presets as a dict (empty on any malformed value)."""
    raw = (cfg if cfg is not None else settings()).get("presets")
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return data if valid_presets(data) else {}


def layout_from_settings(cfg=None) -> dict:
    """The remembered window layout as a dict (empty when unreadable)."""
    raw = (cfg if cfg is not None else settings()).get("layout")
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _normalize_settings(out: dict) -> dict:
    """Keep the JSON-valued and choice settings valid when read from disk."""
    if not valid_presets(out.get("presets")):
        out["presets"] = DEFAULTS["presets"]
    raw_layout = out.get("layout")
    try:
        parsed_layout = json.loads(raw_layout) if isinstance(raw_layout, str) else None
    except (ValueError, TypeError):
        parsed_layout = None
    if not isinstance(parsed_layout, dict):
        out["layout"] = DEFAULTS["layout"]
    if out.get("when_done") not in WHEN_DONE_CHOICES:
        out["when_done"] = DEFAULTS["when_done"]
    for key in ("beta_updates", "running_beta", "size_estimates", "torrent_prompt",
                "tools_autoupdate", "use_extras"):
        if not isinstance(out.get(key), bool):
            out[key] = DEFAULTS[key]
    if not isinstance(out.get("skipped_version"), str):
        out["skipped_version"] = ""
    for key in ("ytdlp_extractor_args", "ytdlp_impersonate", "ytdlp_xff",
                "ytdlp_cookies_from_browser", "torrent_client"):
        if not isinstance(out.get(key), str):
            out[key] = DEFAULTS[key]
    if out.get("ytdlp_downloader") not in ("", "aria2c"):
        out["ytdlp_downloader"] = ""
    return out


_lock = threading.Lock()
_cache: dict = {}


class _StateLock:
    """Re-entrant thread + cross-process lock for user-state JSON files.

    Modules wrap each load->change->save in `with config.STATE_LOCK:` and
    save through atomic_write_text so concurrent threads/processes never see
    half a file or overwrite each other's read-modify-write cycle.
    """

    def __init__(self):
        self._thread_lock = threading.RLock()
        self._local = threading.local()

    @staticmethod
    def _lock_path() -> Path:
        return config_dir() / ".state.lock"

    def _acquire_file(self):
        path = self._lock_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(path, "a+b")
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0, os.SEEK_END)
                if fh.tell() == 0:
                    fh.write(b"\0")
                    fh.flush()
                while True:
                    fh.seek(0)
                    try:
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        time.sleep(0.02)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        except Exception:
            fh.close()
            raise
        return fh

    @staticmethod
    def _release_file(fh):
        try:
            if fh.closed:
                return
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                try:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
        finally:
            try:
                fh.close()
            except OSError:
                pass

    def __enter__(self):
        depth = getattr(self._local, "depth", 0)
        if depth:
            self._local.depth = depth + 1
            return self
        self._thread_lock.acquire()
        self._local.depth = 1
        try:
            self._local.fh = self._acquire_file()
        except Exception:
            self._local.depth = 0
            self._local.fh = None
            self._thread_lock.release()
            raise
        return self

    def __exit__(self, exc_type, exc, tb):
        depth = getattr(self._local, "depth", 0)
        if depth > 1:
            self._local.depth = depth - 1
            return False
        fh = getattr(self._local, "fh", None)
        self._local.fh = None
        self._local.depth = 0
        try:
            if fh is not None:
                self._release_file(fh)
        finally:
            self._thread_lock.release()
        return False


# Re-entrant thread + file lock for read-modify-write cycles over user-state
# JSON files (keys.json, watchlists, subscriptions, recordings, relays ...).
STATE_LOCK = _StateLock()
LOG_MAX_BYTES = 2 * 1024 * 1024
_log_lock = threading.Lock()


def atomic_write_bytes(path, data: bytes):
    """Write binary data atomically (temp sibling + os.replace)."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name("%s.%d.%d.tmp" % (p.name, os.getpid(), threading.get_ident()))
    try:
        tmp.write_bytes(data)
        os.replace(str(tmp), str(p))
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def atomic_write_text(path, text: str):
    """Write a text file atomically (temp sibling + os.replace)."""
    atomic_write_bytes(path, text.encode("utf-8"))


def atomic_write_json(path, obj, **kw):
    kw.setdefault("indent", 1)
    kw.setdefault("ensure_ascii", False)
    atomic_write_text(path, json.dumps(obj, **kw))


def tail_text(path, max_bytes: int = 200_000) -> str:
    """Read the last |max_bytes| of a text file (for large logs)."""
    p = Path(path)
    try:
        with open(p, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            start = max(0, size - max(1, int(max_bytes)))
            fh.seek(start)
            raw = fh.read()
    except OSError:
        return ""
    text = raw.decode("utf-8", errors="replace")
    if start > 0 and "\n" in text:
        text = text.split("\n", 1)[1]  # drop the partial first line
    return text


def tail_lines(path, limit: int = 500, max_bytes: int = 512_000) -> list:
    """Last |limit| lines of a file without reading the whole thing."""
    text = tail_text(path, max_bytes=max_bytes)
    if not text:
        return []
    text = text.replace("\r\n", "\n")
    lines = [line[:-1] if line.endswith("\r") else line
             for line in text.split("\n")]
    while lines and lines[-1] == "":
        lines.pop()
    limit = int(limit or 0)
    return lines[-limit:] if limit > 0 else lines


def settings_path() -> Path:
    return config_dir() / "settings.json"


def _settings_sig():
    try:
        st = settings_path().stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _load_settings_unlocked() -> dict:
    sig = _settings_sig()
    if "settings" in _cache and _cache.get("settings_sig") == sig:
        return _cache["settings"]
    out = dict(DEFAULTS)
    try:
        raw = json.loads(settings_path().read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            out.update(raw)
    except (OSError, ValueError):
        pass
    out = _normalize_settings(out)
    _cache["settings"] = out
    _cache["settings_sig"] = sig
    return out


def settings() -> dict:
    # callers get a copy so no one can mutate the shared cache behind the lock
    with _lock:
        return dict(_load_settings_unlocked())


def save_settings(new: dict | None = None) -> dict:
    with STATE_LOCK:
        with _lock:
            cur = dict(_load_settings_unlocked())
            if new:
                cur.update(new)
            cur = _normalize_settings(cur)
            atomic_write_text(settings_path(),
                              json.dumps(cur, indent=2, ensure_ascii=False))
            _cache["settings"] = cur
            _cache["settings_sig"] = _settings_sig()
            return dict(cur)


def reset_cache():
    with _lock:
        _cache.clear()


class Log:
    """Tiny thread-safe logger writing to logs/fta.log."""

    def __init__(self, name="fta"):
        self.name = name
        self._lock = threading.Lock()
        self.listeners = []

    def _write(self, level, msg):
        line = "%s %-5s [%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), level, self.name, msg)
        with self._lock:
            with _log_lock:
                try:
                    logs_dir().mkdir(parents=True, exist_ok=True)
                    path = logs_dir() / "fta.log"
                    try:
                        if path.is_file() and path.stat().st_size > LOG_MAX_BYTES:
                            os.replace(str(path), str(path.with_name("fta.log.1")))
                    except OSError:
                        pass
                    with open(path, "a", encoding="utf-8") as fh:
                        fh.write(line + "\n")
                except OSError:
                    pass
            for cb in list(self.listeners):
                try:
                    cb(line)
                except Exception:
                    pass

    def info(self, msg):
        self._write("INFO", msg)

    def warn(self, msg):
        self._write("WARN", msg)

    def error(self, msg):
        self._write("ERROR", msg)

    def debug(self, msg):
        if os.environ.get("FTA_DEBUG"):
            self._write("DEBUG", msg)


def log(name="fta") -> Log:
    return Log(name)


def version_line() -> str:
    return "FTA %s" % VERSION
