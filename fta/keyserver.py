"""Hosted CDM service: license exchange without a device file.

FTA performs the license exchange itself: it posts the challenge to the
service's own license endpoint with the user's own cookies and headers. The
CDM-specific part (building the challenge and parsing the license) can be
delegated to a hosted key service (wv.api.md.sune.app by default):

  1. POST /v1/generate {"pssh": ...}  -> {"id", "request"}  (base64 challenge)
  2. FTA posts the decoded challenge to the license endpoint
  3. POST /v1/extract {"id", "response"} -> {"keys": [{"type","kid","key"}]}

No .wvd device file is needed and no account/API key. It is third-party and
therefore OFF by default (Settings > Tools > Device file, or `fta cdm remote
on`, opts in). The local device-file path (config/cdm/*.wvd) works with no
network third party.
"""
from __future__ import annotations

import base64
import json

from . import config, keys

DEFAULT_URL = "https://wv.api.md.sune.app"


def service_url() -> str:
    return str(config.settings().get("key_service_url") or DEFAULT_URL).rstrip("/")


def enabled() -> bool:
    return bool(config.settings().get("remote_cdm", False))


def _call(path: str, payload: dict, timeout: int = 30) -> dict:
    from . import net
    base = service_url()
    if not base.lower().startswith("https://"):
        raise keys.KeyError_("key service URL must use HTTPS: %s" % base)
    _u, st, body = net.request_bytes(
        base + path, method="POST", timeout=timeout,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json",
                 "User-Agent": net.DEFAULT_UA,
                 "Accept": "application/json"})
    if st != 200:
        raise keys.KeyError_("key service answered HTTP %s" % st)
    try:
        out = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        raise keys.KeyError_("key service returned an unreadable response")
    return out if isinstance(out, dict) else {}


def generate(pssh_b64: str, timeout: int = 30) -> tuple:
    """(session id, challenge bytes) for a PSSH via the hosted service."""
    out = _call("/v1/generate", {"pssh": pssh_b64}, timeout=timeout)
    req = out.get("request") or ""
    if not out.get("id") or not req:
        raise keys.KeyError_("key service returned no challenge")
    try:
        challenge = base64.b64decode(req)
    except Exception as ex:
        raise keys.KeyError_("key service challenge is not base64 (%s)" % ex)
    return out["id"], challenge


def extract(session_id: str, license_bytes: bytes, timeout: int = 30) -> list:
    """Content keys from a license response via the hosted service."""
    out = _call("/v1/extract",
                {"id": session_id,
                 "response": base64.b64encode(license_bytes or b"").decode()},
                timeout=timeout)
    got = []
    raw_keys = out.get("keys")
    for k in (raw_keys if isinstance(raw_keys, list) else []):
        if not isinstance(k, dict):
            continue
        if k.get("type") != "CONTENT" or not k.get("kid") or not k.get("key"):
            continue
        got.append({"kid": str(k["kid"]).replace("-", "").lower(),
                    "key": str(k["key"]), "type": "CONTENT"})
    if not got:
        raise keys.KeyError_("key service found no content keys in the license")
    return got


def fetch_keys_remote(pssh_b64: str, license_url: str, service: str = "",
                      headers: dict | None = None, cookie_file=None,
                      content_id: str = "", kid: str = "", timeout: int = 30,
                      log=None, route=None) -> list:
    """Full license exchange with the hosted CDM instead of a local device.

    Returns {"kid","key","type"} dicts and caches them like any other key
    source, so later downloads of the same title skip the exchange entirely.
    """
    if pssh_b64 or kid or content_id:
        hit = keys.cached_keys(pssh_b64, kid, content_id)
        cached = hit.get("keys") if isinstance(hit, dict) else hit
        if cached:
            if log:
                log.info("keys present in cache")
            return cached
    if not license_url:
        raise keys.KeyError_("no license endpoint is known for this service")
    if log:
        log.info("requesting keys via the hosted CDM service")
    session_id, challenge = generate(pssh_b64, timeout=timeout)
    from . import net
    kw = {"data": challenge, "method": "POST", "timeout": timeout,
          "headers": keys.build_license_headers(service, headers),
          "cookie_file": cookie_file}
    if route is not None:
        kw["route"] = route
    _u, _st, body = net.request_bytes(license_url, **kw)
    got = extract(session_id, body, timeout=timeout)
    keys.put_cached_keys(got, pssh_b64, kid, content_id,
                         service=service or "remote-cdm")
    if log:
        log.info("keys received via hosted CDM (%d)" % len(got))
    return got


def status() -> dict:
    return {"enabled": enabled(), "url": service_url()}
