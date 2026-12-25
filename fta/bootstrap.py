"""First-run setup for FTA (zero-install, scripts only in the repo).

Downloads the helper binaries into bin/ if they are missing:
  yt-dlp.exe        stock extractor engine (1,700+ sites)
  ffmpeg/ffprobe    muxing, remuxing and checking
  N_m3u8DL-RE.exe   streaming engine (HLS/DASH, key-aware muxing)

and installs the Python runtime libraries into libs/ from PyPI using
requirements.txt (requests, PySocks, pycryptodome, pywidevine - for relays,
proxies, browser-cookie decryption and the key layer). Nothing binary is
shipped in the repository or the zip; everything is fetched on first run.

Run by the GUI setup wizard; can be run by hand: python -m fta.bootstrap
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

from . import VERSION, config

LIBS_MODULES = ("requests", "socks", "Crypto", "pywidevine")
# Fallback pins used only when requirements.txt is missing from the tree; keep
# in step with requirements.txt (a test enforces this).
FALLBACK_REQUIREMENTS = ("requests>=2.34.2", "pycryptodome>=3.24.1",
                         "pywidevine>=1.9.0,<2", "PySocks>=1.7.1")

UA = {"User-Agent": "FTA/%s" % VERSION}
GH_API = "https://api.github.com/repos/%s/releases/latest"


def _ssl_context():
    """Verified TLS context (vendored certifi when available)."""
    try:
        from . import net
        return net._ssl_context()
    except Exception:
        return ssl.create_default_context()


def _open_url(url, timeout=60):
    low = str(url or "").lower()
    if low.startswith("http://") or not low.startswith("https://"):
        raise RuntimeError("refusing non-HTTPS download URL: %s" % (url or ""))
    req = urllib.request.Request(url, headers=UA)
    return urllib.request.urlopen(req, timeout=timeout, context=_ssl_context())


def _get(url, timeout=60):
    with _open_url(url, timeout) as r:
        return r.read()


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _verify_digest(got: str, expected: str, label: str) -> str:
    want = str(expected or "").strip().lower()
    if want.startswith("sha256:"):
        want = want.split(":", 1)[1]
    if len(want) != 64 or any(c not in "0123456789abcdef" for c in want):
        raise RuntimeError("%s: upstream gave no usable SHA-256 checksum" % label)
    got = str(got or "").lower()
    if got != want:
        raise RuntimeError("%s failed SHA-256 verification (got %s, expected %s)"
                           % (label, got, want))
    return got


def verify_sha256(data: bytes, expected: str, label: str):
    """Raise unless the SHA-256 of |data| matches |expected| (hex, optional
    'sha256:' prefix). Returns the lowercase digest."""
    return _verify_digest(sha256_hex(data), expected, label)


def _download_file(url, dest: Path, label: str, expected_sha256: str = "",
                   timeout: int = 300):
    """Stream a download to a temp file while hashing it (no read-all), verify
    the SHA-256 when given, then move it into place atomically."""
    print("  downloading %s ..." % label, flush=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=dest.name + ".",
                                    suffix=".part", dir=str(dest.parent))
    os.close(fd)
    tmp = Path(tmp_name)
    h = hashlib.sha256()
    size = 0
    try:
        with _open_url(url, timeout) as r, open(tmp, "wb") as fh:
            while True:
                chunk = r.read(1024 * 1024)
                if not chunk:
                    break
                fh.write(chunk)
                h.update(chunk)
                size += len(chunk)
        if expected_sha256:
            _verify_digest(h.hexdigest(), expected_sha256, label)
            print("  %s SHA-256 verified." % label, flush=True)
        os.replace(str(tmp), str(dest))
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
    return size


def _download(url, dest: Path, label: str, expected_sha256: str = ""):
    return _download_file(url, dest, label, expected_sha256=expected_sha256,
                          timeout=300)


def _gh_latest(repo):
    d = json.loads(_get(GH_API % repo, timeout=30).decode("utf-8"))
    assets = d.get("assets") if isinstance(d, dict) else None
    if not isinstance(assets, list):
        return []
    return [a for a in assets if isinstance(a, dict)]


def _gh_asset(repo, name_eq=None, name_has=()):
    """Find an asset on a repo's latest GitHub release; returns its dict."""
    assets = _gh_latest(repo)
    for a in assets:
        name = str(a.get("name") or "")
        low = name.lower()
        if name_eq and low == name_eq.lower():
            return a
        if name_has and all(t in low for t in name_has):
            return a
    return None


