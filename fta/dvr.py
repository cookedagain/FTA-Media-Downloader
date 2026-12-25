"""Scheduled live recordings (DVR).

Schedule a live channel URL for a one-off or recurring recording. The GUI
checks due jobs every minute and hands them to the download queue; the CLI
runs `fta dvr run` as a foreground scheduler (or `fta dvr tick` once). Each
recording uses FTA's duration-capped live taping (`--duration`).

Store: config_dir()/recordings.json (user state, never ships in the zip).
"""
from __future__ import annotations

import datetime as dt
import json
import re
import time
import uuid

from . import config, registry

DUR_RX = re.compile(r"^(\d+(?:\.\d+)?)\s*([smhd]?)$", re.I)
RECUR = ("", "daily", "weekly", "weekdays")


def store_path():
    return config.config_dir() / "recordings.json"


def load() -> list:
    try:
        raw = json.loads(store_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    out = []
    for it in raw:
        if not isinstance(it, dict):
            continue
        if it.get("status") == "cancelled":
            it["status"] = "canceled"  # legacy state written before spellings were unified
        rec = it.get("recur")
        if rec:
            low = str(rec).strip().lower()
            it["recur"] = low if low in RECUR else ""
        elif rec not in (None, ""):
            it["recur"] = ""
        out.append(it)
    return out


def save(items: list):
    config.atomic_write_text(store_path(),
                             json.dumps(items, indent=1, ensure_ascii=False))


def parse_duration(value, default: int = 3600) -> int:
    """'3600', '90m', '2h', '30s' -> seconds. Plain numbers are seconds."""
    if isinstance(value, (int, float)):
        return int(value)
    s = str(value if value not in (None, "") else default).strip().lower()
    m = DUR_RX.match(s)
    if not m:
        raise ValueError("duration should be seconds or a number with s/m/h/d, e.g. 90m")
    mult = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]
    return int(float(m.group(1)) * mult)


def parse_when(text: str, now=None) -> int:
    """Local schedule time -> epoch seconds. Accepts 'now', 'in 30m',
    'HH:MM' (next occurrence), 'YYYY-MM-DD HH:MM[:SS]', ISO-T, or epoch."""
    now = time.time() if now is None else float(now)
    s = str(text or "").strip()
    if not s:
        raise ValueError("no schedule time given (use --at 'YYYY-MM-DD HH:MM' or HH:MM)")
    low = s.lower()
    if low == "now":
        return int(now)
    m = re.match(r"^in\s+(.+)$", low)
    if m:
        return int(now + parse_duration(m.group(1).strip()))
    if re.fullmatch(r"\d{9,}", s):
        return int(s)
    m = re.fullmatch(r"(\d{1,2}):(\d{2})(?::(\d{2}))?", s)
    if m:
        h, mi, se = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
        if not (0 <= h <= 23 and 0 <= mi <= 59 and 0 <= se <= 59):
            raise ValueError("invalid clock time %r" % s)
        base = dt.datetime.fromtimestamp(now)
        cand = base.replace(hour=h, minute=mi, second=se, microsecond=0)
        if cand.timestamp() <= now:
            cand += dt.timedelta(days=1)
        return int(cand.timestamp())
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            d = dt.datetime.strptime(s, fmt)
            return int(time.mktime(d.timetuple()))
        except ValueError:
            continue
    raise ValueError("couldn't read that time: %r" % text)


def next_occurrence(start_at: int, recur: str) -> int:
    """Next epoch for a recurring schedule, or 0 for a one-off."""
    if not recur:
        return 0
    base = dt.datetime.fromtimestamp(int(start_at))
    if recur == "daily":
        base += dt.timedelta(days=1)
    elif recur == "weekly":
        base += dt.timedelta(days=7)
    elif recur == "weekdays":
        base += dt.timedelta(days=1)
        while base.weekday() >= 5:
            base += dt.timedelta(days=1)
    else:
        raise ValueError("unknown recurrence %r" % recur)
    return int(time.mktime(base.timetuple()))


def _as_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _window_end(job: dict) -> int:
    return _as_int(job.get("start_at")) + _as_int(job.get("duration")) + \
        _as_int(job.get("pad_end"))


