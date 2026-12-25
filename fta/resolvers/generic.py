"""Generic page resolver: reads a page's own media hints into a MediaPlan.

Handles og:video, JSON-LD VideoObject, embedded HLS/DASH/MP4 addresses,
<video>/<source> tags, known player iframes (YouTube/Vimeo/Dailymotion) and
feeds (podcast/audio pages) for any link outside the registry or when a
service's own extractor fails on a public page.
"""
from __future__ import annotations

import html
import json
import re
from urllib.parse import urljoin

from .. import net
from ..engines import proof_manifest
from ..model import MediaPlan, StreamVariant, ResolveError
from .previews import _meta_content

OG_TITLE_RX = re.compile(r'property=["\']og:title["\']\s+content=["\']([^"\']*)')
TITLE_RX = re.compile(r"<title[^>]*>(.*?)</title>", re.S | re.I)
OG_VIDEO_RX = re.compile(
    r'property=["\']og:video(?::url|:secure_url)?["\']\s+content=["\']([^"\']+)')
M3U8_RX = re.compile(r'https?://[^\s"\'<>\\]+?\.m3u8(?:\?[^\s"\'<>\\]*)?')
MPD_RX = re.compile(r'https?://[^\s"\'<>\\]+?\.mpd(?:\?[^\s"\'<>\\]*)?')
MP4_RX = re.compile(r'https?://[^\s"\'<>\\]+?\.mp4(?:\?[^\s"\'<>\\]*)?')
LDJSON_RX = re.compile(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', re.S | re.I)
IFRAME_RX = re.compile(r'<iframe[^>]+src=["\']([^"\']+)["\']', re.I)
VIDEO_SRC_RX = re.compile(r'<(?:video|source)\b[^>]+src=["\']([^"\']+)["\']', re.I)
DRM_HINT_RX = re.compile(r'widevine|playready|contentprotection', re.I)

# known embed players -> canonical watch/download page yt-dlp understands
YT_EMBED_RX = re.compile(
    r'(?:youtube(?:-nocookie)?\.com/(?:embed|shorts|live)/|youtu\.be/|youtube\.com/watch\?[^"\']*?v=)'
    r'([A-Za-z0-9_-]{11})')
VIMEO_EMBED_RX = re.compile(r'player\.vimeo\.com/video/(\d+)')
DM_EMBED_RX = re.compile(r'dailymotion\.com/embed/(?:video/)?([A-Za-z0-9]+)')


DIRECT_MEDIA_RX = re.compile(
    r"\.(m3u8|mpd|mp4|webm|mkv|mov|mp3|m4a|aac|ogg|oga|opus|flac|wav)(?:$|[?#])", re.I)
_DIRECT_KINDS = {
    "m3u8": "hls", "mpd": "dash", "mp4": "mp4", "webm": "webm", "mkv": "mp4",
    "mov": "mp4", "mp3": "mp4", "m4a": "mp4", "aac": "mp4", "ogg": "mp4",
    "oga": "mp4", "opus": "mp4", "flac": "mp4", "wav": "mp4",
}


def direct_media_plan(url: str):
    """A pasted direct media URL (.m3u8/.mpd/.mp4/.mp3 ...) becomes a plan
    without any page fetch: works even with no extractor installed."""
    from urllib.parse import unquote, urlsplit
    path = urlsplit(url).path or ""
    m = DIRECT_MEDIA_RX.search(path)
    if not m:
        return None
    ext = m.group(1).lower()
    kind = _DIRECT_KINDS.get(ext, "mp4")
    name = unquote(path.rsplit("/", 1)[-1]) if "/" in path else ""
    stem = re.sub(r"\." + re.escape(ext) + r"$", "", name, flags=re.I)
    stem = re.sub(r'[\\/:*?"<>|]+', " ", stem).strip() or "media"
    title = re.sub(r"[_+]+", " ", stem).strip() or "media"
    return MediaPlan(
        title=title, page_url=url,
        streams=[StreamVariant(url=url, kind=kind, source="direct link")],
        engine="auto", notes="direct media link",
        extra={"direct_link": True, "download_name": stem + ".%(ext)s"},
    )


def kind_of(url: str) -> str:
    low = url.lower()
    if ".m3u8" in low:
        return "hls"
    if ".mpd" in low:
        return "dash"
    if ".mp4" in low:
        return "mp4"
    if ".webm" in low:
        return "webm"
    return "page"


def _jsonld_urls(text: str):
    out = []
    for blob in LDJSON_RX.findall(text):
        try:
            data = json.loads(blob.strip())
        except ValueError:
            continue
        stack = [data]
        while stack:
            cur = stack.pop()
            if isinstance(cur, list):
                stack.extend(cur)
            elif isinstance(cur, dict):
                for k in ("contentUrl", "embedUrl"):
                    v = cur.get(k)
                    if isinstance(v, str) and v.startswith("http"):
                        out.append((html.unescape(v), k))
                stack.extend(cur.values())
    return out


def _embed_url(src: str):
    """Canonical yt-dlp-friendly URL when an iframe points at a known player."""
    s = html.unescape(src or "")
    m = YT_EMBED_RX.search(s)
    if m:
        return "https://www.youtube.com/watch?v=%s" % m.group(1)
    m = VIMEO_EMBED_RX.search(s)
    if m:
        return "https://vimeo.com/%s" % m.group(1)
    m = DM_EMBED_RX.search(s)
    if m:
        return "https://www.dailymotion.com/video/%s" % m.group(1)
    return ""


def _page_title(text: str) -> str:
    og = _meta_content(text, ("og:title",))
    if og:
        return html.unescape(og).strip()
    t = TITLE_RX.search(text)
    return re.sub(r"\s+", " ", html.unescape(t.group(1))).strip() if t else ""


def _feed_fallback(url, text, log):
    try:
        from . import feeds
        return feeds.resolve_feed(url, log, page_text=text)
    except ResolveError:
        raise
    except Exception:
        return None


def resolve_generic(url: str, log=None):
    try:
        text = net.fetch_text(url, timeout=30)
    except Exception as e:
        raise ResolveError("couldn't read the page: %s" % e)
    text = text.replace("\\/", "/")
    title = _page_title(text)
    raw = []
    og_video = _meta_content(
        text, ("og:video", "og:video:url", "og:video:secure_url"))
    if og_video:
        raw.append((html.unescape(og_video), "og:video"))
    for v, key in _jsonld_urls(text):
        raw.append((v, key))
    for m in M3U8_RX.finditer(text):
        raw.append((html.unescape(m.group(0)).replace("\\/", "/"), "page m3u8"))
    for m in MPD_RX.finditer(text):
        raw.append((html.unescape(m.group(0)).replace("\\/", "/"), "page mpd"))
    if not raw:
        for m in MP4_RX.finditer(text):
            raw.append((html.unescape(m.group(0)).replace("\\/", "/"), "page mp4"))
    if not raw:
        for m in VIDEO_SRC_RX.finditer(text):
            src = html.unescape(m.group(1)).strip()
            if src and not src.startswith("blob:"):
                raw.append((urljoin(url, src), "video tag"))

    streams, seen = [], set()
    for media, source in raw:
        if media in seen:
            continue
        seen.add(media)
        kind = kind_of(media)
        if kind in ("hls", "dash"):
            try:
                proof_manifest(media, headers={"Referer": url}, log=log)
            except ResolveError:
                continue
        streams.append(StreamVariant(url=media, kind=kind, headers={"Referer": url},
                                     source=source))
    if streams:
        return MediaPlan(title=title, page_url=url, streams=streams, engine="auto",
                         extra={"generic_resolver": True})

    # embedded player iframes (YouTube / Vimeo / Dailymotion)
    for src in IFRAME_RX.findall(text):
        embed = _embed_url(urljoin(url, html.unescape(src)))
        if embed:
            if log:
                log.info("embedded player found: %s" % embed[:80])
            return MediaPlan(title=title, page_url=url,
                             streams=[StreamVariant(url=embed, kind="embed",
                                                    source="iframe embed")],
                             engine="auto", extra={"generic_resolver": True})

    # podcast / audio page linking a feed, or a feed URL itself
    plan = _feed_fallback(url, text, log)
    if plan is not None:
        if not plan.title and title:
            plan.title = title
        return plan
    raise ResolveError("no public video address found on that page")
