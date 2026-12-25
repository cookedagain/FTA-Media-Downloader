"""Download queue: resolves links, runs jobs on worker threads, reports events."""
from __future__ import annotations

import queue as queue_mod
import threading
import time
import uuid

from . import config, pipeline, registry, sizes as _sizes
from .model import FtaError, DownloadCanceled

# Re-exported here so queue-related callers/tests can use the size helpers
# alongside QueueItem without importing the helper module directly.
SIZE_PRINT = _sizes.SIZE_PRINT
SIZE_GAP_SECONDS = _sizes.SIZE_GAP_SECONDS


def sizes_from_output(text):
    return _sizes.sizes_from_output(text)


def size_text(n):
    return _sizes.size_text(n)


class QueueItem:
    def __init__(self, url: str, service: str = "", service_name: str = "",
                 duration: int = 0, job_id: str = "", audio_only: bool = False):
        self.id = uuid.uuid4().hex[:10]
        self.url = url
        self.title = ""
        self.service = service
        self.service_name = service_name
        self.status = "queued"   # queued | resolving | downloading | done | error | canceled
        self.progress = 0.0
        self.error = ""
        self.files = []
        self.plan = None
        self.duration = int(duration or 0)
        self.job_id = job_id
        self.sub_id = ""
        self.sub_entry = None
        self.audio_only = bool(audio_only)
        self.speed = ""
        self.eta = ""
        self.size = ""
        self.size_bytes = None
        self.created = time.time()
        self.started = 0.0
        self.finished = 0.0
        self.cancel_event = threading.Event()

    def to_dict(self):
        return {
            "id": self.id, "url": self.url, "title": self.title,
            "service": self.service, "service_name": self.service_name,
            "status": self.status, "progress": self.progress, "error": self.error,
            "files": self.files, "created": self.created, "started": self.started,
            "finished": self.finished, "duration": self.duration,
            "job_id": self.job_id, "sub_id": self.sub_id,
            "audio_only": self.audio_only,
            "speed": self.speed, "eta": self.eta,
            "size": self.size, "size_bytes": self.size_bytes,
        }


