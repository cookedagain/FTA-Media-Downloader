"""Helpers for the simple/default FTA experience.

Kept separate from app.py so they can be unit-tested without Tk: popular
service tiles, plain-language status/status labels, friendly error mapping
and the optional desktop shortcut creator.
"""
from __future__ import annotations

import ctypes
import os
import sys
import uuid
from pathlib import Path

from .. import config, cookies, registry

# The common everyday services shown as big buttons on the Home tab.
POPULAR_SERVICE_IDS = (
    "abc-iview", "7plus", "9now", "sbs-ondemand", "10play",
    "tvnz", "threenow", "cbcgem", "plutotv", "xumo",
    "youtube", "abc-listen",
)


def popular_services() -> list:
    out = []
    for sid in POPULAR_SERVICE_IDS:
        svc = registry.get(sid)
        if svc is not None:
            out.append(svc)
    return out


def service_status(svc) -> str:
    """Short human status for a service tile ('Ready', 'Sign in', ...)."""
    if svc is None:
        return "Unavailable"
    if svc.id == "10play":
        # 10.com.au keeps JWTs in localStorage; a cookies.txt alone does not
        # mean the user can play member-gated titles.
        try:
            from .. import tenplay_auth
            if tenplay_auth.session_exists():
                return "Signed in"
        except Exception:
            pass
        return "Sign in"
    try:
        if cookies.file_for(svc.id):
            return "Signed in"
    except Exception:
        pass
    access = (getattr(svc, "access", "") or "").lower()
    if access == "signin":
        return "Sign in"
    if access == "geo":
        return "Region"
    if access == "restricted":
        return "Unavailable"
    if access == "preview":
        return "Previews"
    return "Ready"


def friendly_error(raw: str, service_name: str = "", service_id: str = "") -> dict:
    """Turn a raw resolver/engine error into a plain message plus an action.

    Returns {'message', 'action', 'service_id'} where action is one of
    'signin', 'region', 'retry' or 'none'.
    """
    text = str(raw or "")
    low = text.lower()
    name = str(service_name or "This service").strip() or "This service"
    if any(k in low for k in (
            "login required", "sign in", "sign-in", "unauthorized",
            "http 401", "http error 401", "session expired", "invalid session",
            "no session", "signed in", "signed-in", "cookie",
            "not logged in", "authentication", "account required",
            "needs an account")):
        if service_id == "10play":
            return {"message": "10 Play needs your 10 account session. Sign in "
                              "to 10.com.au in Firefox, then use 'Import session "
                              "& retry' (10 Play uses browser-storage tokens, "
                              "not cookies).",
                    "action": "signin", "service_id": service_id}
        return {"message": "%s needs you to sign in. Use 'Import cookies & "
                          "retry' to import this service from your browser, "
                          "or Sign in for the sign-in page." % name,
                "action": "signin", "service_id": service_id or ""}
    if any(k in low for k in (
            "not available in your region", "outside your region",
            "geo-restricted", "geo restricted", "region locked",
            "region-locked", "only available in", "not available from your region")):
        return {"message": "%s isn't available from your region. Advanced mode "
                          "has region relay setup." % name,
                "action": "region", "service_id": service_id or ""}
    if any(k in low for k in (
            "not a valid url", "invalid url", "url must start",
            "unsupported url", "that doesn't look like a link")):
        return {"message": "That doesn't look like a valid link. Paste a video "
                          "or show link and try again.",
                "action": "retry", "service_id": service_id or ""}
    if any(k in low for k in (
            "timed out", "timeout", "connection", "network", "dns",
            "couldn't connect", "temporary failure", "name or service")):
        return {"message": "The connection failed. Check your internet "
                          "connection, then press Retry.",
                "action": "retry", "service_id": service_id or ""}
    if any(k in low for k in (
            "protected", "widevine", "drm", "license", "content key",
            "pssh")):
        return {"message": "This title is protected and needs extra setup. "
                          "Open Advanced mode to configure it, or try another link.",
                "action": "none", "service_id": service_id or ""}
    return {"message": "Download failed. Press Retry; if it fails again, "
                      "Advanced mode shows the technical details.",
            "action": "retry", "service_id": service_id or ""}


def import_service_cookies(service_id: str, import_fn=None) -> dict:
    """Import one service's session, only after an explicit click.

    Most services use cookies; 10 Play needs its localStorage JWTs instead.
    Never called at startup or implicitly for other services."""
    sid = (service_id or "").strip()
    if not sid:
        return {"ok": False, "error": "no service selected"}
    if import_fn is None:
        if sid == "10play":
            from .. import tenplay_auth
            import_fn = lambda _sid: tenplay_auth.import_browser_session()
        else:
            from .. import browsers
            import_fn = browsers.import_from_browser
    try:
        res = import_fn(sid)
    except Exception as ex:
        return {"ok": False, "error": str(ex)[:200]}
    if not isinstance(res, dict):
        return {"ok": False, "error": "cookie import failed"}
    return res


