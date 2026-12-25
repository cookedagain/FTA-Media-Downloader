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
API_LIST_URL = "https://api.github.com/repos/%s/releases?per_page=20" % REPO
API_ALL_URL = "https://api.github.com/repos/%s/releases?per_page=100" % REPO
API_TAG_URL = ("https://api.github.com/repos/%s/releases/tags/v" % REPO) + "%s"
RAW_BASE_URL = ("https://raw.githubusercontent.com/%s/v" % REPO) + "%s/%s"
ROLLBACK_FLOOR = (1, 1, 4)
ROLLBACK_BACKUP_SUFFIX = ".pre-rollback"
ROLLBACK_MARKER_NAME = "rollback.json"
PENDING_UPDATE_NAME = ".update-pending.json"
INSTALL_CHECK_NAME = ".install-check.json"
BAT_MARKER_RE = re.compile(r"FTA-bat-version:\s*([\d.]+)")
SHIPPED_FILES = ("FTA.bat", "fta_app.py", "requirements.txt", "LICENSE",
                 "fta/data/services.json", "fta/updater.py")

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


def _is_version_tag(tag: str) -> bool:
    return bool(re.match(r"^[vV]?\d", str(tag or "").strip()))


def _normalize_assets(raw_assets) -> list:
    assets = []
    if not isinstance(raw_assets, list):
        return assets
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
    return assets


def _gh_error(cur: str, ex: Exception) -> dict:
    msg = str(ex)
    status = getattr(ex, "status", None)
    if status == 404 or "404" in msg:
        msg = ("no public release metadata (repository may be private or no "
               "release published yet)")
    elif status in (403, 429) or "rate limit" in msg.lower():
        msg = "GitHub rate limit reached - try again later"
    return {"ok": False, "current": cur, "latest": "",
            "update_available": False, "error": msg[:160], "prerelease": False}


def _result_from_release(data: dict, cur: str) -> dict:
    tag = str(data.get("tag_name") or data.get("name") or "")
    latest = tag.lstrip("vV")
    if not latest:
        return {"ok": False, "current": cur, "latest": "",
                "update_available": False, "error": "release carries no version tag",
                "prerelease": False}
    page = str(data.get("html_url") or "")
    if page and not page.lower().startswith("https://"):
        page = ""
    return {
        "ok": True, "current": cur, "latest": latest,
        "update_available": is_newer(latest, cur),
        "url": page,
        "name": str(data.get("name") or ""),
        "notes": str(data.get("body") or "")[:2000],
        "assets": _normalize_assets(data.get("assets")),
        "prerelease": bool(data.get("prerelease")),
    }


def check(current: str = "", timeout: int = 12, beta=None) -> dict:
    cur = current or VERSION
    from . import net
    if beta is None:
        try:
            from . import config
            beta = bool(config.settings().get("beta_updates"))
        except Exception:
            beta = False
    headers = {"Accept": "application/vnd.github+json"}
    try:
        if beta:
            raw = net.fetch_text(API_LIST_URL, timeout=timeout, headers=headers)
            data = json.loads(raw)
        else:
            raw = net.fetch_text(API_URL, timeout=timeout, headers=headers)
            data = json.loads(raw)
    except Exception as ex:
        return _gh_error(cur, ex)
    if beta:
        if not isinstance(data, list):
            return {"ok": False, "current": cur, "latest": "",
                    "update_available": False,
                    "error": "release list is not a JSON array",
                    "prerelease": False}
        chosen, best = None, None
        for r in data:
            if not isinstance(r, dict) or r.get("draft"):
                continue  # a draft is the owner's staging copy; nobody can download it
            tag = str(r.get("tag_name") or r.get("name") or "")
            if not _is_version_tag(tag):
                continue
            t = version_tuple(tag)
            if best is None or t > best or (
                    t == best and chosen is not None
                    and chosen.get("prerelease") and not r.get("prerelease")):
                # equal version: the stable release wins over the pre-release
                chosen, best = r, t
        if chosen is None:
            return {"ok": False, "current": cur, "latest": "",
                    "update_available": False,
                    "error": "no public release metadata (repository may be private or no "
                             "release published yet)",
                    "prerelease": False}
        data = chosen
    if not isinstance(data, dict):
        return {"ok": False, "current": cur, "latest": "",
                "update_available": False,
                "error": "release metadata is not a JSON object",
                "prerelease": False}
    if not beta and (data.get("draft") or data.get("prerelease")):
        return {"ok": False, "current": cur, "latest": "",
                "update_available": False,
                "error": "latest release is not a stable release",
                "prerelease": bool(data.get("prerelease"))}
    return _result_from_release(data, cur)


