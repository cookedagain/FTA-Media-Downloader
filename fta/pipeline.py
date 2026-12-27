"""Resolve + download orchestration."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import time
import urllib.parse
from pathlib import Path

from . import VERSION

from . import config, keys, engines, registry
from .model import (MediaPlan, ResolveError, DownloadError, DownloadCanceled,
                    StreamVariant, quality_height)
from . import resolvers

PLAYLIST_RX = re.compile(
    r"(youtube\.com/playlist\?|youtube\.com/[^\s]*[?&]list=|youtube\.com/(?:channel|c|user|@)[^/?#]+"
    r"|soundcloud\.com/[^/]+/sets/|/playlist/|/playlists/|/sets/)", re.I)


def _hook_safe_text(value):
    # values are interpolated into a cmd shell command: neutralise cmd
    # metacharacters/quotes so a title or path can't break or inject
    s = str(value or "").replace('"', "'").replace("\r", " ").replace("\n", " ")
    for ch in "&|<>^%!\t":
        s = s.replace(ch, " ")
    return s


def _hook_quote(value, windows=None):
    s = str(value or "").replace("\r", " ").replace("\n", " ")
    if windows is None:
        windows = os.name == "nt"
    if windows:
        return '"%s"' % _hook_safe_text(s)
    return shlex.quote(s)


def cookie_file_for(svc) -> str:
    """Optional per-service Netscape cookie file under config/cookies/."""
    if not svc:
        return ""
    p = config.config_dir() / "cookies" / (svc.id + ".txt")
    return str(p) if p.is_file() else ""


def relay_uses_free(service_id: str) -> bool:
    try:
        from . import relay
        return relay.uses_free_proxy(service_id)
    except Exception:
        return False


def resolve(url: str, log=None, allow_generic=True) -> MediaPlan:
    """Turn a link into a MediaPlan: service resolver first, then yt-dlp, then a
    generic page scan."""
    log = log or config.log("resolve")
    svc = registry.match(url)
    sid = svc.id if svc else ""
    cookies = cookie_file_for(svc)
    needs_session = bool(svc and (svc.access == "signin" or svc.auth == "cookies"))
    session_ready = bool(cookies)
    if svc and svc.id == "10play":
        try:
            from . import tenplay_auth
            session_ready = tenplay_auth.session_exists()
        except Exception:
            session_ready = False
    if needs_session and not session_ready:
        if svc.id == "10play":
            log.warn("hint: 10 Play needs your 10 account session - sign in to "
                     "10.com.au in Firefox, then use Tools > Sign in / Import session")
        else:
            log.warn("hint: %s needs your own account session - import cookies with Tools > "
                     "Import cookies, or: fta cookies from-browser %s" % (svc.name, svc.id))
    if cookies and svc and relay_uses_free(svc.id):
        # never send user cookies through a third-party free relay
        log.warn("free public relay in use - cookies are not sent through it")
        cookies = ""
    from . import relay
    proxy_route = None
    proxy_kind, proxy_url = None, None
    if svc and getattr(svc, "access", "") == "geo":
        try:
            proxy_route = relay.route_proxy(svc.id, log=log)
        except Exception:
            proxy_route = relay.ProxyRoute()
        proxy_kind = proxy_route.kind or None
        proxy_url = proxy_route.url or None
        if proxy_url:
            log.info("routing through a %s relay" % ("free public" if proxy_kind == "free" else "region"))
    plan = None
    errs = []

    fn = resolvers.get(sid) if svc else None
    if fn:
        try:
            plan = fn(url, log=log)
        except Exception as ex:
            errs.append("resolver: %s" % ex)
            log.warn("resolver failed for %s: %s" % (sid or url, ex))
    if plan is None:
        try:
            plan = resolvers.get("@direct")(url)
        except Exception:
            plan = None
    if plan is None and engines.ytdlp_path() and PLAYLIST_RX.search(url):
        try:
            pl = engines.ytdlp_playlist_entries(url, cookie_file=cookies or None,
                                                log=log, proxy=proxy_route)
            entries = pl.get("entries") or []
            if len(entries) > 1:
                plan = MediaPlan(
                    title=pl.get("title") or "Playlist", page_url=url, streams=[],
                    notes="%d items in playlist" % len(entries),
                    extra={"episodes": entries, "expand": True})
        except Exception as ex:
            errs.append("playlist: %s" % ex)
            log.warn("couldn't list playlist %s: %s" % (url[:80], ex))
    if plan is None and engines.ytdlp_path():
        attempts = 3 if proxy_kind == "free" else 1
        for attempt in range(attempts):
            try:
                plan = engines.ytdlp_extract(url, cookie_file=cookies or None, log=log,
                                             proxy=proxy_route)
                break
            except Exception as ex:
                errs.append("yt-dlp: %s" % ex)
                log.warn("yt-dlp could not read %s: %s" % (url, ex))
                if proxy_kind == "free" and proxy_url and attempt + 1 < attempts:
                    try:
                        from . import freeproxy
                        freeproxy.report_failure(proxy_url)
                        proxy_route = relay.route_proxy(svc.id, log=log)
                        proxy_kind = proxy_route.kind or None
                        proxy_url = proxy_route.url or None
                    except Exception:
                        break
                    if not proxy_url:
                        break
                    log.info("retrying through the next free relay")
                else:
                    break
    empty_plan = None
    if (plan is not None and plan.engine == "yt-dlp"
            and not plan.streams and not plan.extra.get("episodes")):
        # yt-dlp found the page but no playable formats: let the extra
        # extractors and the generic page scan have a try, keeping the
        # metadata as a last resort.
        empty_plan = plan
        plan = None
        errs.append("yt-dlp: no playable formats")
    if plan is None and bool(config.settings().get("use_extras", True)):
        for label, fn in (("streamlink", engines.streamlink_extract),
                          ("lux", engines.lux_extract)):
            if not engines.optional_tool(label):
                continue
            try:
                plan = fn(url, cookie_file=cookies or None, log=log,
                          proxy=proxy_route)
                if (plan is not None and not plan.streams
                        and not plan.extra.get("episodes")):
                    errs.append("%s: no playable streams" % label)
                    plan = None
                if plan is not None:
                    break
            except Exception as ex:
                errs.append("%s: %s" % (label, ex))
                log.warn("%s could not read %s: %s" % (label, url, ex))
    if plan is None and allow_generic:
        try:
            plan = resolvers.get("@generic")(url, log=log)
        except Exception as ex:
            errs.append("page scan: %s" % ex)
    if plan is None and empty_plan is not None:
        plan = empty_plan
    if plan is None:
        msg = "could not resolve this link"
        if errs:
            msg += " (" + errs[0] + ")"
        if needs_session and not session_ready:
            if svc.id == "10play":
                msg += (" - 10 Play needs your 10 account session: sign in to "
                        "10.com.au in Firefox, then use Import session & retry")
            else:
                msg += (" - %s needs your own account session: import cookies with Tools > "
                        "Import cookies, or `fta cookies from-browser %s`" % (svc.name, svc.id))
        raise ResolveError(msg)
    if plan.engine == "yt-dlp":
        extractor = str(plan.extra.get("extractor") or "").strip()
        if extractor:
            try:
                registry.learn_host(extractor, url)
            except Exception:
                pass
    if svc:
        plan.service = plan.service or svc.id
        plan.service_name = plan.service_name or svc.name
    if not plan.page_url:
        plan.page_url = url
    # Carry the route's trust with the plan. A resolver-supplied proxy is
    # untrusted (no cookies/auth headers through it); an explicit user relay
    # chosen above stays trusted.
    if "proxy" in plan.extra:
        purl = plan.extra.get("proxy") or ""
        plan.extra["proxy_route"] = (relay.untrusted_route(purl, "resolver")
                                     if purl else relay.ProxyRoute())
    elif proxy_route and proxy_route.url:
        plan.extra["proxy_route"] = proxy_route
    if cookies:
        plan.auth = "cookies"
        plan.extra.setdefault("cookie_file", cookies)
    log.info("resolved %s -> %s (%d stream%s)" % (
        url[:90], plan.title or "untitled", len(plan.streams),
        "" if len(plan.streams) == 1 else "s"))
    return plan


def pick_variant(plan: MediaPlan, prefer="", log=None):
    v = plan.best_stream(prefer=prefer, allow_drm=True)
    if v is None:
        raise DownloadError("this plan has no downloadable stream")
    return v


def quality_cap(pref: str) -> int:
    """Settings quality preference -> max height (0 = best, no cap)."""
    s = str(pref or "").strip().lower()
    if not s or s in ("best", "auto", "max"):
        return 0
    if s in ("4k", "uhd", "2160p"):
        return 2160
    h = quality_height(s)
    if h < 144 or h > 4320:
        return 0
    return h


def pick_variant_quality(plan: MediaPlan, cap: int):
    """Best stream at or under a height cap (0 = plain best). Falls back to
    the overall best when nothing under the cap exists."""
    if not cap or len(plan.streams) < 2:
        return pick_variant(plan)

    def _h(s):
        return quality_height(s.quality)

    under = [s for s in plan.streams if _h(s) and _h(s) <= cap]
    if under:
        return max(under, key=_h)
    return pick_variant(plan)


def ytdlp_format_for(cap: int) -> str:
    """yt-dlp -f expression honoring a height cap ("": engine default, which
    merges best video + best audio). Falls back down to a single muxed file."""
    if not cap:
        return ""
    return "bv*[height<=%d]+ba/b[height<=%d]/bv*+ba/b" % (cap, cap)


def _plan_proxy_route(plan: MediaPlan, log=None):
    """Relay route for license/manifest requests (carries trust with it).
    An empty ProxyRoute means "explicit direct" (not auto routing)."""
    try:
        from . import relay
        if "proxy_route" in plan.extra:
            stored = plan.extra.get("proxy_route")
            if stored is None:
                return relay.ProxyRoute()
            if isinstance(stored, relay.ProxyRoute):
                return stored
            text = str(stored).strip()
            return relay.untrusted_route(text, "unknown") if text else relay.ProxyRoute()
        elif "proxy" in plan.extra:
            purl = str(plan.extra.get("proxy") or "").strip()
            return relay.untrusted_route(purl, "resolver") if purl else relay.ProxyRoute()
        route = relay.ProxyRoute()
        if plan.service:
            route = relay.route_proxy(plan.service, log=log)
        if not route.url and plan.page_url:
            route = relay.route_proxy_for_url(plan.page_url, log=log)
        return route if route.url else None
    except Exception:
        return None


def _ensure_keys(plan: MediaPlan, variant: StreamVariant, log):
    url_path = urllib.parse.urlsplit(variant.url or "").path.lower()
    is_manifest = variant.kind in ("hls", "dash") or url_path.endswith((".mpd", ".m3u8"))
    if not variant.drm and not is_manifest:
        return None
    license = (plan.extra.get("license_url") or "")
    headers = plan.extra.get("license_headers") or None
    route = _plan_proxy_route(plan, log=log)
    cookie = plan.extra.get("cookie_file") or ""
    if not cookie:
        svc = registry.get(plan.service)
        cookie = cookie_file_for(svc)
    learned = False
    if not license:
        try:
            from . import licenses
            lic = licenses.for_plan(plan)
            if lic:
                license = lic["url"]
                headers = dict(lic.get("headers") or {})
                if plan.extra.get("license_headers"):
                    headers.update(plan.extra["license_headers"])
        except Exception:
            lic = None
    # Auto layer: a manifest that spells out its own protection (PSSH/KID/LaURL)
    # works with the key layer even when no resolver or license map covers it.
    if (not license or not variant.pssh or not variant.drm) and variant.url:
        try:
            probe = keys.probe_protection(
                variant.url, headers=variant.headers or None, log=log,
                route=route, cookie_file=cookie or None)
        except Exception:
            probe = {}
        if probe:
            if probe.get("license_url") and not license:
                license = probe["license_url"]
                learned = True
            if probe.get("pssh") and not variant.pssh:
                variant.pssh = probe["pssh"]
            if probe.get("kid") and not variant.kid:
                variant.kid = probe["kid"]
            if probe.get("system") and not variant.drm:
                sysname = str(probe["system"]).strip().lower()
                if sysname and sysname != "aes-128":
                    variant.drm = sysname
    if not variant.drm:
        return None
    if learned and plan.service:
        try:
            from . import licenses
            content_id = str(plan.extra.get("content_id") or "")
            try:
                parts = urllib.parse.urlsplit(license)
                generic = (not parts.query and not parts.fragment
                           and not (content_id and content_id in license))
            except Exception:
                generic = False
            if generic:
                licenses.learn(plan.service, license)
                if log:
                    log.info("license endpoint learned for %s (saved for next time)" % plan.service)
            elif log:
                log.info("license endpoint learned for this title only (not saved service-wide)")
        except Exception:
            pass
    if not variant.pssh and variant.kid:
        variant.pssh = keys.pssh_from_kid(variant.kid)
    # Bypass: keys already in the cache (added by hand or learned during an
    # earlier download) decrypt the stream with no device file and no
    # license exchange at all.
    got_known = keys.known_keys(variant.pssh or "", variant.kid or "",
                                plan.extra.get("content_id") or "")
    if got_known:
        if log:
            log.info("known key(s) for this stream - license exchange skipped")
        return keys.key_strings(got_known)
    if not license:
        raise DownloadError(
            "this stream is protected and no license endpoint is known for this service. "
            "Add one with Tools > License endpoints (or `fta license set <service> <url>`), "
            "or add a content key with Tools > Content keys (or `fta key add KID:KEY`).")
    content_id = plan.extra.get("content_id") or ""
    from . import keyserver
    remote_ok = keyserver.enabled()
    if keys.key_layer_ready() or not remote_ok:
        try:
            got = keys.fetch_keys(
                variant.pssh, license, service=plan.service, headers=headers,
                cookie_file=cookie or None, content_id=content_id,
                kid=variant.kid, log=log, route=route)
            return keys.key_strings(got)
        except Exception as ex:
            if not remote_ok:
                raise
            if log:
                log.info("local device exchange failed (%s) - trying the hosted CDM service"
                         % str(ex)[:120])
    # No device file (or the local one failed): the hosted CDM does the same
    # license exchange - FTA still talks to the service's own license endpoint.
    got = keyserver.fetch_keys_remote(
        variant.pssh, license, service=plan.service, headers=headers,
        cookie_file=cookie or None, content_id=content_id,
        kid=variant.kid, log=log, route=route)
    return keys.key_strings(got)


def _library_name(plan: MediaPlan, name, episode_naming: bool):
    """Episode naming: when a plan title carries SxxEyy and the user/resolver
    didn't pick a name, use Kodi-style 'Show S01E02 - Title' naming."""
    if name or not episode_naming:
        return name
    if plan.extra.get("download_name"):
        return name
    from . import metadata
    split = metadata.split_series_title(plan.title or "")
    if split["season"] is not None and split["episode"] is not None and split["show"]:
        ep = split["after"] or ""
        base = "%s S%02dE%02d%s" % (split["show"], split["season"], split["episode"],
                                    (" - " + ep) if ep else "")
        return base + ".%(ext)s"
    return name


