"""Region relays: egress through a proxy in the service's country.

Geo-gated services (BBC iPlayer, ITVX, Channel 4, My5, STV, S4C, RTE ...) see
the client's IP country. FTA can route just those services through a relay
whose exit sits in that country:

  - a small relay on a VPS you control (tools/relay_server.py)
  - any HTTP or SOCKS5 proxy you have (paid proxy service, home router)
  - a local Tor SOCKS port (socks5h://127.0.0.1:9050, ExitNodes set to the region)

Profiles live in config/relays.json:
  [{"id": "uk1", "region": "UK", "url": "http://user:pass@host:port", "note": ""}]

Routing (split tunnel):
  - a geo-gated service goes through a relay whose region matches one of the
    service's regions (first matching profile wins)
  - config/relay_routes.json maps service ids to relay ids explicitly:
    {"bbc-iplayer": "uk1"}   (an explicit entry always wins; "" disables)
  - FTA_PROXY in the environment overrides everything (one proxy for all)
Only the relays' traffic is proxied; everything else connects directly.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from . import config, registry

RELAYS_FILE = "relays.json"
ROUTES_FILE = "relay_routes.json"
GLOBAL_ENV = "FTA_PROXY"


class ProxyRoute(str):
    """A proxy URL carrying the trust chosen when the route was selected.

    It subclasses str so existing callers/tests can compare it with a URL.
    Only relays explicitly configured by the user (relays.json,
    relay_routes.json or FTA_PROXY) are trusted; free public pools, resolver
    supplied proxies and bare unknown URLs are untrusted.
    """
    def __new__(cls, url="", kind="", trusted=False):
        url = str(url or "")
        obj = super().__new__(cls, url)
        obj.url = url
        obj.kind = (kind or "") if url else ""
        obj.trusted = bool(url) and bool(trusted)
        return obj

    def as_tuple(self):
        if not self.url:
            return None, None
        return self.kind or None, self.url


def route_from_tuple(kind, url) -> ProxyRoute:
    """Build a route from a legacy (kind, url) tuple; only 'user' is trusted."""
    return ProxyRoute(url, kind or "unknown", trusted=(kind == "user"))


def untrusted_route(url, kind="resolver") -> ProxyRoute:
    """A proxy chosen outside explicit user configuration (never trusted)."""
    return ProxyRoute(url, kind or "resolver", trusted=False)


def relays_path() -> Path:
    return config.config_dir() / RELAYS_FILE


def routes_path() -> Path:
    return config.config_dir() / ROUTES_FILE


_RELAYS_CACHE = {"sig": None, "rows": []}
_ROUTES_CACHE = {"sig": None, "routes": {}}


def _file_sig(path: Path):
    try:
        st = path.stat()
        return (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def load_relays() -> list:
    path = relays_path()
    sig = _file_sig(path)
    if sig is None:
        return []
    if _RELAYS_CACHE["sig"] == sig:
        return [dict(r) for r in _RELAYS_CACHE["rows"]]
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            raw = []
        rows = [r for r in raw if isinstance(r, dict) and r.get("url")]
    except (OSError, ValueError):
        return []
    _RELAYS_CACHE["sig"] = sig
    _RELAYS_CACHE["rows"] = [dict(r) for r in rows]
    return rows


def save_relays(rows: list):
    config.atomic_write_text(relays_path(), json.dumps(rows, indent=1))
    _RELAYS_CACHE["sig"] = _file_sig(relays_path())
    _RELAYS_CACHE["rows"] = [dict(r) for r in rows if isinstance(r, dict) and r.get("url")]


def add_relay(relay_id: str, region: str, url: str, note: str = "") -> dict:
    with config.STATE_LOCK:
        rows = load_relays()
        row = {"id": relay_id, "region": (region or "").upper(), "url": url, "note": note}
        rows = [r for r in rows if r.get("id") != relay_id]
        rows.append(row)
        save_relays(rows)
    return row


def remove_relay(relay_id: str) -> bool:
    with config.STATE_LOCK:
        rows = load_relays()
        keep = [r for r in rows if r.get("id") != relay_id]
        if len(keep) == len(rows):
            return False
        save_relays(keep)
    return True


def get_relay(relay_id: str):
    for r in load_relays():
        if r.get("id") == relay_id:
            return r
    return None


def load_routes() -> dict:
    path = routes_path()
    sig = _file_sig(path)
    if sig is None:
        return {}
    if _ROUTES_CACHE["sig"] == sig:
        return dict(_ROUTES_CACHE["routes"])
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        routes = raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}
    _ROUTES_CACHE["sig"] = sig
    _ROUTES_CACHE["routes"] = dict(routes)
    return dict(routes)


def save_routes(routes: dict):
    config.config_dir().mkdir(parents=True, exist_ok=True)
    config.atomic_write_text(routes_path(), json.dumps(routes, indent=1))
    _ROUTES_CACHE["sig"] = _file_sig(routes_path())
    _ROUTES_CACHE["routes"] = dict(routes)


def set_route(service_id: str, relay_id: str):
    with config.STATE_LOCK:
        routes = load_routes()
        if relay_id:
            routes[service_id] = relay_id
        else:
            routes.pop(service_id, None)
        save_routes(routes)
    return routes


def healthy_relays():
    """User relays that aren't flagged dead by a recent health pass."""
    return [r for r in load_relays() if r.get("healthy") is not False]