def rollback_releases(releases=None, current=None) -> list:
    """The list for 'Install a different version': stable releases only,
    newest first, the running version marked current and releases older than
    ROLLBACK_FLOOR marked too old. -> list of dicts with version, zip, page,
    notes, current, too_old, selectable, why (plus normalized assets)."""
    if releases is None:
        from . import net
        raw = net.fetch_text(API_ALL_URL, timeout=12,
                             headers={"Accept": "application/vnd.github+json"})
        releases = json.loads(raw)
    if not isinstance(releases, list):
        raise ValueError("release list is not a JSON array")
    now = version_tuple(current or VERSION)
    out = []
    for r in releases:
        if not isinstance(r, dict) or r.get("draft") or r.get("prerelease"):
            continue
        tag = str(r.get("tag_name") or "")
        if not _is_version_tag(tag):
            continue
        version = tag.lstrip("vV")
        v = version_tuple(version)
        assets = _normalize_assets(r.get("assets"))
        want = ("FTA-v%s.zip" % version).lower()
        asset = next((a for a in assets
                      if str(a.get("name") or "").lower() == want), None)
        zip_url = asset["url"] if asset else None
        is_current = v == now
        too_old = v < ROLLBACK_FLOOR
        if is_current:
            why = "this one"
        elif too_old:
            why = "too old to roll back to"
        elif not zip_url:
            why = "no download in this release"
        else:
            why = ""
        page = str(r.get("html_url") or "")
        if page and not page.lower().startswith("https://"):
            page = ""
        out.append({
            "version": version, "zip": zip_url, "page": page,
            "notes": str(r.get("body") or "")[:2000], "current": is_current,
            "too_old": too_old, "selectable": not why, "why": why,
            "latest": version, "url": page,
            "name": str(r.get("name") or ""), "assets": assets,
        })
    out.sort(key=lambda r: version_tuple(r["version"]), reverse=True)
    return out


def _digest_hex(digest: str) -> str:
    want = str(digest or "").strip().lower()
    if want.startswith("sha256:"):
        want = want.split(":", 1)[1]
    if len(want) != 64 or any(c not in "0123456789abcdef" for c in want):
        return ""
    return want


def _digest_from_sumfile_text(text: str, asset_name: str) -> str:
    """The sha256 a SHA256SUMS.txt lists for |asset_name| (or '')."""
    want = str(asset_name or "").lower()
    for line in str(text or "").splitlines():
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        name = Path(parts[1].strip().lstrip("*")).name.lower()
        d = parts[0].strip().lower()
        if name == want and re.fullmatch(r"[0-9a-f]{64}", d):
            return d
    return ""


def _base_dir(base=None) -> Path:
    if base is not None:
        return Path(base).resolve()
    return Path(config_code_dir()).resolve()


def _settings_path(base=None) -> Path:
    from . import config
    if base is None:
        return config.settings_path()
    b = _base_dir(base)
    if b == Path(config_code_dir()).resolve():
        return config.settings_path()
    return b / "config" / "settings.json"


def _pending_file(base=None) -> Path:
    return _base_dir(base) / "bin" / PENDING_UPDATE_NAME


def _install_check_file(base=None) -> Path:
    return _base_dir(base) / "bin" / INSTALL_CHECK_NAME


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