def check_tools() -> dict:
    out = {}
    for name in ("yt-dlp", "ffmpeg", "ffprobe", "N_m3u8DL-RE"):
        out[name] = bool(_find(name))
    return out


def _find(name):
    exe = name + ".exe"
    b = config.bin_dir()
    for pat in (exe, name, "%s/%s" % (name, exe),
                "%s/bin/%s" % (name, exe)):
        p = b / pat
        if p.is_file():
            return p
    import shutil
    return shutil.which(name)


def install_ytdlp(force: bool = False):
    if not force and _find("yt-dlp"):
        return
    b = config.bin_dir()
    dest = b / "yt-dlp.exe"
    asset = _gh_asset("yt-dlp/yt-dlp", name_eq="yt-dlp.exe")
    if not asset:
        raise RuntimeError("no yt-dlp.exe asset on the latest yt-dlp release")
    digest = asset.get("digest") or ""
    if not digest:
        raise RuntimeError("yt-dlp release asset carries no SHA-256 digest")
    _download(asset.get("browser_download_url") or "", dest, "yt-dlp.exe",
              expected_sha256=digest)


def install_ffmpeg(force: bool = False):
    if not force and _find("ffmpeg") and _find("ffprobe"):
        return
    b = config.bin_dir()
    b.mkdir(parents=True, exist_ok=True)
    tmp_zip = None
    errors = []
    # 1) gyan.dev publishes a .sha256 companion file next to the zip
    gyan = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
    try:
        want = _get(gyan + ".sha256", timeout=30).decode("ascii", "replace").strip().split()[0]
        fd, name = tempfile.mkstemp(prefix="ffmpeg-", suffix=".zip", dir=str(b))
        os.close(fd)
        tmp_zip = Path(name)
        _download_file(gyan, tmp_zip, "ffmpeg", expected_sha256=want, timeout=600)
    except Exception as ex:
        errors.append("gyan.dev: %s" % ex)
        if tmp_zip is not None:
            try:
                tmp_zip.unlink()
            except OSError:
                pass
        tmp_zip = None
    # 2) BtbN GitHub release asset (digest from the GitHub API)
    if tmp_zip is None:
        try:
            asset = _gh_asset("BtbN/FFmpeg-Builds",
                              name_eq="ffmpeg-master-latest-win64-gpl.zip")
            if not asset:
                raise RuntimeError("no win64-gpl zip asset on the latest release")
            digest = asset.get("digest") or ""
            if not digest:
                raise RuntimeError("release asset carries no SHA-256 digest")
            fd, name = tempfile.mkstemp(prefix="ffmpeg-", suffix=".zip", dir=str(b))
            os.close(fd)
            tmp_zip = Path(name)
            _download_file(asset.get("browser_download_url") or "", tmp_zip,
                           asset.get("name") or "ffmpeg", expected_sha256=digest,
                           timeout=600)
        except Exception as ex:
            errors.append("BtbN: %s" % ex)
            if tmp_zip is not None:
                try:
                    tmp_zip.unlink()
                except OSError:
                    pass
            tmp_zip = None
    if tmp_zip is None:
        raise RuntimeError("could not download ffmpeg (%s)" % "; ".join(errors))
    tmps = []
    try:
        with zipfile.ZipFile(tmp_zip) as z:
            found = {}
            for name in ("ffmpeg.exe", "ffprobe.exe"):
                hit = None
                for n in z.namelist():
                    if n.lower().endswith("/" + name) or n.lower() == name:
                        hit = n
                        break
                if hit:
                    fd, tmp_name = tempfile.mkstemp(
                        prefix=name + ".", suffix=".part", dir=str(b))
                    os.close(fd)
                    tmp = Path(tmp_name)
                    tmps.append(tmp)
                    with z.open(hit) as src, open(tmp, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    found[name] = tmp
            if len(found) != 2:
                raise RuntimeError("ffmpeg archive is missing ffmpeg.exe/ffprobe.exe")
            for name in ("ffmpeg.exe", "ffprobe.exe"):
                os.replace(str(found[name]), str(b / name))
    finally:
        for tmp in tmps:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
        try:
            if tmp_zip.exists():
                tmp_zip.unlink()
        except OSError:
            pass
    if force:
        local_ok = (b / "ffmpeg.exe").is_file() and (b / "ffprobe.exe").is_file()
    else:
        local_ok = bool(_find("ffmpeg") and _find("ffprobe"))
    if not local_ok:
        raise RuntimeError("ffmpeg download did not contain ffmpeg.exe and ffprobe.exe")


def install_nm3u8dl(force: bool = False):
    if not force and _find("N_m3u8DL-RE"):
        return
    b = config.bin_dir()
    b.mkdir(parents=True, exist_ok=True)
    pick = None
    for a in _gh_latest("nilaoda/N_m3u8DL-RE"):
        name = str(a.get("name") or "").lower()
        if "win-x64" not in name or not name.endswith(".zip"):
            continue
        if a.get("digest"):
            pick = a
            break
        if pick is None:
            pick = a
    if not pick:
        raise RuntimeError("no Windows release found for N_m3u8DL-RE")
    digest = pick.get("digest") or ""
    if not digest:
        raise RuntimeError("N_m3u8DL-RE release asset carries no SHA-256 digest")
    fd, name = tempfile.mkstemp(prefix="nm3u8-", suffix=".zip", dir=str(b))
    os.close(fd)
    tmp_zip = Path(name)
    tmp = None
    try:
        _download_file(pick["browser_download_url"], tmp_zip, pick["name"],
                       expected_sha256=digest, timeout=300)
        hit = None
        with zipfile.ZipFile(tmp_zip) as z:
            for n in z.namelist():
                if n.lower().endswith("n_m3u8dl-re.exe"):
                    hit = n
                    break
            if hit is None:
                raise RuntimeError("N_m3u8DL-RE download did not contain the engine")
            fd, tmp_name = tempfile.mkstemp(prefix="N_m3u8DL-RE.exe.",
                                            suffix=".part", dir=str(b))
            os.close(fd)
            tmp = Path(tmp_name)
            with z.open(hit) as src, open(tmp, "wb") as dst:
                shutil.copyfileobj(src, dst)
        os.replace(str(tmp), str(b / "N_m3u8DL-RE.exe"))
    finally:
        if tmp is not None:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
        try:
            if tmp_zip.exists():
                tmp_zip.unlink()
        except OSError:
            pass
    local_ok = ((b / "N_m3u8DL-RE.exe").is_file() if force
                else bool(_find("N_m3u8DL-RE")))
    if not local_ok:
        raise RuntimeError("N_m3u8DL-RE download did not contain the engine")


# ---- optional helper tools (extra service coverage) -----------------------
OPTIONAL_TOOLS = {
    "streamlink": {
        "label": "Streamlink", "installer": "install_streamlink",
        "version_flag": "--version",
        "note": "extra live/VOD extractor",
    },
    "lux": {
        "label": "Lux", "installer": "install_lux",
        "version_flag": "-v",
        "note": "extra site extractor",
    },
    "ytarchive": {
        "label": "ytarchive", "installer": "install_ytarchive",
        "version_flag": "--version",
        "note": "YouTube live archive helper",
    },
    "aria2c": {
        "label": "aria2c", "installer": "install_aria2",
        "version_flag": "--version",
        "note": "multi-connection downloader",
    },
    "deno": {
        "label": "Deno", "installer": "install_deno",
        "version_flag": "--version",
        "note": "JavaScript runtime for yt-dlp challenges",
    },
}


def _temp_zip(base: Path, prefix="tool-") -> Path:
    base.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=prefix, suffix=".zip", dir=str(base))
    os.close(fd)
    return Path(name)


