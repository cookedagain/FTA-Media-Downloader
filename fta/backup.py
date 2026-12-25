"""Settings state backup/restore.

Only safe configuration/data files are included - never cookies, CDM device
files, cached keys or free-relay caches. Existing files are preserved as
<name>.pre-restore before being overwritten.
"""
from __future__ import annotations

import json
import os
import time
import zipfile
import zlib
from pathlib import Path

from . import VERSION, config
from .model import ResolveError

SAFE_CONFIG = (
    "settings.json",
    "watchlists.json",
    "subscriptions.json",
    "recordings.json",
    "relays.json",
    "relay_routes.json",
    "licenses.json",
)
SAFE_DATA = (
    "history.jsonl",
    "service_status.json",
    "tvmaze_cache.json",
    "tvmaze_search_cache.json",
)


def default_path() -> Path:
    return config.install_dir() / ("fta-backup-%s.zip" % time.strftime("%Y%m%d-%H%M%S"))


def create_backup(out_path=None) -> dict:
    out = Path(out_path) if out_path else default_path()
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name("%s.%d.%d.tmp" % (out.name, os.getpid(), time.time_ns()))
    included = []
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for name in SAFE_CONFIG:
                src = config.config_dir() / name
                if src.is_file():
                    z.write(src, "config/" + name)
                    included.append("config/" + name)
            for name in SAFE_DATA:
                src = config.data_dir() / name
                if src.is_file():
                    z.write(src, "data/" + name)
                    included.append("data/" + name)
            manifest = {"tool": "FTA", "version": VERSION,
                        "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "files": included}
            z.writestr("manifest.json", json.dumps(manifest, indent=1))
        os.replace(str(tmp), str(out))
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
    return {"ok": True, "path": str(out), "files": included,
            "size": out.stat().st_size}


def restore_backup(path, dry_run: bool = False) -> dict:
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError("backup file not found: %s" % path)
    cfg_names = set(SAFE_CONFIG)
    data_names = set(SAFE_DATA)
    out = {"ok": True, "path": str(p), "dry_run": bool(dry_run),
           "restored": [], "skipped": []}
    try:
        try:
            zf = zipfile.ZipFile(p)
        except zipfile.BadZipFile as ex:
            raise ResolveError("that backup file is not a valid zip archive: %s" % ex)
        with config.STATE_LOCK:
            with zf as z:
                pending = []
                seen_dest = set()
                for raw_name in z.namelist():
                    name = raw_name.replace("\\", "/")
                    if name == "manifest.json":
                        continue
                    parts = name.split("/")
                    if len(parts) != 2 or parts[0] not in ("config", "data"):
                        out["skipped"].append(raw_name)
                        continue
                    ready = cfg_names if parts[0] == "config" else data_names
                    if parts[1] not in ready or ".." in parts[1]:
                        out["skipped"].append(raw_name)
                        continue
                    dest = (config.config_dir() if parts[0] == "config"
                            else config.data_dir()) / parts[1]
                    key = str(dest)
                    if dry_run:
                        if key not in seen_dest:
                            seen_dest.add(key)
                            out["restored"].append(key)
                        continue
                    try:
                        info = z.getinfo(raw_name)
                        if info.file_size > 64 * 1024 * 1024:
                            raise ResolveError(
                                "backup entry is too large: %s" % raw_name)
                        data = z.read(raw_name)
                    except (zipfile.BadZipFile, RuntimeError, OSError,
                            zlib.error) as ex:
                        raise ResolveError(
                            "couldn't read %s from that backup: %s"
                            % (raw_name, ex))
                    if key in seen_dest:
                        for i, (d, _old) in enumerate(pending):
                            if d == dest:
                                pending[i] = (dest, data)
                                break
                    else:
                        seen_dest.add(key)
                        pending.append((dest, data))
                if not dry_run:
                    prepared = []
                    try:
                        for dest, data in pending:
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            if dest.is_file():
                                try:
                                    config.atomic_write_bytes(
                                        dest.with_name(dest.name + ".pre-restore"),
                                        dest.read_bytes())
                                except OSError:
                                    pass
                            tmp = dest.with_name("%s.%d.restore.tmp" % (
                                dest.name, os.getpid()))
                            config.atomic_write_bytes(tmp, data)
                            prepared.append((tmp, dest))
                        for tmp, dest in prepared:
                            os.replace(str(tmp), str(dest))
                    finally:
                        for tmp, _dest in prepared:
                            try:
                                if tmp.exists():
                                    tmp.unlink()
                            except OSError:
                                pass
                    out["restored"] = [str(dest) for dest, _data in pending]
    finally:
        config.reset_cache()
    return out
