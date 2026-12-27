"""Open a torrent client's own Create Torrent window for a downloaded file.

FTA does not embed a torrent engine, generate generic .torrent files, upload,
seed, or open ports. It only launches the user's torrent client and invokes
its Create Torrent UI; the file path is placed on the clipboard so it can be
pasted straight into the client's window.
"""
from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import time
from pathlib import Path

# (display name, exe basename, window title fragments)
_CLIENTS = (
    ("qBittorrent", "qbittorrent.exe", ("qbittorrent",)),
    ("Transmission", "transmission-qt.exe", ("transmission",)),
    ("Deluge", "deluge.exe", ("deluge",)),
)
_COMMON_PATHS = (
    r"C:\Program Files\qBittorrent\qbittorrent.exe",
    r"C:\Program Files (x86)\qBittorrent\qbittorrent.exe",
    r"C:\Program Files\Transmission\transmission-qt.exe",
    r"C:\Program Files (x86)\Transmission\transmission-qt.exe",
    r"C:\Program Files\Deluge\deluge.exe",
    r"C:\Program Files (x86)\Deluge\deluge.exe",
)


def _registry_app_paths(exe_name: str):
    if os.name != "nt":
        return ""
    try:
        import winreg
    except Exception:
        return ""
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for sub in (r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths" + "\\" + exe_name,
                    r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths" + "\\" + exe_name):
            try:
                k = winreg.OpenKey(root, sub)
                try:
                    val, _typ = winreg.QueryValueEx(k, "")
                finally:
                    winreg.CloseKey(k)
                if val:
                    return str(val).strip('"')
            except OSError:
                continue
    return ""


def _candidate_paths():
    """All plausible torrent-client executable paths on this machine."""
    out = []
    if os.name == "nt":
        for _name, exe, _titles in _CLIENTS:
            reg = _registry_app_paths(exe)
            if reg:
                out.append(reg)
        local = os.environ.get("LOCALAPPDATA") or ""
        if local:
            for sub in ("Programs/qBittorrent/qbittorrent.exe",
                        "qBittorrent/qbittorrent.exe",
                        "Programs/Transmission/transmission-qt.exe",
                        "Transmission/transmission-qt.exe",
                        "Programs/Deluge/deluge.exe",
                        "Deluge/deluge.exe"):
                out.append(os.path.join(local, sub))
        out.extend(_COMMON_PATHS)
    else:
        for name, _exe, _titles in _CLIENTS:
            w = shutil.which(name.lower())
            if w:
                out.append(w)
    seen, uniq = set(), []
    for p in out:
        k = os.path.normcase(os.path.abspath(p))
        if k not in seen:
            seen.add(k)
            uniq.append(p)
    return uniq


def find_client(configured: str = "") -> dict:
    """Locate the configured or installed torrent client.

    Returns {'name', 'path', 'titles'} or {} when none is found.
    """
    configured = str(configured or "").strip().strip('"')
    if configured:
        p = Path(os.path.expandvars(os.path.expanduser(configured)))
        if p.is_file():
            base = p.name.lower()
            for name, exe, titles in _CLIENTS:
                if base == exe.lower():
                    return {"name": name, "path": str(p), "titles": list(titles)}
            return {"name": p.stem or "torrent client", "path": str(p),
                    "titles": (p.stem.lower(),)}
        return {}
    for cand in _candidate_paths():
        if not cand or not os.path.isfile(cand):
            continue
        base = os.path.basename(cand).lower()
        for name, exe, titles in _CLIENTS:
            if base == exe.lower():
                return {"name": name, "path": cand, "titles": list(titles)}
    return {}


if os.name == "nt":
    _user32 = ctypes.windll.user32
    _kernel32 = ctypes.windll.kernel32
    _EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    # Explicit signatures keep HWND/HANDLE values pointer-sized on 64-bit.
    _user32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
    _user32.GetWindowTextLengthW.restype = ctypes.c_int
    _user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    _user32.GetWindowTextW.restype = ctypes.c_int
    _user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    _user32.GetWindowThreadProcessId.restype = ctypes.c_ulong
    _user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
    _user32.IsWindowVisible.restype = ctypes.c_bool
    _user32.EnumWindows.argtypes = [_EnumWindowsProc, ctypes.c_void_p]
    _user32.EnumWindows.restype = ctypes.c_bool
    _user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    _user32.ShowWindow.restype = ctypes.c_bool
    _user32.GetForegroundWindow.restype = ctypes.c_void_p
    _user32.BringWindowToTop.argtypes = [ctypes.c_void_p]
    _user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
    _user32.SetActiveWindow.argtypes = [ctypes.c_void_p]
    _user32.SetActiveWindow.restype = ctypes.c_void_p
    _user32.SetFocus.argtypes = [ctypes.c_void_p]
    _user32.SetFocus.restype = ctypes.c_void_p
    _user32.AttachThreadInput.argtypes = [ctypes.c_ulong, ctypes.c_ulong, ctypes.c_bool]
    _user32.AllowSetForegroundWindow.argtypes = [ctypes.c_ulong]
    _user32.keybd_event.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte, ctypes.c_uint, ctypes.c_size_t]
    _kernel32.GetCurrentThreadId.restype = ctypes.c_ulong
    _kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_bool, ctypes.c_ulong]
    _kernel32.OpenProcess.restype = ctypes.c_void_p
    _kernel32.QueryFullProcessImageNameW.argtypes = [
        ctypes.c_void_p, ctypes.c_ulong, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_ulong)]
    _kernel32.QueryFullProcessImageNameW.restype = ctypes.c_bool
    _kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    _kernel32.CloseHandle.restype = ctypes.c_bool
