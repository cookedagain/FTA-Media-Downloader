"""Declarative service registry.

Every site FTA knows about is one entry in fta/data/services.json:
  id, name, regions, hosts, home, category, resolver, engine, auth, access

The registry is the single source of truth for URL -> service matching,
status display and resolver dispatch. Adding a site is data, not code (until
it needs a custom resolver).
"""
from __future__ import annotations

import json
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from . import config
from .model import ResolveError

DATA_FILE = Path(__file__).resolve().parent / "data" / "services.json"

CATEGORIES = ("fta", "svod", "tv", "audio", "ugc", "movie", "archive")
# access: "open" (public), "preview" (trailers/previews open, full needs sign-in),
#         "signin" (own account cookies), "geo" (region locked), "restricted"
ACCESS_LABELS = {
    "open": "Open",
    "preview": "Previews",
    "signin": "Sign-in",
    "geo": "Region",
    "restricted": "Unavailable",
}


@dataclass
class ServiceSpec:
    id: str
    name: str
    regions: list = field(default_factory=list)
    hosts: list = field(default_factory=list)
    home: str = ""
    category: str = "tv"
    resolver: str = ""
    engine: str = "auto"
    auth: str = "none"
    access: str = "open"
    drm: str = ""
    priority: int = 50
    note: str = ""
    status: str = ""
    checked_at: int = 0

    def matches(self, url: str) -> int:
        """Return match score: 0 = no match, higher = more specific."""
        try:
            host = (urllib.parse.urlsplit(url).hostname or "").lower()
        except ValueError:
            return 0
        if not host:
            return 0
        host = host[4:] if host.startswith("www.") else host
        best = 0
        for h in self.hosts:
            h = h.lower()
            if h.startswith("www."):
                h = h[4:]
            if host == h:
                best = max(best, 100 + len(h))
            elif host.endswith("." + h):
                best = max(best, 50 + len(h))
        return best

    def to_dict(self):
        return {
            "id": self.id, "name": self.name, "regions": self.regions,
            "hosts": self.hosts, "home": self.home, "category": self.category,
            "resolver": self.resolver, "engine": self.engine, "auth": self.auth,
            "access": self.access, "drm": self.drm, "priority": self.priority,
            "note": self.note, "status": self.status, "checked_at": self.checked_at,
        }


_specs: list = []
_by_id: dict = {}
_host_index: dict = {}
_lock = threading.Lock()
_loaded = False
_statuses_loaded = False


def _build_host_index(specs) -> dict:
    idx = {}
    for s in specs:
        for h in s.hosts:
            h = (h or "").lower().strip(".")
            if h.startswith("www."):
                h = h[4:]
            if h:
                idx.setdefault(h, []).append(s)
    return idx


def _load():
    global _loaded, _specs, _by_id, _host_index
    with _lock:
        if _loaded:
            if not _statuses_loaded:
                _load_statuses()
            return
        try:
            raw = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        except OSError as ex:
            raise ResolveError("couldn't read the service list (%s): %s"
                               % (DATA_FILE.name, ex))
        except ValueError as ex:
            raise ResolveError("the service list (%s) is not valid JSON: %s"
                               % (DATA_FILE.name, ex))
        if not isinstance(raw, list):
            raise ResolveError("the service list (%s) has an unexpected format"
                               % DATA_FILE.name)
        specs = []
        for row in raw:
            try:
                s = ServiceSpec(
                    id=row["id"], name=row["name"],
                    regions=list(row.get("regions", [])),
                    hosts=list(row.get("hosts", [])),
                    home=row.get("home", ""),
                    category=row.get("category", "tv"),
                    resolver=row.get("resolver", ""),
                    engine=row.get("engine", "auto"),
                    auth=row.get("auth", "none"),
                    access=row.get("access", "open"),
                    drm=row.get("drm", ""),
                    priority=int(row.get("priority", 50)),
                    note=row.get("note", ""),
                    status=row.get("status", ""),
                    checked_at=int(row.get("checked_at") or 0),
                )
            except (KeyError, TypeError, ValueError) as ex:
                raise ResolveError("the service list (%s) has a bad entry: %s"
                                   % (DATA_FILE.name, ex))
            specs.append(s)
        _specs = specs
        _by_id = {s.id: s for s in specs}
        _host_index = _build_host_index(specs)
        _loaded = True
    _load_statuses()


def reload():
    global _loaded, _statuses_loaded, _host_index
    with _lock:
        _loaded = False
        _statuses_loaded = False
        _host_index = {}
    _load()


def all_services() -> list:
    _load()
    return list(_specs)


def get(sid: str):
    _load()
    return _by_id.get(sid)


def match(url: str):
    """Best matching service spec for a URL, or None (host-index lookup)."""
    _load()
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return None
    if not host:
        return None
    host = host[4:] if host.startswith("www.") else host
    idx = _host_index
    best, score = None, 0
    labels = host.split(".")
    for i in range(len(labels)):
        suffix = ".".join(labels[i:])
        for s in idx.get(suffix, ()):
            sc = (100 if i == 0 else 50) + len(suffix)
            if sc > score:
                best, score = s, sc
    return best


def regions_present() -> list:
    _load()
    seen = []
    for s in _specs:
        for r in s.regions:
            if r not in seen:
                seen.append(r)
    return seen


def by_region(region: str) -> list:
    _load()
    return [s for s in _specs if region in s.regions]


def by_category(cat: str) -> list:
    _load()
    return [s for s in _specs if s.category == cat]


def drm_services() -> list:
    """Services whose streams are protected (handled by the key layer)."""
    _load()
    return [s for s in _specs if s.drm]


def set_statuses(results: list):
    """Bulk-store health-sweep verdicts ({id, verdict, at}) in one write.

    Verdicts are user state (config data dir), not registry data: they overlay
    the tracked services.json at load and never dirty it."""
    _load()
    with config.STATE_LOCK:
        d = config.data_dir()
        d.mkdir(parents=True, exist_ok=True)
        path = d / "service_status.json"
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            old = {}
        if not isinstance(old, dict):
            old = {}
        now = int(time.time())
        for r in results:
            if isinstance(r, dict) and r.get("id"):
                try:
                    at = int(r.get("at") or now)
                except (TypeError, ValueError):
                    at = now
                old[r["id"]] = {"verdict": str(r.get("verdict") or ""),
                                "detail": str(r.get("detail") or ""),
                                "at": at}
        config.atomic_write_text(path, json.dumps(old, indent=1))
    with _lock:
        for s in _specs:
            r = old.get(s.id)
            if isinstance(r, dict):
                _apply_status(s, r)


def _apply_status(spec, row):
    spec.status = str(row.get("verdict") or "")
    try:
        spec.checked_at = int(row.get("at") or 0)
    except (TypeError, ValueError):
        spec.checked_at = 0


def _load_statuses():
    """Overlay saved sweep verdicts onto the specs (called after _load)."""
    global _statuses_loaded
    _statuses_loaded = True
    try:
        raw = json.loads((config.data_dir() / "service_status.json")
                         .read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(raw, dict):
        return
    for s in _specs:
        r = raw.get(s.id)
        if isinstance(r, dict):
            _apply_status(s, r)

