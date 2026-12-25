"""Build a standalone windowed dist/FTA.exe with PyInstaller.

Called by build-fta-exe.bat. Uses a private build/exe-venv so the PC's Python
installation is not changed; all arguments are passed as a list (paths with
spaces work). Exits non-zero with a plain message on failure.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENV = ROOT / "build" / "exe-venv"


def _python() -> Path:
    exe = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if exe.is_file():
        return exe
    print("[1/3] Preparing build environment ...", flush=True)
    VENV.parent.mkdir(parents=True, exist_ok=True)
    rc = subprocess.call([sys.executable, "-m", "venv", str(VENV)])
    if rc != 0 or not exe.is_file():
        print("Couldn't create the build environment.", flush=True)
        raise SystemExit(1)
    return exe


def main() -> int:
    os.chdir(ROOT)
    py = _python()
    print("[2/3] Installing build tools ...", flush=True)
    rc = subprocess.call([str(py), "-m", "pip", "install",
                          "--disable-pip-version-check", "--quiet",
                          "-r", str(ROOT / "requirements.txt"), "pyinstaller"])
    if rc != 0:
        print("Couldn't install PyInstaller or the runtime libraries.", flush=True)
        return 1
    print("[3/3] Building FTA.exe with Tkinter ...", flush=True)
    data_dir = ROOT / "fta" / "data"
    requirements = ROOT / "requirements.txt"
    cmd = [
        str(py), "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onefile", "--windowed", "--name", "FTA",
        "--distpath", str(ROOT / "dist"),
        "--workpath", str(ROOT / "build" / "pyinstaller"),
        "--specpath", str(ROOT / "build"),
        "--paths", str(ROOT),
        "--add-data", str(data_dir) + ";fta/data",
        "--add-data", str(requirements) + ";.",
        "--hidden-import", "tkinter", "--hidden-import", "_tkinter",
        "--hidden-import", "socks", "--hidden-import", "sockshandler",
        "--hidden-import", "fta.gui.simple", "--hidden-import", "fta.gui.dnd",
        "--collect-all", "requests", "--collect-all", "certifi",
        "--collect-all", "pywidevine",
        str(ROOT / "fta_app.py"),
    ]
    rc = subprocess.call(cmd)
    if rc != 0 or not (ROOT / "dist" / "FTA.exe").is_file():
        print("FTA.exe build failed.", flush=True)
        return 1
    print("Built %s (%d bytes)" % (ROOT / "dist" / "FTA.exe",
                                  (ROOT / "dist" / "FTA.exe").stat().st_size),
          flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