def _canonical_region(region: str) -> str:
    r = (region or "").strip().upper()
    return "GB" if r == "UK" else r


def _region_ok(region: str, country: str) -> bool:
    """True when an exit country matches the relay's configured region."""
    region = (region or "").strip().upper()
    country = (country or "").strip().upper()
    if not country:
        return False
    if not region:
        return True
    if country == region:
        return True
    aliases = {"UK": "GB", "GB": "UK"}
    return aliases.get(region) == country


def health_pass(timeout: int = 20, log=None) -> list:
    """Check every user relay's exit; mark it healthy/dead with timestamps.
    Dead relays are skipped for routing until they pass again. -> results."""
    results = []
    updates = {}
    rows = load_relays()
    now = int(time.time())
    for r in rows:
        ok = False
        country = ""
        try:
            info = check_relay(r["url"], timeout=timeout)
            country = (info or {}).get("country") or ""
            ok = _region_ok(r.get("region") or "", country)
        except Exception:
            ok = False
        updates[r.get("id")] = {"healthy": bool(ok), "last_checked": now,
                                "country": country, "ok": bool(ok)}
        results.append({"id": r.get("id"), "healthy": ok, "country": country})
        if log:
            log.info("relay %s: %s" % (r.get("id"), "ok (%s)" % country if ok else "dead"))
    with config.STATE_LOCK:
        saved = load_relays()
        for r in saved:
            u = updates.get(r.get("id"))
            if not u:
                continue
            r["healthy"] = u["healthy"]
            r["last_checked"] = u["last_checked"]
            if u["ok"]:
                r["last_ok"] = now
                r["exit_country"] = u["country"]
            else:
                r["last_fail"] = now
        save_relays(saved)
    return results


def _env_proxy() -> str:
    return os.environ.get(GLOBAL_ENV, "").strip()


def route_proxy(service_id: str, log=None) -> ProxyRoute:
    """Choose a proxy route for a service and carry its trust with it.
    Priority: FTA_PROXY env -> explicit route -> user relay of the same region
    -> free public relay of the same region (when use_free_relays is on)."""
    env = _env_proxy()
    if env:
        return ProxyRoute(env, "user", trusted=True)
    if not service_id:
        return ProxyRoute()
    routes = load_routes()
    if service_id in routes:
        rid = routes.get(service_id) or ""
        if not rid:
            return ProxyRoute()
        r = get_relay(rid)
        return ProxyRoute(r["url"], "user", trusted=True) if r else ProxyRoute()
    svc = registry.get(service_id)
    if not svc or svc.access != "geo":
        return ProxyRoute()
    regions = {_canonical_region(x) for x in (svc.regions or [])}
    for r in healthy_relays():
        if _canonical_region(r.get("region")) in regions:
            return ProxyRoute(r.get("url"), "user", trusted=True)
    if config.settings().get("use_free_relays", False):
        try:
            from . import freeproxy
            url = freeproxy.pick(svc.regions, log=log)
            if url:
                return ProxyRoute(url, "free", trusted=False)
        except Exception:
            pass
    return ProxyRoute()


