"""Per-service cookie files.

Some services only serve full titles to a signed-in session. FTA accepts the
user's own browser cookies in Netscape format at config/cookies/<service-id>.txt
(service id as shown in the Services tab, e.g. disneyplus).

This module imports them from:
  - a cookies.txt export (Netscape format, tabs),
  - a raw "name=value; name2=value2" Cookie header string,
  - "Set-Cookie: name=value; ..." lines pasted from dev tools.
Cookies are filtered to the service's hosts when a filter matches; a raw
name=value string needs a domain (defaults to the service's first host).
"""
from __future__ import annotations

import re
import time
from pathlib import Path

from . import config, registry

NETSCAPE_HEADER = ("# Netscape HTTP Cookie File\n"
                   "# Imported by FTA - keep this file private\n")
_SAFE_ID_RX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def cookies_dir() -> Path:
    return config.config_dir() / "cookies"


def cookie_path(service_id: str) -> Path:
    sid = str(service_id or "").strip()
    if not _SAFE_ID_RX.match(sid) or ".." in sid:
        sid = "_invalid_"
    return cookies_dir() / ("%s.txt" % sid)


def service_hosts(service_id: str) -> list:
    svc = registry.get(service_id)
    if not svc:
        return []
    out = []
    for h in svc.hosts:
        h = (h or "").lower().lstrip(".")
        if h.startswith("www."):
            h = h[4:]
        if h and "/" not in h and h not in out:
            out.append(h)
    return out


def _domain_matches(domain: str, hosts: list) -> bool:
    d = (domain or "").lower().lstrip(".")
    for h in hosts:
        if d == h or d.endswith("." + h) or h.endswith("." + d):
            return True
    return False


def parse_netscape_rows(text: str) -> list:
    """Tab-separated Netscape cookie rows (7 fields) with matching domains."""
    rows = []
    for line in (text or "").splitlines():
        if not line.strip() or line.startswith("#"):
            # HttpOnly cookies use a '#HttpOnly_' prefix
            if line.startswith("#HttpOnly_"):
                line = line[len("#HttpOnly_"):]
            else:
                continue
        parts = line.rstrip("\r\n").split("\t")
        if len(parts) >= 7:
            rows.append(parts[:7])
    return rows


def netscape_line(domain: str, name: str, value: str, path: str = "/",
                  secure: bool = True, expires: int = 0) -> str:
    d = (domain or "").strip()
    include_sub = "TRUE" if d.startswith(".") else "FALSE"
    return "\t".join([d, include_sub, path or "/", "TRUE" if secure else "FALSE",
                      str(int(expires or 0)), name, (value or "").replace("\t", " ")])


def parse_cookie_string(text: str) -> list:
    """'a=b; c=d' -> [('a','b'), ('c','d')] (ignores attributes like Path)."""
    out = []
    for part in (text or "").split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, val = part.split("=", 1)
        name = name.strip()
        low = name.lower()
        if not name or low in ("path", "domain", "expires", "max-age", "samesite",
                               "secure", "httponly", "priority"):
            continue
        out.append((name, val.strip()))
    return out


def parse_set_cookie_lines(text: str) -> list:
    """'Set-Cookie: name=value; Path=/; ...' lines -> [(name, value, attrs)]"""
    out = []
    for line in (text or "").splitlines():
        line = line.strip()
        if line.lower().startswith("set-cookie:"):
            line = line.split(":", 1)[1].strip()
        if not line or "=" not in line:
            continue
        if ":" in line.split("=", 1)[0]:
            continue  # another header line such as Cookie: session=abc
        parts = [p.strip() for p in line.split(";") if p.strip()]
        name, val = parts[0].split("=", 1)
        if not name.strip():
            continue
        attrs = {}
        for p in parts[1:]:
            if "=" in p:
                k, v = p.split("=", 1)
                attrs[k.strip().lower()] = v.strip()
            else:
                attrs[p.strip().lower()] = True
        out.append((name.strip(), val.strip(), attrs))
    return out


