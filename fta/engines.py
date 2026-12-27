"""Download engines: stock yt-dlp, N_m3u8DL-RE, direct HTTP, ffmpeg helpers."""
from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from . import config
from .model import MediaPlan, StreamVariant, ResolveError, DownloadError, DownloadCanceled

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_BAD_STEM = re.compile(r'[\\/:*?"<>|]+')
MEDIA_EXTS = (".mp4", ".mkv", ".webm", ".m4a", ".mp3", ".mov", ".ts")
_WIN_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(("COM%d" % i) for i in range(1, 10)),
    *(("LPT%d" % i) for i in range(1, 10)),
}


def safe_stem(text: str) -> str:
    s = _BAD_STEM.sub(" ", (text or "").strip())
    s = re.sub(r"\s+", " ", s).strip(" .")
    low = s.lower()
    for ext in sorted(MEDIA_EXTS, key=len, reverse=True):
        if low.endswith(ext):
            s = s[:-len(ext)].strip(" .")
            break
    if s and s.split(".", 1)[0].strip().upper() in _WIN_RESERVED:
        s = s + "_"
    s = s[:120].strip(" .")
    return s or "video"


def find_tool(name: str):
    """Locate a helper binary: bundled bin/ first, then PATH."""
    exe = name if name.lower().endswith(".exe") else name + ".exe"
    stem = name[:-4] if name.lower().endswith(".exe") else name
    b = config.bin_dir()
    for pat in (exe, name, "%s/%s" % (stem, exe),
                "%s/bin/%s" % (stem, exe)):
        p = b / pat
        if p.is_file():
            return str(p)
    return shutil.which(name)


def optional_tool(name: str):
    """Path to an optional helper tool, or None.

    Verifies the returned file's basename so mocked find_tool() results (e.g.
    a patched ffmpeg path for every lookup) are never mistaken for extras."""
    p = find_tool(name)
    if not p:
        return None
    try:
        base = Path(str(p)).stem.lower()
    except Exception:
        return None
    want = name.lower()
    if want.endswith(".exe"):
        want = want[:-4]
    return p if base == want else None


def _ytdlp_common_args(settings=None, allow_deno=True):
    """Arguments shared by yt-dlp extract/playlist/download commands."""
    cfg = settings if settings is not None else config.settings()
    args = []
    try:
        pdir = config.data_dir() / "ytdlp-plugins"
        if pdir.is_dir():
            args += ["--plugin-dirs", str(pdir)]
    except Exception:
        pass
    ext = str(cfg.get("ytdlp_extractor_args") or "").strip()
    if ext:
        for part in re.split(r"[;\n]+", ext):
            part = part.strip()
            if part:
                args += ["--extractor-args", part]
    imp = str(cfg.get("ytdlp_impersonate") or "").strip()
    if imp:
        args += ["--impersonate", imp]
    xff = str(cfg.get("ytdlp_xff") or "").strip()
    if xff:
        args += ["--xff", xff]
    if allow_deno and bool(cfg.get("use_extras", True)):
        deno = optional_tool("deno")
        if deno:
            args += ["--js-runtimes", "deno:%s" % deno]
    return args


def _ytdlp_browser_args(settings=None):
    cfg = settings if settings is not None else config.settings()
    browser = str(cfg.get("ytdlp_cookies_from_browser") or "").strip()
    return ["--cookies-from-browser", browser] if browser else []


def ytdlp_path():
    return find_tool("yt-dlp")


# ---------- active child-process registry -----------------------------------
# Lets the app terminate engine processes on quit/cancel; also keeps track so
# nothing is left running in the background after the window closes.

_ACTIVE = set()
_ACTIVE_LOCK = threading.Lock()


def _register(p):
    with _ACTIVE_LOCK:
        _ACTIVE.add(p)
    return p


def _unregister(p):
    if p is None:
        return
    with _ACTIVE_LOCK:
        _ACTIVE.discard(p)


def active_processes() -> list:
    with _ACTIVE_LOCK:
        return list(_ACTIVE)


def _kill_tree(p):
    """Kill |p| and any child processes it spawned."""
    if p is None:
        return
    if os.name == "nt":
        # PyInstaller one-file helpers (yt-dlp.exe, N_m3u8DL-RE.exe) run a
        # child process that inherits stdout; killing only the launcher leaves
        # the real worker running and keeps our stdout pipe open, which blocks
        # cancellation until the download finishes.
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=CREATE_NO_WINDOW, timeout=10, check=False)
        except Exception:
            pass
    try:
        p.kill()
    except Exception:
        pass


def terminate_all():
    """Kill every child process the engines started (used when quitting)."""
    for p in active_processes():
        _kill_tree(p)