class DownloadQueue:
    """Thread-safe queue. Callbacks: on_event(kind, item) for add/update/done."""

    def __init__(self, max_workers=None, outdir=None, log=None,
                 episode_picker=None):
        cfg = config.settings()
        self.max_workers = max(1, int(max_workers or cfg.get("max_concurrent") or 2))
        self.outdir = outdir
        self.log = log or config.log("queue")
        self.episode_picker = episode_picker
        self.items = []
        self._by_id = {}
        self._lock = threading.Lock()
        self._pending = queue_mod.Queue()
        self._workers = []
        self._worker_stops = {}
        self._listeners = []
        self._stopping = False
        self._canceled = set()
        self._pause = threading.Event()
        self._pause.set()  # set = running; clear = paused
        self.retry_delay = 1.0
        self.start()

    # ---- events ----
    def add_listener(self, cb):
        self._listeners.append(cb)

    def _emit(self, kind, item):
        for cb in list(self._listeners):
            try:
                cb(kind, item)
            except Exception:
                pass

    # ---- public api ----
    def add(self, url: str, duration: int = 0, job_id: str = "",
            sub_id: str = "", sub_entry=None, audio_only: bool = False) -> QueueItem:
        url = (url or "").strip()
        with self._lock:
            for it in self.items:
                if it.url == url and it.status in ("queued", "resolving", "downloading"):
                    same_job = not job_id or not it.job_id or it.job_id == job_id
                    same_sub = not sub_id or not it.sub_id or it.sub_id == sub_id
                    if not (same_job and same_sub):
                        continue
                    if sub_id and not it.sub_id:
                        it.sub_id, it.sub_entry = sub_id, sub_entry
                    if job_id and not it.job_id:
                        it.job_id = job_id
                    if duration and not it.duration:
                        it.duration = int(duration)
                    if audio_only:
                        it.audio_only = True
                    return it  # already active - never queue the same link twice
            svc = registry.match(url)
            item = QueueItem(url, svc.id if svc else "", svc.name if svc else "",
                             duration=duration, job_id=job_id,
                             audio_only=audio_only)
            item.sub_id = sub_id or ""
            item.sub_entry = sub_entry
            self.items.append(item)
            self._by_id[item.id] = item
        self._emit("add", item)
        self._pending.put(item.id)
        return item

    def add_many(self, urls):
        return [self.add(u) for u in urls if u and str(u).strip()]

    def add_many_for_sub(self, sub_id: str, entries: list,
                         audio_only: bool = False):
        """Queue subscription entries with provenance so downloads can be
        recorded against the subscription (retention/pruning)."""
        out = []
        for e in entries or []:
            u = e.get("url") if isinstance(e, dict) else str(e)
            if u:
                out.append(self.add(u, sub_id=sub_id, sub_entry=e,
                                    audio_only=audio_only))
        return out

    def get(self, item_id):
        return self._by_id.get(item_id)

    def cancel(self, item_id):
        with self._lock:
            item = self._by_id.get(item_id)
            if not item:
                return
            item.cancel_event.set()
            self._canceled.add(item_id)
            was_queued = item.status == "queued"
            if was_queued:
                item.status = "canceled"
                item.error = "canceled"
                item.finished = time.time()
            active = item.status in ("resolving", "downloading")
        if was_queued:
            self._emit("update", item)
            self._emit("done", item)
        elif active:
            self._emit("update", item)

    def clear_finished(self):
        with self._lock:
            keep = []
            for it in self.items:
                if it.status in ("done", "error", "canceled"):
                    self._by_id.pop(it.id, None)
                else:
                    keep.append(it)
            removed = [it for it in self.items if it not in keep]
            self.items = keep
        for it in removed:
            self._emit("remove", it)

    def active_count(self) -> int:
        return sum(1 for it in self.items if it.status in ("queued", "resolving", "downloading"))

    def pause(self):
        """Hold queued items; the current downloads finish (or cancel)."""
        self._pause.clear()

    def resume(self):
        self._pause.set()

    def is_paused(self) -> bool:
        return not self._pause.is_set()

    def start(self):
        with self._lock:
            self._stopping = False
            live = []
            for t in self._workers:
                if t.is_alive():
                    live.append(t)
                else:
                    self._worker_stops.pop(t, None)
            self._workers = live
            while len(self._workers) < self.max_workers:
                self._spawn()

    def _spawn(self):
        stop = threading.Event()
        t = threading.Thread(target=self._worker, args=(stop,),
                             name="fta-worker-%d" % len(self._workers),
                             daemon=True)
        self._worker_stops[t] = stop
        self._workers.append(t)
        t.start()

    def set_max_workers(self, n: int):
        """Change the live worker count (settings apply immediately)."""
        try:
            n = max(1, int(n or 1))
        except (TypeError, ValueError):
            return
        with self._lock:
            self.max_workers = n
            for t in list(self._workers):
                if not t.is_alive():
                    self._worker_stops.pop(t, None)
            self._workers = [t for t in self._workers if t.is_alive()]
            while len(self._workers) > n:
                t = self._workers.pop()
                ev = self._worker_stops.pop(t, None)
                if ev is not None:
                    ev.set()
            while len(self._workers) < n:
                self._spawn()

    def stop(self):
        canceled = []
        with self._lock:
            self._stopping = True
            self._pause.set()
            for it in list(self.items):
                if it.status == "queued":
                    it.cancel_event.set()
                    it.status = "canceled"
                    it.error = "canceled"
                    it.finished = time.time()
                    canceled.append(it)
                elif it.status in ("resolving", "downloading"):
                    it.cancel_event.set()
            workers = list(self._workers)
            for t in workers:
                ev = self._worker_stops.pop(t, None)
                if ev is not None:
                    ev.set()
                self._pending.put(None)
            self._workers = []
        for it in canceled:
            self._emit("update", it)
            self._emit("done", it)

    # ---- worker ----
    def _worker(self, stop=None):
        stop = stop or threading.Event()
        while True:
            while not self._pause.wait(0.2):
                if self._stopping or stop.is_set():
                    return
            if self._stopping or stop.is_set():
                return
            try:
                item_id = self._pending.get(timeout=0.2)
            except queue_mod.Empty:
                continue
            if item_id is None:
                if self._stopping or stop.is_set():
                    return
                continue
            if self._stopping or stop.is_set():
                if not self._stopping:
                    self._pending.put(item_id)
                return
            while not self._pause.wait(0.2):
                if self._stopping or stop.is_set():
                    break
            if self._stopping or stop.is_set():
                if not self._stopping:
                    self._pending.put(item_id)
                return
            item = self._by_id.get(item_id)
            if not item or item.status == "canceled" or item_id in self._canceled:
                continue
            self._process(item)

    def _process(self, item: QueueItem):
        try:
            retries = max(0, int(config.settings().get("auto_retry") or 0))
        except (TypeError, ValueError):
            retries = 0
        if getattr(item, "job_id", ""):
            retries = 0  # DVR jobs are finalised on the first result
        for attempt in range(retries + 1):
            item.status = "resolving"
            item.error = ""
            item.started = time.time()
            self._emit("update", item)
            try:
                plan = pipeline.resolve(item.url, log=self.log)
                item.plan = plan
                item.title = plan.title
                if plan.service:
                    item.service = plan.service
                if plan.service_name:
                    item.service_name = plan.service_name
                episodes = plan.extra.get("episodes") or []
                picked = None
                if (len(episodes) > 1 and self.episode_picker
                        and config.settings().get("ask_episodes", True)):
                    try:
                        picked = self.episode_picker(plan, item)
                    except Exception as ex:
                        picked = None
                        if self.log:
                            self.log.warn("episode picker failed (%s) - queueing all" % ex)
                    if isinstance(picked, list) and not picked:
                        item.title = "%s (no episodes selected)" % (plan.title or item.title or "")
                        item.progress = 100.0
                        item.status = "canceled"
                        item.finished = time.time()
                        self._emit("done", item)
                        self._emit("update", item)
                        return
                    if isinstance(picked, list):
                        wanted = {(e.get("url") if isinstance(e, dict) else e)
                                  for e in picked}
                        episodes = [e for e in episodes
                                    if (e.get("url") if isinstance(e, dict) else e) in wanted]
                if episodes:
                    existing = {it.url for it in self.items}
                    added = 0
                    for ep in episodes:
                        u = ep.get("url") if isinstance(ep, dict) else ep
                        if u and u not in existing:
                            existing.add(u)
                            entry = ep if isinstance(ep, dict) else item.sub_entry
                            self.add(u, sub_id=item.sub_id, sub_entry=entry,
                                     audio_only=item.audio_only)
                            added += 1
                    item.title = "%s (%d episodes queued)" % (plan.title or item.title, added)
                    item.progress = 100.0
                    item.status = "done" if added else "error"
                    if not added:
                        item.error = "every episode is already in the queue"
                    item.finished = time.time()
                    self._emit("done", item)
                    self._emit("update", item)
                    return
                if item.id in self._canceled or item.cancel_event.is_set():
                    item.status = "canceled"
                    item.error = "canceled"
                    item.finished = time.time()
                    self._emit("done", item)
                    self._emit("update", item)
                    return
                item.status = "downloading"
                self._emit("update", item)

                def on_progress(kind, data):
                    if kind == "progress":
                        item.progress = float(data.get("percent") or 0.0)
                        if data.get("speed"):
                            item.speed = str(data.get("speed"))
                        if data.get("eta"):
                            item.eta = str(data.get("eta"))
                        self._emit("update", item)

                dl_kw = {"outdir": self.outdir, "progress": on_progress, "log": self.log,
                         "cancel_event": item.cancel_event}
                if item.duration:
                    dl_kw["duration"] = int(item.duration)
                if getattr(item, "audio_only", False):
                    dl_kw["audio_only"] = True
                res = pipeline.download(plan, **dl_kw)
                if item.cancel_event.is_set():
                    raise DownloadCanceled("download canceled")
                item.files = res.get("files", [])
                item.progress = 100.0
                if res.get("ok") and item.sub_id:
                    try:
                        from . import subscriptions
                        subscriptions.record_download(item.sub_id, item.sub_entry,
                                                      item.files)
                    except Exception as ex:
                        if self.log:
                            self.log.warn("couldn't record subscription download: %s" % ex)
                item.status = "done" if res.get("ok") else "error"
                if not res.get("ok"):
                    item.error = "download produced no file"
            except DownloadCanceled:
                item.status = "canceled"
                item.error = "canceled"
            except FtaError as ex:
                item.status = "error"
                item.error = str(ex)
                self.log.error("%s: %s" % (item.url[:70], ex))
            except Exception as ex:  # keep the worker alive on any surprise
                item.status = "error"
                item.error = "%s: %s" % (type(ex).__name__, ex)
                self.log.error("unexpected error on %s: %r" % (item.url[:70], ex))
            if (item.status == "error" and attempt < retries
                    and not item.cancel_event.is_set()
                    and item.id not in self._canceled):
                item.progress = 0.0
                item.speed = ""
                item.eta = ""
                self._emit("update", item)
                delay = float(getattr(self, "retry_delay", 1.0)) * (attempt + 1)
                if item.cancel_event.wait(max(0.0, delay)):
                    item.status = "canceled"
                    item.error = "canceled"
                else:
                    item.status = "queued"
                    item.error = ""
                    self._emit("update", item)
                    continue
            break
        item.finished = time.time()
        self._emit("done", item)
        self._emit("update", item)
