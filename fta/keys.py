"""Content key layer.

Protected streams are decrypted with keys obtained from the service's license
endpoint, using a Widevine device file supplied by the user (a .wvd in
config/cdm/, config/cdm/device.b64 or FTA_CDM). The layer:

  1. reads the manifest (MPD / HLS) and extracts the protection header (PSSH)
     and key id,
  2. requests content keys from the service's license endpoint with a local
     device module (pywidevine, vendored under libs/), reusing the user's own
     session cookies where the service requires a signed-in session,
  3. caches keys in data/keys.json keyed by content id / PSSH,
  4. decrypts downloaded segments (mp4decrypt or ffmpeg) and remuxes with ffmpeg.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import sys
import time
from pathlib import Path

from . import config
from .model import KeyError_

KEY_LAYER_UNAVAILABLE = (
    "this service's streams are protected and no device file is configured "
    "(put a .wvd in config/cdm/)"
)

_PSSH_RE = re.compile(r"<cenc:pssh[^>]*>\s*([A-Za-z0-9+/=\s]+?)\s*</cenc:pssh>")
_MPD_KID_RE = re.compile(r'default_KID="([0-9a-fA-F-]{32,36})"')
_WV_SYSTEM_ID = "edef8ba9-79d6-4ace-a3c8-27dcd51d21ed"
_PR_SYSTEM_ID = "9a04f379-89d6-4d57-b7ce-8c2a9a57e7b4"
# License endpoint spelled out in the manifest itself: LaURL attribute
# (older MPDs) / <LaURL> element / drm:license element.
_MPD_LAURL_RE = re.compile(
    r'<[a-zA-Z:]*LaURL[^>]*>([^<]+)</[a-zA-Z:]*LaURL>'
    r'|(?:laurl|licenseurl|licen[cs]eurl)\s*=\s*"([^"]+)"', re.I)
_MPD_CP_RE = re.compile(
    r"<(?:[A-Za-z_][\w.-]*:)?ContentProtection\b[^>]*?"
    r"(?:/>|>.*?</(?:[A-Za-z_][\w.-]*:)?ContentProtection>)", re.S | re.I)


def _kid_bytes(kid: str) -> bytes:
    k = (kid or "").strip().replace("-", "").lower()
    if k.startswith("urn:uuid:"):
        k = k[9:]
    if len(k) != 32 or not re.fullmatch(r"[0-9a-f]{32}", k):
        return b""
    return bytes.fromhex(k)


_PR_KID_RE = re.compile(r"<KID[^>]*>\s*([^<]+?)\s*</KID>", re.I)
_PR_KID_ATTR_RE = re.compile(r"<KID[^>]*\bVALUE\s*=\s*[\"']([^\"']+)[\"']", re.I)


def _pr_record_text(data: bytes) -> str:
    """Decode a PlayReady PRO record (normally UTF-16LE XML, sometimes UTF-8)."""
    if not data:
        return ""
    encodings = []
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        encodings = ["utf-16"]
    elif b"\x00" in data:
        encodings = ["utf-16le", "utf-16be", "utf-16"]
    encodings.append("utf-8")
    for enc in encodings:
        try:
            text = data.decode(enc)
        except Exception:
            continue
        if "<" in text:
            return text.lstrip("\ufeff")
    return data.decode("utf-8", errors="replace").lstrip("\ufeff")


def parse_playready_pssh(pssh_b64: str) -> str:
    """Pull the key id out of a PlayReady PSSH (the PRO object).

    PlayReady wraps its key id as a base64 GUID inside an XML record, with
    the first three fields byte-swapped; returns the normalized lowercase
    hex KID (same order Widevine expects), or "" when it can't be parsed.
    """
    import base64
    import struct
    if not pssh_b64:
        return ""
    try:
        raw = base64.b64decode("".join(pssh_b64.split()))
    except Exception:
        return ""
    # An MPD's <cenc:pssh> carries the whole PSSH box (size, 'pssh', flags,
    # system id, data size, data). Inside, PlayReady's InitData is the PRO
    # object. A bare PRO object (no box header) is accepted too.
    if len(raw) >= 32 and raw[4:8] == b"pssh":
        if raw[12:28].hex() != _PR_SYSTEM_ID.replace("-", ""):
            return ""  # not a PlayReady box
        size, = struct.unpack("<I", raw[28:32])
        raw = raw[32:32 + size]
    # PRO: 4-byte length, 2-byte record count, records (type, len, data)
    try:
        _total, = struct.unpack("<I", raw[:4])
        count, = struct.unpack("<H", raw[4:6])
        pos = 6
        for _ in range(count):
            _type, size = struct.unpack("<HH", raw[pos:pos + 4])
            data = raw[pos + 4:pos + 4 + size]
            pos += 4 + size
            if _type == 1:
                text = _pr_record_text(data)
                m = _PR_KID_RE.search(text) or _PR_KID_ATTR_RE.search(text)
                if not m:
                    return ""
                guid = base64.b64decode("".join(m.group(1).split()))
                if len(guid) != 16:
                    return ""
                std = (bytes((guid[3], guid[2], guid[1], guid[0]))
                       + bytes((guid[5], guid[4]))
                       + bytes((guid[7], guid[6]))
                       + guid[8:16])
                return std.hex()
    except Exception:
        return ""
    return ""


def pssh_from_kid(kid: str) -> str:
    """Build a minimal Widevine PSSH box (base64) from a key id.

    Many manifests expose only the KID (cenc:default_KID / skd://) and no
    PSSH; license servers accept the generic single-KID box for most content.
    """
    raw = _kid_bytes(kid)
    if len(raw) != 16:
        return ""
    data = b"\x12\x10" + raw  # WidevinePsshData: field 2 (key ids), 16 bytes
    system = _kid_bytes(_WV_SYSTEM_ID)
    payload = b"\x00\x00\x00\x00" + system + len(data).to_bytes(4, "big") + data
    box = (len(payload) + 8).to_bytes(4, "big") + b"pssh" + payload
    import base64
    return base64.b64encode(box).decode("ascii")


def _libs_path():
    p = config.libs_dir()
    if p.is_dir() and str(p) not in sys.path:
        sys.path.insert(0, str(p))


def cdm_dir() -> Path:
    return config.config_dir() / "cdm"


def _decode_b64_device(text) -> bytes:
    """Decode a base64 device blob (plain, data-URL, or wrapped across lines)."""
    import base64
    s = (text or "").strip()
    if not s:
        raise ValueError("empty text")
    if s.startswith("data:"):
        s = s.split(",", 1)[-1]
    s = "".join(s.split())
    pad = "=" * (-len(s) % 4)
    return base64.b64decode(s + pad, validate=False)


def _materialize_b64_device():
    """Decode a base64 device supplied via FTA_CDM_B64 or config/cdm/device.b64
    into config/cdm/device.wvd (returns the path, or None)."""
    text = os.environ.get("FTA_CDM_B64", "")
    if not text:
        f = cdm_dir() / "device.b64"
        try:
            text = f.read_text(encoding="utf-8", errors="replace") if f.is_file() else ""
        except OSError:
            text = ""
    if not text.strip():
        return None
    try:
        raw = _decode_b64_device(text)
    except Exception:
        return None
    if not raw.startswith(b"WVD"):
        return None
    try:
        d = cdm_dir()
        d.mkdir(parents=True, exist_ok=True)
        dest = d / "device.wvd"
        if not dest.exists() or dest.read_bytes() != raw:
            config.atomic_write_bytes(dest, raw)
        return dest
    except OSError:
        return None


def find_device():
    env = os.environ.get("FTA_CDM")
    if env and Path(env).is_file():
        return Path(env)
    dev = _materialize_b64_device()
    if dev is not None:
        return dev
    d = cdm_dir()
    if d.is_dir():
        for pat in ("device.wvd", "*.wvd", "*.bin"):
            for f in sorted(d.glob(pat)):
                return f
    return None


def key_layer_ready() -> bool:
    if find_device() is None:
        return False
    try:
        _libs_path()
        import importlib
        importlib.import_module("pywidevine")
        return True
    except Exception:
        return False


def device_file():
    """The configured device file path (or None)."""
    return find_device()


def _validate_device(path) -> tuple:
    """Try loading the device file with the bundled library. -> (ok, message)."""
    try:
        _libs_path()
        from pywidevine.device import Device
        dev = Device.load(str(path))
        level = getattr(dev, "security_level", None) or getattr(dev, "securityLevel", None)
        extra = (" (level %s)" % level) if level else ""
        return True, "device file loaded%s" % extra
    except Exception as ex:
        return False, "that file isn't a usable device file (%s)" % str(ex)[:120]


def install_device(path) -> tuple:
    """Copy a user-supplied .wvd into config/cdm/device.wvd after validating it.
    -> (ok, message)."""
    src = Path(path)
    if not src.is_file():
        return False, "no such file: %s" % path
    if src.suffix.lower() != ".wvd":
        return False, "expected a .wvd device file"
    ok, msg = _validate_device(src)
    if not ok:
        return False, msg
    d = cdm_dir()
    d.mkdir(parents=True, exist_ok=True)
    dest = d / "device.wvd"
    try:
        config.atomic_write_bytes(dest, src.read_bytes())
    except OSError as ex:
        return False, "couldn't save the device file (%s)" % ex
    return True, "device file saved to %s" % dest


def install_device_base64(text, validate=True) -> tuple:
    """Decode a base64 device blob (a .wvd's bytes in base64) and store it as
    config/cdm/device.wvd. -> (ok, message)."""
    try:
        raw = _decode_b64_device(text)
    except Exception as ex:
        return False, "that isn't valid base64 (%s)" % str(ex)[:80]
    if len(raw) < 16:
        return False, "decoded data is too short for a device file"
    if not raw.startswith(b"WVD"):
        return False, "decoded data doesn't look like a .wvd device file (missing WVD header)"
    d = cdm_dir()
    d.mkdir(parents=True, exist_ok=True)
    cand = d / "device.candidate.wvd"
    try:
        config.atomic_write_bytes(cand, raw)
    except OSError as ex:
        return False, "couldn't write the device file (%s)" % ex
    if validate:
        ok, msg = _validate_device(cand)
        if not ok:
            try:
                cand.unlink()
            except OSError:
                pass
            return False, msg
    dest = d / "device.wvd"
    try:
        os.replace(str(cand), str(dest))
    except OSError as ex:
        try:
            cand.unlink()
        except OSError:
            pass
        return False, "couldn't save the device file (%s)" % ex
    return True, "device file decoded and saved to %s" % dest


def status() -> dict:
    """Key-layer status for the CLI/UI."""
    dev = find_device()
    ready_lib = False
    try:
        _libs_path()
        import importlib
        importlib.import_module("pywidevine")
        ready_lib = True
    except Exception:
        ready_lib = False
    cache = load_key_cache()
    remote = {"enabled": False, "url": ""}
    try:
        from . import keyserver
        remote = keyserver.status()
    except Exception:
        pass
    return {
        "device": str(dev) if dev else "",
        "library": ready_lib,
        "cached_titles": len(cache),
        "remote": remote,
        "ready": bool((dev and ready_lib) or remote.get("enabled")),
    }


def _load_cdm(device=None):
    dev = Path(device) if device else find_device()
    if dev is None:
        raise KeyError_(KEY_LAYER_UNAVAILABLE)
    _libs_path()
    try:
        from pywidevine.cdm import Cdm
        from pywidevine.device import Device
    except Exception as ex:
        raise KeyError_("key layer libraries are missing from libs/: %s" % ex)
    return Cdm.from_device(Device.load(str(dev)))


def _pssh_system_id(pssh_b64: str) -> str:
    """Hex Widevine/PlayReady system id inside a base64 PSSH box (or '')."""
    import base64
    try:
        raw = base64.b64decode("".join((pssh_b64 or "").split()))
    except Exception:
        return ""
    if len(raw) >= 28 and raw[4:8] == b"pssh":
        return raw[12:28].hex()
    return ""


def parse_mpd_protection(mpd_text: str) -> dict:
    """Extract PSSH (base64), KID (hex) and a license URL from an MPD document."""
    out = {"pssh": "", "kid": "", "system": "", "license_url": ""}
    candidates = ["".join(m.group(1).split()) for m in _PSSH_RE.finditer(mpd_text)]
    wv_id = _WV_SYSTEM_ID.replace("-", "")
    # Prefer a Widevine box when the MPD lists multiple DRM systems (common:
    # PlayReady first, Widevine second). Fall back to a non-PlayReady box, then
    # to the first box (PlayReady-only manifests).
    for cand in candidates:
        if _pssh_system_id(cand) == wv_id:
            out["pssh"] = cand
            break
    if not out["pssh"]:
        for cand in candidates:
            if not parse_playready_pssh(cand):
                out["pssh"] = cand
                break
    if not out["pssh"] and candidates:
        out["pssh"] = candidates[0]
    scope = mpd_text
    if out["pssh"]:
        for m in _MPD_CP_RE.finditer(mpd_text):
            if out["pssh"] in "".join(m.group(0).split()):
                scope = m.group(0)
                break
    km = _MPD_KID_RE.search(scope) or _MPD_KID_RE.search(mpd_text)
    if km:
        out["kid"] = km.group(1).replace("-", "").lower()
    if out["pssh"]:
        kid_pr = parse_playready_pssh(out["pssh"])
        if kid_pr:
            out["kid"] = out["kid"] or kid_pr
            out["system"] = "playready"
        else:
            out["system"] = "widevine"
    elif out["kid"]:
        out["system"] = "widevine"
    elif "playready" in mpd_text.lower():
        out["system"] = "playready"
    lm = _MPD_LAURL_RE.search(scope) or _MPD_LAURL_RE.search(mpd_text)
    if lm:
        out["license_url"] = html.unescape(
            (lm.group(1) or lm.group(2) or "").strip())
    if out["license_url"] and not out["system"]:
        out["system"] = "widevine"
    return out


def parse_hls_protection(m3u8_text: str) -> dict:
    out = {"pssh": "", "kid": "", "system": ""}
    for line in m3u8_text.splitlines():
        if not (line.startswith("#EXT-X-KEY") or line.startswith("#EXT-X-SESSION-KEY")):
            continue
        mm = re.search(r"METHOD=([A-Z0-9-]+)", line)
        method = mm.group(1).upper() if mm else ""
        if method in ("", "NONE", "AES-128"):
            continue
        kfm = re.search(r'KEYFORMAT="([^"]+)"', line, re.I)
        keyformat = kfm.group(1) if kfm else ""
        km = re.search(r'URI="skd://([^"]+)"', line, re.I)
        data_uri = re.search(r'URI="data:[^",]*;base64,([^"]+)"', line, re.I)
        system = ""
        if ("WIDEVINE" in keyformat.upper()
                or "edef8ba9-79d6-4ace-a3c8-27dcd51d21ed" in keyformat.lower()):
            system = "widevine"
        elif ("FAIRPLAY" in keyformat.upper()
              or "com.apple.streamingkeydelivery" in keyformat.lower()
              or km):
            system = "fairplay"
        elif "PLAYREADY" in keyformat.upper():
            system = "playready"
        else:
            system = "widevine"
        if data_uri:
            import base64
            try:
                raw = base64.b64decode(data_uri.group(1))
            except Exception:
                raw = b""
            if len(raw) >= 32 and raw[4:8] == b"pssh":
                size = int.from_bytes(raw[:4], "big")
                if 0 < size <= len(raw):
                    raw = raw[:size]
                if not out["pssh"]:
                    out["pssh"] = base64.b64encode(raw).decode("ascii")
                    out["system"] = system or "widevine"
        if km and not out["kid"]:
            out["kid"] = km.group(1)
            if not out["system"]:
                out["system"] = "fairplay"
        if not out["system"]:
            out["system"] = system
    return out


def probe_protection(manifest_url: str, headers=None, timeout: int = 20,
                     log=None, route=None, cookie_file=None) -> dict:
    """Fetch a manifest and extract protection data from it (auto layer).

    Returns {"pssh", "kid", "system", "license_url"} (any field may be "")
    or {} when the URL isn't a readable manifest. This is what lets the key
    layer apply to any DASH/HLS stream without a per-service resolver.
    """
    from . import net
    try:
        kw = {"headers": headers, "timeout": timeout,
              "cookie_file": cookie_file or None}
        if route is not None:
            kw["route"] = route
        _url, _st, body = net.request_bytes(manifest_url, **kw)
        text = body.decode("utf-8", errors="replace")
    except Exception as ex:
        if log:
            log.warn("manifest probe failed for %s: %s" % (manifest_url[:80], ex))
        return {}
    if "#EXTM3U" in text[:64] or ".m3u8" in manifest_url.lower():
        out = parse_hls_protection(text)
    else:
        out = parse_mpd_protection(text)
    return out


# ---------- key cache ------------------------------------------------------

def _cache_path() -> Path:
    return config.data_dir() / "keys.json"


def load_key_cache() -> dict:
    try:
        raw = json.loads(_cache_path().read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def save_key_cache(cache: dict):
    config.atomic_write_text(_cache_path(), json.dumps(cache, indent=1))


def cache_id_for(pssh: str = "", kid: str = "", content_id: str = "") -> str:
    raw = pssh or kid or content_id
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def cached_keys(pssh: str = "", kid: str = "", content_id: str = "") -> list:
    return load_key_cache().get(cache_id_for(pssh, kid, content_id), [])


def put_cached_keys(keys: list, pssh: str = "", kid: str = "", content_id: str = "",
                    service: str = ""):
    with config.STATE_LOCK:
        cache = load_key_cache()
        cache[cache_id_for(pssh, kid, content_id)] = {
            "keys": keys, "pssh": pssh, "kid": kid, "service": service,
            "at": int(time.time()),
        }
        save_key_cache(cache)


# ---------- license exchange ----------------------------------------------

class LicenseSession:
    """One content key session against a license endpoint."""

    def __init__(self, device=None):
        self.cdm = _load_cdm(device)
        self.session_id = None

    def open(self, pssh_b64: str):
        self.session_id = self.cdm.open()
        self.cdm.set_service_certificate(self.session_id, self.cdm.common_privacy_cert)
        if hasattr(self.cdm, "get_license_challenge"):
            # pywidevine 1.9+ replaced generate_challenge(session, b64) with
            # get_license_challenge(session, PSSH).
            from pywidevine.pssh import PSSH
            pssh = PSSH(pssh_b64)
            return self.cdm.get_license_challenge(self.session_id, pssh)
        return self.cdm.generate_challenge(self.session_id, pssh_b64)

    def parse_license(self, license_bytes: bytes) -> list:
        keys = self.cdm.parse_license(self.session_id, license_bytes)
        if not isinstance(keys, list):
            # pywidevine 1.9+ stores parsed keys on the session; fetch them
            # explicitly with get_keys().
            if hasattr(self.cdm, "get_keys"):
                try:
                    keys = self.cdm.get_keys(self.session_id, "CONTENT")
                except Exception:
                    keys = self.cdm.get_keys(self.session_id)
            else:
                keys = []
        out = []
        for k in keys:
            if isinstance(k, dict):
                out.append(dict(k))
                continue
            kid = getattr(k, "kid", "")
            if isinstance(kid, bytes):
                kid = kid.hex()
            elif not isinstance(kid, str):
                # UUID from pywidevine 1.9+ (hex is a property, not a method)
                kid = str(getattr(kid, "hex", kid)).replace("-", "").lower()
            else:
                kid = kid.replace("-", "").lower()
            key = getattr(k, "key", "")
            if isinstance(key, bytes):
                key = key.hex()
            typ = getattr(k, "type", "")
            if not isinstance(typ, str):
                typ = str(typ)
            out.append({"kid": kid, "key": str(key), "type": typ})
        return out

    def close(self):
        try:
            if self.session_id is not None:
                self.cdm.close(self.session_id)
        finally:
            self.session_id = None


def build_license_headers(service: str = "", headers: dict | None = None) -> dict:
    """Default Widevine license request headers; service overrides merge on top."""
    from . import net
    h = {
        "Content-Type": "application/octet-stream",
        "User-Agent": net.DEFAULT_UA,
        "Accept": "*/*",
        "Origin": "https://www.google.com",
        "Referer": "https://www.google.com/",
    }
    if headers:
        h.update(headers)
    return h


def fetch_keys(pssh_b64: str, license_url: str, service: str = "",
               headers: dict | None = None, cookie_file=None, device=None,
               content_id: str = "", kid: str = "", timeout: int = 25,
               log=None, route=None) -> list:
    """Obtain content keys for a PSSH from a license endpoint. Returns list of
    {"kid","key","type"} dicts. Keys are cached per PSSH/content id."""
    if pssh_b64 or content_id or kid:
        hit = cached_keys(pssh_b64, kid, content_id)
        if hit:
            cached = hit.get("keys") if isinstance(hit, dict) else hit
            if cached:
                if log:
                    log.info("keys present in cache")
                return cached
    if not license_url:
        raise KeyError_("no license endpoint is known for this service")
    if log:
        log.info("requesting keys for content %s" % (content_id or kid or "stream"))
    sess = LicenseSession(device=device)
    try:
        challenge = sess.open(pssh_b64)
        from . import net
        kw = {"data": challenge, "method": "POST",
              "headers": build_license_headers(service, headers),
              "timeout": timeout, "cookie_file": cookie_file}
        if route is not None:
            kw["route"] = route
        _url, _st, body = net.request_bytes(license_url, **kw)
        keys = sess.parse_license(body)
    finally:
        sess.close()
    if not keys:
        raise KeyError_("license returned no keys")
    put_cached_keys(keys, pssh_b64, kid, content_id, service)
    if log:
        log.info("keys received (%d)" % len(keys))
    return keys


def decrypt_with_mp4decrypt(src: str, dst: str, keys: list, tool=None) -> bool:
    """Decrypt an MP4/CENC file with Bento4 mp4decrypt. Returns True on success."""
    import subprocess
    from .engines import find_tool
    exe = tool or find_tool("mp4decrypt")
    if not exe:
        return False
    cmd = [exe]
    for k in keys:
        cmd += ["--key", "%s:%s" % (k["kid"], k["key"])]
    cmd += [src, dst]
    p = subprocess.run(cmd, capture_output=True)
    return p.returncode == 0 and Path(dst).exists()


def key_strings(keys: list) -> list:
    """Key strings for N_m3u8DL-RE --key options."""
    out = []
    for k in keys:
        if k.get("kid"):
            out.append("%s:%s" % (k["kid"], k["key"]))
        else:
            out.append(k["key"])
    return out


# ---------- manual keys (decrypt without a license exchange) ----------------

_KID_KEY_RE = re.compile(
    r"^(?:urn:uuid:)?([0-9a-fA-F-]{32,36})\s*[:=,]\s*([0-9a-fA-F]{32})$")


def normalize_kid(kid: str) -> str:
    """Lowercase hex KID without dashes / urn:uuid: prefix."""
    k = (kid or "").strip()
    k = k[9:] if k.lower().startswith("urn:uuid:") else k
    return k.replace("-", "").lower()


def add_manual_key(text: str, service: str = "") -> tuple:
    """Save a KID:KEY pair so protected streams download with no device file
    and no license call. Accepts 'KID:KEY' or 'KID=KEY' (dashed or urn:uuid
    KIDs are fine). -> (ok, message)."""
    m = _KID_KEY_RE.match((text or "").strip())
    if not m:
        return False, ("expected KID:KEY (32-hex key id, 32-hex key), "
                       "e.g. 11223344556677889900aabbccddeeff:a1b2...")
    kid = normalize_kid(m.group(1))
    if not re.fullmatch(r"[0-9a-f]{32}", kid):
        return False, "invalid key id: expected 32 hex digits"
    put_cached_keys([{"kid": kid, "key": m.group(2), "type": "CONTENT"}],
                    kid=kid, service=service or "manual")
    return True, "key saved for %s" % kid


def known_keys(pssh: str = "", kid: str = "", content_id: str = "") -> list:
    """Keys already in the cache for this stream (manual, or learned during an
    earlier download) - enough to decrypt without another license exchange.
    The cache is keyed by a single identifier, so try kid, then pssh, then
    content id."""
    for raw in (normalize_kid(kid) if kid else "", pssh or "", content_id or ""):
        if raw:
            hit = load_key_cache().get(cache_id_for(raw))
            if isinstance(hit, dict) and hit.get("keys"):
                return hit["keys"]
    return []


def list_manual_keys() -> list:
    """Manual key entries from the cache: [{"kid","key","at"}]."""
    out = []
    for entry in load_key_cache().values():
        if not isinstance(entry, dict) or entry.get("service") != "manual":
            continue
        for k in entry.get("keys") or []:
            out.append({"kid": k.get("kid", ""), "key": k.get("key", ""),
                        "at": entry.get("at", 0)})
    return sorted(out, key=lambda r: r["kid"])


def remove_manual_key(kid: str) -> bool:
    kid = normalize_kid(kid)
    if not kid:
        return False
    with config.STATE_LOCK:
        cache = load_key_cache()
        cid = cache_id_for(kid=kid)
        hit = cache.get(cid)
        if isinstance(hit, dict) and hit.get("service") == "manual":
            del cache[cid]
            save_key_cache(cache)
            return True
        return False