def _start_cancel_watch(p, cancel_event):
    """Kill |p| as soon as |cancel_event| is set (covers quiet phases where no
    output arrives to check between lines)."""
    if cancel_event is None:
        return

    def watch():
        try:
            while p.poll() is None:
                if cancel_event.is_set():
                    _kill_tree(p)
                    return
                time.sleep(0.15)
        except Exception:
            pass

    threading.Thread(target=watch, name="fta-cancel-watch", daemon=True).start()


def _run(cmd, timeout=None, env=None):
    e = dict(os.environ)
    e.setdefault("PYTHONIOENCODING", "utf-8")
    if env:
        e.update(env)
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, env=e,
                         creationflags=CREATE_NO_WINDOW, text=True,
                         encoding="utf-8", errors="replace")
    return _register(p)


def _read_process_lines(p, timeout, cancel_event, on_line):
    """Stream p.stdout lines through on_line with a wall-clock timeout, so a
    child that hangs while keeping stdout open still times out. Returns the
    deadline (epoch seconds) or None when no timeout was set."""
    q = queue.Queue()

    def _reader():
        try:
            for line in p.stdout:
                q.put(line)
        except Exception:
            pass
        finally:
            q.put(None)

    threading.Thread(target=_reader, name="fta-stdout-reader",
                     daemon=True).start()
    deadline = None
    try:
        if timeout is not None and float(timeout) > 0:
            deadline = time.time() + float(timeout)
    except (TypeError, ValueError):
        deadline = None
    while True:
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCanceled("download canceled")
        wait = 0.2
        if deadline is not None:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(
                    getattr(p, "args", "engine"), timeout)
            wait = min(wait, remaining)
        try:
            line = q.get(timeout=wait)
        except queue.Empty:
            continue
        if line is None:
            return deadline
        on_line(line.rstrip("\r\n"))


