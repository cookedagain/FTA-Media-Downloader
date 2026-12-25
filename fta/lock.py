"""One FTA per folder.

The app may run from a USB stick, and two copies pointed at the same folder
would race each other's settings/history/state writes. The lock is an OS
byte-range lock on a `.running` file in the app folder: the second start sees
the range is taken and refuses, and the OS hands the lock back the moment the
holding process dies - a crash or a power cut leaves nothing to clean up.
The file just carries the holder's pid for diagnostics. A byte-range lock -
not a delete-on-exit flag - so it also works from network shares.
"""
from __future__ import annotations

import errno
import os
from pathlib import Path

from . import config

if os.name == "nt":
    import msvcrt
else:
    import fcntl

LOCK_NAME = ".running"
_HELD = {"fd": None, "path": None}


def lock_path(base=None) -> str:
    root = Path(base) if base is not None else config.install_dir()
    return str(root / LOCK_NAME)


def _warn(msg: str, log=None) -> None:
    try:
        if log is not None:
            log(msg)
        else:
            config.log("lock").warn(msg)
    except Exception:
        pass


def _read_lock_byte(path):
    """Another live copy's byte-range lock makes the file unreadable on Windows
    (the pid byte sits inside the locked range), so a file that reads back fine
    means nobody holds the range - the lock attempt failed for some other
    reason (an odd file system, say)."""
    with open(path, "rb") as f:
        return f.read(1)


def _held_elsewhere(path, err) -> bool:
    """A failed lock attempt: is a live copy holding the range (refuse), or is
    locking itself broken here (warn and start anyway)?"""
    if os.name == "nt":
        try:
            _read_lock_byte(path)
        except OSError:
            return True  # unreadable: a live copy holds the range
        return False     # readable: nobody holds it - locking is broken on this FS
    return getattr(err, "errno", None) in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK)


def acquire(base=None, log=None) -> bool:
    """True when this copy now holds the lock - or when the folder can't be
    locked at all (read-only stick, odd file system): one plain line is logged
    and the app starts anyway. False only when another live copy holds it."""
    path = lock_path(base)
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
    except OSError as ex:
        _warn("This folder won't let FTA create its single-copy lock (.running): "
              "%s - starting anyway." % ex, log)
        return True
    try:
        os.lseek(fd, 0, 0)
        if os.name == "nt":
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as ex:
        try:
            os.close(fd)
        except OSError:
            pass
        if _held_elsewhere(path, ex):
            return False  # a live copy holds the range
        _warn("This folder can't take a single-copy lock (.running): %s - "
              "starting anyway; keep only one copy running here." % ex, log)
        return True
    try:  # diagnostics only: the lock itself is the byte range, not this text
        os.ftruncate(fd, 0)
        os.write(fd, ("%d\n" % os.getpid()).encode("ascii"))
    except OSError:
        pass
    _HELD["fd"] = fd
    _HELD["path"] = path
    return True


def release(base=None) -> None:
    """Drop the lock. Only the copy that took it releases it; a hard-killed
    copy leaves nothing - the OS drops its range when the process dies."""
    fd = _HELD.pop("fd", None)
    path = _HELD.pop("path", None)
    if fd is None:
        return
    try:
        os.lseek(fd, 0, 0)
        if os.name == "nt":
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
    try:
        os.close(fd)
    except OSError:
        pass
    if path:
        try:
            os.remove(path)
        except OSError:
            pass
