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
import shutil
import ssl
import subprocess
import sys
import tempfile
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
    if (b / exe).is_file():
        return b / exe
    import shutil
    return shutil.which(name)


def install_ytdlp():
    if _find("yt-dlp"):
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