def _checksum_for(text, filename):
    """Find the hex SHA-256 for |filename| in a checksums/sums file."""
    want = Path(str(filename or "").replace("\\", "/")).name.lower()
    for line in str(text or "").splitlines():
        s = line.strip()
        if not s:
            continue
        m = re.match(r"^([0-9a-fA-F]{64})\s+\*?(.+)$", s)
        if m:
            name = Path(m.group(2).strip().replace("\\", "/")).name.lower()
            if name == want:
                return m.group(1).lower()
            continue
        if "=" in s and want in s.lower():
            tail = s.split("=", 1)[1].strip().split()
            if tail and re.fullmatch(r"[0-9a-fA-F]{64}", tail[0]):
                return tail[0].lower()
    return ""


def _extract_zip_exe(zip_path, exe_name, dest: Path):
    """Extract one executable from a zip to |dest| atomically."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with zipfile.ZipFile(zip_path) as z:
            hit = None
            for n in z.namelist():
                base = n.replace("\\", "/").rsplit("/", 1)[-1]
                if base.lower() == exe_name.lower():
                    hit = n
                    break
            if hit is None:
                raise RuntimeError("archive did not contain %s" % exe_name)
            fd, name = tempfile.mkstemp(prefix=exe_name + ".", suffix=".part",
                                        dir=str(dest.parent))
            os.close(fd)
            tmp = Path(name)
            with z.open(hit) as src, open(tmp, "wb") as dst:
                shutil.copyfileobj(src, dst)
        os.replace(str(tmp), str(dest))
        tmp = None
    finally:
        if tmp is not None:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass


def _extract_zip_tree(zip_path, dest_dir: Path):
    """Extract a zip into |dest_dir|, stripping one common top-level folder."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as z:
        infos = [i for i in z.infolist() if not i.is_dir()]
        names = [i.filename.replace("\\", "/") for i in infos]
        tops = {n.split("/")[0] for n in names if "/" in n}
        prefix = ""
        if len(tops) == 1:
            top = next(iter(tops))
            if all(n.startswith(top + "/") for n in names):
                prefix = top + "/"
        for info in infos:
            name = info.filename.replace("\\", "/")
            rel = name[len(prefix):] if prefix and name.startswith(prefix) else name
            parts = [p for p in rel.split("/") if p not in ("", ".")]
            if not parts or any(p == ".." for p in parts):
                continue
            out = dest_dir.joinpath(*parts)
            out.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(out, "wb") as dst:
                shutil.copyfileobj(src, dst)


