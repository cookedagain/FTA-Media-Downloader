"""Smart library: verify, repair, organize and de-duplicate downloaded files.

History lives in data/history.jsonl; provenance sidecars live beside the media
as <file>.fta.json (older/synthetic tests also use <stem>.fta.json, accepted).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

from . import config, metadata

SIDECAR_SUFFIX = ".fta.json"
LIVE_URL_RX = re.compile(
    r"(?:xumo\.tv/live/|pluto\.tv/[^/]*/?.*live-tv/|gem\.cbc\.ca/live(?:-event)?/|"
    r"sbs\.com\.au/ondemand/live/)", re.I)


def history_path() -> Path:
    return config.data_dir() / "history.jsonl"


def load_history_raw() -> list:
    rows = []
    try:
        for line in history_path().read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    rows.append(obj)
            except ValueError:
                pass
    except OSError:
        pass
    return rows


def save_history_raw(rows: list):
    text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    config.atomic_write_text(history_path(), text)


def sidecar_paths(path) -> list:
    p = Path(path)
    return [Path(str(p) + SIDECAR_SUFFIX), p.with_suffix(SIDECAR_SUFFIX)]


def sidecar_for(path):
    for sc in sidecar_paths(path):
        try:
            if sc.is_file():
                return sc, json.loads(sc.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return None, {}


def sidecar_hash(doc: dict, filename: str = "") -> str:
    files = (doc or {}).get("files") or []
    if filename:
        for entry in files:
            if isinstance(entry, dict) and entry.get("file") == filename:
                return str(entry.get("sha256") or "")
    for entry in files:
        if isinstance(entry, dict) and entry.get("sha256"):
            return str(entry["sha256"])
    return ""


def sha256_file(path) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return ""


def _norm(path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _in_root(path, root) -> bool:
    if not root:
        return True
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except (OSError, ValueError):
        return False


def _library_entries(root=None):
    """Yield (path, title, url, service) from history and sidecars (deduped)."""
    seen = set()
    for rec in load_history_raw():
        for f in (rec.get("files") or []):
            p = Path(str(f))
            if root and not _in_root(p, root):
                continue
            key = _norm(p)
            if key in seen:
                continue
            seen.add(key)
            yield p, str(rec.get("title") or ""), str(rec.get("url") or ""), \
                str(rec.get("service") or "")
    scan_root = Path(root) if root else config.downloads_dir()
    if scan_root.is_dir():
        for sc in scan_root.rglob("*" + SIDECAR_SUFFIX):
            name = sc.name[:-len(SIDECAR_SUFFIX)]
            media = sc.parent / name if name else None
            if media is None or not media.is_file():
                continue
            key = _norm(media)
            if key in seen:
                continue
            seen.add(key)
            try:
                doc = json.loads(sc.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                doc = {}
            yield media, str(doc.get("title") or ""), str(doc.get("page_url") or ""), \
                str(doc.get("service") or "")


def verify(root=None) -> dict:
    """Check every library file against its sidecar SHA-256.
    -> {'checked', 'ok', 'missing', 'corrupt', 'rows': [...]}"""
    rows = []
    for p, title, url, service in _library_entries(root):
        rec = {"file": str(p), "title": title or p.stem, "url": url,
               "service": service, "status": "ok", "expected": "", "actual": ""}
        if not p.is_file():
            rec["status"] = "missing"
            rows.append(rec)
            continue
        sc_path, doc = sidecar_for(p)
        want = sidecar_hash(doc, p.name)
        if want:
            actual = sha256_file(p)
            rec["expected"], rec["actual"] = want, actual
            if actual != want:
                rec["status"] = "corrupt"
        rows.append(rec)
    return {
        "checked": len(rows),
        "ok": sum(1 for r in rows if r["status"] == "ok"),
        "missing": sum(1 for r in rows if r["status"] == "missing"),
        "corrupt": sum(1 for r in rows if r["status"] == "corrupt"),
        "rows": rows,
    }


def _related_paths(p: Path) -> list:
    """Media file plus the sidecars FTA/yt-dlp write beside it."""
    return [
        p,
        Path(str(p) + SIDECAR_SUFFIX),
        p.with_suffix(SIDECAR_SUFFIX),
        Path(str(p) + ".source.html"),
        Path(str(p) + ".info.json"),
        p.with_suffix(".info.json"),
        p.with_suffix(".nfo"),
        p.with_suffix(".jpg"),
        p.with_suffix(".webp"),
        p.with_suffix(".png"),
    ]


def _remove_related(p: Path) -> list:
    out = []
    for target in _related_paths(p):
        try:
            if target.is_file():
                target.unlink()
                out.append(str(target))
        except OSError:
            pass
    return out


def update_history_paths(mapping: dict) -> bool:
    """Rewrite history file paths after organize moves (exact string keys)."""
    with config.STATE_LOCK:
        rows = load_history_raw()
        changed = False
        for rec in rows:
            files = rec.get("files") or []
            new = []
            for f in files:
                nf = mapping.get(str(f))
                if nf:
                    changed = True
                    new.append(nf)
                else:
                    new.append(f)
            rec["files"] = new
        if changed:
            save_history_raw(rows)
    return changed


def remove_history_paths(paths) -> bool:
    """Drop |paths| from history records (used when duplicates/pruned files
    are removed) so the library view never keeps pointing at deleted files."""
    targets = {_norm(p) for p in (paths or []) if str(p)}
    if not targets:
        return False
    with config.STATE_LOCK:
        rows = load_history_raw()
        changed = False
        for rec in rows:
            files = rec.get("files") or []
            new = [f for f in files if _norm(f) not in targets]
            if len(new) != len(files):
                changed = True
                rec["files"] = new
        if changed:
            save_history_raw(rows)
    return changed


def _default_download(url: str, outdir: Path, duration: int = 0, log=None):
    from . import pipeline
    plan = pipeline.resolve(url, log=log)
    return pipeline.download(plan, outdir=str(outdir), log=log,
                             duration=(int(duration) if duration else None))


def repair(root=None, dry_run: bool = False, downloader=None, log=None) -> dict:
    """Re-download missing/corrupt files from history. Corrupt files are moved
    aside as <file>.corrupt before re-downloading; nothing is deleted."""
    report = verify(root)
    bad = [r for r in report["rows"] if r["status"] in ("missing", "corrupt")]
    history_by_file = {}
    for rec in load_history_raw():
        for f in (rec.get("files") or []):
            history_by_file[str(f)] = rec
    out = {"dry_run": bool(dry_run), "planned": len(bad), "repaired": 0,
           "failed": 0, "skipped": 0, "rows": []}
    for r in bad:
        p = Path(r["file"])
        rec = history_by_file.get(str(p)) or {}
        url = r.get("url") or ""
        side, doc = sidecar_for(p)
        if not url and doc:
            url = str(doc.get("page_url") or "")
        duration = int(rec.get("duration") or 0)
        entry = {"file": str(p), "status": r["status"], "url": url,
                 "action": "", "files": [], "error": ""}
        if not url:
            entry["action"] = "skipped"
            entry["error"] = "no source URL in history or sidecar"
            out["skipped"] += 1
            out["rows"].append(entry)
            continue
        if not duration and LIVE_URL_RX.search(url):
            entry["action"] = "skipped"
            entry["error"] = ("live recording history has no saved duration - "
                              "re-record it with fta dvr or fta get --duration")
            out["skipped"] += 1
            out["rows"].append(entry)
            continue
        # re-download at the library root: pipeline.download re-applies the
        # configured folder layout, so using p.parent would nest Show/Season
        # folders inside themselves
        outdir = Path(root) if root else config.downloads_dir()
        if dry_run:
            entry["action"] = "would-repair"
            out["rows"].append(entry)
            continue
        if r["status"] == "corrupt" and p.is_file():
            target = p.with_name(p.name + ".corrupt")
            n = 1
            while target.exists():
                target = p.with_name("%s.corrupt%d" % (p.name, n))
                n += 1
            try:
                p.rename(target)
                entry["backup"] = str(target)
            except OSError as ex:
                entry["action"] = "failed"
                entry["error"] = "couldn't move corrupt file aside: %s" % ex
                out["failed"] += 1
                out["rows"].append(entry)
                continue
        try:
            if downloader is not None:
                res = downloader(url, str(outdir))
            else:
                res = _default_download(url, outdir, duration=duration, log=log)
            files = list((res or {}).get("files") or []) if isinstance(res, dict) else []
            if files:
                entry["action"] = "repaired"
                entry["files"] = [str(x) for x in files]
                out["repaired"] += 1
            else:
                entry["action"] = "failed"
                entry["error"] = "re-download produced no file"
                out["failed"] += 1
        except Exception as ex:
            entry["action"] = "failed"
            entry["error"] = str(ex)[:200]
            out["failed"] += 1
        out["rows"].append(entry)
    return out


def organize(layout: str = "plex", root=None, dry_run: bool = False, log=None) -> dict:
    """Move existing library files into the folder layout (Show/Season NN/...)."""
    base = Path(root) if root else config.downloads_dir()
    mapping = {}
    out = {"layout": layout, "dry_run": bool(dry_run), "moved": 0,
           "planned": [], "skipped": [], "errors": []}
    for p, title, url, service in list(_library_entries(root)):
        if not p.is_file():
            continue
        lay = str(layout or "plex").strip().lower()
        parts, base_name = metadata.library_target_parts(title or p.stem, lay)
        if parts:
            target = base.joinpath(*parts) / (base_name + p.suffix)
        elif lay in ("", "flat", "none"):
            target = base / p.name
        else:
            target = base / p.name
        if _norm(target) == _norm(p):
            continue
        if target.exists():
            out["skipped"].append({"file": str(p), "target": str(target),
                                   "reason": "target exists"})
            continue
        if dry_run:
            out["planned"].append({"file": str(p), "target": str(target)})
            continue
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            srcs = [(p, target)]
            for extra in _related_paths(p):
                if extra == p:
                    continue
                if extra.name.endswith(SIDECAR_SUFFIX):
                    suffix = extra.name[len(p.name):] if extra.name.startswith(p.name) \
                        else SIDECAR_SUFFIX
                    dst_extra = Path(str(target) + suffix)
                elif extra.name.startswith(p.stem):
                    dst_extra = target.with_name(target.stem + extra.name[len(p.stem):])
                else:
                    continue
                if extra.is_file() and not dst_extra.exists():
                    srcs.append((extra, dst_extra))
            for src, dst in srcs:
                src.rename(dst)
                if src == p:
                    # record each file as soon as its media rename lands so a
                    # later sidecar failure can't leave history stale
                    mapping[str(p)] = str(target)
                    out["moved"] += 1
        except OSError as ex:
            out["errors"].append({"file": str(p), "target": str(target),
                                  "error": str(ex)[:160]})
    if mapping:
        update_history_paths(mapping)
    return out


def find_duplicates(root=None) -> list:
    """Groups of files with the same SHA-256 (from sidecar or computed)."""
    groups = {}
    for p, _title, _url, _service in _library_entries(root):
        if not p.is_file():
            continue
        _sc, doc = sidecar_for(p)
        digest = sidecar_hash(doc, p.name) or sha256_file(p)
        if not digest:
            continue
        groups.setdefault(digest, []).append(str(p))
    return [{"sha256": h, "files": sorted(files)}
            for h, files in sorted(groups.items()) if len(files) > 1]


def remove_duplicates(root=None, dry_run: bool = False, log=None) -> dict:
    out = {"dry_run": bool(dry_run), "kept": [], "removed": [], "planned": []}
    for group in find_duplicates(root):
        files = group["files"]
        keep = files[0]
        out["kept"].append(keep)
        for dup in files[1:]:
            if dry_run:
                out["planned"].append(dup)
                continue
            removed = _remove_related(Path(dup))
            if removed:
                out["removed"].append(dup)
                remove_history_paths([dup])
                if log:
                    log.info("removed duplicate: %s (kept %s)" % (dup, keep))
    return out

def export_history_csv(out_path) -> int:
    """Write the download history to a CSV file. Returns the number of rows."""
    import csv
    rows = load_history_raw()
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    cols = ["at", "service", "title", "url", "files", "ok", "error"]
    with open(out, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        for r in rows:
            w.writerow([
                r.get("at", ""),
                r.get("service_name") or r.get("service") or "",
                r.get("title", ""),
                r.get("url", ""),
                " | ".join(str(f) for f in (r.get("files") or [])),
                1 if r.get("ok", True) else 0,
                r.get("error", ""),
            ])
    return len(rows)
