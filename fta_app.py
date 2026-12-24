"""FTA launcher entry point."""
from __future__ import annotations

import os
import sys
import time
import traceback
from pathlib import Path


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _log_startup_error(details: str) -> str:
    try:
        env = os.environ.get("FTA_HOME")
        base = Path(env) if env else _base_dir()
        logs = base / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        path = logs / "startup-error.log"
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("=== %s ===\n%s\n" % (
                time.strftime("%Y-%m-%d %H:%M:%S"), details))
        return str(path)
    except Exception:
        return ""


def _show_startup_error(message: str) -> None:
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("FTA couldn't start", message, parent=root)
        try:
            root.destroy()
        except Exception:
            pass
        return
    except Exception:
        pass
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, message, "FTA couldn't start", 0x10)
    except Exception:
        pass


def run() -> int:
    try:
        from fta.gui.app import main
        main()
        return 0
    except SystemExit:
        raise
    except Exception as ex:
        details = traceback.format_exc()
        log = _log_startup_error(details)
        message = (
            "FTA couldn't start.\n\n%s: %s\n\nDetails were saved to:\n%s\n\n"
            "Try extracting the release zip to a normal folder on this PC and "
            "running FTA.bat again."
            % (type(ex).__name__, str(ex)[:300],
               log or "(log could not be written)"))
        _show_startup_error(message)
        return 1


if __name__ == "__main__":
    sys.exit(run())