def install_streamlink(force: bool = False):
    if not force and _find("streamlink"):
        return
    b = config.bin_dir()
    b.mkdir(parents=True, exist_ok=True)
    pick = None
    for a in _gh_latest("streamlink/windows-builds"):
        name = str(a.get("name") or "").lower()
        if name.endswith(".zip") and "x86_64" in name:
            pick = a
            break
    if not pick:
        raise RuntimeError("no Windows portable Streamlink zip on the latest release")
    digest = pick.get("digest") or ""
    if not digest:
        raise RuntimeError("Streamlink release asset carries no SHA-256 digest")
    tmp_zip = _temp_zip(b, "streamlink-")
    tmp_dir = Path(tempfile.mkdtemp(prefix="streamlink-new-", dir=str(b)))
    target = b / "streamlink"
    old = b / ".old" / "streamlink"
    moved_old = False
    try:
        _download_file(pick.get("browser_download_url") or "", tmp_zip,
                       pick.get("name") or "Streamlink",
                       expected_sha256=digest, timeout=600)
        _extract_zip_tree(tmp_zip, tmp_dir)
        if not ((tmp_dir / "bin" / "streamlink.exe").is_file()
                or (tmp_dir / "streamlink.exe").is_file()):
            raise RuntimeError("Streamlink archive did not contain streamlink.exe")
        if target.exists():
            old.parent.mkdir(parents=True, exist_ok=True)
            shutil.rmtree(old, ignore_errors=True)
            os.replace(str(target), str(old))
            moved_old = True
        os.replace(str(tmp_dir), str(target))
        tmp_dir = None
        moved_old = False
        shutil.rmtree(old, ignore_errors=True)
    except Exception:
        if moved_old and not target.exists():
            try:
                os.replace(str(old), str(target))
            except OSError:
                pass
        raise
    finally:
        try:
            if tmp_zip.exists():
                tmp_zip.unlink()
        except OSError:
            pass
        if tmp_dir is not None:
            shutil.rmtree(tmp_dir, ignore_errors=True)
    ok = ((b / "streamlink" / "bin" / "streamlink.exe").is_file()
          or (b / "streamlink" / "streamlink.exe").is_file())
    if not ok:
        raise RuntimeError("Streamlink download did not contain streamlink.exe")