def download(plan_or_url, outdir=None, variant=None, progress=None, log=None,
             name=None, fmt=None, write_subs=None, audio_only=None,
             post_hook=None, duration=None, archive_mode=None,
             cancel_event=None, quality=None, container=None, audio_format=None,
             subtitle_mode=None, subtitle_langs=None, audio_track=None,
             audio_lang=None, threads=None, rate_limit_kbps=None) -> dict:
    """Download a MediaPlan (or resolve a URL first), keeping the PC awake
    while the transfer runs when `keep_awake` is enabled. Keyword options
    override the saved settings for this download (used by the CLI)."""
    held = None
    if config.settings().get("keep_awake", True):
        try:
            from . import power
            power.acquire()
            held = power
        except Exception:
            held = None
    try:
        return _download_inner(
            plan_or_url, outdir=outdir, variant=variant, progress=progress,
            log=log, name=name, fmt=fmt, write_subs=write_subs,
            audio_only=audio_only, post_hook=post_hook, duration=duration,
            archive_mode=archive_mode, cancel_event=cancel_event,
            quality=quality, container=container, audio_format=audio_format,
            subtitle_mode=subtitle_mode, subtitle_langs=subtitle_langs,
            audio_track=audio_track, audio_lang=audio_lang, threads=threads,
            rate_limit_kbps=rate_limit_kbps)
    finally:
        if held is not None:
            try:
                held.release()
            except Exception:
                pass