def _record_start(job: dict) -> int:
    return _as_int(job.get("record_start") or job.get("start_at"))


def add(url: str, at: str, duration=3600, pad_start: int = 0, pad_end: int = 0,
        recur: str = "", title: str = "", service: str = "", now=None,
        log=None) -> dict:
    """Schedule a recording. Returns the new job (also saved)."""
    url = (url or "").strip()
    if not url.startswith(("http://", "https://")):
        raise ValueError("recording URL must start with http:// or https://")
    now = time.time() if now is None else float(now)
    recur = (recur or "").strip().lower()
    if recur not in RECUR:
        raise ValueError("recur must be one of: daily, weekly, weekdays (or empty)")
    dur = parse_duration(duration)
    if dur <= 0:
        raise ValueError("duration must be positive")
    pad_start = max(0, int(pad_start or 0))
    pad_end = max(0, int(pad_end or 0))
    start_at = parse_when(at, now=now)
    if recur == "weekdays":
        while dt.datetime.fromtimestamp(start_at).weekday() >= 5:
            start_at = next_occurrence(start_at, "weekdays")
    end = start_at + dur + pad_end
    if end <= now:
        if not recur:
            raise ValueError("that schedule time is in the past")
        cur = start_at
        for _ in range(5000):
            cur = next_occurrence(cur, recur)
            if cur + dur + pad_end > now:
                break
        start_at = cur
    svc = registry.match(url)
    item = {
        "id": uuid.uuid4().hex[:10],
        "url": url,
        "title": title or (svc.name if svc else url),
        "service": service or (svc.id if svc else ""),
        "service_name": svc.name if svc else "",
        "start_at": int(start_at),
        "record_start": int(start_at) - pad_start,
        "duration": int(dur),
        "pad_start": pad_start,
        "pad_end": pad_end,
        "recur": recur,
        "enabled": True,
        "status": "scheduled",       # scheduled | running | done | failed | missed | canceled
        "added": int(now),
        "last_run": 0,
        "last_error": "",
        "runs": [],
    }
    with config.STATE_LOCK:
        items = load()
        items.append(item)
        save(items)
    if log:
        log.info("DVR scheduled: %s at %s for %ds%s" % (
            item["title"], time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(start_at)),
            dur, (" (%s)" % recur) if recur else ""))
    return item


def remove(job_id: str) -> bool:
    with config.STATE_LOCK:
        items = load()
        keep = [i for i in items if i.get("id") != job_id]
        if len(keep) == len(items):
            return False
        save(keep)
    return True


def cancel(job_id: str) -> bool:
    with config.STATE_LOCK:
        items = load()
        changed = False
        for it in items:
            if it.get("id") == job_id and it.get("status") in ("scheduled", "missed"):
                it["status"] = "canceled"
                it["enabled"] = False
                changed = True
                break
        if changed:
            save(items)
    return changed


def _advance_missed(job: dict, now: float) -> None:
    cur = _as_int(job.get("start_at"))
    for _ in range(5000):
        cur = next_occurrence(cur, job.get("recur") or "")
        if not cur:
            break
        job["start_at"] = cur
        if _window_end(job) > now:
            break
    job["record_start"] = _as_int(job.get("start_at")) - _as_int(job.get("pad_start"))


def due_jobs(now=None) -> list:
    now = time.time() if now is None else float(now)
    out = []
    for job in load():
        if not job.get("enabled", True) or job.get("status") != "scheduled":
            continue
        if now >= _record_start(job) and now < _window_end(job):
            out.append(job)
    return out


def _reschedule(job: dict, now: float):
    nxt = _as_int(job.get("start_at"))
    for _ in range(5000):
        nxt = next_occurrence(nxt, job.get("recur") or "")
        if not nxt or nxt > now:
            break
    job["start_at"] = _as_int(nxt)
    job["record_start"] = max(0, _as_int(nxt) - _as_int(job.get("pad_start")))
    job["status"] = "scheduled"
    job["enabled"] = True


