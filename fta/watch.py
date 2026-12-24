"""Watchlists: follow a show page; FTA polls it and auto-queues new episodes.

A watch item remembers the episodes it has already seen (by episode URL or
content id). On each check the show page is re-resolved; anything new is
handed to the download queue. Backlog is opt-in: `fta watch add <url> --backlog`
queues everything already listed, otherwise the current list is marked seen.

Store: config_dir()/watchlists.json (user state, never ships in the zip).
"""
from __future__ import annotations

import json
import time
import uuid

from . import config


def store_path():
    return config.config_dir() / "watchlists.json"


def load() -> list:
    try:
        raw = json.loads(store_path().read_text(encoding="utf-8"))
        return raw if isinstance(raw, list) else []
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
        except Exception:
            if log:
                log.warn("couldn't queue new episodes")


def check(watch_id: str, queue=None, resolve=None, log=None, download=None) -> dict:
    """Re-resolve one watch item; queue (or download, when |download| is
    given) any unseen episodes. -> report."""
    from . import pipeline as _pipeline
    resolve = resolve or _pipeline.resolve
    items = load()
    item = next((i for i in items if i.get("id") == watch_id), None)
    if not item:
        return {"ok": False, "error": "no such watch item"}
    try:
        plan = resolve(item["url"], log=log)
    except Exception as ex:
        if log:
            log.warn("watch check failed for %s: %s" % (item["title"], ex))
        with config.STATE_LOCK:
            items = load()
            cur = next((i for i in items if i.get("id") == watch_id), None)
            if cur is not None:
                cur["last_checked"] = int(time.time())
                cur["last_error"] = str(ex)[:120]
                save(items)
        return {"ok": False, "error": str(ex)[:120], "item": item["title"]}
    seen = set(item.get("episodes") or [])
    now_keys = episode_keys(plan)
    new_keys = [k for k in now_keys if k not in seen]
    new_urls = []
    for ep in (plan.extra.get("episodes") or []):
        if not isinstance(ep, dict):
            continue
        k = ep.get("url") or ep.get("id") or ep.get("title") or ""
        if str(k).strip() in set(new_keys) and ep.get("url"):
            new_urls.append(ep["url"])
    with config.STATE_LOCK:
        items = load()
        cur = next((i for i in items if i.get("id") == watch_id), None)
        if cur is None:
            cur = item
            items.append(cur)
        merged = list(cur.get("episodes") or [])
        for k in now_keys:
            if k not in merged:
                merged.append(k)
        cur["episodes"] = merged
        cur["last_checked"] = int(time.time())
        cur["last_error"] = ""
        cur["title"] = cur.get("title") or plan.title or cur["title"]
        save(items)
    item = cur
    files = []
    if new_urls and download is not None:
        for u in new_urls:
            try:
                res = download(u)
                if isinstance(res, dict):
                    files.extend([str(x) for x in (res.get("files") or [])])
                elif isinstance(res, (list, tuple)):
                    files.extend([str(x) for x in res])
            except Exception as ex:
                if log:
                    log.warn("watch download failed for %s: %s" % (u[:90], ex))
    else:
        _enqueue(new_urls, queue, log=log)
    return {"ok": True, "item": item["title"], "new": len(new_urls),
            "urls": new_urls, "files": files}


def check_all(queue=None, resolve=None, log=None, download=None) -> list:
    return [check(i["id"], queue=queue, resolve=resolve, log=log, download=download)
            for i in list(load())]
