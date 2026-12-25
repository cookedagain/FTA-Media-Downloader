"""Registry health sweep: live-verify the catalog in a background sweep.

Each service's home page is fetched (small read, short timeout) and given a
verdict:

  ok        home page answered
  blocked   answered with an HTTP error (geo wall, bot wall, 4xx/5xx)
  dead      DNS/connection failure (service gone or domain moved)

Results are stored on the service rows (status / checked_at) so the Services
tab and `fta services` can show what's actually alive. The sweep is polite:
small thread pool, tiny reads, one hit per host.
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import net, registry

VERDICTS = ("ok", "blocked", "dead", "unchecked")


def probe_url_for(svc) -> str:
    host = svc.hosts[0] if svc.hosts else ""
    if not host:
        return ""
    if host.startswith("api.") or host.startswith("cdn."):
        home = str(getattr(svc, "home", "") or "")
        if home.lower().startswith("http"):
            from urllib.parse import urlsplit
            home_host = urlsplit(home).hostname
            if home_host:
                host = home_host
    return "https://%s/" % host


def check_service(svc, timeout: int = 12, attempts: int = 2) -> dict:
    """One polite home-page check -> {id, verdict, detail, at}.

    Two attempts by default: single-shot checks under a parallel sweep cry
    wolf on transient DNS/timing hiccups."""
    url = probe_url_for(svc)
    out = {"id": svc.id, "verdict": "unchecked", "detail": "", "at": int(time.time())}
    if not url:
        out["verdict"], out["detail"] = "dead", "no host to check"
        return out
    last = ""
    for attempt in range(max(1, attempts)):
        if attempt:
            time.sleep(2)
        try:
            _final, status, _body = net.request_bytes(
                url, timeout=timeout, max_bytes=4096,
                headers={"Accept": "text/html,*/*;q=0.8"})
            if 200 <= status < 400:
                out["verdict"] = "ok"
                out["detail"] = ""
                return out
            out["verdict"] = "blocked"
            out["detail"] = "HTTP %s" % status
            return out  # HTTP errors are answers, not hiccups - no retry
        except net.HttpError as ex:
            out["verdict"] = "blocked"
            out["detail"] = "HTTP %s" % ex.status
            return out
        except Exception as ex:
            last = str(ex)[:100]
    out["verdict"] = "dead"
    out["detail"] = last
    return out


def sweep(services=None, workers: int = 8, timeout: int = 12,
          progress=None, log=None, store: bool = True, stop_event=None) -> list:
    """Check many services (default: the whole registry) with a small pool.
    Returns the result list; optionally stores verdicts on the registry.
    |stop_event| (threading.Event) stops scheduling remaining checks."""
    svcs = list(services) if services is not None else registry.all_services()
    results = []
    lock = threading.Lock()
    done = [0]

    def one(svc):
        if stop_event is not None and stop_event.is_set():
            return None
        r = check_service(svc, timeout=timeout)
        with lock:
            if stop_event is not None and stop_event.is_set():
                return None
            results.append(r)
            done[0] += 1
            n = done[0]
        if progress:
            try:
                progress(r, n, len(svcs))
            except Exception:
                pass
        return r

    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futures = [ex.submit(one, s) for s in svcs]
        for fut in futures:
            if stop_event is not None and stop_event.is_set():
                fut.cancel()
        for fut in futures:
            try:
                fut.result()
            except Exception:
                pass
    if store and results:
        registry.set_statuses(results)
    if log:
        counts = {}
        for r in results:
            counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
        log.info("health sweep: %s of %d checked -> %s" % (
            len(results), len(svcs),
            ", ".join("%s=%d" % kv for kv in sorted(counts.items()))))
    return results


def summary(results: list) -> dict:
    counts = {}
    for r in results:
        counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
    return counts


def dead_services() -> list:
    return [s for s in registry.all_services() if s.status == "dead"]


def config_note() -> str:
    return "verdicts live in data/service_status.json (overlay; Tools > Services tab)"