def stage_update(release: dict, root=None, logs_dir=None, rollback=False) -> dict:
    """Download and verify the release zip, then stage it beside the app.
    rollback=True stages an older (or different) stable release instead:
    verified the same way, refusing the running version or anything below
    ROLLBACK_FLOOR, with settings.json backed up first."""
    if not isinstance(release, dict):
        raise ValueError("no newer FTA release to install")
    if rollback:
        latest = str(release.get("version") or release.get("latest") or "").strip()
        if not latest:
            raise ValueError("release carries no version tag")
        target = version_tuple(latest)
        if not _is_version_tag(latest):
            raise ValueError("release carries no version tag")
        if target == version_tuple(VERSION):
            raise ValueError("v%s is the version you're running already - pick a "
                             "different one." % latest)
        if target < ROLLBACK_FLOOR:
            raise ValueError("v%s is too old to roll back to - roll-backs only go "
                             "back to v%s." % (latest, ".".join(str(x) for x in ROLLBACK_FLOOR)))
        release = dict(release, latest=latest)
    else:
        if not release.get("update_available"):
            raise ValueError("no newer FTA release to install")
        latest = str(release.get("latest") or "").strip()
        if not latest:
            raise ValueError("release carries no version tag")
    asset = pick_update_asset(release)
    if asset is None and rollback:
        # rollback rows carry the zip URL directly ('zip'), with assets optional
        zurl = str(release.get("zip") or "")
        if zurl.lower().startswith("https://"):
            asset = {"name": "FTA-v%s.zip" % latest, "url": zurl,
                     "size": 0, "digest": str(release.get("digest") or "")}
    if asset is None:
        raise ValueError("release has no FTA-v%s.zip asset" % latest)
    want = _digest_hex(asset.get("digest") or "")
    from . import net
    if not want and rollback:
        # older release metadata may not carry a digest: use SHA256SUMS.txt
        sum_urls = []
        sum_asset = next(
            (a for a in (release.get("assets") or [])
             if isinstance(a, dict)
             and str(a.get("name") or "").lower() == "sha256sums.txt"
             and str(a.get("url") or "").lower().startswith("https://")), None)
        if sum_asset is not None:
            sum_urls.append(str(sum_asset.get("url") or ""))
        zurl = str(asset.get("url") or "")
        if zurl.lower().startswith("https://") and "/" in zurl:
            derived = zurl.rsplit("/", 1)[0] + "/SHA256SUMS.txt"
            if derived not in sum_urls:
                sum_urls.append(derived)
        for sum_url in sum_urls:
            try:
                want = _digest_from_sumfile_text(
                    net.fetch_text(sum_url, timeout=30),
                    "FTA-v%s.zip" % latest)
            except Exception:
                want = ""
            if want:
                break
    if not want:
        raise ValueError("release asset has no usable SHA-256 digest")
    url = str(asset.get("url") or "")
    if not url.lower().startswith("https://"):
        raise ValueError("release asset has no HTTPS download URL")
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
        if rollback:
            if got_version == VERSION:
                raise ValueError("v%s is the version you're running already - pick a "
                                 "different one." % got_version)
            if version_tuple(got_version) < ROLLBACK_FLOOR:
                raise ValueError("v%s is too old to roll back to - roll-backs only go "
                                 "back to v%s." % (got_version, ".".join(
                                     str(x) for x in ROLLBACK_FLOOR)))
        else:
            if version_tuple(got_version) <= version_tuple(VERSION):
                raise ValueError("the downloaded zip isn't newer than this version")
        if rollback:
            settings_file = _settings_path(base)
            if settings_file.is_file():
                backup = settings_file.with_name(
                    settings_file.name + ROLLBACK_BACKUP_SUFFIX)
                shutil.copy2(str(settings_file), str(backup))
                Path(str(backup) + ".version").write_text(VERSION, encoding="utf-8")
        script = stage / "apply_update.py"
        script.write_text(APPLY_SCRIPT, encoding="utf-8", newline="\n")
        pending = {"version": latest}
        if rollback:
            pending["rollback"] = True
            from . import config
            config.atomic_write_json(stage / ROLLBACK_MARKER_NAME,
                                     {"version": latest, "from": VERSION})
            config.atomic_write_json(_pending_file(base), pending)
        else:
            from . import config
            config.atomic_write_json(_pending_file(base), pending)
        return {"version": latest, "root": str(base),
                "stage_dir": str(stage), "new_dir": str(new_root),
                "apply_script": str(script), "asset": asset,
                "sha256": got, "rollback": bool(rollback)}
    except zipfile.BadZipFile as ex:
        shutil.rmtree(stage, ignore_errors=True)
        raise ValueError("update download is not a valid zip: %s" % ex)
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise


