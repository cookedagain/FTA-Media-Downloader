"""Subscriptions: RSS/Atom/podcast feeds and playlist/channel links.

Each subscription remembers the entries it has already seen and, on every
check, queues (or downloads) only unseen entries - newest ``limit`` per check
(0 = all). Optional ``keep_latest`` prunes older files recorded by direct CLI
downloads so the library keeps only the newest N.

Store: config_dir()/subscriptions.json (user state, never ships in the zip).
"""
from __future__ import annotations

import html
import json
import os
import re
import threading
import time
import urllib.parse
import uuid
from pathlib import Path

from . import config
from .model import ResolveError

ITEM_RX = re.compile(r"<(?:item|entry)\b[^>]*>(.*?)</(?:item|entry)>", re.S | re.I)
TITLE_RX = re.compile(r"<title[^>]*>(.*?)</title>", re.S | re.I)
ENCL_RX = re.compile(
    r'<(?:enclosure|media:content)\b[^>]*\burl=["\']([^"\']+)["\']', re.I)
LINK_TAG_RX = re.compile(r"<link\b[^>]*>", re.I)
HREF_RX = re.compile(r'href=["\']([^"\']+)["\']', re.I)
LINK_BODY_RX = re.compile(r"<link\b[^>]*>(.*?)</link>", re.S | re.I)
GUID_RX = re.compile(r"<(?:guid|id)\b[^>]*>(.*?)</(?:guid|id)>", re.S | re.I)
CDATA_RX = re.compile(r"^\s*<!\[CDATA\[(.*?)\]\]>\s*$", re.S)
FEED_START_RX = re.compile(r"<(?:rss|feed|rdf:RDF)\b", re.I)
OUTLINE_RX = re.compile(r"<outline\b([^>]*)/?>", re.I | re.S)
ATTR_RX = re.compile(r'([A-Za-z0-9_:-]+)\s*=\s*(?:"([^"]*)"|\'([^\']*)\')')


def store_path():
    return config.config_dir() / "subscriptions.json"


def load() -> list:
    try:
        raw = json.loads(store_path().read_text(encoding="utf-8"))
        return [it for it in raw if isinstance(it, dict)] if isinstance(raw, list) else []
    except (OSError, ValueError):
        return []


def save(items: list):
    config.atomic_write_text(store_path(),
                             json.dumps(items, indent=1, ensure_ascii=False))


def _clean(text: str) -> str:
    s = (text or "").strip()
    m = CDATA_RX.match(s)
    if m:
        s = m.group(1)
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def _resolve_url(value: str, base: str = "") -> str:
    u = html.unescape(str(value or "")).strip()
    if not u:
        return ""
    if u.startswith("//"):
        return "https:" + u
    if base:
        try:
            u = urllib.parse.urljoin(base, u)
        except ValueError:
            pass
    return u


def _entry_url(block: str, base: str = "") -> str:
    m = ENCL_RX.search(block)
    if m:
        u = _resolve_url(m.group(1), base)
        if u:
            return u
    alt = ""
    for tag in LINK_TAG_RX.findall(block):
        h = HREF_RX.search(tag)
        if not h:
            continue
        u = _resolve_url(h.group(1), base)
        if not u.startswith(("http://", "https://")):
            continue
        low = tag.lower()
        if 'rel="enclosure"' in low or "rel='enclosure'" in low:
            return u
        if 'rel="alternate"' in low or "rel='alternate'" in low or "rel=" not in low:
            alt = alt or u
    if alt:
        return alt
    m = LINK_BODY_RX.search(block)
    if m:
        u = _resolve_url(_clean(m.group(1)), base)
        if u.startswith(("http://", "https://")):
            return u
    m = GUID_RX.search(block)
    if m:
        u = _resolve_url(_clean(m.group(1)), base)
        if u.startswith(("http://", "https://")):
            return u
    return ""


def parse_subscription_feed(text: str, base_url: str = "") -> dict:
    """{'title', 'items': [{'title', 'url'}]} from RSS/Atom text. Keeps feed
    order (usually newest first) and accepts both media enclosures and page
    links (YouTube channel/playlist Atom feeds). Relative links resolve
    against ``base_url`` (the feed URL)."""
    out = {"title": "", "items": []}
    if not text:
        return out
    head = text[:4000]
    tm = TITLE_RX.search(head)
    if tm:
        out["title"] = _clean(tm.group(1))
    seen = set()
    for block in ITEM_RX.findall(text):
        t = TITLE_RX.search(block)
        title = _clean(t.group(1)) if t else ""
        url = _entry_url(block, base_url)
        if not url or url in seen:
            continue
        seen.add(url)
        out["items"].append({"title": title or "Item", "url": url})
    return out