def _recover_stale_running(items: list, now: float, grace: int = 120,
                           queue=None) -> list:
    """Jobs stuck in 'running' (app closed mid-recording, queued item canceled
    or removed) never got mark_finished. Recover them once their window +
    grace has passed so they recur again instead of wedging forever. A job
    whose queue item is still active (e.g. paused) is not stale yet."""
    active_jobs = set()
    for it in (getattr(queue, "items", None) or []) if queue is not None else []:
        if (getattr(it, "job_id", "") and
                getattr(it, "status", "") in ("queued", "resolving", "downloading")):
            active_jobs.add(it.job_id)
    fixed = []
    for job in items:
        if job.get("status") != "running":
            continue
        if now <= _window_end(job) + int(grace):
            continue
        if job.get("id") in active_jobs:
            continue
        job["last_error"] = "recording never reported completion"
        raw_runs = job.get("runs")
        runs = list(raw_runs) if isinstance(raw_runs, list) else []
        runs.append({"at": int(now), "ok": False, "error": job["last_error"]})
        job["runs"] = runs[-20:]
        job["last_run"] = int(now)
        if job.get("recur"):
            _reschedule(job, now)
        else:
            job["status"] = "failed"
        fixed.append(job.get("id"))
    return fixed


def tick(now=None, queue=None, download=None, log=None) -> dict:
    """Start any due recordings: queue them (GUI) or call download(url,
    duration=..., job_id=...). Returns {'started': [...], 'missed': [...]}."""
    now = time.time() if now is None else float(now)
    started, missed, actions = [], [], []
    with config.STATE_LOCK:
        items = load()
        missed.extend(_recover_stale_running(items, now, queue=queue))
        for job in items:
            if not job.get("enabled", True) or job.get("status") != "scheduled":
                continue
            rs, end = _record_start(job), _window_end(job)
            if now >= end:
                job["last_error"] = "missed scheduled window"
                missed.append(job.get("id"))
                if job.get("recur"):
                    _advance_missed(job, now)
                    job["status"] = "scheduled"
                else:
                    job["status"] = "missed"
                continue
            if now < rs:
                continue
            remaining = max(1, int(end - now))
            job_id = job.get("id") or ""
            job_url = job.get("url") or ""
            job["status"] = "running"
            job["actual_start"] = int(now)
            job["actual_duration"] = remaining
            job["last_error"] = ""
            actions.append(job)
            started.append({"id": job_id, "url": job_url,
                            "title": job.get("title") or job_url,
                            "duration": remaining})
        if actions or missed:
            save(items)
    for job, entry in zip(actions, started):
        remaining = entry["duration"]
        job_id = job.get("id") or ""
        job_url = job.get("url") or ""
        if queue is not None:
            try:
                queue.add(job_url, duration=remaining, job_id=job_id)
                entry["queued"] = True
            except Exception as ex:
                entry["queued"] = False
                entry["error"] = str(ex)[:160]
                mark_finished(job_id, ok=False, error=str(ex)[:160], now=now)
        elif download is not None:
            try:
                res = download(job_url, duration=remaining, job_id=job_id)
                ok = bool((res or {}).get("files")) if isinstance(res, dict) else bool(res)
                err = "" if ok else "recording produced no file"
                mark_finished(job_id, ok=ok, error=err, now=now)
                entry["ok"] = ok
                if err:
                    entry["error"] = err
            except Exception as ex:
                mark_finished(job_id, ok=False, error=str(ex)[:160], now=now)
                entry["ok"] = False
                entry["error"] = str(ex)[:160]
            if log:
                log.info("DVR %s: %s" % (job.get("title") or job_url,
                                         "ok" if entry.get("ok") else entry.get("error", "failed")))
        else:
            entry["queued"] = False
            entry["ok"] = False
            entry["error"] = "no delivery target"
            mark_finished(job_id, ok=False, error="no delivery target", now=now)
    if log:
        for jid in missed:
            log.warn("DVR missed scheduled window: %s" % jid)
    return {"started": started, "missed": missed}


