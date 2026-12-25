"""Check GitHub Releases for a newer FTA version and install it in place.

The update check is best effort and needs no token. Installing a release
downloads the scripts-only zip, verifies the GitHub-published SHA-256 digest,
extracts it into a staging folder beside the app and starts a tiny standalone
helper. The helper waits for FTA to exit, atomically swaps the runtime files
(leaving bin/, libs/, config/, data/, downloads/ and logs/ untouched), then
starts the new version again. If anything fails it restores the old files.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from . import VERSION

REPO = "cookedagain/FTA-Media-Downloader"
API_URL = "https://api.github.com/repos/%s/releases/latest" % REPO

MAX_UPDATE_BYTES = 20 * 1024 * 1024
MAX_EXTRACTED_BYTES = 50 * 1024 * 1024
_CORE_FILES = ("FTA.bat", "fta_app.py", "requirements.txt", "LICENSE")
_REQUIRED_MEMBERS = (
    "FTA/FTA.bat",
    "FTA/fta_app.py",
    "FTA/requirements.txt",
    "FTA/LICENSE",
    "FTA/fta/__init__.py",
    "FTA/fta/updater.py",
    "FTA/fta/data/services.json",
)

# Standalone helper written into the staging folder. It uses only the Python
# standard library so it can still run after fta/ has been replaced.
APPLY_SCRIPT = r'''"""Apply a staged FTA update after the old app process has exited."""
from __future__ import annotations

import argparse
import ctypes
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path

ITEMS = ("fta", "FTA.bat", "fta_app.py", "requirements.txt", "LICENSE")
REQUIRED = ("fta/__init__.py", "fta/updater.py", "fta/data/services.json",
            "FTA.bat", "fta_app.py", "requirements.txt", "LICENSE")


def _log(path, msg):
    try:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def _wait_pid(pid, timeout=90):
    if not pid:
        return
    timeout_ms = max(0, int(timeout * 1000))
    if os.name == "nt":
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int,
                                        ctypes.c_uint32]
            k32.OpenProcess.restype = ctypes.c_void_p
            k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            k32.WaitForSingleObject.restype = ctypes.c_uint32
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            h = k32.OpenProcess(0x00100000, False, int(pid))
            if not h:
                return
            try:
                k32.WaitForSingleObject(h, timeout_ms)
            finally:
                k32.CloseHandle(h)
        except Exception:
            pass
        return
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            os.kill(int(pid), 0)
        except OSError:
            return
        time.sleep(0.1)


def _remove(path):
    path = Path(path)
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _move(src, dst):
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))


def _pythonw(root):
    bundled = Path(root) / "bin" / "python" / "pythonw.exe"
    if bundled.is_file():
        return str(bundled)
    exe = Path(sys.executable)
    pw = exe.with_name("pythonw.exe")
    return str(pw if pw.is_file() else exe)


def _launch(root):
    root = Path(root)
    flags = 0
    if os.name == "nt":
        flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | NEW_PROCESS_GROUP
    subprocess.Popen(
        [_pythonw(root), str(root / "fta_app.py")],
        cwd=str(root), close_fds=True, creationflags=flags,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL)


def _message(title, text):
    if os.name != "nt":
        return
    try:
        ctypes.windll.user32.MessageBoxW(0, str(text), str(title), 0x10)
    except Exception:
        pass


def _refresh_libs(root, log_path):
    code = ("from fta import bootstrap; "
            "raise SystemExit(0 if bootstrap.install_libs() else 1)")
    exe = Path(_pythonw(root))
    if exe.name.lower() == "pythonw.exe":
        console = exe.with_name("python.exe")
        if console.is_file():
            exe = console
    try:
        p = subprocess.run(
            [str(exe), "-c", code],
            cwd=str(root), env=dict(os.environ),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            timeout=600)
        _log(log_path, "library refresh rc=%s %s"
             % (p.returncode, (p.stdout or "")[-2000:]))
    except Exception as ex:
        _log(log_path, "library refresh warning: %s" % ex)


def apply_update(root, stage, log_path, version, restart=True):
    root = Path(root).resolve()
    stage = Path(stage).resolve()
    new = stage / "new"
    backup = stage / "backup"
    for rel in REQUIRED:
        if not (new / rel).is_file():
            raise RuntimeError("staged update is missing %s" % rel)
    old_req = ((root / "requirements.txt").read_bytes()
               if (root / "requirements.txt").is_file() else b"")
    new_req = (new / "requirements.txt").read_bytes()
    backup.mkdir(parents=True, exist_ok=True)
    moved = []
    applied = []
    try:
        for name in ITEMS:
            src = root / name
            if src.exists() or src.is_symlink():
                _move(src, backup / name)
                moved.append(name)
        for name in ITEMS:
            src = new / name
            if not src.exists():
                raise RuntimeError("staged update is missing %s" % name)
            _move(src, root / name)
            applied.append(name)
    except Exception:
        for name in reversed(applied):
            try:
                _remove(root / name)
            except Exception as ex:
                _log(log_path, "rollback cleanup failed for %s: %s" % (name, ex))
        for name in reversed(moved):
            try:
                _move(backup / name, root / name)
            except Exception as ex:
                _log(log_path, "rollback restore failed for %s: %s" % (name, ex))
        raise
    _log(log_path, "installed FTA %s into %s" % (version or "?", root))
    if old_req != new_req:
        _log(log_path, "requirements.txt changed; refreshing runtime libraries")
        _refresh_libs(root, log_path)
    if restart:
        _launch(root)
        _log(log_path, "started FTA %s" % (version or "?"))
    shutil.rmtree(stage, ignore_errors=True)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    ap.add_argument("--stage", required=True)
    ap.add_argument("--pid", type=int, default=0)
    ap.add_argument("--wait", type=int, default=90)
    ap.add_argument("--log", default="")
    ap.add_argument("--version", default="")
    ap.add_argument("--no-launch", action="store_true")
    a = ap.parse_args(argv)
    root = Path(a.root).resolve()
    log_path = Path(a.log) if a.log else (root / "logs" / "update.log")
    ok = False
    try:
        _wait_pid(a.pid, a.wait)
        apply_update(root, a.stage, log_path, a.version,
                     restart=not a.no_launch)
        ok = True
        return 0
    except Exception as ex:
        _log(log_path, "update failed: %s\n%s" % (ex, traceback.format_exc()))
        if not a.no_launch:
            try:
                _launch(root)
            except Exception:
                pass
            _message("FTA update failed",
                     "FTA couldn't install the update:\n%s\n\nYour old version "
                     "was restored.\nDetails: %s" % (ex, log_path))
        return 1


if __name__ == "__main__":
    sys.exit(main())
'''


def version_tuple(v: str) -> tuple:
    nums = []
    for part in str(v or "").strip().lstrip("vV").split("."):
        try:
            nums.append(int(part))
        except ValueError:
            nums.append(0)
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums[:3])


def is_newer(latest: str, current: str) -> bool:
    return version_tuple(latest) > version_tuple(current)


def check(current: str = "", timeout: int = 12) -> dict:
    cur = current or VERSION
    from . import net
    try:
        raw = net.fetch_text(API_URL, timeout=timeout,
                             headers={"Accept": "application/vnd.github+json"})
        data = json.loads(raw)
    except Exception as ex:
        msg = str(ex)
        status = getattr(ex, "status", None)
        if status == 404 or "404" in msg:
            msg = ("no public release metadata (repository may be private or no "
                   "release published yet)")
        elif status in (403, 429) or "rate limit" in msg.lower():
            msg = "GitHub rate limit reached - try again later"
        return {"ok": False, "current": cur, "latest": "",
                "update_available": False, "error": msg[:160]}
    if not isinstance(data, dict):
        return {"ok": False, "current": cur, "latest": "",
                "update_available": False,
                "error": "release metadata is not a JSON object"}
    tag = str(data.get("tag_name") or data.get("name") or "")
    latest = tag.lstrip("vV")
    if not latest:
        return {"ok": False, "current": cur, "latest": "",
                "update_available": False, "error": "release carries no version tag"}
    assets = []
    raw_assets = data.get("assets")
    if not isinstance(raw_assets, list):
        raw_assets = []
    for a in raw_assets:
        if not isinstance(a, dict):
            continue
        u = str(a.get("browser_download_url") or "")
        if not u.lower().startswith("https://"):
            continue  # never offer a missing or non-HTTPS download link
        try:
            size = int(a.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        assets.append({"name": a.get("name") or "",
                       "url": u,
                       "size": size,
                       "digest": str(a.get("digest") or "")})
    page = str(data.get("html_url") or "")
    if page and not page.lower().startswith("https://"):
        page = ""
    return {
        "ok": True, "current": cur, "latest": latest,
        "update_available": is_newer(latest, cur),
        "url": page,
        "name": str(data.get("name") or ""),
        "notes": str(data.get("body") or "")[:2000],
        "assets": assets,
    }


def _digest_hex(digest: str) -> str:
    want = str(digest or "").strip().lower()
    if want.startswith("sha256:"):
        want = want.split(":", 1)[1]
    if len(want) != 64 or any(c not in "0123456789abcdef" for c in want):
        return ""
    return want


def verify_asset(path, digest: str) -> dict:
    """Check a downloaded release asset against the GitHub-published SHA-256
    digest ('sha256:<hex>'). Raises ValueError on missing/mismatched digest."""
    want = _digest_hex(digest)
    if not want:
        raise ValueError("release asset has no usable SHA-256 digest")
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    got = h.hexdigest()
    if got != want:
        raise ValueError("SHA-256 mismatch (got %s, expected %s)" % (got, want))
    return {"ok": True, "sha256": got}


def pick_update_asset(release: dict):
    """Return the FTA-v<latest>.zip asset for a release result, or None."""
    latest = str((release or {}).get("latest") or "").strip()
    if not latest:
        return None
    want = ("FTA-v%s.zip" % latest).lower()
    assets = (release or {}).get("assets")
    if not isinstance(assets, list):
        return None
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        if str(asset.get("name") or "").lower() != want:
            continue
        url = str(asset.get("url") or "")
        if url.lower().startswith("https://"):
            return asset
    return None


def can_self_update(root=None) -> bool:
    if getattr(sys, "frozen", False):
        return False  # standalone FTA.exe is not the scripts-only release zip
    base = Path(root or config_code_dir()).resolve()
    return all((base / rel).is_file() for rel in
               ("FTA.bat", "fta_app.py", "fta/updater.py",
                "fta/data/services.json"))


def config_code_dir() -> Path:
    from . import config
    return config.code_dir()


def _pythonw_for(root: Path) -> str:
    bundled = Path(root) / "bin" / "python" / "pythonw.exe"
    if bundled.is_file():
        return str(bundled)
    exe = Path(sys.executable)
    pw = exe.with_name("pythonw.exe")
    return str(pw if pw.is_file() else exe)


def _version_in(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as ex:
        raise ValueError("update zip has no readable fta/__init__.py: %s" % ex)
    m = re.search(r'^VERSION = "([\d.]+)"', text, re.M)
    if not m:
        raise ValueError("update zip version is missing from fta/__init__.py")
    return m.group(1)


def _validated_members(zf: zipfile.ZipFile):
    names = zf.namelist()
    if len(names) != len(set(names)):
        raise ValueError("update zip has duplicate entries")
    files = []
    total = 0
    for info in zf.infolist():
        name = info.filename
        if "\\" in name or name.startswith("/") or ":" in name:
            raise ValueError("update zip has an unsafe path: %r" % name)
        if stat.S_ISLNK(info.external_attr >> 16):
            raise ValueError("update zip contains a symlink: %r" % name)
        is_dir = name.endswith("/")
        raw = name.rstrip("/")
        parts = raw.split("/") if raw else []
        if not parts or any(p in ("", ".", "..") for p in parts):
            raise ValueError("update zip has an unsafe path: %r" % name)
        if parts[0] != "FTA":
            raise ValueError("update zip entry is outside FTA/: %r" % name)
        if is_dir:
            if len(parts) > 1 and parts[1] != "fta":
                raise ValueError("update zip has an unexpected folder: %r" % name)
            continue
        if len(parts) < 2:
            raise ValueError("update zip has an unexpected file: %r" % name)
        if parts[1] != "fta" and not (len(parts) == 2 and parts[1] in _CORE_FILES):
            raise ValueError("update zip has an unexpected file: %r" % name)
        try:
            size = int(info.file_size)
        except (TypeError, ValueError):
            size = 0
        if size < 0:
            raise ValueError("update zip member has a bad size: %r" % name)
        total += size
        if total > MAX_EXTRACTED_BYTES:
            raise ValueError("update zip expands to more than %d MB"
                             % (MAX_EXTRACTED_BYTES // (1024 * 1024)))
        files.append(info)
    present = {info.filename for info in files}
    missing = [rel for rel in _REQUIRED_MEMBERS if rel not in present]
    if missing:
        raise ValueError("update zip is missing: %s" % ", ".join(missing))
    return files


def stage_update(release: dict, root=None, logs_dir=None) -> dict:
    """Download and verify the release zip, then stage it beside the app."""
    if not isinstance(release, dict) or not release.get("update_available"):
        raise ValueError("no newer FTA release to install")
    latest = str(release.get("latest") or "").strip()
    if not latest:
        raise ValueError("release carries no version tag")
    asset = pick_update_asset(release)
    if asset is None:
        raise ValueError("release has no FTA-v%s.zip asset" % latest)
    want = _digest_hex(asset.get("digest") or "")
    if not want:
        raise ValueError("release asset has no usable SHA-256 digest")
    url = str(asset.get("url") or "")
    if not url.lower().startswith("https://"):
        raise ValueError("release asset has no HTTPS download URL")
    from . import net
    try:
        data = net.fetch_bytes(url, timeout=120, max_bytes=MAX_UPDATE_BYTES + 1)
    except Exception as ex:
        raise RuntimeError("could not download update: %s" % str(ex)[:160]) from ex
    if not data:
        raise RuntimeError("update download was empty")
    if len(data) > MAX_UPDATE_BYTES:
        raise RuntimeError("update zip is larger than %d MB"
                           % (MAX_UPDATE_BYTES // (1024 * 1024)))
    got = hashlib.sha256(data).hexdigest()
    if got != want:
        raise ValueError("update SHA-256 mismatch (got %s, expected %s)"
                         % (got, want))
    base = Path(root or config_code_dir()).resolve()
    stage_parent = (Path(logs_dir).resolve() if logs_dir
                    else (base / "logs"))
    try:
        stage_parent.mkdir(parents=True, exist_ok=True)
        stage = Path(tempfile.mkdtemp(
            prefix="fta-update-%s-" % latest, dir=str(stage_parent)))
    except OSError as ex:
        raise RuntimeError("could not create update staging folder: %s" % ex)
    try:
        new_root = stage / "new"
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            files = _validated_members(zf)
            for info in files:
                rel = info.filename[len("FTA/"):]
                dest = new_root / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, open(dest, "wb") as dst:
                    shutil.copyfileobj(src, dst)
        got_version = _version_in(new_root / "fta" / "__init__.py")
        if got_version != latest:
            raise ValueError("update zip is version %s, release is %s"
                             % (got_version, latest))
        script = stage / "apply_update.py"
        script.write_text(APPLY_SCRIPT, encoding="utf-8", newline="\n")
        return {"version": latest, "root": str(base),
                "stage_dir": str(stage), "new_dir": str(new_root),
                "apply_script": str(script), "asset": asset,
                "sha256": got}
    except zipfile.BadZipFile as ex:
        shutil.rmtree(stage, ignore_errors=True)
        raise ValueError("update download is not a valid zip: %s" % ex)
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise


def start_installer(staged: dict, parent_pid=None, restart: bool = True) -> dict:
    """Start the detached helper that swaps files after |parent_pid| exits."""
    root = Path(staged["root"]).resolve()
    stage = Path(staged["stage_dir"]).resolve()
    script = Path(staged["apply_script"]).resolve()
    log_path = root / "logs" / "update.log"
    cmd = [
        _pythonw_for(root), str(script),
        "--root", str(root), "--stage", str(stage),
        "--pid", str(os.getpid() if parent_pid is None else int(parent_pid)),
        "--log", str(log_path),
        "--version", str(staged.get("version") or ""),
    ]
    if not restart:
        cmd.append("--no-launch")
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = 0x00000008 | 0x00000200
    p = subprocess.Popen(
        cmd, cwd=str(root), close_fds=True, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
    return {"pid": p.pid, "script": str(script), "log": str(log_path)}