def fetch_entries(url: str, log=None) -> dict:
    """Read a feed (or the feed linked from a page), else ask yt-dlp for a
    playlist/channel listing. -> {'title', 'items', 'feed_url'?}."""
    from . import net
    if not (url or "").strip().startswith(("http://", "https://")):
        raise ResolveError("subscription URL must start with http:// or https://")
    text = ""
    err = None
    try:
        text = net.fetch_text(url, timeout=30)
    except Exception as ex:
        err = ex
    if text and FEED_START_RX.search(text[:3000]):
        info = parse_subscription_feed(text, base_url=url)
        if info["items"]:
            return info
    if text:
        from .resolvers import feeds
        feed_url = feeds.find_feed_url(text, url)
        if feed_url and feed_url != url:
            try:
                feed_text = net.fetch_text(feed_url, timeout=30)
            except Exception as ex:
                err = err or ex
            else:
                info = parse_subscription_feed(feed_text, base_url=feed_url)
                if info["items"]:
                    info["feed_url"] = feed_url
                    return info
    try:
        from . import engines
        if engines.ytdlp_path():
            pl = engines.ytdlp_playlist_entries(url, log=log)
            items = []
            for e in (pl.get("entries") or []):
                if isinstance(e, dict) and e.get("url"):
                    items.append({"title": str(e.get("title") or e["url"]),
                                  "url": str(e["url"])})
            if items:
                return {"title": pl.get("title") or "", "items": items}
    except Exception as ex:
        err = err or ex
    raise ResolveError("couldn't read that feed or playlist: %s"
                       % (err or "no entries found"))


def find_by_url(url: str):
    want = (url or "").strip()
    for it in load():
        if it.get("url") == want:
            return it
    return None


def add(url: str, title: str = "", backlog: bool = False, limit: int = 1,
        keep_latest: int = 0, audio_only: bool = False, fetch=True,
        log=None) -> dict:
    """Add a subscription. ``fetch`` can be a callable (injectable for tests),
    False to store without fetching (OPML import), or True to fetch now.
    Existing entries are marked seen unless ``backlog`` is set."""
    url = (url or "").strip()
    if not url.startswith(("http://", "https://")):
        raise ResolveError("subscription URL must start with http:// or https://")
    existing = find_by_url(url)
    if existing:
        return existing
    info = {"title": "", "items": []}
    if fetch:
        fn = fetch if callable(fetch) else fetch_entries
        info = fn(url, log=log) or {}
    entries = info.get("items") or []
    keys = [_key(e) for e in entries if _key(e)]
    now = int(time.time())
    item = {
        "id": uuid.uuid4().hex[:10],
        "url": url,
        "feed_url": info.get("feed_url") or "",
        "title": title or info.get("title") or url,
        "seen": [] if backlog else keys,
        "limit": max(0, int(limit or 0)),
        "keep_latest": max(0, int(keep_latest or 0)),
        "audio_only": bool(audio_only),
        "downloads": [],
        "added": now,
        "last_checked": now if (keys and not backlog) else 0,
        "last_error": "",
    }
    with config.STATE_LOCK:
        existing = find_by_url(url)
        if existing:
            return existing
        items = load()
        items.append(item)
        save(items)
    return item


def remove(sub_id: str) -> bool:
    with config.STATE_LOCK:
        items = load()
        keep = [i for i in items if i.get("id") != sub_id]
        if len(keep) == len(items):
            return False
        save(keep)
    return True


def _key(entry) -> str:
    if isinstance(entry, dict):
        return str(entry.get("url") or "").strip()
    return str(entry or "").strip()


def parse_opml(text: str) -> list:
    """[{'title', 'url'}] from OPML <outline xmlUrl="..."> elements."""
    out, seen = [], set()
    for m in OUTLINE_RX.finditer(text or ""):
        attrs = {}
        for k, v1, v2 in ATTR_RX.findall(m.group(1)):
            attrs[k.lower()] = html.unescape(v1 or v2 or "")
        u = (attrs.get("xmlurl") or "").strip()
        if not u.startswith(("http://", "https://")) or u in seen:
            continue
        seen.add(u)
        out.append({"title": (attrs.get("title") or attrs.get("text") or u).strip(),
                    "url": u})
    return out


