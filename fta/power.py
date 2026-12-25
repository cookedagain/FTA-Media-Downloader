"""Keep the PC awake while FTA is downloading / recording."""
from __future__ import annotations

import os
import subprocess
import threading

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
_POWERCFG_AVAIL = "the following sleep states are available on this system:"
_POWERCFG_NOT_AVAIL = "the following sleep states are not available on this system:"
UNCERTAIN_SLEEP_LABEL = "Sleep (or hibernate, if this PC uses it)"
WHEN_DONE_SECONDS = 60

_lock = threading.Lock()
_count = 0
_local = threading.local()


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
        depth = getattr(_local, "depth", 0) + 1
        _local.depth = depth
        if depth == 1:
            _apply(True)


def release() -> None:
    global _count
    with _lock:
        had = _count > 0
        if _count > 0:
            _count -= 1
        depth = getattr(_local, "depth", 0)
        if depth > 0:
            depth -= 1
            _local.depth = depth
            if depth == 0:
                _apply(False)
        elif had and _count == 0:
            _apply(False)


def active_count() -> int:
    with _lock:
        return _count


def hibernation_available():
    """True when `powercfg /a` confidently lists Hibernate among the sleep
    states available on this PC, False when it confidently lists it as not
    available, None when the output can't be read confidently (non-English,
    unexpected, an error, a timeout, not Windows). SetSuspendState's sleep
    command hibernates when hibernation is on, so the 'when the queue is done'
    choice is labelled to say what will really happen - and says so honestly
    when that can't be told."""
    if os.name != "nt":
        return None
    try:
        r = subprocess.run(["powercfg", "/a"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=15,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:
        return None
    if getattr(r, "returncode", 1) != 0:
        return None
    lines = [line.strip() for line in (r.stdout or "").splitlines()]
    heads = {}
    for n, line in enumerate(lines):
        low = line.lower()
        if low == _POWERCFG_AVAIL:
            heads.setdefault("avail", n)
        elif low == _POWERCFG_NOT_AVAIL:
            heads.setdefault("not", n)
    if "avail" not in heads or "not" not in heads:
        return None  # not the English output we know how to read: don't guess
    a, n = sorted((heads["avail"], heads["not"]))
    def _has_hibernate(part):
        return any(line.lower() == "hibernate" for line in part)
    if _has_hibernate(lines[a + 1:n]):
        return True
    if _has_hibernate(lines[n + 1:]):
        return False
    return None


def sleep_label() -> str:
    """What the 'Sleep' choice will really do on this PC: 'Hibernate' when
    Windows confidently says it can hibernate (what SetSuspendState does then),
    'Sleep' when it confidently says it can't, or the honest uncertain label
    when powercfg /a couldn't be read confidently."""
    state = hibernation_available()
    if state is True:
        return "Hibernate"
    if state is False:
        return "Sleep"
    return UNCERTAIN_SLEEP_LABEL


def power_command(mode: str):
    """The Windows command line for a when-done mode, or None."""
    if mode == "Shut down":
        return ["shutdown", "/s", "/t", "0"]
    if mode == "Sleep":
        return ["rundll32.exe", "powrprof.dll,SetSuspendState 0,1,0"]
    return None


def power_now(mode: str) -> bool:
    """Run the Windows power command for |mode| (Sleep / Shut down)."""
    if os.name != "nt":
        return False
    args = power_command(mode)
    if not args:
        return False
    try:
        subprocess.Popen(args, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return True
    except OSError:
        return False