def install_lux(force: bool = False):
    if not force and _find("lux"):
        return
    b = config.bin_dir()
    b.mkdir(parents=True, exist_ok=True)
    pick = None
    sums = None
    for a in _gh_latest("iawia002/lux"):
        name = str(a.get("name") or "")
        low = name.lower()
        if low.endswith(".zip") and "windows_x86_64" in low:
            pick = a
        elif "checksums.txt" in low:
            sums = a
    if not pick:
        raise RuntimeError("no Windows x86_64 Lux zip on the latest release")
    if not sums:
        raise RuntimeError("Lux release has no checksums file")
    text = _get(sums.get("browser_download_url") or "", timeout=60).decode(
        "utf-8", "replace")
    want = _checksum_for(text, pick.get("name") or "")
    if not want:
        raise RuntimeError("Lux checksums file has no entry for %s"
                           % pick.get("name"))
    tmp_zip = _temp_zip(b, "lux-")
    try:
        _download_file(pick.get("browser_download_url") or "", tmp_zip,
                       pick.get("name") or "Lux", expected_sha256=want,
                       timeout=300)
        _extract_zip_exe(tmp_zip, "lux.exe", b / "lux.exe")
    finally:
        try:
            if tmp_zip.exists():
                tmp_zip.unlink()
        except OSError:
            pass
    if not (b / "lux.exe").is_file():
        raise RuntimeError("Lux download did not contain lux.exe")


def install_ytarchive(force: bool = False):
    if not force and _find("ytarchive"):
        return
    b = config.bin_dir()
    b.mkdir(parents=True, exist_ok=True)
    pick = None
    sums = None
    for a in _gh_latest("Kethsar/ytarchive"):
        name = str(a.get("name") or "").lower()
        if name.endswith(".zip") and "windows_amd64" in name:
            pick = a
        elif "sums" in name:
            sums = a
    if not pick:
        raise RuntimeError("no Windows amd64 ytarchive zip on the latest release")
    if not sums:
        raise RuntimeError("ytarchive release has no checksum file")
    text = _get(sums.get("browser_download_url") or "", timeout=60).decode(
        "utf-8", "replace")
    want = _checksum_for(text, pick.get("name") or "")
    if not want:
        raise RuntimeError("ytarchive checksums file has no entry for %s"
                           % pick.get("name"))
    tmp_zip = _temp_zip(b, "ytarchive-")
    try:
        _download_file(pick.get("browser_download_url") or "", tmp_zip,
                       pick.get("name") or "ytarchive",
                       expected_sha256=want, timeout=300)
        _extract_zip_exe(tmp_zip, "ytarchive.exe", b / "ytarchive.exe")
    finally:
        try:
            if tmp_zip.exists():
                tmp_zip.unlink()
        except OSError:
            pass
    if not (b / "ytarchive.exe").is_file():
        raise RuntimeError("ytarchive download did not contain ytarchive.exe")


def install_aria2(force: bool = False):
    if not force and _find("aria2c"):
        return
    b = config.bin_dir()
    b.mkdir(parents=True, exist_ok=True)
    pick = None
    for a in _gh_latest("aria2/aria2"):
        name = str(a.get("name") or "")
        if re.search(r"aria2-.*-win-64bit-build\d+\.zip$", name, re.I):
            pick = a
            break
    if not pick:
        raise RuntimeError("no Windows 64-bit aria2 zip on the latest release")
    tmp_zip = _temp_zip(b, "aria2-")
    try:
        _download_file(pick.get("browser_download_url") or "", tmp_zip,
                       pick.get("name") or "aria2",
                       expected_sha256=pick.get("digest") or "", timeout=300)
        _extract_zip_exe(tmp_zip, "aria2c.exe", b / "aria2c.exe")
    finally:
        try:
            if tmp_zip.exists():
                tmp_zip.unlink()
        except OSError:
            pass
    if not (b / "aria2c.exe").is_file():
        raise RuntimeError("aria2 download did not contain aria2c.exe")


