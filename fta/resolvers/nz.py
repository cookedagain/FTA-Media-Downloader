"""New Zealand batch: ThreeNow (catalog + player -> protected DASH stream with
its license address), RNZ (program pages -> podcast RSS -> audio), and the
TVNZ+ sign-in note.
"""
from __future__ import annotations

import html
import json
import re
from urllib.parse import urljoin

from .. import config, net
from ..model import MediaPlan, StreamVariant, ResolveError

THREENOW_API = "https://now-api.fullscreen.nz/v5"
THREENOW_ACCOUNT = "3812193411001"
THREENOW_POLICY_RX = re.compile(r"BCpkADawq[A-Za-z0-9_-]{20,}")
THREENOW_EP_RX = re.compile(
    r"threenow\.co\.nz/shows/([a-z0-9-]+)/(?:episode-(\d+)/)?mac_sh_(\d+)/([a-z0-9][a-z0-9_.-]*)",
    re.I)
THREENOW_SHOW_RX = re.compile(r"threenow\.co\.nz/shows/([a-z0-9-]+)(?:/mac_sh_(\d+))?", re.I)
THREENOW_OG_TITLE_RX = re.compile(r'property=["\']og:title["\']\s+content=["\']([^"\']*)')
RSS_LINK_RX = re.compile(
    r'href=["\']([^"\']+\.rss(?:\?[^"\']*)?(?:#[^"\']*)?)["\']'
    r'|https?://[^"\'\s<>]+\.rss(?:\?[^"\'\s<>]*)?', re.I)
