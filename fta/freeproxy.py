"""Free public relays: discover, test and cache public HTTP/SOCKS5 proxies
whose exit country matches a geo-gated service's region.

Free proxies are best-effort: availability varies, latency can be high, and
they are operated by third parties. FTA therefore
  - only routes geo-gated services through them (split tunnel), and
  - never sends the user's cookie files through a free relay (the pipeline
    drops cookies when a free relay is chosen).
Users who want reliability can add their own relay (fta relay add ...), which
always takes priority.

Working proxies are cached per country in data/free_relays.json:
  {"GB": {"checked": 1797..., "proxies": [{"url": ..., "latency": 1.2}]}}
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import random
import threading
import time

from . import config

# Public plain-text lists of free proxies (ip:port lines, or scheme://ip:port)
SOURCES = [
    ("http", "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/http.txt"),
    ("socks5", "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/socks5.txt"),
    ("http", "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/http.txt"),
    ("socks5", "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/socks5.txt"),
    ("http", "https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/protocols/http/data.txt"),
    ("http", "https://api.proxyscrape.com/v4/free-proxy-list/get?request=display_proxies&protocol=http&proxy_format=ipport&format=text"),
]

TTL = 6 * 3600                 # a cached proxy's test result is trusted this long
RETRY_AGE = 20 * 60            # re-discover if the pool is empty and older than this
MAX_CANDIDATES = 520           # candidates tested per discovery
MAX_KEEP = 8                   # working proxies kept per country
WORKERS = 64
TEST_TIMEOUT = 4.0
CHECK_URL = "https://www.cloudflare.com/cdn-cgi/trace"

REGION_CODES = {"UK": "GB", "GB": "GB", "IE": "IE", "US": "US", "CA": "CA",
                "AU": "AU", "NZ": "NZ"}

_lock = threading.Lock()
_inflight = {}


def region_codes(regions) -> list:
    out = []
    for r in regions or []:
        c = REGION_CODES.get(str(r).upper(), str(r).upper())
        if c and c not in out and len(c) == 2:
            out.append(c)
    return out


def cache_path():
    return config.data_dir() / "free_relays.json"


def load_cache() -> dict:
    try:
        raw = json.loads(cache_path().read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def save_cache(cache: dict):
    config.atomic_write_text(cache_path(), json.dumps(cache, indent=1))


def parse_proxy_line(line: str, default_scheme: str = "http"):
    """'192.0.2.10:8080' or 'http://192.0.2.10:8080' -> 'http://192.0.2.10:8080' (or None)."""
    s = (line or "").strip()
    if not s or s.startswith("#"):
        return None
    if "://" in s:
        scheme, rest = s.split("://", 1)
        scheme = scheme.lower()
        if scheme not in ("http", "https", "socks4", "socks5", "socks5h"):
            return None
    else:
        scheme, rest = default_scheme, s
    rest = rest.split("/", 1)[0]
    host, _, port = rest.rpartition(":")
    if not host or not port.isdigit():
        return None
    p = int(port)
    if not (1 <= p <= 65535):
        return None
    ip = host.strip()
    if not ip or " " in ip:
        return None
    return "%s://%s:%d" % (scheme, ip, p)


def _test_proxy(url: str, timeout: float = TEST_TIMEOUT):
    """Ask Cloudflare's trace through |url| which country it exits in (over HTTPS,
    so HTTP-only proxies that cannot tunnel are rejected too).
    -> {'url', 'country', 'latency'} or None."""
    from . import net
    requests = net._proxy_libs()
    u = net._normalize_proxy(url)
    t0 = time.time()
    try:
        r = requests.get(CHECK_URL, proxies={"http": u, "https": u},
                         timeout=timeout, verify=True)
        text = r.text
    except Exception:
        return None
    kv = {}
    for line in text.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            kv[k.strip()] = v.strip()
    cc = (kv.get("loc") or "").upper()
    if not cc or len(cc) != 2:
        return None
    return {"url": url, "country": cc, "latency": round(time.time() - t0, 2)}


def collect_candidates(limit: int = MAX_CANDIDATES) -> list:
    """Fresh candidate proxy URLs gathered from the public lists (interleaved)."""
    from . import net
    lists = []
    for scheme, src in SOURCES:
        try:
            text = net.fetch_text(src, timeout=15)
        except Exception:
            continue
        rows = []
        for line in text.splitlines():
            p = parse_proxy_line(line, scheme)
            if p and p not in rows:
                rows.append(p)
            if len(rows) >= 120:
                break
        if rows:
            lists.append(rows)
    out = []
    i = 0
    while len(out) < limit and any(i < len(l) for l in lists):
        for l in lists:
            if i < len(l):
                p = l[i]
                if p not in out:
                    out.append(p)
                if len(out) >= limit:
                    break
        i += 1
    random.shuffle(out)
    return out


def discover(codes: list, candidates: int = MAX_CANDIDATES, log=None) -> dict:
    """Find and test free proxies exiting in |codes| (e.g. ['GB']).
    Returns {code: [proxy entries]} and updates the cache."""
    codes = [c.upper() for c in codes if c]
    if not codes:
        return {}
    if log:
        log.info("looking for free relays exiting in %s ..." % ",".join(codes))
    cands = collect_candidates(candidates)
    if log:
        log.info("testing %d free proxy candidates" % len(cands))
    found = {c: [] for c in codes}
    if not cands:
        return found
    with cf.ThreadPoolExecutor(max_workers=WORKERS) as ex:
        for res in ex.map(_test_proxy, cands):
            if not res:
                continue
            cc = res["country"]
            if cc in found:
                found[cc].append(res)
    now = time.time()
    with _lock:
        cache = load_cache()
        for c in codes:
            rows = sorted(found.get(c) or [], key=lambda r: r.get("latency", 99))
            if rows:
                cache[c] = {"checked": now, "proxies": rows[:MAX_KEEP]}
            else:
                cache[c] = {"checked": now, "proxies": []}
        save_cache(cache)
    for c in codes:
        if log:
            log.info("free relays for %s: %d working" % (c, len(found.get(c) or [])))
    return found


def _entry_checked(entry) -> float:
    if not isinstance(entry, dict):
        return 0.0
    try:
        return float(entry.get("checked") or 0)
    except (TypeError, ValueError):
        return 0.0


def _entry_rows(entry) -> list:
    if not isinstance(entry, dict):
        return []
    rows = entry.get("proxies")
    return rows if isinstance(rows, list) else []


def prune_expired(max_age: float = 0) -> int:
    """Drop empty pool entries older than RETRY_AGE (or max_age) so dead regions
    are rediscovered instead of served stale empties. Returns pruned count."""
    limit = float(max_age or RETRY_AGE * 3)
    now = time.time()
    pruned = 0
    with _lock:
        cache = load_cache()
        for code in list(cache.keys()):
            entry = cache.get(code) or {}
            if not isinstance(entry, dict):
                continue
            rows = _entry_rows(entry)
            if not rows and (now - _entry_checked(entry)) > limit:
                cache.pop(code, None)
                pruned += 1
        if pruned:
            save_cache(cache)
    return pruned


def _get_code_entries(code: str):
    cache = load_cache()
    entry = cache.get(code) or {}
    if not isinstance(entry, dict):
        entry = {}
    age = time.time() - _entry_checked(entry)
    rows = [r for r in _entry_rows(entry)
            if now_ok(r) and age < TTL]
    return entry, rows


def now_ok(row) -> bool:
    return bool(isinstance(row, dict) and row.get("url"))


def pick(regions, log=None):
    """A working free proxy URL exiting in one of |regions| (or None).
    Discovers on demand when nothing fresh is cached."""
    codes = region_codes(regions)
    if not codes:
        return None
    prune_expired()
    # stale-or-empty check (avoid duplicate discovery when several threads ask)
    need = []
    for code in codes:
        entry, rows = _get_code_entries(code)
        if rows:
            return rows[0]["url"]
        if time.time() - _entry_checked(entry) >= RETRY_AGE:
            need.append(code)
    if not need:
        return None
    with _lock:
        ev = _inflight.get(need[0])
        if ev is None:
            ev = threading.Event()
            _inflight[need[0]] = ev
            owner = True
        else:
            owner = False
    if not owner:
        ev.wait(60)
        for code in codes:
            _entry, rows = _get_code_entries(code)
            if rows:
                return rows[0]["url"]
        return None
    try:
        found = discover(need, log=log)
    finally:
        with _lock:
            _inflight.pop(need[0], None)
        ev.set()
    for code in codes:
        rows = (found.get(code) or [])
        if rows:
            return rows[0]["url"]
    return None


def _normalized(url) -> str:
    """Compare proxy URLs after the socks5 -> socks5h request normalization."""
    s = str(url or "").strip()
    if s.lower().startswith("socks5://"):
        return "socks5h://" + s[len("socks5://"):]
    return s


def report_failure(url: str):
    """Drop a proxy that just failed so the next pick uses another one."""
    if not url:
        return
    target = _normalized(url)
    with _lock:
        cache = load_cache()
        changed = False
        for code, entry in cache.items():
            if not isinstance(entry, dict):
                continue
            rows = entry.get("proxies") or []
            keep = [r for r in rows
                    if not (isinstance(r, dict) and _normalized(r.get("url")) == target)]
            if len(keep) != len(rows):
                entry["proxies"] = keep
                changed = True
        if changed:
            save_cache(cache)


def scan(region: str, log=None) -> dict:
    """Discover + show working free proxies for a region name or code."""
    code = REGION_CODES.get(region.upper(), region.upper())
    found = discover([code], log=log)
    return {code: found.get(code) or []}


def pool(code: str) -> list:
    """Currently cached working URLs for a country code."""
    _entry, rows = _get_code_entries(code.upper())
    return [r["url"] for r in rows]
