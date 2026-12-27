"""Preview-layer resolvers for subscription services (public, no-account streams).

Each of these services offers one public unencrypted preview per title page:
Paramount+ (SAS preview playlist), Apple TV+ (og:video trailer playlist),
Netflix (og:video preview MP4), Plex (anon-token trailer HLS), Stan (in-page
YouTube trailer). Full titles need an account on the service.
"""
from __future__ import annotations

import html
import re

from .. import net
from ..engines import proof_manifest
from ..model import MediaPlan, StreamVariant, ResolveError

OG_TITLE_RX = re.compile(r'property="og:title" content="([^"]+)"')
OG_VIDEO_RX = re.compile(r'property="og:video(?::url|:secure_url)?" content="([^"]+)"')
_META_TAG_RX = re.compile(r"<meta\b[^>]*>", re.I)
_META_ATTR_RX = re.compile(r'([a-zA-Z0-9:_-]+)\s*=\s*("([^"]*)"|\'([^\']*)\')')


def _meta_content(text: str, keys: tuple) -> str:
    """Content of the first og: meta tag matching |keys|, regardless of
    attribute order or quote style."""
    for tag in _META_TAG_RX.findall(text or ""):
        attrs = {}
        for m in _META_ATTR_RX.finditer(tag):
            attrs[m.group(1).lower()] = m.group(3) if m.group(3) is not None else m.group(4)
        prop = (attrs.get("property") or attrs.get("name") or "").strip().lower()
        if prop in keys and attrs.get("content") is not None:
            return attrs["content"]
    return ""


def _og_title(text: str) -> str:
    return _meta_content(text, ("og:title",))


def _og_video(text: str) -> str:
    return _meta_content(text, ("og:video", "og:video:url", "og:video:secure_url"))

PPLUS_PREVIEW_RX = re.compile(
    r"https://splice\.paramountplus\.com/api/sas/show/\d+/[A-Z]{2}/[a-z-]+/previewhls")
PPLUS_TRY_SHOW_RX = re.compile(r'try\.Show\s*=\s*\{[^;{}]{0,800}?"id":\s*(\d+)')
PPLUS_MOVIE_RX = re.compile(r"paramountplus\.com/(?:[a-z]{2}/)?movies/video/([A-Za-z0-9_-]+)/?", re.I)
PPLUS_REGIONS = {"au": ("AU", "en-au"), "ca": ("CA", "en-ca")}

APPLE_SHOW_LINK_RX = re.compile(
    r"tv\.apple\.com(/[a-z]{2}/show/[a-z0-9-]+/umc\.cmc\.[a-z0-9]+)", re.I)

PLEX_TRAILER_RAW_RX = re.compile(
    r"provider://tv\.plex\.provider\.discover/library/metadata/([a-f0-9]+)/extras/([a-f0-9]+)")
PLEX_TRAILER_ENC_RX = re.compile(
    r"provider%3A%2F%2Ftv\.plex\.provider\.discover%2Flibrary%2Fmetadata%2F([a-f0-9]+)"
    r"%2Fextras%2F([a-f0-9]+)", re.I)

STAN_TRAILER_RX = re.compile(
    r'href=["\'](?:https?:)?//(?:www\.)?youtube\.com/embed/([A-Za-z0-9_-]+)'
    r'(?:\?[^"\']*)?["\'][^>]*>([^<]*[Tt]railer[^<]*)</a>', re.I)

EP_RE = re.compile(r"(.+?)\s*(?:-|–)\s*(.+?)\s*\(Season\s+(\d+),\s+Episode\s+(\d+)\)$", re.I)
PPLUS_EP_RE = re.compile(r"(.+)\s+Season\s+(\d+)\s+Episode\s+(\d+):\s*(.+)$", re.I)
BAD_FN = re.compile(r'[\\/:*?"<>|]+')


def safe_name(text: str, fallback="video") -> str:
    s = BAD_FN.sub(" ", (text or "").strip())
    s = re.sub(r"\s+", " ", s).strip(" .")
    return s[:120] or fallback