def import_text(service_id: str, text: str, domain: str = "") -> dict:
    """Import cookies for one service from any supported text form.
    Returns {'ok': True, 'written': n, 'path': ..., 'skipped': n}."""
    svc = registry.get(service_id)
    if not svc:
        return {"ok": False, "error": "unknown service id: %s" % service_id}
    text = text or ""
    hosts = service_hosts(service_id)
    rows = parse_netscape_rows(text)
    written = skipped = 0
    lines = []
    if rows:
        for r in rows:
            dom = r[0]
            if hosts and not _domain_matches(dom, hosts):
                skipped += 1
                continue
            lines.append("\t".join(r))
        if not lines and hosts:
            # nothing matched the service host: keep everything (user knows best)
            lines = ["\t".join(r) for r in rows]
            skipped = 0
    else:
        sc = parse_set_cookie_lines(text) if "set-cookie:" in text.lower() else []
        if sc:
            for name, val, attrs in sc:
                raw_dom = (attrs.get("domain") or domain
                           or (hosts[0] if hosts else "localhost"))
                dom = "." + str(raw_dom).strip().lstrip(".")
                if hosts and not _domain_matches(dom, hosts):
                    skipped += 1
                    continue
                path = attrs.get("path") or "/"
                exp = 0
                if attrs.get("max-age"):
                    try:
                        exp = int(time.time()) + int(attrs["max-age"])
                    except ValueError:
                        exp = 0
                secure = "secure" in attrs
                lines.append(netscape_line(dom, name, val, path=path, secure=secure, expires=exp))
                written += 1
            if not lines:
                return {"ok": False, "skipped": skipped,
                        "error": "no Set-Cookie entries matched %s" % service_id}
        else:
            pairs = parse_cookie_string(text)
            host = domain or (hosts[0] if hosts else "")
            if not host:
                return {"ok": False, "error": "no domain for these cookies - pass the service's domain"}
            if not host.startswith("."):
                host = "." + host
            for name, val in pairs:
                lines.append(netscape_line(host, name, val))
                written += 1
            if not pairs:
                return {"ok": False, "error": "no cookies found in that text"}
    content = NETSCAPE_HEADER + "\n".join(lines) + "\n"
    cookies_dir().mkdir(parents=True, exist_ok=True)
    path = cookie_path(service_id)
    config.atomic_write_text(path, content)
    return {"ok": True, "written": written or len(lines), "skipped": skipped,
            "path": str(path), "service": svc.name}


def import_file(service_id: str, path, domain: str = "") -> dict:
    try:
        text = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    except OSError as ex:
        return {"ok": False, "error": "couldn't read %s (%s)" % (path, ex)}
    return import_text(service_id, text, domain=domain)


def remove(service_id: str) -> bool:
    p = cookie_path(service_id)
    try:
        p.unlink()
        return True
    except OSError:
        return False


def status() -> list:
    """[{'service', 'name', 'path', 'cookies', 'mtime'}] for saved cookie files."""
    out = []
    d = cookies_dir()
    if not d.is_dir():
        return out
    for f in sorted(d.glob("*.txt")):
        sid = f.stem
        svc = registry.get(sid)
        try:
            rows = parse_netscape_rows(f.read_text(encoding="utf-8", errors="replace"))
            mtime = f.stat().st_mtime
        except OSError:
            rows, mtime = [], 0
        out.append({"service": sid, "name": svc.name if svc else sid,
                    "path": str(f), "cookies": len(rows), "mtime": mtime})
    return out


def file_for(service_id: str) -> str:
    p = cookie_path(service_id)
    return str(p) if p.is_file() else ""