def install_deno(force: bool = False):
    if not force and _find("deno"):
        return
    b = config.bin_dir()
    b.mkdir(parents=True, exist_ok=True)
    asset = _gh_asset("denoland/deno",
                      name_eq="deno-x86_64-pc-windows-msvc.zip")
    if not asset:
        raise RuntimeError("no Windows x86_64 Deno zip on the latest release")
    digest = asset.get("digest") or ""
    if not digest:
        raise RuntimeError("Deno release asset carries no SHA-256 digest")
    tmp_zip = _temp_zip(b, "deno-")
    try:
        _download_file(asset.get("browser_download_url") or "", tmp_zip,
                       "deno.exe", expected_sha256=digest, timeout=300)
        _extract_zip_exe(tmp_zip, "deno.exe", b / "deno.exe")
    finally:
        try:
            if tmp_zip.exists():
                tmp_zip.unlink()
        except OSError:
            pass
    if not (b / "deno.exe").is_file():
        raise RuntimeError("Deno download did not contain deno.exe")


def check_optional_tools() -> dict:
    """Which optional extra helper tools are installed."""
    return {name: bool(_find(name)) for name in OPTIONAL_TOOLS}


def ensure_extras(quiet=False, force=False, only=None):
    """Install missing optional helper tools (best effort).

    Returns {tool: 'ok' | 'missing' | 'failed (...)'}. Existing core setup
    (ensure_all) never depends on these tools."""
    if isinstance(only, str):
        names = [only]
    elif only:
        names = list(only)
    else:
        names = list(OPTIONAL_TOOLS)
    b = config.bin_dir()
    b.mkdir(parents=True, exist_ok=True)
    out = {}
    for name in names:
        entry = OPTIONAL_TOOLS.get(name)
        if not entry:
            continue
        if not force and _find(name):
            out[name] = "ok"
            continue
        if not quiet:
            print("FTA extras setup: installing %s" % entry["label"], flush=True)
        try:
            globals()[entry["installer"]](force=force)
            out[name] = "ok" if _find(name) else "missing"
        except Exception as ex:
            out[name] = "failed (%s)" % ex
            if not quiet:
                print("  %s setup failed: %s" % (entry["label"], ex), flush=True)
    return out


# ---- helper tool versions and weekly updates ------------------------------
TOOL_FILES = {
    "ffmpeg": (("ffmpeg.exe", "ffprobe.exe"), "install_ffmpeg", 30),
    "N_m3u8DL-RE": (("N_m3u8DL-RE.exe",), "install_nm3u8dl", 7),
}
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# Optional explicit paths (tests may set these); None = under config.bin_dir().
TOOL_VERSIONS_FILE = None
TOOL_UPDATE_FILE = None


def tool_versions_file() -> Path:
    if TOOL_VERSIONS_FILE:
        return Path(TOOL_VERSIONS_FILE)
    return config.bin_dir() / ".tool-versions.json"


def tool_update_file() -> Path:
    if TOOL_UPDATE_FILE:
        return Path(TOOL_UPDATE_FILE)
    return config.bin_dir() / ".last-tool-update"


def _read_json(path, default):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        return data if isinstance(data, type(default)) else default
    except (OSError, ValueError):
        return default


def _write_json(path, data):
    try:
        config.atomic_write_json(Path(path), data)
    except OSError:
        pass


def _gh_json_path(path, timeout=30):
    return json.loads(_get("https://api.github.com" + path, timeout=timeout)
                      .decode("utf-8"))


def _gh_asset_ref(repo, pattern, deep=False):
    """'url|updated' of a repo's newest matching release file (changes when a
    new build is out)."""
    for path in ("/releases/latest",
                 "/releases?per_page=%d" % (100 if deep else 5)):
        data = _gh_json_path("/repos/%s%s" % (repo, path))
        for rel in (data if isinstance(data, list) else [data]):
            if not isinstance(rel, dict):
                continue
            for a in rel.get("assets") or []:
                if not isinstance(a, dict):
                    continue
                if re.search(pattern, str(a.get("name") or ""), re.I):
                    return "%s|%s" % (a.get("browser_download_url") or "",
                                      a.get("updated_at") or "")
    return None


