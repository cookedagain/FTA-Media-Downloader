"""Keep the PC awake while FTA is downloading / recording."""
from __future__ import annotations

import os
import threading

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001

_lock = threading.Lock()
_count = 0


def _apply(active: bool) -> bool:
    if os.name != "nt":
        return False
    try:
        import ctypes
        flags = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if active else 0)
        ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(flags))
        return True
    except Exception:
        return False


def acquire() -> None:
    global _count
    with _lock:
        _count += 1
        if _count == 1:
            _apply(True)


def release() -> None:
    global _count
    with _lock:
        if _count > 0:
            _count -= 1
        if _count == 0:
            _apply(False)


def active_count() -> int:
    with _lock:
        return _count