def clean_title(raw: str, stan: bool = False) -> str:
    """Service og:title -> bare title (strip service wrapping)."""
    s = html.unescape(raw or "")
    s = re.sub(r"\s+-\s+(?:Watch[^-]*?)?Paramount\+.*$", "", s)
    s = re.sub(r"\s+[\u2013-]\s+Apple[\s\u00a0]TV.*$", "", s)
    s = re.sub(r"\s*\|\s*Netflix.*$", "", s)
    s = re.sub(r"\s*\|.*$", "", s)
    # Live og:title values often lead with "Watch " (Netflix, Apple, Stan);
    # strip it for every preview service, not just Stan.
    s = re.sub(r"^(?:Watch|Stream)\s+", "", s, flags=re.I)
    if stan:
        s = re.sub(r"\s+(?:TV Show|TV Series|Online|Movie|Movies)$", "", s, flags=re.I)
    else:
        s = re.sub(r"\s+-\s+(?:TV\s+)?(?:Show|Series|Movie)$", "", s, flags=re.I)
    return s.replace("\u00a0", " ").strip()


def _read_page(url, timeout=30) -> str:
    """Read a big page tolerating dropped transfers (partial bytes kept)."""
    # net.request_bytes already returns partial bytes on IncompleteRead; anything
    # else is a real failure and propagates.
    return net.fetch_text(url, timeout=timeout)


def pplus_region(url: str):
    m = re.search(r"paramountplus\.com/([a-z]{2})/", url or "", re.I)
    return PPLUS_REGIONS.get((m.group(1).lower() if m else ""), ("US", "en-us"))


def _plan(service_id, service_name, page_url, title, media, kind, log, label="", prove=True):
    url = media
    headers = {"Referer": page_url, "Origin": "https://%s" % (net.host_of(page_url) or "")}
    if prove and kind in ("hls", "dash"):
        proof_manifest(url, headers={"Referer": page_url}, log=log)
    plan = MediaPlan(
        service=service_id, service_name=service_name,
        title=title or (service_name + " preview"), page_url=page_url,
        streams=[StreamVariant(url=url, kind=kind, quality="", headers=headers,
                               drm="", source="preview")],
        engine="auto", auth="none",
        notes=label or ("public preview only; the full title needs a %s account" % service_name),
        extra={"preview": True, "download_name": safe_name(title) + " [%s].mp4" % service_name},
    )
    return plan


def pplus_preview(url, log=None):
    try:
        text = net.fetch_text(url, timeout=30)
    except Exception as e:
        raise ResolveError("couldn't read the Paramount+ page: %s" % e)
    mm = PPLUS_MOVIE_RX.search(url)
    if mm:
        region, lang = pplus_region(url)
        media = ("https://splice.paramountplus.com/api/sas/movie/%s/%s/%s/previewhls"
                 % (mm.group(1), region, lang))
    else:
        m = PPLUS_PREVIEW_RX.search(text)
        if m:
            media = m.group(0)
        else:
            sid = PPLUS_TRY_SHOW_RX.search(text)
            if not sid:
                raise ResolveError("Paramount+ hasn't put a public preview on that page - "
                                   "its full episodes need a Paramount+ account.")
            region, lang = pplus_region(url)
            media = ("https://splice.paramountplus.com/api/sas/show/%s/%s/%s/previewhls"
                     % (sid.group(1), region, lang))
    raw_title = _og_title(text)
    title = clean_title(raw_title)
    me = PPLUS_EP_RE.match(title)
    if me:
        title = "%s S%02dE%02d - %s" % (me.group(1), int(me.group(2)), int(me.group(3)), me.group(4))
    return _plan("paramountplus", "Paramount+", url, title, media, "hls", log,
                 label="public preview only; the full title needs a Paramount+ account",
                 prove=bool(mm or not PPLUS_PREVIEW_RX.search(text)))