else:
    _user32 = None
    _kernel32 = None
    _EnumWindowsProc = None


def _window_title(hwnd) -> str:
    try:
        n = _user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(n + 1)
        _user32.GetWindowTextW(hwnd, buf, n + 1)
        return buf.value
    except Exception:
        return ""


def _window_pid(hwnd) -> int:
    try:
        pid = ctypes.c_ulong(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)
    except Exception:
        return 0


def _process_image(pid: int) -> str:
    if not pid or os.name != "nt":
        return ""
    try:
        handle = _kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ""
        try:
            size = ctypes.c_ulong(1024)
            buf = ctypes.create_unicode_buffer(1024)
            if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return buf.value
        finally:
            _kernel32.CloseHandle(handle)
    except Exception:
        pass
    return ""


def _find_window(titles, pids=()):
    """Find a top-level window matching client title fragments/pids.

    Visible windows win; a hidden/tray window is still accepted so FTA can
    restore it. Splash windows are skipped.
    """
    if os.name != "nt" or _user32 is None:
        return 0
    visible, hidden = [], []

    def cb(hwnd, _lparam):
        try:
            title = _window_title(hwnd)
            if not title:
                return True
            low = title.lower()
            if "splash" in low:
                return True
            pid = _window_pid(hwnd)
            exe = _process_image(pid).lower()
            hit = any(term and (term in low or term in exe) for term in titles)
            if not hit and pid and pid in pids:
                hit = True
            if hit:
                rec = (hwnd, title)
                if _user32.IsWindowVisible(hwnd):
                    visible.append(rec)
                    return False
                hidden.append(rec)
        except Exception:
            pass
        return True

    try:
        _user32.EnumWindows(_EnumWindowsProc(cb), 0)
    except Exception:
        pass
    return visible[0] if visible else (hidden[0] if hidden else (0, ""))