def resolve_proxy(service_id: str, log=None):
    """(kind, url) for a service: kind is 'user', 'free' or None."""
    return route_proxy(service_id, log=log).as_tuple()


def proxy_for_service(service_id: str):
    """Proxy URL for one service id (or None for a direct connection)."""
    return route_proxy(service_id).url or None


def uses_free_proxy(service_id: str) -> bool:
    """True when this service would go through a free public relay."""
    try:
        return route_proxy(service_id).kind == "free"
    except Exception:
        return False


def route_proxy_for_url(url: str, log=None) -> ProxyRoute:
    """Choose a proxy route for a link, carrying its trust with it."""
    env = _env_proxy()
    if env:
        return ProxyRoute(env, "user", trusted=True)
    try:
        svc = registry.match(url)
    except Exception:
        svc = None
    if not svc:
        return ProxyRoute()
    return route_proxy(svc.id, log=log)


def resolve_proxy_for_url(url: str):
    """(kind, url) for a link, chosen from the service the link belongs to."""
    return route_proxy_for_url(url).as_tuple()


def proxy_for_url(url: str):
    """Proxy URL for a link, chosen from the service the link belongs to."""
    return route_proxy_for_url(url).url or None


def is_free_proxy_url(url: str) -> bool:
    """Diagnostic helper: true when |url| is currently in the free relay cache.
    Credential decisions must use the ProxyRoute carried with the chosen proxy,
    never this cache lookup."""
    target = normalize_proxy(url)
    if not target:
        return False
    try:
        from . import freeproxy
        cache = freeproxy.load_cache()
    except Exception:
        return False
    for entry in cache.values():
        if not isinstance(entry, dict):
            continue
        for row in entry.get("proxies") or []:
            if isinstance(row, dict) and normalize_proxy(row.get("url") or "") == target:
                return True
    return False


def normalize_proxy(url: str) -> str:
    """requests-style proxy URL: socks5:// -> socks5h:// (resolve via the proxy)."""
    u = (url or "").strip()
    if u.lower().startswith("socks5://"):
        return "socks5h://" + u[len("socks5://"):]
    return u


def mask_proxy(url: str) -> str:
    """Hide credentials when printing a proxy URL."""
    import re
    return re.sub(r"(://)[^/@]+@", r"\1***@", url or "")


def benchmark_relay(url: str, timeout: int = 15) -> dict:
    """Time one relay's exit check. -> {'ok', 'latency', 'country', 'ip', 'error'}."""
    t0 = time.time()
    try:
        info = check_relay(url, timeout=timeout)
        out = {"ok": True, "latency": round(time.time() - t0, 2)}
        out.update(info or {})
        return out
    except Exception as ex:
        return {"ok": False, "latency": round(time.time() - t0, 2),
                "country": "", "ip": "", "error": str(ex)[:160]}


