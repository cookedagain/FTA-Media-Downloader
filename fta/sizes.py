"""Size estimates for queued rows (yt-dlp --print only, nothing downloaded)."""
from __future__ import annotations

import json
import subprocess

from . import config

SIZE_PRINT = "%(requested_formats,filesize,filesize_approx)j"
SIZE_GAP_SECONDS = 3.0
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def sizes_from_output(text):
    """The bytes yt-dlp's --print reported, summed over every line: a JSON list
    is a merged video+audio selection (each part's filesize / filesize_approx
    added), a bare number is one format's size, NA is a format that didn't say.
    -> the total, or None when nothing knew its size."""
    total, seen = 0, False
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            n = int(line)
        except ValueError:
            n = 0
            if line.startswith("["):
                try:
                    parts = json.loads(line)
                except ValueError:
                    parts = []
                n = sum(f.get("filesize") or f.get("filesize_approx") or 0
                        for f in parts if isinstance(f, dict))
        if n > 0:
            total += n
            seen = True
    return total if seen else None


def size_text(n):
    """A size in plain English: '1.5 GB', '450 MB', '< 1 MB', or '?' when it
    can't be known."""
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "?"
    if n <= 0:
        return "?"
    if n >= 1024 ** 3:
        return "%.1f GB" % (n / 1024 ** 3)
    if n < 1024 ** 2:
        return "< 1 MB"
    return "%.0f MB" % (n / 1024 ** 2)


def _format_arg(opts):
    opts = opts or {}
    if opts.get("audio_only"):
        return "bestaudio/best"
    pref = str(opts.get("quality_preference") or "best").strip().lower()
    if pref.endswith("p") and pref[:-1].isdigit():
        return "best[height<=%s]/best" % pref[:-1]
    return "best"


def probe_size(url, opts=None, exe=None, timeout=45):
    """What the row's chosen format would weigh, in bytes: yt-dlp looks the
    link up with the row's own options and --print only, so nothing is
    downloaded. -> the bytes, or None when it can't be told."""
    from . import engines
    exe = exe or engines.ytdlp_path()
    if not exe:
        return None
    opts = opts if opts is not None else config.settings()
    args = [exe, "--ignore-config", "--no-warnings", "--no-playlist",
            "--skip-download", "--simulate", "--print", SIZE_PRINT,
            "-f", _format_arg(opts), url]
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace",
                           creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return None
    if getattr(r, "returncode", 1) != 0:
        return None
    return sizes_from_output(r.stdout or "")