# Services where a redirect to the sign-in page is an easy expiry signal,
# and the page worth requesting for the check.
CHECK_URLS = {
    "netflix": ("https://www.netflix.com/browse", ("/login", "/signin")),
    "disneyplus": ("https://www.disneyplus.com/", ("/login",)),
    "stan": ("https://www.stan.com.au/", ("/login", "/signin")),
    "binge": ("https://binge.com.au/", ("/login", "/signin")),
    "kayo": ("https://kayosports.com.au/", ("/login", "/signin")),
    "sbs-ondemand": ("https://www.sbs.com.au/ondemand/", ("/login", "/signin")),
    "tvnz": ("https://www.tvnz.co.nz/", ("/login", "/signin")),
    "10play": ("https://10.com.au/", ("/login", "/signin")),
    "skyopen": ("https://skyopen.co.nz/", ("/login", "/signin")),
    "foxtelnow": ("https://www.foxtel.com.au/now/", ("/login", "/signin")),
}


def check(service_id: str, timeout: int = 25) -> dict:
    """Check a saved session: cookies for most services, localStorage JWTs for 10 Play.
    -> {'ok', 'expired', 'sent', 'status', 'final', 'message'}"""
    from . import net
    if service_id == "10play":
        from . import tenplay_auth
        if not tenplay_auth.session_exists():
            return {"ok": False, "expired": False, "sent": 0,
                    "message": "no 10 Play session - sign in to 10.com.au in "
                               "Firefox, then import the session"}
        token = tenplay_auth.access_token()
        if token:
            return {"ok": True, "expired": False, "sent": 1,
                    "message": "10 Play session is saved and ready"}
        return {"ok": False, "expired": True, "sent": 0,
                "message": "the saved 10 Play session could not be refreshed - "
                           "sign in again and re-import it"}
    svc = registry.get(service_id)
    if not svc:
        return {"ok": False, "expired": False, "sent": 0,
                "message": "unknown service id: %s" % service_id}
    path = cookie_path(service_id)
    if not path.is_file():
        return {"ok": False, "expired": False, "sent": 0,
                "message": "no cookie file for %s - import cookies first "
                           "(Tools > Import cookies, or: fta cookies from-browser %s)"
                           % (svc.name, service_id)}
    try:
        rows = parse_netscape_rows(path.read_text(encoding="utf-8", errors="replace"))
    except OSError as ex:
        return {"ok": False, "expired": False, "sent": 0,
                "message": "couldn't read the cookie file: %s" % ex}
    hosts = service_hosts(service_id)
    matched = [r for r in rows if _domain_matches(r[0], hosts)]
    if not matched:
        return {"ok": False, "expired": False, "sent": 0,
                "message": ("cookie file has %d cookies but none match %s - re-import them"
                            % (len(rows), ", ".join(hosts) or service_id))}
    url, login_hints = CHECK_URLS.get(service_id,
                                      (svc.home, ("/login", "/signin")))
    if not url:
        return {"ok": True, "expired": False, "sent": len(matched),
                "message": "cookie file has %d cookies matching %s" % (len(matched), svc.name)}
    cookie_header = "; ".join("%s=%s" % (r[5], r[6]) for r in matched)
    try:
        # never send the session cookie through a free public relay
        final, status, _body = net.request_bytes(
            url, headers={"Cookie": cookie_header}, timeout=timeout,
            allow_free=False)
    except Exception as ex:
        return {"ok": False, "expired": False, "sent": len(matched),
                "message": ("saved cookies present (%d) but the check request failed: %s"
                            % (len(matched), str(ex)[:120]))}
    from urllib.parse import urlsplit
    path = urlsplit(final or url).path.lower()
    segments = [seg for seg in path.split("/") if seg]
    expired = any(h.strip("/").lower() in segments for h in login_hints)
    if expired:
        return {"ok": False, "expired": True, "sent": len(matched), "status": status,
                "final": final,
                "message": ("session looks expired - %s redirected to its sign-in page; "
                            "re-import your cookies" % svc.name)}
    host = net.host_of(final or url)
    return {"ok": True, "expired": False, "sent": len(matched), "status": status,
            "final": final,
            "message": ("session cookie sent (%d cookies) - %s answered %s; if the site "
                        "still shows you signed out, re-import the cookies"
                        % (len(matched), host, status))}