def _safe_mtime(path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


# ---------- yt-dlp extract -------------------------------------------------

_PROTO_KIND = {
    "m3u8": "hls", "m3u8_native": "hls", "http_dash_segments": "dash",
    "dash": "dash", "http": "mp4", "https": "mp4", "rtmp": "page", "rtsp": "page",
}


def parse_ytdlp_info(info: dict, page_url: str = "") -> MediaPlan:
    """Turn `yt-dlp -J` output into a MediaPlan."""
    if not isinstance(info, dict):
        info = {}
    fmts = info.get("formats") or []
    if not isinstance(fmts, list):
        fmts = []
    streams = []
    for f in fmts:
        if not isinstance(f, dict):
            continue
        url = f.get("url") or ""
        if not url:
            continue
        url = str(url)
        protocol = str(f.get("protocol") or "")
        if protocol == "mhtml":
            continue
        kind = _PROTO_KIND.get(protocol, "mp4")
        ext = str(f.get("ext") or "")
        if ext in ("m3u8",):
            kind = "hls"
        elif ext == "mpd":
            kind = "dash"
        elif ext in ("mp4", "webm", "mkv", "mov") and kind == "mp4":
            kind = "webm" if ext == "webm" else "mp4"
        h = f.get("height")
        if isinstance(h, (int, float)) and h:
            quality = "%dp" % int(h)
        else:
            quality = str(f.get("format_note") or f.get("resolution") or "")
        has_drm = bool(f.get("has_drm")) or bool(info.get("has_drm"))
        streams.append(StreamVariant(
            url=url, kind=kind, quality=str(quality),
            drm="widevine" if has_drm else "",
            pssh=str(f.get("pssh") or info.get("pssh") or ""),
            kid=str(f.get("kid") or info.get("kid") or ""),
            source="yt-dlp",
            note=str(f.get("format_id") or ""),
            headers={"Referer": page_url} if page_url else {},
        ))
    subs = info.get("subtitles")
    sub_urls = []
    if isinstance(subs, dict):
        for tracks in subs.values():
            if not isinstance(tracks, list):
                continue
            for s in tracks:
                if isinstance(s, dict) and s.get("url"):
                    sub_urls.append(str(s["url"]))
    web_url = str(info.get("webpage_url") or "")
    plan = MediaPlan(
        title=str(info.get("title") or "").strip(),
        page_url=page_url or web_url,
        streams=streams,
        subtitles=sub_urls,
        poster=str(info.get("thumbnail") or ""),
        engine="yt-dlp",
        auth="cookies" if (info.get("cookies") or False) else "none",
        extra={
            "extractor": str(info.get("extractor_key")
                             or info.get("extractor") or ""),
            "ytdlp_url": page_url or web_url,
            "format_id": str(info.get("format_id") or ""),
            "uploader": str(info.get("uploader")
                            or info.get("channel") or ""),
        },
    )
    # media length for display/provenance only - never a taping cap
    dur = info.get("duration")
    if isinstance(dur, (int, float)) and dur > 0:
        plan.extra["duration"] = int(dur)
    return plan


def _relay_proxy(url: str):
    try:
        from . import relay
        return relay.route_proxy_for_url(url)
    except Exception:
        return None


def _json_from_output(text: str):
    """First JSON object in yt-dlp stdout (tolerates diagnostic noise)."""
    dec = json.JSONDecoder()
    text = text or ""
    for i, ch in enumerate(text):
        if ch != "{":
            continue
        try:
            obj, end = dec.raw_decode(text, i)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj, text[i:end]
    raise ValueError("no JSON object in output")


def _json_value_from_output(text: str):
    """First JSON object or array in tool stdout (tolerates diagnostic noise)."""
    dec = json.JSONDecoder()
    text = text or ""
    for i, ch in enumerate(text):
        if ch not in "[{":
            continue
        try:
            obj, _end = dec.raw_decode(text, i)
        except ValueError:
            continue
        if isinstance(obj, (dict, list)):
            return obj
    raise ValueError("no JSON in output")


def _tool_error_line(text: str, fallback: str) -> str:
    for line in (text or "").splitlines():
        low = line.lower()
        if "error" in low or "no playable" in low or "failed" in low:
            return line.strip()[:300]
    return fallback


def _safe_engine_creds(proxy, cookie_file, headers, log=None):
    """Keep login cookies and auth headers off untrusted relays.

    Trust must be carried on a relay.ProxyRoute chosen by the relay module.
    Bare proxy strings (unknown/resolver-supplied) and free public relays are
    untrusted and never receive cookies or auth headers."""
    if not proxy:
        return cookie_file, headers
    try:
        from . import relay
        trusted = isinstance(proxy, relay.ProxyRoute) and proxy.trusted
    except Exception:
        trusted = False
    if trusted:
        return cookie_file, headers
    if cookie_file and log:
        log.warn("untrusted relay in use - cookies and auth headers are not sent through it")
    if headers:
        from . import net
        headers = net.strip_credentials(headers) or None
    return None, headers


def ytdlp_extract(url: str, cookie_file=None, timeout=90, log=None, proxy=None) -> MediaPlan:
    exe = ytdlp_path()
    if not exe:
        raise ResolveError("yt-dlp is not installed (run the Setup wizard or FTA.bat again)")
    if proxy is None:
        proxy = _relay_proxy(url)
    cookie_file, _ = _safe_engine_creds(proxy, cookie_file, None, log)
    cfg = config.settings()
    cmd = [exe, "--ignore-config", "--no-warnings", "--no-playlist", "--dump-single-json",
           "--skip-download", "--socket-timeout", "20", "--retries", "1",
           "--allow-unplayable-formats"]
    cmd += _ytdlp_common_args(cfg)
    cmd += _ytdlp_browser_args(cfg)
    if cookie_file:
        cmd += ["--cookies", str(cookie_file)]
    if proxy:
        cmd += ["--proxy", proxy]
    cmd += [url]
    if log:
        log.info("asking yt-dlp about %s" % url)
    p = _run(cmd)
    try:
        try:
            out, _ = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(p)
            raise ResolveError("yt-dlp timed out reading the page")
    finally:
        _unregister(p)
    if p.returncode != 0:
        err = ""
        for line in (out or "").splitlines():
            if "ERROR" in line:
                err = line.strip()
        if "known to use DRM" in err or "known to use DRM" in (out or ""):
            raise ResolveError(
                "this service's streams are protected; try `fta probe <url>` "
                "to see the streams FTA can decrypt")
        raise ResolveError(err[:300] or "yt-dlp could not read this link")
    try:
        info, raw_info = _json_from_output(out)
    except ValueError as ex:
        raise ResolveError("yt-dlp returned unexpected output: %s" % ex)
    if info.get("_type") == "playlist" and info.get("entries"):
        info = info["entries"][0] or info
    plan = parse_ytdlp_info(info, page_url=url)
    # keep the raw extractor JSON so the download step can reuse it
    # (--load-info-json) instead of extracting the page a second time
    try:
        plan.extra["ytdlp_info"] = raw_info.strip()
    except Exception:
        pass
    return plan


# ---------- yt-dlp download ------------------------------------------------

_PROGRESS_RE = re.compile(r"\[download\]\s+(\d+(?:\.\d+)?)%")
_SPEED_RE = re.compile(r"\bat\s+([0-9.]+\s*[KMGT]?i?B/s)")
_ETA_RE = re.compile(r"\bETA\s+([0-9]+:[0-9]+(?::[0-9]+)?)")


def _emit(cb, kind, **data):
    if cb:
        try:
            cb(kind, data)
        except Exception:
            pass


def _media_snapshot(outdir: Path) -> dict:
    """{name: (mtime_ns, size)} for media files already in outdir."""
    snap = {}
    try:
        for c in Path(outdir).iterdir():
            if c.is_file() and c.suffix.lower() in MEDIA_EXTS:
                try:
                    st = c.stat()
                    snap[c.name] = (st.st_mtime_ns, st.st_size)
                except OSError:
                    pass
    except OSError:
        pass
    return snap


_FRAGMENT_RX = re.compile(r"(?:\.[fF]\d+\.|\.temp\.|\.part(?:[-.]|$))")


def _is_partial_media(path) -> bool:
    return bool(_FRAGMENT_RX.search(Path(path).name))


def ytdlp_playlist_entries(url: str, cookie_file=None, proxy=None, timeout=90,
                           limit=500, log=None) -> dict:
    """Expand a playlist / channel link into its items:
    {'title': ..., 'entries': [{'title', 'url'}]} (flat, nothing downloaded)."""
    exe = ytdlp_path()
    if not exe:
        raise ResolveError("yt-dlp is not installed (run the Setup wizard or FTA.bat again)")
    if proxy is None:
        proxy = _relay_proxy(url)
    cookie_file, _ = _safe_engine_creds(proxy, cookie_file, None, log)
    cfg = config.settings()
    cmd = [exe, "--ignore-config", "--no-warnings", "--yes-playlist", "--flat-playlist",
           "--dump-single-json", "--skip-download", "--socket-timeout", "20", "--retries", "1"]
    cmd += _ytdlp_common_args(cfg)
    cmd += _ytdlp_browser_args(cfg)
    if cookie_file:
        cmd += ["--cookies", str(cookie_file)]
    if proxy:
        cmd += ["--proxy", proxy]
    cmd += [url]
    if log:
        log.info("asking yt-dlp to list the playlist %s" % url[:100])
    p = _run(cmd)
    try:
        try:
            out, _ = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(p)
            raise ResolveError("yt-dlp timed out listing the playlist")
    finally:
        _unregister(p)
    if p.returncode != 0:
        err = ""
        for line in (out or "").splitlines():
            if "ERROR" in line:
                err = line.strip()
        raise ResolveError(err[:300] or "yt-dlp could not list that playlist")
    try:
        info, _raw = _json_from_output(out)
    except ValueError as ex:
        raise ResolveError("yt-dlp returned unexpected playlist output: %s" % ex)
    entries = []
    ext = (info.get("extractor_key") or info.get("extractor") or "").lower()
    for e in info.get("entries") or []:
        if not isinstance(e, dict):
            continue
        u = e.get("url") or e.get("webpage_url") or ""
        if not str(u).startswith("http"):
            vid = e.get("id")
            if vid and "youtube" in ext:
                u = "https://www.youtube.com/watch?v=" + str(vid)
            else:
                continue
        entries.append({"title": str(e.get("title") or u)[:200], "url": str(u)})
        if len(entries) >= limit:
            break
    return {"title": info.get("title") or "", "entries": entries}


def ytdlp_download(url: str, outdir: Path, name: str = "%(title)s.%(ext)s",
                   cookie_file=None, fmt=None, headers=None, write_subs=True,
                   progress=None, log=None, extra_args=None, timeout=None,
                   proxy=None, embed_subs=True, archive_metadata=True,
                   duration=None, sub_langs="en.*,en", container=None,
                   sub_mode="embed", audio_lang="", audio_codec="",
                   threads=0, info_json=None, cancel_event=None,
                   rate_limit_kbps=0) -> list:
    exe = ytdlp_path()
    if not exe:
        raise DownloadError("yt-dlp is not installed")
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    if proxy is None:
        proxy = _relay_proxy(url)
    cookie_file, headers = _safe_engine_creds(proxy, cookie_file, headers, log)
    cfg = config.settings()
    cmd = [exe, "--ignore-config", "--newline", "--no-warnings", "--no-playlist",
           "--ignore-errors",
           "-o", str(outdir / name), "--print", "after_move:filepath"]
    ffb = find_tool("ffmpeg")
    if ffb:
        # don't depend on PATH: point yt-dlp at our bundled ffmpeg directly
        cmd += ["--ffmpeg-location", ffb]
    cmd += _ytdlp_common_args(cfg)
    cmd += _ytdlp_browser_args(cfg)
    downloader = str(cfg.get("ytdlp_downloader") or "").strip().lower()
    if downloader == "aria2c" and not duration and bool(cfg.get("use_extras", True)):
        aria = optional_tool("aria2c")
        if aria:
            cmd += ["--downloader", aria]
    if fmt:
        cmd += ["-f", fmt]
    if container in ("mp4", "mkv"):
        cmd += ["--merge-output-format", container]
    if threads and int(threads) > 1:
        # fast mode: fetch fragments concurrently
        cmd += ["-N", str(int(threads))]
    try:
        rate = int(rate_limit_kbps or 0)
    except (TypeError, ValueError):
        rate = 0
    if rate > 0:
        cmd += ["--limit-rate", "%dK" % rate]
    sort = []
    if audio_lang:
        sort.append("lang:%s" % audio_lang)
    if audio_codec:
        sort.append("acodec:%s" % audio_codec)
    if sort:
        cmd += ["-S", ",".join(sort)]
    if cookie_file:
        cmd += ["--cookies", str(cookie_file)]
    if proxy:
        cmd += ["--proxy", proxy]
    # A duration-capped live recording can't finish a live subtitle playlist;
    # yt-dlp would leave a separate ffmpeg stuck on it after the media ends.
    want_subs = sub_mode != "none" and write_subs and not duration
    if want_subs:
        cmd += ["--write-subs", "--write-auto-subs", "--sub-langs",
                str(sub_langs or "en.*,en")]
        if ffb:
            # always convert to SRT; embed only when the mode asks for it
            cmd += ["--convert-subs", "srt"]
            if sub_mode == "embed":
                cmd += ["--embed-subs"]
    if headers:
        for k, v in headers.items():
            cmd += ["--add-header", "%s: %s" % (k, v)]
    if duration:
        # cap the recording (live taping); ffmpeg needs to be the downloader
        cmd += ["--downloader", "ffmpeg",
                "--downloader-args", "ffmpeg_i:-t %d" % int(duration)]
    if archive_metadata:
        cmd += ["--write-info-json", "--write-thumbnail"]
        if ffb:
            cmd += ["--embed-metadata"]
    if extra_args:
        cmd += list(extra_args)
    if cancel_event is not None and cancel_event.is_set():
        raise DownloadCanceled("download canceled")
    info_file = None
    reuse_info = bool(info_json)
    if reuse_info:
        # Some extractors (notably 10 Play) mark a synthetic best format as
        # __needs_testing / a data: playlist that yt-dlp only resolves during
        # a fresh extraction. Feeding that cached JSON back via
        # --load-info-json selects it blindly and produces an empty download.
        try:
            cached = json.loads(info_json)
            selected = str((cached or {}).get("url") or "") if isinstance(cached, dict) else ""
            needs_testing = bool(isinstance(cached, dict)
                                 and cached.get("__needs_testing"))
            if isinstance(cached, dict):
                for f in cached.get("formats") or []:
                    if isinstance(f, dict) and f.get("__needs_testing"):
                        needs_testing = True
                        break
            if selected.lower().startswith("data:") or needs_testing:
                reuse_info = False
        except (ValueError, TypeError):
            pass
    if reuse_info:
        # reuse the resolve step's extractor output instead of extracting again
        try:
            fd, info_file = tempfile.mkstemp(prefix="fta-", suffix=".info.json",
                                             dir=str(outdir))
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(info_json)
            cmd += ["--load-info-json", info_file]
        except OSError:
            info_file = None
            cmd += [url]
    else:
        cmd += [url]
    before = _media_snapshot(outdir)
    if log:
        log.info("yt-dlp downloading %s" % url[:120])
    files = []
    last_emit = 0.0
    buf = []
    p = None
    try:
        p = _run(cmd)
        _start_cancel_watch(p, cancel_event)

        def handle_line(line):
            nonlocal last_emit
            if not line:
                return
            buf.append(line)
            m = _PROGRESS_RE.search(line)
            if m:
                now = time.time()
                if now - last_emit > 0.4:
                    last_emit = now
                    sp = _SPEED_RE.search(line)
                    et = _ETA_RE.search(line)
                    _emit(progress, "progress", percent=float(m.group(1)),
                          speed=sp.group(1) if sp else "",
                          eta=et.group(1) if et else "")
            elif line.startswith(outdir_str(outdir)) or (
                    len(line) > 3 and line[1:3] == ":\\" and Path(line).exists()):
                files.append(line)

        try:
            deadline = _read_process_lines(p, timeout, cancel_event, handle_line)
            remaining = (None if deadline is None
                         else max(0.0, deadline - time.time()))
            p.wait(timeout=remaining)
        except Exception as ex:
            _kill_tree(p)
            if isinstance(ex, subprocess.TimeoutExpired):
                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCanceled("download canceled")
                raise DownloadError(
                    "yt-dlp timed out after %s seconds" % timeout)
            raise
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCanceled("download canceled")
    finally:
        if p is not None:
            _unregister(p)
        if info_file:
            try:
                os.unlink(info_file)
            except OSError:
                pass
    # the --print after_move:filepath line is the final path; fall back to files
    # that appeared/changed during THIS run (never a pre-existing old media file)
    seen = []
    for line in buf:
        if line.startswith(outdir_str(outdir)) and Path(line).is_file():
            seen.append(line)
    for f in files:
        if f not in seen:
            seen.append(f)
    seen = [f for f in seen if Path(f).is_file()
            and Path(f).suffix.lower() in MEDIA_EXTS
            and not _is_partial_media(f)]
    if not seen:
        after = _media_snapshot(outdir)
        fresh = [name_ for name_, sig in after.items()
                 if before.get(name_) != sig and not _is_partial_media(name_)]
        cands = sorted((outdir / n for n in fresh), key=_safe_mtime,
                       reverse=True)
        if cands:
            seen = [str(cands[0])]
    if p.returncode != 0:
        err = ""
        for line in buf:
            if "ERROR" in line:
                err = line
        # sidecars/subtitles can fail (rate limits, dead tracks) without the
        # media being lost - only fatal when nothing was produced
        if seen:
            if log:
                log.warn("yt-dlp finished with an error but the media file is "
                         "there: %s" % err[:200])
        else:
            raise DownloadError("yt-dlp failed: %s" % (err[:300] or ("exit %s" % p.returncode)))
    _emit(progress, "progress", percent=100.0)
    return seen


def outdir_str(outdir: Path) -> str:
    return str(Path(outdir).resolve())


# ---------- Streamlink / Lux extraction fallbacks --------------------------

_STREAM_TYPE_KIND = {
    "hls": "hls", "hlsvariant": "hls", "dash": "dash", "http": "mp4",
    "rtmp": "page", "rtmpe": "page", "rtsp": "page", "mms": "page",
    "akamaihd": "hls",
}


def parse_streamlink_info(obj, page_url: str = "") -> MediaPlan:
    """Turn Streamlink's `--json` stream description into a MediaPlan."""
    if isinstance(obj, list):
        obj = next((x for x in obj if isinstance(x, dict)), {})
    if not isinstance(obj, dict):
        obj = {}

    def _variant(d, quality=""):
        if not isinstance(d, dict):
            return None
        u = str(d.get("url") or "")
        if not u:
            return None
        typ = str(d.get("type") or "").strip().lower()
        kind = _STREAM_TYPE_KIND.get(typ, "")
        if not kind:
            low = u.lower()
            kind = "hls" if ".m3u8" in low else (
                "dash" if ".mpd" in low else "mp4")
        headers = {}
        raw_h = d.get("headers")
        if isinstance(raw_h, dict):
            headers = {str(k): str(v) for k, v in raw_h.items()
                       if k and v is not None}
        elif isinstance(raw_h, list):
            for item in raw_h:
                if isinstance(item, str) and ":" in item:
                    k, v = item.split(":", 1)
                    headers[k.strip()] = v.strip()
        if page_url:
            headers.setdefault("Referer", page_url)
        return StreamVariant(
            url=u, kind=kind,
            quality=str(d.get("quality") or quality or "best"),
            headers=headers, source="streamlink", note=typ)

    streams = []
    direct = _variant(obj)
    if direct is not None:
        streams.append(direct)
    else:
        mapping = (obj.get("streams")
                   if isinstance(obj.get("streams"), dict) else obj)
        for name, val in mapping.items():
            if isinstance(val, dict) and val.get("url"):
                v = _variant(val, str(name))
                if v is not None:
                    streams.append(v)
    meta = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}
    title = str(meta.get("title") or obj.get("title")
                or obj.get("id") or "").strip()
    return MediaPlan(
        title=title, page_url=page_url, streams=streams,
        engine="streamlink",
        extra={"streamlink_url": page_url})


