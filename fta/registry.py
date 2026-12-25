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
# Generated catalogue of every yt-dlp extractor (see tools/README or the
# generator in the project notes). Curated entries always match first.
CATALOG_FILE = Path(__file__).resolve().parent / "data" / "ytdlp_extractors.json"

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
    origin: str = "curated"        # "curated" | "yt-dlp"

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
            "origin": self.origin,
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
                    origin="curated",
                )
            except (KeyError, TypeError, ValueError) as ex:
                raise ResolveError("the service list (%s) has a bad entry: %s"
                                   % (DATA_FILE.name, ex))
            specs.append(s)
        seen_ids = {s.id for s in specs}
        catalog = _load_catalog(seen_ids)
        specs.extend(catalog)
        _apply_learned_hosts(specs, catalog)
        _specs = specs
        _by_id = {s.id: s for s in specs}
        _host_index = _build_host_index(specs)
        _loaded = True
    _load_statuses()


def _load_catalog(seen_ids) -> list:
    """Load the bundled yt-dlp extractor catalogue (best effort, validated)."""
    try:
        raw = json.loads(CATALOG_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    out = []
    ids = set(seen_ids)
    for row in raw:
        if not isinstance(row, dict):
            continue
        try:
            sid = str(row["id"])
            name = str(row["name"]).strip()
            hosts = [str(h).lower() for h in row.get("hosts") or []]
            regions = [str(r) for r in row.get("regions") or []]
            category = str(row.get("category") or "tv")
            access = str(row.get("access") or "open")
            if not sid or sid in ids or not name or not hosts or not regions:
                continue
            if category not in CATEGORIES or access not in ACCESS_LABELS:
                continue
            if any((not h or "/" in h or " " in h or h != h.lower())
                   for h in hosts):
                continue
            spec = ServiceSpec(
                id=sid, name=name, regions=regions, hosts=hosts,
                home=str(row.get("home") or ""), category=category,
                resolver=str(row.get("resolver") or ""),
                engine=str(row.get("engine") or "yt-dlp"),
                auth=str(row.get("auth") or "none"), access=access,
                drm=str(row.get("drm") or ""),
                priority=int(row.get("priority", 40)),
                note=str(row.get("note") or ""), origin="yt-dlp",
            )
        except (KeyError, TypeError, ValueError):
            continue
        ids.add(sid)
        out.append(spec)
    return out


def _learned_hosts_file() -> Path:
    return config.data_dir() / "ytdlp_hosts.json"


def _apply_learned_hosts(specs, catalog):
    """Merge hosts learned from real yt-dlp extractions into catalogue specs."""
    try:
        raw = json.loads(_learned_hosts_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(raw, dict):
        return
    by_id = {s.id: s for s in specs}
    for key, hosts in raw.items():
        if not isinstance(hosts, list):
            continue
        sid = (str(key) if str(key).startswith("ytdlp-")
               else "ytdlp-" + _safe_extractor_id(str(key)))
        spec = by_id.get(sid)
        if spec is None:
            continue
        for h in hosts:
            h = _valid_host(h)
            if h and h not in spec.hosts:
                spec.hosts.append(h)


def _safe_extractor_id(key: str) -> str:
    import re
    return re.sub(r"[^a-z0-9]+", "-", str(key or "").lower()).strip("-") or "extractor"


def _valid_host(host: str) -> str:
    h = str(host or "").strip().lower().strip(".")
    if not h or len(h) > 253 or "/" in h or " " in h:
        return ""
    return h


def learn_host(extractor_key: str, url_or_host: str):
    """Remember a host discovered by yt-dlp for a catalogue extractor.

    Persisted as user state (data/ytdlp_hosts.json) so later URL matching can
    label the service without re-extracting; curated services always win.
    Returns the host when newly learned, else ''."""
    key = str(extractor_key or "").strip()
    if not key or key.lower() in ("generic", "html5mediaembed", "quotedhtml"):
        return ""
    sid = "ytdlp-" + _safe_extractor_id(key)
    spec = get(sid)
    if spec is None:
        return ""
    raw = str(url_or_host or "")
    if "://" in raw:
        try:
            host = urllib.parse.urlsplit(raw).hostname or ""
        except ValueError:
            host = ""
    else:
        host = raw
    host = _valid_host(host)
    if host.startswith("www."):
        host = host[4:]
    if not host or host in spec.hosts or host.endswith(".yt-dlp.invalid"):
        return ""
    # Keep it as user state; a malformed/unwritable state folder is harmless.
    with config.STATE_LOCK:
        path = _learned_hosts_file()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            if not isinstance(data, dict):
                data = {}
            cur = data.get(sid)
            if not isinstance(cur, list):
                cur = []
            if host not in cur:
                cur.append(host)
            data[sid] = cur
            config.atomic_write_text(path, json.dumps(data, indent=1))
        except OSError:
            pass
    spec.hosts.append(host)
    _host_index.setdefault(host, []).append(spec)
    return host


def catalogue_services() -> list:
    _load()
    return [s for s in _specs if s.origin == "yt-dlp"]


def curated_services() -> list:
    _load()
    return [s for s in _specs if s.origin == "curated"]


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
    best_cat, cat_score = None, 0
    labels = host.split(".")
    for i in range(len(labels)):
        suffix = ".".join(labels[i:])
        for s in idx.get(suffix, ()):
            sc = (100 if i == 0 else 50) + len(suffix)
            if s.origin == "curated":
                if sc > score:
                    best, score = s, sc
            elif sc > cat_score:
                best_cat, cat_score = s, sc
    return best or best_cat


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

