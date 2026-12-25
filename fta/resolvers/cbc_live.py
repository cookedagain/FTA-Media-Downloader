"""CBC Gem live channels: lineup JSON + the radio-canada media validation API.

Stock yt-dlp's gem.cbc.ca:live extractor reads the old per-channel page shape
(freeTv.streams in __NEXT_DATA__) - the site now renders every live page as a
lineup, so it fails with "livestream is now offline" even for live channels.
FTA reads the current shape instead: lineups.results[].items[] carry the
channel's formattedIdMedia; the stream comes from
services.radio-canada.ca/media/validation/v2 (appCode=medianetlive), which is
open (no account). Both stream CDNs (CBC's cbcrclinear-* and the Amagi ones)
IP-gate their segments outside Canada, and Akamai tokens are bound to the
requesting IP - so the token is requested through the same relay the download
will use, and the download is pinned to that relay too.

Verified live (2026-12-22): lineup JSON on gem.cbc.ca/live/44, validation API
-> HLS master, and a real 15 s recording of CBC News Network (720p h264+aac)
through the free CA relay.
"""
from __future__ import annotations

import json
import re

from .. import net
from ..model import MediaPlan, StreamVariant, ResolveError

VALIDATE_URL = "https://services.radio-canada.ca/media/validation/v2/"
LIVE_RX = re.compile(
    r"gem\.cbc\.ca/(?:live(?:-event)?|channel)/(live-event/\d+|\d+|[a-z0-9-]+)", re.I)
BAD_FN = re.compile(r'[\\/:*?"<>|]+')


def _safe(text: str) -> str:
    s = BAD_FN.sub(" ", text or "").strip()
    return re.sub(r"\s+", " ", s)[:100] or "CBC live"


def _next_data(url: str, timeout: int = 25) -> dict:
    html = _fetch_text(url, timeout=timeout)
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        raise ValueError("no __NEXT_DATA__ on %s" % url)
    return json.loads(m.group(1))


def _fetch_text(url: str, timeout: int = 25) -> str:
    """Direct first (CBC's FAST live channels stream worldwide), then the
    service's region relay if the direct route is refused."""
    try:
        return net.fetch_text(url, timeout=timeout, direct=True)
    except Exception as first:
        try:
            return net.fetch_text(url, timeout=timeout)
        except Exception as relay_err:
            raise ResolveError("CBC request failed directly (%s) and through the relay (%s)"
                               % (first, relay_err))


def _items(data: dict):
    """Yield every live item across lineups.results[].items[]."""
    lineups = (data.get("lineups") or {}).get("results") or []
    for lu in lineups:
        if not isinstance(lu, dict):
            continue
        for it in (lu.get("items") or []):
            if isinstance(it, dict) and it.get("formattedIdMedia"):
                yield it


def _match_item(data: dict, slug: str, num: str):
    for it in _items(data):
        url = str(it.get("url") or "").strip("/")
        key = str(it.get("key") or "")
        if slug and (url == slug.strip("/")
                     or url.endswith("/" + slug.strip("/")) or key == slug):
            return it
        if num and (key.partition("-")[0] == num
                    or url.rsplit("/", 1)[-1] == num
                    or str(it.get("formattedIdMedia")) == num):
            return it
    return None


def live_channels(timeout: int = 25) -> list:
    """The public live lineup: [{slug, title, id_media}] (deduped)."""
    data = _next_data("https://gem.cbc.ca/live/44", timeout=timeout)[
        "props"]["pageProps"]["data"]
    out, seen = [], set()
    for it in _items(data):
        slug = str(it.get("url") or "").replace("/channel/", "").strip("/")
        key = str(it.get("key") or "")
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "slug": slug,
            "title": str(it.get("title") or ""),
            "id_media": str(it.get("formattedIdMedia")),
        })
    return out


