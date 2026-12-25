"""Completion notifications (Windows system sound + taskbar flash, no bundled binaries)."""
from __future__ import annotations

import os

from . import config


def play_done_sound(force: bool = False) -> bool:
    """Play the Windows notification sound for a finished download. Honors
    the `notify_sound` setting (default on). Never raises; returns True when
    a sound was requested."""
    if not force and not config.settings().get("notify_sound", True):
        return False
    if os.name != "nt":
        return False
    try:
        import winsound
        try:
            winsound.PlaySound("SystemAsterisk",
                               winsound.SND_ALIAS | winsound.SND_ASYNC)
        except Exception:
            winsound.MessageBeep(0x00000040)  # MB_ICONASTERISK
        return True
    except Exception:
        return False


def flash_window(root=None, force: bool = False) -> bool:
    """Flash the taskbar button of |root| when a download finishes. Honors
    the `notify_flash` setting (default on). Never raises."""
    if root is None:
        return False
    if not force and not config.settings().get("notify_flash", True):
        return False
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        GetParent = user32.GetParent
        GetParent.argtypes = [wintypes.HWND]
        GetParent.restype = wintypes.HWND
        hwnd = GetParent(root.winfo_id()) or root.winfo_id()
        if not hwnd:
            return False
        # FlashWindow(hwnd, TRUE) toggles the taskbar button until focused
        user32.FlashWindow.argtypes = [wintypes.HWND, wintypes.BOOL]
        user32.FlashWindow.restype = wintypes.BOOL
        # FlashWindow returns whether the window was already active, not success.
        user32.FlashWindow(hwnd, True)
        return True
    except Exception:
        return False


def notify_done(root=None, force: bool = False) -> dict:
    """One completion notification: sound + taskbar flash."""
    return {"sound": play_done_sound(force=force),
            "flash": flash_window(root, force=force)}
