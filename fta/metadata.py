"""Library enrichment: TVmaze lookups (open API, cached) + Kodi NFO sidecars.

- tvmaze_lookup(title): single-search on the open TVmaze API (no key), cached
  in data/tvmaze_cache.json. Used to enrich archive sidecars and NFO files
  with real show metadata (id, premiered year, network, genres, summary).
- write_nfo(path, plan, meta): Kodi-compatible .nfo next to the media file -
  <movie> for films/one-offs, <episodedetails> for episodes. Jellyfin reads
  the same format.
- split_series_title(): pulls "Show Name" and optional SxxEyy markers out of
  a download title so library naming is consistent.
"""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from . import config

TVMAZE_SEARCH = "https://api.tvmaze.com/search/shows?q={q}"

_EP_RX = re.compile(
    r"(?<![A-Za-z0-9])[Ss](\d{1,2})\s*[._\- ]?[Ee](\d{1,3})(?![A-Za-z0-9])")
_YEAR_RX = re.compile(r"\((19\d{2}|20\d{2})\)\s*$")
_BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]+')
_WIN_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(("COM%d" % i) for i in range(1, 10)),
    *(("LPT%d" % i) for i in range(1, 10)),
}


def _cache_path():
    return config.data_dir() / "tvmaze_cache.json"