def streamlink_extract(url: str, cookie_file=None, timeout=90, log=None,
                       proxy=None) -> MediaPlan:
    exe = optional_tool("streamlink")
    if not exe:
        raise ResolveError("Streamlink is not installed")
    if proxy is None:
        proxy = _relay_proxy(url)
    cookie_file, _ = _safe_engine_creds(proxy, cookie_file, None, log)
    cmd = [exe, "--json", "--loglevel", "error"]
    if cookie_file:
        cmd += ["--http-cookies-file", str(cookie_file)]
    if proxy:
        cmd += ["--http-proxy", proxy]
    cmd += [url, "best"]
    if log:
        log.info("asking Streamlink about %s" % url)
    p = _run(cmd)
    try:
        try:
            out, _ = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(p)
            raise ResolveError("Streamlink timed out reading the page")
    finally:
        _unregister(p)
    if p.returncode != 0:
        raise ResolveError(_tool_error_line(
            out, "Streamlink could not read this link"))
    try:
        obj = _json_value_from_output(out)
    except ValueError as ex:
        raise ResolveError("Streamlink returned unexpected output: %s" % ex)
    plan = parse_streamlink_info(obj, page_url=url)
    if not plan.streams:
        raise ResolveError("Streamlink found no playable streams")
    return plan