def latest_tool_ref(name):
    """Something that changes whenever a new version of the tool is published
    (or None)."""
    if name == "ffmpeg":
        gyan = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
        try:
            want = _get(gyan + ".sha256", timeout=30).decode(
                "ascii", "replace").strip().split()[0]
            if len(want) == 64:
                return "gyan|" + want.lower()
        except Exception:
            pass
        return _gh_asset_ref("BtbN/FFmpeg-Builds",
                             r"master-latest-win64-gpl\.zip$")
    if name == "N_m3u8DL-RE":
        return _gh_asset_ref("nilaoda/N_m3u8DL-RE", r"win-x64.*\.zip$")
    return None


def tool_version(name):
    """A one-line description of the installed tool (or 'not installed')."""
    path = _find(name)
    if not path:
        return "not installed"
    flag = (OPTIONAL_TOOLS.get(name) or {}).get("version_flag") or (
        "-version" if name.startswith("ffmpeg") else "--version")
    try:
        out = subprocess.run([str(path), flag], capture_output=True, text=True,
                             timeout=30, encoding="utf-8", errors="replace",
                             creationflags=_CREATE_NO_WINDOW)
        first = ((out.stdout or out.stderr or "").strip().splitlines() or ["?"])[0]
        return "%s   (%s)" % (first[:80], path)
    except (OSError, subprocess.SubprocessError) as ex:
        return "error: %s" % ex


def tool_works(name):
    v = tool_version(name)
    return bool(v) and not v.startswith(("not installed", "error", "couldn't",
                                         "Couldn't"))


def update_tool(name, log=print, busy=lambda: False):
    """Replace one tool with its newest version - the old files are only
    deleted once the new one runs; if anything goes wrong the old ones go
    back. -> 'updated', 'same', 'skipped' or an error string."""
    if name not in TOOL_FILES:
        return "unknown tool"
    files, installer, _ = TOOL_FILES[name]
    versions = _read_json(tool_versions_file(), {})
    ref = latest_tool_ref(name)
    if not ref:
        return "no version information"
    b = config.bin_dir()
    have = [f for f in files if (b / f).exists()]
    if not have:
        return "skipped"  # not installed here - first start / Reinstall handles that
    if versions.get(name) == ref:
        return "same"
    if name not in versions:
        try:
            newest = max((b / f).stat().st_mtime for f in have)
        except OSError:
            newest = 0.0
        if time.time() - newest < 30 * 86400:
            versions[name] = ref
            _write_json(tool_versions_file(), versions)
            return "same"
    if busy():
        return "skipped"
    old = b / ".old" / name
    shutil.rmtree(old, ignore_errors=True)
    old.mkdir(parents=True, exist_ok=True)
    moved = []
    try:
        for f in have:
            os.replace(str(b / f), str(old / f))
            moved.append(f)
    except OSError as ex:  # in use right now (a download is running it)
        for f in moved:
            try:
                os.replace(str(old / f), str(b / f))
            except OSError:
                pass
        return "skipped (in use: %s)" % ex
    try:
        globals()[installer](force=True)
        if not tool_works(name):
            raise RuntimeError("the new version didn't run")
    except Exception as ex:
        for f in files:
            target = b / f
            try:
                if target.is_dir():
                    shutil.rmtree(target, ignore_errors=True)
                elif target.exists():
                    target.unlink()
            except OSError:
                pass
        for f in moved:
            try:
                os.replace(str(old / f), str(b / f))
            except OSError:
                pass
        shutil.rmtree(old, ignore_errors=True)
        return "kept the old version (%s)" % ex
    shutil.rmtree(old, ignore_errors=True)
    versions[name] = ref
    _write_json(tool_versions_file(), versions)
    return "updated"