RSS_ITEM_RX = re.compile(r"<item>(.*?)</item>", re.S | re.I)
RSS_TITLE_RX = re.compile(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", re.S | re.I)
RSS_ENCL_RX = re.compile(r'<enclosure[^>]+url=["\']([^"\']+)["\']', re.I)
RSS_MEDIA_RX = re.compile(r'<media:content[^>]+url=["\']([^"\']+)["\']', re.I)
RSS_DATE_RX = re.compile(r"<pubDate>(.*?)</pubDate>", re.S | re.I)
TVNZ_SHOW_RX = re.compile(r"tvnz\.co\.nz/(?:tvseries|player/tvepisode|show)/", re.I)


def _num(v):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return 0


# ---------- ThreeNow --------------------------------------------------------

def _threenow_catalog(show_id):
    return json.loads(net.fetch_text("%s/shows/%s" % (THREENOW_API, show_id), timeout=30))


def _threenow_policy(url):
    """The public Brightcove playback policy key advertised by ThreeNow's page."""
    text = ""
    try:
        text = net.fetch_text(url, timeout=30)
    except Exception:
        pass
    m = THREENOW_POLICY_RX.search(text or "")
    if not m:
        try:
            text = net.fetch_text("https://www.threenow.co.nz/", timeout=30)
        except Exception as e:
            raise ResolveError("couldn't read ThreeNow's player policy: %s" % e)
        m = THREENOW_POLICY_RX.search(text or "")
    if not m:
        raise ResolveError("ThreeNow's page carried no player policy key")
    return m.group(0)


def _threenow_playback(media_id, policy):
    return json.loads(net.fetch_text(
        "https://edge.api.brightcove.com/playback/v1/accounts/%s/videos/%s"
        % (THREENOW_ACCOUNT, media_id),
        headers={"BCOV-Policy": policy,
                 "Accept": "application/json;application/vnd.brightcove.v1+json"},
        timeout=30))


def _threenow_episodes(data, slug, show_id):
    out = []
    for season in data.get("seasons") or []:
        sn = _num(season.get("seasonNumber") or season.get("order"))
        for ep in season.get("episodes") or []:
            vid = str(ep.get("videoId") or "")
            if not vid:
                continue
            en = _num(ep.get("episode"))
            tail = ("/episode-%d/%s/%s" % (en, show_id, vid)) if en else \
                ("/%s/%s" % (show_id, vid))
            title = ep.get("name") or ("Episode %d" % en if en else vid)
            label = ("S%02dE%02d - %s" % (sn or 0, en or 0, title)) if (sn and en) else title
            out.append({"title": label, "url": "https://www.threenow.co.nz/shows/%s%s" % (slug, tail)})
    return out


def threenow(url, log=None):
    m = THREENOW_EP_RX.search(url)
    if not m:
        sm = THREENOW_SHOW_RX.search(url)
        if sm and sm.group(2):
            slug, show_id = sm.group(1), "mac_sh_" + sm.group(2)
            try:
                data = _threenow_catalog(show_id)
            except Exception as e:
                raise ResolveError("couldn't read ThreeNow's show data: %s" % e)
            eps = _threenow_episodes(data, slug, show_id)
            if not eps:
                raise ResolveError("ThreeNow listed no episodes for that show")
            return MediaPlan(service="threenow", service_name="ThreeNow",
                             title=data.get("name") or slug.replace("-", " ").title(),
                             page_url=url, streams=[],
                             notes="%d episodes queued from this page" % len(eps),
                             extra={"episodes": eps, "expand": True})
        return None
    slug, show_id, video_id = m.group(1), "mac_sh_" + m.group(3), m.group(4)
    try:
        data = _threenow_catalog(show_id)
    except Exception as e:
        raise ResolveError("couldn't read ThreeNow's show data: %s" % e)
    ep = season_no = None
    for season in data.get("seasons") or []:
        for cand in season.get("episodes") or []:
            if str(cand.get("videoId") or "") == video_id:
                ep = cand
                season_no = _num(season.get("seasonNumber") or season.get("order"))
                break
        if ep:
            break
    if not ep:
        raise ResolveError("ThreeNow's catalog doesn't list that episode any more - "
                           "it may have left the service")
    media_id = ep.get("externalMediaId") or ""
    if not media_id:
        raise ResolveError("ThreeNow's catalog entry for that episode holds no play data")
    try:
        policy = _threenow_policy(url)
        v = _threenow_playback(media_id, policy)
    except Exception as e:
        raise ResolveError("ThreeNow's player didn't answer for that episode (%s)" % e)
    src = lic = None
    for s in v.get("sources") or []:
        ks = s.get("key_systems") or {}
        wv = ks.get("com.widevine.alpha")
        if isinstance(wv, dict) and s.get("src") and (
                s.get("type") == "application/dash+xml" or ".mpd" in str(s.get("src"))):
            src = str(s["src"]).replace("http://", "https://", 1)
            lic = wv.get("license_url") or ""
            break
    if not src:
        raise ResolveError("ThreeNow's play data holds no playable stream for that episode")
    show = ep.get("showTitle") or data.get("name") or slug.replace("-", " ").title()
    en = _num(ep.get("episode"))
    label = ("S%02dE%02d - %s" % (season_no or 0, en or 0, ep.get("name") or "Episode")
             if (season_no and en) else (ep.get("name") or "Episode"))
    stream = StreamVariant(url=src, kind="dash", drm="widevine", pssh="",
                           headers={"Referer": "https://www.threenow.co.nz/"}, source="threenow")
    return MediaPlan(
        service="threenow", service_name="ThreeNow",
        title="%s - %s" % (show, label) if show else label, page_url=url,
        streams=[stream], engine="auto",
        notes="plays with FTA's key layer (device file in config/cdm/)",
        extra={"license_url": lic, "content_id": video_id,
               "download_name": _safe("%s - %s" % (show, label)) + " [ThreeNow].mp4"})


# ---------- RNZ -------------------------------------------------------------

def _rss_feed_url(url):
    """The RSS feed an RNZ program page advertises (or the URL itself if it's a feed)."""
    if url.lower().split("?", 1)[0].split("#", 1)[0].endswith(".rss"):
        return url
    try:
        text = net.fetch_text(url, timeout=30)
    except Exception as e:
        raise ResolveError("couldn't read the RNZ page: %s" % e)
    m = RSS_LINK_RX.search(text)
    if m:
        href = m.group(1) if m.group(1) else m.group(0)
        return urljoin(url, html.unescape(href))
    if re.search(r"rnz\.co\.nz/(?:national/)?programmes/([a-z0-9-]+)", url, re.I):
        slug = re.search(r"programmes/([a-z0-9-]+)", url, re.I).group(1)
        return "https://www.rnz.co.nz/podcasts/%s.rss" % slug
    return ""


def rnz(url, log=None):
    feed = _rss_feed_url(url)
    if not feed:
        return None
    try:
        text = net.fetch_text(feed, timeout=30)
    except Exception as e:
        raise ResolveError("couldn't read the RNZ feed: %s" % e)
    items = RSS_ITEM_RX.findall(text)
    if not items:
        raise ResolveError("that RNZ feed has no episodes")
    eps = []
    for item in items[:60]:
        t = RSS_TITLE_RX.search(item)
        title = html.unescape(t.group(1).strip()) if t else "RNZ episode"
        e = RSS_ENCL_RX.search(item) or RSS_MEDIA_RX.search(item)
        if not e:
            continue
        audio = html.unescape(e.group(1))
        if audio.startswith("//"):
            audio = "https:" + audio
        eps.append({"title": title, "url": audio})
    if not eps:
        raise ResolveError("that RNZ feed carries no audio enclosures")
    first = eps[0]
    stream = StreamVariant(url=first["url"], kind="mp4", source="rss")
    return MediaPlan(service="rnz", service_name="RNZ", title=first["title"], page_url=url,
                     streams=[stream], engine="auto",
                     notes="latest episode from the program's podcast feed",
                     extra={"episodes": eps[1:], "feed": feed,
                            "download_name": _safe(first["title"]) + " [RNZ].mp4"})


# ---------- TVNZ+ -----------------------------------------------------------

def tvnz(url, log=None):
    if TVNZ_SHOW_RX.search(url):
        cookie = config.config_dir() / "cookies" / "tvnz.txt"
        try:
            has_cookie = cookie.is_file() and cookie.stat().st_size > 0
        except OSError:
            has_cookie = False
        if has_cookie:
            # the user's signed-in session is on disk: let yt-dlp handle it
            return None
        raise ResolveError(
            "TVNZ+ full episodes need a signed-in TVNZ+ account (paste your browser cookie "
            "file at config/cookies/tvnz.txt); the public pages carry no unencrypted stream")
    return None


def _safe(text):
    s = re.sub(r'[\\/:*?"<>|]+', " ", text or "").strip()
    s = re.sub(r"\s+", " ", s)
    return s[:120] or "video"
