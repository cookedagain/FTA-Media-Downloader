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

UA = {"User-Agent": "FTA/%s" % VERSION}
GH_API = "https://api.github.com/repos/%s/releases/latest"


def _ssl_context():
    """Verified TLS context (vendored certifi when available)."""
    try:
        from . import net
        return net._ssl_context()
    except Exception:
        return ssl.create_default_context()


def _get(url, timeout=60):
    low = str(url or "").lower()
    if low.startswith("http://") or not low.startswith("https://"):
        raise RuntimeError("refusing non-HTTPS download URL: %s" % (url or ""))
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as r:
        return r.read()


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def verify_sha256(data: bytes, expected: str, label: str):
    """Raise unless the SHA-256 of |data| matches |expected| (hex, optional
    'sha256:' prefix). Returns the lowercase digest."""
    want = str(expected or "").strip().lower()
    if want.startswith("sha256:"):
        want = want.split(":", 1)[1]
    if len(want) != 64 or any(c not in "0123456789abcdef" for c in want):
        raise RuntimeError("%s: upstream gave no usable SHA-256 checksum" % label)
    got = sha256_hex(data)
    if got != want:
        raise RuntimeError("%s failed SHA-256 verification (got %s, expected %s)"
                           % (label, got, want))
    return got


def _download(url, dest: Path, label: str, expected_sha256: str = ""):
    print("  downloading %s ..." % label, flush=True)
    data = _get(url, timeout=300)
    if expected_sha256:
        verify_sha256(data, expected_sha256, label)
        print("  %s SHA-256 verified." % label, flush=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    try:
        tmp.write_bytes(data)
        os.replace(str(tmp), str(dest))
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
    return len(data)


def _gh_latest(repo):
    d = json.loads(_get(GH_API % repo, timeout=30).decode("utf-8"))
    return d.get("assets", [])


def _gh_asset(repo, name_eq=None, name_has=()):
    """Find an asset on a repo's latest GitHub release; returns its dict."""
    assets = _gh_latest(repo)
    for a in assets:
        name = (a.get("name") or "")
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


def install_ffmpeg():
    if _find("ffmpeg") and _find("ffprobe"):
        return
    b = config.bin_dir()
    b.mkdir(parents=True, exist_ok=True)
    data = None
    errors = []
    # 1) gyan.dev publishes a .sha256 companion file next to the zip
    gyan = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
    try:
        print("  downloading ffmpeg ...", flush=True)
        want = _get(gyan + ".sha256", timeout=30).decode("ascii", "replace").strip().split()[0]
        blob = _get(gyan, timeout=600)
        verify_sha256(blob, want, "ffmpeg")
        print("  ffmpeg SHA-256 verified.", flush=True)
        data = blob
    except Exception as ex:
        errors.append("gyan.dev: %s" % ex)
    # 2) BtbN GitHub release asset (digest from the GitHub API)
    if data is None:
        try:
            asset = _gh_asset("BtbN/FFmpeg-Builds",
                              name_eq="ffmpeg-master-latest-win64-gpl.zip")
            if not asset:
                raise RuntimeError("no win64-gpl zip asset on the latest release")
            digest = asset.get("digest") or ""
            if not digest:
                raise RuntimeError("release asset carries no SHA-256 digest")
            print("  downloading %s ..." % asset.get("name"), flush=True)
            blob = _get(asset.get("browser_download_url") or "", timeout=600)
            verify_sha256(blob, digest, "ffmpeg")
            print("  ffmpeg SHA-256 verified.", flush=True)
            data = blob
        except Exception as ex:
            errors.append("BtbN: %s" % ex)
    if data is None:
        raise RuntimeError("could not download ffmpeg (%s)" % "; ".join(errors))
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        found = {}
        for name in ("ffmpeg.exe", "ffprobe.exe"):
            hit = None
            for n in z.namelist():
                if n.lower().endswith("/" + name) or n.lower() == name:
                    hit = n
                    break
            if hit:
                found[name] = z.read(hit)
        for name, blob in found.items():
            tmp = b / (name + ".part")
            tmp.write_bytes(blob)
            os.replace(str(tmp), str(b / name))
    if not _find("ffmpeg"):
        raise RuntimeError("ffmpeg download did not contain ffmpeg.exe")


def install_nm3u8dl():
    if _find("N_m3u8DL-RE"):
        return
    b = config.bin_dir()
    b.mkdir(parents=True, exist_ok=True)
    pick = None
    for a in _gh_latest("nilaoda/N_m3u8DL-RE"):
        name = (a.get("name") or "").lower()
        if "win-x64" not in name or not name.endswith(".zip"):
            continue
        if a.get("digest"):
            pick = a
            break
        if pick is None:
            pick = a
    if not pick:
        raise RuntimeError("no Windows release found for N_m3u8DL-RE")
    print("  downloading %s ..." % pick["name"], flush=True)
    data = _get(pick["browser_download_url"], timeout=300)
    digest = pick.get("digest") or ""
    if not digest:
        raise RuntimeError("N_m3u8DL-RE release asset carries no SHA-256 digest")
    verify_sha256(data, digest, pick["name"])
    print("  %s SHA-256 verified." % pick["name"], flush=True)
    exe = None
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for n in z.namelist():
            if n.lower().endswith("n_m3u8dl-re.exe"):
                exe = z.read(n)
                break
    if exe is None:
        raise RuntimeError("N_m3u8DL-RE download did not contain the engine")
    tmp = b / "N_m3u8DL-RE.exe.part"
    tmp.write_bytes(exe)
    os.replace(str(tmp), str(b / "N_m3u8DL-RE.exe"))
    if not _find("N_m3u8DL-RE"):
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
            "--no-warn-script-location", "--target", str(libs)]
    args = base + (["-r", str(req)] if req.is_file()
                   else ["requests>=2.32.5", "pycryptodome>=3.23.0",
                         "pywidevine>=1.9.0,<2", "PySocks>=1.7.1"])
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
    """yt-dlp + ffmpeg are the required engines; N_m3u8DL-RE is optional."""
    return bool(_find("yt-dlp") and _find("ffmpeg"))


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