def update_all_tools(log=print, busy=lambda: False, force=False):
    """Weekly check of every helper tool (yt-dlp updates itself daily). ->
    {tool: result}"""
    if os.name != "nt":
        return {}
    out = {}
    checked = ({} if force else _read_json(tool_update_file(), {}))
    for name, (_, _, days) in TOOL_FILES.items():
        if busy():
            break
        if not force and time.time() - float(checked.get(name, 0) or 0) < days * 86400:
            continue
        try:
            out[name] = update_tool(name, log, busy)
        except Exception as ex:
            out[name] = "couldn't check (%s)" % ex
        checked[name] = time.time()
        if out[name] == "updated":
            log("Updated %s: %s" % (name, tool_version(name)))
    _write_json(tool_update_file(), checked)
    return out


def check_libs() -> dict:
    """Which Python runtime libraries are importable (from libs/ or the system)."""
    libs = config.libs_dir()
    if libs.is_dir() and str(libs) not in sys.path:
        sys.path.insert(0, str(libs))
    import importlib
    out = {}
    for mod in LIBS_MODULES:
        try:
            importlib.import_module(mod)
            out[mod] = True
        except Exception:
            out[mod] = False
    return out


def install_libs():
    """pip install requirements.txt into libs/ (no binaries shipped with FTA)."""
    libs = config.libs_dir()
    libs.mkdir(parents=True, exist_ok=True)
    req = config.code_dir() / "requirements.txt"
    base = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
            "--no-warn-script-location", "--upgrade", "--target", str(libs)]
    args = base + (["-r", str(req)] if req.is_file()
                   else list(FALLBACK_REQUIREMENTS))
    # pip unpacks wheels under TEMP and then moves them into --target. On
    # Windows an app on another drive (e.g. a USB stick) makes that move fail
    # with WinError 17, so keep pip's temp folder beside libs on the same drive.
    tmp = None
    rc = 1
    try:
        tmp = tempfile.mkdtemp(prefix=".fta-pip-", dir=str(libs.parent))
        env = dict(os.environ)
        for key in ("TEMP", "TMP", "TMPDIR"):
            env[key] = tmp
        print("  installing Python libraries into libs/ ...", flush=True)
        rc = subprocess.call(args, env=env)
        if rc != 0:
            # some portable Pythons need pip bootstrapped once
            try:
                subprocess.call([sys.executable, "-m", "ensurepip", "--upgrade"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                env=env)
                rc = subprocess.call(args, env=env)
            except Exception:
                pass
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    return rc == 0


def ensure_libs(quiet=False) -> bool:
    st = check_libs()
    if all(st.values()):
        return True
    if not quiet:
        print("FTA first-run setup: installing Python libraries (%s)"
              % ", ".join(k for k, v in st.items() if not v), flush=True)
    try:
        install_libs()
    except Exception as ex:
        print("  library setup failed: %s" % ex, flush=True)
    return all(check_libs().values())


def _try_install(label: str, fn) -> bool:
    try:
        fn()
        return True
    except Exception as ex:
        print("  %s setup failed: %s" % (label, ex), flush=True)
        return False


def core_tools_present() -> bool:
    """yt-dlp + ffmpeg + ffprobe are the required engines; N_m3u8DL-RE is optional."""
    return bool(_find("yt-dlp") and _find("ffmpeg") and _find("ffprobe"))


def ensure_all(quiet=False):
    missing = [k for k, v in check_tools().items() if not v]
    if missing and not quiet:
        print("FTA first-run setup: installing %s" % ", ".join(missing), flush=True)
    if not _find("yt-dlp"):
        _try_install("yt-dlp", install_ytdlp)
    if not _find("N_m3u8DL-RE"):
        _try_install("N_m3u8DL-RE (optional streaming engine)", install_nm3u8dl)
    if not (_find("ffmpeg") and _find("ffprobe")):
        _try_install("ffmpeg", install_ffmpeg)
    try:
        ensure_libs(quiet=quiet)
    except Exception as ex:
        print("  library setup failed: %s" % ex, flush=True)
    return core_tools_present()


def main():
    try:
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    except Exception:
        pass
    ok = ensure_all()
    st = check_tools()
    print("tools:", ", ".join("%s=%s" % (k, "ok" if v else "MISSING") for k, v in st.items()))
    ls = check_libs()
    print("libraries:", ", ".join("%s=%s" % (k, "ok" if v else "MISSING") for k, v in ls.items()))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
