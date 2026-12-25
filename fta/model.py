"""Core data model: what FTA resolved and how to fetch it."""
from __future__ import annotations

import time
from dataclasses import dataclass, field, asdict


class FtaError(Exception):
    """Base error with a user-presentable message."""


class ResolveError(FtaError):
    """The link could not be turned into a downloadable plan."""


class DownloadError(FtaError):
    """A download failed."""


class DownloadCanceled(FtaError):
    """The download was canceled by the user."""


class KeyError_(FtaError):
    """Content keys could not be obtained."""


@dataclass
class StreamVariant:
    url: str
    kind: str = "page"          # hls | dash | mp4 | webm | page | embed
    quality: str = ""           # "1080p", "auto", ...
    headers: dict = field(default_factory=dict)
    drm: str = ""               # "" | "widevine" | "playready" | "fairplay"
    pssh: str = ""              # base64 PSSH box if known
    kid: str = ""               # hex KID if known
    source: str = ""            # how this URL was found (og:video, recipe, yt-dlp...)
    note: str = ""

    def to_dict(self):
        return asdict(self)

    @classmethod
    def from_dict(cls, d):
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})


@dataclass
class MediaPlan:
    service: str = ""
    service_name: str = ""
    title: str = ""
    page_url: str = ""
    streams: list = field(default_factory=list)   # list[StreamVariant]
    subtitles: list = field(default_factory=list)  # list[str] (urls)
    poster: str = ""
    notes: str = ""
    engine: str = "auto"        # auto | yt-dlp | native
    auth: str = "none"          # none | cookies
    created: float = field(default_factory=time.time)
    extra: dict = field(default_factory=dict)

    def to_dict(self):
        d = asdict(self)
        d["streams"] = [s.to_dict() if isinstance(s, StreamVariant) else s for s in self.streams]
        return d

    @classmethod
    def from_dict(cls, d):
        d = dict(d)
        d["streams"] = [StreamVariant.from_dict(s) if isinstance(s, dict) else s
                        for s in d.get("streams", [])]
        keep = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        return cls(**keep)

    def best_stream(self, prefer="", allow_drm=True):
        """Pick the best variant. Prefer clear streams unless allow_drm."""
        if not self.streams:
            return None
        cands = list(self.streams)
        if prefer:
            pref = [s for s in cands if s.kind == prefer]
            if pref:
                cands = pref
        if not allow_drm:
            clear = [s for s in cands if not s.drm]
            if clear:
                cands = clear
        # page/embed fall last
        order = {"hls": 0, "dash": 1, "mp4": 2, "webm": 3, "embed": 4, "page": 5}
        return sorted(cands, key=lambda s: (0 if not s.drm or allow_drm else 1,
                                            order.get(s.kind, 9)))[0]


@dataclass
class ProbeVerdict:
    service_id: str = ""
    service_name: str = ""
    region: str = ""
    verdict: str = ""          # ytdlp_native | recipe | preview | signin | geo | restricted | dead | unknown
    summary: str = ""
    evidence: list = field(default_factory=list)