def parse_lux_info(data, page_url: str = "") -> MediaPlan:
    """Turn Lux's `-i -j` JSON output into a MediaPlan."""
    items = data if isinstance(data, list) else [data]
    picked = None
    for it in items:
        if isinstance(it, dict) and it.get("streams"):
            picked = it
            break
    if picked is None:
        picked = next((it for it in items if isinstance(it, dict)), None)
    if picked is None:
        raise ValueError("no Lux data in output")
    smap = picked.get("streams")
    streams = []
    if isinstance(smap, dict):
        for sid, st in smap.items():
            if not isinstance(st, dict):
                continue
            parts = st.get("parts")
            if not isinstance(parts, list) or not parts:
                continue
            first = parts[0] if isinstance(parts[0], dict) else {}
            u = str(first.get("url") or "")
            if not u:
                continue
            ext = str(st.get("ext") or first.get("ext") or "").lower().lstrip(".")
            low = u.lower()
            # Lux's universal extractor sometimes reports the webpage itself
            # as a downloadable stream (ext html). Never accept that as media.
            if page_url and u.rstrip("/") == str(page_url).rstrip("/"):
                continue
            if ext in ("html", "htm", "php", "json", "txt", "xml"):
                continue
            if not (ext in ("m3u8", "mpd", "mp4", "m4v", "webm", "mkv", "flv",
                            "ts", "m4s", "mp3", "m4a", "aac", "mov")
                    or any(tok in low for tok in (".m3u8", ".mpd", ".mp4", ".webm",
                                                  ".mkv", ".m4s", ".ts?"))):
                continue
            kind = "hls" if ("m3u8" in low or ext == "m3u8") else (
                "dash" if ("mpd" in low or ext == "mpd") else "mp4")
            headers = {"Referer": page_url} if page_url else {}
            note = str(sid)
            if len(parts) > 1:
                note += " (%d parts)" % len(parts)
            streams.append(StreamVariant(
                url=u, kind=kind,
                quality=str(st.get("quality") or sid),
                headers=headers, source="lux", note=note))
    title = str(picked.get("title") or picked.get("site") or "").strip()
    if not streams and picked.get("err"):
        raise ResolveError(str(picked.get("err"))[:300])
    return MediaPlan(
        title=title, page_url=page_url, streams=streams,
        engine="lux",
        extra={"lux_url": page_url,
               "lux_site": str(picked.get("site") or "")})