def restore_rollback_settings(log=print, current=None, base=None) -> bool:
    """The next forward update after a roll-back: if settings.json.pre-rollback
    is from a version at or above this one, put back the keys the older
    version dropped or reset (compared against the backup; a setting changed
    by hand on the older version is kept), then rename the backup to
    settings.json.pre-rollback.restored. -> True when a backup was resolved."""
    settings_file = _settings_path(base)
    backup = settings_file.with_name(settings_file.name + ROLLBACK_BACKUP_SUFFIX)
    version_path = Path(str(backup) + ".version")
    if not backup.is_file():
        return False
    try:
        from_version = version_path.read_text(encoding="utf-8-sig").strip()
    except OSError:
        return False
    if not _is_version_tag(from_version):
        return False
    if version_tuple(from_version) < version_tuple(current or VERSION):
        return False
    try:
        saved = json.loads(backup.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    if not isinstance(saved, dict):
        return False
    try:
        cur = json.loads(settings_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        cur = {}
    if not isinstance(cur, dict):
        cur = {}
    from . import config
    defaults = config.DEFAULTS
    restored = []
    for k, bval in saved.items():
        if k not in defaults:
            continue  # a key this version doesn't know either
        dval = defaults[k]
        if isinstance(dval, bool):
            if not isinstance(bval, bool):
                continue
        elif isinstance(dval, int):
            if isinstance(bval, bool):
                continue
            try:
                bval = int(bval)
            except (TypeError, ValueError):
                continue
        elif isinstance(dval, float):
            if isinstance(bval, bool):
                continue
            try:
                bval = float(bval)
            except (TypeError, ValueError):
                continue
        else:
            if isinstance(bval, bool) or not isinstance(bval, (str, int, float)):
                continue
            bval = str(bval)
        if k not in cur:
            cur[k] = bval
            restored.append(k)
        elif cur[k] == dval and bval != dval and cur[k] != bval:
            cur[k] = bval  # the older version reset it to the default: restore it
            restored.append(k)
    if restored:
        try:
            config.atomic_write_text(settings_file,
                                     json.dumps(cur, indent=2, ensure_ascii=False))
            config.reset_cache()
        except OSError:
            pass
    restored_path = Path(str(backup) + ".restored")
    try:
        if restored_path.exists():
            restored_path.unlink()
        os.replace(str(backup), str(restored_path))
        if version_path.is_file():
            restored_version = Path(str(restored_path) + ".version")
            if restored_version.exists():
                restored_version.unlink()
            os.replace(str(version_path), str(restored_version))
    except OSError:
        pass
    if restored:
        log("Your settings from v%s are back - restored %d that the older "
            "version had reset or dropped." % (from_version, len(restored)))
    else:
        log("Your settings from v%s are in step with this version - the "
            "roll-back backup is kept as %s."
            % (from_version, restored_path.name))
    return True


def finish_pending_update(log=print, base=None) -> None:
    """Resolve the marker stage_update leaves, at the next start. If this
    version is the marker's target, the copy finished: marker and staging go,
    one plain line. If the install is older, the copy was cut short; the marker
    stays so the update is offered again, and one plain line says so."""
    pending = _pending_file(base)
    if not pending.is_file():
        return
    try:
        info = json.loads(pending.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        info = {}
    if not isinstance(info, dict):
        info = {}
    target_ver = str(info.get("version") or "")
    target = version_tuple(target_ver) if _is_version_tag(target_ver) else ()
    if not target:
        try:
            pending.unlink()
        except OSError:
            pass
        return
    cur = version_tuple(VERSION)
    if cur > target:
        try:
            pending.unlink()
        except OSError:
            pass
        return  # stale: this install is already newer than the pending update
    if cur < target:
        log("The last update to v%s didn't finish installing - FTA will offer "
            "it again." % info.get("version"))
        return
    try:
        pending.unlink()
    except OSError:
        pass
    stage_parent = _base_dir(base) / "logs"
    try:
        for d in stage_parent.glob("fta-update-%s-*" % target_ver):
            shutil.rmtree(d, ignore_errors=True)
    except OSError:
        pass
    if info.get("rollback"):
        log("The roll-back to v%s finished." % info.get("version"))
    else:
        log("The update to v%s finished." % info.get("version"))


def _install_check_due(base=None) -> bool:
    try:
        data = json.loads(_install_check_file(base).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return True
    return not isinstance(data, dict) or data.get("last") != VERSION


def _fetch_json(url: str, timeout: int = 30) -> dict:
    from . import net
    raw = net.fetch_text(url, timeout=timeout,
                         headers={"Accept": "application/vnd.github+json"})
    return json.loads(raw)


def _restore_bat(name: str, log, base: Path) -> bool:
    """Replace a launcher that's older than the app (or gone) with this
    version's own, downloaded from this release's tag. -> True if current."""
    from . import net
    url = RAW_BASE_URL % (VERSION, name.replace(" ", "%20"))
    dest = base / name
    tmp = base / (name + ".new")
    try:
        data = net.fetch_bytes(url, timeout=30, max_bytes=2 * 1024 * 1024)
        if not data:
            raise RuntimeError("downloaded file was empty")
        text = data.decode("utf-8", "replace")
        m = BAT_MARKER_RE.search(text)
        if not m or version_tuple(m.group(1)) != version_tuple(VERSION):
            raise RuntimeError("it isn't the v%s launcher" % VERSION)
        config_temp = tmp
        config_temp.write_bytes(data)
        existed = dest.is_file()
        try:
            if existed:
                os.replace(str(dest), str(dest.with_name(name + ".bak")))
                log("  %s was from an older version - replaced it (the old one "
                    "is %s)." % (name, name + ".bak"))
            else:
                log("  %s was missing - restored it from the release." % name)
        except OSError:
            log("  %s was missing - restored it from the release." % name)
        os.replace(str(tmp), str(dest))
        return True
    except Exception as ex:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        log("  couldn't replace %s: %s" % (name, ex))
        return False


def _restore_shipped(missing: list, log, base: Path) -> None:
    """Re-fetch files that ship in the release zip from this version's own
    release, SHA-256 verified the same way an update is."""
    from . import net
    try:
        rel = _fetch_json(API_TAG_URL % VERSION)
        if not isinstance(rel, dict):
            raise ValueError("release metadata is not a JSON object")
        assets = {str(a.get("name") or ""): a for a in (rel.get("assets") or [])
                  if isinstance(a, dict)}
    except Exception as ex:
        log("  couldn't reach the v%s release to restore them: %s" % (VERSION, ex))
        return
    zip_name = "FTA-v%s.zip" % VERSION
    zip_asset = next((a for n, a in assets.items()
                      if n.lower() == zip_name.lower()), None)
    zip_url = str((zip_asset or {}).get("browser_download_url") or "")
    if not zip_url:
        log("  the v%s release has no zip attached, so they can't be restored "
            "automatically." % VERSION)
        return
    want = _digest_hex((zip_asset or {}).get("digest") or "")
    if not want:
        sum_asset = next((a for n, a in assets.items()
                          if n.lower() == "sha256sums.txt"), None)
        sum_url = str((sum_asset or {}).get("browser_download_url") or "")
        if sum_url:
            try:
                want = _digest_from_sumfile_text(
                    net.fetch_text(sum_url, timeout=30), zip_name)
            except Exception:
                want = ""
    if not want:
        log("  couldn't verify the missing files: the release has no readable "
            "SHA256SUMS.txt checksum - not restored.")
        return
    work = base / "logs" / "fta-selfcheck"
    try:
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True, exist_ok=True)
        log("  fetching the v%s release zip to restore them ..." % VERSION)
        data = net.fetch_bytes(zip_url, timeout=120,
                               max_bytes=MAX_UPDATE_BYTES + 1)
        if not data or len(data) > MAX_UPDATE_BYTES:
            raise RuntimeError("download was empty or too large")
        got = hashlib.sha256(data).hexdigest()
        if got != want:
            raise RuntimeError("SHA-256 mismatch (got %s, expected %s)" % (got, want))
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            files = _validated_members(zf)
            by_name = {info.filename: info for info in files}
            names = list(by_name)
            for rel_path in missing:
                member = "FTA/" + rel_path
                if member not in by_name:
                    cand = [n for n in names
                            if n.replace("\\", "/").endswith("/" + rel_path)]
                    if not cand:
                        log("  %s isn't in the release zip - skipping it." % rel_path)
                        continue
                    member = cand[0]
                dest = base.joinpath(*rel_path.split("/"))
                dest.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(by_name[member]) as src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out)
                log("  restored %s from the release zip." % rel_path)
    except Exception as ex:
        log("  couldn't restore the missing files: %s" % ex)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def install_selfcheck(log=lambda t: None, base=None) -> list:
    """Look the installation over and fix what a botched unzip, an antivirus or
    an old launcher leaves behind. -> the list of things it found and did."""
    base_dir = _base_dir(base)
    found = []

    def note(t):
        found.append(t)
        log(t)

    if os.name != "nt":
        return found

    # state files a half-finished save left unparseable: keep the old bytes,
    # start fresh (next load uses defaults)
    for rel, label in (("config/settings.json", "Settings"),
                       ("config/licenses.json", "License endpoints"),
                       ("config/relays.json", "Relays"),
                       ("config/relay_routes.json", "Relay routes"),
                       ("data/keys.json", "Saved keys"),
                       ("data/service_status.json", "Service status")):
        path = base_dir.joinpath(*rel.split("/"))
        try:
            json.loads(path.read_text(encoding="utf-8-sig"))
            continue
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            pass
        try:
            os.replace(str(path), str(path) + ".broken")
            note("%s didn't parse any more - kept it as %s and starting a fresh one."
                 % (label, path.name + ".broken"))
        except OSError:
            note("%s didn't parse any more, but the file couldn't be moved aside." % label)

    # 0-byte tool stubs: an empty file makes every later check believe the tool is there
    for name in ("yt-dlp", "ffmpeg", "ffprobe", "N_m3u8DL-RE"):
        stub = base_dir / "bin" / (name + ".exe")
        try:
            if stub.is_file() and stub.stat().st_size == 0:
                stub.unlink()
                note("%s was a 0-byte stub - deleted, so it gets downloaded again." % name)
        except OSError:
            pass

    def shipped_ok(rel):
        p = base_dir.joinpath(*rel.split("/"))
        try:
            return p.is_file() and p.stat().st_size > 0
        except OSError:
            return False

    stale, missing = [], []
    bat = "FTA.bat"
    if not shipped_ok(bat):
        missing.append(bat)
    else:
        try:
            text = (base_dir / bat).read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        m = BAT_MARKER_RE.search(text)
        v = m.group(1) if m else ""
        if not v or version_tuple(v) < version_tuple(VERSION):
            stale.append(bat)
    missing += [f for f in SHIPPED_FILES if f != bat and not shipped_ok(f)]

    if stale or missing:
        note("The installation needed attention:")
        for name in sorted(set(stale) | {b for b in missing if b == bat}):
            if _restore_bat(name, log, base_dir):
                missing = [f for f in missing if f != name]
        if missing:
            _restore_shipped(missing, log, base_dir)
        still = [f for f in SHIPPED_FILES if not shipped_ok(f)]
        if still:
            note("  still missing: %s - unzip the release zip over the folder "
                 "to replace them." % ", ".join(still))
    if not found:
        log("The installation looks complete (v%s)." % VERSION)
    try:
        from . import config
        config.atomic_write_json(_install_check_file(base_dir), {"last": VERSION})
    except OSError:
        pass
    return found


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