def import_opml(source: str, backlog: bool = False, limit: int = 1,
                keep_latest: int = 0, audio_only: bool = False, fetch=False,
                log=None) -> dict:
    """Import an OPML file path or OPML text. By default feeds are stored
    without fetching; the first check queues their newest entries."""
    text = source or ""
    if "<outline" not in text.lower():
        try:
            text = Path(source).read_text(encoding="utf-8", errors="replace")
        except OSError as ex:
            raise ResolveError("couldn't read that OPML file: %s" % ex)
    outlines = parse_opml(text)
    added, skipped, failed = [], 0, []
    for row in outlines:
        if find_by_url(row["url"]):
            skipped += 1
            continue
        try:
            item = add(row["url"], title=row["title"], backlog=backlog,
                       limit=limit, keep_latest=keep_latest,
                       audio_only=audio_only, fetch=fetch, log=log)
            added.append({"id": item["id"], "title": item["title"],
                          "url": item["url"]})
        except Exception as ex:
            failed.append({"url": row["url"], "error": str(ex)[:160]})
    return {"added": added, "skipped": skipped, "failed": failed,
            "total": len(outlines)}


def _download_entry(url: str, audio_only: bool = False, log=None) -> dict:
    from . import pipeline
    plan = pipeline.resolve(url, log=log)
    res = pipeline.download(plan, log=log,
                            audio_only=(True if audio_only else None))
    return res


def _prune_files(item: dict, keep_latest: int, log=None, siblings=None) -> int:
    keep = int(keep_latest or 0)
    records = item.get("downloads") or []
    if keep <= 0 or len(records) <= keep:
        return 0
    old, recent = records[:-keep], records[-keep:]

    def _norm(path):
        return os.path.normcase(os.path.abspath(str(path)))

    kept_paths = {_norm(f) for rec in recent for f in (rec.get("files") or [])}
    others = load() if siblings is None else siblings
    my_id = item.get("id")
    for other in others or []:
        if not isinstance(other, dict):
            continue
        if other is item or (my_id and other.get("id") == my_id):
            continue
        for rec in (other.get("downloads") or []):
            for f in (rec.get("files") or []):
                kept_paths.add(_norm(f))
    old_urls = {str(rec.get("url") or "").strip() for rec in old
                if str(rec.get("url") or "").strip()}
    candidate = {_norm(f) for rec in old for f in (rec.get("files") or [])}
    from . import library
    if candidate:
        try:
            for hrec in library.load_history_raw():
                hurl = str(hrec.get("url") or "").strip()
                if not hurl or hurl in old_urls:
                    continue
                for f in (hrec.get("files") or []):
                    if _norm(f) in candidate:
                        kept_paths.add(_norm(f))
        except Exception:
            pass
    removed = 0
    removed_paths = []
    for rec in old:
        for f in (rec.get("files") or []):
            if _norm(f) in kept_paths:
                continue  # the same file is still referenced by a kept record
            p = Path(str(f))
            for target in dict.fromkeys(library._related_paths(p)):
                try:
                    if target.is_file():
                        target.unlink()
                        if target == p:
                            removed += 1
                            removed_paths.append(str(f))
                except OSError:
                    pass
        if log:
            log.info("subscription retention: removed old item %s" % str(rec.get("title") or rec.get("url"))[:80])
    if removed_paths:
        try:
            library.remove_history_paths(removed_paths)
        except Exception:
            pass
    item["downloads"] = recent
    return removed


def record_download(sub_id: str, entry, files) -> int:
    """Record a finished download for a subscription (queued or direct) and
    apply its keep_latest retention. Returns the number of files pruned."""
    files = [str(x) for x in (files or [])]
    if not sub_id or not files:
        return 0
    title = entry.get("title") if isinstance(entry, dict) else ""
    url = _key(entry)
    with config.STATE_LOCK:
        items = load()
        item = next((i for i in items if i.get("id") == sub_id), None)
        if not item:
            return 0
        item.setdefault("downloads", []).append({
            "url": url, "title": title or "",
            "files": files, "at": int(time.time())})
        pruned = _prune_files(item, int(item.get("keep_latest") or 0),
                              siblings=items)
        save(items)
    return pruned


_check_guard = threading.Lock()
_active_checks = set()