def _check_stream(stream: str, proxy: str, timeout: int = 15) -> None:
    """Cheap token sanity check before handing the stream to the engine.

    Akamai tokens are IP-bound: a relay that died (or was never found)
    between minting and downloading shows up here as a plain-language
    ResolveError instead of a mysterious mid-download 403."""
    why = " via the relay" if proxy else " (direct)"
    try:
        if proxy:
            raw = net._proxy_fetch_text(stream, proxy, timeout=timeout)
        else:
            raw = net.fetch_text(stream, timeout=timeout, direct=True)
    except Exception as e:
        raise ResolveError(
            "the CBC stream rejected this exit%s - the relay may have died; "
            "re-resolve or pin a working region relay (%s)"
            % (why, str(e)[:80]))
    if not raw.lstrip().startswith("#EXTM3U"):
        raise ResolveError(
            "CBC's stream URL did not return a playlist from this exit%s "
            "- token or relay problem" % why)


def _media_url(id_media: str, timeout: int = 25, proxy: str = "") -> str:
    from urllib.parse import urlencode
    q = urlencode({
        "appCode": "medianetlive", "connectionType": "hd",
        "deviceType": "ipad", "multibitrate": "true", "output": "json",
        "tech": "hls", "manifestVersion": "2", "manifestType": "desktop",
        "idMedia": id_media,
    })
    url = VALIDATE_URL + "?" + q
    if proxy:
        raw = net._proxy_fetch_text(url, proxy, timeout=timeout)
    else:
        raw = _fetch_text(url, timeout=timeout)
    data = json.loads(raw)
    code = data.get("errorCode")
    if code == 1:
        raise ResolveError("CBC says this live channel is geo-blocked "
                           "(Canada only) - set a CA region relay for it.")
    if code not in (0, None):
        raise ResolveError("CBC's media API said: %s (%s)"
                           % (data.get("message") or "error", code))
    return data.get("url") or ""


def cbc_live(url: str, log=None):
    m = LIVE_RX.search(url or "")
    if not m:
        return None  # VOD pages stay with yt-dlp's gem extractors
    tok = (m.group(1) or "").lower()
    slug = "" if tok.isdigit() else tok
    num = tok if tok.isdigit() else ""
    try:
        # the live section page is server-rendered with every channel's
        # formattedIdMedia (channel pages fetch theirs client-side)
        data = _next_data("https://gem.cbc.ca/live/44")["props"]["pageProps"]["data"]
        item = _match_item(data, slug, num)
    except ResolveError:
        raise
    except Exception as e:
        raise ResolveError("couldn't read CBC Gem's live lineup: %s" % e)
    if not item:
        raise ResolveError(
            "no live channel matching %s in CBC Gem's lineup "
            "(see https://gem.cbc.ca/live for what's live)" % url.rsplit("/", 1)[-1])
    id_media = str(item.get("formattedIdMedia"))
    title = str(item.get("title") or "")
    # The stream CDNs are IP-gated (both CBC's cbcrclinear* and the Amagi
    # ones 403 their segments for non-CA exits), and Akamai tokens are bound
    # to the IP that asked for them - so when a relay exists, ask for the
    # token through the same relay the download will use. With no relay
    # (inside Canada) everything goes direct.
    try:
        from .. import relay as relay_mod
        rurl = relay_mod.proxy_for_service("cbcgem")
    except Exception:
        rurl = None
    try:
        stream = _media_url(id_media, proxy=rurl or "")
    except ResolveError:
        raise
    except Exception as e:
        hint = (" - the region relay may be dead; re-resolve or pin a "
                "working CA relay" if rurl else "")
        raise ResolveError("CBC's media API failed for %s%s: %s"
                           % (id_media, hint, str(e)[:80]))
    if not stream:
        raise ResolveError("CBC's media API returned no stream for %s" % id_media)
    _check_stream(stream, proxy=rurl or "")
    name = title or ("CBC Gem live %s" % (slug or num))
    if log:
        log.info("CBC Gem live channel: %s" % name)
    return MediaPlan(
        service="cbcgem", service_name="CBC Gem", title="%s (live)" % name,
        page_url=url, streams=[StreamVariant(url=stream, kind="hls",
                                             source="cbc gem live")],
        engine="auto", notes="free CBC Gem live channel",
        extra={"download_name": _safe(name) + " [CBC live].mp4",
               "proxy": rurl or ""},
    )
