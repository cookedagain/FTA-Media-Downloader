"""Australia batch: ABC iView, 7plus, 9Now, 10 Play, SBS On Demand.

Single-video pages resolve to direct streams where the site exposes them
(iView: plain HLS; SBS: playback API), and show/season pages expand into an
episode list that the queue fans out. Where stock yt-dlp already reads the
page well (7plus episodes, 9Now episodes, 10 episodes), the resolver returns
None so the pipeline's yt-dlp path handles it.
"""
from __future__ import annotations

import html
import json
import re
import urllib.parse

from .. import config, net
from ..model import MediaPlan, StreamVariant, ResolveError
from .previews import _meta_content

OG_TITLE_RX = re.compile(r'property=["\']og:title["\']\s+content=["\']([^"\']+)')
IVIEW_VIDEO_RX = re.compile(r"iview\.abc\.net\.au/(?:show/[a-z0-9-]+/(?:series/\d+/)?)?video/([A-Za-z0-9]+)", re.I)
IVIEW_VIDEO_LINK_RX = re.compile(r"/video/([A-Za-z0-9]+)")
IVIEW_EP_TITLE_RX = re.compile(r'<title>([^<|]+?)(?:\s*:\s*(?:ABC iview|Watch[^<]*))?</title>', re.I)
IVIEW_HLS_RX = re.compile(r'https://iview-vod-hls\.akamaized\.net/[^\s"\'<>\\]+?/hls/(?:v3/)?(\d+)\.m3u8')
IVIEW_MPD_RX = re.compile(r'https://iview-vod\.akamaized\.net/[^\s"\'<>\\]+?/mpegdash-drm-free/(\d+)\.mpd')
IVIEW_META_RX = re.compile(
    r'"id":"([A-Za-z0-9]+)","key":"[^"]*","title":"((?:[^"\\]|\\.)*)",'
    r'"subtitle":"((?:[^"\\]|\\.)*)"')

SEVEN_SHOW_RX = re.compile(r"7plus\.com\.au/([a-z0-9][a-z0-9-]*)/?(?:\?|$)", re.I)
SEVEN_NOT_SHOWS = {"live", "shows", "movies", "sport", "news", "search", "account", "login",
                   "signin", "signup", "register", "tv-guide", "guide", "categories", "category"}

NINE_SHOW_RX = re.compile(
    r"9now\.com\.au/([a-z0-9][a-z0-9-]*)(?:/(season-\d+))?/?(?:[?#]|$)", re.I)
NINE_NOT_SHOWS = {"live", "shows", "search", "account", "login", "signin", "signup", "register",
                  "tv-guide", "guide", "categories", "category", "catch-up", "movies", "sport", "news"}
NINE_EP_RX = re.compile(
    r"9now\.com\.au/[a-z0-9-]+/season-\d+/(?:episode-\d+|clip-[a-z0-9]+)(?:[/?#]|$)", re.I)

TEN_SHOW_RX = re.compile(r"10(?:play)?\.com\.au/show/([a-z0-9][a-z0-9-]*)(?:/[a-z0-9]+)?/?$", re.I)
TEN_EP_RX = re.compile(r"10(?:play)?\.com\.au/(?:show/[a-z0-9-]+/(?:season-\d+/episodes/)?video|([a-z0-9-]+)/sh[a-z0-9]+/video)/?(tpv[a-z0-9]+)", re.I)
TEN_TEN_SHOW_RX = re.compile(r"10(?:play)?\.com\.au/([a-z0-9][a-z0-9-]*)/?(?:\?|$)", re.I)
TEN_NOT_SHOWS = {"live", "shows", "search", "account", "login", "signin", "signup", "tv-guide",
                 "guide", "categories", "category", "news", "sport", "movies", "help"}

SBS_SHOW_RX = re.compile(
    r"sbs\.com\.au/ondemand/(tv-series|movie|tv-program|news-series|tv|program)/([a-z0-9][a-z0-9-]*)(?:/season-\d+)?/?$",
    re.I)
