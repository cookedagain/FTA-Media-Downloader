"""Native Windows file/link drop support for the Tk main window.

Uses WM_DROPFILES with DragAcceptFiles and a small window-proc subclass so
users can drop a .url shortcut, a text file containing a link, an .m3u/.m3u8
playlist, or a link dragged from a browser onto the window. Everything is
best-effort: on other platforms or if Windows refuses the hook, drag-and-drop
simply stays off.
"""
from __future__ import annotations

import os
from pathlib import Path


def _read_text_auto(p: Path) -> str:
    """Read a small text file, detecting UTF-16 (Explorer .url files) and BOMs."""
    raw = p.read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in raw[:4]:
        return raw.decode("utf-16", errors="replace")
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    return raw.decode("utf-8", errors="replace")


def _read_dropped(path: str) -> str:
    p = Path(path)
    low = str(p).lower()
    try:
        if low.endswith(".url"):
            for line in _read_text_auto(p).splitlines():
                if line.strip().lower().startswith("url="):
                    return line.split("=", 1)[1].strip()
        if low.endswith(".webloc"):
            # macOS .webloc is a plist: <key>URL</key><string>https://...</string>
            import html as _html
            import re as _re
            text = _read_text_auto(p)
            m = _re.search(
                r"<key>\s*URL\s*</key>\s*<string>\s*(.*?)\s*</string>",
                text, _re.S | _re.I)
            if m:
                return _html.unescape(m.group(1)).strip()
            m = _re.search(r"<string>\s*(https?://.*?)\s*</string>",
                           text, _re.S | _re.I)
            if m:
                return _html.unescape(m.group(1)).strip()
        if low.endswith(".txt"):
            text = _read_text_auto(p).strip()
            if text:
                return text.splitlines()[0].strip()
    except OSError:
        pass
    return str(p)


def _read_dropped_many(path: str) -> list:
    """Dropped path -> list of links. Playlists (.m3u/.m3u8) expand to every
    URL line; other files use the single-link reader."""
    p = Path(path)
    if str(p).lower().endswith((".m3u", ".m3u8")):
        try:
            urls = []
            text = _read_text_auto(p)
            for line in text.splitlines():
                line = line.strip()
                if line and not line.startswith("#") and line.startswith(
                        ("http://", "https://")):
                    urls.append(line)
            if urls:
                return urls
        except OSError:
            pass
    return [_read_dropped(path)]


def enable_drag_drop(root, callback) -> bool:
    """Call |callback(list_of_strings)| when files/links are dropped on root.

    Returns True when the hook was installed. |callback| runs on the Tk main
    thread via root.after."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        shell32 = ctypes.windll.shell32
        GetParent = user32.GetParent
        GetParent.argtypes = [wintypes.HWND]
        GetParent.restype = wintypes.HWND
        DragAcceptFiles = shell32.DragAcceptFiles
        DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
        DragAcceptFiles.restype = None

        root.update_idletasks()
        hwnd = GetParent(root.winfo_id()) or root.winfo_id()
        if not hwnd:
            return False

        WNDPROC = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
            wintypes.WPARAM, wintypes.LPARAM)
        SetWindowLongPtrW = user32.SetWindowLongPtrW
        SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
        SetWindowLongPtrW.restype = ctypes.c_void_p
        CallWindowProcW = user32.CallWindowProcW
        CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND,
                                    wintypes.UINT, wintypes.WPARAM,
                                    wintypes.LPARAM]
        CallWindowProcW.restype = ctypes.c_ssize_t
        DragQueryFileW = shell32.DragQueryFileW
        DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT,
                                   wintypes.LPWSTR, wintypes.UINT]
        DragQueryFileW.restype = wintypes.UINT
        DragFinish = shell32.DragFinish
        DragFinish.argtypes = [wintypes.HANDLE]
        DragFinish.restype = None

        def wndproc(h, msg, wparam, lparam):
            try:
                if msg == 0x0233:  # WM_DROPFILES
                    hdrop = wparam
                    count = DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)
                    items = []
                    for i in range(count):
                        n = DragQueryFileW(hdrop, i, None, 0)
                        if not n:
                            continue
                        buf = ctypes.create_unicode_buffer(n + 1)
                        DragQueryFileW(hdrop, i, buf, n + 1)
                        items.extend(_read_dropped_many(buf.value))
                    try:
                        DragFinish(hdrop)
                    except Exception:
                        pass
                    if items:
                        try:
                            root.after(0, lambda xs=items: callback(xs))
                        except Exception:
                            pass
                    return 0
            except Exception:
                pass
            try:
                return CallWindowProcW(old_proc, h, msg, wparam, lparam)
            except Exception:
                return 0

        proc = WNDPROC(wndproc)
        old_proc = SetWindowLongPtrW(
            hwnd, -4, ctypes.cast(proc, ctypes.c_void_p).value)
        # keep references alive even if the previous proc was NULL (the hook
        # is installed and the thunk must not be collected)
        root._fta_dnd_proc = proc
        root._fta_dnd_old_proc = old_proc
        root._fta_dnd_hwnd = hwnd
        if not old_proc:
            return False
        DragAcceptFiles(hwnd, True)
        return True
    except Exception:
        return False