def benchmark_relays(relay_id: str = "", region: str = "", timeout: int = 15,
                     log=None) -> list:
    """Benchmark user relays (optionally one id or one region), save latency
    and health, return results sorted fastest-first."""
    rows = load_relays()
    want_region = _canonical_region(region)
    targets = []
    for r in rows:
        if relay_id and r.get("id") != relay_id:
            continue
        if want_region and _canonical_region(r.get("region")) != want_region:
            continue
        targets.append(r)
    results = []
    now = int(time.time())
    updates = {}
    for r in targets:
        res = benchmark_relay(r.get("url") or "", timeout=timeout)
        matched = bool(res.get("ok")) and _region_ok(
            r.get("region") or "", res.get("country") or "")
        err = res.get("error") or ""
        if res.get("ok") and not matched:
            err = "exit country %s does not match region %s" % (
                (res.get("country") or "unknown"), (r.get("region") or "unknown"))
        updates[r.get("id")] = {
            "healthy": matched, "last_checked": now,
            "latency": res.get("latency", 0), "latency_at": now,
            "ok": bool(res.get("ok")), "country": res.get("country") or "",
            "ip": res.get("ip") or "",
        }
        results.append({
            "id": r.get("id"), "region": r.get("region") or "",
            "url": r.get("url") or "", "ok": matched,
            "latency": res.get("latency", 0), "country": res.get("country") or "",
            "ip": res.get("ip") or "", "error": err,
        })
        if log:
            log.info("relay %s: %s in %.2fs%s" % (
                r.get("id"), "ok" if res.get("ok") else "failed",
                float(res.get("latency") or 0),
                (" (%s)" % res.get("country")) if res.get("country") else ""))
    if updates:
        with config.STATE_LOCK:
            saved = load_relays()
            for r in saved:
                u = updates.get(r.get("id"))
                if not u:
                    continue
                r["healthy"] = u["healthy"]
                r["last_checked"] = u["last_checked"]
                r["latency"] = u["latency"]
                r["latency_at"] = u["latency_at"]
                if u["ok"]:
                    r["last_ok"] = now
                    r["exit_country"] = u["country"]
                    r["exit_ip"] = u["ip"]
                else:
                    r["last_fail"] = now
            save_relays(saved)
    results.sort(key=lambda x: (0 if x["ok"] else 1, float(x["latency"] or 99)))
    return results


def pick_fastest(region: str, log=None):
    """Fastest working relay for |region|: user relays are benchmarked; if none
    work, the fastest cached free relay for that country is returned.
    -> {'kind', 'id', 'region', 'url', 'latency', 'country'} or None."""
    region = (region or "").strip().upper()
    if not region:
        return None
    canonical = _canonical_region(region)
    rows = [r for r in load_relays()
            if _canonical_region(r.get("region")) == canonical]
    if rows:
        results = benchmark_relays(region=region, log=log)
        ok = [r for r in results if r.get("ok")]
        if ok:
            best = ok[0]
            return {"kind": "user", "id": best["id"], "region": region,
                    "url": best["url"], "latency": best["latency"],
                    "country": best.get("country") or ""}
    try:
        from . import freeproxy
        cache = freeproxy.load_cache()
        now = time.time()
        cands = []
        for code in freeproxy.region_codes([region]):
            entry = cache.get(code) or {}
            if now - float(entry.get("checked") or 0) >= freeproxy.TTL:
                continue
            for row in (entry.get("proxies") or []):
                if isinstance(row, dict) and row.get("url") and freeproxy.now_ok(row):
                    cands.append({"kind": "free", "id": "", "region": region,
                                  "url": row["url"],
                                  "latency": float(row.get("latency") or 99),
                                  "country": code})
        if cands:
            best = min(cands, key=lambda x: x["latency"])
            return best
    except Exception:
        pass
    return None


def check_relay(url: str, timeout: int = 20) -> dict:
    """Ask the exit what country it is in (through |url|). -> {ip, country, region, city}"""
    from . import net
    u = normalize_proxy(url)
    raw = ""
    last = None
    for endpoint in ("https://ipinfo.io/json", "https://ipapi.co/json/"):
        try:
            raw = net._proxy_fetch_text(endpoint, u, timeout=timeout)
            data = json.loads(raw)
            if data.get("country") or data.get("country_code"):
                return {
                    "ip": data.get("ip") or "",
                    "country": (data.get("country") or data.get("country_code") or "").upper(),
                    "region": data.get("region") or data.get("region_code") or "",
                    "city": data.get("city") or "",
                }
        except Exception as ex:
            last = ex
            continue
    if isinstance(last, Exception):
        raise last
    raise ValueError("the exit check returned no country")