def _download_inner(plan_or_url, outdir=None, variant=None, progress=None, log=None,
                    name=None, fmt=None, write_subs=None, audio_only=None,
                    post_hook=None, duration=None, archive_mode=None,
                    cancel_event=None, quality=None, container=None,
                    audio_format=None, subtitle_mode=None, subtitle_langs=None,
                    audio_track=None, audio_lang=None, threads=None,
                    rate_limit_kbps=None) -> dict:
    """Download a MediaPlan (or resolve a URL first). Returns a result dict:
    {"ok", "files", "title", "service", "dir"}. audio_only extracts MP3 audio
    (needs ffmpeg, which first-run setup installs). duration caps the
    recording in seconds (live taping). archive_mode saves a source-page
    snapshot + metadata hash with the sidecar."""
    log = log or config.log("download")
    cfg = config.settings()
    outdir = Path(outdir or config.downloads_dir())
    outdir.mkdir(parents=True, exist_ok=True)
    plan = plan_or_url
    if isinstance(plan_or_url, str):
        plan = resolve(plan_or_url, log=log)
    layout_parts, layout_base = [], ""
    layout = str(cfg.get("library_layout") or "flat").strip().lower()
    if layout not in ("", "flat", "none"):
        try:
            from . import metadata
            layout_parts, layout_base = metadata.library_target_parts(plan.title or "", layout)
        except Exception:
            layout_parts, layout_base = [], ""
    if layout_parts:
        outdir = outdir.joinpath(*layout_parts)
        outdir.mkdir(parents=True, exist_ok=True)
    layout_name = (layout_base + ".%(ext)s") if (
        layout_base and not name and not plan.extra.get("download_name")) else ""
    sub_langs = str(
        subtitle_langs if subtitle_langs is not None
        else cfg.get("subtitle_langs") or "en.*,en").strip() or "en.*,en"
    # `duration` is an explicit taping cap (live DVR); a VOD's runtime stored
    # in plan.extra is metadata only and must never become a ffmpeg -t cap
    duration = int(duration) if duration else 0

    def _default_file_name():
        explicit = name or layout_name
        auto = _library_name(plan, explicit, episode_naming)
        return (auto or explicit or plan.extra.get("download_name")
                or "%(title)s.%(ext)s")
    q_pref = (str(quality) if quality is not None
              else str(cfg.get("quality_preference") or "best"))
    q_cap = quality_cap(q_pref)
    container = (container if container is not None
                 else cfg.get("container_preference"))
    container = str(container or "").strip().lower()
    if container not in ("mp4", "mkv"):
        container = ""
    audio_fmt = (audio_format if audio_format is not None
                 else cfg.get("audio_format"))
    audio_fmt = str(audio_fmt or "mp3").strip().lower()
    if audio_fmt not in ("mp3", "m4a", "flac", "opus", "vorbis", "wav"):
        audio_fmt = "mp3"
    sub_mode = (subtitle_mode if subtitle_mode is not None
                else cfg.get("subtitle_mode"))
    sub_mode = str(sub_mode or "embed").strip().lower()
    if sub_mode not in ("embed", "srt", "none"):
        sub_mode = "embed"
    audio_lang = str(
        audio_lang if audio_lang is not None
        else cfg.get("audio_language") or "").strip()
    audio_codec = str(
        audio_track if audio_track is not None
        else cfg.get("audio_codec") or "").strip().lower()
    if audio_codec not in ("ec-3", "ac-3", "aac", "opus"):
        audio_codec = ""
    if threads is None:
        try:
            threads = max(0, int(cfg.get("download_threads") or 0))
        except (TypeError, ValueError):
            threads = 0
    else:
        try:
            threads = max(0, int(threads))
        except (TypeError, ValueError):
            threads = 0
    if rate_limit_kbps is None:
        try:
            rate_limit_kbps = max(0, int(cfg.get("bandwidth_limit_kbps") or 0))
        except (TypeError, ValueError):
            rate_limit_kbps = 0
    else:
        try:
            rate_limit_kbps = max(0, int(rate_limit_kbps))
        except (TypeError, ValueError):
            rate_limit_kbps = 0
    write_subs = sub_mode != "none" if write_subs is None else bool(write_subs)
    archive_metadata = bool(cfg.get("archive_metadata", True))
    archive_mode = bool(cfg.get("archive_mode", False)) if archive_mode is None else bool(archive_mode)
    write_nfo = bool(cfg.get("write_nfo", True))
    episode_naming = bool(cfg.get("episode_naming", True))
    if audio_only is None:
        audio_only = bool(cfg.get("audio_only", False))
    proxy = None
    proxy_route = None
    explicit_route = False
    plan_cookie = plan.extra.get("cookie_file") or ""
    try:
        from . import relay
        stored = plan.extra.get("proxy_route")
        if stored is not None:
            explicit_route = True
            if isinstance(stored, relay.ProxyRoute):
                proxy_route = stored
            else:
                text = str(stored).strip()
                proxy_route = (relay.untrusted_route(text, "unknown")
                               if text else relay.ProxyRoute())
        elif "proxy" in plan.extra:
            # resolvers set "" to force a direct download (worldwide streams)
            # or a resolver-supplied proxy (untrusted: never gets credentials)
            explicit_route = True
            purl = str(plan.extra.get("proxy") or "").strip()
            proxy_route = (relay.untrusted_route(purl, "resolver")
                           if purl else relay.ProxyRoute())
        else:
            if plan.service:
                proxy_route = relay.route_proxy(plan.service, log=log)
            if not proxy_route.url:
                proxy_route = relay.route_proxy_for_url(plan.page_url, log=log)
        # keep an empty ProxyRoute as an explicit "direct" decision: None lets
        # engines fall back to transport-level auto routing
        proxy = proxy_route if (explicit_route or proxy_route.url) else None
    except Exception:
        proxy, proxy_route = None, None
    if proxy and proxy_route is not None and not proxy_route.trusted and plan_cookie:
        # Never hand user cookies to a free, unknown or resolver-supplied
        # relay; trust is carried with the chosen route, not looked up later.
        log.warn("untrusted relay in use - cookies are not sent through it")
        plan_cookie = ""
    files = []
    v = None
    if audio_only:
        target = plan.extra.get("ytdlp_url") or ""
        if not target and plan.streams:
            target = plan.streams[0].url
        if not target:
            target = plan.page_url or ""
        if not target:
            raise DownloadError("nothing to download for audio extraction")
        stem = name or plan.extra.get("download_name") or layout_base or (plan.title or "audio")
        stem = stem.rsplit(".%(ext)s", 1)[0]
        stem = engines.safe_stem(stem).replace("%", "%%")
        cookie = plan_cookie
        args = ["-x", "--audio-format", audio_fmt]
        if duration:
            args += ["--downloader", "ffmpeg",
                     "--downloader-args", "ffmpeg_i:-t %d" % duration]
        files = engines.ytdlp_download(
            target, outdir, name=stem + " [audio].%(ext)s", cookie_file=cookie or None,
            write_subs=False, progress=progress, log=log, proxy=proxy,
            extra_args=args, archive_metadata=archive_metadata,
            audio_lang=audio_lang, audio_codec=audio_codec, threads=threads,
            rate_limit_kbps=rate_limit_kbps,
            cancel_event=cancel_event)
    elif (plan.engine == "yt-dlp" and plan.extra.get("ytdlp_url")
          and variant is None
          and not any(getattr(s, "drm", "") for s in plan.streams)):
        cookie = plan_cookie
        chosen_fmt = fmt or ytdlp_format_for(q_cap)
        files = engines.ytdlp_download(
            plan.extra["ytdlp_url"], outdir,
            name=_default_file_name(),
            cookie_file=cookie or None, fmt=chosen_fmt,
            write_subs=write_subs, progress=progress, log=log, proxy=proxy,
            archive_metadata=archive_metadata,
            duration=duration or None, sub_langs=sub_langs,
            container=container, sub_mode=sub_mode, audio_lang=audio_lang,
            audio_codec=audio_codec, threads=threads,
            rate_limit_kbps=rate_limit_kbps,
            info_json=plan.extra.get("ytdlp_info") or None,
            cancel_event=cancel_event)
    else:
        v = variant or pick_variant_quality(plan, q_cap)
        if v.kind == "embed":
            files = engines.ytdlp_download(v.url, outdir,
                                           name=_default_file_name(),
                                           cookie_file=plan_cookie or None,
                                           write_subs=write_subs, progress=progress, log=log,
                                           proxy=proxy,
                                           archive_metadata=archive_metadata,
                                           duration=duration or None,
                                           sub_langs=sub_langs, sub_mode=sub_mode,
                                           audio_lang=audio_lang,
                                           audio_codec=audio_codec, threads=threads,
                                           rate_limit_kbps=rate_limit_kbps,
                                           cancel_event=cancel_event)
        elif v.kind == "page":
            files = engines.ytdlp_download(v.url, outdir,
                                           name=_default_file_name(),
                                           cookie_file=plan_cookie or None,
                                           write_subs=write_subs, progress=progress, log=log,
                                           proxy=proxy,
                                           archive_metadata=archive_metadata,
                                           duration=duration or None,
                                           container=container,
                                           sub_langs=sub_langs, sub_mode=sub_mode,
                                           audio_lang=audio_lang,
                                           audio_codec=audio_codec, threads=threads,
                                           rate_limit_kbps=rate_limit_kbps,
                                           cancel_event=cancel_event)
        elif (v.drm or v.kind in ("hls", "dash")
              or urllib.parse.urlsplit(v.url or "").path.lower().endswith((".mpd", ".m3u8"))):
            key_strings = _ensure_keys(plan, v, log)
            if v.drm:
                stem = engines.safe_stem(name or layout_base or plan.extra.get("download_name") or plan.title or "video")
                out = engines.nm3u8dl_download(v.url, outdir, stem, headers=v.headers or None,
                                               keys=key_strings, progress=progress, log=log, proxy=proxy,
                                               cookie_file=plan_cookie or None,
                                               cancel_event=cancel_event)
                files = [out]
            else:
                n = _default_file_name()
                if engines.find_tool("N_m3u8DL-RE"):
                    stem = engines.safe_stem(name or layout_base or plan.extra.get("download_name") or plan.title or "video")
                    out = engines.nm3u8dl_download(v.url, outdir, stem, headers=v.headers or None,
                                                   progress=progress, log=log, proxy=proxy,
                                                   cookie_file=plan_cookie or None,
                                                   live_limit=duration or None,
                                                   cancel_event=cancel_event)
                    files = [out]
                else:
                    files = engines.ytdlp_download(
                        v.url, outdir, name=n,
                        headers=v.headers or None, write_subs=write_subs,
                        cookie_file=plan_cookie or None,
                        progress=progress, log=log, proxy=proxy,
                        archive_metadata=archive_metadata, duration=duration or None,
                        sub_langs=sub_langs, fmt=ytdlp_format_for(q_cap),
                        container=container, sub_mode=sub_mode, audio_lang=audio_lang,
                        audio_codec=audio_codec, threads=threads,
                        rate_limit_kbps=rate_limit_kbps,
                        cancel_event=cancel_event)
        else:  # mp4 / webm / direct
            n = _default_file_name()
            if n.endswith(".mp4") and "%(" not in n:
                n = n[:-4] + ".%(ext)s"
            files = engines.ytdlp_download(v.url, outdir, name=n, headers=v.headers or None,
                                           write_subs=write_subs,
                                           cookie_file=plan_cookie or None,
                                           progress=progress, log=log,
                                           proxy=proxy,
                                           archive_metadata=archive_metadata,
                                           duration=duration or None,
                                           sub_langs=sub_langs,
                                           container=container, sub_mode=sub_mode,
                                           audio_lang=audio_lang,
                                           audio_codec=audio_codec, threads=threads,
                                           rate_limit_kbps=rate_limit_kbps,
                                           cancel_event=cancel_event)
    if cancel_event is not None and cancel_event.is_set():
        raise DownloadCanceled("download canceled")
    result = {
        "ok": bool(files),
        "files": [str(f) for f in files],
        "title": plan.title,
        "service": plan.service,
        "service_name": plan.service_name,
        "dir": str(outdir),
        "at": time.time(),
        "sidecars": [],
        "nfo": [],
        "capture": {},
        "duration": int(duration or 0),
    }
    lib_meta = {}
    if files and write_nfo:
        try:
            from . import metadata
            lib_meta = metadata.enrich_plan(plan)
        except Exception:
            lib_meta = {}
    if files and archive_mode:
        try:
            from . import archiver
            result["capture"] = archiver.capture_page(plan, result, log=log,
                                                      outdir=outdir)
        except Exception:
            result["capture"] = {}
    if files and cfg.get("write_sidecar", True):
        try:
            result["sidecars"] = write_sidecar(plan, result, outdir=outdir)
        except Exception:
            result["sidecars"] = []
    hook = cfg.get("post_hook") if post_hook is None else post_hook
    result["hooks"] = []
    if hook and result.get("files"):
        import subprocess

        values = {
            "file": _hook_quote(result["files"][0]),
            "title": _hook_quote(plan.title or ""),
            "service": (_hook_safe_text(plan.service or "") if os.name == "nt"
                        else shlex.quote(plan.service or "")),
        }
        for f in result["files"]:
            values["file"] = _hook_quote(f)
            cmd = re.sub(r"\{(file|title|service)\}",
                         lambda m: values.get(m.group(1), m.group(0)),
                         str(hook))
            try:
                rc = subprocess.call(cmd, shell=True)
            except Exception:
                rc = -1
            result["hooks"].append({"cmd": cmd, "rc": rc})
    if files and write_nfo:
        try:
            from . import metadata
            result["nfo"] = metadata.write_library_nfos(files, plan, meta=lib_meta)
        except Exception:
            result["nfo"] = []
    record_history(result, plan)
    return result


