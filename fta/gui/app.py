"""FTA desktop UI.

One window:
  - omnibox (paste any link; service + region are detected automatically)
  - queue list with live status/progress
  - library (history) tab
  - services tab: the whole registry, grouped by region, with access/status
"""
from __future__ import annotations

import json
import os
import queue as qmod
import re
import subprocess
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from .. import VERSION, config, pipeline, registry, sizes as sizes_mod
from ..queue import DownloadQueue
from . import dnd, simple, theme

PRESET_ACTIONS = config.PRESET_ACTIONS
WHEN_DONE_SECONDS = 60

# 64x64 app icon (blue border, 'FTA' on dark) - embedded so no extra ship file
_ICON_B64 = ("iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAIAAAAlC+aJAAAAhklEQVR42u3auwmAMBQF0MwgWDmUEzqfjZ0DaKsW8hIkGjlwu3x4p7lFSBqnremknwC6fmguAAAAAAAAAAAAAAAAZ8C8rPEcrys+eEl8JwAAQABQXBFPTXyzCgAAkN9CFQDxAQAAANQoAAAAAADA1wCeFgEAAAAAAAAAAAAAACoD/F5/DbADOKB8ePKjqO8AAAAASUVORK5CYII=")

# colors are the active palette (updated live by apply_theme)
BG = "#12151b"
PANEL = "#1a1f29"
PANEL2 = "#222936"
FG = "#e7ecf3"
MUTED = "#8a96a8"
ACCENT = "#4f9dff"
GOOD = "#43c47a"
BAD = "#f06a6a"
WARN = "#e7b44c"

# tag name -> palette key (tags are named after the status/access)
STATUS_COLOR = {
    "queued": "muted", "resolving": "warn", "downloading": "accent",
    "done": "good", "error": "bad", "canceled": "muted",
}
ACCESS_COLOR = {
    "open": "good", "preview": "warn", "signin": "accent", "geo": "warn",
    "restricted": "bad",
}
ACCESS_LABEL = {
    "open": "Open", "preview": "Previews", "signin": "Sign-in",
    "geo": "Region", "restricted": "Unavailable",
}


