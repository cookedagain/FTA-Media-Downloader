"""HTTP helpers for FTA.

Small, dependency-free: urllib with a browser User-Agent, SSL fallback,
tolerant of servers that drop the connection mid-page (IncompleteRead partial
bytes are kept) and optional per-service cookie jars (Netscape cookie files).
"""
from __future__ import annotations

import http.client
import http.cookiejar
import json
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def _certifi_cafile():
    try:
        from . import config
        libs = config.libs_dir()
        if libs.is_dir():
            import sys
            if str(libs) not in sys.path:
                sys.path.insert(0, str(libs))
        import certifi
        return certifi.where()
    except Exception:
        return None


class HttpError(Exception):
    def __init__(self, status, url, body=b""):
        super().__init__("HTTP %s for %s" % (status, url))
        self.status = status
        self.url = url
        self.body = body


def _ssl_context():
    """TLS verification is always on (verified CA bundle, hostname checked)."""
    return ssl.create_default_context(cafile=_certifi_cafile())


def make_headers(headers=None, referer=None):
    h = {
        "User-Agent": DEFAULT_UA,
        "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-AU,en;q=0.9,en-US;q=0.8",
        "Accept-Encoding": "gzip, deflate",
    }
    if referer:
        h["Referer"] = referer
    if headers:
        h.update(headers)
    return h


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Drop user-supplied credentials before a redirect to another host."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and host_of(newurl) != host_of(req.full_url):
            for h in ("cookie", "authorization", "proxy-authorization"):
                for container in (new.headers, new.unredirected_hdrs):
                    for k in list(container):
                        if k.lower() == h:
                            container.pop(k, None)
        return new


def build_opener(cookie_file=None):
    handlers = [urllib.request.HTTPSHandler(context=_ssl_context()),
                _SafeRedirectHandler()]
    if cookie_file:
        try:
            jar = http.cookiejar.MozillaCookieJar(str(cookie_file))
            jar.load(ignore_discard=True, ignore_expires=True)
            handlers.append(urllib.request.HTTPCookieProcessor(jar))
        except (OSError, http.cookiejar.LoadError):
            pass
    return urllib.request.build_opener(*handlers)


def _decode_body(raw, headers):
    enc = (headers.get("Content-Encoding") or "").lower() if headers else ""
    if enc in ("gzip", "x-gzip"):
        try:
            import zlib
            return zlib.decompress(raw, 16 + zlib.MAX_WBITS)
        except Exception:
            return raw
    if enc == "deflate":
        import zlib
        for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
            try:
                return zlib.decompress(raw, wbits)
            except Exception:
                pass
        return raw
    return raw


# Login cookies and auth headers must never be sent through a third-party
# free public relay. User-added relays (and FTA_PROXY) are explicitly
# configured by the user and are treated as trusted; free relays are not.
CREDENTIAL_HEADER_RX = re.compile(
    r"(?i)(cookie|authorization|auth|token|session|secret|api[-_]?key|credential)")


def strip_credentials(headers):
    """Return a copy of |headers| without login cookies or auth headers."""
    if not headers:
        return {}
    return {k: v for k, v in headers.items()
            if not CREDENTIAL_HEADER_RX.search(str(k))}


def _proxy_route(url):
    """ProxyRoute carried with the chosen proxy (trust included)."""
    try:
        from . import relay
        kind, purl = relay.resolve_proxy_for_url(url)
        return relay.route_from_tuple(kind, purl)
    except Exception:
        return None


def _proxy_for(url):
    """The relay proxy URL to use for this request, or None (direct)."""
    route = _proxy_route(url)
    return route.url if route else ""


def _proxy_libs():
    """Import requests (vendored under libs/) with SOCKS support, quiet warnings."""
    import sys
    from . import config
    libs = config.libs_dir()
    if libs.is_dir() and str(libs) not in sys.path:
        sys.path.insert(0, str(libs))
    import requests  # vendored under libs/
    try:
        import urllib3
        urllib3.disable_warnings()
    except Exception:
        pass
    return requests


def _normalize_proxy(proxy: str) -> str:
    p = (proxy or "").strip()
    if p.lower().startswith("socks5://"):
        return "socks5h://" + p[len("socks5://"):]
    return p


def _proxy_fetch_text(url: str, proxy: str, timeout: int = 20) -> str:
    """GET a text URL through a specific proxy (requests + PySocks from libs/)."""
    requests = _proxy_libs()
    proxy = _normalize_proxy(proxy)
    proxies = {"http": proxy, "https": proxy}
    r = requests.get(url, proxies=proxies, timeout=timeout, verify=True)
    return r.text