def lux_extract(url: str, cookie_file=None, timeout=90, log=None,
                proxy=None) -> MediaPlan:
    exe = optional_tool("lux")
    if not exe:
        raise ResolveError("Lux is not installed")
    if proxy is None:
        proxy = _relay_proxy(url)
    cookie_file, _ = _safe_engine_creds(proxy, cookie_file, None, log)
    cmd = [exe, "-i", "-j"]
    if cookie_file:
        try:
            from . import net
            cookie_hdr = net.netscape_cookie_header(cookie_file, url)
        except Exception:
            cookie_hdr = ""
        if cookie_hdr:
            if cookie_hdr.lower().startswith("cookie:"):
                cookie_hdr = cookie_hdr.split(":", 1)[1].strip()
            cmd += ["-c", cookie_hdr]
    env = None
    if proxy:
        env = {"HTTP_PROXY": proxy, "HTTPS_PROXY": proxy,
               "http_proxy": proxy, "https_proxy": proxy}
    cmd += [url]
    if log:
        log.info("asking Lux about %s" % url)
    p = _run(cmd, env=env)
    try:
        try:
            out, _ = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(p)
            raise ResolveError("Lux timed out reading the page")
    finally:
        _unregister(p)
    if p.returncode != 0:
        raise ResolveError(_tool_error_line(
            out, "Lux could not read this link"))
    try:
        obj = _json_value_from_output(out)
    except ValueError as ex:
        raise ResolveError("Lux returned unexpected output: %s" % ex)
    try:
        plan = parse_lux_info(obj, page_url=url)
    except ValueError as ex:
        raise ResolveError("Lux returned unexpected output: %s" % ex)
    if not plan.streams:
        raise ResolveError("Lux found no playable streams")
    return plan


