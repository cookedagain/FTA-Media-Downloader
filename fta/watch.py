"""Watchlists: follow a show page; FTA polls it and auto-queues new episodes.

A watch item remembers the episodes it has already seen (by episode URL or
content id). On each check the show page is re-resolved; anything new is
handed to the download queue. Backlog is opt-in: `fta watch add <url> --backlog`
queues everything already listed, otherwise the current list is marked seen.

Store: config_dir()/watchlists.json (user state, never ships in the zip).
"""
from __future__ import annotations

import json
import threading
import time
import uuid

from . import config

_active_lock = threading.Lock()
_active = set()


def store_path():
    return config.config_dir() / "watchlists.json"


def load() -> list:
    try:
        raw = json.loads(store_path().read_text(encoding="utf-8"))
        return [it for it in raw if isinstance(it, dict)] if isinstance(raw, list) else []
    except (OSError, ValueError):
        return []


def save(items: list):
    config.atomic_write_text(store_path(),
                             json.dumps(items, indent=1, ensure_ascii=False))


def episode_keys(plan) -> list:
    """Stable keys for a show plan's episodes (URL preferred, then title)."""
    keys = []
    for ep in (plan.extra.get("episodes") or []):
        if isinstance(ep, dict):
            k = ep.get("url") or ep.get("id") or ep.get("title") or ""
            k = str(k).strip()
            if k:
                keys.append(k)
    return keys


def episode_urls(plan) -> list:
    return [ep.get("url") for ep in (plan.extra.get("episodes") or [])
            if isinstance(ep, dict) and ep.get("url")]


def add(url: str, title: str = "", service: str = "", backlog: bool = False,
        resolve=None, log=None) -> dict:
    """Start watching a show page. `resolve` is pipeline.resolve (injectable
    for tests). Returns the stored item."""
    from . import pipeline as _pipeline
    resolve = resolve or _pipeline.resolve
    plan = resolve(url, log=log)
    title = title or plan.title or url
    keys = episode_keys(plan)
    item = {
        "id": uuid.uuid4().hex[:10],
        "url": url,
        "title": title,
        "service": service or plan.service or "",
        "service_name": plan.service_name or "",
        "episodes": keys if not backlog else [],
        "added": int(time.time()),
        "last_checked": int(time.time()) if keys else 0,
    }
    items = []
    with config.STATE_LOCK:
        items = load()
        items.append(item)
        save(items)
    return item


def remove(watch_id: str) -> bool:
    with config.STATE_LOCK:
        items = load()
        keep = [i for i in items if i.get("id") != watch_id]
        if len(keep) == len(items):
            return False
        save(keep)
    return True


def _enqueue(urls, queue, log=None):
    if queue is not None and urls:
        try:
            queue.add_many(urls)
            return True
        except Exception:
            if log:
                log.warn("couldn't queue new episodes")
            return False
    return False


def check(watch_id: str, queue=None, resolve=None, log=None, download=None) -> dict:
    """Re-resolve one watch item; queue (or download, when |download| is
    given) any unseen episodes. Only successfully queued/downloaded episodes
    are marked seen so a failed hand-off is retried on the next check. -> report."""
    with _active_lock:
        if watch_id in _active:
            return {"ok": False, "error": "watch check already running"}
        _active.add(watch_id)
    try:
        return _check(watch_id, queue=queue, resolve=resolve, log=log,
                      download=download)
    finally:
        with _active_lock:
            _active.discard(watch_id)


def _check(watch_id: str, queue=None, resolve=None, log=None, download=None) -> dict:
    from . import pipeline as _pipeline
    resolve = resolve or _pipeline.resolve
    items = load()
    item = next((i for i in items if i.get("id") == watch_id), None)
    if not item:
        return {"ok": False, "error": "no such watch item"}
    title = item.get("title") or item.get("url") or ""
    try:
        plan = resolve(item.get("url") or "", log=log)
    except Exception as ex:
        if log:
            log.warn("watch check failed for %s: %s" % (title, ex))
        with config.STATE_LOCK:
            items = load()
            cur = next((i for i in items if i.get("id") == watch_id), None)
            if cur is not None:
                cur["last_checked"] = int(time.time())
                cur["last_error"] = str(ex)[:120]
                save(items)
        return {"ok": False, "error": str(ex)[:120], "item": title}
    seen = set(item.get("episodes") or [])
    now_keys = episode_keys(plan)
    new_keys = [k for k in now_keys if k not in seen]
    new_set = set(new_keys)
    url_by_key = {}
    for ep in (plan.extra.get("episodes") or []):
        if not isinstance(ep, dict):
            continue
        k = str(ep.get("url") or ep.get("id") or ep.get("title") or "").strip()
        if k in new_set and ep.get("url"):
            url_by_key[k] = ep["url"]
    new_urls = list(url_by_key.values())
    files = []
    delivered = set()
    last_error = ""
    if new_urls and download is not None:
        for k, u in url_by_key.items():
            try:
                res = download(u)
                got = []
                if isinstance(res, dict):
                    got = [str(x) for x in (res.get("files") or [])]
                elif isinstance(res, (list, tuple)):
                    got = [str(x) for x in res]
                if got or (isinstance(res, dict) and res.get("ok") is True):
                    delivered.add(k)
                    files.extend(got)
                else:
                    last_error = "download produced no file"
            except Exception as ex:
                last_error = str(ex)[:120]
                if log:
                    log.warn("watch download failed for %s: %s" % (u[:90], ex))
    else:
        if new_urls and queue is not None:
            if _enqueue(new_urls, queue, log=log):
                delivered.update(url_by_key.keys())
            else:
                last_error = "couldn't queue new episodes"
        elif not new_urls:
            pass
        elif queue is None:
            # no delivery target supplied: nothing to retry against
            delivered.update(new_keys)
    # keys with no download URL cannot be queued; record them once so a
    # title-only episode doesn't show up as new forever
    delivered.update(k for k in new_keys if k not in url_by_key)
    with config.STATE_LOCK:
        items = load()
        cur = next((i for i in items if i.get("id") == watch_id), None)
        if cur is None:
            # removed while resolving - never resurrect it
            return {"ok": False, "error": "watch item was removed",
                    "item": item.get("title") or "", "new": len(new_urls),
                    "urls": new_urls, "files": files}
        merged = list(cur.get("episodes") or [])
        for k in now_keys:
            if k in delivered and k not in merged:
                merged.append(k)
        cur["episodes"] = merged
        cur["last_checked"] = int(time.time())
        cur["last_error"] = last_error
        cur["title"] = cur.get("title") or plan.title or cur.get("url") or ""
        save(items)
        title = cur["title"]
    return {"ok": True, "item": title, "new": len(new_urls),
            "urls": new_urls, "files": files, "error": last_error}


def check_all(queue=None, resolve=None, log=None, download=None) -> list:
    out = []
    for item in list(load()):
        wid = item.get("id")
        if not wid:
            continue
        out.append(check(wid, queue=queue, resolve=resolve, log=log,
                         download=download))
    return out
