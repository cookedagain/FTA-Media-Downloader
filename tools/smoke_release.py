"""Smoke-test a built FTA release zip the way a user gets it.

    python tools/smoke_release.py [path/to/FTA-vX.Y.Z.zip]

Checks the SHA256SUMS.txt hash when present, extracts the zip into a temp
folder, then runs (against the extracted copy only, with a throwaway
FTA_HOME):

  1. `python -m fta.cli --version` and a service/registry import check
  2. a headless GUI smoke: build the main window withdrawn, verify the
     services tab, queue and dialog widgets, then destroy it

Exit code 0 and `release smoke OK` on success; non-zero on any failure.
"""
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

GUI_SMOKE_CODE = r"""
import sys, tkinter as tk
from fta.gui.app import FtaApp
root = tk.Tk()
root.withdraw()
app = FtaApp(root, smoke=True)
root.update()
n = len(app.svc_tree.get_children())
assert n >= 120, n
assert app._omni() == ""
assert app.simple_mode is True
assert app.nb.index(app.nb.select()) == 0
assert len(app.tile_btns) >= 8
for seq in ("<Control-l>", "<Control-Return>", "<F1>"):
    assert root.bind(seq), seq
root.update()
from fta.gui import dialogs
dialogs.settings_dialog(root)
root.update()
for w in list(root.winfo_children()):
    if isinstance(w, tk.Toplevel):
        w.destroy()
app.q.stop()
root.destroy()
print("gui: %d services listed" % n)
"""


def _default_zip() -> Path:
    sys.path.insert(0, str(ROOT))
    from fta import VERSION
    rel = "rel" + VERSION.replace(".", "")
    return ROOT / "logs" / rel / ("FTA-v%s.zip" % VERSION)


def _check_sums(zip_path: Path):
    sums = zip_path.parent / "SHA256SUMS.txt"
    if not sums.is_file():
        raise SystemExit("smoke: SHA256SUMS.txt missing next to %s" % zip_path.name)
    want = None
    for line in sums.read_text(encoding="ascii").splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] == zip_path.name:
            want = parts[0].lower()
    if not want:
        raise SystemExit("smoke: SHA256SUMS.txt has no entry for %s" % zip_path.name)
    got = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    if got != want:
        raise SystemExit("smoke: hash mismatch for %s (got %s, want %s)"
                         % (zip_path.name, got, want))
    print("smoke: SHA256SUMS.txt matches (%s)" % got)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    zip_path = Path(argv[0]) if argv else _default_zip()
    if not zip_path.is_file():
        print("smoke: release zip not found:", zip_path)
        return 2
    _check_sums(zip_path)
    tmp = Path(tempfile.mkdtemp(prefix="fta-release-smoke-"))
    try:
        with zipfile.ZipFile(zip_path) as z:
            names = z.namelist()
            bad = [n for n in names
                   if n.lower().endswith((".exe", ".dll", ".pyd", ".so"))]
            if bad:
                print("smoke: binary files in zip:", bad)
                return 1
            z.extractall(tmp)
        app_dir = tmp / "FTA"
        if not (app_dir / "fta" / "__init__.py").is_file():
            print("smoke: zip has no FTA/fta package")
            return 1
        env = {**os.environ, "FTA_HOME": str(tmp / "home"),
               "PYTHONPATH": str(app_dir)}
        # make sure the import resolves to the extracted copy, not a checkout
        import_code = ("import pathlib, sys, fta; "
                       "got = pathlib.Path(fta.__file__).resolve(); "
                       "want = pathlib.Path(sys.argv[1]).resolve(); "
                       "assert got.is_relative_to(want), (got, want); "
                       "print(got)")
        p = subprocess.run([sys.executable, "-X", "utf8", "-c", import_code,
                            str(app_dir)], capture_output=True, text=True,
                           env=env, cwd=str(app_dir), timeout=60)
        if p.returncode != 0:
            print("smoke: fta import does not resolve inside extracted app:")
            print(((p.stdout or "") + (p.stderr or ""))[:600])
            return 1
        p = subprocess.run([sys.executable, "-X", "utf8", "-m", "fta.cli", "--version"],
                           capture_output=True, text=True, env=env, cwd=str(app_dir),
                           timeout=60)
        out = (p.stdout or p.stderr).strip()
        if p.returncode != 0 or not out.startswith("FTA "):
            print("smoke: CLI --version failed (rc=%s):" % p.returncode)
            print(((p.stdout or "") + (p.stderr or ""))[:600])
            return 1
        print("smoke: cli", out)
        p = subprocess.run([sys.executable, "-X", "utf8", "-c", GUI_SMOKE_CODE],
                           capture_output=True, text=True, env=env, cwd=str(app_dir),
                           timeout=120)
        if p.returncode != 0:
            print("smoke: GUI smoke failed:")
            print((p.stdout or "") + (p.stderr or ""))
            return 1
        print("smoke:", (p.stdout or "").strip())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("release smoke OK:", zip_path.name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