# ---------- N_m3u8DL-RE ----------------------------------------------------

def nm3u8dl_download(url: str, outdir: Path, name: str, headers=None, keys=None,
                     progress=None, log=None, timeout=None, extra_args=None,
                     proxy=None, live_limit=None, cancel_event=None,
                     cookie_file=None) -> str:
    exe = find_tool("N_m3u8DL-RE")
    if not exe:
        raise DownloadError("N_m3u8DL-RE is not installed")
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    cmd = [exe, url, "--save-dir", str(outdir), "--save-name", name,
           "--mux-after-done", "format=mp4", "--auto-select",
           "--select-video", "best", "--select-audio", "best",
           "--no-log"]
    if live_limit:
        cmd += ["--live-record-limit", "%02d:%02d:%02d"
                % (int(live_limit) // 3600, (int(live_limit) % 3600) // 60,
                   int(live_limit) % 60)]
    if proxy:
        cmd += ["--custom-proxy", proxy]
    cookie, headers = _safe_engine_creds(proxy, cookie_file, headers, log)
    headers = dict(headers or {})
    if cookie and not any(str(k).lower() == "cookie" for k in headers):
        from . import net
        cookie_header = net.netscape_cookie_header(cookie, url)
        if cookie_header:
            headers["Cookie"] = cookie_header
    for k, v in headers.items():
        cmd += ["-H", "%s: %s" % (k, v)]
    for k in (keys or []):
        cmd += ["--key", k]
    if keys:
        # N_m3u8DL-RE defaults to Bento4's mp4decrypt (not bundled). FTA ships
        # ffmpeg, so use its decryption engine unless mp4decrypt is present or
        # the caller already picked one.
        extra = list(extra_args or [])
        picked = any(a == "--decryption-engine" or a.startswith("--decryption-engine=")
                     for a in extra)
        if not picked and not find_tool("mp4decrypt"):
            cmd += ["--decryption-engine", "FFMPEG"]
    if extra_args:
        cmd += list(extra_args)
    if cancel_event is not None and cancel_event.is_set():
        raise DownloadCanceled("download canceled")
    if log:
        log.info("stream engine fetching %s" % name)
    before = _media_snapshot(outdir)
    p = _run(cmd)
    buf = []
    try:
        _start_cancel_watch(p, cancel_event)

        def handle_line(line):
            if not line:
                return
            buf.append(line)
            m = re.search(r"(\d+(?:\.\d+)?)%", line)
            if m:
                _emit(progress, "progress", percent=float(m.group(1)))

        try:
            deadline = _read_process_lines(p, timeout, cancel_event, handle_line)
            remaining = (None if deadline is None
                         else max(0.0, deadline - time.time()))
            p.wait(timeout=remaining)
        except Exception as ex:
            _kill_tree(p)
            if isinstance(ex, subprocess.TimeoutExpired):
                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCanceled("download canceled")
                raise DownloadError(
                    "stream engine timed out after %s seconds" % timeout)
            raise
        if cancel_event is not None and cancel_event.is_set():
            raise DownloadCanceled("download canceled")
    finally:
        _unregister(p)
    if p.returncode != 0:
        raise DownloadError("stream engine failed: %s" % (" | ".join(buf[-3:])[:300] or ("exit %s" % p.returncode)))
    _emit(progress, "progress", percent=100.0)
    # prefix match (never a glob pattern: titles legitimately contain [brackets]);
    # only files created/changed by THIS run count, never a stale old download
    after = _media_snapshot(outdir)
    cands = []
    try:
        for c in outdir.iterdir():
            if (c.is_file()
                    and (c.name == name + c.suffix
                         or c.name.startswith(name + "."))
                    and c.suffix.lower() in (".mp4", ".mkv", ".ts", ".m4a")
                    and before.get(c.name) != after.get(c.name)):
                cands.append(c)
    except OSError:
        cands = []
    cands.sort(key=_safe_mtime, reverse=True)
    if cands:
        return str(cands[0])
    raise DownloadError("stream engine finished but produced no media file")


# ---------- stream proof ---------------------------------------------------

def proof_manifest(media_url: str, headers=None, log=None, timeout=15) -> str:
    """Fetch the first bytes of a manifest; verify it starts with #EXTM3U.
    Returns the text or raises ResolveError."""
    from . import net
    try:
        raw = net.fetch_bytes(media_url, headers=headers, timeout=timeout, max_bytes=4096)
    except Exception as ex:
        raise ResolveError("the stream did not answer (%s)" % str(ex)[:80])
    text = raw.decode("utf-8", "replace").lstrip("\ufeff")
    if not text.startswith("#EXTM3U"):
        raise ResolveError("the stream answer was not a playlist")
    if log:
        log.info("stream check ok (%d bytes)" % len(raw))
    return text
