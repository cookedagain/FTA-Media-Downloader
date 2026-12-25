"""GUI color themes: dark (default), light, or system (Windows app mode).

The palette is applied through ttk styles (app._style) plus a recursive
restyle of plain tk widgets (Text, Canvas, Frame, Toplevel) so switching
theme takes effect immediately, including dialogs that are already open.
"""
from __future__ import annotations

import os
import tkinter as tk

PALETTES = {
    "dark": {
        "bg": "#12151b", "panel": "#1a1f29", "panel2": "#222936",
        "fg": "#e7ecf3", "muted": "#8a96a8", "accent": "#4f9dff",
        "accent_active": "#6db1ff", "on_accent": "#08111f",
        "good": "#43c47a", "bad": "#f06a6a", "warn": "#e7b44c",
        "border": "#2c3442", "active_bg": "#2f3a4d",
        "select": "#2b3b55", "row_alt": "#161b24",
    },
    "light": {
        "bg": "#f3f5f9", "panel": "#ffffff", "panel2": "#e8edf5",
        "fg": "#1b2330", "muted": "#5b6678", "accent": "#1660c9",
        "accent_active": "#1359bd", "on_accent": "#ffffff",
        "good": "#1a7f37", "bad": "#cf222e", "warn": "#9a6700",
        "border": "#c9d2df", "active_bg": "#d7e2f2",
        "select": "#cfe0ff", "row_alt": "#eef2f8",
    },
}

NAMES = ("dark", "light", "system")
LABELS = {"dark": "Dark", "light": "Light", "system": "System"}
_CURRENT = dict(PALETTES["dark"])


def _system_is_light() -> bool:
    """Windows' AppsUseLightTheme (dark when unavailable)."""
    if os.name == "nt":
        try:
            import winreg
            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")
            try:
                val, _kind = winreg.QueryValueEx(key, "AppsUseLightTheme")
                return bool(int(val))
            finally:
                winreg.CloseKey(key)
        except Exception:
            pass
    return False


def resolve(name: str) -> str:
    """Setting value -> concrete theme name ('dark' or 'light')."""
    n = str(name or "dark").strip().lower()
    if n == "system":
        return "light" if _system_is_light() else "dark"
    return n if n in ("dark", "light") else "dark"


def palette(name: str) -> dict:
    return dict(PALETTES[resolve(name)])


def set_theme(name: str) -> dict:
    """Make |name| the current palette and return a copy."""
    global _CURRENT
    _CURRENT = palette(name)
    return dict(_CURRENT)


def current() -> dict:
    return dict(_CURRENT)


def color(key: str) -> str:
    return _CURRENT.get(key) or PALETTES["dark"].get(key, "#000000")


def col(key: str) -> str:
    return color(key)


def text_kw() -> dict:
    """Keyword args for a tk.Text matching the current theme."""
    return {"bg": color("panel"), "fg": color("fg"),
            "insertbackground": color("fg"),
            "selectbackground": color("select"),
            "selectforeground": color("fg")}


def apply_scale(root, scale=1.0):
    """Scale all point-sized Tk fonts by |scale| (1.0 = 100%)."""
    try:
        scale = max(0.75, min(2.0, float(scale or 1.0)))
    except (TypeError, ValueError):
        scale = 1.0
    try:
        base = getattr(root, "_fta_base_scaling", None)
        if base is None:
            base = float(root.tk.call("tk", "scaling"))
            root._fta_base_scaling = base
        root.tk.call("tk", "scaling", base * scale)
        root._fta_ui_scale = scale
        return scale
    except Exception:
        return 1.0


def restyle(widget, pal: dict | None = None):
    """Recursively repaint plain tk widgets (ttk widgets follow the styles)."""
    pal = pal or _CURRENT
    try:
        if isinstance(widget, (tk.Tk, tk.Toplevel)):
            widget.configure(bg=pal["bg"])
        elif isinstance(widget, tk.Text):
            widget.configure(bg=pal["panel"], fg=pal["fg"],
                             insertbackground=pal["fg"],
                             selectbackground=pal["select"],
                             selectforeground=pal["fg"])
        elif isinstance(widget, tk.Canvas):
            widget.configure(bg=pal["bg"])
        elif isinstance(widget, tk.Frame):
            widget.configure(bg=pal["bg"])
        elif isinstance(widget, tk.Label):
            widget.configure(bg=pal["bg"], fg=pal["fg"])
    except tk.TclError:
        pass
    except Exception:
        pass
    try:
        children = list(widget.winfo_children())
    except Exception:
        children = []
    for c in children:
        restyle(c, pal)