def _force_foreground(hwnd) -> None:
    """Best-effort foreground/focus handoff for a window we are about to key."""
    try:
        _user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        fg = _user32.GetForegroundWindow()
        cur_tid = _kernel32.GetCurrentThreadId()
        tids = set()
        if fg:
            tids.add(_user32.GetWindowThreadProcessId(fg, None))
        tids.add(_user32.GetWindowThreadProcessId(hwnd, None))
        attached = []
        for tid in tids:
            if tid and tid != cur_tid:
                try:
                    if _user32.AttachThreadInput(cur_tid, tid, True):
                        attached.append(tid)
                except Exception:
                    pass
        try:
            _user32.BringWindowToTop(hwnd)
            _user32.SetForegroundWindow(hwnd)
            _user32.SetActiveWindow(hwnd)
            _user32.SetFocus(hwnd)
        except Exception:
            pass
        for tid in attached:
            try:
                _user32.AttachThreadInput(cur_tid, tid, False)
            except Exception:
                pass
    except Exception:
        pass


def _send_ctrl_n(hwnd) -> bool:
    """Bring the client window forward and press Ctrl+N (New/Create torrent)."""
    if os.name != "nt" or _user32 is None or not hwnd:
        return False
    try:
        try:
            _user32.AllowSetForegroundWindow(-1)  # ASFW_ANY
        except Exception:
            pass
        _force_foreground(hwnd)
        time.sleep(0.35)
        if _user32.GetForegroundWindow() != hwnd:
            return False
        VK_CONTROL, VK_N = 0x11, 0x4E
        SC_CTRL, SC_N = 0x1D, 0x31
        KEYUP = 2
        _user32.keybd_event(VK_CONTROL, SC_CTRL, 0, 0)
        _user32.keybd_event(VK_N, SC_N, 0, 0)
        _user32.keybd_event(VK_N, SC_N, KEYUP, 0)
        _user32.keybd_event(VK_CONTROL, SC_CTRL, KEYUP, 0)
        return True
    except Exception:
        return False


def open_create_torrent_window(path, configured: str = "", log=None,
                               timeout: float = 8.0) -> dict:
    """Launch/focus the torrent client and open its Create Torrent window.

    The caller is responsible for copying |path| to the clipboard. Returns
    {'ok', 'client', 'path', 'window', 'message'} or {'ok': False, 'error'}.
    """
    src = Path(path)
    if not src.exists():
        return {"ok": False, "error": "the downloaded file no longer exists: %s" % src}
    client = find_client(configured)
    if not client:
        return {"ok": False,
                "error": "No torrent client found. Install qBittorrent, Transmission "
                         "or Deluge, or set the torrent client path in Settings > "
                         "Advanced settings."}
    if os.name != "nt":
        return {"ok": False, "error": "opening the torrent client window is supported on Windows only"}
    exe = client["path"]
    if log:
        log.info("opening %s's Create Torrent window for %s" % (client["name"], src.name))
    popen = None
    try:
        popen = subprocess.Popen([exe], cwd=str(Path(exe).parent),
                                 stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
    except OSError as ex:
        return {"ok": False, "error": "Couldn't start %s: %s" % (client["name"], ex)}
    deadline = time.time() + max(1.0, float(timeout or 8.0))
    hwnd, title = 0, ""
    while time.time() < deadline:
        pids = []
        if popen is not None and popen.poll() is None:
            pids.append(popen.pid)
        hwnd, title = _find_window(client.get("titles") or (), pids)
        if hwnd:
            break
        time.sleep(0.25)
    if not hwnd:
        return {"ok": False,
                "error": "%s started, but its window didn't appear in time. Open it "
                         "manually and press Ctrl+N to create the torrent." % client["name"]}
    if not _send_ctrl_n(hwnd):
        return {"ok": False,
                "error": "%s is open, but FTA couldn't send Ctrl+N. Press Ctrl+N "
                         "there to open its Create Torrent window." % client["name"]}
    return {"ok": True, "client": client["name"], "path": exe, "window": title,
            "message": "Opened %s's Create Torrent window - file path copied to clipboard"
                       % client["name"]}