def check(sub_id: str, queue=None, download=None, fetch=None, log=None) -> dict:
    """Re-fetch one subscription; queue or download unseen entries. -> report."""
    with _check_guard:
        if sub_id in _active_checks:
            return {"ok": False, "id": sub_id,
                    "error": "subscription check already running"}
        _active_checks.add(sub_id)
    try:
        return _check_one(sub_id, queue=queue, download=download, fetch=fetch,
                          log=log)
    finally:
        with _check_guard:
            _active_checks.discard(sub_id)


def _check_one(sub_id: str, queue=None, download=None, fetch=None, log=None) -> dict:
    items = load()
    item = next((i for i in items if i.get("id") == sub_id), None)
    if not item:
        return {"ok": False, "error": "no such subscription"}
    fn = fetch if fetch else fetch_entries
    try:
        info = fn(item["url"], log=log) or {}
    except Exception as ex:
        with config.STATE_LOCK:
            items = load()
            cur = next((i for i in items if i.get("id") == sub_id), None)
            if cur is not None:
                cur["last_checked"] = int(time.time())
                cur["last_error"] = str(ex)[:160]
                save(items)
        if log:
            log.warn("subscription check failed for %s: %s"
                     % (item.get("title") or item["url"], ex))
        return {"ok": False, "id": item["id"],
                "item": item.get("title") or item["url"],
                "error": str(ex)[:160]}
    entries = [e for e in (info.get("items") or [])
               if isinstance(e, dict) and _key(e)]
    seen = set(item.get("seen") or [])
    fresh, fresh_seen = [], set()
    for e in entries:
        k = _key(e)
        if k not in seen and k not in fresh_seen:
            fresh_seen.add(k)
            fresh.append(e)
    limit = int(item.get("limit") or 0)
    selected = fresh[:limit] if limit > 0 else fresh
    urls = [_key(e) for e in selected]
    files, pruned, last_err = [], 0, ""
    failed_keys = set()
    delivered_keys = set()
    if selected and download is not None:
        for e in selected:
            try:
                res = download(_key(e), audio_only=bool(item.get("audio_only")))
            except Exception as ex:
                last_err = str(ex)[:160]
                failed_keys.add(_key(e))
                if log:
                    log.warn("subscription download failed for %s: %s" % (_key(e)[:90], ex))
                continue
            got = []
            if isinstance(res, dict):
                got = [str(x) for x in (res.get("files") or [])]
            elif isinstance(res, (list, tuple)):
                got = [str(x) for x in res]
            if got:
                files.extend(got)
                try:
                    pruned += record_download(sub_id, e, got)
                except Exception as ex:
                    if log:
                        log.warn("couldn't record subscription download: %s" % ex)
                delivered_keys.add(_key(e))
            else:
                failed_keys.add(_key(e))
    elif selected and queue is not None:
        try:
            if hasattr(queue, "add_many_for_sub"):
                queue.add_many_for_sub(
                    sub_id, selected,
                    audio_only=bool(item.get("audio_only")))
            else:
                queue.add_many(urls)
            delivered_keys.update(urls)
        except Exception:
            failed_keys.update(urls)
            last_err = "couldn't queue new subscription entries"
            if log:
                log.warn(last_err)
    with config.STATE_LOCK:
        items = load()
        cur = next((i for i in items if i.get("id") == sub_id), None)
        if cur is None:
            # removed while the feed was being fetched - never resurrect it
            return {"ok": False, "id": item["id"],
                    "item": item.get("title") or item["url"],
                    "new": len(selected), "urls": urls, "files": files,
                    "pruned": pruned, "error": "subscription was removed"}
        # merge against the freshest stored seen list (another process/check
        # may have stored entries while this fetch was in flight)
        cur_seen = set(cur.get("seen") or []) | seen
        # only entries that were actually queued/downloaded are marked seen:
        # entries skipped by `limit` stay fresh for the next check
        cur["seen"] = sorted(cur_seen | (delivered_keys - failed_keys))
        cur["last_checked"] = int(time.time())
        cur["last_error"] = last_err
        if not cur.get("title") and info.get("title"):
            cur["title"] = info["title"]
        if info.get("feed_url") and not cur.get("feed_url"):
            cur["feed_url"] = info["feed_url"]
        save(items)
        title = cur.get("title") or item["url"]
    return {"ok": True, "id": item["id"],
            "item": title,
            "new": len(selected), "urls": urls,
            "files": files, "pruned": pruned,
            "error": last_err}


def check_all(queue=None, download=None, fetch=None, log=None) -> list:
    out = []
    for item in list(load()):
        sid = item.get("id")
        if not sid:
            continue
        out.append(check(sid, queue=queue, download=download, fetch=fetch,
                         log=log))
    return out
