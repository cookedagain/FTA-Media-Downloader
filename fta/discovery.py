"""Paste-a-title discovery: search TVmaze for a show/movie title, map its
network/web channel to FTA registry services, list local library/watchlist/
subscription matches, and offer service search links.

No API keys: TVmaze's public search API and FTA's own registry/local state.
"""
from __future__ import annotations

import html
import json
import re
from urllib.parse import quote

from . import VERSION, config, registry

TVMAZE_SEARCH = "https://api.tvmaze.com/search/shows?q={q}"

# Plex-style cross-service availability. JustWatch's public GraphQL endpoint
# needs no key and returns, per country, every provider offering a title with
# a direct link. FTA maps those providers to its own service ids where known.
JUSTWATCH_URL = "https://apis.justwatch.com/graphql"
JUSTWATCH_COUNTRIES = {"AU": "AU", "NZ": "NZ", "UK": "GB", "GB": "GB",
                       "US": "US", "CA": "CA"}
JUSTWATCH_QUERY = """
query SearchTitles($country: Country!, $language: Language!, $first: Int!, $filter: TitleFilter) {
  popularTitles(country: $country, first: $first, filter: $filter) {
    edges {
      node {
        id
        objectType
        objectId
        content(country: $country, language: $language) {
          title
          originalReleaseYear
          shortDescription
          fullPath
          posterUrl
        }
        ... on MovieOrShowOrSeason {
          offers(country: $country, platform: WEB) {
            monetizationType
            presentationType
            retailPrice(language: $language)
            standardWebURL
            package { id clearName technicalName }
          }
        }
      }
    }
  }
}
"""

# JustWatch package technicalName -> FTA registry id (for marking FTA services
# and deciding which links can be sent straight to the download queue).
_JW_PROVIDER_MAP = {
    "iview": "abc-iview",
    "sevenplus": "7plus",
    "ninenow": "9now",
    "tenplay": "10play",
    "sbsondemand": "sbs-ondemand",
    "binge": "binge",
    "foxtelplay": "foxtelnow",
    "amazon": "primevideo",
    "itunes": "appletv",
    "paramountplus": "paramountplus",
    "paramountpluspremium": "paramountplus",
    "paramountplusbasicwithads": "paramountplus",
    "netflix": "netflix",
    "netflixkids": "netflix",
    "netflixbasicwithads": "netflix",
    "stan": "stan",
    "disneyplus": "disneyplus",
    "neon": "neon-nz",
    "max": "max",
    "hbomax": "max",
    "tvnz": "tvnz",
    "tvnzplus": "tvnz",
    "threenow": "threenow",
    "plutotv": "plutotv",
    "cbcgem": "cbcgem",
}
_JW_KIND = {"FREE": "free", "ADS": "free", "FAST": "free",
            "FLATRATE": "subscription", "RENT": "rent", "BUY": "buy"}
_JW_KIND_LABEL = {"free": "Free", "subscription": "Subscription",
                  "rent": "Rent", "buy": "Buy"}
_KIND_ORDER = {"free": 0, "subscription": 1, "rent": 2, "buy": 3}
# Services whose links FTA can actually resolve/queue.
_FTA_QUEUEABLE = {"abc-iview", "7plus", "9now", "10play", "sbs-ondemand",
                  "tvnz", "threenow", "plutotv", "xumo", "cbcgem",
                  "archive", "rnz"}

SEARCH_URLS = {
    "netflix": "https://www.netflix.com/search?q={q}",
    "disneyplus": "https://www.disneyplus.com/search?q={q}",
    "hulu": "https://www.hulu.com/search?q={q}",
    "max": "https://play.max.com/search?q={q}",
    "primevideo": "https://www.amazon.com/s?k={q}&i=instant-video",
    "tubi": "https://tubitv.com/search/{q}",
    "plutotv": "https://pluto.tv/en/search?q={q}",
    "bbc-iplayer": "https://www.bbc.co.uk/iplayer/search?q={q}",
    "itvx": "https://www.itv.com/search?query={q}",
    "channel4": "https://www.channel4.com/search?q={q}",
    "my5": "https://www.channel5.com/search?q={q}",
    "cbcgem": "https://gem.cbc.ca/search?q={q}",
    "cbc": "https://www.cbc.ca/search?q={q}",
    "sbs-ondemand": "https://www.sbs.com.au/ondemand/search?q={q}",
    "7plus": "https://7plus.com.au/search?q={q}",
    "9now": "https://www.9now.com.au/search?q={q}",
    "10play": "https://10play.com.au/search?q={q}",
    "tvnz": "https://www.tvnz.co.nz/search?q={q}",
    "threenow": "https://www.threenow.co.nz/search?q={q}",
    "archive": "https://archive.org/search?query={q}",
}