class FtaApp:
    def __init__(self, root: tk.Tk, smoke=False):
        self.root = root
        try:
            root._fta_app = self
        except Exception:
            pass
        self.smoke = smoke
        self._lock_held = False
        self._preset_current = ""
        self._size_started = False
        if not smoke:
            from .. import lock as lock_mod
            try:
                held = lock_mod.acquire(
                    config.install_dir(),
                    log=lambda msg: config.log("app").warn(msg))
            except Exception:
                held = True
            if not held:
                raise RuntimeError("FTA is already running from this folder.")
            self._lock_held = True
        self.events = qmod.Queue()
        self._ui_q = qmod.Queue()
        self._lib_rows = {}
        self._search_after = None
        self._checking = False
        self._svc_stop = None
        self._sound_last = 0.0
        self.simple_mode = bool(config.settings().get("simple_mode", True))
        self._last_url = ""
        self._recent_rows = {}
        self._last_error_item = None
        self._tray = None
        self._tray_hint_shown = False
        self._quitting = False
        self._update_available = ""
        self._apply_palette(theme.set_theme(config.settings().get("theme") or "dark"))
        self.root.title("FTA - Media Downloader %s" % VERSION)
        root.geometry(config.settings().get("window_geometry") or self._default_geometry())
        root.minsize(820, 520)
        theme.apply_scale(root, config.settings().get("ui_scale", 1.0))
        root.configure(bg=BG)
        try:
            self._icon = tk.PhotoImage(data=_ICON_B64)
            root.iconphoto(True, self._icon)
        except Exception:
            pass
        self._style()
        self.q = DownloadQueue(log=config.log("queue"),
                               episode_picker=self._pick_episodes)
        self.q.add_listener(lambda kind, item: self.events.put((kind, item)))
        self._items = {}
        self._clip_last = ""
        self._build()
        self._build_menu()
        self._bind_shortcuts()
        self._apply_mode()
        self._install_layout()
        self._refresh_title()
        root.protocol("WM_DELETE_WINDOW", self._close)
        root.after(120, self._drain)
        self._tick = 0
        self._last_watch_check = 0
        self._last_relay_check = 0
        self._last_update_check = 0
        self._scheduled_day = None
        root.after(60000, self._on_minute_tick)
        self.log = config.log("app")
        self._apply_tray_mode()
        self._setup_drag_drop()
        if not self.smoke:
            self._startup_maintenance()
            root.after(30000, self._auto_tool_update)
            root.after(350, self._maybe_onboard)
        try:
            self.url_entry.focus_set()
        except Exception:
            pass

    def _ui_call(self, fn):
        """Queue a callable to run on the Tk main thread (safe from workers)."""
        self._ui_q.put(fn)

    def _default_geometry(self):
        """First run: a roomy window centered on the screen (Home + recent list)."""
        try:
            sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
            w = min(1360, max(880, sw - 120))
            h = min(960, max(600, sh - 100))
            return "%dx%d+%d+%d" % (w, h, max(0, (sw - w) // 2), max(0, (sh - h) // 2))
        except Exception:
            return "1360x960"

    def _apply_palette(self, pal):
        global BG, PANEL, PANEL2, FG, MUTED, ACCENT, GOOD, BAD, WARN
        self.pal = pal
        BG, PANEL, PANEL2, FG, MUTED, ACCENT, GOOD, BAD, WARN = (
            pal["bg"], pal["panel"], pal["panel2"], pal["fg"], pal["muted"],
            pal["accent"], pal["good"], pal["bad"], pal["warn"])

    def apply_theme(self, name=None):
        """Switch dark/light/system live (styles + every open widget)."""
        pal = theme.set_theme(name or config.settings().get("theme") or "dark")
        self._apply_palette(pal)
        try:
            self.root.configure(bg=BG)
            self._style()
            theme.restyle(self.root, pal)
            self._style_tags()
            self._refresh_omni_color()
        except Exception:
            pass

    def _refresh_title(self):
        try:
            n = self.q.active_count()
            self.root.title("FTA - Media Downloader %s%s" % (
                VERSION, ("  -  %d active" % n) if n else ""))
        except Exception:
            pass
        tray = getattr(self, "_tray", None)
        if tray is not None:
            try:
                tray.set_tooltip(self._tray_tip())
            except Exception:
                pass

    # ---------- omnibox placeholder ----------
    _OMNI_HINT = "Paste a video link or playlist, or type a title and press Enter..."

    def _omni_raw(self):
        try:
            return self.url_var.get()
        except Exception:
            return ""

    def _omni(self):
        v = self._omni_raw().strip()
        return "" if v == self._OMNI_HINT else v

    def _refresh_omni_color(self):
        try:
            hint = self._omni_raw() == self._OMNI_HINT
            self.url_entry.configure(foreground=(MUTED if hint else FG))
        except Exception:
            pass

    def _show_omni_hint(self):
        try:
            if not self._omni():
                self.url_var.set(self._OMNI_HINT)
                self._refresh_omni_color()
        except Exception:
            pass

    def _set_omni(self, text):
        try:
            self.url_var.set(text or "")
            self.url_entry.configure(foreground=FG)
            self.url_entry.icursor("end")
        except Exception:
            pass

    def _clear_omni(self):
        self._set_omni("")
        try:
            if self.root.focus_get() is not self.url_entry:
                self._show_omni_hint()
        except Exception:
            pass
        return "break"

    def _on_omni_focus_in(self, _e=None):
        if self._omni_raw() == self._OMNI_HINT:
            self._set_omni("")
        else:
            self._refresh_omni_color()

    def _on_omni_focus_out(self, _e=None):
        try:
            if not self._omni():
                self._show_omni_hint()
        except Exception:
            pass

    def _focus_omnibox(self):
        try:
            self.url_entry.focus_set()
            if self._omni_raw() == self._OMNI_HINT:
                self._set_omni("")
            self.url_entry.select_range(0, "end")
            self.url_entry.icursor("end")
        except Exception:
            pass
        return "break"

    def _focus_filter(self):
        try:
            idx = self.nb.index(self.nb.select())
            if idx == 1:
                self.q_search.focus_set()
                self.q_search.select_range(0, "end")
            elif idx == 2:
                self.lib_search.focus_set()
                self.lib_search.select_range(0, "end")
            elif idx == 3:
                self.svc_search.focus_set()
                self.svc_search.select_range(0, "end")
            else:
                return self._focus_omnibox()
        except Exception:
            pass
        return "break"

    def _show_tab(self, idx):
        try:
            if self.nb.tab(idx, "state") == "hidden":
                return "break"
            self.nb.select(idx)
            if idx == self.nb.index(self._log_frame):
                self._fill_log()
        except Exception:
            pass
        return "break"

    def _global_paste(self, _e=None):
        """Ctrl+V anywhere outside a text box pastes a link into the omnibox."""
        try:
            w = self.root.focus_get()
            if w is not None and w.winfo_class() in ("TEntry", "Entry", "Text"):
                return None
            text = (self.root.clipboard_get() or "").strip()
        except Exception:
            return None
        if text:
            self._set_omni(text.splitlines()[0].strip())
            self.status_lbl.configure(text="pasted from clipboard - Enter to fetch")
        return "break"

    def _bind_shortcuts(self):
        r = self.root
        r.bind("<Control-l>", lambda e: self._focus_omnibox())
        r.bind("<Control-Return>", lambda e: self.on_fetch())
        r.bind("<Escape>", lambda e: self._clear_omni())
        r.bind("<F5>", lambda e: (self._fill_library(), self._fill_services()))
        r.bind("<F1>", lambda e: self.on_shortcuts())
        r.bind("<Control-comma>", lambda e: self.on_settings())
        r.bind("<Control-q>", lambda e: self._quit())
        r.bind("<Control-o>", lambda e: self.on_open_dl())
        r.bind("<Control-f>", lambda e: self._focus_filter())
        r.bind("<Control-1>", lambda e: self._show_tab(0))
        r.bind("<Control-2>", lambda e: self._show_tab(1))
        r.bind("<Control-3>", lambda e: self._show_tab(2))
        r.bind("<Control-4>", lambda e: self._show_tab(3))
        r.bind("<Control-5>", lambda e: self._show_tab(4))
        r.bind("<Control-v>", self._global_paste)

    # ---------- theme ----------
    def _style(self):
        st = ttk.Style(self.root)
        try:
            st.theme_use("clam")
        except tk.TclError:
            pass
        p = self.pal
        border = p.get("border", "#2c3442")
        st.configure(".", background=BG, foreground=FG, fieldbackground=PANEL,
                     bordercolor=border, lightcolor=BG, darkcolor=BG,
                     troughcolor=PANEL, selectbackground=p.get("select", PANEL2),
                     selectforeground=FG)
        st.configure("TFrame", background=BG)
        st.configure("Panel.TFrame", background=PANEL)
        st.configure("TLabel", background=BG, foreground=FG)
        st.configure("Muted.TLabel", background=BG, foreground=MUTED)
        st.configure("Head.TLabel", background=BG, foreground=FG,
                     font=("Segoe UI", 15, "bold"))
        st.configure("Title.TLabel", background=BG, foreground=FG,
                     font=("Segoe UI", 19, "bold"))
        st.configure("Big.TButton", background=PANEL2, foreground=FG,
                     font=("Segoe UI", 10, "bold"), padding=(10, 7))
        st.configure("TLabelframe", background=BG, foreground=FG,
                     bordercolor=border, lightcolor=BG, darkcolor=BG,
                     borderwidth=1, relief="solid")
        st.configure("TLabelframe.Label", background=BG, foreground=ACCENT,
                     font=("Segoe UI", 9, "bold"))
        st.configure("TButton", background=PANEL2, foreground=FG, padding=(10, 5),
                     borderwidth=0, focusthickness=0)
        st.map("TButton", background=[("active", p.get("active_bg", "#2f3a4d")),
                                      ("disabled", PANEL)],
               foreground=[("disabled", MUTED)])
        st.configure("Accent.TButton", background=ACCENT,
                     foreground=p.get("on_accent", "#08111f"),
                     font=("Segoe UI", 10, "bold"), padding=(14, 5))
        st.map("Accent.TButton",
               background=[("active", p.get("accent_active", "#6db1ff"))])
        st.configure("TEntry", fieldbackground=PANEL, foreground=FG,
                     insertcolor=FG, padding=7, borderwidth=0)
        st.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(0, 0, 0, 0))
        st.configure("TNotebook.Tab", background=PANEL, foreground=MUTED,
                     padding=(14, 6), borderwidth=0)
        st.map("TNotebook.Tab", background=[("selected", PANEL2)],
               foreground=[("selected", FG)])
        st.configure("Treeview", background=PANEL, fieldbackground=PANEL, foreground=FG,
                     rowheight=26, borderwidth=0)
        st.configure("Treeview.Heading", background=PANEL2, foreground=MUTED,
                     borderwidth=0, font=("Segoe UI", 9, "bold"))
        st.map("Treeview", background=[("selected", p.get("select", "#2b3b55"))])
        st.configure("TCombobox", fieldbackground=PANEL, background=PANEL2,
                     foreground=FG, arrowcolor=FG)
        st.map("TCombobox", fieldbackground=[("readonly", PANEL)],
               foreground=[("readonly", FG)])
        st.configure("TProgressbar", background=ACCENT, troughcolor=PANEL, borderwidth=0)
        st.configure("TCheckbutton", background=BG, foreground=FG)
        st.map("TCheckbutton", background=[("active", BG)],
               foreground=[("disabled", MUTED)])
        st.configure("Key.TLabel", background=PANEL2, foreground=ACCENT,
                     font=("Consolas", 9, "bold"), padding=(6, 2))

    def _style_tags(self):
        p = self.pal
        for tag, key in (("done", "good"), ("error", "bad"),
                         ("canceled", "muted"), ("active", "accent")):
            self.tree.tag_configure(tag, foreground=p[key])
        self.tree.tag_configure("odd", background=p["row_alt"])
        for a, key in ACCESS_COLOR.items():
            self.svc_tree.tag_configure(a, foreground=p[key])
        self.svc_tree.tag_configure("odd", background=p["row_alt"])
        self.lib.tag_configure("odd", background=p["row_alt"])

    # ---------- layout ----------
    def _build(self):
        top = ttk.Frame(self.root, padding=(18, 14, 18, 8))
        top.pack(fill="x")
        ttk.Label(top, text="FTA", style="Head.TLabel").pack(side="left")
        ttk.Label(top, text="  Media Downloader", style="Muted.TLabel").pack(side="left")
        self.status_lbl = ttk.Label(top, text="ready (F1: shortcuts)", style="Muted.TLabel")
        self.status_lbl.pack(side="right")
        self.mode_btn = ttk.Button(top, text="Advanced mode", command=self.toggle_mode)
        self.mode_btn.pack(side="right", padx=(0, 12))

        bar = ttk.Frame(self.root, padding=(18, 4, 18, 8))
        bar.pack(fill="x")
        self.url_var = tk.StringVar()
        self.url_entry = ttk.Entry(bar, textvariable=self.url_var, font=("Segoe UI", 11))
        self.url_entry.pack(side="left", fill="x", expand=True, ipady=3)
        self.url_entry.bind("<Return>", lambda e: self.on_fetch())
        self.url_entry.bind("<FocusIn>", self._on_omni_focus_in)
        self.url_entry.bind("<FocusOut>", self._on_omni_focus_out)
        self._show_omni_hint()
        self.fetch_btn = ttk.Button(bar, text="Download", style="Accent.TButton",
                                    command=self.on_fetch)
        self.fetch_btn.pack(side="left", padx=(8, 0))
        # Advanced-only quick controls; simple mode keeps the top bar minimal.
        self.adv_bar = ttk.Frame(bar)
        self.adv_bar.pack(side="left", padx=(6, 0))
        ttk.Button(self.adv_bar, text="Paste", command=self.on_paste).pack(side="left")
        self.audio_var = tk.BooleanVar(value=bool(config.settings().get("audio_only", False)))
        self.audio_chk = ttk.Checkbutton(self.adv_bar, text=self._audio_label(),
                                         variable=self.audio_var,
                                         command=self._toggle_audio)
        self.audio_chk.pack(side="left", padx=(8, 0))
        self.clip_var = tk.BooleanVar(value=bool(config.settings().get("watch_clipboard", True)))
        self.clip_chk = ttk.Checkbutton(self.adv_bar, text="Watch clipboard",
                                        variable=self.clip_var,
                                        command=self._toggle_clip)
        self.clip_chk.pack(side="left", padx=(6, 0))
        ttk.Label(self.adv_bar, text="Preset", style="Muted.TLabel").pack(
            side="left", padx=(10, 0))
        self._preset_sel = tk.StringVar(value="")
        self.cb_presets = ttk.Combobox(self.adv_bar, textvariable=self._preset_sel,
                                       state="readonly", width=20,
                                       values=self._preset_values())
        self.cb_presets.pack(side="left", padx=(4, 0))
        self.cb_presets.bind("<<ComboboxSelected>>",
                             lambda e: self._presets_picked())
        self.dest_lbl = ttk.Label(self.root, text="", style="Muted.TLabel", padding=(20, 0))
        self.dest_lbl.pack(fill="x")
        self._refresh_dest()

        nb = ttk.Notebook(self.root)
        nb.pack(fill="both", expand=True, padx=18, pady=(6, 12))
        self.nb = nb

        # home tab (simple default)
        hf = ttk.Frame(nb, padding=10)
        self.home_frame = hf
        nb.add(hf, text="Home")
        self._build_home(hf)

        # queue tab
        qf = ttk.Frame(nb, padding=6)
        self.queue_frame = qf
        nb.add(qf, text="Queue")
        qfilt = ttk.Frame(qf)
        qfilt.pack(fill="x", pady=(0, 4))
        ttk.Label(qfilt, text="Filter").pack(side="left")
        self.q_filter_var = tk.StringVar()
        self.q_search = ttk.Entry(qfilt, textvariable=self.q_filter_var, width=30)
        self.q_search.pack(side="left", padx=(6, 0))
        self.q_search.bind("<Escape>", self._clear_q_filter)
        self.q_filter_var.trace_add("write", lambda *a: self._apply_queue_filter())
        self._q_all_order = []
        self.err_frame = ttk.Frame(qf, padding=(0, 2, 0, 4))
        self.err_lbl = ttk.Label(self.err_frame, text="", wraplength=700, justify="left")
        self.err_lbl.pack(side="left", fill="x", expand=True)
        self.err_leaving = ttk.Frame(self.err_frame)
        self.err_leaving.pack(side="right")
        self.err_import_btn = ttk.Button(self.err_leaving,
                                         text="Import cookies & retry",
                                         command=self._error_import_retry)
        self.err_signin_btn = ttk.Button(self.err_leaving, text="Sign in",
                                         command=self._error_signin)
        self.err_retry_btn = ttk.Button(self.err_leaving, text="Retry",
                                        command=self._error_retry)
        self.err_details_btn = ttk.Button(self.err_leaving, text="Details",
                                          command=self._error_details)
        self.err_dismiss_btn = ttk.Button(self.err_leaving, text="Dismiss",
                                          command=self._hide_error)
        qwrap = ttk.Frame(qf)
        self._qwrap = qwrap
        qwrap.pack(fill="both", expand=True)
        cols = ("title", "service", "size", "status", "progress", "error")
        self.tree = ttk.Treeview(qwrap, columns=cols, show="headings",
                                 selectmode="extended")
        for c, w, t in (("title", 360, "Title"), ("service", 130, "Service"),
                        ("size", 80, "Size"),
                        ("status", 110, "Status"), ("progress", 80, "Progress"),
                        ("error", 300, "Message")):
            self.tree.heading(c, text=t, anchor="w")
            self.tree.column(c, width=w, anchor="w", stretch=(c in ("title", "error")))
        self.tree.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(qwrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", self.on_open_item)
        self.tree.bind("<Return>", self.on_open_item)
        self.tree.bind("<Delete>", lambda e: self.on_remove_sel())
        self._qmenu = tk.Menu(self.root, tearoff=0)
        self._qmenu.add_command(label="Open file", command=self.on_open_item)
        self._qmenu.add_command(label="Open folder", command=self._queue_open_folder)
        self._qmenu.add_command(label="Copy source link", command=self._queue_copy_url)
        self._qmenu.add_separator()
        self._qmenu.add_command(label="Retry", command=self.on_retry_sel)
        self._qmenu.add_command(label="Cancel", command=self.on_cancel_sel)
        self._qmenu.add_command(label="Remove", command=self.on_remove_sel)
        self.tree.bind("<Button-3>", self._queue_popup)

        qbtns = ttk.Frame(qf, padding=(0, 6, 0, 0))
        qbtns.pack(fill="x")
        self.btn_pause = ttk.Button(qbtns, text="Pause queue", command=self.on_toggle_pause)
        self.btn_pause.pack(side="left", padx=(0, 6))
        self.b_later = ttk.Button(qbtns, text="Start later", command=self._later_button)
        self.b_later.pack(side="left", padx=(0, 6))
        self.btn_clear = ttk.Button(qbtns, text="Clear finished", command=self.on_clear)
        self.btn_clear.pack(side="left")
        ttk.Button(qbtns, text="Cancel selected", command=self.on_cancel_sel).pack(side="left", padx=(6, 0))
        ttk.Button(qbtns, text="Retry selected", command=self.on_retry_sel).pack(side="left", padx=(6, 0))
        ttk.Button(qbtns, text="Retry failed", command=self.on_retry_failed).pack(side="left", padx=(6, 0))
        ttk.Button(qbtns, text="Remove selected", command=self.on_remove_sel).pack(side="left", padx=(6, 0))
        ttk.Button(qbtns, text="Open downloads", command=self.on_open_dl).pack(side="left", padx=6)
        ttk.Button(qbtns, text="Choose folder...", command=self.on_pick_dir).pack(side="left")
        self.count_lbl = ttk.Label(qbtns, text="", style="Muted.TLabel")
        self.count_lbl.pack(side="right")

        # library tab
        lf = ttk.Frame(nb, padding=6)
        self.library_frame = lf
        nb.add(lf, text="Library")
        libfilt = ttk.Frame(lf)
        libfilt.pack(fill="x", pady=(0, 4))
        ttk.Label(libfilt, text="Filter").pack(side="left")
        self.lib_filter_var = tk.StringVar()
        self.lib_search = ttk.Entry(libfilt, textvariable=self.lib_filter_var, width=30)
        self.lib_search.pack(side="left", padx=(6, 0))
        self.lib_search.bind("<Escape>", self._clear_lib_filter)
        self.lib_filter_var.trace_add("write", lambda *a: self._fill_library())
        self.lib_lbl = ttk.Label(libfilt, text="", style="Muted.TLabel")
        self.lib_lbl.pack(side="right")
        libwrap = ttk.Frame(lf)
        libwrap.pack(fill="both", expand=True)
        lcols = ("at", "service", "title", "files")
        self._lib_col_titles = {"at": "When", "service": "Service",
                                "title": "Title", "files": "File"}
        self._lib_sort = ("at", True)  # newest first by default
        self.lib = ttk.Treeview(libwrap, columns=lcols, show="headings")
        for c, w, t in (("at", 150, "When"), ("service", 130, "Service"),
                        ("title", 360, "Title"), ("files", 420, "File")):
            self.lib.heading(c, text=t, anchor="w",
                             command=lambda cc=c: self._sort_library(cc))
            self.lib.column(c, width=w, anchor="w", stretch=(c in ("title", "files")))
        self.lib.pack(side="left", fill="both", expand=True)
        lsb = ttk.Scrollbar(libwrap, orient="vertical", command=self.lib.yview)
        self.lib.configure(yscrollcommand=lsb.set)
        lsb.pack(side="right", fill="y")
        self.lib.bind("<Double-1>", self.on_open_lib_item)
        self.lib.bind("<Return>", self.on_open_lib_item)
        self.lib.bind("<Control-c>", lambda e: (self._lib_copy_url(), "break")[1])
        self._lmenu = tk.Menu(self.root, tearoff=0)
        self._lmenu.add_command(label="Play in default player", command=self._lib_play)
        self._lmenu.add_command(label="Show in folder", command=self.on_open_lib_item)
        self._lmenu.add_command(label="Open folder", command=self._lib_open_folder)
        self._lmenu.add_command(label="Create torrent in client...", command=self._lib_create_torrent)
        self._lmenu.add_command(label="Copy source link", command=self._lib_copy_url)
        self._lmenu.add_separator()
        self._lmenu.add_command(label="Export history list...", command=self.on_lib_export)
        self._lmenu.add_command(label="Export playlist (.m3u8)...",
                                command=self.on_lib_export_playlist)
        self.lib.bind("<Button-3>", self._lib_popup)
        lbtns = ttk.Frame(lf)
        lbtns.pack(fill="x", pady=(6, 0))
        ttk.Button(lbtns, text="Verify library",
                   command=self.on_lib_verify).pack(side="left")
        ttk.Button(lbtns, text="Repair missing/corrupt",
                   command=self.on_lib_repair).pack(side="left", padx=(6, 0))
        ttk.Button(lbtns, text="Organize into folders",
                   command=self.on_lib_organize).pack(side="left", padx=(6, 0))
        ttk.Button(lbtns, text="Find/remove duplicates",
                   command=self.on_lib_dupes).pack(side="left", padx=(6, 0))
        ttk.Button(lbtns, text="Export list...",
                   command=self.on_lib_export).pack(side="left", padx=(6, 0))
        ttk.Button(lbtns, text="Export playlist...",
                   command=self.on_lib_export_playlist).pack(side="left", padx=(6, 0))

        # services tab
        sf = ttk.Frame(nb, padding=6)
        self.services_frame = sf
        nb.add(sf, text="Services")
        filt = ttk.Frame(sf)
        filt.pack(fill="x", pady=(0, 6))
        self.region_var = tk.StringVar(value="All regions")
        self.region_box = ttk.Combobox(filt, textvariable=self.region_var, state="readonly",
                                       width=16)
        regions = ["All regions"] + sorted(registry.regions_present())
        self.region_box["values"] = regions
        self.region_box.pack(side="left")
        self.region_box.bind("<<ComboboxSelected>>", lambda e: self._fill_services())
        self.origin_var = tk.StringVar(value="All sources")
        self.origin_box = ttk.Combobox(filt, textvariable=self.origin_var, state="readonly",
                                       width=16)
        self.origin_box["values"] = ["All sources", "Curated", "yt-dlp catalogue"]
        self.origin_box.pack(side="left", padx=(6, 0))
        self.origin_box.bind("<<ComboboxSelected>>", lambda e: self._fill_services())
        self.search_var = tk.StringVar()
        self.svc_search = ttk.Entry(filt, textvariable=self.search_var, width=30)
        ttk.Label(filt, text="Search", style="Muted.TLabel").pack(side="left")
        self.svc_search.pack(side="left", padx=6)
        self.svc_search.bind("<KeyRelease>", lambda e: self._schedule_services())
        self.svc_search.bind("<Escape>", self._clear_svc_search)
        self.svc_lbl = ttk.Label(filt, text="", style="Muted.TLabel")
        self.svc_lbl.pack(side="right")
        self.check_btn = ttk.Button(filt, text="Check listed (live sweep)",
                                    command=self.on_check_services)
        self.check_btn.pack(side="right", padx=(0, 10))
        scols = ("name", "regions", "category", "access", "status", "resolver")
        self.svc_tree = ttk.Treeview(sf, columns=scols, show="headings")
        for c, w, t in (("name", 220, "Service"), ("regions", 90, "Region"),
                        ("category", 80, "Kind"), ("access", 100, "Access"),
                        ("status", 90, "Status"),
                        ("resolver", 150, "Path")):
            self.svc_tree.heading(c, text=t, anchor="w")
            self.svc_tree.column(c, width=w, anchor="w", stretch=(c == "name"))
        self.svc_tree.pack(side="left", fill="both", expand=True)
        ssb = ttk.Scrollbar(sf, orient="vertical", command=self.svc_tree.yview)
        self.svc_tree.configure(yscrollcommand=ssb.set)
        ssb.pack(side="right", fill="y")
        # one click to reach the service's own site (sign in once,
        # then pull the session in Tools > Cookies)
        self.svc_tree.bind("<Double-1>", lambda e: self._open_service_site())
        self.svc_tree.bind("<Return>", self._svc_open_key)
        self.svc_tree.bind("<Control-c>",
                           lambda e: (self._copy_service_site(), "break")[1])
        svc_menu = tk.Menu(self.root, tearoff=0)
        svc_menu.add_command(label="Open site in browser",
                             command=self._open_service_site)
        svc_menu.add_command(label="Copy site link",
                             command=self._copy_service_site)
        svc_menu.add_command(label="Copy service ID",
                             command=self._copy_service_id)
        self.svc_tree.bind("<Button-3>", lambda e: self._svc_popup(e, svc_menu))

        # log tab
        logf = ttk.Frame(nb, padding=6)
        nb.add(logf, text="Log")
        self._log_frame = logf
        self.log_text = tk.Text(logf, bg=PANEL, fg=FG, insertbackground=FG, relief="flat",
                                wrap="none", font=("Consolas", 9), state="disabled",
                                padx=6, pady=4)
        self.log_text.pack(side="left", fill="both", expand=True)
        lsb2 = ttk.Scrollbar(logf, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=lsb2.set)
        lsb2.pack(side="right", fill="y")
        self._log_ticks = 0
        self._style_tags()
        self._fill_services()
        self._fill_tiles()
        self._fill_library()
        self._fill_log()
        self._update_detected("")
        self.url_var.trace_add("write", lambda *_: self._update_detected(self._omni_raw()))

    def _build_home(self, hf):
        hero = ttk.Frame(hf)
        hero.pack(fill="x", pady=(0, 4))
        ttk.Label(hero, text="Download anything in a few clicks",
                  style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            hero,
            text="Paste a link in the box at the top and press Download. FTA detects "
                 "the service and picks the best stream automatically.",
            style="Muted.TLabel", wraplength=1200).pack(anchor="w", pady=(2, 0))

        act = ttk.Frame(hf)
        act.pack(fill="x", pady=(10, 6))
        ttk.Button(act, text="Paste link and Download", style="Accent.TButton",
                   command=self.on_paste_and_download).pack(side="left")
        ttk.Button(act, text="Find a show or movie...", command=self.on_discover).pack(
            side="left", padx=(8, 0))
        ttk.Button(act, text="Open downloads folder", command=self.on_open_dl).pack(
            side="left", padx=(8, 0))
        ttk.Label(act, text="or drag a link/file onto this window",
                  style="Muted.TLabel").pack(side="left", padx=(10, 0))

        self.detect_frame = ttk.Frame(hf)
        self.detect_frame.pack(fill="x", pady=(2, 8))
        self.detect_lbl = ttk.Label(self.detect_frame, text="", style="Muted.TLabel",
                                    wraplength=900)
        self.detect_lbl.pack(anchor="w", fill="x")
        self.detect_btns = ttk.Frame(self.detect_frame)
        self.follow_btn = ttk.Button(self.detect_btns, text="Follow this show",
                                     command=self.on_follow)
        self.follow_btn.pack(side="left")
        self.sub_btn = ttk.Button(self.detect_btns, text="Subscribe",
                                  command=self.on_subscribe)
        self.sub_btn.pack(side="left", padx=(6, 0))
        self.sched_btn = ttk.Button(self.detect_btns, text="Schedule live",
                                    command=self.on_schedule)
        self.sched_btn.pack(side="left", padx=(6, 0))

        pop = ttk.LabelFrame(hf, text="Popular services", padding=(10, 6, 10, 10))
        pop.pack(fill="x", pady=(0, 8))
        self.tiles_frame = ttk.Frame(pop)
        self.tiles_frame.pack(fill="x")
        for c in range(6):
            self.tiles_frame.columnconfigure(c, weight=1)

        rec = ttk.LabelFrame(hf, text="Recent downloads", padding=(10, 6, 10, 10))
        rec.pack(fill="both", expand=True, pady=(0, 4))
        rwrap = ttk.Frame(rec)
        rwrap.pack(fill="both", expand=True)
        self.recent = ttk.Treeview(rwrap, columns=("title", "service", "when"),
                                   show="headings", height=4)
        for c, w, t in (("title", 430, "Title"), ("service", 150, "Service"),
                        ("when", 150, "When")):
            self.recent.heading(c, text=t, anchor="w")
            self.recent.column(c, width=w, anchor="w", stretch=(c == "title"))
        self.recent.pack(side="left", fill="both", expand=True)
        rsb = ttk.Scrollbar(rwrap, orient="vertical", command=self.recent.yview)
        self.recent.configure(yscrollcommand=rsb.set)
        rsb.pack(side="right", fill="y")
        self.recent.bind("<Double-1>", lambda _e: self._recent_play())
        rbtns = ttk.Frame(rec)
        rbtns.pack(fill="x", pady=(6, 0))
        ttk.Button(rbtns, text="Play", command=self._recent_play).pack(side="left")
        ttk.Button(rbtns, text="Show in folder",
                   command=self._recent_reveal).pack(side="left", padx=(6, 0))
        ttk.Button(rbtns, text="View all in Library",
                   command=lambda: self._show_tab(2)).pack(side="left", padx=(6, 0))

    def _fill_tiles(self):
        for child in list(self.tiles_frame.winfo_children()):
            child.destroy()
        self.tile_btns = {}
        for i, svc in enumerate(simple.popular_services()):
            label = "%s\n%s" % (svc.name, simple.service_status(svc))
            btn = ttk.Button(
                self.tiles_frame, text=label, style="Big.TButton",
                command=lambda sid=svc.id: self.open_service_help(sid))
            btn.grid(row=i // 6, column=i % 6, sticky="ew", padx=3, pady=3)
            self.tile_btns[svc.id] = btn

    def _refresh_tiles(self):
        try:
            self._fill_tiles()
        except Exception:
            pass

    def _fill_recent(self):
        if not hasattr(self, "recent"):
            return
        for iid in self.recent.get_children():
            self.recent.delete(iid)
        self._recent_rows = {}
        try:
            recs = [r for r in reversed(pipeline.read_history(8))
                    if isinstance(r, dict) and r.get("ok", True)
                    and isinstance(r.get("files"), list) and r.get("files")]
        except Exception:
            recs = []
        for i, rec in enumerate(recs):
            iid = "h%d" % i
            at = str(rec.get("at") or "")
            if len(at) >= 16:
                at = at[:10] + " " + at[11:16]
            self.recent.insert("", "end", iid=iid, values=(
                rec.get("title") or "(untitled)",
                rec.get("service_name") or rec.get("service") or "", at))
            self._recent_rows[iid] = rec

    def _recent_play(self):
        sel = self.recent.selection()
        rec = self._recent_rows.get(sel[0]) if sel else None
        files = (rec or {}).get("files") or []
        if files and Path(files[0]).is_file():
            try:
                os.startfile(str(files[0]))
            except OSError:
                pass

    def _recent_reveal(self):
        sel = self.recent.selection()
        rec = self._recent_rows.get(sel[0]) if sel else None
        files = (rec or {}).get("files") or []
        if files:
            self._reveal(files[0])

    def open_service_help(self, service_id):
        from . import dialogs
        dialogs.service_help_dialog(self.root, service_id,
                                    on_changed=self._refresh_tiles)

    def _update_detected(self, url):
        url = (url or "").strip()
        active = url if url and self._looks_like_url(url) else self._last_url
        if active and self._looks_like_url(active):
            svc = registry.match(active)
            prefix = "Detected:" if url else "Last link:"
            if svc:
                text = "%s %s link. Follow, subscribe or schedule it here." % (prefix, svc.name)
            else:
                text = "%s ready. Press Download, or follow/subscribe below." % prefix
            self.detect_lbl.configure(text=text)
            if not self.detect_btns.winfo_manager():
                self.detect_btns.pack(anchor="w", pady=(4, 0))
        else:
            self.detect_lbl.configure(
                text="Paste a link above to follow a show, subscribe to a feed or schedule a live recording.")
            if self.detect_btns.winfo_manager():
                self.detect_btns.pack_forget()

    def _current_url(self) -> str:
        raw = self._omni()
        if raw:
            first = raw.splitlines()[0].strip()
            if self._looks_like_url(first):
                return first
        return self._last_url

    def _run_simple_task(self, label, work, ok_fmt):
        from tkinter import messagebox
        self.status_lbl.configure(text=label + "...")

        def worker():
            try:
                res = work()
                err = None
            except Exception as ex:
                res = None
                err = ex

            def done():
                if err is not None:
                    self.status_lbl.configure(text=label + " failed")
                    messagebox.showwarning("FTA", "%s failed:\n%s" % (label, err),
                                           parent=self.root)
                else:
                    msg = ok_fmt(res)
                    self.status_lbl.configure(text=msg)
                    messagebox.showinfo("FTA", msg, parent=self.root)
            self._ui_call(done)
        threading.Thread(target=worker, daemon=True).start()

    def on_follow(self):
        url = self._current_url()
        if not url:
            self.status_lbl.configure(text="paste a show link first")
            return
        svc = registry.match(url)
        sid = svc.id if svc else ""
        from .. import watch
        self._run_simple_task(
            "Following show",
            lambda: watch.add(url, service=sid),
            lambda item: "Following %s - new episodes will be queued automatically."
                         % (item.get("title") or url))

    def on_subscribe(self):
        url = self._current_url()
        if not url:
            self.status_lbl.configure(text="paste a feed or channel link first")
            return
        from .. import subscriptions
        self._run_simple_task(
            "Subscribing",
            lambda: subscriptions.add(url, backlog=False, limit=1),
            lambda item: "Subscribed to %s - new items will be checked automatically."
                         % (item.get("title") or url))

    def on_schedule(self):
        url = self._current_url()
        if not url:
            self.status_lbl.configure(text="paste a live channel link first")
            return
        from . import dialogs
        dialogs.dvr_dialog(self.root, url_provider=lambda: url, queue=self.q)

    def _maybe_onboard(self):
        if getattr(self, "smoke", False):
            return
        try:
            from .. import bootstrap
            cfg = config.settings()
            tools_ok = bootstrap.core_tools_present()
            libs_ok = all(bootstrap.check_libs().values()) if tools_ok else False
            if not cfg.get("onboarded") or not tools_ok or not libs_ok:
                from . import dialogs
                start = 0 if not cfg.get("onboarded") else 1
                dialogs.onboarding_dialog(self.root, start_step=start,
                                          on_done=self._after_onboarding)
            elif cfg.get("start_minimized"):
                try:
                    if getattr(self, "_tray", None) is not None:
                        self.root.withdraw()
                    else:
                        self.root.iconify()
                except Exception:
                    pass
        except Exception:
            pass

    def _after_onboarding(self):
        cfg = config.settings()
        self.simple_mode = bool(cfg.get("simple_mode", True))
        self.apply_theme()
        self._after_settings()

    def _setup_drag_drop(self):
        if getattr(self, "smoke", False):
            return
        try:
            ok = dnd.enable_drag_drop(self.root, self._on_drop)
            self._dnd_enabled = bool(ok)
        except Exception:
            self._dnd_enabled = False

    def _on_drop(self, items):
        urls = []
        for it in items or []:
            text = str(it or "").strip()
            if self._looks_like_url(text):
                urls.append(text)
            elif text.lower().startswith("www."):
                urls.append("https://" + text)
        if urls:
            self._set_omni("\n".join(urls))
            self.status_lbl.configure(text="dropped link - starting download")
            self.on_fetch()
        else:
            self.status_lbl.configure(
                text="dropped item wasn't a link (drag a page link or .url shortcut)")

    def _apply_mode(self):
        simple_on = bool(getattr(self, "simple_mode", True))
        for frame in (getattr(self, "services_frame", None),
                      getattr(self, "_log_frame", None)):
            if frame is None:
                continue
            try:
                self.nb.tab(frame, state="hidden" if simple_on else "normal")
            except Exception:
                pass
        try:
            if simple_on:
                self.adv_bar.pack_forget()
            elif not self.adv_bar.winfo_manager():
                self.adv_bar.pack(side="left", padx=(6, 0))
        except Exception:
            pass
        if simple_on:
            try:
                cur = self.nb.select()
                if cur in (str(self.services_frame), str(self._log_frame)):
                    self.nb.select(self.home_frame)
            except Exception:
                pass
        try:
            self.mode_btn.configure(text="Advanced mode" if simple_on else "Simple mode")
        except Exception:
            pass
        try:
            self._build_menu()
        except Exception:
            pass

    def toggle_mode(self):
        self.simple_mode = not bool(self.simple_mode)
        try:
            config.save_settings({"simple_mode": self.simple_mode})
        except Exception:
            pass
        self._apply_mode()
        self.status_lbl.configure(
            text="Advanced mode" if not self.simple_mode else "Simple mode")

    def _show_error_item(self, item):
        self._last_error_item = item
        info = simple.friendly_error(
            item.error or "", item.service_name or item.service or "",
            item.service or "")
        self._err_info = info
        try:
            self.err_lbl.configure(text="%s  %s" % (
                (item.title or "Download")[:60], info["message"]))
            for w in list(self.err_leaving.pack_slaves()):
                w.pack_forget()
            if info.get("action") == "signin" and item.service:
                self.err_import_btn.configure(
                    text=("Import session & retry" if item.service == "10play"
                          else "Import cookies & retry"))
                self.err_import_btn.pack(side="left", padx=(4, 0))
                self.err_signin_btn.pack(side="left", padx=(4, 0))
            self.err_retry_btn.pack(side="left", padx=(4, 0))
            self.err_details_btn.pack(side="left", padx=(4, 0))
            self.err_dismiss_btn.pack(side="left", padx=(4, 0))
            if not self.err_frame.winfo_ismapped():
                self.err_frame.pack(fill="x", before=self._qwrap)
        except Exception:
            pass

    def _hide_error(self):
        self._last_error_item = None
        try:
            self.err_frame.pack_forget()
        except Exception:
            pass

    def _error_signin(self):
        item = self._last_error_item
        if not item or not item.service:
            return
        self.open_service_help(item.service)

    def _error_import_retry(self):
        """One-click login recovery for this service only: import its cookies
        from the local browser after the click, then retry the failed item
        once automatically. Never runs at startup or without a click."""
        item = self._last_error_item
        if not item or not item.service:
            return False
        service_id = item.service
        url = item.url
        label = item.service_name or service_id
        self._hide_error()
        session_login = service_id == "10play"
        self.status_lbl.configure(
            text=("importing 10 Play session..." if session_login
                  else "importing cookies for %s..." % label))
        from . import dialogs, simple as _simple

        def done(ok, res):
            if not ok:
                res = {"ok": False, "error": str(res)}
            if res.get("ok"):
                self.q.add(url)
                self.status_lbl.configure(
                    text=("imported 10 Play session - retrying once..." if session_login
                          else "imported %d cookie(s) for %s - retrying once..."
                          % (int(res.get("written") or 0), label)))
            else:
                from tkinter import messagebox
                messagebox.showwarning(
                    "FTA",
                    ("Couldn't import the 10 Play session:\n%s\n\nSign in to "
                     "10.com.au in Firefox, then try Import session again."
                     if session_login else
                     "Couldn't import cookies for %s:\n%s\n\nSign in with Firefox "
                     "or paste cookies manually, then press Retry.")
                    % ((res.get("error") or "no 10 Play session found",)
                       if session_login else
                       (label, res.get("error") or "no cookies found")),
                    parent=self.root)
                self.status_lbl.configure(
                    text=("10 Play session import failed" if session_login
                          else "cookie import failed for %s" % label))

        dialogs._run_bg(self.root,
                        lambda: _simple.import_service_cookies(service_id), done)
        return True

    def _error_retry(self):
        item = self._last_error_item
        if not item:
            return
        self._hide_error()
        self.q.add(item.url)
        self.status_lbl.configure(text="retrying...")

    def _error_details(self):
        item = self._last_error_item
        if not item:
            return
        from tkinter import messagebox
        messagebox.showinfo(
            "Download details",
            "Service: %s\nLink: %s\n\n%s" % (
                item.service_name or item.service or "unknown",
                item.url, item.error or "No details recorded."),
            parent=self.root)

    def _on_minute_tick(self):
        """One heartbeat a minute: relay health, watchlist checks, off-peak
        taping. Everything heavy runs on background threads."""
        import threading
        import time as _time
        self._tick += 1
        try:
            cfg = config.settings()
            now = _time.time()
            # relay health pass every 30 min (only when user relays exist)
            if self._tick % 30 == 0 and now - self._last_relay_check > 1500:
                from .. import relay as relay_mod
                if relay_mod.load_relays():
                    self._last_relay_check = now
                    threading.Thread(target=lambda: relay_mod.health_pass(log=self.log),
                                     daemon=True).start()
            # watchlist auto-check when the queue is idle
            raw_watch = cfg.get("watch_interval_minutes")
            try:
                watch_min = int(240 if raw_watch in (None, "") else raw_watch)
            except (TypeError, ValueError):
                watch_min = 240
            interval = max(30, watch_min) * 60
            idle = not any(it.status in ("queued", "resolving", "downloading")
                           for it in self.q.items)
            if idle and now - self._last_watch_check > interval:
                self._last_watch_check = now
                self._run_watch_check("watchlist check")
            # scheduled live recordings (DVR)
            try:
                from .. import dvr
                dres = dvr.tick(queue=self.q, log=self.log)
                if dres.get("started"):
                    n_start = len(dres["started"])
                    self.status_lbl.configure(
                        text="DVR: %d recording(s) started" % n_start)
            except Exception:
                pass
            # optional daily check for a newer FTA release
            if cfg.get("check_updates") and now - getattr(self, "_last_update_check", 0) > 86400:
                self._last_update_check = now

                def check_upd():
                    try:
                        from .. import updater
                        res = updater.check()
                        if res.get("ok") and res.get("update_available"):
                            skipped = str(config.settings().get("skipped_version") or "")
                            if str(res.get("latest") or "") != skipped:
                                self._ui_call(
                                    lambda ver=res["latest"]:
                                    self._note_update_available(ver))
                    except Exception:
                        pass
                threading.Thread(target=check_upd, daemon=True).start()
            # off-peak taping: once a day at the configured hour
            if cfg.get("schedule_enabled"):
                raw_hour = cfg.get("schedule_hour")
                try:
                    hour = int(3 if raw_hour in (None, "") else raw_hour)
                except (TypeError, ValueError):
                    hour = 3
                if not 0 <= hour <= 23:
                    hour = 3
                lt = _time.localtime()
                if lt.tm_hour == hour and self._scheduled_day != lt.tm_mday:
                    self._scheduled_day = lt.tm_mday
                    self._run_watch_check("off-peak taping")
        except Exception:
            pass
        if not getattr(self, "smoke", False):
            self.root.after(60000, self._on_minute_tick)

    def _run_watch_check(self, why: str):
        from .. import watch, subscriptions

        def work():
            try:
                res = watch.check_all(queue=self.q, log=self.log)
            except Exception:
                res = []
            try:
                subres = subscriptions.check_all(queue=self.q, log=self.log)
            except Exception:
                subres = []
            new = sum(r.get("new", 0) for r in res + subres if r.get("ok"))
            total = len(res) + len(subres)
            if total:
                def done():
                    self.status_lbl.configure(
                        text="%s: %d show(s)/feed(s) checked, %d new item(s) queued"
                             % (why, total, new))
                self._ui_call(done)

        threading.Thread(target=work, daemon=True).start()

    def on_check_services(self):
        """Health-sweep the listed services in a background thread.
        Clicking again while a sweep runs stops it (remaining checks skipped)."""
        from .. import health
        if self._checking:
            if self._svc_stop is not None:
                self._svc_stop.set()
                self.status_lbl.configure(text="stopping sweep...")
            return
        reg = self.region_var.get()
        origin = self._origin_filter()
        q = self.search_var.get().strip().lower()
        targets = [s for s in registry.all_services()
                   if self._svc_matches(s, reg, origin, q)]
        self._checking = True
        stop = threading.Event()
        self._svc_stop = stop
        self.check_btn.configure(text="Stop check")
        self.status_lbl.configure(text="checking %d services..." % len(targets))
        last = [0]

        def progress(r, done, total):
            if done - last[0] >= 25 or done >= total:
                last[0] = done
                self._ui_call(lambda d=done, t=total: self.status_lbl.configure(
                    text="checking services... %d/%d" % (d, t)))

        def work():
            res = []
            counts = {}
            err = None
            try:
                res = health.sweep(targets, workers=8, store=True,
                                   stop_event=stop, progress=progress)
                counts = health.summary(res)
            except Exception as ex:
                err = ex

            def done():
                self._checking = False
                self._svc_stop = None
                try:
                    self.check_btn.configure(text="Check listed (live sweep)")
                    self._fill_services()
                    if err is not None:
                        self.status_lbl.configure(text="sweep failed: %s" % str(err)[:100])
                        return
                    txt = "sweep stopped: %d checked" % len(res) if stop.is_set() else "sweep done"
                    if counts:
                        txt += ": " + ", ".join("%s=%d" % kv for kv in sorted(counts.items()))
                    self.status_lbl.configure(text=txt)
                except Exception:
                    pass
            self._ui_call(done)
        threading.Thread(target=work, daemon=True).start()

    def _build_menu(self):
        menubar = tk.Menu(self.root)
        tools = tk.Menu(menubar, tearoff=0)
        simple_on = bool(getattr(self, "simple_mode", True))

        def add_advanced_items(menu):
            menu.add_command(label="Import cookies for a service...", command=self.on_cookies)
            menu.add_command(label="Set up device file...", command=self.on_device)
            menu.add_command(label="Content keys...", command=self.on_keys)
            menu.add_command(label="Region relays / free relays...", command=self.on_relays)
            menu.add_command(label="Watchlists...", command=self.on_watchlists)
            menu.add_command(label="Subscriptions...", command=self.on_subscriptions)
            menu.add_command(label="Scheduled recordings (DVR)...", command=self.on_dvr)
            menu.add_command(label="Library tools...", command=self.on_library_tools)
            menu.add_command(label="Archive search & Wayback...", command=self.on_archive)
            menu.add_separator()
            menu.add_command(label="Back up settings...", command=self.on_backup)
            menu.add_command(label="Restore settings backup...", command=self.on_restore)
            menu.add_command(label="Export redacted log...", command=self.on_export_log)
            menu.add_separator()
            menu.add_command(label="Update helper tools now",
                             command=self.on_update_tools)
            menu.add_command(label="Install optional extras (Streamlink, Lux, "
                                  "ytarchive, aria2c, Deno)...",
                             command=self.on_install_extras)
            menu.add_command(label="Open config folder", command=self.on_open_config)

        def add_presets_menu(menu):
            pm = tk.Menu(menu, tearoff=0)
            self._fill_presets_menu(pm)
            menu.add_cascade(label="Presets", menu=pm)

        if simple_on:
            tools.add_command(label="Settings...", command=self.on_settings)
            tools.add_command(label="Setup wizard...", command=self.on_setup_wizard)
            add_presets_menu(tools)
            tools.add_command(label="Find a show or movie...", command=self.on_discover)
            tools.add_command(label="Choose download folder...", command=self.on_pick_dir)
            tools.add_command(label="Open downloads folder", command=self.on_open_dl)
            tools.add_command(label="Create desktop shortcut...", command=self.on_create_shortcut)
            tools.add_separator()
            adv = tk.Menu(tools, tearoff=0)
            add_advanced_items(adv)
            tools.add_cascade(label="Advanced tools", menu=adv)
            tools.add_separator()
            tools.add_command(label="Exit FTA", accelerator="Ctrl+Q",
                              command=self._quit)
        else:
            tools.add_command(label="Settings...", command=self.on_settings)
            tools.add_command(label="Setup wizard...", command=self.on_setup_wizard)
            add_presets_menu(tools)
            tools.add_separator()
            add_advanced_items(tools)
            tools.add_separator()
            tools.add_command(label="Find a show or movie...", command=self.on_discover)
            tools.add_command(label="Choose download folder...", command=self.on_pick_dir)
            tools.add_command(label="Open downloads folder", command=self.on_open_dl)
            tools.add_command(label="Create desktop shortcut...", command=self.on_create_shortcut)
            tools.add_separator()
            tools.add_command(label="Exit FTA", accelerator="Ctrl+Q",
                              command=self._quit)
        menubar.add_cascade(label="Tools", menu=tools)
        helpm = tk.Menu(menubar, tearoff=0)
        helpm.add_command(label="App checkup", command=self.on_checkup)
        helpm.add_command(label="Check for updates", command=self.on_check_updates)
        helpm.add_command(label="Install a different version...",
                          command=self.on_install_older)
        helpm.add_command(label="Check the installation",
                          command=self.on_install_check)
        helpm.add_separator()
        helpm.add_command(label="Keyboard shortcuts", accelerator="F1",
                          command=self.on_shortcuts)
        helpm.add_command(label="About FTA", command=self.on_about)
        helpm.add_command(label="Open log file", command=self.on_open_log)
        menubar.add_cascade(label="Help", menu=helpm)
        self.root.configure(menu=menubar)

    def on_setup_wizard(self):
        from . import dialogs
        cfg = config.settings()
        dialogs.onboarding_dialog(
            self.root,
            start_step=0 if not cfg.get("onboarded") else 1,
            on_done=self._after_onboarding)

    def on_create_shortcut(self):
        from tkinter import messagebox
        res = simple.create_desktop_shortcut()
        if res.get("ok"):
            messagebox.showinfo("FTA", "Desktop shortcut created.", parent=self.root)
        else:
            messagebox.showerror("FTA", "Couldn't create shortcut: %s"
                                 % res.get("error", "unknown error"), parent=self.root)

    def _pick_episodes(self, plan, item):
        """Queue-worker hook: run the episode picker on the UI thread and
        hand the selection back (all episodes when anything goes wrong)."""
        all_eps = plan.extra.get("episodes") or []
        done = threading.Event()
        box = {}

        def ask():
            try:
                from . import dialogs
                box["sel"] = dialogs.episode_picker_dialog(self.root, plan)
            except Exception:
                box["sel"] = None  # fall through: queue everything
            finally:
                done.set()

        # hop to the Tk main thread through the UI queue (never call Tk from
        # this worker thread) and wait for the picker's answer
        self._ui_call(ask)
        done.wait()
        sel = box.get("sel")
        return sel if isinstance(sel, list) else all_eps

    def on_about(self):
        from tkinter import messagebox
        n = len(registry.all_services())
        st = "ready"
        try:
            from .. import keys
            k = keys.status()
            if k["ready"] and not k["device"] and (k.get("remote") or {}).get("enabled"):
                st = "key layer ready (hosted CDM)"
            else:
                st = "key layer ready" if k["ready"] else "key layer waiting for a device file"
        except Exception:
            pass
        messagebox.showinfo(
            "About FTA",
            "FTA - Media Downloader %s\n\n%s services across every region.\n%s\n"
            "Paste a link and press Enter.  F1 lists every keyboard shortcut."
            % (VERSION, n, st),
            parent=self.root)

    def on_shortcuts(self):
        from . import dialogs
        dialogs.shortcuts_dialog(self.root)

    def on_open_log(self):
        try:
            p = config.logs_dir() / "fta.log"
            if p.is_file():
                os.startfile(str(p))
        except OSError:
            pass

    def on_settings(self):
        from . import dialogs
        dialogs.settings_dialog(self.root, on_saved=self._after_settings)

    def _after_settings(self):
        cfg = config.settings()
        self.apply_theme()
        try:
            theme.apply_scale(self.root, cfg.get("ui_scale", 1.0))
        except Exception:
            pass
        self.simple_mode = bool(cfg.get("simple_mode", True))
        self._apply_mode()
        self._refresh_dest()
        self.audio_var.set(bool(cfg.get("audio_only", False)))
        self.clip_var.set(bool(cfg.get("watch_clipboard", True)))
        try:
            self.audio_chk.configure(text=self._audio_label())
        except Exception:
            pass
        try:
            self.q.set_max_workers(int(cfg.get("max_concurrent") or 2))
        except Exception:
            pass
        self._refresh_tiles()
        self._fill_recent()
        self._apply_tray_mode(cfg)
        try:
            if hasattr(self, "cb_presets"):
                self.cb_presets.configure(values=self._preset_values())
        except Exception:
            pass
        self.status_lbl.configure(text="settings saved")

    def on_cookies(self):
        from . import dialogs
        dialogs.cookie_dialog(self.root, on_changed=self._refresh_tiles)

    def on_device(self):
        from . import dialogs
        dialogs.device_dialog(self.root)

    def on_keys(self):
        from . import dialogs
        dialogs.keys_dialog(self.root)

    def on_relays(self):
        from . import dialogs
        dialogs.relay_dialog(self.root)

    def on_watchlists(self):
        from . import dialogs
        dialogs.watchlist_dialog(self.root,
                                 url_provider=lambda: self._omni(),
                                 queue=self.q)

    def on_subscriptions(self):
        from . import dialogs
        dialogs.subscription_dialog(self.root,
                                    url_provider=lambda: self._omni(),
                                    queue=self.q)

    def on_dvr(self):
        from . import dialogs
        dialogs.dvr_dialog(self.root, url_provider=lambda: self._omni(),
                           queue=self.q)

    def on_discover(self):
        from . import dialogs
        dialogs.discover_dialog(self.root, query=self._omni(), queue=self.q)

    def on_library_tools(self):
        from . import dialogs
        dialogs.library_tools_dialog(self.root, on_changed=self._fill_library)

    def on_archive(self):
        from . import dialogs
        dialogs.archive_dialog(self.root)

    def on_backup(self):
        from . import dialogs
        dialogs.maintenance_dialog(self.root, log_path="backup")

    def on_restore(self):
        from . import dialogs
        dialogs.maintenance_dialog(self.root, log_path="restore",
                                   on_restored=self._after_restore)

    def _after_restore(self):
        self._after_settings()
        self._fill_library()
        self._fill_services()
        self.status_lbl.configure(text="backup restored")

    def on_export_log(self):
        from . import dialogs
        dialogs.maintenance_dialog(self.root, log_path="log")

    def on_check_updates(self):
        from . import dialogs
        dialogs.maintenance_dialog(self.root, log_path="update")

    def on_checkup(self):
        from . import dialogs
        dialogs.maintenance_dialog(self.root, log_path="checkup")

    # Library tab quick actions (run in background, report in the status bar)
    def _lib_async(self, label, fn, changed=False):
        from tkinter import messagebox
        self.status_lbl.configure(text=label + "...")

        def work():
            try:
                msg = fn()
                err = False
            except Exception as ex:
                msg = "%s failed: %s" % (label, ex)
                err = True

            def done():
                if changed:
                    self._fill_library()
                self.status_lbl.configure(text=msg)
                if err:
                    messagebox.showwarning("FTA", msg, parent=self.root)
            self._ui_call(done)
        threading.Thread(target=work, daemon=True).start()

    def on_lib_verify(self):
        def job():
            from .. import library
            r = library.verify()
            return "verify: %d ok, %d missing, %d corrupt" % (
                r["ok"], r["missing"], r["corrupt"])
        self._lib_async("Verifying library", job)

    def on_lib_repair(self):
        from tkinter import messagebox
        if not messagebox.askyesno("FTA", "Re-download missing/corrupt files from "
                                   "history? Live recordings without a saved "
                                   "duration are skipped.", parent=self.root):
            return

        def job():
            from .. import library
            r = library.repair()
            return "repair: %d repaired, %d failed, %d skipped" % (
                r["repaired"], r["failed"], r["skipped"])
        self._lib_async("Repairing library", job, changed=True)

    def on_lib_organize(self):
        cfg_layout = str(config.settings().get("library_layout") or "plex")
        if cfg_layout in ("", "flat", "none"):
            cfg_layout = "plex"

        def job():
            from .. import library
            r = library.organize(layout=cfg_layout)
            return "organize [%s]: %d moved, %d skipped, %d errors" % (
                cfg_layout, r["moved"], len(r["skipped"]), len(r["errors"]))
        self._lib_async("Organizing library", job, changed=True)

    def on_lib_dupes(self):
        def job():
            from .. import library
            groups = library.find_duplicates()
            if not groups:
                return "duplicates: none found"
            return "duplicates: %d group(s) found (Tools > Library tools to remove)" % (
                len(groups))
        self._lib_async("Checking duplicates", job)

    def on_open_config(self):
        from . import dialogs
        dialogs.open_folder(config.config_dir())

    # ---------- actions ----------
    def _refresh_dest(self):
        self.dest_lbl.configure(text="Save to: %s" % config.downloads_dir())

    def _audio_label(self):
        return "Audio only (%s)" % (config.settings().get("audio_format") or "mp3")

    def _toggle_audio(self):
        config.save_settings({"audio_only": bool(self.audio_var.get())})

    def _toggle_clip(self):
        config.save_settings({"watch_clipboard": bool(self.clip_var.get())})

    @staticmethod
    def _looks_like_url(text: str) -> bool:
        t = (text or "").strip()
        return (t.startswith(("http://", "https://")) and " " not in t
                and "\n" not in t and len(t) > 12)

    def _poll_clipboard(self):
        if not getattr(self, "clip_var", None) or not self.clip_var.get():
            return
        try:
            text = (self.root.clipboard_get() or "").strip()
        except tk.TclError:
            return
        if not text or text == self._clip_last:
            return
        self._clip_last = text
        if not self._looks_like_url(text):
            return
        if not self._omni():
            self._set_omni(text)
            self.status_lbl.configure(text="clipboard link detected - press Enter to fetch")

    def _clear_q_filter(self, _e=None):
        self.q_filter_var.set("")
        return "break"

    def _apply_queue_filter(self):
        q = ""
        if hasattr(self, "q_filter_var"):
            q = (self.q_filter_var.get() or "").strip().lower()
        for iid in list(getattr(self, "_q_all_order", [])):
            item = self._items.get(iid)
            if item is None:
                continue
            hay = " ".join(str(x) for x in (
                item.title or item.url, item.service_name or item.service,
                item.status, item.error or "")).lower()
            try:
                if not q or q in hay:
                    self.tree.move(iid, "", "end")
                else:
                    self.tree.detach(iid)
            except tk.TclError:
                pass

    def on_retry_sel(self):
        items = [it for it in self._sel_items() if it.status in ("error", "canceled")]
        for item in items:
            self.q.add(item.url)
            if getattr(self, "_last_error_item", None) is item:
                self._hide_error()
        if items:
            self.status_lbl.configure(text="retrying %d item(s)..." % len(items))

    def on_retry_failed(self):
        items = [it for it in self._items.values()
                 if it.status in ("error", "canceled")]
        for item in items:
            self.q.add(item.url)
            if getattr(self, "_last_error_item", None) is item:
                self._hide_error()
        self.status_lbl.configure(
            text=("retrying %d failed item(s)" % len(items)) if items
            else "no failed items to retry")

    def on_paste(self):
        try:
            text = self.root.clipboard_get().strip()
        except tk.TclError:
            return
        self._set_omni(text)

    def on_paste_and_download(self):
        try:
            text = (self.root.clipboard_get() or "").strip()
        except tk.TclError:
            text = ""
        if not text:
            self.status_lbl.configure(text="clipboard is empty - copy a link first")
            return
        self._set_omni(text)
        self.on_fetch()

    def on_fetch(self):
        lines = []
        raw = self._omni()
        if not raw:
            return
        for part in raw.replace("\r", "\n").split("\n"):
            part = part.strip()
            if part:
                lines.append(part)
        if not lines:
            return
        urls = [u for u in lines if self._looks_like_url(u)]
        if not urls:
            self._set_omni("")
            self._update_detected("")
            from . import dialogs
            dialogs.discover_dialog(self.root, query=" ".join(lines), queue=self.q)
            self.status_lbl.configure(text="searching titles...")
            return
        self._clear_omni()
        for u in urls:
            self.q.add(u)
        if urls:
            self._last_url = urls[0]
            self._update_detected(urls[0])
        self.status_lbl.configure(text="%s link%s queued" % (
            len(urls), "" if len(urls) == 1 else "s"))

    def on_toggle_pause(self):
        if self.q.is_paused():
            if getattr(self, "_timed_start_after", None):
                self._timed_start_cancel(silent=True)
            self.q.resume()
            self.btn_pause.configure(text="Pause queue")
            self.status_lbl.configure(text="queue resumed")
        else:
            self.q.pause()
            self.btn_pause.configure(text="Resume queue")
            self.status_lbl.configure(text="queue paused (running downloads finish)")

    def on_clear(self):
        self.q.clear_finished()

    def on_cancel_sel(self):
        items = self._sel_items()
        for item in items:
            self.q.cancel(item.id)
        if items:
            self.status_lbl.configure(text="canceling %d item(s)..." % len(items))

    def on_remove_sel(self):
        items = self._sel_items()
        if not items:
            return
        for item in items:
            if item.status in ("queued", "resolving", "downloading"):
                self.q.cancel(item.id)
            self._items.pop(item.id, None)
            if item.id in self._q_all_order:
                self._q_all_order.remove(item.id)
            if getattr(self, "_last_error_item", None) is item:
                self._hide_error()
            try:
                self.tree.delete(item.id)
            except tk.TclError:
                pass
        self._apply_queue_filter()
        self._refresh_counts()

    def _fill_log(self):
        text = config.tail_text(config.logs_dir() / "fta.log", max_bytes=200_000)
        tail = "\n".join(text.splitlines()[-400:])
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.insert("1.0", tail)
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _log_visible(self) -> bool:
        try:
            return self.nb.index(self.nb.select()) == self.nb.index(self._log_frame)
        except Exception:
            return False

    def on_open_dl(self):
        try:
            os.startfile(str(config.downloads_dir()))
        except OSError:
            pass

    def on_pick_dir(self):
        d = filedialog.askdirectory(initialdir=str(config.downloads_dir()))
        if d:
            config.save_settings({"download_dir": d})
            self._refresh_dest()

    def _sel_items(self):
        out = []
        for iid in self.tree.selection():
            item = self._items.get(iid)
            if item is not None and item not in out:
                out.append(item)
        return out

    def _item_sel(self):
        items = self._sel_items()
        return items[0] if items else None

    def on_open_item(self, _e=None):
        item = self._item_sel()
        if item and item.files:
            self._reveal(item.files[0])

    def _queue_popup(self, event):
        iid = self.tree.identify_row(event.y)
        if iid:
            self.tree.selection_set(iid)
            try:
                self._qmenu.tk_popup(event.x_root, event.y_root)
            finally:
                self._qmenu.grab_release()

    def _queue_open_folder(self):
        item = self._item_sel()
        folder = (Path(item.files[0]).parent if item and item.files
                  else config.downloads_dir())
        try:
            os.startfile(str(folder))
        except OSError:
            pass

    def _queue_copy_url(self):
        item = self._item_sel()
        if item and item.url:
            self.root.clipboard_clear()
            self.root.clipboard_append(item.url)
            self.status_lbl.configure(text="copied source link")

    def on_open_lib_item(self, _e=None):
        sel = self.lib.selection()
        if not sel:
            return
        rec = self._lib_rows.get(sel[0])
        if rec and rec.get("files"):
            self._reveal(rec["files"][0])
        else:
            vals = self.lib.item(sel[0], "values")
            if len(vals) >= 4 and vals[3]:
                self._reveal(vals[3].split(" | ")[0])

    def _lib_popup(self, event):
        iid = self.lib.identify_row(event.y)
        if iid:
            self.lib.selection_set(iid)
            try:
                self._lmenu.tk_popup(event.x_root, event.y_root)
            finally:
                self._lmenu.grab_release()

    def _lib_open_folder(self):
        sel = self.lib.selection()
        rec = self._lib_rows.get(sel[0]) if sel else None
        if rec and rec.get("files"):
            try:
                os.startfile(str(Path(rec["files"][0]).parent))
            except OSError:
                pass

    def _lib_copy_url(self):
        sel = self.lib.selection()
        rec = self._lib_rows.get(sel[0]) if sel else None
        url = (rec or {}).get("url") or ""
        if url:
            self.root.clipboard_clear()
            self.root.clipboard_append(url)
            self.status_lbl.configure(text="copied source link")

    def _lib_play(self):
        sel = self.lib.selection()
        rec = self._lib_rows.get(sel[0]) if sel else None
        files = (rec or {}).get("files") or []
        if files and Path(files[0]).is_file():
            try:
                os.startfile(str(files[0]))
            except OSError:
                pass

    def _lib_create_torrent(self):
        sel = self.lib.selection()
        rec = self._lib_rows.get(sel[0]) if sel else None
        files = [f for f in ((rec or {}).get("files") or []) if Path(f).is_file()]
        if not files:
            self.status_lbl.configure(
                text="select a library file first to create a torrent")
            return
        self._open_client_torrent_window(files[0])

    def _open_client_torrent_window(self, path):
        from tkinter import messagebox
        import threading
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(str(path))
        except Exception:
            pass
        configured = str(config.settings().get("torrent_client") or "")
        try:
            from .. import torrent as torrent_mod
        except Exception as ex:
            messagebox.showwarning("Torrent client", str(ex), parent=self.root)
            return False
        try:
            self.status_lbl.configure(text="opening torrent client...")
        except Exception:
            pass

        def runner():
            try:
                res = torrent_mod.open_create_torrent_window(
                    path, configured=configured, log=self.log)
            except Exception as ex:
                res = {"ok": False, "error": str(ex)}
            self._ui_call(lambda: report(res))

        def report(res):
            if res.get("ok"):
                msg = res.get("message") or "opened torrent client"
                try:
                    self.status_lbl.configure(text=msg)
                except Exception:
                    pass
                try:
                    self.log.info(msg)
                except Exception:
                    pass
                return
            try:
                self.status_lbl.configure(text="couldn't open torrent client")
            except Exception:
                pass
            messagebox.showwarning(
                "Torrent client",
                res.get("error") or "Couldn't open the torrent client.",
                parent=self.root)

        threading.Thread(target=runner, name="fta-torrent-client", daemon=True).start()
        return True

    def on_lib_export(self):
        from tkinter import messagebox
        from .. import library
        path = filedialog.asksaveasfilename(
            title="Export history list",
            defaultextension=".csv",
            initialfile="fta-library.csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
            parent=self.root)
        if not path:
            return
        if not messagebox.askyesno(
                "FTA",
                "The exported CSV includes local file paths from your download "
                "history. Continue?",
                parent=self.root):
            return
        rows = None
        try:
            tree = getattr(self, "lib", None)
            mapping = getattr(self, "_lib_rows", {}) or {}
            if tree is not None and hasattr(tree, "get_children"):
                rows = [mapping[iid] for iid in tree.get_children()
                        if iid in mapping]
        except Exception:
            rows = None
        try:
            n = library.export_history_csv(path, rows=rows)
        except OSError as ex:
            messagebox.showerror("FTA", "Export failed: %s" % ex, parent=self.root)
            return
        self.status_lbl.configure(text="exported %d history row(s) to %s" % (
            n, Path(path).name))

    def on_lib_export_playlist(self):
        from tkinter import messagebox
        from .. import library
        path = filedialog.asksaveasfilename(
            title="Export playlist",
            defaultextension=".m3u8",
            initialfile="fta-library.m3u8",
            filetypes=[("M3U8 playlists", "*.m3u8"), ("All files", "*.*")],
            parent=self.root)
        if not path:
            return
        q = ""
        if hasattr(self, "lib_filter_var"):
            q = (self.lib_filter_var.get() or "").strip()
        try:
            n = library.export_playlist(path, query=q)
        except OSError as ex:
            messagebox.showerror("FTA", "Playlist export failed: %s" % ex,
                                 parent=self.root)
            return
        if not n:
            messagebox.showinfo(
                "FTA", "No existing library files were found to add to the playlist.",
                parent=self.root)
        self.status_lbl.configure(text="exported %d file(s) to playlist %s" % (
            n, Path(path).name))

    def _sort_library(self, col):
        prev_col, prev_desc = getattr(self, "_lib_sort", ("at", True))
        desc = (not prev_desc) if prev_col == col else (col == "at")
        self._lib_sort = (col, desc)
        self._fill_library()

    def _reveal(self, path):
        try:
            if Path(path).is_file():
                subprocess.Popen(["explorer", "/select,", str(Path(path))])
            else:
                os.startfile(str(Path(path).parent))
        except OSError:
            pass

    # ---------- updates ----------
    def _drain(self):
        try:
            try:
                while True:
                    fn = self._ui_q.get_nowait()
                    try:
                        fn()
                    except Exception:
                        pass
            except qmod.Empty:
                pass
            try:
                while True:
                    kind, item = self.events.get_nowait()
                    try:
                        self._apply(kind, item)
                    except Exception:
                        pass
            except qmod.Empty:
                pass
            self._log_ticks = getattr(self, "_log_ticks", 0) + 1
            if self._log_ticks % 10 == 0:
                try:
                    if hasattr(self, "log_text") and self._log_visible():
                        self._fill_log()
                    self._poll_clipboard()
                except Exception:
                    pass
        finally:
            try:
                self.root.after(120, self._drain)
            except Exception:
                pass

    def _apply(self, kind, item):
        iid = item.id
        if kind == "remove":
            gone = self._items.pop(iid, None)
            if iid in self._q_all_order:
                self._q_all_order.remove(iid)
            if getattr(self, "_last_error_item", None) is gone:
                self._hide_error()
            try:
                self.tree.delete(iid)
            except tk.TclError:
                pass
            self._apply_queue_filter()
        elif kind in ("add", "update", "done"):
            if kind in ("update", "done") and iid not in self._items:
                # row was removed by the user: ignore late events, but still
                # let a DVR job finish so it can't stick in 'running'
                if kind == "done" and getattr(item, "job_id", ""):
                    try:
                        from .. import dvr
                        dvr.mark_finished(item.job_id, ok=(item.status == "done"),
                                          error=item.error or "")
                    except Exception:
                        pass
                return
            self._items[iid] = item
            status = item.status
            prog = ("%d%%" % item.progress) if item.status in ("downloading", "done") else ""
            info = ""
            if status == "downloading" and (getattr(item, "speed", "") or
                                            getattr(item, "eta", "")):
                info = ("%s ETA %s" % (item.speed, item.eta)).strip()
            err = item.error or info
            if item.error:
                try:
                    err = simple.friendly_error(
                        item.error, item.service_name or item.service or "",
                        item.service or "")["message"]
                except Exception:
                    pass
            vals = (item.title or item.url, item.service_name or item.service or "",
                    getattr(item, "size", "") or "", status, prog, err)
            tag = "active" if status in ("resolving", "downloading") else (
                status if status in STATUS_COLOR else "")
            if iid in self._q_all_order:
                self.tree.item(iid, values=vals, tags=(tag,))
            else:
                self.tree.insert("", "end", iid=iid, values=vals, tags=(tag,))
                self._q_all_order.append(iid)
            self._apply_queue_filter()
            if kind == "add":
                self._size_soon(iid)
            if kind == "done" and item.status == "done":
                self._fill_library()
                self._notify_done()
                self._offer_torrent_prompt(item)
            if status == "error":
                self._show_error_item(item)
            elif kind == "done" and item.status == "done" and \
                    self._last_error_item is item:
                self._hide_error()
            if kind == "done" and getattr(item, "job_id", ""):
                try:
                    from .. import dvr
                    dvr.mark_finished(item.job_id, ok=(item.status == "done"),
                                      error=item.error or "")
                except Exception:
                    pass
        if kind in ("add", "update", "done", "remove"):
            self._refresh_counts()
            self._refresh_title()
        if kind == "done" and self.q.active_count() == 0:
            self._maybe_when_done()

    def _notify_done(self):
        """One sound when the queue drains (not a beep per episode)."""
        if self.q.active_count() > 0:
            return
        now = time.time()
        if now - self._sound_last < 1.0:
            return
        self._sound_last = now
        try:
            from .. import notify
            notify.notify_done(self.root)
        except Exception:
            pass
        tray = getattr(self, "_tray", None)
        if tray is not None:
            try:
                if self.root.state() == "withdrawn":
                    tray.notify(
                        "Download finished",
                        "FTA finished downloading. Double-click the tray icon "
                        "to open the library.")
            except Exception:
                pass

    def _offer_torrent_prompt(self, item):
        if getattr(self, "smoke", False) or getattr(self, "_quitting", False):
            return
        if not bool(config.settings().get("torrent_prompt", True)):
            return
        files = []
        for f in getattr(item, "files", None) or []:
            try:
                p = Path(str(f))
                if p.is_file() and p.stat().st_size > 0:
                    files.append(str(p))
            except OSError:
                pass
        if not files:
            return
        pending = getattr(self, "_torrent_pending", None)
        if pending is None:
            pending = []
            self._torrent_pending = pending
        pending.append(files[0])
        if not getattr(self, "_torrent_asking", False):
            self._ask_next_torrent()

    def _ask_next_torrent(self):
        if getattr(self, "_quitting", False):
            return
        pending = getattr(self, "_torrent_pending", None) or []
        if not pending:
            return
        from tkinter import messagebox
        self._torrent_asking = True
        try:
            while pending and not getattr(self, "_quitting", False):
                path = pending.pop(0)
                if not Path(path).is_file():
                    continue
                yes = messagebox.askyesno(
                    "Create a torrent?",
                    "Would you like to create a torrent for this download?\n\n%s\n\n"
                    "Yes opens your torrent client's own Create Torrent window. "
                    "Only share content you own or have permission to distribute."
                    % Path(path).name,
                    parent=self.root)
                if yes:
                    self._open_client_torrent_window(path)
        finally:
            self._torrent_asking = False

    def _fill_library(self):
        for iid in self.lib.get_children():
            self.lib.delete(iid)
        self._lib_rows = {}
        q = ""
        if hasattr(self, "lib_filter_var"):
            q = (self.lib_filter_var.get() or "").strip().lower()
        hp = config.data_dir() / "history.jsonl"
        try:
            st = hp.stat()
            sig = (str(hp), st.st_mtime_ns, st.st_size)
        except OSError:
            sig = (str(hp), 0, 0)
        cache = getattr(self, "_lib_hist_cache", None)
        fresh_hist = not (cache and cache[0] == sig)
        if not fresh_hist:
            recs = list(cache[1])
        else:
            try:
                recs = [r for r in reversed(pipeline.read_history(300))
                        if isinstance(r, dict) and r.get("ok", True)
                        and isinstance(r.get("files"), list) and r.get("files")]
            except Exception:
                recs = []
            self._lib_hist_cache = (sig, recs)
            recs = list(recs)
        sort_col, sort_desc = getattr(self, "_lib_sort", ("at", True))

        def _key(rec):
            if sort_col == "service":
                return str(rec.get("service_name") or rec.get("service") or "").lower()
            if sort_col == "title":
                return str(rec.get("title") or "").lower()
            if sort_col == "files":
                return " ".join(str(f) for f in (rec.get("files") or [])).lower()
            return str(rec.get("at") or "")
        recs.sort(key=_key, reverse=bool(sort_desc))
        if hasattr(self, "_lib_col_titles"):
            for c, title in self._lib_col_titles.items():
                mark = (" \u25bc" if sort_desc else " \u25b2") if c == sort_col else ""
                self.lib.heading(c, text=title + mark, anchor="w")
        shown = 0
        for i, rec in enumerate(recs):
            hay = ("%s %s %s" % (
                rec.get("title") or "",
                rec.get("service_name") or rec.get("service") or "",
                " ".join(str(f) for f in (rec.get("files") or [])))).lower()
            if q and q not in hay:
                continue
            iid = "r%d" % i
            self.lib.insert("", "end", iid=iid, values=(
                rec.get("at", ""), rec.get("service_name") or rec.get("service", ""),
                rec.get("title", ""),
                " | ".join(str(f) for f in (rec.get("files") or []))),
                tags=("odd",) if shown % 2 else ())
            self._lib_rows[iid] = rec
            shown += 1
        if hasattr(self, "lib_lbl"):
            self.lib_lbl.configure(text="%d shown / %d" % (shown, len(recs)))
        if fresh_hist:
            self._fill_recent()

    def _schedule_services(self):
        if self._search_after is not None:
            try:
                self.root.after_cancel(self._search_after)
            except Exception:
                pass
        self._search_after = self.root.after(200, self._run_service_search)

    def _run_service_search(self):
        self._search_after = None
        self._fill_services()

    def _origin_filter(self):
        label = self.origin_var.get() if hasattr(self, "origin_var") else "All sources"
        if label == "Curated":
            return "curated"
        if label == "yt-dlp catalogue":
            return "yt-dlp"
        return ""

    def _svc_matches(self, s, reg, origin, q):
        if reg != "All regions" and reg not in s.regions:
            return False
        org = getattr(s, "origin", "curated")
        if origin and org != origin:
            return False
        if q:
            hay = " ".join((
                str(s.name or ""), str(s.id or ""), str(s.note or ""),
                str(org), " ".join(str(h) for h in (getattr(s, "hosts", None) or [])),
            )).lower()
            if q not in hay:
                return False
        return True

    def _fill_services(self):
        for iid in self.svc_tree.get_children():
            self.svc_tree.delete(iid)
        reg = self.region_var.get()
        origin = self._origin_filter()
        q = self.search_var.get().strip().lower()
        n = 0
        n_cur = 0
        n_cat = 0
        for s in sorted(registry.all_services(), key=lambda x: (
                x.regions[0] if x.regions else "", x.name.lower())):
            if not self._svc_matches(s, reg, origin, q):
                continue
            is_cat = getattr(s, "origin", "curated") == "yt-dlp"
            if is_cat:
                path = "yt-dlp catalogue"
                n_cat += 1
            else:
                path = "Preview layer" if s.access == "preview" else (
                    "Resolver" if s.resolver else (
                        "yt-dlp" if s.engine in ("auto", "yt-dlp") else s.engine))
                n_cur += 1
            self.svc_tree.insert("", "end", iid=s.id, values=(
                s.name, ",".join(s.regions), s.category,
                ACCESS_LABEL.get(s.access, s.access),
                {"ok": "ok", "blocked": "blocked", "dead": "dead"}.get(s.status, s.status),
                path),
                tags=(s.access, "odd") if n % 2 else (s.access,))
            n += 1
        self.svc_lbl.configure(
            text="%d shown (%d curated, %d yt-dlp)" % (n, n_cur, n_cat))

    def _clear_svc_search(self, _e=None):
        self.search_var.set("")
        self._run_service_search()
        return "break"

    def _clear_lib_filter(self, _e=None):
        self.lib_filter_var.set("")
        self._fill_library()
        return "break"

    def _svc_open_key(self, _e=None):
        self._open_service_site()
        return "break"

    def _copy_service_id(self):
        s = self._sel_service()
        if s:
            self.root.clipboard_clear()
            self.root.clipboard_append(s.id)
            self.status_lbl.configure(text="copied service id %s" % s.id)

    def _sel_service(self):
        sel = self.svc_tree.selection()
        return registry.get(sel[0]) if sel else None

    def _open_service_site(self):
        import webbrowser
        s = self._sel_service()
        if s:
            url = s.home or ("https://%s/" % s.hosts[0] if s.hosts else "")
            if url:
                webbrowser.open(url)

    def _copy_service_site(self):
        s = self._sel_service()
        url = (s.home or ("https://%s/" % s.hosts[0] if s.hosts else "")) if s else ""
        if url:
            self.root.clipboard_clear()
            self.root.clipboard_append(url)
            self.status_lbl.configure(text="copied %s" % url)

    def _svc_popup(self, event, menu):
        iid = self.svc_tree.identify_row(event.y)
        if iid:
            self.svc_tree.selection_set(iid)
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()

    # ---------- startup maintenance ----------
    def _startup_maintenance(self):
        try:
            from .. import updater
            updater.restore_rollback_settings(log=self.log.info)
            updater.finish_pending_update(log=self.log.info)
            if updater._install_check_due():
                self.log.info("Checking the installation (first run of v%s) ..." % VERSION)

                def job():
                    try:
                        updater.install_selfcheck(log=self.log.info)
                    except Exception as ex:
                        self.log.warn("The install check couldn't finish: %s" % ex)
                threading.Thread(target=job, name="fta-install-check",
                                 daemon=True).start()
        except Exception:
            pass

    # ---------- remember the layout ----------
    def _layout_tables(self):
        return (("queue", getattr(self, "tree", None)),
                ("library", getattr(self, "lib", None)))

    def _install_layout(self):
        self._restore_layout()

    def _remember_layout(self):
        got = {}
        try:
            if self.root.winfo_width() > 1:
                got["win"] = "%dx%d+%d+%d" % (
                    self.root.winfo_width(), self.root.winfo_height(),
                    self.root.winfo_x(), self.root.winfo_y())
        except Exception:
            pass
        cols = {}
        for name, tree in self._layout_tables():
            if tree is None:
                continue
            try:
                cols[name] = {cid: int(tree.column(cid, "width"))
                              for cid in tree["columns"]}
            except Exception:
                pass
        if cols:
            got["cols"] = cols
        sort = {}
        try:
            lib_sort = getattr(self, "_lib_sort", None)
            if lib_sort:
                sort["library"] = [str(lib_sort[0]), bool(lib_sort[1])]
        except Exception:
            pass
        if sort:
            got["sort"] = sort
        try:
            got["tab"] = int(self.nb.index(self.nb.select()))
        except Exception:
            pass
        old = config.layout_from_settings()
        old.update(got)
        cfg = {"layout": json.dumps(old)}
        try:
            if isinstance(got.get("win"), str):
                cfg["window_geometry"] = got["win"]
        except Exception:
            pass
        try:
            config.save_settings(cfg)
        except Exception:
            pass
        return old

    def _restore_layout(self):
        got = config.layout_from_settings()
        if not got:
            return
        win = got.get("win")
        if isinstance(win, str) and win:
            m = re.match(r"^(\d+)x(\d+)\+(-?\d+)\+(-?\d+)$", win)
            if m:
                w, h, x, y = (int(g) for g in m.groups())
                try:
                    sw = self.root.winfo_screenwidth()
                    sh = self.root.winfo_screenheight()
                except Exception:
                    sw, sh = 1920, 1080
                w = max(1, min(w, sw))
                h = max(1, min(h, sh))
                x = min(max(x, 100 - w), sw - 100)
                y = min(max(y, 0), sh - 100)
                try:
                    self.root.geometry("%dx%d+%d+%d" % (w, h, x, y))
                except Exception:
                    pass
        cols = got.get("cols")
        if isinstance(cols, dict):
            for name, tree in self._layout_tables():
                widths = cols.get(name)
                if not isinstance(widths, dict) or tree is None:
                    continue
                for cid, wd in widths.items():
                    try:
                        tree.column(cid, width=int(wd))
                    except Exception:
                        pass
        sort = got.get("sort")
        if isinstance(sort, dict):
            sp = sort.get("library")
            try:
                col, desc = sp
                cols_list = list(self.lib["columns"])
                if str(col) in cols_list:
                    self._lib_sort = (str(col), bool(desc))
                    self._fill_library()
            except Exception:
                pass
        tab = got.get("tab")
        if isinstance(tab, int) and 0 <= tab < len(self.nb.tabs()):
            try:
                idx_services = self.nb.index(self.services_frame)
            except Exception:
                idx_services = -1
            try:
                idx_log = self.nb.index(self._log_frame)
            except Exception:
                idx_log = -1
            if not self.simple_mode or tab not in (idx_services, idx_log):
                try:
                    self.nb.select(tab)
                except Exception:
                    pass

    # ---------- option presets ----------
    def _presets(self):
        return config.presets_from_settings()

    def _preset_values(self):
        return list(self._presets()) + list(PRESET_ACTIONS)

    def _fill_presets_menu(self, menu):
        presets = self._presets()
        if presets:
            for name in presets:
                menu.add_command(
                    label=name,
                    command=lambda n=name: self._preset_apply(n))
        else:
            menu.add_command(label="(no saved presets)", state="disabled")
        menu.add_separator()
        menu.add_command(label=PRESET_ACTIONS[0], command=self._preset_save_as)
        menu.add_command(label=PRESET_ACTIONS[1], command=self._preset_rename)
        menu.add_command(label=PRESET_ACTIONS[2], command=self._preset_delete)

    def _refresh_presets_ui(self):
        try:
            if hasattr(self, "cb_presets"):
                self.cb_presets.configure(values=self._preset_values())
        except Exception:
            pass
        try:
            self._build_menu()
        except Exception:
            pass

    def _presets_store(self, presets):
        config.save_settings({"presets": json.dumps(presets)})
        self._refresh_presets_ui()

    def _presets_picked(self):
        picked = self._preset_sel.get()
        if picked == PRESET_ACTIONS[0]:
            self._preset_save_as()
        elif picked == PRESET_ACTIONS[1]:
            self._preset_rename()
        elif picked == PRESET_ACTIONS[2]:
            self._preset_delete()
        elif picked:
            self._preset_apply(picked)
        if picked in PRESET_ACTIONS:
            self._preset_sel.set(self._preset_current)

    def _preset_value(self, key):
        val = config.settings().get(key, config.DEFAULTS.get(key))
        if isinstance(config.DEFAULTS.get(key), bool):
            return bool(val)
        return str(val if val is not None else "")

    def _preset_apply(self, name):
        preset = self._presets().get(name)
        if not isinstance(preset, dict):
            return
        updates = {}
        for key, value in preset.items():
            if key not in config.DEFAULTS or key == "download_dir":
                continue
            dval = config.DEFAULTS[key]
            if isinstance(dval, bool):
                if not isinstance(value, bool):
                    continue
                updates[key] = value
            elif isinstance(dval, int):
                if isinstance(value, bool):
                    continue
                try:
                    updates[key] = int(str(value))
                except (TypeError, ValueError):
                    continue
            elif isinstance(dval, float):
                try:
                    updates[key] = float(str(value))
                except (TypeError, ValueError):
                    continue
            else:
                updates[key] = str(value)
        if updates:
            config.save_settings(updates)
            self._after_settings()
        self._preset_current = name
        self._preset_sel.set(name)
        self.log.info("Options filled from the preset '%s'." % name)

    def _preset_save_as(self):
        name = (simpledialog.askstring(
            "FTA", "Name for these options:", parent=self.root) or "").strip()[:60]
        if not name:
            return
        presets = self._presets()
        if name in PRESET_ACTIONS or name in presets:
            if name in PRESET_ACTIONS or not messagebox.askyesno(
                    "FTA", "'%s' exists already - replace it with the current options?"
                    % name, parent=self.root):
                return
        presets[name] = {k: self._preset_value(k)
                         for k in config.PRESET_KEYS if k in config.DEFAULTS}
        self._presets_store(presets)
        self._preset_current = name
        self._preset_sel.set(name)
        self.log.info("Saved the options as the preset '%s'." % name)

    def _preset_rename(self):
        name = self._preset_current
        if not name or name not in self._presets():
            messagebox.showinfo("FTA", "Pick a preset in the dropdown first, then Rename.",
                                parent=self.root)
            return
        new = (simpledialog.askstring(
            "FTA", "New name for the preset '%s':" % name, initialvalue=name,
            parent=self.root) or "").strip()[:60]
        if not new or new == name or new in PRESET_ACTIONS or new in self._presets():
            if new:
                messagebox.showinfo("FTA", "That name is taken - pick another.",
                                    parent=self.root)
            return
        presets = self._presets()
        presets[new] = presets.pop(name)
        self._presets_store(presets)
        self._preset_current = new
        self._preset_sel.set(new)
        self.log.info("The preset '%s' is now called '%s'." % (name, new))

    def _preset_delete(self):
        name = self._preset_current
        if not name or name not in self._presets():
            messagebox.showinfo("FTA", "Pick a preset in the dropdown first, then Delete.",
                                parent=self.root)
            return
        if not messagebox.askyesno(
                "FTA", "Delete the preset '%s'? The options stay as they are." % name,
                parent=self.root):
            return
        presets = self._presets()
        presets.pop(name, None)
        self._presets_store(presets)
        self._preset_current = ""
        self._preset_sel.set("")
        self.log.info("Deleted the preset '%s'." % name)

    # ---------- helper tool updates ----------
    def _auto_tool_update(self, force=False):
        if os.name != "nt" or getattr(self, "smoke", False):
            return
        if not force and not bool(config.settings().get("tools_autoupdate", True)):
            return
        if self.q.active_count() > 0:
            if force:
                self.status_lbl.configure(text="wait for downloads to finish first")
            else:
                try:
                    self.root.after(15 * 60 * 1000, self._auto_tool_update)
                except Exception:
                    pass
            return
        if force:
            self.status_lbl.configure(text="checking helper tools...")

        def work():
            try:
                from .. import bootstrap
                res = bootstrap.update_all_tools(
                    log=self.log.info, busy=lambda: self.q.active_count() > 0,
                    force=force)
            except Exception as ex:
                res = {"error": str(ex)}
            done = [n for n, r in res.items() if r == "updated"]
            bad = ["%s: %s" % (n, r) for n, r in res.items()
                   if isinstance(r, str) and r.startswith(("kept", "couldn't"))]

            def report():
                if done:
                    self.log.info("Tools updated: %s" % ", ".join(done))
                for b in bad:
                    self.log.info("Tool update - %s" % b)
                if force and not done:
                    self.log.info("All helper tools are up to date." if not bad
                                  else "Tool check finished.")
                if force:
                    self.status_lbl.configure(text="helper tools check finished")
            self._ui_call(report)
        threading.Thread(target=work, name="fta-tool-update", daemon=True).start()

    def on_update_tools(self):
        self._auto_tool_update(force=True)

    def on_install_extras(self):
        if getattr(self, "smoke", False):
            return
        self.status_lbl.configure(text="installing optional extras...")

        def work():
            try:
                from .. import bootstrap
                res = bootstrap.ensure_extras(quiet=True)
            except Exception as ex:
                res = {"error": str(ex)}

            def report():
                ok = [n for n, r in res.items() if r == "ok"]
                bad = ["%s: %s" % (n, r) for n, r in res.items() if r != "ok"]
                if ok:
                    self.log.info("Optional extras ready: %s" % ", ".join(ok))
                for b in bad:
                    self.log.info("Optional extra - %s" % b)
                self.status_lbl.configure(text="optional extras ready")
            self._ui_call(report)
        threading.Thread(target=work, name="fta-extras", daemon=True).start()

    # ---------- size estimates ----------
    def _size_key(self, url, audio_only=False):
        return json.dumps([str(url or ""), bool(audio_only)])

    def _size_site(self, url):
        try:
            from urllib.parse import urlparse
            return (urlparse(str(url or "")).hostname or "").lower()
        except Exception:
            return ""

    def _size_soon(self, iid):
        if getattr(self, "smoke", False):
            return
        if not bool(config.settings().get("size_estimates", True)):
            return
        it = self._items.get(iid)
        if not it or it.status != "queued":
            return
        opts = config.settings()
        audio_only = bool(getattr(it, "audio_only", False) or opts.get("audio_only"))
        key = self._size_key(it.url, audio_only)
        cache = self.__dict__.setdefault("_size_cache", {})
        if key in cache:
            self._apply_size(iid, sizes_mod.size_text(cache[key]), cache[key])
            return
        waiting = self.__dict__.setdefault("_size_waiting", set())
        if iid in waiting:
            return
        waiting.add(iid)
        self.__dict__.setdefault("_size_q", qmod.Queue()).put(iid)
        if not getattr(self, "_size_started", False):
            self._size_started = True
            threading.Thread(target=self._size_worker, name="fta-size",
                             daemon=True).start()

    def _size_worker(self):
        q = self.__dict__.setdefault("_size_q", qmod.Queue())
        while True:
            iid = q.get()
            try:
                if self._size_pace(iid):
                    self._size_one(iid)
            except Exception:
                pass

    def _size_site_downloading(self, site):
        try:
            return any(it.status in ("resolving", "downloading")
                       and self._size_site(it.url) == site
                       for it in list(self._items.values()))
        except Exception:
            return False

    def _size_pace(self, iid):
        it = self._items.get(iid)
        if not it or it.status != "queued":
            self.__dict__.setdefault("_size_waiting", set()).discard(iid)
            return False
        site = self._size_site(it.url)
        if self._size_site_downloading(site):
            time.sleep(2)
            self.__dict__.setdefault("_size_q", qmod.Queue()).put(iid)
            return False
        last = self.__dict__.setdefault("_size_last", {}).get(site)
        if last is not None:
            left = sizes_mod.SIZE_GAP_SECONDS - (time.time() - last)
            if left > 0:
                time.sleep(left)
        return True

    def _size_one(self, iid):
        it = self._items.get(iid)
        if not it or it.status != "queued":
            return
        self.__dict__.setdefault("_size_waiting", set()).discard(iid)
        opts = config.settings()
        audio_only = bool(getattr(it, "audio_only", False) or opts.get("audio_only"))
        key = self._size_key(it.url, audio_only)
        cache = self.__dict__.setdefault("_size_cache", {})
        if key not in cache:
            probe_opts = {"quality_preference": opts.get("quality_preference"),
                          "audio_only": audio_only}
            try:
                n = sizes_mod.probe_size(it.url, probe_opts)
            except Exception:
                n = None
            self.__dict__.setdefault("_size_last", {})[
                self._size_site(it.url)] = time.time()
            cache[key] = n
        n = cache[key]
        self._ui_call(lambda: self._apply_size(iid, sizes_mod.size_text(n), n))

    def _apply_size(self, iid, text, n):
        it = self._items.get(iid)
        if it is None:
            return
        it.size = text
        it.size_bytes = n
        try:
            if self.tree.exists(iid):
                self.tree.set(iid, "size", text)
        except Exception:
            pass
        self._refresh_counts()

    def _queued_bytes(self):
        return sum(getattr(it, "size_bytes", None) or 0
                   for it in self._items.values()
                   if getattr(it, "size_bytes", None)
                   and it.status in ("queued", "resolving", "downloading"))

    def _refresh_counts(self):
        txt = "%d active / %d total" % (self.q.active_count(), len(self._items))
        need = self._queued_bytes()
        if need:
            txt += "  -  queued ~%s" % sizes_mod.size_text(need)
        try:
            self.count_lbl.configure(text=txt)
        except Exception:
            pass

    # ---------- start later ----------
    def _later_button(self):
        if getattr(self, "_timed_start_after", None):
            self._timed_start_cancel()
            return
        self._start_later_dialog()

    def _start_later_dialog(self):
        win = tk.Toplevel(self.root)
        win.title("Start the queue later")
        win.transient(self.root)
        f = ttk.Frame(win)
        f.pack(fill="both", expand=True, padx=14, pady=10)
        r = ttk.Frame(f)
        r.pack(anchor="w")
        ttk.Label(r, text="Start the queue at").pack(side="left")
        hours = ["%02d" % n for n in range(24)]
        minutes = ["%02d" % (5 * n) for n in range(12)]
        hh = tk.StringVar(value=hours[(time.localtime().tm_hour + 1) % 24])
        mm = tk.StringVar(value="00")
        ttk.Combobox(r, textvariable=hh, state="readonly", width=5,
                     values=hours).pack(side="left", padx=4)
        ttk.Label(r, text=":").pack(side="left")
        ttk.Combobox(r, textvariable=mm, state="readonly", width=5,
                     values=minutes).pack(side="left", padx=4)
        day = tk.StringVar(value="today")
        dr = ttk.Frame(f)
        dr.pack(anchor="w", pady=(6, 0))
        for text, val in (("Today", "today"), ("Tomorrow", "tomorrow")):
            ttk.Radiobutton(dr, text=text, value=val, variable=day).pack(side="left")
        ttk.Label(f, foreground="#888", wraplength=380, justify="left", text=(
            "The queue starts by itself at that time. FTA has to stay open - "
            "if the app is closed, nothing happens.")).pack(anchor="w", pady=6)
        b = ttk.Frame(f)
        b.pack(fill="x", pady=(4, 0))
        ttk.Button(b, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(b, text="Set it", command=lambda: (
            self._timed_start_set(hh.get(), mm.get(), day.get()) and win.destroy()
        )).pack(side="right", padx=6)
        win.protocol("WM_DELETE_WINDOW", win.destroy)
        win.lift()
        return win

    def _timed_start_set(self, h, m, day="today"):
        try:
            hh, mm = int(h), int(m)
        except (TypeError, ValueError):
            return False
        lt = time.localtime()
        target = time.mktime((lt.tm_year, lt.tm_mon,
                              lt.tm_mday + (1 if day == "tomorrow" else 0),
                              hh, mm, 0, 0, 0, -1))
        if day != "tomorrow" and target <= time.time():
            messagebox.showinfo(
                "FTA", "That time today has already gone - pick a later time, or "
                       "choose tomorrow.", parent=self.root)
            return False
        self._timed_start_cancel(silent=True)  # re-arming replaces the previous timer
        when = "%02d:%02d %s" % (hh, mm, day)
        self._timed_start_when = when
        self._timed_start_after = self.root.after(
            max(1000, int((target - time.time()) * 1000)), self._timed_start_go)
        paused_now = not self.q.is_paused()
        self._timed_start_paused = paused_now
        if paused_now:
            self.q.pause()
            try:
                self.btn_pause.configure(text="Resume queue")
            except Exception:
                pass
        if hasattr(self, "b_later"):
            self.b_later.configure(text="Cancel start")
        self.log.info("The queue will start by itself at %s." % when)
        try:
            self.status_lbl.configure(text="timed start: %s" % when)
        except Exception:
            pass
        return True

    def _timed_start_cancel(self, silent=False, resume=True):
        aid = getattr(self, "_timed_start_after", None)
        if aid:
            try:
                self.root.after_cancel(aid)
            except Exception:
                pass
        self.__dict__.pop("_timed_start_after", None)
        self.__dict__.pop("_timed_start_when", None)
        paused_by = self.__dict__.pop("_timed_start_paused", False)
        if resume and paused_by and self.q.is_paused():
            self.q.resume()
            try:
                self.btn_pause.configure(text="Pause queue")
            except Exception:
                pass
        if hasattr(self, "b_later"):
            self.b_later.configure(text="Start later")
        if not silent:
            self.log.info("Cancelled the timed start.")
            try:
                self.status_lbl.configure(text="timed start cancelled")
            except Exception:
                pass

    def _timed_start_go(self):
        self.__dict__.pop("_timed_start_after", None)
        when = self.__dict__.pop("_timed_start_when", None) or ""
        paused_by = self.__dict__.pop("_timed_start_paused", False)
        if hasattr(self, "b_later"):
            self.b_later.configure(text="Start later")
        has_queued = any(it.status == "queued" for it in self.q.items)
        if not has_queued:
            self.log.info("The timed start came around%s, but nothing is queued."
                          % (" (%s)" % when if when else ""))
            if paused_by and self.q.is_paused():
                self.q.resume()
                try:
                    self.btn_pause.configure(text="Pause queue")
                except Exception:
                    pass
            return
        self.log.info("It's %s - starting the queue as planned." % when)
        if self.q.is_paused():
            self.q.resume()
            try:
                self.btn_pause.configure(text="Pause queue")
            except Exception:
                pass
        try:
            self.status_lbl.configure(text="timed start: queue resumed")
        except Exception:
            pass

    # ---------- when the queue is done ----------
    def _maybe_when_done(self):
        if getattr(self, "smoke", False):
            return
        try:
            mode = str(config.settings().get("when_done") or "Nothing")
        except Exception:
            return
        if mode in ("Sleep", "Shut down"):
            self._when_done_begin(mode)

    def _when_done_begin(self, mode):
        if mode not in ("Sleep", "Shut down"):
            return
        if getattr(self, "_when_done_mode", None):
            return
        st = [it.status for it in self.q.items]
        if "error" in st:
            self.log.info("The queue is done, but something failed, so the PC stays on.")
            return
        if "canceled" in st:
            self.log.info("The queue is done, but a download was canceled, so the PC stays on.")
            return
        if self.q.active_count() > 0 or any(
                s in ("queued", "resolving", "downloading") for s in st):
            self.log.info("The queue is done, but a download is running, so the PC stays on.")
            return
        from .. import power
        self._when_done_mode = mode
        self._when_done_left = WHEN_DONE_SECONDS
        self._when_done_after = None
        self._when_done_word = power.sleep_label() if mode == "Sleep" else ""
        try:
            self._when_done_window()
        except Exception:
            pass  # windowless tests keep counting down to the (mocked) command
        self.log.info("The queue is done: %s in %d seconds - press Cancel to stay up."
                      % (self._when_done_doing(), WHEN_DONE_SECONDS))
        self._when_done_after = self.root.after(1000, self._when_done_tick)

    def _when_done_doing(self, capital=False):
        if self.__dict__.get("_when_done_mode") == "Sleep":
            from .. import power
            word = self.__dict__.get("_when_done_word") or power.sleep_label()
            if capital:
                return "Hibernating" if word == "Hibernate" else "Sleeping"
            return "hibernating" if word == "Hibernate" else "sleeping"
        return "Shutting down" if capital else "shutting the PC down"

    def _when_done_window(self):
        win = tk.Toplevel(self.root)
        self._when_done_win = win
        win.title("When the queue is done")
        win.transient(self.root)
        f = ttk.Frame(win)
        f.pack(fill="both", expand=True, padx=18, pady=14)
        self._when_done_msg = tk.StringVar(value="%s in %d seconds" % (
            self._when_done_doing(capital=True), self._when_done_left))
        ttk.Label(f, textvariable=self._when_done_msg, font=("", 12, "bold"),
                  wraplength=380, justify="center").pack(pady=(0, 10))
        ttk.Button(f, text="Cancel",
                   command=self._when_done_cancel).pack(ipadx=24, ipady=8)
        win.lift()

    def _when_done_tick(self):
        self._when_done_left -= 1
        if self._when_done_left <= 0:
            mode = self._when_done_mode
            self.log.info("The queue is done - %s now." % self._when_done_doing())
            self._when_done_cleanup()
            self._power_now(mode)
            return
        msg = getattr(self, "_when_done_msg", None)
        if msg is not None:
            msg.set("%s in %d seconds" % (
                self._when_done_doing(capital=True), self._when_done_left))
        self._when_done_after = self.root.after(1000, self._when_done_tick)

    def _when_done_cancel(self):
        self._when_done_cleanup()
        self.log.info("Cancelled - the PC stays on.")

    def _when_done_cleanup(self):
        aid = getattr(self, "_when_done_after", None)
        if aid:
            try:
                self.root.after_cancel(aid)
            except Exception:
                pass
        win = getattr(self, "_when_done_win", None)
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass
        for k in ("_when_done_after", "_when_done_win", "_when_done_msg",
                  "_when_done_mode", "_when_done_left", "_when_done_word"):
            self.__dict__.pop(k, None)

    def _power_now(self, mode):
        from .. import power
        word = power.sleep_label() if mode == "Sleep" else ""
        if mode == "Shut down":
            self.log.info("Shutting down the PC now.")
        else:
            self.log.info("%s the PC now."
                          % ("Hibernating" if word == "Hibernate" else "Sleeping"))
        try:
            power.power_now(mode)
        except Exception:
            pass

    # ---------- rollback and install check ----------
    def on_install_older(self):
        from . import dialogs
        if self.q.active_count() > 0:
            messagebox.showinfo("FTA", "Wait for downloads to finish first.",
                                parent=self.root)
            return
        dialogs.rollback_dialog(self.root)

    def on_install_check(self):
        from . import dialogs
        dialogs.install_check_dialog(self.root, log_fn=self.log.info)

    # ---------- system tray ----------
    def _tray_tip(self) -> str:
        try:
            n = self.q.active_count()
        except Exception:
            n = 0
        tip = "FTA - Media Downloader %s" % VERSION
        if n:
            tip += " - %d active" % n
        ver = getattr(self, "_update_available", "")
        if ver:
            tip += " - update v%s" % ver
        return tip

    def _note_update_available(self, latest):
        """Mark a newer release as available and tell the user (status bar,
        tray tooltip, plus a tray balloon when the window is hidden)."""
        self._update_available = str(latest or "")
        try:
            self.status_lbl.configure(
                text="update available: v%s (Help > Check for updates)"
                % self._update_available)
        except Exception:
            pass
        try:
            self._refresh_title()
        except Exception:
            pass
        tray = getattr(self, "_tray", None)
        if tray is not None:
            try:
                if self.root.state() == "withdrawn":
                    tray.notify(
                        "FTA update available",
                        "Version %s is available. Right-click the tray icon and "
                        "choose Check for updates." % self._update_available)
            except Exception:
                pass

    def _tray_check_updates(self):
        self._show_from_tray()
        self.on_check_updates()

    def _start_tray(self):
        if os.name != "nt" or getattr(self, "_tray", None) is not None:
            return
        try:
            from .. import tray as tray_mod
            t = tray_mod.TrayIcon(
                callbacks={
                    "show": lambda: self._ui_call(self._show_from_tray),
                    "downloads": lambda: self._ui_call(self.on_open_dl),
                    "check_updates": lambda: self._ui_call(self._tray_check_updates),
                    "quit": lambda: self._ui_call(self._quit),
                },
                tooltip=self._tray_tip(),
                png_base64=_ICON_B64,
                log=getattr(self, "log", None))
            if t.start():
                self._tray = t
            else:
                t.stop()
                self._tray = None
        except Exception:
            self._tray = None

    def _apply_tray_mode(self, cfg=None):
        cfg = cfg if cfg is not None else config.settings()
        want = bool(cfg.get("tray_mode", False))
        if want:
            self._start_tray()
        elif getattr(self, "_tray", None) is not None:
            try:
                self._tray.stop()
            except Exception:
                pass
            self._tray = None

    def _show_from_tray(self):
        try:
            self.root.deiconify()
            try:
                self.root.state("normal")
            except Exception:
                pass
            self.root.lift()
            self.root.focus_force()
        except Exception:
            pass

    def _hide_to_tray(self):
        try:
            self.root.withdraw()
        except Exception:
            pass
        tray = getattr(self, "_tray", None)
        if tray is not None and not getattr(self, "_tray_hint_shown", False):
            self._tray_hint_shown = True
            try:
                tray.notify(
                    "FTA is still running",
                    "Downloads continue in the notification area. "
                    "Double-click the tray icon to reopen, or right-click it to quit.")
            except Exception:
                pass

    def _shutdown(self):
        self._quitting = True
        try:
            self._when_done_cleanup()
        except Exception:
            pass
        try:
            self._timed_start_cancel(silent=True, resume=False)
        except Exception:
            pass
        tray = getattr(self, "_tray", None)
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                pass
            self._tray = None
        try:
            self._remember_layout()
        except Exception:
            pass
        try:
            config.save_settings({"window_geometry": self.root.geometry()})
        except Exception:
            pass
        try:
            self.q.stop()
            from .. import engines
            engines.terminate_all()
        except Exception:
            pass
        if getattr(self, "_lock_held", False):
            try:
                from .. import lock as lock_mod
                lock_mod.release()
            except Exception:
                pass
            self._lock_held = False
        try:
            self.root.destroy()
        except Exception:
            pass

    def _exit_for_update(self):
        """Close quietly after the update helper has been started."""
        self._shutdown()

    def _quit(self):
        active = self.q.active_count()
        if active and not getattr(self, "smoke", False):
            if getattr(self, "_tray", None) is not None:
                self._show_from_tray()
            from tkinter import messagebox
            if not messagebox.askyesno(
                    "FTA", "%d download(s) still running.\nQuit anyway? Running "
                           "downloads will be canceled." % active, parent=self.root):
                return
        self._shutdown()

    def _close(self):
        if getattr(self, "_tray", None) is not None and not getattr(self, "smoke", False):
            self._hide_to_tray()
            return
        self._quit()


def _enable_dpi_awareness():
    """Crisp text on high-DPI Windows displays (no-op elsewhere)."""
    if os.name != "nt":
        return
    try:
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def main():
    _enable_dpi_awareness()
    root = tk.Tk()
    try:
        FtaApp(root)
    except RuntimeError as ex:
        if "already running" not in str(ex).lower():
            try:
                root.destroy()
            except Exception:
                pass
            raise
        try:
            messagebox.showinfo(
                "FTA", "FTA is already running from this folder.\n\n"
                       "Use the window that's already open.", parent=root)
        finally:
            root.destroy()
        return
    except Exception as ex:
        from ..model import FtaError
        if not isinstance(ex, FtaError):
            try:
                root.destroy()
            except Exception:
                pass
            raise
        from tkinter import messagebox
        try:
            messagebox.showerror("FTA", "FTA couldn't start: %s" % ex, parent=root)
        finally:
            root.destroy()
        return
    root.mainloop()


if __name__ == "__main__":
    main()