def mark_finished(job_id: str, ok: bool = True, error: str = "", now=None) -> bool:
    """Finish a running job: schedule recurrence or mark done/failed.
    Idempotent: a late/duplicate completion for a job that is no longer
    running is ignored so it can't advance a recurrence twice."""
    now = time.time() if now is None else float(now)
    with config.STATE_LOCK:
        items = load()
        job = next((i for i in items if i.get("id") == job_id), None)
        if not job or job.get("status") != "running":
            return False
        job["last_run"] = int(now)
        job["last_error"] = error or ""
        raw_runs = job.get("runs")
        runs = list(raw_runs) if isinstance(raw_runs, list) else []
        runs.append({"at": int(now), "ok": bool(ok), "error": error or ""})
        job["runs"] = runs[-20:]
        if job.get("recur"):
            nxt = _as_int(job.get("start_at"))
            for _ in range(5000):
                nxt = next_occurrence(nxt, job.get("recur") or "")
                if not nxt or nxt > now:
                    break
            job["start_at"] = _as_int(nxt)
            job["record_start"] = max(0, _as_int(nxt) - _as_int(job.get("pad_start")))
            job["status"] = "scheduled"
            # a completed/aborted recording no longer counts as running
            job["enabled"] = True
        else:
            job["status"] = "done" if ok else "failed"
        save(items)
    return True


def channels(service: str = "", log=None) -> list:
    """Live channel lineup from FTA's live resolvers: [{service, service_name,
    title, id, url}]. Network failures are reported and skipped."""
    want = (service or "").strip().lower()
    aliases = {"cbc": "cbcgem", "cbcgem": "cbcgem", "pluto": "plutotv",
               "plutotv": "plutotv", "xumo": "xumo"}
    if want:
        want = aliases.get(want, want)
    out = []
    if not want or want == "cbcgem":
        try:
            from .resolvers import cbc_live
            for ch in cbc_live.live_channels():
                if not isinstance(ch, dict):
                    continue
                slug = str(ch.get("slug") or ch.get("id_media") or "")
                out.append({"service": "cbcgem", "service_name": "CBC Gem",
                            "title": str(ch.get("title") or slug),
                            "id": slug, "url": "https://gem.cbc.ca/live/" + slug})
        except Exception as ex:
            if log:
                log.warn("DVR channels: CBC Gem lineup failed: %s" % ex)
    if not want or want == "xumo":
        try:
            from .resolvers import fast
            for ch in fast.live_channels():
                if not isinstance(ch, dict):
                    continue
                cid = str(ch.get("id") or "")
                out.append({"service": "xumo", "service_name": "Xumo Play",
                            "title": str(ch.get("title") or ("Channel " + cid)),
                            "id": cid, "url": "https://www.xumo.tv/live/" + cid})
        except Exception as ex:
            if log:
                log.warn("DVR channels: Xumo lineup failed: %s" % ex)
    if not want or want == "plutotv":
        try:
            from .resolvers import pluto
            for ch in pluto._channels():
                if not isinstance(ch, dict):
                    continue
                slug = str(ch.get("slug") or "")
                if not slug:
                    continue
                out.append({"service": "plutotv", "service_name": "Pluto TV",
                            "title": str(ch.get("name") or slug),
                            "id": slug,
                            "url": "https://pluto.tv/en/live-tv/" + slug})
        except Exception as ex:
            if log:
                log.warn("DVR channels: Pluto TV lineup failed: %s" % ex)
    if not want or want in ("sbs-ondemand", "sbs"):
        try:
            from .resolvers import au
            for ch in au.sbs_live_channels():
                if not isinstance(ch, dict):
                    continue
                slug = str(ch.get("slug") or "")
                out.append({"service": "sbs-ondemand", "service_name": "SBS On Demand",
                            "title": str(ch.get("title") or slug),
                            "id": ch.get("slug") or ch.get("mpx_id"),
                            "url": str(ch.get("url") or (
                                "https://www.sbs.com.au/ondemand/live/" + slug))})
        except Exception as ex:
            if log:
                log.warn("DVR channels: SBS live guide failed: %s" % ex)
    if want and want not in ("cbcgem", "xumo", "plutotv", "sbs-ondemand", "sbs"):
        return []
    if want == "sbs":
        out = [r for r in out if r["service"] == "sbs-ondemand"]
    out.sort(key=lambda r: (r["service"], r["title"].lower()))
    return out
