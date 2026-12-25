"""Optional Windows system-tray icon for FTA.

A tiny stdlib-only wrapper around Shell_NotifyIconW: no third-party tray
dependency. The tray icon lives on its own message-loop thread and invokes
plain Python callbacks; the GUI routes those back to the Tk main thread.
"""
from __future__ import annotations

import base64
import ctypes
import os
import struct
import tempfile
import threading

NIN_BALLOONUSERCLICK = 0x0405
DEFAULT_MENU = (
    ("Open FTA", "show"),
    ("Open downloads folder", "downloads"),
    ("Check for updates", "check_updates"),
    None,
    ("Quit FTA", "quit"),
)


def ico_from_png(png: bytes) -> bytes:
    """Wrap a PNG image in a single-entry .ico container."""
    if not png.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("not a PNG image")
    if len(png) < 24:
        raise ValueError("PNG is truncated")
    w = int.from_bytes(png[16:20], "big")
    h = int.from_bytes(png[20:24], "big")
    if not (1 <= w <= 256 and 1 <= h <= 256):
        raise ValueError("PNG is too large for an ICO entry")
    return (struct.pack("<HHH", 0, 1, 1)
            + struct.pack("<BBBBHHII", w % 256, h % 256, 0, 0, 1, 32,
                          len(png), 22)
            + png)


