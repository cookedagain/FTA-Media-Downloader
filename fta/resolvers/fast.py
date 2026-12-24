"""Xumo Play: free live channels via the public valencia APIs - no session.

Three public calls take a channel id to a playable stream, worldwide (the
live-content CDN is open, no relay needed from anywhere we tested):

1. lineup      v2/proxy/channels/list/10006.json -> 465 channels
2. on-now      v2/channels/channel/<id>/onnow.json -> the current asset guid
3. asset       v2/assets/asset/<guid>.json?f=providers&... -> providers[].sources[].uri
               (a direct live-content.xumo.com/<net>/content/<guid>/<ver>/master.m3u8)

The broadcast.json endpoint the old flow used 400s without an app session;
the web app's own query-string (BROADCAST_QS field selectors) is what makes
the asset call answer. Verified live (2026-12-22): the full chain plus a
real 10 s recording of the Unsolved Mysteries channel, direct from AU.
"""
from __future__ import annotations

import json
import re

from .. import net
from ..model import MediaPlan, StreamVariant, ResolveError

XUMO_LIST = "https://valencia-app-mds.xumo.com/v2/proxy/channels/list/10006.json"
XUMO_ONNOW = ("https://valencia-app-mds.xumo.com/v2/channels/"
              "channel/{cid}/onnow.json")
XUMO_ASSET = ("https://valencia-app-mds.xumo.com/v2/assets/asset/{guid}.json"
              "?f=providers&f=cuePoints&f=connectorId&f=genres&f=title"
              "&f=episodeTitle&f=runtime&f=ratings&f=keywords&f=season&f=episode")
# Fallback field-sets from the web app bundle (VIDEO_QS, then bare) for assets
# whose primary call returns no providers (e.g. EP* episodic assets).
XUMO_ASSET_QS = [
    "?f=providers&f=cuePoints&f=connectorId&f=genres&f=title"
    "&f=episodeTitle&f=runtime&f=ratings&f=keywords&f=season&f=episode",
    "?f=connectorId&f=title&f=providers&f=descriptions&f=runtime"
    "&f=originalReleaseYear&f=cuePoints&f=ratings&f=hasCaptions"
    "&f=availableSince&f=genres&f=season&f=episode",
    "",
]
_LINEUP_CACHE = {"at": 0.0, "data": []}
_LINEUP_TTL = 600.0
LIVE_RX = re.compile(r"xumo\.(?:com|tv)/(?:live|watch|channel)/(\d+)", re.I)
BAD_FN = re.compile(r'[\\/:*?"<>|]+')
# format is {"channel": {"item": [ {guid: {value: id}, title: ...}, ... ]}}


def _safe(text: str) -> str:
    s = BAD_FN.sub(" ", text or "").strip()
    return re.sub(r"\s+", " ", s)[:100] or "channel"


def live_channels(timeout: int = 25) -> list:
    """The public live lineup: [{id, title, number, genre, is_live}]."""
    import time as _time
    now = _time.time()
    if _LINEUP_CACHE["data"] and (now - _LINEUP_CACHE["at"]) < _LINEUP_TTL:
        return [dict(r) for r in _LINEUP_CACHE["data"]]
    raw = net.fetch_text(XUMO_LIST, timeout=timeout)
    data = json.loads(raw)
    items = (((data.get("channel") or {}).get("item")) or [])
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        cid = str(((it.get("guid") or {}).get("value")) or "")
        if not cid:
            continue
        out.append({
            "id": cid,
            "title": str(it.get("title") or ""),
            "number": it.get("number"),
            "genre": ", ".join(g.get("value", "") for g in (it.get("genre") or [])
                               if isinstance(g, dict)),
            "is_live": str((it.get("properties") or {}).get("is_live")) == "true",
        })
    _LINEUP_CACHE["at"] = now
    _LINEUP_CACHE["data"] = [dict(r) for r in out]
    return out


def _best_stream(detail: dict) -> str:
    """Best source URI across the asset's providers (master.m3u8 preferred,
    biggest resolution wins)."""
    best, best_w = "", -1
    for prov in detail.get("providers") or []:
        if not isinstance(prov, dict):
            continue
        for src in prov.get("sources") or []:
            if not isinstance(src, dict):
                continue
            u = str(src.get("uri") or "")
            if not u:
                continue
            w = src.get("width") or 0
            try:
                w = int(w)
            except (TypeError, ValueError):
                w = 0
            master = "master.m3u8" in u.lower()
            # masters first, then resolution, then anything
            score = (2 if master else 1, w)
            if best == "" or score > (2 if "master.m3u8" in best.lower() else 1,
                                      best_w):
                best, best_w = u, w
    return best


def xumo(url: str, log=None):
    m = LIVE_RX.search(url or "")
    if not m:
        return None  # VOD pages go through yt-dlp/generic
    cid = m.group(1)
    try:
        title = ""
        for ch in live_channels():
            if ch["id"] == cid:
                title = ch["title"]
                break
    except Exception as e:
        raise ResolveError("couldn't read Xumo's channel list: %s" % e)
    try:
        onnow = json.loads(net.fetch_text(XUMO_ONNOW.format(cid=cid), timeout=25))
        guid = str(onnow.get("id") or "")
        if not guid:
            raise ResolveError("no on-now asset")
        detail, stream = {}, ""
        for qs in XUMO_ASSET_QS:
            try:
                detail = json.loads(net.fetch_text(
                    "https://valencia-app-mds.xumo.com/v2/assets/asset/%s.json%s"
                    % (guid, qs), timeout=25))
            except Exception:
                continue
            stream = _best_stream(detail or {})
            if stream:
                break
    except ResolveError:
        raise
    except Exception as e:
        raise ResolveError(
            "couldn't read Xumo's on-now info for channel %s (%s). "
            "Set a region relay for it (Tools > Region relays, or "
            "`fta relay route xumo US`) if the channel is region-gated."
            % (cid, e))
    if not stream:
        if guid.startswith("EP"):
            raise ResolveError(
                "Xumo's current program on channel %s has no live stream metadata "
                "(some channels, e.g. ABC News Live, expose no playable asset via "
                "the public API - try another channel)" % cid)
        raise ResolveError("Xumo's on-now info for channel %s has no stream URL" % cid)
    name = title or ("Xumo channel %s" % cid)
    kind = "hls" if ".m3u8" in stream.lower() else (
        "dash" if ".mpd" in stream.lower() else "mp4")
    now = detail.get("title") or ""
    if log:
        log.info("Xumo live channel: %s" % name)
    return MediaPlan(
        service="xumo", service_name="Xumo Play",
        title="%s (live)%s" % (name, (" - " + now) if now else ""),
        page_url=url, streams=[StreamVariant(url=stream, kind=kind, source="xumo live")],
        engine="auto", notes="free Xumo Play live channel (open worldwide CDN)",
        extra={"download_name": _safe(name) + " [Xumo live].mp4",
               "proxy": ""},  # live-content CDN is open - don't route via a relay
    )
