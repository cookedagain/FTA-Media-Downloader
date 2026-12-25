"""Media feed resolver: podcast / audio / video feeds.

Finds a page's RSS/Atom feed (explicit feed links, .rss URLs) or reads a pasted
feed URL directly, and turns its enclosure URLs into a MediaPlan: the latest
episode as the main stream, the rest offered as follow-on queue items.
"""
from __future__ import annotations

import html
import re

from .. import net
from ..model import MediaPlan, StreamVariant, ResolveError

LINK_TAG_RX = re.compile(r"<link\b[^>]*>", re.I)
HREF_RX = re.compile(r'href=["\']([^"\']+)["\']', re.I)
RSS_HINT_RX = re.compile(r"\.rss(?:$|\?|#)|/rss/?$|/feed/?$|feeds\.|feedburner|\.xml(?:\?|$)", re.I)
RSS_ITEM_RX = re.compile(r"<(?:item|entry)\b[^>]*>(.*?)</(?:item|entry)>", re.S | re.I)
RSS_TITLE_RX = re.compile(r"<title[^>]*>(.*?)</title>", re.S | re.I)
RSS_ENCL_RX = re.compile(r'<enclosure\b[^>]*\burl=["\']([^"\']+)["\']', re.I)
RSS_MEDIA_RX = re.compile(r'<media:content\b[^>]*\burl=["\']([^"\']+)["\']', re.I)
RSS_LINK_ENTRY_RX = re.compile(r'<link\b[^>]*\bhref=["\']([^"\']+)["\']', re.I)
CDATA_RX = re.compile(r"^\s*<!\[CDATA\[(.*?)\]\]>\s*$", re.S)
FEED_START_RX = re.compile(r"<(?:rss|feed|rdf:RDF)\b", re.I)
AUDIO_EXT_RX = re.compile(r"\.(mp3|m4a|aac|ogg|oga|opus|wav|flac|mp4|m4v|mov|webm|mkv|ts)(?:$|\?)", re.I)
BAD_FN_RX = re.compile(r'[\\/:*?"<>|]+')


def _clean(s: str) -> str:
    s = (s or "").strip()
    m = CDATA_RX.match(s)
    if m:
        s = m.group(1)
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def find_feed_url(text: str, base: str):
    """A page's feed URL from its <link> tags, or an explicit feed href."""
    from urllib.parse import urljoin
    if not text:
        return ""
    for tag in LINK_TAG_RX.findall(text):
        low = tag.lower()
        if not any(s in low for s in (
                "application/rss", "application/atom", "application/feed",
                "rss+xml", "atom+xml")):
            continue
        m = HREF_RX.search(tag)
        if m:
            return urljoin(base, html.unescape(m.group(1)))
    for m in re.finditer(r'href=["\']([^"\']+)["\']', text, re.I):
        h = html.unescape(m.group(1))
        hlow = h.lower().split("?", 1)[0].split("#", 1)[0]
        if re.search(r"(\.rss$|/rss/?$|/feed/?$|/feed\.xml$|feeds\.|"
                     r"(?:^|[/_.-])(?:rss|feed|atom|podcast)[^/]*\.xml$)", hlow):
            return urljoin(base, h)
        if hlow.endswith(".xml") and "sitemap" not in hlow:
            return urljoin(base, h)
    return ""


def parse_feed(text: str) -> dict:
    """{'title': channel title, 'items': [{'title', 'url'}]} from RSS/Atom text."""
    out = {"title": "", "items": []}
    head = text[:4000]
    tm = RSS_TITLE_RX.search(head)
    if tm:
        out["title"] = _clean(tm.group(1))
    for block in RSS_ITEM_RX.findall(text):
        t = RSS_TITLE_RX.search(block)
        title = _clean(t.group(1)) if t else ""
        e = RSS_ENCL_RX.search(block) or RSS_MEDIA_RX.search(block)
        url = html.unescape(e.group(1)) if e else ""
        if not url:
            # Atom: <link rel="enclosure" href="...">
            for tag in LINK_TAG_RX.findall(block):
                if 'rel="enclosure"' in tag.lower() or "rel='enclosure'" in tag.lower():
                    m = HREF_RX.search(tag)
                    if m:
                        url = html.unescape(m.group(1))
                        break
        if not url:
            # a bare link to a media file
            for m in RSS_LINK_ENTRY_RX.finditer(block):
                cand = html.unescape(m.group(1))
                if AUDIO_EXT_RX.search(cand):
                    url = cand
                    break
        if url:
            if url.startswith("//"):
                url = "https:" + url
            out["items"].append({"title": title or "Episode", "url": url})
    return out


def _safe(text: str) -> str:
    s = BAD_FN_RX.sub(" ", text or "").strip()
    return re.sub(r"\s+", " ", s)[:100] or "episode"


def _plan_from_feed(feed_url: str, page_url: str, text: str, log=None):
    info = parse_feed(text)
    items = info["items"]
    if not items:
        return None
    first = items[0]
    kind = "hls" if ".m3u8" in first["url"].lower() else (
        "dash" if ".mpd" in first["url"].lower() else "mp4")
    if log:
        log.info("feed: %d media item(s)" % len(items))
    return MediaPlan(
        title=info["title"] or first["title"], page_url=page_url,
        streams=[StreamVariant(url=first["url"], kind=kind, source="feed")],
        engine="auto",
        notes="media feed (%d episodes)" % len(items),
        extra={"feed": feed_url, "episodes": items[1:],
               "download_name": _safe(first["title"]) + " [podcast].%(ext)s"},
    )


def resolve_feed(url: str, log=None, page_text=None):
    """Resolve a page that links a feed, or a feed URL directly. None if none found."""
    feed_url = ""
    if page_text is not None:
        if FEED_START_RX.search(page_text[:2000]):
            plan = _plan_from_feed(url, url, page_text, log)
            if plan is None:
                raise ResolveError("that feed carries no media items")
            return plan
        feed_url = find_feed_url(page_text, url)
        if not feed_url:
            return None
    else:
        try:
            text = net.fetch_text(url, timeout=30)
        except Exception:
            return None
        if FEED_START_RX.search(text[:2000]):
            plan = _plan_from_feed(url, url, text, log)
            if plan is None:
                raise ResolveError("that feed carries no media items")
            return plan
        feed_url = find_feed_url(text, url)
        if not feed_url:
            return None
    try:
        feed_text = net.fetch_text(feed_url, timeout=30)
    except Exception as e:
        raise ResolveError("couldn't read the feed: %s" % e)
    plan = _plan_from_feed(feed_url, url, feed_text, log)
    if plan is None:
        raise ResolveError("that feed carries no media items")
    return plan