def _load_cache() -> dict:
    try:
        raw = json.loads(_cache_path().read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_cache(cache: dict):
    try:
        config.atomic_write_text(_cache_path(), json.dumps(cache, indent=1))
    except OSError:
        pass


def split_series_title(title: str) -> dict:
    """{"show", "season", "episode", "year", "after", "clean"} from a messy
    title. "after" is the text following an SxxEyy marker (the episode title)."""
    t = (title or "").strip()
    show, season, episode, year, after = t, None, None, None, ""
    m = _EP_RX.search(t)
    if m:
        season, episode = int(m.group(1)), int(m.group(2))
        show = t[:m.start()].strip(" ._-|,:")
        while show and show[-1] in "([":
            show = show[:-1].strip(" ._-|,:")
        after = t[m.end():].strip(" ._-|,:()[]")
    ym = _YEAR_RX.search(show)
    if ym:
        year = int(ym.group(1))
        show = show[:ym.start()].strip(" ._-|,:")
    show = re.sub(r"\s+", " ", _BAD.sub(" ", show or "")).strip(" ._-|,:()[]")
    after = re.sub(r"\s+", " ", _BAD.sub(" ", after)).strip(" ._-|,:()[]")
    return {"show": show or (title or ""), "season": season, "episode": episode,
            "year": year, "after": after, "clean": show or (title or "")}


def safe_component(text: str, fallback: str = "Untitled") -> str:
    """A safe single file/folder name component (Windows rules)."""
    s = _BAD.sub(" ", str(text or ""))
    s = re.sub(r"\s+", " ", s).strip(" .")
    if s and s.split(".", 1)[0].strip().upper() in _WIN_RESERVED:
        s = s + "_"
    s = s[:100].strip(" .")
    return s or fallback


def library_target_parts(title: str, layout: str = "flat"):
    """(subdir_parts, base_name) for a library layout. 'plex'/'jellyfin'/'kodi'
    (aliases) use Show/Season NN/Show SxxEyy - Title and Movie (Year)/Movie (Year)."""
    lay = str(layout or "flat").strip().lower()
    if lay not in ("plex", "jellyfin", "kodi", "folders", "show"):
        return [], ""
    split = split_series_title(title or "")
    show = safe_component(split.get("show") or title or "", "Untitled")
    season, episode = split.get("season"), split.get("episode")
    if season is not None and episode is not None:
        ep = safe_component(split.get("after") or "", "") if split.get("after") else ""
        base = "%s S%02dE%02d%s" % (show, int(season), int(episode),
                                    (" - " + ep) if ep else "")
        return [show, "Season %02d" % int(season)], base
    if split.get("year"):
        name = "%s (%d)" % (show, int(split["year"]))
        return [name], name
    return [show], show


def tvmaze_lookup(title: str, timeout: int = 15) -> dict:
    """Best TVmaze match for a show title (cached). {} when nothing found
    or the network/API is unavailable - enrichment never blocks a download."""
    if not (title or "").strip():
        return {}
    q = split_series_title(title)["show"].strip().lower()
    if not q:
        return {}
    with config.STATE_LOCK:
        cache = _load_cache()
        if q in cache:
            return cache[q]
    from . import net
    try:
        from urllib.parse import quote
        _f, st, body = net.request_bytes(TVMAZE_SEARCH.format(q=quote(q)), timeout=timeout)
        rows = json.loads(body.decode("utf-8", errors="replace"))
    except Exception:
        return {}
    if not isinstance(rows, list) or not rows:
        out = {}
    else:
        first = rows[0] if isinstance(rows[0], dict) else {}
        show = first.get("show") if isinstance(first.get("show"), dict) else {}
        if not show:
            out = {}
        else:
            try:
                year = int(str(show.get("premiered") or "0")[:4] or 0) or None
            except (TypeError, ValueError):
                year = None
            net_obj = show.get("network") if isinstance(show.get("network"), dict) else {}
            web_obj = show.get("webChannel") if isinstance(show.get("webChannel"), dict) else {}
            genres = show.get("genres") if isinstance(show.get("genres"), list) else []
            out = {
                "tvmaze_id": show.get("id"),
                "name": show.get("name") or "",
                "premiered": show.get("premiered") or "",
                "year": year,
                "network": net_obj.get("name") or web_obj.get("name") or "",
                "genres": list(genres),
                "summary": re.sub(r"<[^>]+>", "", str(show.get("summary") or "")).strip()[:1200],
                "url": show.get("url") or "",
            }
    # re-read under the lock so concurrent lookups don't overwrite each other
    with config.STATE_LOCK:
        cache = _load_cache()
        cache[q] = out
        _save_cache(cache)
    return out


def _sub(parent, tag, text):
    if text in (None, "", []):
        return
    el = ET.SubElement(parent, tag)
    el.text = str(text)


def write_nfo(path, plan, meta=None, kind: str = "movie") -> str:
    """Write a Kodi-compatible .nfo beside `path`; returns the nfo path."""
    p = Path(path)
    nfo = p.with_suffix(".nfo")
    info = plan.extra.get("tvmaze") or (meta or {}) or {}
    split = split_series_title(plan.title or p.stem)
    if kind == "episode":
        stem_split = split_series_title(p.stem)
        if (stem_split["season"] is not None
                and stem_split["episode"] is not None):
            split = stem_split
    root = ET.Element("episodedetails" if kind == "episode" else "movie")
    if kind == "episode":
        _sub(root, "showtitle", info.get("name") or split["show"])
        _sub(root, "title", split.get("after") or plan.title or p.stem)
        _sub(root, "season", split["season"])
        _sub(root, "episode", split["episode"])
        if info.get("tvmaze_id"):
            uid = ET.SubElement(root, "uniqueid")
            uid.set("type", "tvmaze")
            uid.set("default", "true")
            uid.text = str(info["tvmaze_id"])
    else:
        _sub(root, "title", info.get("name") or split["show"])
        _sub(root, "year", info.get("year") or split["year"])
        if info.get("tvmaze_id"):
            uid = ET.SubElement(root, "uniqueid")
            uid.set("type", "tvmaze")
            uid.set("default", "true")
            uid.text = str(info["tvmaze_id"])
    _sub(root, "plot", info.get("summary") or plan.notes or "")
    _sub(root, "studio", plan.service_name or plan.service or "")
    for g in (info.get("genres") or [])[:6]:
        _sub(root, "genre", g)
    _sub(root, "source", "FTA %s" % (plan.service_name or plan.service or ""))
    _sub(root, "premiered", info.get("premiered") or "")
    _sub(root, "itemlink", plan.page_url or "")
    ET.indent(root)
    xml = '<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>\n' + \
        ET.tostring(root, encoding="unicode")
    config.atomic_write_text(nfo, xml)
    return str(nfo)


VIDEO_EXTS = (".mp4", ".mkv", ".webm", ".ts", ".mov", ".avi", ".m4v", ".mpg")


def write_library_nfos(files, plan, meta=None) -> list:
    """One Kodi .nfo per downloaded video file. Kind per file stem: an
    SxxEyy marker means <episodedetails>, otherwise <movie>."""
    out = []
    for f in list(files or []):
        try:
            p = Path(f)
        except (TypeError, ValueError):
            continue
        if p.suffix.lower() not in VIDEO_EXTS or not p.exists():
            continue
        split = split_series_title(p.stem)
        kind = "episode" if (split["season"] is not None
                             and split["episode"] is not None) else "movie"
        try:
            out.append(write_nfo(p, plan, meta=meta, kind=kind))
        except Exception:
            continue
    return out


def enrich_plan(plan) -> dict:
    """Best-effort TVmaze metadata for a plan (stored in plan.extra['tvmaze'])."""
    if plan.extra.get("tvmaze") is not None:
        return plan.extra["tvmaze"]
    meta = tvmaze_lookup(split_series_title(plan.title or "")["show"])
    if meta:
        plan.extra["tvmaze"] = meta
    return meta