SBS_VIDEO_RX = re.compile(r"sbs\.com\.au/(?:ondemand|news)/[^\s]*?(\d{10,14})", re.I)
SBS_LIVE_RX = re.compile(r"sbs\.com\.au/ondemand/live(?:/([a-z0-9-]+))?/?", re.I)
SBS_EPG_URL = "https://tv-epg.pr.sbsod.com/guides-v2"
SBS_LD_RX = re.compile(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', re.S)
SBS_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-AU,en;q=0.9", "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "none",
    "Upgrade-Insecure-Requests": "1",
}
SBS_UUID_RX = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
SBS_AUTH_KEY_RX = re.compile(
    r'apiKey\s*:\s*["\'](' + SBS_UUID_RX.pattern + r')["\']', re.I)
SBS_JS_RX = re.compile(
    r'["\']((?:https?://www\.sbs\.com\.au)?/ondemand/assets/[A-Za-z0-9_./-]+\.js(?:\?[^"\']*)?)["\']')
SBS_AUTH_ASSET_HINTS = ("queries-", "user-store-", "app-config-", "constant-",
                        "root-", "base-", "client-", "entry.")
SBS_PLAYBACK_BODY = {
    "deviceClass": "web",
    "drm": {"level": "L3", "type": "widevine"},
    "streamOptions": {"audio": "demuxed"},
    "streamProviders": ["GoogleDAI_DRM_HLS", "GoogleDAI_AES_HLS", "AES_HLS"],
}


def _title_of(text, fallback=""):
    og = _meta_content(text, ("og:title",))
    if og:
        return html.unescape(og).strip()
    m = re.search(r"<title[^>]*>([^<]+)</title>", text, re.I)
    if m:
        return html.unescape(m.group(1)).strip()
    return fallback


def _episodes_plan(service_id, service_name, title, page_url, episodes, log=None):
    if log:
        log.info("%s: %d episode(s) found" % (service_name, len(episodes)))
    return MediaPlan(service=service_id, service_name=service_name, title=title,
                     page_url=page_url, streams=[], engine="auto",
                     notes="%d episodes queued from this page" % len(episodes),
                     extra={"episodes": episodes, "expand": True})


# ---------- ABC iView -------------------------------------------------------

def iview(url, log=None):
    """iView video pages go to yt-dlp (it builds the signed stream addresses);
    show and series pages expand into their /video/ links."""
    if IVIEW_VIDEO_RX.search(url):
        return None
    return iview_show(url, log)


def _iview_titles(text):
    """{video_id: episode/subtitle} from iView's embedded page data."""
    plain = (text or "").replace('\\"', '"').replace("\\/", "/")
    out = {}
    for m in IVIEW_META_RX.finditer(plain):
        vid = m.group(1)
        title = html.unescape(m.group(2).replace('\\"', '"')).strip()
        subtitle = html.unescape(m.group(3).replace('\\"', '"')).strip()
        label = "%s - %s" % (title, subtitle) if title and subtitle and subtitle != title else (subtitle or title)
        if label and vid not in out:
            out[vid] = label
    return out


def iview_show(url, log=None):
    try:
        text = net.fetch_text(url, timeout=30)
    except Exception as e:
        raise ResolveError("couldn't read the iView show page: %s" % e)
    titles = _iview_titles(text)
    ids = []
    for m in IVIEW_VIDEO_LINK_RX.finditer(text.replace("\\/", "/")):
        v = m.group(1)
        if v not in ids:
            ids.append(v)
    if ids:
        eps = [{"title": titles.get(v) or v,
                "url": "https://iview.abc.net.au/video/" + v} for v in ids]
        return _episodes_plan("abc-iview", "ABC iView", _title_of(text, "ABC iView"), url, eps, log)
    # series pages list season links instead
    slug_m = re.search(r"/show/([a-z0-9-]+)", url)
    if slug_m:
        seasons = []
        for mm in re.finditer(r"/show/%s/series/(\d+)" % re.escape(slug_m.group(1)), text):
            s = "https://iview.abc.net.au/show/%s/series/%s" % (slug_m.group(1), mm.group(1))
            if s not in seasons:
                seasons.append(s)
        if seasons:
            eps = [{"title": "Series " + s.rsplit("/", 1)[-1], "url": s} for s in seasons]
            return _episodes_plan("abc-iview", "ABC iView", _title_of(text, "ABC iView"), url, eps, log)
    return None


# ---------- 7plus -----------------------------------------------------------

