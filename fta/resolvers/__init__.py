"""Resolver registry: service_id/resolver name -> callable(url, log) -> MediaPlan."""
from __future__ import annotations

from . import previews, generic, au, nz, pluto, archive, fast, cbc_live


RESOLVERS = {
    # big-service public preview layers
    "paramountplus": previews.pplus_preview,
    "appletv": previews.apple_preview,
    "netflix": previews.netflix_preview,
    "plex": previews.plex_preview,
    "stan": previews.stan_preview,
    # Australia
    "abc-iview": au.iview,
    "7plus": au.sevenplus,
    "9now": au.ninenow,
    "10play": au.tenplay,
    "sbs-ondemand": au.sbs,
    # New Zealand
    "threenow": nz.threenow,
    "rnz": nz.rnz,
    "tvnz": nz.tvnz,
    # US free live channels
    "plutotv": pluto.pluto,
    "xumo": fast.xumo,
    # Canada
    "cbcgem": cbc_live.cbc_live,
    # the lost-media vault
    "archive": archive.archive,
    # generic page reader (used as fallback, not a service resolver)
    "@generic": generic.resolve_generic,
    # direct media links (m3u8/mpd/mp4/mp3 ...)
    "@direct": generic.direct_media_plan,
}


def register(sid: str, fn):
    RESOLVERS[sid] = fn


def get(sid: str):
    return RESOLVERS.get(sid)