REGION_SEARCH = {
    "AU": ["abc-iview", "sbs-ondemand", "7plus", "9now", "10play", "netflix"],
    "NZ": ["tvnz", "threenow", "netflix"],
    "UK": ["bbc-iplayer", "itvx", "channel4", "my5", "netflix"],
    "US": ["netflix", "hulu", "max", "primevideo", "tubi", "plutotv"],
    "CA": ["cbcgem", "cbc", "netflix"],
}
GLOBAL_SEARCH = ["netflix", "disneyplus", "primevideo", "archive"]


def _cache_file():
    return config.data_dir() / "tvmaze_search_cache.json"


def _load_cache() -> dict:
    try:
        raw = json.loads(_cache_file().read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_cache(cache: dict):
    try:
        config.atomic_write_text(_cache_file(), json.dumps(cache, indent=1,
                                                           ensure_ascii=False))
    except OSError:
        pass


def _clean_html(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", str(text or "")))).strip()


def search_shows(query: str, timeout: int = 15) -> list:
    """TVmaze show search -> normalized list (cached per query)."""
    q = (query or "").strip()
    if not q:
        return []
    cache = _load_cache()
    key = q.lower()
    cached = cache.get(key)
    if isinstance(cached, list):
        return [r for r in cached if isinstance(r, dict)]
    from . import net
    try:
        raw = net.fetch_text(TVMAZE_SEARCH.format(q=quote(q)), timeout=timeout)
        rows = json.loads(raw)
    except Exception:
        return []
    out = []
    for row in (rows if isinstance(rows, list) else []):
        show = (row or {}).get("show") if isinstance(row, dict) else {}
        if not isinstance(show, dict):
            continue
        net_obj = show.get("network") or show.get("webChannel") or {}
        premiered = str(show.get("premiered") or "")
        out.append({
            "tvmaze_id": show.get("id"),
            "name": str(show.get("name") or "").strip(),
            "year": int(premiered[:4]) if premiered[:4].isdigit() else None,
            "premiered": premiered,
            "network": str((net_obj or {}).get("name") or "") if isinstance(net_obj, dict) else "",
            "genres": list(show.get("genres"))
            if isinstance(show.get("genres"), list) else [],
            "summary": _clean_html(show.get("summary") or "")[:800],
            "url": str(show.get("url") or ""),
            "image": ((show.get("image") or {}).get("medium")
                      if isinstance(show.get("image"), dict) else "") or "",
            "externals": show.get("externals") if isinstance(show.get("externals"), dict) else {},
        })
    cache[key] = out
    _save_cache(cache)
    return out


def search_url_for(service_id: str, query: str) -> str:
    pat = SEARCH_URLS.get((service_id or "").lower())
    if not pat:
        return ""
    return pat.format(q=quote((query or "").strip(), safe=""))


_SERVICE_ALIASES = {
    "7plus": {"seven", "7"},
    "9now": {"nine", "9"},
    "10play": {"ten", "10"},
    "my5": {"5", "five"},
    "itvx": {"itv"},
    "threenow": {"three"},
}


def _tokens(text: str) -> set:
    stop = {"the", "tv", "channel", "network", "plus", "play",
            "streaming", "online", "hd"}
    return {t for t in re.findall(r"[a-z]+|[0-9]+", str(text or "").lower())
            if t and t not in stop}


def match_services(show: dict, query: str = "", region: str = "") -> list:
    """Registry services whose name matches the show's network/webChannel."""
    net_name = str((show or {}).get("network") or "").strip().lower()
    if not net_name:
        return []
    toks = _tokens(net_name)
    want_region = (region or "").strip().upper()
    def _match(pool):
        found = []
        for svc in pool:
            name_l = svc.name.lower()
            id_l = svc.id.lower()
            service_toks = (_tokens(name_l) | _tokens(id_l)
                            | _SERVICE_ALIASES.get(id_l, set()))
            score = 0
            if net_name == name_l or net_name == id_l:
                score = 100
            elif toks & service_toks:
                score = 50
            if not score:
                continue
            if want_region and want_region not in [r.upper() for r in (svc.regions or [])]:
                continue
            found.append((score, svc))
        return found

    # Curated services always win; the generated yt-dlp catalogue is only a
    # fallback for networks with no curated match.
    scored = _match(registry.curated_services())
    if not scored:
        scored = _match(registry.catalogue_services())
    scored.sort(key=lambda x: (-x[0], x[1].name.lower()))
    out, seen = [], set()
    term = query or str((show or {}).get("name") or "")
    for _score, svc in scored[:8]:
        if svc.id in seen:
            continue
        seen.add(svc.id)
        out.append({
            "id": svc.id,
            "name": svc.name,
            "regions": list(svc.regions or []),
            "access": svc.access,
            "search_url": search_url_for(svc.id, term),
        })
    return out


def local_matches(query: str) -> list:
    """Matches in the user's history, watchlists and subscriptions."""
    q = (query or "").strip().lower()
    if not q:
        return []
    out, seen = [], {}

    def add(kind, title, url, service=""):
        key = (kind, url or title)
        if key in seen:
            return seen[key]
        entry = {"kind": kind, "title": title or url, "url": url or "",
                 "service": service or ""}
        seen[key] = entry
        out.append(entry)
        return entry

    from . import pipeline, watch, subscriptions
    for rec in reversed(pipeline.read_history(500)):
        hay = ("%s %s" % (rec.get("title") or "", rec.get("url") or "")).lower()
        if q in hay:
            files = rec.get("files")
            if not isinstance(files, list):
                files = []
            entry = add("library", rec.get("title") or "", rec.get("url") or "",
                        rec.get("service") or "")
            if files and "files" not in entry:
                entry["files"] = [str(f) for f in files[:3]]
            if len(out) >= 20:
                return out
    for it in watch.load():
        if q in ("%s %s" % (it.get("title") or "", it.get("url") or "")).lower():
            add("watchlist", it.get("title") or "", it.get("url") or "",
                it.get("service") or "")
    for it in subscriptions.load():
        if q in ("%s %s" % (it.get("title") or "", it.get("url") or "")).lower():
            add("subscription", it.get("title") or "", it.get("url") or "", "")
    return out[:20]


def search_links(query: str, region: str = "", matched_ids=None) -> list:
    """Curated service search links (global + requested region + matches)."""
    q = (query or "").strip()
    ids = []
    for sid in list(matched_ids or []) + GLOBAL_SEARCH + REGION_SEARCH.get(
            (region or "").strip().upper(), []):
        if sid not in ids and sid in SEARCH_URLS and registry.get(sid):
            ids.append(sid)
    out = []
    for sid in ids:
        svc = registry.get(sid)
        out.append({"id": sid, "name": svc.name if svc else sid,
                    "url": search_url_for(sid, q)})
    return out


def _justwatch_offers(node: dict) -> list:
    """Turn one JustWatch node's offers into provider entries for one title."""
    grouped = {}
    for offer in node.get("offers") or []:
        if not isinstance(offer, dict):
            continue
        pkg = offer.get("package") if isinstance(offer.get("package"), dict) else {}
        tech = str(pkg.get("technicalName") or "").strip()
        name = str(pkg.get("clearName") or tech).strip()
        if not tech and not name:
            continue
        if "youtube" in tech.lower() or "youtube" in name.lower():
            continue  # exclude YouTube by request
        sid = _JW_PROVIDER_MAP.get(tech.lower(), tech.lower())
        raw_kind = str(offer.get("monetizationType") or "").upper()
        kind = _JW_KIND.get(raw_kind, raw_kind.lower() or "other")
        url = html.unescape(str(offer.get("standardWebURL") or "").replace("\\u0026", "&")).strip()
        entry = grouped.setdefault((tech.lower(), sid), {
            "id": sid, "name": name or tech, "technical_name": tech,
            "queueable": sid in _FTA_QUEUEABLE,
            "fta": bool(registry.get(sid)), "kinds": [], "offers": [],
            "url": "", "best_kind": kind,
        })
        if kind not in entry["kinds"]:
            entry["kinds"].append(kind)
        quality = str(offer.get("presentationType") or "")
        same = next((o for o in entry["offers"]
                     if o["kind"] == kind and o["url"] == url), None)
        if same is not None:
            # Collapse SD/HD duplicates pointing at the same provider URL,
            # keeping the best quality label.
            rank = lambda q: 3 if "4K" in q.upper() else (2 if "HD" in q.upper() else 1)
            if rank(quality) > rank(same["quality"]):
                same["quality"] = quality
            continue
        entry["offers"].append({
            "kind": kind, "label": _JW_KIND_LABEL.get(kind, kind.title()),
            "quality": quality,
            "price": str(offer.get("retailPrice") or ""),
            "url": url})
        cur = _KIND_ORDER.get(entry["best_kind"], 9)
        if url and not entry["url"]:
            entry["url"] = url
        if url and _KIND_ORDER.get(kind, 9) < cur:
            entry["url"] = url
            entry["best_kind"] = kind
    out = list(grouped.values())
    for p in out:
        p["kinds"].sort(key=lambda k: _KIND_ORDER.get(k, 9))
        p["kind"] = p["kinds"][0] if p["kinds"] else ""
        p["kind_label"] = ", ".join(_JW_KIND_LABEL.get(k, k) for k in p["kinds"])
    out.sort(key=lambda p: (0 if p["queueable"] else 1,
                            _KIND_ORDER.get(p["kind"], 9),
                            0 if p["fta"] else 1, p["name"].lower()))
    return out


def search_availability(query: str, region: str = "", limit: int = 12,
                        timeout: int = 25) -> list:
    """Plex-style cross-service search: titles + every provider carrying them.

    Uses JustWatch's public GraphQL catalogue for the selected region (AU when
    blank). YouTube is excluded. Returns [] on any network/parse failure so
    the normal TVmaze/registry discovery still works offline.
    """
    q = (query or "").strip()
    if not q:
        return []
    requested = (region or "AU").strip().upper()
    country = JUSTWATCH_COUNTRIES.get(requested, "AU")
    body = {"query": JUSTWATCH_QUERY,
            "variables": {"country": country, "language": "en",
                          "first": max(1, int(limit or 12)),
                          "filter": {"searchQuery": q}}}
    try:
        from . import net
        raw = net.fetch_bytes(
            JUSTWATCH_URL, data=json.dumps(body).encode("utf-8"), method="POST",
            headers={"Content-Type": "application/json",
                     "Accept": "application/json",
                     "User-Agent": "FTA/%s" % VERSION},
            timeout=timeout)
        payload = json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        return []
    edges = (((payload.get("data") or {}).get("popularTitles") or {})
             .get("edges") or [])
    out = []
    for edge in edges if isinstance(edges, list) else []:
        node = (edge or {}).get("node") if isinstance(edge, dict) else None
        if not isinstance(node, dict):
            continue
        content = node.get("content") if isinstance(node.get("content"), dict) else {}
        title = str(content.get("title") or "").strip()
        if not title:
            continue
        providers = _justwatch_offers(node)
        poster = str(content.get("posterUrl") or "")
        if poster and "{" in poster:
            poster = "https://images.justwatch.com" + poster.replace("{profile}", "s332").replace("{format}", "jpg")
        full_path = str(content.get("fullPath") or "")
        year = content.get("originalReleaseYear")
        try:
            year = int(year) if year is not None else None
        except (TypeError, ValueError):
            year = None
        out.append({
            "title": title,
            "name": title,
            "year": year,
            "object_type": str(node.get("objectType") or "").title() or "Title",
            "summary": str(content.get("shortDescription") or ""),
            "poster": poster,
            "justwatch_url": ("https://www.justwatch.com" + full_path) if full_path else "",
            "providers": providers,
            "available_on": [p["name"] for p in providers],
            "source": "justwatch",
        })
    return out


def _availability_for_show(show: dict, availability: list) -> dict:
    name = str((show or {}).get("name") or "").strip().lower()
    if not name:
        return {}
    for row in availability or []:
        if str(row.get("title") or "").strip().lower() != name:
            continue
        sy = (show or {}).get("year")
        ry = row.get("year")
        if sy and ry and abs(int(sy) - int(ry)) > 1:
            continue
        return row
    return {}


def discover(query: str, region: str = "", fetch_shows=None, limit: int = 5,
             fetch_availability=None) -> dict:
    """Paste-a-title lookup: TVmaze matches + registry services + local hits,
    and optionally Plex-style availability across streaming services."""
    q = (query or "").strip()
    if not q:
        raise ValueError("type a show or movie title")
    shows = (fetch_shows or search_shows)(q) or []
    if not isinstance(shows, list):
        shows = []
    availability = []
    if fetch_availability is not None:
        try:
            availability = fetch_availability(q, region=region) or []
        except Exception:
            availability = []
        if not isinstance(availability, list):
            availability = []
    out_shows = []
    matched_all = []
    for show in shows[:max(1, int(limit or 5))]:
        if not isinstance(show, dict):
            continue
        services = match_services(show, query=show.get("name") or q, region=region)
        for svc in services:
            if svc["id"] not in matched_all:
                matched_all.append(svc["id"])
        entry = dict(show)
        entry["services"] = services
        hit = _availability_for_show(show, availability)
        if hit:
            entry["providers"] = hit.get("providers") or []
            entry["justwatch_url"] = hit.get("justwatch_url") or ""
        out_shows.append(entry)
    local = local_matches(q)
    links = search_links(q, region=region, matched_ids=matched_all)
    return {"query": q, "region": (region or "").strip().upper(),
            "shows": out_shows, "local": local, "search_links": links,
            "availability": availability}