def _report_dead_proxy(proxy):
    """If this proxy came from the free-relay pool, drop it from the cache."""
    try:
        from . import freeproxy
        freeproxy.report_failure(proxy)
    except Exception:
        pass


def _proxy_request(url, req_headers, data, method, timeout, proxy):
    """One request through an HTTP/SOCKS proxy via requests (libs/), tolerant of
    partial bodies. Redirects are followed manually so credentials are stripped
    when a redirect changes host and TLS verification is always on.
    Returns (final_url, status, bytes)."""
    requests = _proxy_libs()
    proxy = _normalize_proxy(proxy)
    proxies = {"http": proxy, "https": proxy}
    current = url
    headers = dict(req_headers or {})
    verb = method or ("POST" if data is not None else "GET")
    payload = data
    for _hop in range(8):
        try:
            r = requests.request(verb, current, headers=headers, data=payload,
                                 proxies=proxies, timeout=timeout, verify=True,
                                 stream=True, allow_redirects=False)
        except Exception:
            _report_dead_proxy(proxy)
            raise
        try:
            status = r.status_code
            if status in (301, 302, 303, 307, 308):
                loc = (getattr(r, "headers", None) or {}).get("Location")
                if loc:
                    nxt = urllib.parse.urljoin(current, loc)
                    if host_of(nxt) != host_of(current):
                        headers = strip_credentials(headers)
                    if status == 303 or (status in (301, 302)
                                         and verb.upper() not in ("GET", "HEAD")):
                        verb, payload = "GET", None
                    current = nxt
                    continue
            if status >= 400:
                body = r.content or b""
                if status in (407, 502, 503, 504):
                    _report_dead_proxy(proxy)
                raise HttpError(status, current, body)
            chunks = []
            got = 0
            try:
                for chunk in r.iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    chunks.append(chunk)
                    got += len(chunk)
                    if got >= 2_500_000:
                        break
            except Exception:
                pass  # keep whatever arrived (dropped transfers are common on big pages)
            return r.url or current, status, b"".join(chunks)
        finally:
            try:
                r.close()
            except Exception:
                pass
    raise HttpError(310, url, b"too many redirects")


def request_bytes(url, headers=None, data=None, method=None, timeout=25,
                  referer=None, cookie_file=None, max_bytes=None,
                  direct=False, allow_free=True):
    """Fetch a URL, returning (final_url, status, bytes).

    Raises HttpError on HTTP 4xx/5xx; other network errors propagate.
    IncompleteRead is tolerated: whatever arrived is returned.
    Geo-gated services are sent through their region relay when one is set
    (see fta.relay); everything else connects directly. `direct=True`
    skips relay routing for this request (a resolver that wants to try
    the direct connection before falling back to a relay). Free public
    relays never receive login cookies or auth headers; `allow_free=False`
    bypasses a free relay for credentialed requests such as cookie checks.
    """
    req_headers = make_headers(headers, referer=referer)
    if data is not None and "Content-Type" not in req_headers and isinstance(data, (dict, list)):
        data = json.dumps(data).encode("utf-8")
        req_headers["Content-Type"] = "application/json"
    elif isinstance(data, str):
        data = data.encode("utf-8")
    route = None if direct else _proxy_route(url)
    proxy = route.url if route else ""
    if proxy and not route.trusted:
        if not allow_free:
            proxy = None
        else:
            req_headers = strip_credentials(req_headers)
            cookie_file = None
    if proxy:
        final, status, raw = _proxy_request(url, req_headers, data, method, timeout, proxy)
        if max_bytes:
            raw = raw[:max_bytes]
        return final, status, raw
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    opener = build_opener(cookie_file)
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(max_bytes) if max_bytes else resp.read()
            raw = _decode_body(raw, resp.headers)
            return resp.geturl(), getattr(resp, "status", 200), raw
    except urllib.error.HTTPError as e:
        try:
            body = e.read()
        except Exception:
            body = b""
        raise HttpError(e.code, url, body) from None
    except http.client.IncompleteRead as e:
        partial = e.partial or b""
        return url, 200, partial


def fetch_bytes(url, **kw):
    return request_bytes(url, **kw)[2]


def fetch_text(url, encoding="utf-8", **kw):
    raw = request_bytes(url, **kw)[2]
    return raw.decode(encoding, "replace")


def fetch_json(url, **kw):
    return json.loads(fetch_text(url, **kw))


def urljoin(base, rel):
    return urllib.parse.urljoin(base, rel)


def host_of(url):
    try:
        return (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""
