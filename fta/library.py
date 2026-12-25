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
        text = history_path().read_text(
            encoding="utf-8", errors="replace").replace("\r\n", "\n")
        for line in text.split("\n"):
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
            if not sc.is_file():
                continue
            doc = json.loads(sc.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict):
            return sc, doc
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


MEDIA_EXTS = (".mp4", ".mkv", ".webm", ".ts", ".mov", ".avi", ".m4v",
              ".mpg", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".flac")


def _media_for_sidecar(sc: Path):
    """Find the media file a sidecar documents, including legacy
    ``<stem>.fta.json`` sidecars (media ``<stem>.mp4``)."""
    name = sc.name[:-len(SIDECAR_SUFFIX)]
    try:
        siblings = [p for p in sc.parent.iterdir() if p.is_file()]
    except OSError:
        return None
    matches = []
    for p in siblings:
        if p == sc or p.name.endswith(SIDECAR_SUFFIX):
            continue
        if (p.name == name or p.name + SIDECAR_SUFFIX == sc.name
                or p.stem + SIDECAR_SUFFIX == sc.name):
            matches.append(p)
    if not matches:
        return None
    matches.sort(key=lambda p: (p.suffix.lower() not in MEDIA_EXTS, p.name.lower()))
    return matches[0]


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
            media = _media_for_sidecar(sc)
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
            if not isinstance(doc, dict):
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


SUBTITLE_EXTS = (".srt", ".vtt", ".ass", ".ssa", ".sub", ".idx")


