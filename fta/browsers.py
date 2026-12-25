"""Import a service's cookies from the user's own browsers on this PC.

Reads (read-only, on a temp copy of the database), only when the user clicks
Import for a specific service:
  - Firefox-family: %APPDATA%/{Mozilla/Firefox,Waterfox,librewolf,
    Moonchild Productions/Pale Moon}/Profiles/*/cookies.sqlite
  - Chromium-family: User Data dirs of Chrome, Edge, Brave, Vivaldi and
    Chromium under %LOCALAPPDATA%, plus Opera/Opera GX under %APPDATA%
    (where the profile dir doubles as the User Data root)

Chromium-family cookie values are decrypted on Windows with the classic
DPAPI-protected master key (v10 blobs, AES-GCM). Modern v20 app-bound
encrypted cookies are not supported: they are skipped and reported, and the
user is told to use Firefox (cookies are read automatically) or paste/import
a cookies.txt manually. FTA never launches, debugs, injects into or modifies
a browser, and nothing leaves the machine.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

from . import cookies

# firefox-family first: its rows win the dedupe (plaintext beats nothing).
FIREFOX_FAMILY = ("firefox", "waterfox", "librewolf", "palemoon")
CHROMIUM_FAMILY = ("chrome", "edge", "brave", "opera", "vivaldi", "chromium")
BROWSERS = FIREFOX_FAMILY + CHROMIUM_FAMILY


def _appdata() -> Path:
    return Path(os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming"))


def _localappdata() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local"))


_FIREFOX_ROOTS = (
    ("firefox", _appdata() / "Mozilla" / "Firefox" / "Profiles"),
    ("waterfox", _appdata() / "Waterfox" / "Profiles"),
    ("librewolf", _appdata() / "librewolf" / "Profiles"),
    ("palemoon", _appdata() / "Moonchild Productions" / "Pale Moon" / "Profiles"),
)

_CHROMIUM_ROOTS = (
    ("chrome", _localappdata() / "Google" / "Chrome" / "User Data"),
    ("edge", _localappdata() / "Microsoft" / "Edge" / "User Data"),
    ("brave", _localappdata() / "BraveSoftware" / "Brave-Browser" / "User Data"),
    ("vivaldi", _localappdata() / "Vivaldi" / "User Data"),
    ("chromium", _localappdata() / "Chromium" / "User Data"),
    # Opera keeps its profile inside APPDATA with no "User Data" nesting:
    # the profile dir IS the root (holds Local State and Network/Cookies).
    ("opera", _appdata() / "Opera Software" / "Opera Stable"),
    ("opera", _appdata() / "Opera Software" / "Opera GX Stable"),
)


def _copy_db(src: Path, dst_dir: Path) -> Path:
    dst = dst_dir / ("db-" + src.name)
    shutil.copy2(src, dst)
    for suffix in ("-wal", "-shm"):
        side = Path(str(src) + suffix)
        if side.exists():
            try:
                shutil.copy2(side, Path(str(dst) + suffix))
            except OSError:
                pass
    return dst


def _firefox_dbs():
    """[(browser, cookies.sqlite path)] across the firefox-family browsers."""
    out = []
    for browser, root in _FIREFOX_ROOTS:
        if not root.is_dir():
            continue
        try:
            for prof in sorted(root.iterdir()):
                db = prof / "cookies.sqlite"
                if db.is_file():
                    out.append((browser, db))
        except OSError:
            continue
    return out


def _chromium_dbs():
    out = []
    seen = set()
    for browser, root in _CHROMIUM_ROOTS:
        if not root.is_dir():
            continue
        # Opera-style roots are their own profile dir.
        prof_dirs = [root]
        try:
            prof_dirs += [p for p in sorted(root.iterdir()) if p.is_dir()]
        except OSError:
            pass
        for prof in prof_dirs:
            for candidate in (prof / "Network" / "Cookies", prof / "Cookies"):
                if candidate.is_file() and str(candidate) not in seen:
                    seen.add(str(candidate))
                    out.append((browser, prof.name, candidate, root))
                    break
    return out


def read_firefox_hosts(hosts, db_path=None) -> list:
    """[(domain, name, value, path, secure, expires)] matching |hosts| from Firefox."""
    if db_path:
        dbs = [("firefox", Path(db_path))]
    else:
        dbs = _firefox_dbs()
    rows = []
    now = time.time()
    tmp = Path(tempfile.mkdtemp(prefix="fta-ff-"))
    try:
        for _browser, db in dbs:
            try:
                copy = _copy_db(db, tmp)
                con = sqlite3.connect(str(copy))
                cur = con.execute(
                    "SELECT host, name, value, path, expiry, isSecure, isHttpOnly FROM moz_cookies")
                for host, name, value, path, expiry, secure, httponly in cur.fetchall():
                    if hosts and not cookies._domain_matches(host, hosts):
                        continue
                    expiry = int(expiry or 0)
                    if expiry and expiry < now:
                        continue
                    rows.append((host, name, value or "", path or "/", bool(secure),
                                 expiry))
                con.close()
            except (OSError, sqlite3.Error):
                continue
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return rows


# ---------- Chromium decryption -------------------------------------------

def _dpapi_unprotect(data: bytes) -> bytes:
    """Windows DPAPI CryptUnprotectData (current user)."""
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = DATA_BLOB()
    ok = crypt32.CryptUnprotectData(ctypes.byref(blob_in), None, None, None, None, 0,
                                    ctypes.byref(blob_out))
    if not ok:
        raise OSError("DPAPI could not decrypt the browser key")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def _chromium_master_key(user_data_root: Path):
    """The 32-byte AES key Chrome/Edge use for v10 cookies (or None)."""
    try:
        state = json.loads((Path(user_data_root) / "Local State").read_text(encoding="utf-8"))
        enc = state.get("os_crypt", {}).get("encrypted_key")
        if not enc:
            return None
        import base64
        raw = base64.b64decode(enc)
        if raw.startswith(b"DPAPI"):
            raw = raw[5:]
        return _dpapi_unprotect(raw)
    except Exception:
        return None


def _decrypt_chromium(blob: bytes, key: bytes, host_key: str = "") -> str:
    """Decrypt one encrypted_value blob (v10 DPAPI-key AES-GCM, or legacy
    whole-blob DPAPI). v20 app-bound blobs are intentionally unsupported."""
    if not blob:
        return ""
    prefix = bytes(blob[:3])
    if prefix == b"v10":
        if not key or len(key) not in (16, 24, 32):
            raise ValueError("no Chromium cookie key")
        nonce, ct = blob[3:15], blob[15:]
        if len(ct) < 16:
            raise ValueError("short ciphertext")
        libs = None
        try:
            from . import config
            libs = config.libs_dir()
        except Exception:
            pass
        if libs and libs.is_dir() and str(libs) not in sys.path:
            sys.path.insert(0, str(libs))
        from Crypto.Cipher import AES
        data = AES.new(key, AES.MODE_GCM, nonce=nonce).decrypt_and_verify(ct[:-16], ct[-16:])
        # Chrome 130+ prefixes host-bound cookies with SHA256(host_key)
        if host_key and data[:32] == hashlib.sha256(host_key.encode("utf-8")).digest():
            data = data[32:]
        return data.decode("utf-8", "replace")
    if prefix == b"v20":
        return ""
    # legacy: whole blob is DPAPI-encrypted
    try:
        return _dpapi_unprotect(blob).decode("utf-8", "replace")
    except Exception:
        return ""


def _chromium_expires(expires_utc) -> int:
    try:
        v = int(expires_utc or 0)
    except (TypeError, ValueError):
        return 0
    if v <= 0:
        return 0
    unix = v / 1_000_000 - 11644473600
    return int(unix) if unix > 0 else 0


def read_chromium_hosts(hosts, db_path=None, root_dir=None, key=None,
                        stats=None) -> list:
    """[(domain, name, value, path, secure, expires)] matching |hosts| from a
    Chromium-family cookie DB (Chrome/Edge/Brave/Opera/Vivaldi/Chromium).

    When |stats| is a dict it gains:
      "v20"     count of matching v20 (app-bound, unsupported) rows skipped
      "in_use"  1 when the database couldn't be copied because the running
                browser holds it locked."""
    if db_path:
        dbs = [("chromium", Path(db_path).parent.name, Path(db_path), Path(root_dir) if root_dir else None)]
    else:
        dbs = _chromium_dbs()
    rows = []
    now = time.time()
    tmp = Path(tempfile.mkdtemp(prefix="fta-cr-"))
    try:
        for browser, _prof, db, root in dbs:
            try:
                copy = _copy_db(db, tmp)
            except OSError:
                if stats is not None:
                    stats["in_use"] = 1
                continue
            try:
                db_key = key if key is not None else (
                    _chromium_master_key(root) if root is not None else b"")
                con = sqlite3.connect(str(copy))
                try:
                    cur = con.execute(
                        "SELECT host_key, name, value, encrypted_value, path, expires_utc, "
                        "is_secure FROM cookies")
                    for host, name, value, enc, path, expires, secure in cur.fetchall():
                        if hosts and not cookies._domain_matches(host, hosts):
                            continue
                        exp = _chromium_expires(expires)
                        if exp and exp < now:
                            continue
                        plain = value or ""
                        if not plain and enc:
                            encb = bytes(enc)
                            try:
                                plain = _decrypt_chromium(encb, db_key or b"", host)
                            except Exception:
                                plain = ""
                            if (not plain and encb[:3] == b"v20"
                                    and stats is not None):
                                stats["v20"] = stats.get("v20", 0) + 1
                            if not plain:
                                continue
                        if not plain:
                            continue
                        rows.append((host, name, plain, path or "/", bool(secure),
                                     exp))
                finally:
                    con.close()
            except (OSError, sqlite3.Error):
                continue
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return rows


def _locked_reason(browser: str, n: int) -> str:
    name = browser.capitalize()
    many = "" if n == 1 else "s"
    return ("%s: %d matching cookie%s %s v20 app-bound encrypted and is not "
            "supported by this build"
            % (name, n, many, "is" if n == 1 else "are"))


def collect_for_service(service_id: str, browsers=None) -> dict:
    """Read matching cookies for a service from the local browsers.
    -> {'rows': [...], 'by_browser': {browser: n}, 'hosts': [...],
        'locked': {browser: n}, 'busy': [browser, ...]}
    'locked' counts matching v20 rows that are unsupported; 'busy' lists
    browsers whose cookie DB was locked by the running browser."""
    hosts = cookies.service_hosts(service_id)
    want = [b.lower() for b in (browsers or BROWSERS)]
    rows, by = [], {}
    locked, busy = {}, []
    seen = set()

    def add(browser, new_rows):
        n = 0
        now = time.time()
        for r in new_rows:
            expires = r[5] if len(r) > 5 else 0
            try:
                if expires and int(expires) < now:
                    continue
            except (TypeError, ValueError):
                pass
            key = (str(r[0]).lower(), r[1], r[3] or "/")
            if key in seen:
                continue
            seen.add(key)
            rows.append(r)
            n += 1
        if n:
            by[browser] = by.get(browser, 0) + n

    ff = [b for b in want if b in FIREFOX_FAMILY]
    if ff:
        for browser, db in _firefox_dbs():
            if browser in ff:
                add(browser, read_firefox_hosts(hosts, db_path=db))
    cr = [b for b in want if b in CHROMIUM_FAMILY]
    if cr:
        for browser, root in _CHROMIUM_ROOTS:
            if browser not in cr or not root.is_dir():
                continue
            stats = {}
            for b, _prof, db, r in _chromium_dbs():
                if b == browser and r == root:
                    add(browser, read_chromium_hosts(
                        hosts, db_path=db, root_dir=root, stats=stats))
            if stats.get("in_use") and browser not in busy:
                busy.append(browser)
            if stats.get("v20"):
                locked[browser] = locked.get(browser, 0) + stats.get("v20", 0)
    return {"rows": rows, "by_browser": by, "hosts": hosts,
            "locked": locked, "busy": busy}


def import_from_browser(service_id: str, browsers=None) -> dict:
    """Import the user's own cookies for |service_id| from local browsers into
    config/cookies/<service-id>.txt."""
    from . import registry
    svc = registry.get(service_id)
    if not svc:
        return {"ok": False, "error": "unknown service id: %s" % service_id}
    hosts = cookies.service_hosts(service_id)
    if not hosts:
        return {"ok": False, "error": "no hosts known for " + service_id}
    got = collect_for_service(service_id, browsers)
    rows = got["rows"]
    if not rows:
        locked = got.get("locked") or {}
        busy = got.get("busy") or []
        parts = []
        if busy:
            names = ", ".join(b.capitalize() for b in sorted(set(busy)))
            parts.append("%s is running and has its cookie database locked - "
                         "close %s and try again"
                         % (names, "/".join(b.lower() for b in sorted(set(busy)))))
        if locked:
            parts.extend(_locked_reason(b, n)
                         for b, n in sorted(locked.items()))
            parts.append("Use Firefox (its cookies are read automatically) or "
                         "paste cookies manually for %s (Tools > Import cookies, "
                         "or: fta cookies import %s <file>)"
                         % (svc.name, service_id))
        if not parts:
            parts.append("no %s cookies found in the local browsers - sign in "
                         "to %s in your browser first" % (svc.name, svc.name))
        else:
            parts.insert(0, "couldn't import %s cookies" % svc.name)
        parts = [parts[0]] + [p[0].upper() + p[1:] if p else p
                              for p in parts[1:]]
        return {"ok": False, "error": ". ".join(p.rstrip(".") for p in parts),
                "by_browser": {}, "locked": locked, "busy": busy}
    lines = []
    for host, name, value, path, secure, expires in rows:
        lines.append(cookies.netscape_line(host, name, value, path=path, secure=secure,
                                           expires=expires))
    res = cookies.import_text(service_id, "\n".join(lines), domain=hosts[0])
    res["by_browser"] = got["by_browser"]
    if res.get("ok"):
        res["written"] = len(rows)
    return res
