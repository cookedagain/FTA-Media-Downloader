"""Create standard .torrent files for local media (no uploading or seeding).

This module only writes a BitTorrent metainfo file. It does not open ports,
join DHT, contact trackers, upload data, or embed a torrent engine. Trackers
are optional; when none are supplied the torrent is DHT/PEX-only. Users are
responsible for sharing only content they own or may legally distribute.
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import VERSION

MIN_PIECE = 16 * 1024
MAX_PIECE = 4 * 1024 * 1024
TARGET_PIECES = 2000
_ALLOWED_SCHEMES = {"udp", "http", "https", "ws", "wss"}


def bencode(value) -> bytes:
    """Encode ints/bytes/str/lists/dicts using canonical BitTorrent bencoding."""
    if isinstance(value, bool):
        value = int(value)
    if isinstance(value, int):
        return b"i%de" % value
    if isinstance(value, str):
        value = value.encode("utf-8")
    if isinstance(value, bytes):
        return b"%d:%s" % (len(value), value)
    if isinstance(value, (list, tuple)):
        return b"l" + b"".join(bencode(v) for v in value) + b"e"
    if isinstance(value, dict):
        items = []
        for key, val in value.items():
            kb = key.encode("utf-8") if isinstance(key, str) else bytes(key)
            items.append((kb, bencode(val)))
        items.sort(key=lambda kv: kv[0])
        return b"d" + b"".join(b"%d:%s%s" % (len(k), k, v) for k, v in items) + b"e"
    raise TypeError("cannot bencode %r" % type(value).__name__)


def piece_length_for(total_size: int) -> int:
    """Smallest power-of-two piece size keeping the piece list reasonable."""
    pl = MIN_PIECE
    size = max(0, int(total_size or 0))
    while pl < MAX_PIECE and size > pl * TARGET_PIECES:
        pl *= 2
    return pl


def parse_trackers(text: str) -> list:
    """Split optional tracker URLs (newlines, commas or spaces) and validate."""
    out = []
    for raw in str(text or "").replace(",", "\n").replace(" ", "\n").splitlines():
        url = raw.strip()
        if not url:
            continue
        parts = urlsplit(url)
        if parts.scheme.lower() not in _ALLOWED_SCHEMES or not parts.netloc:
            raise ValueError("tracker URL must start with udp://, http://, https://, ws:// or wss://: %s"
                             % url[:120])
        if url not in out:
            out.append(url)
    return out


def default_torrent_path(path) -> Path:
    p = Path(path)
    name = p.stem if p.is_file() else p.name
    return p.parent / (name + ".torrent")


def _collect_files(path: Path) -> tuple:
    """Return (single_file, [(path, rel_parts, length)])."""
    if path.is_file():
        return True, [(path, [path.name], path.stat().st_size)]
    if path.is_dir():
        files = []
        for child in sorted(path.rglob("*")):
            if child.is_file() and not child.is_symlink():
                rel = child.relative_to(path).parts
                files.append((child, list(rel), child.stat().st_size))
        if not files:
            raise ValueError("that folder has no files to put in a torrent")
        return False, files
    raise FileNotFoundError("source file or folder not found: %s" % path)


def create_torrent(path, output=None, trackers=None, comment: str = "",
                   private: bool = False, created_by: str = "") -> dict:
    """Write a .torrent for one file or a folder and return its details.

    |trackers| may be a list of URLs or text accepted by parse_trackers().
    No network access happens here.
    """
    src = Path(path)
    single, files = _collect_files(src)
    total = sum(f[2] for f in files)
    pl = piece_length_for(total)
    pieces = bytearray()

    def _hash_buf(buf: bytearray):
        pieces.extend(hashlib.sha1(bytes(buf)).digest())
        buf.clear()

    buf = bytearray()
    for file_path, _rel, _length in files:
        try:
            with open(file_path, "rb") as fh:
                while True:
                    need = pl - len(buf)
                    chunk = fh.read(need)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if len(buf) == pl:
                        _hash_buf(buf)
        except OSError as ex:
            raise OSError("couldn't read %s: %s" % (file_path.name, ex))
    if buf or total == 0:
        _hash_buf(buf)

    info = {
        "name": src.name,
        "piece length": pl,
        "pieces": bytes(pieces),
    }
    if single:
        info["length"] = total
    else:
        info["files"] = [
            {"length": length, "path": rel}
            for _file_path, rel, length in files
        ]
    if private:
        info["private"] = 1

    if isinstance(trackers, str) or trackers is None:
        tracker_list = parse_trackers(trackers or "")
    else:
        tracker_list = []
        for t in trackers:
            t = str(t).strip()
            if t and t not in tracker_list:
                parts = urlsplit(t)
                if parts.scheme.lower() not in _ALLOWED_SCHEMES or not parts.netloc:
                    raise ValueError("tracker URL must start with udp://, http://, https://, ws:// or wss://: %s"
                                     % t[:120])
                tracker_list.append(t)

    torrent = {"created by": created_by or ("FTA %s" % VERSION),
               "creation date": int(time.time()),
               "info": info}
    if tracker_list:
        torrent["announce"] = tracker_list[0]
        torrent["announce-list"] = [[t] for t in tracker_list]
    if str(comment or "").strip():
        torrent["comment"] = str(comment).strip()

    out = Path(output) if output else default_torrent_path(src)
    out.parent.mkdir(parents=True, exist_ok=True)
    encoded = bencode(torrent)
    tmp = out.with_name(out.name + ".tmp")
    try:
        tmp.write_bytes(encoded)
        tmp.replace(out)
    except OSError:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise

    info_hash = hashlib.sha1(bencode(info)).hexdigest()
    return {
        "path": str(out),
        "name": src.name,
        "size": total,
        "piece_length": pl,
        "pieces": len(pieces) // 20,
        "files": len(files),
        "trackers": tracker_list,
        "info_hash": info_hash,
        "single_file": single,
    }