def _walk(obj, out):
    if isinstance(obj, dict):
        out.append(obj)
        for v in obj.values():
            if isinstance(v, (dict, list)):
                _walk(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _walk(v, out)


def _seven_show_slug(url):
    m = SEVEN_SHOW_RX.search(url)
    if not m:
        return ""
    slug = m.group(1).lower()
    return "" if slug in SEVEN_NOT_SHOWS else slug


def sevenplus(url, log=None):
    if "episode-id=" in url or "/shows/" in url or "/live" in url:
        return None  # single episode / live -> yt-dlp
    slug = _seven_show_slug(url)
    if not slug:
        return None
    try:
        raw = net.fetch_text(
            "https://component-cdn.swm.digital/content/%s?market-id=4" % slug, timeout=30)
        data = json.loads(raw)
    except Exception as e:
        raise ResolveError("couldn't read 7plus's show data: %s" % e)
    nodes = []
    _walk(data, nodes)
    eps, seen = [], set()
    for d in nodes:
        link = d.get("contentLink")
        s = link if isinstance(link, str) else json.dumps(link or "")
        m = re.search(r"episode-id=([A-Za-z0-9][A-Za-z0-9-]*)", s or "")
        if m and m.group(1) not in seen:
            seen.add(m.group(1))
            title = d.get("title") or (d.get("cardData") or {}).get("title") or m.group(1)
            eps.append({"title": str(title).strip(),
                        "url": "https://7plus.com.au/%s?episode-id=%s" % (slug, m.group(1))})
    if not eps:
        raise ResolveError("7plus listed no episodes for that show")
    return _episodes_plan("7plus", "7plus", slug.replace("-", " ").title(), url, eps, log)


# ---------- 9Now ------------------------------------------------------------

def _nine_page(url):
    """(show slug, optional season slug) for a 9Now show or season page."""
    m = NINE_SHOW_RX.search(url)
    if not m:
        return "", ""
    slug = m.group(1).lower()
    if slug in NINE_NOT_SHOWS:
        return "", ""
    return slug, (m.group(2) or "").lower()


def _nine_slug(url):
    return _nine_page(url)[0]


def _nine_card_title(node):
    """Best human title on a 9Now card (primaryTitle is the episode/clip name)."""
    if not isinstance(node, dict):
        return ""
    for key in ("primaryTitle", "secondaryTitle"):
        obj = node.get(key)
        if not isinstance(obj, dict):
            continue
        for md in obj.get("metadata") or []:
            if isinstance(md, dict) and str(md.get("text") or "").strip():
                return str(md["text"]).strip()
    for key in ("contentTitle", "title", "name", "heading"):
        val = node.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _nine_watch_titles(node, slug, season, out, inherited=""):
    """Map show/season/item paths to the card titles around their watch actions."""
    if isinstance(node, list):
        for item in node:
            _nine_watch_titles(item, slug, season, out, inherited)
        return
    if not isinstance(node, dict):
        return
    title = _nine_card_title(node) or inherited
    loc = node.get("location")
    if isinstance(loc, dict) and loc.get("locationType") in (
            "LONGFORM_WATCH", "SHORTFORM_WATCH"):
        series = str(loc.get("tvSeriesSlug") or "").lower()
        ss = str(loc.get("seasonSlug") or "").lower()
        tail = str(loc.get("slug") or "")
        if (series == slug and (not season or ss == season)
                and re.match(r"(?:episode-\d+|clip-[a-z0-9]+)$", tail, re.I)):
            path = "%s/%s/%s" % (series, ss, tail)
            if title:
                out[path.lower()] = title
    for child in node.values():
        _nine_watch_titles(child, slug, season, out, title)


def ninenow(url, log=None):
    if NINE_EP_RX.search(url):
        return None  # single episode/clip -> yt-dlp (Brightcove)
    slug, season = _nine_page(url)
    if not slug:
        return None
    query = {"region": "nsw", "tvSeries": slug}
    if season:
        query["season"] = season
    try:
        data = net.fetch_text(
            "https://api.9now.com.au/web/tv-series?" + urllib.parse.urlencode(query),
            timeout=30)
    except Exception as e:
        raise ResolveError("couldn't read 9Now's show data: %s" % e)
    titles = {}
    try:
        payload = json.loads(data)
    except ValueError:
        payload = None
    if payload is not None:
        _nine_watch_titles(payload, slug, season, titles)
    eps, seen = [], set()
    # Keep the raw-link pass too: older API responses only expose destinationUri
    # strings, and it preserves the ordering used by the episode picker.
    for m in re.finditer(
            r"(%s/season-\d+/(?:episode-\d+|clip-[a-z0-9]+))" % re.escape(slug),
            data, re.I):
        path = m.group(1)
        low = path.lower()
        if season and not low.startswith(slug + "/" + season + "/"):
            continue
        if low in seen:
            continue
        seen.add(low)
        tail = path.rsplit("/", 1)[-1]
        if tail.lower().startswith("episode-"):
            fallback = "%s %s" % (slug.replace("-", " ").title(),
                                  tail.replace("-", " ").title())
        else:
            fallback = "%s Clip" % slug.replace("-", " ").title()
        eps.append({"title": titles.get(low) or fallback,
                    "url": "https://www.9now.com.au/" + path})
    # Some responses carry only structured location actions, without a
    # destinationUri string for the raw pass above.
    for low, title in titles.items():
        if low in seen:
            continue
        seen.add(low)
        eps.append({"title": title, "url": "https://www.9now.com.au/" + low})
    if not eps:
        raise ResolveError("9Now listed no episodes or clips for that show")
    return _episodes_plan("9now", "9Now", slug.replace("-", " ").title(), url, eps, log)


# ---------- 10 Play ---------------------------------------------------------

def _ten_slug(url):
    m = TEN_SHOW_RX.search(url)
    if m:
        slug = m.group(1).lower()
        return "" if slug in TEN_NOT_SHOWS else slug
    m = TEN_TEN_SHOW_RX.search(url)
    if m:
        slug = m.group(1).lower()
        return "" if slug in TEN_NOT_SHOWS else slug
    return ""


def _tenplay_video(url, log=None):
    """Single 10 Play episode using the imported 10.com.au browser session.

    10 Play stores JWTs in localStorage, not cookies, so stock yt-dlp cannot
    use FTA's cookie import for member-gated titles. With no saved session we
    return None and retain the old yt-dlp path (including public videos).
    """
    from .. import tenplay_auth
    m = TEN_EP_RX.search(url)
    if not m or not tenplay_auth.session_exists():
        return None
    vid = m.group(2)
    auth_header = tenplay_auth.xnetwork_ten_auth()
    try:
        meta = net.fetch_json(
            "https://10.com.au/api/v1/videos/" + vid,
            headers={"X-Network-Ten-Auth": auth_header}, timeout=30)
    except Exception as ex:
        raise ResolveError("couldn't read 10 Play's episode data: %s" % ex)
    playback = str(meta.get("playbackApiEndpoint")
                   or ("https://10.com.au/api/v1/videos/playback/" + vid))
    token = tenplay_auth.access_token()
    if not token:
        raise ResolveError("your 10 Play session expired - sign in to 10.com.au "
                           "in Firefox and import the session again")

    def fetch_playback(bearer):
        headers = {"X-Network-Ten-Auth": auth_header,
                   "TP-AcceptFeature": "v1/fw;v1/drm",
                   "Authorization": "Bearer " + bearer,
                   "Referer": url}
        return net.request_bytes(playback.rstrip("/") + "/", headers=headers,
                                 timeout=30, allow_free=False, with_headers=True)

    try:
        _final, _status, raw, headers = fetch_playback(token)
    except Exception as ex:
        status = getattr(ex, "status", None)
        if status not in (401, 403):
            raise ResolveError("10 Play playback didn't answer: %s" % ex)
        token = tenplay_auth.access_token(force_refresh=True)
        if not token:
            raise ResolveError("your 10 Play session expired - sign in to "
                               "10.com.au in Firefox and import it again")
        try:
            _final, _status, raw, headers = fetch_playback(token)
        except Exception as ex2:
            raise ResolveError("10 Play rejected the saved session - sign in "
                               "again and re-import it (%s)" % ex2)
    try:
        video_data = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        raise ResolveError("10 Play playback returned an unreadable reply")
    dai = video_data.get("dai") or {}
    source_id = str(dai.get("contentSourceId") or "")
    video_id = str(dai.get("videoId") or "")
    dai_auth = ""
    for key, value in (headers or {}).items():
        if str(key).lower() == "x-dai-auth":
            dai_auth = str(value or "")
            break
    if not (source_id and video_id and dai_auth):
        raise ResolveError("10 Play playback returned no stream token")
    dai_url = ("https://pubads.g.doubleclick.net/ondemand/hls/content/%s/vid/%s/streams"
               % (source_id, video_id))
    try:
        dai_data = net.fetch_json(
            dai_url, data=urllib.parse.urlencode({"auth-token": dai_auth}),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=30, allow_free=False)
    except Exception as ex:
        raise ResolveError("10 Play's stream service didn't answer: %s" % ex)
    manifest = str(dai_data.get("stream_manifest") or "")
    if not manifest:
        raise ResolveError("10 Play listed no playable streams for this episode")
    title = str(meta.get("subtitle") or meta.get("title")
                or meta.get("vodTitle") or vid).strip()
    return MediaPlan(
        service="10play", service_name="10 Play", title=title, page_url=url,
        streams=[StreamVariant(url=manifest, kind="hls", quality="best",
                               headers={"Referer": url}, source="10 Play playback",
                               note="10 Play DAI HLS")],
        engine="auto", auth="session",
        extra={"download_name": _safe(title, vid) + " [10 Play].mp4"})


def tenplay(url, log=None):
    if TEN_EP_RX.search(url):
        return _tenplay_video(url, log=log)
    slug = _ten_slug(url)
    if not slug:
        return None
    try:
        text = net.fetch_text(url, timeout=30)
    except Exception as e:
        raise ResolveError("couldn't read the 10 Play page: %s" % e)
    # The same episode is often linked twice: once by the hero's "Watch
    # Latest" button and once by its episode card. Key by the tpv video ID,
    # prefer the episode-card URL and use its aria-label/body as the title.
    links, order = {}, []
    for m in re.finditer(
            r'<a\b([^>]*?)href=["\']([^"\']*?/video/(tpv[a-z0-9]+))["\']'
            r'([^>]*)>(.*?)</a>', text, re.S | re.I):
        attrs, href, vid, tail_attrs, body = m.groups()
        u = urllib.parse.urljoin(url, href)
        label = re.search(r'aria-label=["\']([^"\']+)["\']', attrs + tail_attrs, re.I)
        title = html.unescape(label.group(1)).strip() if label else ""
        title = re.sub(r"^Play\s+", "", title, flags=re.I).strip()
        if not title:
            title = html.unescape(re.sub(r"<[^>]+>", " ", body))
            title = re.sub(r"\s+", " ", title).strip()
        if title.lower() in ("watch latest", "watch now", "play", "play now"):
            title = ""
        entry = {"title": title or vid, "url": u}
        if vid not in links:
            links[vid] = entry
            order.append(vid)
        else:
            old = links[vid]
            if "/show/" in u and "/show/" not in old["url"]:
                old["url"] = u
            if title and old["title"] in (vid, "Watch Latest"):
                old["title"] = title
    if not links:
        tpv = []
        for m in re.finditer(r'tpv\d{6}[a-z]{5}', text):
            if m.group(0) not in tpv:
                tpv.append(m.group(0))
        for t in tpv:
            links[t] = {"title": t,
                        "url": "https://10.com.au/%s/video/%s" % (slug, t)}
            order.append(t)
    if not links:
        raise ResolveError("10 Play listed no episodes for that show")
    eps = [links[vid] for vid in order]
    return _episodes_plan("10play", "10 Play", slug.replace("-", " ").title(), url, eps, log)


# ---------- SBS On Demand ---------------------------------------------------

_EPG_CACHE = {"at": 0.0, "data": []}
_EPG_TTL = 900.0
_AUTH_KEY_CACHE = {"at": 0.0, "key": ""}


def _sbs_cookie(name):
    """Value of a cookie from config/cookies/sbs-ondemand.txt (or legacy sbs.txt)."""
    cookies = config.config_dir() / "cookies"
    for path in (cookies / "sbs-ondemand.txt", cookies / "sbs.txt"):
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#"):
                if line.startswith("#HttpOnly_"):
                    line = line[len("#HttpOnly_"):].strip()
                else:
                    continue
            parts = line.split("\t")
            if len(parts) >= 7 and parts[5] == name:
                return parts[6]
    return ""


def _sbs_auth_key(page_text=""):
    """The public auth API key SBS's own On Demand page scripts send."""
    import time as _time
    if _AUTH_KEY_CACHE["key"] and (_time.time() - _AUTH_KEY_CACHE["at"]) < 3600.0:
        return _AUTH_KEY_CACHE["key"]
    page_text = page_text or ""
    m = SBS_AUTH_KEY_RX.search(page_text)
    if m:
        _AUTH_KEY_CACHE.update({"at": _time.time(), "key": m.group(1)})
        return m.group(1)
    urls = []
    for m in SBS_JS_RX.finditer(page_text):
        u = m.group(1)
        if u.startswith("//"):
            u = "https:" + u
        elif u.startswith("/"):
            u = "https://www.sbs.com.au" + u
        if u not in urls:
            urls.append(u)

    def rank(u):
        base = u.rsplit("/", 1)[-1].lower()
        for i, hint in enumerate(SBS_AUTH_ASSET_HINTS):
            if base.startswith(hint):
                return i
        return len(SBS_AUTH_ASSET_HINTS)

    urls.sort(key=rank)
    for u in urls[:5]:
        if rank(u) >= len(SBS_AUTH_ASSET_HINTS):
            break
        try:
            script = net.fetch_text(u, timeout=15)
        except Exception:
            continue
        m = SBS_AUTH_KEY_RX.search(script or "")
        if m:
            import time as _time
            _AUTH_KEY_CACHE.update({"at": _time.time(), "key": m.group(1)})
            return m.group(1)
    return ""


def _sbs_store_refresh_token(value: str, set_cookie: str = "") -> None:
    """Persist a rotated SBS refresh cookie so the next refresh still works.

    SBS issues a fresh auth.refresh-token on every refresh and invalidates the
    old one; keeping only the original imported cookie breaks downloads (and
    any probe) after the first token exchange.
    """
    value = str(value or "").strip()
    if not value:
        return
    expires = "0"
    m = re.search(r"Expires=([^;]+)", set_cookie or "", re.I)
    if m:
        try:
            from email.utils import parsedate_to_datetime
            expires = str(int(parsedate_to_datetime(m.group(1)).timestamp()))
        except Exception:
            expires = "0"
    cookies = config.config_dir() / "cookies"
    cookies.mkdir(parents=True, exist_ok=True)
    path = cookies / "sbs-ondemand.txt"
    if not path.is_file() and (cookies / "sbs.txt").is_file():
        path = cookies / "sbs.txt"
    lines = []
    if path.is_file():
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
    line = ".sbs.com.au\tTRUE\t/\tTRUE\t%s\tauth.refresh-token\t%s" % (expires, value)
    kept, replaced = [], False
    for old in lines:
        chk = old[10:].strip() if old.startswith("#HttpOnly_") else old.strip()
        parts = chk.split("\t")
        if len(parts) >= 7 and parts[5] == "auth.refresh-token":
            if not replaced:
                kept.append(line)
                replaced = True
            continue
        kept.append(old)
    if not replaced:
        if not kept:
            kept = ["# Netscape HTTP Cookie File"]
        kept.append(line)
    config.atomic_write_text(path, "\n".join(kept) + "\n")


def _sbs_access_token(page_text=""):
    """Exchange the saved SBS refresh cookie for an access token, persisting
    the rotated refresh cookie SBS sends back."""
    refresh = _sbs_cookie("auth.refresh-token")
    if not refresh:
        return ""
    headers = {"Content-Type": "application/json",
               "Origin": "https://www.sbs.com.au",
               "Referer": "https://www.sbs.com.au/",
               "Cookie": "auth.refresh-token=" + refresh}
    key = _sbs_auth_key(page_text)
    if key:
        headers["x-api-key"] = key
    try:
        _final, _status, raw, resp_headers = net.request_bytes(
            "https://auth.sbs.com.au/refresh",
            data=json.dumps({"deviceName": "Chrome - Linux"}),
            headers=headers, timeout=20, allow_free=False, with_headers=True)
        set_cookie = " | ".join(str(v) for k, v in (resp_headers or {}).items()
                                if str(k).lower() == "set-cookie")
        m = re.search(r"auth\.refresh-token=([^;\s,]+)", set_cookie)
        if m and m.group(1) != refresh:
            _sbs_store_refresh_token(m.group(1), set_cookie)
        return (json.loads(raw.decode("utf-8", "replace")) or {}).get("accessToken") or ""
    except Exception:
        return ""


def sbs_playback(video_id, log=None, page_text=""):
    """SBS stream list from the playback API (with the user's own SBS session)."""
    token = _sbs_access_token(page_text)
    headers = {"Content-Type": "application/json", "Accept": "application/json",
               "Origin": "https://www.sbs.com.au",
               "Referer": "https://www.sbs.com.au/ondemand/video/%s" % video_id}
    if token:
        headers["Authorization"] = "Bearer " + token
    url = "https://playback.pr.sbsod.com/stream/%s" % video_id
    page_url = "https://www.sbs.com.au/ondemand/video/%s" % video_id
    try:
        _s, _f, raw = net.request_bytes(url, data=json.dumps(SBS_PLAYBACK_BODY),
                                        method="POST", headers=headers, timeout=30)
    except Exception as e:
        status = getattr(e, "status", None)
        if status == 401 or (status is None and "401" in str(e)):
            raise ResolveError(
                "SBS On Demand needs a signed-in SBS session for this stream - "
                "import cookies with Tools > Import cookies (or `fta cookies "
                "from-browser sbs-ondemand`), saving the session at "
                "config/cookies/sbs-ondemand.txt (legacy sbs.txt also works)")
        raise ResolveError("SBS playback didn't answer: %s" % e)
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        raise ResolveError("SBS playback returned an unreadable reply")
    out = []
    for sp in data.get("streamProviders") or []:
        u = (sp or {}).get("url") or ""
        if not u:
            continue
        kind = "hls" if ".m3u8" in u else ("dash" if ".mpd" in u else "mp4")
        out.append(StreamVariant(url=u, kind=kind, headers={"Referer": page_url},
                                 source="sbs playback", note=str((sp or {}).get("type") or "")))
    return out


def sbs_live_channels(timeout: int = 25) -> list:
    """SBS On Demand's public live guide (tv-epg.pr.sbsod.com/guides-v2)."""
    import time as _time
    now = _time.time()
    if _EPG_CACHE["data"] and (now - _EPG_CACHE["at"]) < _EPG_TTL:
        return [dict(c) for c in _EPG_CACHE["data"]]
    data = json.loads(net.fetch_text(SBS_EPG_URL, timeout=timeout))
    out, seen = [], set()
    for item in (data.get("items") or []):
        if not isinstance(item, dict):
            continue
        ch = item.get("channel") or {}
        mpx = str(ch.get("mpxMediaID") or "").strip()
        if not mpx or mpx in seen:
            continue
        seen.add(mpx)
        code = str(ch.get("v3ChannelCode") or ch.get("ibmsChannelCode") or mpx)
        slug = re.sub(r"[^a-z0-9]+", "-", code.lower()).strip("-") or mpx
        title = str(ch.get("title") or code)
        out.append({
            "id": str(ch.get("id") or ""),
            "mpx_id": mpx,
            "code": code,
            "slug": slug,
            "title": title,
            "url": "https://www.sbs.com.au/ondemand/live/" + slug,
        })
    _EPG_CACHE["at"] = now
    _EPG_CACHE["data"] = [dict(c) for c in out]
    return out


def sbs_live(url: str, log=None):
    """SBS On Demand live channels: EPG -> playback API with the user's SBS session."""
    m = SBS_LIVE_RX.search(url or "")
    if not m:
        return None
    try:
        channels = sbs_live_channels()
    except Exception as ex:
        raise ResolveError("couldn't read SBS On Demand's live guide: %s" % ex)
    slug = (m.group(1) or "").lower()
    if not slug:
        eps = [{"title": c["title"], "url": c["url"]} for c in channels]
        if not eps:
            raise ResolveError("SBS On Demand's live guide listed no channels")
        return MediaPlan(service="sbs-ondemand", service_name="SBS On Demand",
                         title="SBS On Demand live channels", page_url=url, streams=[],
                         notes="%d live channel(s)" % len(eps),
                         extra={"episodes": eps, "expand": True})
    pick = None
    for c in channels:
        if slug in (c["slug"].lower(), c["code"].lower(), c["mpx_id"].lower()):
            pick = c
            break
    if not pick:
        raise ResolveError("SBS On Demand's live guide has no channel matching %r" % slug)
    page_text = ""
    try:
        page_text = net.fetch_text("https://www.sbs.com.au/ondemand/live",
                                   headers=SBS_HEADERS, timeout=30)
    except Exception:
        pass
    streams = sbs_playback(pick["mpx_id"], log, page_text=page_text)
    if not streams:
        raise ResolveError("SBS playback listed no streams for live channel %s" % pick["title"])
    if log:
        log.info("SBS On Demand live channel: %s" % pick["title"])
    return MediaPlan(
        service="sbs-ondemand", service_name="SBS On Demand",
        title="%s (live)" % pick["title"], page_url=url, streams=streams,
        engine="auto", notes="SBS On Demand live channel (your SBS session)",
        extra={"download_name": _safe(pick["title"], "SBS live") + " [SBS live].mp4"})


def sbs(url, log=None):
    """SBS On Demand: video page -> playback streams; show/season page -> episodes
    from the page's own ld+json season tree; live page -> EPG channels."""
    if SBS_LIVE_RX.search(url or ""):
        return sbs_live(url, log=log)
    m = SBS_VIDEO_RX.search(url)
    is_show = SBS_SHOW_RX.search(url)
    if m and not is_show:
        vid = m.group(1)
        try:
            text = net.fetch_text(url, headers=SBS_HEADERS, timeout=30)
        except Exception as e:
            raise ResolveError("couldn't read the SBS page: %s" % e)
        title = _title_of(text, "")
        title = re.sub(r"\s*\|\s*Stream free on SBS On Demand\s*$", "", title, flags=re.I)
        title = re.sub(r"^Watch\s+", "", title).strip()
        streams = sbs_playback(vid, log, page_text=text)
        if not streams:
            raise ResolveError("SBS playback listed no streams for this video")
        return MediaPlan(service="sbs-ondemand", service_name="SBS On Demand",
                         title=title or ("SBS video " + vid), page_url=url,
                         streams=streams, engine="auto",
                         extra={"download_name": _safe(title or vid, "SBS") + " [SBS].mp4"})
    if is_show:
        try:
            text = net.fetch_text(url, headers=SBS_HEADERS, timeout=30)
        except Exception as e:
            raise ResolveError("couldn't read the SBS show page: %s" % e)
        eps, seen = [], set()
        for block in SBS_LD_RX.findall(text):
            try:
                j = json.loads(block)
            except ValueError:
                continue
            stack = [j]
            objects = []
            while stack:
                cur = stack.pop()
                if isinstance(cur, list):
                    stack.extend(cur)
                elif isinstance(cur, dict):
                    objects.append(cur)
                    stack.extend(v for v in cur.values()
                                 if isinstance(v, (dict, list)))
            for obj in objects:
                me = obj.get("mainEntity") or {}
                if isinstance(me, list):
                    branches = me
                elif isinstance(me, dict):
                    seasons = me.get("containsSeason")
                    if isinstance(seasons, dict):
                        branches = [seasons]
                    elif isinstance(seasons, list) and seasons:
                        branches = seasons
                    else:
                        branches = [me]
                else:
                    branches = [obj]
                for season in branches:
                    if not isinstance(season, dict):
                        continue
                    episode_list = season.get("episode") or []
                    if isinstance(episode_list, dict):
                        episode_list = [episode_list]
                    for ep in episode_list:
                        if not isinstance(ep, dict):
                            continue
                        u = ep.get("url") or ep.get("@id") or ""
                        if u and u not in seen:
                            seen.add(u)
                            eps.append({"title": str(ep.get("name") or u.rsplit("/", 1)[-1]).strip(),
                                        "url": u})
        if not eps:
            # season page: episode links in the markup
            for mm in re.finditer(r'(/ondemand/[a-z-]+/[^"\']+/\d{10,14})', text):
                p = mm.group(1)
                if p not in seen:
                    seen.add(p)
                    eps.append({"title": p.rsplit("/", 1)[-1],
                                "url": "https://www.sbs.com.au" + p})
        if not eps:
            raise ResolveError("SBS listed no episodes on that page")
        stitle = _title_of(text, "SBS On Demand")
        stitle = re.sub(r"\s*\|\s*Stream free on SBS On Demand\s*$", "", stitle, flags=re.I)
        stitle = re.sub(r"^Watch\s+", "", stitle).strip()
        return _episodes_plan("sbs-ondemand", "SBS On Demand", stitle, url, eps, log)
    return None


def _safe(text, fallback):
    s = re.sub(r'[\\/:*?"<>|]+', " ", text or "").strip()
    return s[:120] or fallback