def pythonw_path() -> str:
    """Best no-console Python interpreter for launching the GUI."""
    if getattr(sys, "frozen", False):
        return str(sys.executable)
    install = config.install_dir()
    bundled = install / "bin" / "python" / "pythonw.exe"
    if bundled.is_file():
        return str(bundled)
    exe = Path(sys.executable)
    pw = exe.with_name("pythonw.exe")
    if pw.is_file():
        return str(pw)
    return str(exe)


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def from_str(cls, text):
        u = uuid.UUID(text)
        g = cls()
        g.Data1 = u.time_low
        g.Data2 = u.time_mid
        g.Data3 = u.time_hi_version
        for i, b in enumerate(u.bytes[8:]):
            g.Data4[i] = b
        return g


def _com_method(ptr, index, restype, argtypes):
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[index])
    return fn


def _desktop_dir() -> Path:
    try:
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf) == 0 and buf.value:
            return Path(buf.value)
    except Exception:
        pass
    return Path(os.environ.get("USERPROFILE") or str(Path.home())) / "Desktop"


def _write_shortcut(path: Path, target: str, args: str, workdir: str,
                    description: str = "FTA - Media Downloader") -> None:
    """Write a Windows .lnk using the native ShellLink COM object."""
    ole32 = ctypes.windll.ole32
    ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
    ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(_GUID), ctypes.c_void_p, ctypes.c_uint32,
        ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)]
    ole32.CoCreateInstance.restype = ctypes.c_long
    clsid = _GUID.from_str("{00021401-0000-0000-C000-000000000046}")  # ShellLink
    iid_link = _GUID.from_str("{000214F9-0000-0000-C000-000000000046}")  # IShellLinkW
    iid_file = _GUID.from_str("{0000010b-0000-0000-C000-000000000046}")  # IPersistFile
    link = ctypes.c_void_p()
    hr = ole32.CoCreateInstance(ctypes.byref(clsid), None, 1,
                                ctypes.byref(iid_link), ctypes.byref(link))
    if hr != 0 or not link.value:
        raise OSError("ShellLink COM init failed (0x%08x)" % (hr & 0xffffffff))
    persist = ctypes.c_void_p()
    try:
        for index, value in ((20, target), (11, args), (9, workdir), (7, description)):
            fn = _com_method(link, index, ctypes.c_long, [ctypes.c_wchar_p])
            hr = fn(link, str(value))
            if hr != 0:
                raise OSError("shortcut field failed (0x%08x)" % (hr & 0xffffffff))
        qi = _com_method(link, 0, ctypes.c_long,
                         [ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)])
        hr = qi(link, ctypes.byref(iid_file), ctypes.byref(persist))
        if hr != 0 or not persist.value:
            raise OSError("shortcut save interface failed (0x%08x)" % (hr & 0xffffffff))
        save = _com_method(persist, 6, ctypes.c_long, [ctypes.c_wchar_p, ctypes.c_int])
        hr = save(persist, str(path), 1)
        if hr != 0:
            raise OSError("shortcut save failed (0x%08x)" % (hr & 0xffffffff))
    finally:
        if persist.value:
            _com_method(persist, 2, ctypes.c_ulong, [])(persist)
        if link.value:
            _com_method(link, 2, ctypes.c_ulong, [])(link)


def create_desktop_shortcut(desktop_dir=None) -> dict:
    """Create an 'FTA - Media Downloader' shortcut on the user's Desktop."""
    if os.name != "nt":
        return {"ok": False, "error": "desktop shortcuts are Windows-only"}
    if getattr(sys, "frozen", False):
        target = str(sys.executable)
        args = ""
        workdir = str(config.install_dir())
    else:
        app = config.code_dir() / "fta_app.py"
        if not app.is_file():
            return {"ok": False, "error": "fta_app.py wasn't found next to the app"}
        target = pythonw_path()
        args = '"%s"' % app
        workdir = str(config.code_dir())
    desktop = Path(desktop_dir) if desktop_dir else _desktop_dir()
    lnk = desktop / "FTA - Media Downloader.lnk"
    try:
        desktop.mkdir(parents=True, exist_ok=True)
        _write_shortcut(lnk, target, args, workdir)
    except Exception as ex:
        return {"ok": False, "error": str(ex)[:200]}
    return {"ok": True, "path": str(lnk)}