def _sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return ""


def _sidecar_url(url, strip_query=True) -> str:
    """Provenance-safe URL: no userinfo, and signed query/fragment tokens
    dropped for media stream URLs (expiring CDN signatures shouldn't end up
    archived in a sidecar)."""
    raw = str(url or "")
    try:
        parts = urllib.parse.urlsplit(raw)
    except ValueError:
        return raw
    if not parts.scheme or not parts.netloc:
        return raw
    host = parts.hostname or ""
    if ":" in host and not host.startswith("["):
        host = "[%s]" % host
    try:
        port = parts.port
    except ValueError:
        port = None
    port_bit = (":%d" % port) if port else ""
    return urllib.parse.urlunsplit((
        parts.scheme, host + port_bit, parts.path,
        "" if strip_query else parts.query,
        "" if strip_query else parts.fragment))


def write_sidecar(plan: MediaPlan, result: dict, outdir=None) -> list:
    """Archive sidecar: <file>.fta.json next to the first downloaded file - the
    provenance record for lost-media archiving (title, source page, service,
    timestamp, stream choices, file sizes and SHA-256)."""
    # engines normally report absolute paths, but resolve relative ones
    # against the download folder so sidecars never land in the CWD
    def _abs(f):
        p = Path(f)
        if not p.is_absolute() and outdir:
            p = Path(outdir) / p
        return p
    first = _abs(result["files"][0])
    files = list(result.get("files", []))

    def _entry(f):
        p = _abs(f)
        try:
            size = p.stat().st_size
        except OSError:
            size = 0
        return {"file": p.name, "size": size, "sha256": _sha256_of(p)}

    if len(files) > 1:
        # hash multi-file downloads concurrently (large files are I/O bound)
        try:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=min(4, len(files))) as pool:
                entries = list(pool.map(_entry, files))
        except Exception:
            entries = [_entry(f) for f in files]
    else:
        entries = [_entry(f) for f in files]
    extra = {k: v for k, v in plan.extra.items()
             if k in ("archive_id", "archive_files", "feed", "license_url", "content_id")}
    if extra.get("license_url"):
        extra["license_url"] = _sidecar_url(extra["license_url"])
    doc = {
        "tool": "FTA",
        "version": VERSION,
        "archived_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "title": plan.title,
        "service": plan.service,
        "service_name": plan.service_name,
        "page_url": _sidecar_url(plan.page_url, strip_query=False),
        "notes": plan.notes,
        "tvmaze": plan.extra.get("tvmaze") or None,
        "files": entries,
        "streams": [{"url": _sidecar_url(s.url), "kind": s.kind,
                     "quality": s.quality, "drm": s.drm,
                     "source": s.source, "note": s.note}
                    for s in plan.streams[:12]],
        "extra": extra,
    }
    if result.get("capture"):
        doc["capture"] = result["capture"]
    try:
        from . import archiver
        doc["metadata_sha256"] = archiver.metadata_sha256(doc)
    except Exception:
        pass
    side = first.with_name(first.name + ".fta.json")
    side.parent.mkdir(parents=True, exist_ok=True)
    config.atomic_write_text(side, json.dumps(doc, indent=1, ensure_ascii=False))
    return [str(side)]


def record_history(result: dict, plan: MediaPlan):
    try:
        config.data_dir().mkdir(parents=True, exist_ok=True)
        rec = {
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "service": plan.service, "service_name": plan.service_name,
            "title": plan.title, "url": plan.page_url,
            "files": result.get("files", []), "ok": result.get("ok", False),
        }
        if result.get("duration"):
            rec["duration"] = int(result["duration"])
        with config.STATE_LOCK:
            with open(config.data_dir() / "history.jsonl", "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def read_history(limit=500) -> list:
    p = config.data_dir() / "history.jsonl"
    out = []
    for line in config.tail_lines(p, limit=limit, max_bytes=1_000_000):
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out

