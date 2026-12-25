"""Lost-media archive helpers: page snapshots, metadata hashes, Internet
Archive search and Wayback Machine availability lookup.

Archive mode (``fta get --archive`` or settings ``archive_mode``) captures the
source page next to the downloaded media as ``<file>.source.html`` and records
its size/SHA-256 + a canonical metadata hash inside the provenance sidecar
``<file>.fta.json``.
"""
from __future__ import annotations

import hashlib
import json
import time
import urllib.parse
from pathlib import Path

from . import config, net
from .model import ResolveError

SOURCE_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def metadata_sha256(doc: dict) -> str:
    """Canonical SHA-256 of a provenance document (excluding this field)."""
    clean = {k: v for k, v in (doc or {}).items() if k != "metadata_sha256"}
    blob = json.dumps(clean, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")
    return _sha256_bytes(blob)


def capture_page(plan, result: dict, log=None, outdir=None) -> dict:
    """Save the plan's source page as ``<first-file>.source.html`` and return
    the capture record stored in the sidecar. Never raises."""
    files = result.get("files") or []
    if not files:
        return {"mode": "archive", "ok": False, "error": "no downloaded file"}
    page_url = plan.page_url or ""
    base = Path(str(files[0]))
    if outdir and not base.is_absolute():
        base = Path(outdir) / base
    snap = base.with_name(base.name + ".source.html")
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    record = {
        "mode": "archive",
        "ok": False,
        "fetched_at": now,
        "page_url": page_url,
        "final_url": page_url,
        "status": 0,
        "snapshot": "",
        "snapshot_sha256": "",
        "snapshot_bytes": 0,
    }
    if not page_url:
        record["error"] = "no source page URL"
        return record
    cookie = plan.extra.get("cookie_file") or ""
    try:
        final, status, raw = net.request_bytes(
            page_url, headers=SOURCE_HEADERS,
            cookie_file=cookie or None, timeout=30)
    except net.HttpError as ex:
        record["status"] = int(ex.status or 0)
        record["final_url"] = ex.url or page_url
        record["error"] = "HTTP %s" % ex.status
        if log:
            log.warn("archive snapshot failed for %s: HTTP %s"
                     % (page_url[:80], ex.status))
        return record
    except Exception as ex:
        record["error"] = str(ex)[:200]
        if log:
            log.warn("archive snapshot failed for %s: %s" % (page_url[:80], ex))
        return record
    try:
        status_code = int(status or 0)
    except (TypeError, ValueError):
        status_code = 0
    if status_code and not (200 <= status_code < 400):
        record["status"] = status_code
        record["final_url"] = final or page_url
        record["error"] = "HTTP %s" % status_code
        return record
    try:
        config.atomic_write_bytes(snap, raw)
    except OSError as ex:
        record["error"] = str(ex)[:200]
        return record
    record.update({
        "ok": True,
        "final_url": final or page_url,
        "status": status_code,
        "snapshot": snap.name,
        "snapshot_sha256": _sha256_bytes(raw),
        "snapshot_bytes": len(raw),
    })
    if log:
        log.info("archive snapshot saved: %s (%d bytes)" % (snap.name, len(raw)))
    return record


def search_url(query: str, rows: int = 20, mediatype: str = "",
               sort: str = "publicdate desc") -> str:
    q = (query or "").strip()
    if mediatype and "mediatype:" not in q.lower():
        q = "(%s) AND mediatype:%s" % (q, mediatype)
    params = [("q", q), ("rows", str(int(rows or 20))), ("page", "1"),
              ("output", "json")]
    for field in ("identifier", "title", "mediatype", "year", "creator"):
        params.append(("fl[]", field))
    if sort:
        params.append(("sort[]", sort))
    return "https://archive.org/advancedsearch.php?" + urllib.parse.urlencode(params)


def archive_search(query: str, rows: int = 20, mediatype: str = "",
                   sort: str = "publicdate desc", log=None) -> list:
    """Search the Internet Archive's public advancedsearch API. Returns
    [{'identifier', 'title', 'mediatype', 'year', 'creator', 'url'}]."""
    url = search_url(query, rows=rows, mediatype=mediatype, sort=sort)
    if log:
        log.info("searching archive.org: %s" % (query or "")[:100])
    try:
        raw = net.fetch_text(url, timeout=25)
        data = json.loads(raw)
    except Exception as ex:
        raise Exception("Internet Archive search failed: %s" % ex) from None
    if not isinstance(data, dict):
        data = {}
    resp = data.get("response") if isinstance(data.get("response"), dict) else {}
    docs = resp.get("docs") if isinstance(resp.get("docs"), list) else []
    out = []
    for d in docs:
        if not isinstance(d, dict):
            continue
        ident = str(d.get("identifier") or "").strip()
        if not ident:
            continue
        title = d.get("title") or ident
        if isinstance(title, list):
            title = title[0] if title else ident
        creator = d.get("creator") or ""
        if isinstance(creator, list):
            creator = creator[0] if creator else ""
        out.append({
            "identifier": ident,
            "title": str(title),
            "mediatype": str(d.get("mediatype") or ""),
            "year": str(d.get("year") or ""),
            "creator": str(creator),
            "url": "https://archive.org/details/%s" % urllib.parse.quote(ident),
        })
    return out


def wayback_lookup(url: str, timestamp: str = "", timeout: int = 15) -> dict:
    """Closest Wayback Machine snapshot for a URL via the public availability
    API. -> {'url', 'timestamp', 'status', 'original'} or {}."""
    params = {"url": (url or "").strip()}
    if timestamp:
        params["timestamp"] = str(timestamp)
    if not params["url"]:
        return {}
    api = "https://archive.org/wayback/available?" + urllib.parse.urlencode(params)
    try:
        data = json.loads(net.fetch_text(api, timeout=timeout))
    except Exception as ex:
        raise ResolveError("couldn't reach the Wayback Machine: %s" % ex)
    if not isinstance(data, dict):
        data = {}
    snaps = data.get("archived_snapshots") if isinstance(data.get("archived_snapshots"), dict) else {}
    closest = snaps.get("closest") if isinstance(snaps.get("closest"), dict) else {}
    if not closest.get("available") or not closest.get("url"):
        return {}
    snap = str(closest.get("url") or "")
    if snap.startswith("http://web.archive.org/"):
        snap = "https://" + snap[len("http://"):]
    return {"url": snap, "timestamp": str(closest.get("timestamp") or ""),
            "status": str(closest.get("status") or ""),
            "original": params["url"]}