def _related_paths(p: Path) -> list:
    """Media file plus the sidecars/subtitles/images written beside it."""
    out = [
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
    try:
        for f in sorted(p.parent.iterdir()):
            if (f.is_file() and f != p and f not in out
                    and f.name.startswith(p.stem + ".")
                    and f.suffix.lower() in SUBTITLE_EXTS):
                out.append(f)
    except OSError:
        pass
    return out


def _remove_related(p: Path) -> list:
    out = []
    for target in _related_paths(p):
        try:
            if target.is_file():
                target.unlink()
                out.append(str(target))
        except OSError:
            if target == p:
                # keep sidecars with the media when the media itself is locked
                return out[:-1]
            pass
    return out


def update_history_paths(mapping: dict) -> bool:
    """Rewrite history file paths after organize/repair moves. Matches exact
    strings first, then normalized path keys (case/slashes)."""
    norm_map = {_norm(k): v for k, v in (mapping or {}).items()}
    with config.STATE_LOCK:
        rows = load_history_raw()
        changed = False
        for rec in rows:
            files = rec.get("files") or []
            new = []
            for f in files:
                nf = mapping.get(str(f)) or norm_map.get(_norm(f))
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
            history_by_file[_norm(f)] = rec
    out = {"dry_run": bool(dry_run), "planned": len(bad), "repaired": 0,
           "failed": 0, "skipped": 0, "rows": []}
    path_updates = {}
    for r in bad:
        p = Path(r["file"])
        rec = history_by_file.get(_norm(p)) or {}
        url = r.get("url") or ""
        side, doc = sidecar_for(p)
        if not url and doc:
            url = str(doc.get("page_url") or "")
        try:
            duration = int(rec.get("duration") or 0)
        except (TypeError, ValueError):
            duration = 0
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
                new_path = str(files[0])
                if _norm(new_path) != _norm(p):
                    path_updates[str(p)] = new_path
            else:
                entry["action"] = "failed"
                entry["error"] = "re-download produced no file"
                out["failed"] += 1
        except Exception as ex:
            entry["action"] = "failed"
            entry["error"] = str(ex)[:200]
            out["failed"] += 1
        out["rows"].append(entry)
    if path_updates:
        update_history_paths(path_updates)
    return out


def _rewrite_sidecar_after_move(old_media: Path, new_media: Path,
                                sidecar: Path) -> None:
    """Keep sidecar file references in sync with a renamed media file."""
    try:
        doc = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(doc, dict):
        return
    changed = False
    old_name, new_name = old_media.name, new_media.name
    for entry in (doc.get("files") or []):
        if not isinstance(entry, dict):
            continue
        fname = str(entry.get("file") or "")
        if fname == old_name:
            entry["file"] = new_name
            changed = True
    cap = doc.get("capture")
    if isinstance(cap, dict):
        old_snap = old_name + ".source.html"
        if cap.get("snapshot") == old_snap:
            cap["snapshot"] = new_name + ".source.html"
            changed = True
    if not changed:
        return
    try:
        from . import archiver
        doc["metadata_sha256"] = archiver.metadata_sha256(doc)
    except Exception:
        pass
    try:
        config.atomic_write_text(sidecar, json.dumps(doc, indent=1,
                                                     ensure_ascii=False))
    except OSError:
        pass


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
        moved_sidecars = []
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
                elif extra.is_file():
                    out["skipped"].append({
                        "file": str(extra), "target": str(dst_extra),
                        "reason": "sidecar target exists"})
            for src, dst in srcs:
                src.rename(dst)
                if src == p:
                    # record each file as soon as its media rename lands so a
                    # later sidecar failure can't leave history stale
                    mapping[str(p)] = str(target)
                    out["moved"] += 1
                elif src.name.endswith(SIDECAR_SUFFIX):
                    moved_sidecars.append(dst)
            for side in moved_sidecars:
                _rewrite_sidecar_after_move(p, target, side)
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
    seen_files = set()
    for group in find_duplicates(root):
        files = [f for f in group["files"] if Path(f).is_file()]
        # never trust sidecar hashes for deletion: confirm actual bytes match
        by_actual = {}
        for f in files:
            digest = sha256_file(f)
            if digest:
                by_actual.setdefault(digest, []).append(f)
        for _digest, same in by_actual.items():
            if len(same) <= 1:
                continue
            keep = same[0]
            out["kept"].append(keep)
            for dup in same[1:]:
                if dup in seen_files:
                    continue
                seen_files.add(dup)
                if dry_run:
                    out["planned"].append(dup)
                    continue
                removed = _remove_related(Path(dup))
                if removed and not Path(dup).is_file():
                    out["removed"].append(dup)
                    remove_history_paths([dup])
                    if log:
                        log.info("removed duplicate: %s (kept %s)" % (dup, keep))
    return out

def export_history_csv(out_path, rows=None) -> int:
    """Write download history to a CSV file. Returns the number of rows."""
    import csv
    rows = load_history_raw() if rows is None else list(rows)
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


def export_playlist(out_path, root=None, query: str = "", service: str = "") -> int:
    """Write existing library media as an extended M3U8 playlist.

    Relative references are used when the media sits under the playlist's
    folder (portable library); other files are written as absolute paths.
    Files are deduplicated and missing/non-media entries are skipped.
    Optional query/service filters keep entries whose title, URL, service
    or path match all words / the service name or id. Returns the number of
    entries written."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out_dir = out.parent.resolve()
    seen = set()
    entries = []
    terms = [t.lower() for t in str(query or "").split() if t.strip()]
    svc_want = str(service or "").strip().casefold()
    for p, title, url, svc in _library_entries(root):
        try:
            if not p.is_file() or p.suffix.lower() not in MEDIA_EXTS:
                continue
            key = _norm(p)
            if key in seen:
                continue
            if terms or svc_want:
                hay = " ".join((title, url, svc, p.as_posix())).lower()
                if terms and not all(t in hay for t in terms):
                    continue
                if svc_want and svc_want not in str(svc).casefold():
                    continue
            seen.add(key)
            resolved = p.resolve()
        except OSError:
            continue
        entries.append((resolved, title or p.stem))
    lines = ["#EXTM3U"]
    for p, title in entries:
        try:
            ref = p.relative_to(out_dir).as_posix()
        except ValueError:
            ref = p.as_posix()
        clean_title = " ".join(str(title or p.stem).split())
        lines.append("#EXTINF:-1,%s" % clean_title)
        lines.append(ref)
    config.atomic_write_text(out, "\n".join(lines) + "\n")
    return len(entries)


def _history_at(rec) -> str:
    """Normalize a history timestamp for lexicographic cutoff comparisons."""
    s = str((rec or {}).get("at") or "").strip().replace("T", " ")
    if len(s) == 16 and s[13] == ":":
        s += ":00"
    return s[:19]


def search_history(query: str = "", limit: int = 0, ok=None,
                   service: str = "", since: str = "") -> list:
    """Newest-first history rows matching all whitespace-separated query terms.
    Searches title, service, URL and file paths. limit 0 = all matches.
    ok True keeps only successful downloads, False only failures, None all.
    service, when given, keeps rows whose service id or name matches it
    (case-insensitive). since, when given, keeps rows at/after that time
    ('YYYY-MM-DD HH:MM:SS')."""
    terms = [t.lower() for t in str(query or "").split() if t.strip()]
    want_service = str(service or "").strip().casefold()
    cutoff = str(since or "").strip().replace("T", " ")
    if len(cutoff) == 16 and cutoff[13] == ":":
        cutoff += ":00"
    cutoff = cutoff[:19]
    rows = []
    max_rows = max(0, int(limit or 0))
    for rec in reversed(load_history_raw()):
        if ok is not None and bool(rec.get("ok", True)) != bool(ok):
            continue
        if cutoff and _history_at(rec) < cutoff:
            continue
        if want_service:
            names = (str(rec.get("service") or "").strip().casefold(),
                     str(rec.get("service_name") or "").strip().casefold())
            if want_service not in names:
                continue
        if terms:
            hay = " ".join((
                str(rec.get("title") or ""),
                str(rec.get("service") or ""),
                str(rec.get("service_name") or ""),
                str(rec.get("url") or ""),
                " ".join(str(f) for f in (rec.get("files") or [])),
            )).lower()
            if not all(t in hay for t in terms):
                continue
        rows.append(rec)
        if max_rows and len(rows) >= max_rows:
            break
    return rows


def history_stats(rows=None) -> dict:
    """Summary counts for history rows (all history when rows is None)."""
    rows = load_history_raw() if rows is None else list(rows)
    services = {}
    ok = failed = files = 0
    for rec in rows:
        name = str(rec.get("service_name") or rec.get("service") or "unknown").strip() or "unknown"
        for existing in services:
            if existing.casefold() == name.casefold():
                name = existing
                break
        bucket = services.setdefault(name, {"total": 0, "ok": 0, "failed": 0})
        bucket["total"] += 1
        if rec.get("ok", True):
            ok += 1
            bucket["ok"] += 1
        else:
            failed += 1
            bucket["failed"] += 1
        files += len(rec.get("files") or [])
    last = max((str(r.get("at") or "") for r in rows), default="")
    return {"total": len(rows), "ok": ok, "failed": failed, "files": files,
            "services": dict(sorted(services.items())), "last": last}


def downloaded_urls(require_files: bool = True) -> set:
    """Source URLs with a successful history record. With require_files only
    records whose downloaded file(s) still exist on disk are included."""
    out = set()
    for rec in load_history_raw():
        if not rec.get("ok", True):
            continue
        url = str(rec.get("url") or "").strip()
        if not url:
            continue
        if require_files:
            files = rec.get("files") or []
            if not any(Path(str(f)).is_file() for f in files):
                continue
        out.add(url)
    return out