if os.name == "nt":
    from ctypes import wintypes

    WM_DESTROY = 0x0002
    WM_CLOSE = 0x0010
    WM_APP = 0x8000
    WM_LBUTTONUP = 0x0202
    WM_LBUTTONDBLCLK = 0x0203
    WM_RBUTTONUP = 0x0205
    WM_CONTEXTMENU = 0x007B
    NIM_ADD = 0
    NIM_MODIFY = 1
    NIM_DELETE = 2
    NIF_MESSAGE = 0x0001
    NIF_ICON = 0x0002
    NIF_TIP = 0x0004
    NIF_INFO = 0x0010
    NIIF_INFO = 0x0001
    MF_STRING = 0x0000
    MF_SEPARATOR = 0x0800
    TPM_RETURNCMD = 0x0100
    TPM_RIGHTBUTTON = 0x0002
    IMAGE_ICON = 1
    LR_LOADFROMFILE = 0x0010
    SM_CXSMICON = 49
    IDI_APPLICATION = 32512
    ERROR_CLASS_ALREADY_EXISTS = 1410

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD),
                    ("Data2", wintypes.WORD),
                    ("Data3", wintypes.WORD),
                    ("Data4", ctypes.c_ubyte * 8)]

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD),
                    ("hWnd", wintypes.HWND),
                    ("uID", wintypes.UINT),
                    ("uFlags", wintypes.UINT),
                    ("uCallbackMessage", wintypes.UINT),
                    ("hIcon", wintypes.HICON),
                    ("szTip", wintypes.WCHAR * 128),
                    ("dwState", wintypes.DWORD),
                    ("dwStateMask", wintypes.DWORD),
                    ("szInfo", wintypes.WCHAR * 256),
                    ("uVersion", wintypes.UINT),
                    ("szInfoTitle", wintypes.WCHAR * 64),
                    ("dwInfoFlags", wintypes.DWORD),
                    ("guidItem", GUID),
                    ("hBalloonIcon", wintypes.HICON)]

    WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND,
                                 wintypes.UINT, wintypes.WPARAM,
                                 wintypes.LPARAM)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [("style", wintypes.UINT),
                    ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HICON),
                    ("hCursor", wintypes.HANDLE),
                    ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR),
                    ("lpszClassName", wintypes.LPCWSTR)]

    def _api():
        """Bind the handful of Win32 entry points with 64-bit-safe types."""
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT,
                                         wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = ctypes.c_ssize_t
        user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
        user32.RegisterClassW.restype = wintypes.ATOM
        user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR,
                                           wintypes.HINSTANCE]
        user32.UnregisterClassW.restype = wintypes.BOOL
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
            wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, wintypes.HWND, wintypes.HMENU,
            wintypes.HINSTANCE, ctypes.c_void_p]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.DestroyWindow.restype = wintypes.BOOL
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG),
                                       wintypes.HWND, wintypes.UINT,
                                       wintypes.UINT]
        user32.GetMessageW.restype = ctypes.c_int
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.TranslateMessage.restype = wintypes.BOOL
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.restype = ctypes.c_ssize_t
        user32.PostQuitMessage.argtypes = [ctypes.c_int]
        user32.PostQuitMessage.restype = None
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                        wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL
        user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR,
                                      wintypes.UINT, ctypes.c_int,
                                      ctypes.c_int, wintypes.UINT]
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
        user32.LoadIconW.restype = wintypes.HANDLE
        user32.DestroyIcon.argtypes = [wintypes.HICON]
        user32.DestroyIcon.restype = wintypes.BOOL
        user32.CreatePopupMenu.argtypes = []
        user32.CreatePopupMenu.restype = wintypes.HMENU
        user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT,
                                       ctypes.c_size_t, wintypes.LPCWSTR]
        user32.AppendMenuW.restype = wintypes.BOOL
        user32.DestroyMenu.argtypes = [wintypes.HMENU]
        user32.DestroyMenu.restype = wintypes.BOOL
        user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        user32.GetCursorPos.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        user32.TrackPopupMenuEx.argtypes = [
            wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, ctypes.c_void_p]
        user32.TrackPopupMenuEx.restype = ctypes.c_int
        user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
        user32.RegisterWindowMessageW.restype = wintypes.UINT
        user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        user32.GetSystemMetrics.restype = ctypes.c_int
        shell32.Shell_NotifyIconW.argtypes = [
            wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
        shell32.Shell_NotifyIconW.restype = wintypes.BOOL
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
        return user32, shell32, kernel32


class TrayIcon:
    """Windows notification-area icon with a small right-click menu."""

    def __init__(self, callbacks=None, tooltip="FTA - Media Downloader",
                 png_base64="", menu=DEFAULT_MENU, log=None):
        self._callbacks = dict(callbacks or {})
        self._tooltip = str(tooltip or "FTA")[:127]
        self._png_b64 = png_base64 or ""
        self._menu = tuple(menu or DEFAULT_MENU)
        self._log_fn = log
        self._lock = threading.Lock()
        self._balloon = None
        self._thread = None
        self._ready = threading.Event()
        self._started = False
        self._hwnd = None
        self._hicon = None
        self._owns_icon = False
        self._icon_added = False
        self._class_name = "FtaTrayIcon.%d.%d" % (os.getpid(), id(self))
        self._wndproc_ref = None
        self._class_registered = False
        self._hinst = None
        self._cb_msg = 0x8000 + 101
        self._update_msg = 0x8000 + 102
        self._taskbar_msg = 0

    def _log(self, msg):
        if not self._log_fn:
            return
        try:
            self._log_fn(msg)
        except Exception:
            pass

    @property
    def active(self) -> bool:
        return bool(self._started)

    def start(self, timeout: float = 5.0) -> bool:
        if os.name != "nt":
            return False
        if self._thread is not None and self._thread.is_alive():
            return bool(self._started)
        self._ready.clear()
        self._started = False
        self._thread = threading.Thread(target=self._thread_main,
                                        name="fta-tray", daemon=True)
        self._thread.start()
        self._ready.wait(timeout)
        return bool(self._started)

    def stop(self, timeout: float = 3.0) -> None:
        thread = self._thread
        if thread is None:
            return
        hwnd = self._hwnd
        if hwnd:
            try:
                _user32().PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
            except Exception:
                pass
        if thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout)
        self._thread = None
        self._hwnd = None
        self._started = False

    def set_tooltip(self, text) -> None:
        with self._lock:
            self._tooltip = str(text or "FTA")[:127]
        self._wake_update()

    def notify(self, title, message, info_flags: int = 1) -> None:
        with self._lock:
            self._balloon = (str(title or "FTA")[:63],
                             str(message or "")[:255], int(info_flags))
        self._wake_update()

    def _wake_update(self):
        hwnd = self._hwnd
        if hwnd:
            try:
                _user32().PostMessageW(hwnd, self._update_msg, 0, 0)
            except Exception:
                pass

    def _thread_main(self):
        global _apis
        try:
            user32, shell32, kernel32 = _api()
            _apis = (user32, shell32, kernel32)
            self._hinst = kernel32.GetModuleHandleW(None)
            self._hicon = self._load_icon()
            self._wndproc_ref = WNDPROC(self._wndproc)
            wc = WNDCLASSW()
            wc.lpfnWndProc = self._wndproc_ref
            wc.hInstance = self._hinst
            wc.lpszClassName = self._class_name
            atom = user32.RegisterClassW(ctypes.byref(wc))
            if not atom and ctypes.get_last_error() != ERROR_CLASS_ALREADY_EXISTS:
                self._log("tray RegisterClassW failed")
                return
            self._class_registered = True
            self._taskbar_msg = user32.RegisterWindowMessageW("TaskbarCreated")
            hwnd = user32.CreateWindowExW(
                0, self._class_name, "FTA Tray Host", 0,
                0, 0, 0, 0, None, None, self._hinst, None)
            if not hwnd:
                self._log("tray CreateWindowExW failed")
                return
            self._hwnd = hwnd
            self._add_icon(hwnd)
            self._started = True
            self._ready.set()
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as ex:
            self._log("tray icon failed: %s" % ex)
        finally:
            self._started = False
            if self._hwnd:
                try:
                    self._remove_icon(self._hwnd)
                except Exception:
                    pass
            if self._hicon and self._owns_icon:
                try:
                    _user32().DestroyIcon(self._hicon)
                except Exception:
                    pass
            if self._class_registered and self._hinst:
                try:
                    _user32().UnregisterClassW(self._class_name, self._hinst)
                except Exception:
                    pass
                self._class_registered = False
            self._ready.set()

    def _load_icon(self):
        user32 = _user32()
        try:
            png = base64.b64decode(self._png_b64)
        except Exception:
            png = b""
        if png:
            path = None
            try:
                data = ico_from_png(png)
                fd, path = tempfile.mkstemp(prefix="fta-tray-", suffix=".ico")
                with os.fdopen(fd, "wb") as fh:
                    fh.write(data)
                cx = user32.GetSystemMetrics(SM_CXSMICON) or 32
                hicon = user32.LoadImageW(None, path, IMAGE_ICON,
                                          cx, cx, LR_LOADFROMFILE)
                if not hicon:
                    hicon = user32.LoadImageW(None, path, IMAGE_ICON,
                                              0, 0, LR_LOADFROMFILE)
                if hicon:
                    self._owns_icon = True
                    return hicon
            except Exception:
                pass
            finally:
                if path:
                    try:
                        os.unlink(path)
                    except OSError:
                        pass
        self._owns_icon = False
        return user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))

    def _nid(self, hwnd, flags):
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = flags
        return nid

    def _add_icon(self, hwnd):
        user32, shell32, _k = _apis
        with self._lock:
            tip = self._tooltip
        nid = self._nid(hwnd, NIF_MESSAGE | NIF_ICON | NIF_TIP)
        nid.uCallbackMessage = self._cb_msg
        nid.hIcon = self._hicon
        nid.szTip = tip
        self._icon_added = bool(shell32.Shell_NotifyIconW(NIM_ADD,
                                                          ctypes.byref(nid)))

    def _remove_icon(self, hwnd):
        if not self._icon_added:
            return
        _user32, shell32, _k = _apis
        nid = self._nid(hwnd, 0)
        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
        self._icon_added = False

    def _apply_update(self, hwnd):
        user32, shell32, _k = _apis
        with self._lock:
            tip = self._tooltip
            balloon = self._balloon
            self._balloon = None
        if not self._icon_added:
            self._add_icon(hwnd)
            return
        nid = self._nid(hwnd, NIF_TIP)
        nid.szTip = tip
        if balloon:
            title, message, flags = balloon
            nid.uFlags = NIF_INFO | NIF_TIP
            nid.szInfoTitle = title
            nid.szInfo = message
            nid.dwInfoFlags = flags
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == self._cb_msg:
                event = lparam & 0xFFFF
                if event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK,
                             NIN_BALLOONUSERCLICK):
                    self._fire("show")
                elif event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    self._show_menu(hwnd)
                    return 0
                return 0
            if msg == self._update_msg:
                self._apply_update(hwnd)
                return 0
            if msg == 0x0010:  # WM_CLOSE
                _user32().DestroyWindow(hwnd)
                return 0
            if msg == 0x0002:  # WM_DESTROY
                try:
                    self._remove_icon(hwnd)
                except Exception:
                    pass
                _user32().PostQuitMessage(0)
                return 0
            if self._taskbar_msg and msg == self._taskbar_msg:
                self._add_icon(hwnd)
                return 0
        except Exception as ex:
            self._log("tray message error: %s" % ex)
        return _user32().DefWindowProcW(hwnd, msg, wparam, lparam)

    def _show_menu(self, hwnd):
        user32 = _user32()
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        ids = {}
        cmd = 0
        try:
            next_id = 1001
            for entry in self._menu:
                if entry is None:
                    user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
                    continue
                label, key = entry
                ids[next_id] = key
                user32.AppendMenuW(menu, MF_STRING, next_id, label)
                next_id += 1
            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(hwnd)
            cmd = user32.TrackPopupMenuEx(
                menu, TPM_RETURNCMD | TPM_RIGHTBUTTON,
                pt.x, pt.y, hwnd, None)
            user32.PostMessageW(hwnd, 0, 0, 0)
        finally:
            user32.DestroyMenu(menu)
        key = ids.get(cmd)
        if key:
            self._fire(key)

    def _fire(self, key):
        cb = self._callbacks.get(key)
        if cb is None:
            return
        try:
            cb()
        except Exception as ex:
            self._log("tray callback %s failed: %s" % (key, ex))


_apis = None


def _user32():
    global _apis
    if _apis is None:
        _apis = _api()
    return _apis[0]