def apple_preview(url, log=None):
    try:
        text = net.fetch_text(url, timeout=30)
    except Exception as e:
        raise ResolveError("couldn't read the Apple TV+ page: %s" % e)
    raw_title = _og_title(text)
    media = _og_video(text)
    if not media:
        shows = APPLE_SHOW_LINK_RX.search(text)
        if not shows:
            raise ResolveError("Apple TV+ hasn't put a public preview on that page - its "
                               "full episodes and films need an Apple account.")
        show_url = "https://tv.apple.com%s" % shows.group(1)
        if log:
            log.info("episode pages keep no video - reading the show's page for its trailer")
        try:
            text = net.fetch_text(show_url, timeout=30)
        except Exception as e:
            raise ResolveError("couldn't read the Apple TV+ show page: %s" % e)
        media = _og_video(text)
        if not media:
            raise ResolveError("Apple TV+ hasn't put a public preview on that page - its "
                               "full episodes and films need an Apple account.")
        # the trailer belongs to the show page, so prefer its title too
        show_title = _og_title(text)
        if show_title:
            raw_title = show_title
    title = clean_title(raw_title)
    return _plan("appletv", "Apple TV+", url, title, html.unescape(media),
                 "hls" if ".m3u8" in media else "mp4", log,
                 label="public preview only; the full title needs an Apple account",
                 prove=False)


def netflix_preview(url, log=None):
    try:
        text = _read_page(url)
    except Exception as e:
        raise ResolveError("couldn't read the Netflix page: %s" % e)
    media = _og_video(text)
    if not media:
        raise ResolveError("Netflix hasn't put a public preview on that page - its "
                           "full titles need a Netflix account.")
    title = clean_title(_og_title(text))
    return _plan("netflix", "Netflix", url, title, html.unescape(media), "mp4", log,
                 label="public preview only; the full title needs a Netflix account")


def plex_anon_token():
    """Fresh anonymous Plex web token (POST plex.tv/api/v2/users/anonymous)."""
    headers = {
        "Accept": "application/json",
        "X-Plex-Product": "Plex Mediaverse", "X-Plex-Version": "3.0.0",
        "X-Plex-Client-Identifier": "fta-0-1", "X-Plex-Platform": "Chrome",
        "X-Plex-Device": "Windows", "Content-Type": "application/json",
    }
    _u, _s, raw = net.request_bytes("https://plex.tv/api/v2/users/anonymous",
                                    headers=headers, data=b"", method="POST", timeout=20)
    import json
    tok = (json.loads(raw.decode("utf-8", "replace")) or {}).get("authToken") or ""
    if not tok:
        raise ResolveError("Plex gave no anonymous token")
    return tok


def plex_preview(url, log=None):
    try:
        text = net.fetch_text(url, timeout=30)
    except Exception as e:
        raise ResolveError("couldn't read the Plex page: %s" % e)
    m = PLEX_TRAILER_RAW_RX.search(text) or PLEX_TRAILER_ENC_RX.search(text)
    if not m:
        raise ResolveError("Plex hasn't put a public trailer on that page - its films "
                           "and shows need a free Plex account.")
    try:
        tok = plex_anon_token()
    except Exception as e:
        raise ResolveError("couldn't get Plex's public trailer token: %s" % e)
    media = ("https://vod.provider.plex.tv/library/metadata/%s/extras/%s/parts/hls.m3u8"
             "?includeAllStreams=1&x-plex-product=Plex+Mediaverse&x-plex-token=%s"
             % (m.group(1), m.group(2), tok))
    title = clean_title(_og_title(text))
    return _plan("plex", "Plex", url, title, media, "hls", log,
                 label="public trailer only; Plex's free films and shows need a Plex account")


def stan_preview(url, log=None):
    try:
        text = net.fetch_text(url, timeout=30)
    except Exception as e:
        raise ResolveError("couldn't read the Stan page: %s" % e)
    m = STAN_TRAILER_RX.search(text)
    if not m:
        raise ResolveError("Stan hasn't put a public trailer on that page - its shows "
                           "and films need a Stan account.")
    label = html.unescape(m.group(2)).strip()
    title = clean_title(_og_title(text), stan=True)
    name = "%s - %s" % (title or "Stan", label) if label else (title or "Stan trailer")
    plan = MediaPlan(
        service="stan", service_name="Stan", title=name, page_url=url,
        streams=[StreamVariant(url="https://www.youtube.com/watch?v=%s" % m.group(1),
                               kind="embed", source="preview")],
        engine="auto", auth="none",
        notes="public trailer only; Stan's shows and films need a Stan account",
        extra={"download_name": safe_name(name) + " [Stan].mp4"},
    )
    return plan
