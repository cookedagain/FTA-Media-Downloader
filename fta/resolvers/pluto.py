"""Pluto TV: free live channels via the public channels API.

Pluto's live channels are plain HLS behind the public /v2/channels feed (no
account). On-demand titles sit behind Pluto's geo/account playback service.
"""
from __future__ import annotations

import json
import re
import urllib.parse

from .. import net
from ..model import MediaPlan, StreamVariant, ResolveError

PLUTO_CHANNELS = "https://api.pluto.tv/v2/channels"
LIVE_RX = re.compile(r"pluto\.tv/(?:[a-z]{2}(?:-[a-z]{2})?/)?live-tv/([a-z0-9-]+)", re.I)
BAD_FN = re.compile(r'[\\/:*?"<>|]+')


def _safe(text: str) -> str:
    s = BAD_FN.sub(" ", text or "").strip()
    return re.sub(r"\s+", " ", s)[:100] or "channel"


def _stitch_url(url: str) -> str:
    """Fill the device query fields Pluto's stitcher requires (HTTP 400 without
    deviceMake/deviceModel/deviceType); non-empty values already in the feed
    URL are kept."""
    parts = urllib.parse.urlsplit(url)
    query = dict(urllib.parse.parse_qsl(parts.query, keep_blank_values=True))
    for key, value in (("deviceMake", "Chrome"), ("deviceModel", "Chrome"),
                       ("deviceType", "web"), ("appName", "web")):
        if not query.get(key):
            query[key] = value
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(query),
         parts.fragment))


def _channels():
    raw = net.fetch_text(PLUTO_CHANNELS, timeout=25)
    data = json.loads(raw)
    if not isinstance(data, list):
        raise ValueError("unexpected channel list")
    return [c for c in data if isinstance(c, dict)]


def pluto(url: str, log=None):
    m = LIVE_RX.search(url or "")
    if not m:
        return None  # VOD pages go through yt-dlp/generic
    slug = m.group(1).lower()
    try:
        channels = _channels()
    except Exception as e:
        raise ResolveError("couldn't read Pluto TV's channel list: %s" % e)
    pick = None
    for ch in channels:
        cs = str(ch.get("slug") or "").lower()
        if cs == slug or cs.startswith(slug + "-"):
            pick = ch
            break
    if pick is None:
        for ch in channels:
            cs = str(ch.get("slug") or "").lower()
            if cs and cs in (url or "").lower():
                pick = ch
                break
    if pick is None:
        raise ResolveError("Pluto TV doesn't list that live channel (on-demand titles need "
                           "a Pluto TV account in a supported region)")
    streams = []
    for u in (pick.get("stitched") or {}).get("urls") or []:
        uu = (u or {}).get("url") or ""
        if not uu:
            continue
        uu = _stitch_url(uu)
        low = uu.lower()
        kind = "hls" if ((u or {}).get("type") == "hls" or ".m3u8" in low) else (
            "dash" if ".mpd" in low else "mp4")
        streams.append(StreamVariant(url=uu, kind=kind, source="pluto live"))
    if not streams:
        raise ResolveError("Pluto TV's channel entry has no playable stream")
    name = str(pick.get("name") or slug)
    if log:
        log.info("Pluto TV live channel: %s (%d stream%s)" % (
            name, len(streams), "" if len(streams) == 1 else "s"))
    return MediaPlan(
        service="plutotv", service_name="Pluto TV", title="%s (live)" % name,
        page_url=url, streams=streams, engine="auto",
        notes="free Pluto TV live channel",
        extra={"download_name": _safe(name) + " [Pluto TV live].mp4"},
    )

