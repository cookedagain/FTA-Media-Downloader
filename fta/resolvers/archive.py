"""Internet Archive item resolver (the lost-media vault).

Pasted archive.org/details/<id> links resolve natively through the public
metadata API (https://archive.org/metadata/<id>): every downloadable
audio/video file in the item becomes a stream (largest first), with original
filenames preserved in the stream notes. This works for items yt-dlp cannot
parse (odd container tags, multi-file uploads, audio-only items).
"""
from __future__ import annotations

import json
import re
import urllib.parse
from urllib.parse import quote

from .. import net
from ..model import MediaPlan, StreamVariant, ResolveError

DETAILS_RX = re.compile(r"archive\.org/(?:details|embed|download)/([^/?#]+)", re.I)
SEARCH_RX = re.compile(r"archive\.org/(?:search|advancedsearch\.php)\?(.*)", re.I)
WAYBACK_RX = re.compile(r"web\.archive\.org/web/[^/]+/(https?://.*)", re.I)
MEDIA_EXTS = {
    "mp4", "m4v", "webm", "mkv", "mov", "ogv", "mpg", "mpeg", "avi", "flv", "ts",
    "mp3", "m4a", "aac", "ogg", "oga", "opus", "flac", "wav",
}
VIDEO_EXTS = {"mp4", "m4v", "webm", "mkv", "mov", "ogv", "mpg", "mpeg", "avi", "flv", "ts"}
BAD_FN = re.compile(r'[\\/:*?"<>|]+')


def _safe(text: str) -> str:
    return re.sub(r"\s+", " ", BAD_FN.sub(" ", str(text or ""))).strip()[:110] or "archive-item"


def _text(v) -> str:
    if isinstance(v, list):
        v = v[0] if v else ""
    return str(v or "").strip()


def _ext(name: str) -> str:
    low = (name or "").lower()
    return low.rsplit(".", 1)[-1] if "." in low else ""


def archive(url: str, log=None):
    url = url or ""
    if WAYBACK_RX.search(url):
        from . import generic
        direct = generic.direct_media_plan(url)
        if direct:
            direct.notes = "Wayback Machine snapshot"
            direct.page_url = url
            direct.extra["wayback"] = True
            return direct
        try:
            plan = generic.resolve_generic(url, log=log)
        except Exception as ex:
            raise ResolveError("couldn't read that Wayback Machine snapshot: %s" % ex)
        if plan.extra.get("feed"):
            plan.notes = (plan.notes + " | " if plan.notes else "") + "Wayback Machine snapshot"
        plan.extra["wayback"] = True
        if log:
            log.info("Wayback Machine snapshot resolved: %s" % url[:90])
        return plan
    sm = SEARCH_RX.search(url)
    if sm:
        from .. import archiver
        qs = urllib.parse.parse_qs(sm.group(1))
        q = (qs.get("q") or qs.get("query") or [""])[0].strip()
        if not q:
            return None
        try:
            rows = int((qs.get("rows") or ["20"])[0] or 20)
        except ValueError:
            rows = 20
        try:
            docs = archiver.archive_search(q, rows=min(max(rows, 1), 50), log=log)
        except Exception as ex:
            raise ResolveError(str(ex))
        if not docs:
            raise ResolveError("Internet Archive search returned no items")
        eps = [{"title": d["title"] or d["identifier"], "url": d["url"]}
               for d in docs]
        return MediaPlan(
            service="archive", service_name="Internet Archive",
            title="Internet Archive search: %s" % q, page_url=url, streams=[],
            notes="%d item(s) from archive.org search" % len(eps),
            extra={"episodes": eps, "expand": True, "archive_query": q})
    m = DETAILS_RX.search(url)
    if not m:
        return None
    ident = urllib.parse.unquote(m.group(1))
    try:
        data = json.loads(net.fetch_text(
            "https://archive.org/metadata/%s" % quote(ident, safe=""), timeout=25))
    except Exception as e:
        raise ResolveError("couldn't read that Internet Archive item: %s" % e)
    if not isinstance(data, dict):
        raise ResolveError("the Internet Archive returned an unreadable metadata reply")
    meta = data.get("metadata") or {}
    if isinstance(meta, dict) and isinstance(meta.get("metadata"), dict):
        meta = meta["metadata"]
    files = data.get("files") or []
    cands = []
    seen = set()
    for f in files:
        if not isinstance(f, dict):
            continue
        name = str(f.get("name") or "")
        ext = _ext(name)
        if ext not in MEDIA_EXTS or name in seen:
            continue
        seen.add(name)
        try:
            size = int(f.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        is_thumb = "thumb" in (f.get("format") or "").lower()
        if is_thumb:
            continue
        cands.append((size, name, ext, str(f.get("format") or "")))
    title = _text(meta.get("title")) or ident
    if not cands and _text(meta.get("mediatype")).lower() == "collection":
        from .. import archiver
        try:
            docs = archiver.archive_search("collection:%s" % ident, rows=24, log=log)
        except Exception as ex:
            raise ResolveError(str(ex))
        if docs:
            eps = [{"title": d["title"] or d["identifier"], "url": d["url"]}
                   for d in docs]
            return MediaPlan(
                service="archive", service_name="Internet Archive", title=title,
                page_url=url, streams=[],
                notes="%d item(s) in this Internet Archive collection" % len(eps),
                extra={"episodes": eps, "expand": True,
                       "archive_collection": ident})
    if not cands:
        raise ResolveError("that Internet Archive item has no downloadable audio/video files")
    # videos first (largest first), then audio (largest first)
    cands.sort(key=lambda c: (0 if c[2] in VIDEO_EXTS else 1, -c[0]))
    streams = []
    for size, name, ext, fmt in cands[:16]:
        if ext in ("mp4", "m4v", "mkv", "mov", "mpg", "mpeg", "avi", "flv", "ts", "webm", "ogv"):
            kind = "mp4" if ext in ("mp4", "m4v", "mkv", "mov", "mpg", "mpeg", "avi", "flv", "ts") else "webm"
        else:
            kind = "mp4"  # direct audio file; yt-dlp takes the extension from the URL
        streams.append(StreamVariant(
            url="https://archive.org/download/%s/%s" % (quote(ident, safe=""), quote(name)),
            kind=kind, quality=fmt or "", source="archive.org", note=name))
    creator = _text(meta.get("creator"))
    date = _text(meta.get("date"))
    notes = "Internet Archive item %s" % ident
    if creator:
        notes += " | " + creator[:80]
    if date:
        notes += " | " + date[:40]
    if log:
        log.info("archive.org item %s: %d media file(s)" % (ident, len(streams)))
    return MediaPlan(
        service="archive", service_name="Internet Archive", title=title,
        page_url=url, streams=streams, engine="auto",
        notes=notes,
        extra={"archive_id": ident, "archive_files": len(streams),
               "download_name": _safe(title) + " [archive.org].%(ext)s"},
    )
