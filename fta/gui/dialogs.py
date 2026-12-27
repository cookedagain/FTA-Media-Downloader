"""Application dialogs: settings, cookies, device file, keys, relays, library
tools, discovery, archive search, scheduled recordings and subscriptions."""
from __future__ import annotations

import os
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from urllib.parse import quote

from .. import VERSION, config, cookies, keys, registry, relay
from . import theme

PRESET_ACTIONS = config.PRESET_ACTIONS


def _run_bg(win, work, done, interval=80):
    """Run |work()| off the Tk thread and hand its result to |done(ok, value)|
    back on the main thread by polling with win.after (never call Tk methods
    from the worker thread)."""
    import queue as _q
    import threading
    box = _q.Queue()

    def worker():
        try:
            box.put((True, work()))
        except BaseException as ex:
            box.put((False, ex))
    threading.Thread(target=worker, daemon=True).start()

    def poll():
        try:
            ok, val = box.get_nowait()
        except _q.Empty:
            try:
                if win.winfo_exists():
                    win.after(interval, poll)
            except Exception:
                pass
            return
        try:
            if win.winfo_exists():
                done(ok, val)
        except Exception:
            pass
    try:
        win.after(interval, poll)
    except Exception:
        pass


def bind_escape(win, action=None):
    """Escape closes the dialog (or runs |action|)."""
    def run(_e=None):
        try:
            (action or win.destroy)()
        except Exception:
            pass
    win.bind("<Escape>", run)


def _when_done_choices():
    """The chooser values and the PC's real sleep word: SetSuspendState
    hibernates when hibernation is on, so the choice says Hibernate then while
    the stored setting stays 'Sleep'."""
    from .. import power
    sleep_word = power.sleep_label()
    return ["Nothing", sleep_word, "Shut down"], sleep_word


def _when_done_shown(stored, sleep_word):
    return sleep_word if str(stored or "") == "Sleep" else str(stored or "Nothing")


def _when_done_stored(shown, sleep_word):
    if shown == sleep_word:
        return "Sleep"
    return shown if shown in config.WHEN_DONE_CHOICES else "Nothing"


def open_folder(path):
    try:
        Path(path).mkdir(parents=True, exist_ok=True)
        os.startfile(str(path))
    except OSError:
        pass


def cookie_dialog(root, service_id=None, on_changed=None):
    """Import a service's own browser cookies (file, Cookie header or Set-Cookie lines)."""
    win = tk.Toplevel(root)
    win.title("Import cookies for a service")
    win.geometry("620x430")
    win.configure(bg=theme.col("bg"))
    win.transient(root)
    bind_escape(win)

    svcs = sorted(registry.all_services(), key=lambda s: s.name.lower())
    labels = ["%s  (%s)" % (s.name, s.id) for s in svcs]
    by_label = {lab: s for lab, s in zip(labels, svcs)}
    by_id = {s.id: lab for lab, s in zip(labels, svcs)}

    def _changed():
        if on_changed:
            try:
                on_changed()
            except Exception:
                pass
        try:
            if root.winfo_exists():
                app = getattr(root, "_fta_app", None)
                refresh_tiles = getattr(app or root, "_refresh_tiles", None)
                if callable(refresh_tiles):
                    refresh_tiles()
        except Exception:
            pass

    frm = ttk.Frame(win, padding=12)
    frm.pack(fill="both", expand=True)
    ttk.Label(frm, text="Filter services").grid(row=0, column=0, sticky="w", pady=(0, 4))
    filter_var = tk.StringVar()
    flt = ttk.Entry(frm, textvariable=filter_var, width=30)
    flt.grid(row=0, column=1, sticky="w", padx=(8, 0), pady=(0, 4))
    ttk.Label(frm, text="Service").grid(row=1, column=0, sticky="w", pady=(0, 4))
    svc_var = tk.StringVar()
    box = ttk.Combobox(frm, textvariable=svc_var, values=labels, width=48)
    box.grid(row=1, column=1, sticky="we", padx=(8, 0), pady=(0, 4))
    if service_id and service_id in by_id:
        svc_var.set(by_id[service_id])

    def _filter_services(*_a):
        f = filter_var.get().strip().lower()
        box["values"] = [lab for lab in labels if not f or f in lab.lower()]

    filter_var.trace_add("write", _filter_services)
    ttk.Label(frm, text="Domain (optional)").grid(row=2, column=0, sticky="w", pady=(0, 4))
    dom_var = tk.StringVar()
    ent = ttk.Entry(frm, textvariable=dom_var, width=30)
    ent.grid(row=2, column=1, sticky="w", padx=(8, 0), pady=(0, 4))
    ttk.Label(frm, text=("Paste a cookies.txt file content, 'Set-Cookie:' lines, or a "
                         "'name=value; name2=value2' Cookie header, or click 'From browser' "
                         "to import only the selected service (never at startup).\n"
                         "Chrome/Edge v20 app-bound cookies are not supported: use Firefox "
                         "or paste manually. Files save to config/cookies/<service-id>.txt "
                         "and are used only for that service."),
              style="Muted.TLabel", justify="left").grid(row=3, column=0, columnspan=2,
                                                         sticky="w", pady=(2, 4))
    txt = tk.Text(frm, height=12, **theme.text_kw(),
                  relief="flat", wrap="word")
    txt.grid(row=4, column=0, columnspan=2, sticky="nsew")
    frm.rowconfigure(4, weight=1)
    frm.columnconfigure(1, weight=1)

    def pick_file():
        p = filedialog.askopenfilename(
            title="Choose a cookies.txt file",
            filetypes=[("Cookie files", "*.txt"), ("All files", "*.*")])
        if p:
            try:
                txt.delete("1.0", "end")
                txt.insert("1.0", Path(p).read_text(encoding="utf-8", errors="replace"))
            except OSError as ex:
                messagebox.showerror("FTA", str(ex), parent=win)

    def save():
        lab = svc_var.get().strip()
        svc = by_label.get(lab)
        if not svc:
            messagebox.showerror("FTA", "Pick a service from the list.", parent=win)
            return
        content = txt.get("1.0", "end").strip()
        if not content:
            messagebox.showerror("FTA", "Paste cookies or load a cookies.txt file first.",
                                 parent=win)
            return
        try:
            res = cookies.import_text(svc.id, content, domain=dom_var.get().strip())
        except Exception as ex:
            messagebox.showerror("FTA", "Couldn't save cookies: %s" % ex, parent=win)
            return
        if res.get("ok"):
            messagebox.showinfo("FTA", "Saved %d cookie(s) for %s." % (res["written"], svc.name),
                                parent=win)
            _changed()
            win.destroy()
        else:
            messagebox.showerror("FTA", res.get("error", "Import failed."), parent=win)

    def from_browser():
        svc = by_label.get(svc_var.get().strip())
        if not svc:
            messagebox.showerror("FTA", "Pick a service from the list first.", parent=win)
            return
        from .. import browsers

        def done(ok, res):
            if not ok:
                res = {"ok": False, "error": str(res)}
            if res.get("ok"):
                messagebox.showinfo(
                    "FTA", "Imported %d cookie(s) for %s from your browser." % (res["written"], svc.name),
                    parent=win)
                _changed()
                win.destroy()
            else:
                messagebox.showerror("FTA", res.get("error", "Import failed."), parent=win)
        _run_bg(win, lambda: browsers.import_from_browser(svc.id), done)

    def check_saved():
        svc = by_label.get(svc_var.get().strip())
        if not svc:
            messagebox.showerror("FTA", "Pick a service from the list first.", parent=win)
            return

        def done(ok, res):
            if not ok:
                res = {"ok": False, "message": str(res)}
            fn = messagebox.showinfo if res.get("ok") else messagebox.showwarning
            fn("FTA", res.get("message", "Check failed."), parent=win)
        _run_bg(win, lambda: cookies.check(svc.id), done)

    def open_signin():
        svc = by_label.get(svc_var.get().strip())
        if not svc:
            messagebox.showerror("FTA", "Pick a service from the list first.", parent=win)
            return
        url = svc.home or ("https://%s/" % svc.hosts[0] if svc.hosts else "")
        if url:
            import webbrowser
            webbrowser.open(url)

    btns = ttk.Frame(frm)
    btns.grid(row=5, column=0, columnspan=2, sticky="we", pady=(8, 0))
    ttk.Button(btns, text="Load file...", command=pick_file).pack(side="left")
    ttk.Button(btns, text="From browser", command=from_browser).pack(side="left", padx=(6, 0))
    ttk.Button(btns, text="Check saved session", command=check_saved).pack(side="left", padx=(6, 0))
    ttk.Button(btns, text="Open sign-in page", command=open_signin).pack(side="left", padx=(6, 0))
    ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="right")
    ttk.Button(btns, text="Save", style="Accent.TButton", command=save).pack(side="right", padx=6)
    box.focus_set()


def service_help_dialog(root, service_id, on_changed=None):
    """Friendly per-service helper: open the site, sign in, import cookies."""
    from . import simple
    svc = registry.get(service_id)
    if svc is None:
        messagebox.showerror("FTA", "That service isn't in the catalog.", parent=root)
        return
    win = tk.Toplevel(root)
    win.title("Sign in - %s" % svc.name)
    win.geometry("640x440")
    win.configure(bg=theme.col("bg"))
    win.transient(root)
    bind_escape(win)
    frm = ttk.Frame(win, padding=14)
    frm.pack(fill="both", expand=True)
    ttk.Label(frm, text=svc.name, style="Head.TLabel").pack(anchor="w")
    status_var = tk.StringVar()
    ttk.Label(frm, textvariable=status_var).pack(anchor="w", pady=(4, 8))
    ten_session = svc.id == "10play"
    help_text = (
        "1. Open 10.com.au in Firefox and sign in to your 10 account.\n"
        "2. Click 'I've signed in - import from browser'.\n\n"
        "10 Play stores its sign-in tokens in Firefox local storage, not "
        "cookies. FTA reads only those tokens, only when you click; it never "
        "sees your password. On a login-required download, 'Import session & "
        "retry' imports the session once and retries once."
        if ten_session else
        "1. Open the service's own sign-in page in your browser.\n"
        "2. Sign in there (FTA never sees your password).\n"
        "3. Click 'I've signed in - import from browser'.\n\n"
        "Only this service's cookies are read, and only when you click. "
        "Firefox-family browsers are read automatically; Chrome/Edge v20 "
        "app-bound cookies are not supported, so use Firefox or paste "
        "cookies manually. On a login-required download, the error bar's "
        "'Import cookies & retry' imports this service once and retries once.")
    ttk.Label(frm, text=help_text, style="Muted.TLabel", justify="left",
              wraplength=590).pack(anchor="w", pady=(0, 10))

    def refresh_status():
        try:
            status_var.set("Status: %s" % simple.service_status(svc))
        except Exception:
            status_var.set("Status: Ready")

    def changed():
        refresh_status()
        if on_changed:
            try:
                on_changed()
            except Exception:
                pass

    def open_site():
        url = svc.home or ("https://%s/" % svc.hosts[0] if svc.hosts else "")
        if url:
            import webbrowser
            webbrowser.open(url)
        status_var.set("Sign in in your browser, then import from browser.")

    def from_browser():
        def done(ok, res):
            if not ok:
                res = {"ok": False, "error": str(res)}
            if res.get("ok"):
                changed()
                messagebox.showinfo(
                    "FTA", ("Imported your 10 Play session from Firefox."
                            if ten_session else
                            "Imported %d cookie(s) for %s from your browser."
                            % (res["written"], svc.name)), parent=win)
            else:
                messagebox.showerror("FTA", res.get("error", "Import failed."),
                                     parent=win)
        status_var.set("Reading your 10 Play session from Firefox..." if ten_session
                       else "Reading %s cookies from your browser..." % svc.name)
        _run_bg(win, lambda: simple.import_service_cookies(svc.id), done)

    def check_saved():
        def done(ok, res):
            if not ok:
                res = {"ok": False, "message": str(res)}
            fn = messagebox.showinfo if res.get("ok") else messagebox.showwarning
            fn("FTA", res.get("message", "Check failed."), parent=win)
            refresh_status()
        status_var.set("Checking saved session...")
        _run_bg(win, lambda: cookies.check(svc.id), done)

    def manual():
        win.destroy()
        cookie_dialog(root, service_id=svc.id, on_changed=on_changed)

    row1 = ttk.Frame(frm)
    row1.pack(fill="x", pady=(4, 0))
    ttk.Button(row1, text="1. Open sign-in page", style="Accent.TButton",
               command=open_site).pack(side="left")
    ttk.Button(row1, text="2. I've signed in - import from browser",
               command=from_browser).pack(side="left", padx=(8, 0))
    row2 = ttk.Frame(frm)
    row2.pack(fill="x", pady=(10, 0))
    ttk.Button(row2, text="Check saved session", command=check_saved).pack(side="left")
    ttk.Button(row2, text="Paste cookies manually...", command=manual).pack(side="left", padx=(8, 0))
    ttk.Button(row2, text="Close", command=win.destroy).pack(side="right")
    refresh_status()


def onboarding_dialog(root, start_step=0, on_done=None):
    """Three-step first-run wizard: welcome, tools/folder setup, ready."""
    from .. import bootstrap
    from . import simple
    win = tk.Toplevel(root)
    win.title("Welcome to FTA")
    win.geometry("660x540")
    win.minsize(600, 480)
    win.configure(bg=theme.col("bg"))
    win.transient(root)

    state = {"step": max(0, min(2, int(start_step or 0))),
             "installing": False, "tried": False}
    body = ttk.Frame(win, padding=18)
    body.pack(fill="both", expand=True)
    footer = ttk.Frame(win, padding=(18, 8, 18, 14))
    footer.pack(side="bottom", fill="x")

    pages = [ttk.Frame(body) for _ in range(3)]

    # ---- step 0: welcome ----
    p0 = pages[0]
    ttk.Label(p0, text="Welcome to FTA", style="Head.TLabel").pack(anchor="w")
    ttk.Label(
        p0,
        text="A simple media downloader for free and sign-in services.",
        style="Muted.TLabel").pack(anchor="w", pady=(4, 14))
    for line in (
            "1. Paste a link in the box at the top.",
            "2. Press Download (FTA picks the best stream).",
            "3. Watch progress in Queue; finished files appear in Library.",
            "",
            "No account is needed for FTA itself, and there is no telemetry."):
        ttk.Label(p0, text=line, wraplength=590, justify="left").pack(anchor="w", pady=2)

    # ---- step 1: tools + folder ----
    p1 = pages[1]
    ttk.Label(p1, text="Set up the helper tools", style="Head.TLabel").pack(anchor="w")
    ttk.Label(
        p1,
        text="FTA downloads yt-dlp, ffmpeg and the streaming engine on first run; "
             "each download is checked with the publisher's SHA-256.",
        style="Muted.TLabel", wraplength=590).pack(anchor="w", pady=(4, 8))
    tools_var = tk.StringVar()
    ttk.Label(p1, textvariable=tools_var, justify="left", wraplength=590).pack(anchor="w")
    prog = ttk.Progressbar(p1, mode="indeterminate")
    prog.pack(fill="x", pady=(8, 6))
    install_btn = ttk.Button(p1, text="Install / repair tools")
    install_btn.pack(anchor="w", pady=(0, 10))
    extras_btn = ttk.Button(p1, text="Install optional extras (Streamlink, Lux, ytarchive, aria2c, Deno)")
    extras_btn.pack(anchor="w", pady=(0, 10))
    ttk.Label(p1, text="Save downloads to").pack(anchor="w", pady=(6, 2))
    frow = ttk.Frame(p1)
    frow.pack(fill="x")
    dir_var = tk.StringVar(value=str(config.settings().get("download_dir")
                                     or config.downloads_dir()))
    ttk.Entry(frow, textvariable=dir_var).pack(side="left", fill="x", expand=True)

    def browse():
        d = filedialog.askdirectory(initialdir=dir_var.get() or str(config.downloads_dir()))
        if d:
            dir_var.set(d)
    ttk.Button(frow, text="Browse...", command=browse).pack(side="left", padx=(6, 0))

    def refresh_tools():
        ts = bootstrap.check_tools()
        ls = bootstrap.check_libs()
        lines = []
        for k, v in list(ts.items()) + list(ls.items()):
            lines.append("%-16s %s" % (k, "OK" if v else "missing"))
        try:
            opt = bootstrap.check_optional_tools()
        except Exception:
            opt = {}
        if opt:
            lines.append("")
            lines.append("Optional extras (more site coverage):")
            for k, v in opt.items():
                lines.append("%-16s %s" % (k, "OK" if v else "optional"))
        tools_var.set("\n".join(lines))
        return all(ts.values()) and all(ls.values())

    def start_install():
        if state["installing"]:
            return
        state["installing"] = True
        install_btn.state(["disabled"])
        try:
            prog.start(12)
        except Exception:
            pass
        tools_var.set("Installing helper tools... this can take a few minutes on first run.")

        def done(ok, val):
            state["installing"] = False
            try:
                prog.stop()
            except Exception:
                pass
            try:
                install_btn.state(["!disabled"])
            except Exception:
                pass
            ready = refresh_tools() if ok else False
            if not ready:
                messagebox.showwarning(
                    "FTA", "Some helper tools didn't install. Check your internet "
                    "connection and click Install / repair tools again.",
                    parent=win)
        _run_bg(win, lambda: bool(bootstrap.ensure_all(quiet=True)), done)

    install_btn.configure(command=start_install)

    def start_extras():
        if state["installing"]:
            return
        state["installing"] = True
        extras_btn.state(["disabled"])
        try:
            prog.start(12)
        except Exception:
            pass
        tools_var.set("Installing optional extras... this can take a few minutes.")
        extras_btn.configure(command=start_extras)

        def done(ok, val):
            state["installing"] = False
            try:
                prog.stop()
            except Exception:
                pass
            try:
                extras_btn.state(["!disabled"])
            except Exception:
                pass
            refresh_tools()

        _run_bg(win, lambda: bootstrap.ensure_extras(quiet=True), done)

    extras_btn.configure(command=start_extras)

    # ---- step 2: ready ----
    p2 = pages[2]
    ttk.Label(p2, text="You're ready to go", style="Head.TLabel").pack(anchor="w")
    ttk.Label(
        p2,
        text="Paste a link in the box at the top and press Download. "
             "Open a service tile on Home to sign in or copy a link.",
        style="Muted.TLabel", wraplength=590).pack(anchor="w", pady=(4, 14))
    cfg0 = dict(config.settings())
    simple_var = tk.BooleanVar(value=bool(cfg0.get("simple_mode", True)))
    ttk.Checkbutton(p2, text="Use Simple mode (recommended; Advanced tools stay one click away)",
                    variable=simple_var).pack(anchor="w", pady=3)
    shortcut_var = tk.BooleanVar(value=False)
    ttk.Checkbutton(p2, text="Create a desktop shortcut",
                    variable=shortcut_var).pack(anchor="w", pady=3)

    def dismiss():
        """Not now / X: mark the wizard done without resetting preferences."""
        try:
            config.save_settings({"onboarded": True, "first_run": False})
        except Exception:
            pass
        try:
            win.destroy()
        except Exception:
            pass

    bind_escape(win, dismiss)
    back_btn = ttk.Button(footer, text="Back")
    skip_btn = ttk.Button(footer, text="Not now", command=dismiss)
    next_btn = ttk.Button(footer, text="Next", style="Accent.TButton")
    skip_btn.pack(side="left")
    next_btn.pack(side="right")
    back_btn.pack(side="right", padx=(0, 8))

    def show_step(step):
        state["step"] = step
        for i, page in enumerate(pages):
            if i == step:
                page.pack(fill="both", expand=True)
            else:
                page.pack_forget()
        if step == 0:
            try:
                back_btn.pack_forget()
            except Exception:
                pass
        elif not back_btn.winfo_ismapped():
            back_btn.pack(side="right", padx=(0, 8))
        next_btn.configure(text="Finish" if step == 2 else "Next")
        if step == 1:
            ready = refresh_tools()
            if not ready and not state["tried"]:
                state["tried"] = True
                win.after(200, start_install)

    def next_step():
        if state["step"] < 2:
            show_step(state["step"] + 1)
            return
        new = {"download_dir": dir_var.get().strip(),
               "onboarded": True, "first_run": False,
               "simple_mode": bool(simple_var.get())}
        try:
            config.save_settings(new)
        except Exception as ex:
            messagebox.showerror("FTA", "Couldn't save settings: %s" % ex, parent=win)
            return
        if shortcut_var.get():
            res = simple.create_desktop_shortcut()
            if not res.get("ok"):
                messagebox.showwarning("FTA", "Couldn't create the desktop shortcut: %s"
                                       % res.get("error", "unknown error"), parent=win)
        win.destroy()
        if on_done:
            try:
                on_done()
            except Exception:
                pass

    next_btn.configure(command=next_step)
    back_btn.configure(command=lambda: show_step(max(0, state["step"] - 1)))
    win.protocol("WM_DELETE_WINDOW", dismiss)
    show_step(state["step"])


def _simple_settings_dialog(root, on_saved=None):
    """Only the everyday choices; expert options live behind Advanced."""
    from . import simple
    win = tk.Toplevel(root)
    win.title("Settings")
    win.geometry("600x620")
    win.minsize(540, 520)
    win.configure(bg=theme.col("bg"))
    win.transient(root)
    bind_escape(win)
    cfg = dict(config.settings())
    btns = ttk.Frame(win, padding=(14, 8, 14, 12))
    btns.pack(side="bottom", fill="x")
    frm = ttk.Frame(win, padding=(14, 12))
    frm.pack(side="top", fill="both", expand=True)

    sec_dl = ttk.LabelFrame(frm, text="Downloads", padding=(10, 6, 10, 10))
    sec_dl.pack(fill="x", pady=(0, 10))
    ttk.Label(sec_dl, text="Save downloads to").pack(anchor="w")
    row = ttk.Frame(sec_dl)
    row.pack(fill="x", pady=(2, 6))
    dir_var = tk.StringVar(value=str(cfg.get("download_dir") or config.downloads_dir()))
    ttk.Entry(row, textvariable=dir_var).pack(side="left", fill="x", expand=True)

    def browse():
        d = filedialog.askdirectory(initialdir=dir_var.get() or str(config.downloads_dir()))
        if d:
            dir_var.set(d)
    ttk.Button(row, text="Browse...", command=browse).pack(side="left", padx=(6, 0))

    qrow = ttk.Frame(sec_dl)
    qrow.pack(fill="x", pady=(4, 0))
    ttk.Label(qrow, text="Quality").pack(side="left")
    qlabels = {"best": "Best available", "2160p": "2160p", "1080p": "1080p",
               "720p": "720p", "480p": "480p"}
    qrev = {v: k for k, v in qlabels.items()}
    cur_q = str(cfg.get("quality_preference") or "best")
    qual_var = tk.StringVar(value=qlabels.get(cur_q, "Best available"))
    ttk.Combobox(qrow, textvariable=qual_var, width=14, state="readonly",
                 values=["Best available", "2160p", "1080p", "720p", "480p"]).pack(
        side="left", padx=(8, 0))
    ttk.Label(qrow, text="Theme").pack(side="left", padx=(16, 0))
    theme_var = tk.StringVar(value=theme.LABELS.get(
        str(cfg.get("theme") or "dark").lower(), "Dark"))
    ttk.Combobox(qrow, textvariable=theme_var, width=8, state="readonly",
                 values=[theme.LABELS[n] for n in theme.NAMES]).pack(
        side="left", padx=(8, 0))

    sec_opt = ttk.LabelFrame(frm, text="Options", padding=(10, 6, 10, 10))
    sec_opt.pack(fill="x", pady=(0, 10))
    audio_var = tk.BooleanVar(value=bool(cfg.get("audio_only", False)))
    ttk.Checkbutton(sec_opt, text="Audio only (extract audio)",
                    variable=audio_var).pack(anchor="w", pady=2)
    sub_mode_pref = [str(cfg.get("subtitle_mode") or "embed")]
    subs_var = tk.BooleanVar(value=sub_mode_pref[0] != "none")
    ttk.Checkbutton(sec_opt, text="Include subtitles when available",
                    variable=subs_var).pack(anchor="w", pady=2)
    watch_var = tk.BooleanVar(value=bool(cfg.get("watch_clipboard", True)))
    ttk.Checkbutton(sec_opt, text="Watch clipboard for links",
                    variable=watch_var).pack(anchor="w", pady=2)
    start_var = tk.BooleanVar(value=bool(cfg.get("start_minimized", False)))
    ttk.Checkbutton(sec_opt, text="Start minimized",
                    variable=start_var).pack(anchor="w", pady=2)
    tray_var = tk.BooleanVar(value=bool(cfg.get("tray_mode", False)))
    ttk.Checkbutton(sec_opt, text="Keep in the system tray when closed",
                    variable=tray_var).pack(anchor="w", pady=2)
    size_var = tk.BooleanVar(value=bool(cfg.get("size_estimates", True)))
    ttk.Checkbutton(sec_opt, text="Estimate sizes before downloading",
                    variable=size_var).pack(anchor="w", pady=2)
    torrent_var = tk.BooleanVar(value=bool(cfg.get("torrent_prompt", True)))
    ttk.Checkbutton(sec_opt, text="Ask to create a .torrent after downloads",
                    variable=torrent_var).pack(anchor="w", pady=2)
    beta_var = tk.BooleanVar(value=bool(cfg.get("beta_updates", False)))
    ttk.Checkbutton(sec_opt, text="Get beta updates",
                    variable=beta_var).pack(anchor="w", pady=2)
    extras_var = tk.BooleanVar(value=bool(cfg.get("use_extras", True)))
    ttk.Checkbutton(sec_opt, text="Use optional extra tools when installed",
                    variable=extras_var).pack(anchor="w", pady=2)
    wdrow = ttk.Frame(sec_opt)
    wdrow.pack(fill="x", pady=(4, 0))
    ttk.Label(wdrow, text="When downloads finish").pack(side="left")
    wd_choices, sleep_word = _when_done_choices()
    wd_var = tk.StringVar(value=_when_done_shown(cfg.get("when_done"), sleep_word))
    ttk.Combobox(wdrow, textvariable=wd_var, width=max(12, len(sleep_word) + 1),
                 state="readonly", values=wd_choices).pack(side="left", padx=(8, 0))
    srow = ttk.Frame(sec_opt)
    srow.pack(fill="x", pady=(4, 0))
    ttk.Label(srow, text="Text size").pack(side="left")
    scales = [("Small (85%)", 0.85), ("Normal (100%)", 1.0),
              ("Large (125%)", 1.25), ("Extra large (150%)", 1.5)]
    scale_map = {lab: val for lab, val in scales}
    try:
        cur_scale = float(cfg.get("ui_scale") or 1.0)
    except (TypeError, ValueError):
        cur_scale = 1.0
    cur_lab = min(scales, key=lambda kv: abs(kv[1] - cur_scale))[0]
    scale_var = tk.StringVar(value=cur_lab)
    ttk.Combobox(srow, textvariable=scale_var, width=18, state="readonly",
                 values=[lab for lab, _ in scales]).pack(side="left", padx=(8, 0))

    sec_extra = ttk.LabelFrame(frm, text="Shortcut and advanced", padding=(10, 6, 10, 10))
    sec_extra.pack(fill="x", pady=(0, 10))

    def make_shortcut():
        res = simple.create_desktop_shortcut()
        if res.get("ok"):
            messagebox.showinfo("FTA", "Desktop shortcut created.", parent=win)
        else:
            messagebox.showerror("FTA", "Couldn't create shortcut: %s"
                                 % res.get("error", "unknown error"), parent=win)
    ttk.Button(sec_extra, text="Create desktop shortcut",
               command=make_shortcut).pack(side="left")

    def advanced():
        win.destroy()
        settings_dialog(root, on_saved=on_saved, simple=False)
    ttk.Button(sec_extra, text="Advanced settings...",
               command=advanced).pack(side="right")

    def restore_defaults():
        d = config.DEFAULTS
        dir_var.set(str(d.get("download_dir") or config.downloads_dir()))
        qual_var.set(qlabels.get(str(d.get("quality_preference") or "best"),
                                 "Best available"))
        theme_var.set(theme.LABELS.get(str(d.get("theme") or "dark").lower(), "Dark"))
        audio_var.set(bool(d.get("audio_only", False)))
        sub_mode_pref[0] = str(d.get("subtitle_mode") or "embed")
        subs_var.set(sub_mode_pref[0] != "none")
        watch_var.set(bool(d.get("watch_clipboard", True)))
        start_var.set(bool(d.get("start_minimized", False)))
        tray_var.set(bool(d.get("tray_mode", False)))
        size_var.set(bool(d.get("size_estimates", True)))
        torrent_var.set(bool(d.get("torrent_prompt", True)))
        beta_var.set(bool(d.get("beta_updates", False)))
        extras_var.set(bool(d.get("use_extras", True)))
        wd_var.set(_when_done_shown(d.get("when_done"), sleep_word))
        scale_var.set(scales[1][0])

    def save():
        new = {
            "download_dir": dir_var.get().strip(),
            "quality_preference": qrev.get(qual_var.get(), "best"),
            "theme": (theme_var.get() or "Dark").strip().lower(),
            "audio_only": bool(audio_var.get()),
            "subtitle_mode": ("embed" if sub_mode_pref[0] == "none" else sub_mode_pref[0])
                              if subs_var.get() else "none",
            "watch_clipboard": bool(watch_var.get()),
            "start_minimized": bool(start_var.get()),
            "tray_mode": bool(tray_var.get()),
            "size_estimates": bool(size_var.get()),
            "torrent_prompt": bool(torrent_var.get()),
            "beta_updates": bool(beta_var.get()),
            "use_extras": bool(extras_var.get()),
            "when_done": _when_done_stored(wd_var.get(), sleep_word),
            "ui_scale": scale_map.get(scale_var.get(), 1.0),
        }
        try:
            config.save_settings(new)
        except Exception as ex:
            messagebox.showerror("FTA", "Couldn't save settings: %s" % ex, parent=win)
            return
        if on_saved:
            try:
                on_saved()
            except Exception:
                pass
        win.destroy()

    ttk.Button(btns, text="Restore defaults", command=restore_defaults).pack(side="left")
    ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="right")
    ttk.Button(btns, text="Save", style="Accent.TButton", command=save).pack(side="right", padx=6)


def device_dialog(root):
    """Device setup: choose a .wvd file or paste its base64 text."""
    from .. import keyserver
    win = tk.Toplevel(root)
    win.title("Set up device file")
    win.geometry("600x440")
    win.configure(bg=theme.col("bg"))
    win.transient(root)
    bind_escape(win)
    frm = ttk.Frame(win, padding=12)
    frm.pack(fill="both", expand=True)
    ttk.Label(frm, text="Option 1: choose a .wvd device file", ).pack(anchor="w")
    ttk.Label(frm, text="Option 2: paste the device as base64 text (the .wvd bytes encoded)",
              ).pack(anchor="w", pady=(10, 2))
    txt = tk.Text(frm, height=8, **theme.text_kw(),
                  relief="flat", wrap="word")
    txt.pack(fill="both", expand=True, pady=(0, 6))
    ks = keyserver.status()
    remote_var = tk.BooleanVar(value=ks["enabled"])
    ttk.Checkbutton(
        frm, variable=remote_var,
        text="Opt-in: use the third-party hosted CDM service (%s) when no device "
             "file is installed. Challenge and license data are sent to that "
             "external service; your cookies stay local."
             % (ks["url"] or "hosted CDM"),
        command=lambda: config.save_settings({"remote_cdm": bool(remote_var.get())}),
    ).pack(anchor="w", pady=(2, 0))

    def save_b64():
        content = txt.get("1.0", "end").strip()
        if not content:
            messagebox.showerror("FTA", "Paste base64 device text first.", parent=win)
            return
        ok, msg = keys.install_device_base64(content)
        if ok:
            messagebox.showinfo("FTA", msg, parent=win)
            win.destroy()
        else:
            messagebox.showerror("FTA", msg, parent=win)

    def pick_file():
        p = filedialog.askopenfilename(
            title="Choose a device file (.wvd)",
            filetypes=[("Device files", "*.wvd"), ("All files", "*.*")], parent=win)
        if not p:
            return
        ok, msg = keys.install_device(p)
        if ok:
            messagebox.showinfo("FTA", msg, parent=win)
            win.destroy()
        else:
            messagebox.showerror("FTA", msg, parent=win)

    btns = ttk.Frame(frm)
    btns.pack(fill="x")
    ttk.Button(btns, text="Choose .wvd file...", command=pick_file).pack(side="left")
    ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="right")
    ttk.Button(btns, text="Save base64", style="Accent.TButton",
               command=save_b64).pack(side="right", padx=6)


def keys_dialog(root):
    """Saved content keys: a known KID:KEY decrypts a protected stream with no
    device file and no license exchange."""
    win = tk.Toplevel(root)
    win.title("Content keys")
    win.geometry("640x420")
    win.configure(bg=theme.col("bg"))
    win.transient(root)
    bind_escape(win)
    frm = ttk.Frame(win, padding=12)
    frm.pack(fill="both", expand=True)
    ttk.Label(frm, text="Saved keys (KID:KEY) - used before any license exchange",
              ).pack(anchor="w")
    cols = ("kid", "key")
    tv = ttk.Treeview(frm, columns=cols, show="headings", height=10)
    tv.heading("kid", text="Key id (KID)")
    tv.heading("key", text="Key")
    tv.column("kid", width=280, anchor="w")
    tv.column("key", width=300, anchor="w")
    tv.pack(fill="both", expand=True, pady=(6, 6))

    def refresh():
        for iid in tv.get_children():
            tv.delete(iid)
        for r in keys.list_manual_keys():
            tv.insert("", "end", values=(r["kid"], r["key"]))

    row = ttk.Frame(frm)
    row.pack(fill="x")
    ent_var = tk.StringVar()
    ent = ttk.Entry(row, textvariable=ent_var)
    ent.pack(side="left", fill="x", expand=True)

    def do_add():
        s = ent_var.get().strip()
        if not s:
            messagebox.showerror("FTA", "Paste a KID:KEY pair first.", parent=win)
            return
        try:
            ok, msg = keys.add_manual_key(s)
        except Exception as ex:
            ok, msg = False, "Couldn't save that key: %s" % ex
        if ok:
            ent_var.set("")
            refresh()
        else:
            messagebox.showerror("FTA", msg, parent=win)

    def do_remove():
        sel = tv.selection()
        if not sel:
            messagebox.showerror("FTA", "Select a key to remove.", parent=win)
            return
        kid = tv.item(sel[0], "values")[0]
        try:
            keys.remove_manual_key(kid)
        except Exception as ex:
            messagebox.showerror("FTA", "Couldn't remove that key: %s" % ex, parent=win)
            return
        refresh()

    ent.bind("<Return>", lambda _e: do_add())
    btns = ttk.Frame(frm)
    btns.pack(fill="x", pady=(6, 0))
    ttk.Button(btns, text="Add key", command=do_add).pack(side="left")
    ttk.Button(btns, text="Remove selected", command=do_remove).pack(side="left", padx=(6, 0))
    ttk.Button(btns, text="Close", command=win.destroy).pack(side="right")
    refresh()


def settings_dialog(root, on_saved=None, simple=None):
    """Settings dialog: compact simple view by default, or the full advanced view."""
    if simple is None:
        simple = bool(config.settings().get("simple_mode", True))
    if simple:
        return _simple_settings_dialog(root, on_saved)
    """All main settings, grouped in sections (scrollable body, fixed footer)."""
    win = tk.Toplevel(root)
    win.title("Settings")
    win.geometry("620x720")
    win.minsize(540, 440)
    win.configure(bg=theme.col("bg"))
    win.transient(root)
    from .. import bootstrap
    cfg = dict(config.settings())
    btns = ttk.Frame(win, padding=(14, 8, 14, 12))
    btns.pack(side="bottom", fill="x")   # packed first: always visible
    body = ttk.Frame(win)
    body.pack(side="top", fill="both", expand=True)
    canvas = tk.Canvas(body, bg=theme.col("bg"), highlightthickness=0, bd=0)
    vsb = ttk.Scrollbar(body, orient="vertical", command=canvas.yview)
    canvas.configure(yscrollcommand=vsb.set)
    vsb.pack(side="right", fill="y")
    canvas.pack(side="left", fill="both", expand=True)
    frm = ttk.Frame(canvas, padding=14)
    cwin = canvas.create_window((0, 0), window=frm, anchor="nw")

    def _fit(_e=None):
        try:
            canvas.configure(scrollregion=canvas.bbox("all"))
        except Exception:
            pass
    frm.bind("<Configure>", _fit)
    canvas.bind("<Configure>", lambda e: canvas.itemconfigure(cwin, width=e.width))
    # bind on the toplevel so the wheel works over every child widget, not just
    # the canvas background
    win.bind("<MouseWheel>", lambda e: canvas.yview_scroll(
        -1 if getattr(e, "delta", 0) > 0 else 1, "units"))

    def section(title):
        box = ttk.LabelFrame(frm, text=title, padding=(10, 4, 10, 8))
        box.pack(fill="x", pady=(0, 10))
        return box

    # ---- Downloads ----
    sec_dl = section("Downloads")
    ttk.Label(sec_dl, text="Save downloads to").pack(anchor="w")
    row = ttk.Frame(sec_dl)
    row.pack(fill="x", pady=(2, 8))
    dir_var = tk.StringVar(value=str(cfg.get("download_dir") or config.downloads_dir()))
    ttk.Entry(row, textvariable=dir_var).pack(side="left", fill="x", expand=True)

    def browse():
        d = filedialog.askdirectory(initialdir=dir_var.get() or str(config.downloads_dir()))
        if d:
            dir_var.set(d)
    ttk.Button(row, text="Browse...", command=browse).pack(side="left", padx=(6, 0))

    row2 = ttk.Frame(sec_dl)
    row2.pack(fill="x")
    ttk.Label(row2, text="Parallel downloads").pack(side="left")
    conv_var = tk.StringVar(value=str(cfg.get("max_concurrent") or 2))
    ttk.Combobox(row2, textvariable=conv_var, values=["1", "2", "3", "4"],
                 width=4, state="readonly").pack(side="left", padx=(8, 0))
    ttk.Label(row2, text="(applies immediately)",
              style="Muted.TLabel").pack(side="left", padx=(8, 0))
    ttk.Label(row2, text="Appearance").pack(side="left", padx=(18, 0))
    theme_var = tk.StringVar(value=theme.LABELS.get(
        str(cfg.get("theme") or "dark").lower(), "Dark"))
    ttk.Combobox(row2, textvariable=theme_var,
                 values=[theme.LABELS[n] for n in theme.NAMES],
                 width=8, state="readonly").pack(side="left", padx=(8, 0))

    row_net = ttk.Frame(sec_dl)
    row_net.pack(fill="x", pady=(8, 0))
    ttk.Label(row_net, text="Bandwidth limit").pack(side="left")
    rate_var = tk.StringVar(value=str(cfg.get("bandwidth_limit_kbps") or 0))
    ttk.Entry(row_net, textvariable=rate_var, width=7).pack(side="left", padx=(8, 0))
    ttk.Label(row_net, text="KB/s (0 = unlimited; yt-dlp downloads only)",
              style="Muted.TLabel").pack(side="left", padx=(6, 0))
    ttk.Label(row_net, text="Auto-retry failed").pack(side="left", padx=(14, 0))
    retry_var = tk.StringVar(value=str(cfg.get("auto_retry") or 0))
    ttk.Combobox(row_net, textvariable=retry_var, width=3, state="readonly",
                 values=["0", "1", "2", "3"]).pack(side="left", padx=(8, 0))
    ttk.Label(row_net, text="times", style="Muted.TLabel").pack(side="left", padx=(4, 0))

    # ---- Quality and tracks ----
    sec_q = section("Quality and tracks")
    row_q = ttk.Frame(sec_q)
    row_q.pack(fill="x", pady=(0, 8))
    ttk.Label(row_q, text="Quality").pack(side="left")
    qual_var = tk.StringVar(value=str(cfg.get("quality_preference") or "best"))
    ttk.Combobox(row_q, textvariable=qual_var, width=7, state="readonly",
                 values=["best", "2160p", "1080p", "720p", "480p"]).pack(
        side="left", padx=(8, 0))
    ttk.Label(row_q, text="Container").pack(side="left", padx=(16, 0))
    cont_var = tk.StringVar(value=str(cfg.get("container_preference") or "auto"))
    ttk.Combobox(row_q, textvariable=cont_var, width=6, state="readonly",
                 values=["auto", "mp4", "mkv"]).pack(side="left", padx=(8, 0))
    ttk.Label(row_q, text="Audio format").pack(side="left", padx=(16, 0))
    afmt_var = tk.StringVar(value=str(cfg.get("audio_format") or "mp3"))
    ttk.Combobox(row_q, textvariable=afmt_var, width=7, state="readonly",
                 values=["mp3", "m4a", "flac", "opus", "vorbis", "wav"]).pack(
        side="left", padx=(8, 0))

    row_q2 = ttk.Frame(sec_q)
    row_q2.pack(fill="x", pady=(0, 8))
    ttk.Label(row_q2, text="Audio track").pack(side="left")
    acodec_var = tk.StringVar(value=str(cfg.get("audio_codec") or "auto"))
    ttk.Combobox(row_q2, textvariable=acodec_var, width=7, state="readonly",
                 values=["auto", "ec-3", "ac-3", "aac", "opus"]).pack(
        side="left", padx=(8, 0))
    ttk.Label(row_q2, text="Audio language").pack(side="left", padx=(14, 0))
    alang_var = tk.StringVar(value=str(cfg.get("audio_language") or ""))
    ttk.Entry(row_q2, textvariable=alang_var, width=6).pack(side="left", padx=(8, 0))
    ttk.Label(row_q2, text="Subtitles").pack(side="left", padx=(14, 0))
    smode_var = tk.StringVar(value=str(cfg.get("subtitle_mode") or "embed"))
    ttk.Combobox(row_q2, textvariable=smode_var, width=6, state="readonly",
                 values=["embed", "srt", "none"]).pack(side="left", padx=(8, 0))
    ttk.Label(row_q2, text="Threads").pack(side="left", padx=(14, 0))
    thr_var = tk.StringVar(value=str(cfg.get("download_threads") or 4))
    ttk.Combobox(row_q2, textvariable=thr_var, width=4, state="readonly",
                 values=["1", "2", "4", "8", "16"]).pack(side="left", padx=(8, 0))

    row_sub = ttk.Frame(sec_q)
    row_sub.pack(fill="x")
    ttk.Label(row_sub, text="Subtitle languages").pack(side="left")
    subs_var = tk.StringVar(value=str(cfg.get("subtitle_langs") or "en.*,en"))
    ttk.Entry(row_sub, textvariable=subs_var, width=16).pack(side="left", padx=(8, 0))
    ttk.Label(row_sub, text="e.g. en.*,en or en,fr",
              style="Muted.TLabel").pack(side="left", padx=(8, 0))

    # ---- Library ----
    sec_lib = section("Library")
    row_lib = ttk.Frame(sec_lib)
    row_lib.pack(fill="x", pady=(0, 6))
    ttk.Label(row_lib, text="Folder layout").pack(side="left")
    layout_var = tk.StringVar(value=str(cfg.get("library_layout") or "flat"))
    ttk.Combobox(row_lib, textvariable=layout_var, width=9, state="readonly",
                 values=["flat", "plex", "jellyfin", "kodi"]).pack(side="left", padx=(8, 0))
    ttk.Label(row_lib, text="flat = one folder; plex/jellyfin/kodi = Show/Season folders",
              style="Muted.TLabel").pack(side="left", padx=(8, 0))

    # ---- yt-dlp and extra tools ----
    sec_yt = section("yt-dlp and extra tools")
    row_yt = ttk.Frame(sec_yt)
    row_yt.pack(fill="x", pady=(0, 6))
    ttk.Label(row_yt, text="Impersonate").pack(side="left")
    imp_var = tk.StringVar(value=str(cfg.get("ytdlp_impersonate") or ""))
    ttk.Entry(row_yt, textvariable=imp_var, width=14).pack(side="left", padx=(6, 0))
    ttk.Label(row_yt, text="X-Forwarded-For").pack(side="left", padx=(12, 0))
    xff_var = tk.StringVar(value=str(cfg.get("ytdlp_xff") or ""))
    ttk.Entry(row_yt, textvariable=xff_var, width=10).pack(side="left", padx=(6, 0))
    ttk.Label(row_yt, text="Downloader").pack(side="left", padx=(12, 0))
    dl_var = tk.StringVar(value=str(cfg.get("ytdlp_downloader") or ""))
    ttk.Combobox(row_yt, textvariable=dl_var, values=["", "aria2c"], width=8,
                 state="readonly").pack(side="left", padx=(6, 0))
    row_yt2 = ttk.Frame(sec_yt)
    row_yt2.pack(fill="x", pady=(0, 6))
    ttk.Label(row_yt2, text="Extractor args").pack(side="left")
    eargs_var = tk.StringVar(value=str(cfg.get("ytdlp_extractor_args") or ""))
    ttk.Entry(row_yt2, textvariable=eargs_var).pack(
        side="left", fill="x", expand=True, padx=(6, 0))
    row_yt3 = ttk.Frame(sec_yt)
    row_yt3.pack(fill="x", pady=(0, 6))
    ttk.Label(row_yt3, text="Cookies from browser").pack(side="left")
    cb_var = tk.StringVar(value=str(cfg.get("ytdlp_cookies_from_browser") or ""))
    ttk.Entry(row_yt3, textvariable=cb_var, width=14).pack(side="left", padx=(6, 0))
    ttk.Label(row_yt3, text="(explicit only, e.g. chrome; blank = off)",
              style="Muted.TLabel").pack(side="left", padx=(6, 0))
    extras_status_var = tk.StringVar(value="")

    def refresh_extras_status():
        try:
            opt = bootstrap.check_optional_tools()
        except Exception:
            opt = {}
        extras_status_var.set("  ".join(
            "%s: %s" % (k, "OK" if v else "missing") for k, v in opt.items()))

    def install_extras_now():
        extras_btn.state(["disabled"])
        extras_status_var.set("installing optional extras...")

        def done(ok, val):
            try:
                extras_btn.state(["!disabled"])
            except Exception:
                pass
            refresh_extras_status()
        _run_bg(win, lambda: bootstrap.ensure_extras(quiet=True), done)

    row_yt4 = ttk.Frame(sec_yt)
    row_yt4.pack(fill="x")
    extras_btn = ttk.Button(row_yt4, text="Install optional extras",
                            command=install_extras_now)
    extras_btn.pack(side="left")
    ttk.Label(row_yt4, textvariable=extras_status_var,
              style="Muted.TLabel").pack(side="left", padx=(8, 0))
    refresh_extras_status()

    # ---- Behavior ----
    sec_beh = section("Behavior")
    sched_var = tk.BooleanVar(value=bool(cfg.get("schedule_enabled", False)))
    ttk.Checkbutton(sec_beh, text="Off-peak taping: once a day at",
                    variable=sched_var).pack(anchor="w", pady=(6, 0))
    row3 = ttk.Frame(sec_beh)
    row3.pack(fill="x", pady=(2, 0))
    ttk.Label(row3, text="Hour (24h)").pack(side="left")
    raw_hour = cfg.get("schedule_hour")
    try:
        hour_val = int(3 if raw_hour in (None, "") else raw_hour)
    except (TypeError, ValueError):
        hour_val = 3
    if not 0 <= hour_val <= 23:
        hour_val = 3
    hour_var = tk.StringVar(value="%02d" % hour_val)
    ttk.Combobox(row3, textvariable=hour_var, width=3, state="readonly",
                 values=["%02d" % h for h in range(24)]).pack(side="left", padx=(6, 0))
    ttk.Label(row3, text="(checks watchlists and feeds once at that time)",
              style="Muted.TLabel").pack(side="left", padx=(6, 0))
    row_watch = ttk.Frame(sec_beh)
    row_watch.pack(fill="x", pady=(4, 0))
    ttk.Label(row_watch, text="Auto-check watchlists and feeds every").pack(side="left")
    raw_watch = cfg.get("watch_interval_minutes")
    try:
        watch_val = int(240 if raw_watch in (None, "") else raw_watch)
    except (TypeError, ValueError):
        watch_val = 240
    watch_var = tk.StringVar(value=str(watch_val))
    ttk.Combobox(row_watch, textvariable=watch_var, width=5, state="readonly",
                 values=["30", "60", "120", "240", "480", "720"]).pack(side="left", padx=(6, 0))
    ttk.Label(row_watch, text="minutes while the queue is idle",
              style="Muted.TLabel").pack(side="left", padx=(6, 0))

    # ---- Post-download command ----
    sec_hook = section("Post-download command")
    ttk.Label(sec_hook, text="Optional command run for each finished file; "
              "placeholders: {file} {title} {service}",
              style="Muted.TLabel").pack(anchor="w")
    hook_var = tk.StringVar(value=str(cfg.get("post_hook") or ""))
    ttk.Entry(sec_hook, textvariable=hook_var).pack(fill="x", pady=(4, 0))

    # checkboxes grouped by section
    lib_flags = [
        ("episode_naming", "Name files 'Show S01E02 - Title' when the episode is known"),
        ("write_nfo", "Write a Kodi/Jellyfin .nfo file beside each video"),
        ("write_sidecar", "Write an archive sidecar (<file>.fta.json) with size and SHA-256"),
        ("archive_metadata", "Save metadata JSON, thumbnail, and embedded tags"),
        ("archive_mode", "Archive mode: also save the source page snapshot"),
    ]
    beh_flags = [
        ("audio_only", "Audio only (extract audio in the chosen format)"),
        ("watch_clipboard", "Watch the clipboard: fill copied links into the link box"),
        ("tray_mode", "Keep FTA in the system tray: closing the window hides it and downloads continue"),
        ("use_free_relays", "Use free public relays for region-locked services (third-party proxies, opt-in)"),
        ("notify_sound", "Play a sound when the queue finishes"),
        ("notify_flash", "Flash the taskbar button when downloads finish"),
        ("keep_awake", "Keep this PC awake while downloading or recording"),
        ("check_updates", "Check GitHub once a day for a newer FTA release (offers one-click install)"),
        ("beta_updates", "Get beta updates: also offer GitHub pre-releases when checking for an update"),
        ("size_estimates", "Estimate each queued download's size before downloading (a quick lookup, nothing downloaded)"),
        ("torrent_prompt", "Ask to create a .torrent after each successful download (local file only; no uploading or seeding)"),
        ("tools_autoupdate", "Weekly background update check for helper tools (ffmpeg, N_m3u8DL-RE)"),
        ("use_extras", "Use optional extra tools when installed (Streamlink, Lux, aria2c, Deno fallbacks)"),
    ]
    vars_ = {}
    for group, items in ((sec_lib, lib_flags), (sec_beh, beh_flags)):
        for key, label in items:
            v = tk.BooleanVar(value=bool(cfg.get(key, config.DEFAULTS.get(key, False))))
            vars_[key] = v
            ttk.Checkbutton(group, text=label, variable=v).pack(anchor="w", pady=2)
    ask_eps = tk.BooleanVar(value=bool(cfg.get("ask_episodes", True)))
    ttk.Checkbutton(sec_beh, text="Ask which episodes to queue for show and playlist links",
                    variable=ask_eps).pack(anchor="w", pady=(6, 0))
    row_wd = ttk.Frame(sec_beh)
    row_wd.pack(fill="x", pady=(6, 0))
    ttk.Label(row_wd, text="When the queue is done").pack(side="left")
    wd_choices, sleep_word = _when_done_choices()
    wd_var = tk.StringVar(value=_when_done_shown(cfg.get("when_done"), sleep_word))
    ttk.Combobox(row_wd, textvariable=wd_var, width=max(12, len(sleep_word) + 1),
                 state="readonly", values=wd_choices).pack(side="left", padx=(8, 0))
    ttk.Label(row_wd, text="(a 60-second countdown lets you cancel)",
              style="Muted.TLabel").pack(side="left", padx=(6, 0))
    simple_var = tk.BooleanVar(value=bool(cfg.get("simple_mode", True)))
    ttk.Checkbutton(sec_beh, text="Simple mode (default; hide advanced tools until needed)",
                    variable=simple_var).pack(anchor="w", pady=(6, 0))
    start_var = tk.BooleanVar(value=bool(cfg.get("start_minimized", False)))
    ttk.Checkbutton(sec_beh, text="Start minimized",
                    variable=start_var).pack(anchor="w", pady=2)
    row_scale = ttk.Frame(sec_beh)
    row_scale.pack(fill="x", pady=(4, 0))
    ttk.Label(row_scale, text="Text size").pack(side="left")
    scale_values = ["0.85", "1.0", "1.25", "1.5", "1.75"]
    scale_var = tk.StringVar(value=str(cfg.get("ui_scale") or 1.0))
    ttk.Combobox(row_scale, textvariable=scale_var, width=5, state="readonly",
                 values=scale_values).pack(side="left", padx=(8, 0))
    ttk.Label(row_scale, text="(1.0 = normal; 1.25 = large)",
              style="Muted.TLabel").pack(side="left", padx=(6, 0))

    def restore_defaults():
        d = config.DEFAULTS
        dir_var.set(str(d.get("download_dir") or config.downloads_dir()))
        conv_var.set(str(d.get("max_concurrent") or 2))
        theme_var.set(theme.LABELS.get(str(d.get("theme") or "dark").lower(), "Dark"))
        layout_var.set(str(d.get("library_layout") or "flat"))
        subs_var.set(str(d.get("subtitle_langs") or "en.*,en"))
        qual_var.set(str(d.get("quality_preference") or "best"))
        cont_var.set(str(d.get("container_preference") or "auto"))
        afmt_var.set(str(d.get("audio_format") or "mp3"))
        acodec_var.set(str(d.get("audio_codec") or "auto"))
        alang_var.set(str(d.get("audio_language") or ""))
        smode_var.set(str(d.get("subtitle_mode") or "embed"))
        thr_var.set(str(d.get("download_threads") or 4))
        hook_var.set(str(d.get("post_hook") or ""))
        imp_var.set(str(d.get("ytdlp_impersonate") or ""))
        xff_var.set(str(d.get("ytdlp_xff") or ""))
        dl_var.set(str(d.get("ytdlp_downloader") or ""))
        eargs_var.set(str(d.get("ytdlp_extractor_args") or ""))
        cb_var.set(str(d.get("ytdlp_cookies_from_browser") or ""))
        sched_var.set(bool(d.get("schedule_enabled", False)))
        hour_var.set(str(d.get("schedule_hour", 3)).zfill(2))
        watch_var.set(str(d.get("watch_interval_minutes", 240)))
        rate_var.set(str(d.get("bandwidth_limit_kbps") or 0))
        retry_var.set(str(d.get("auto_retry") or 0))
        ask_eps.set(bool(d.get("ask_episodes", True)))
        wd_var.set(_when_done_shown(d.get("when_done"), sleep_word))
        simple_var.set(bool(d.get("simple_mode", True)))
        start_var.set(bool(d.get("start_minimized", False)))
        scale_var.set(str(d.get("ui_scale") or 1.0))
        for k, v in vars_.items():
            v.set(bool(d.get(k, False)))

    def _int_or(var, default=0):
        try:
            return max(0, int(str(var.get()).strip() or default))
        except (TypeError, ValueError):
            return default

    def save():
        hour_saved = _int_or(hour_var, 3)
        if hour_saved > 23:
            hour_saved = 3
        watch_saved = _int_or(watch_var, 240) or 240
        conv_saved = _int_or(conv_var, 2) or 2
        threads_saved = _int_or(thr_var, 4) or 4
        new = {"download_dir": dir_var.get().strip(),
               "max_concurrent": conv_saved,
               "theme": (theme_var.get() or "Dark").strip().lower(),
               "library_layout": layout_var.get() or "flat",
               "subtitle_langs": subs_var.get().strip() or "en.*,en",
               "quality_preference": qual_var.get() or "best",
               "container_preference": "" if cont_var.get() == "auto" else cont_var.get(),
               "audio_format": afmt_var.get() or "mp3",
               "audio_codec": "" if acodec_var.get() == "auto" else acodec_var.get(),
               "audio_language": alang_var.get().strip(),
               "subtitle_mode": smode_var.get() or "embed",
               "download_threads": threads_saved,
               "bandwidth_limit_kbps": _int_or(rate_var, 0),
               "auto_retry": _int_or(retry_var, 0),
               "ask_episodes": bool(ask_eps.get()),
               "when_done": _when_done_stored(wd_var.get(), sleep_word),
               "simple_mode": bool(simple_var.get()),
               "start_minimized": bool(start_var.get()),
               "post_hook": hook_var.get().strip(),
               "ytdlp_impersonate": imp_var.get().strip(),
               "ytdlp_xff": xff_var.get().strip(),
               "ytdlp_downloader": dl_var.get().strip(),
               "ytdlp_extractor_args": eargs_var.get().strip(),
               "ytdlp_cookies_from_browser": cb_var.get().strip(),
               "schedule_enabled": bool(sched_var.get()),
               "schedule_hour": hour_saved,
               "watch_interval_minutes": watch_saved}
        try:
            new["ui_scale"] = max(0.75, min(2.0, float(scale_var.get() or 1.0)))
        except (TypeError, ValueError):
            new["ui_scale"] = 1.0
        for k, v in vars_.items():
            new[k] = bool(v.get())
        try:
            config.save_settings(new)
        except Exception as ex:
            messagebox.showerror("FTA", "Couldn't save settings: %s" % ex, parent=win)
            return
        if on_saved:
            try:
                on_saved()
            except Exception:
                pass
        win.destroy()

    ttk.Button(btns, text="Restore defaults", command=restore_defaults).pack(side="left")
    ttk.Button(btns, text="Cancel", command=win.destroy).pack(side="right")
    ttk.Button(btns, text="Save", style="Accent.TButton", command=save).pack(side="right", padx=6)
    bind_escape(win)


def episode_picker_dialog(root, plan):
    """Pick which episodes of a resolved show/playlist to queue.

    Modal on purpose: the queue worker waits for the answer. Returns the list
    of chosen episode entries (a subset of plan.extra["episodes"]), or []
    when the window is closed/canceled (nothing is queued).
    """
    entries = [(e.get("url") if isinstance(e, dict) else e) for e in
               (plan.extra.get("episodes") or [])]
    rows = []
    for i, e in enumerate(plan.extra.get("episodes") or []):
        u = entries[i]
        if not u:
            continue
        title = (e.get("title") if isinstance(e, dict) else "") or str(u)
        rows.append((title, str(u), e))
    win = tk.Toplevel(root)
    win.title("Choose episodes")
    win.geometry("680x460")
    win.configure(bg=theme.col("bg"))
    win.transient(root)
    chosen = []

    frm = ttk.Frame(win, padding=12)
    frm.pack(fill="both", expand=True)
    ttk.Label(frm, text="%s - %d episodes" % (plan.title or "Show", len(rows)),
              ).pack(anchor="w")
    ttk.Label(frm, text="Click rows to select (Ctrl/Shift for ranges), then Queue selected.",
              style="Muted.TLabel").pack(anchor="w")

    cols = ("title", "url")
    tree = ttk.Treeview(frm, columns=cols, show="headings", height=14,
                        selectmode="extended")
    for c, w, t in (("title", 330, "Episode"), ("url", 260, "Link")):
        tree.heading(c, text=t, anchor="w")
        tree.column(c, width=w, anchor="w", stretch=(c == "title"))
    tree.pack(side="left", fill="both", expand=True, pady=(6, 0))
    sb = ttk.Scrollbar(frm, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=sb.set)
    sb.pack(side="left", fill="y", pady=(6, 0))
    for i, (title, u, _e) in enumerate(rows, 1):
        tree.insert("", "end", iid=str(i - 1), values=(title, u))
    tree.selection_set([str(i) for i in range(len(rows))])  # all on by default

    def _chosen_rows():
        return [rows[int(i)] for i in tree.selection() if i.isdigit()
                and int(i) < len(rows)]

    def finish(rows_picked):
        nonlocal chosen
        chosen = [r[2] for r in rows_picked]
        try:
            win.grab_release()
        except Exception:
            pass
        win.destroy()

    btns = ttk.Frame(frm)
    btns.pack(fill="x", pady=(8, 0))
    ttk.Button(btns, text="Select all",
               command=lambda: tree.selection_set(
                   [str(i) for i in range(len(rows))])).pack(side="left")
    ttk.Button(btns, text="Clear",
               command=lambda: tree.selection_set([])).pack(side="left", padx=(6, 0))
    ttk.Button(btns, text="Invert", command=lambda: tree.selection_set(
        [str(i) for i in range(len(rows)) if str(i) not in tree.selection()]
    )).pack(side="left", padx=(6, 0))
    ttk.Button(btns, text="Cancel",
               command=lambda: finish([])).pack(side="right")
    ttk.Button(btns, text="Queue selected", style="Accent.TButton",
               command=lambda: finish(_chosen_rows())).pack(side="right", padx=(0, 6))
    win.protocol("WM_DELETE_WINDOW", lambda: finish([]))
    bind_escape(win, lambda: finish([]))
    win.grab_set()
    root.wait_window(win)
    return chosen


def watchlist_dialog(root, url_provider=None, queue=None):
    """Watchlists: follow show pages, FTA queues new episodes as they appear."""
    from .. import watch
    win = tk.Toplevel(root)
    win.title("Watchlists")
    win.geometry("640x430")
    win.configure(bg=theme.col("bg"))
    win.transient(root)
    bind_escape(win)
    frm = ttk.Frame(win, padding=12)
    frm.pack(fill="both", expand=True)

    cols = ("title", "eps", "service")
    tree = ttk.Treeview(frm, columns=cols, show="headings", height=12)
    for c, w, t in (("title", 300, "Show"), ("eps", 90, "Episodes"),
                    ("service", 150, "Service")):
        tree.heading(c, text=t, anchor="w")
        tree.column(c, width=w, anchor="w", stretch=(c == "title"))
    tree.pack(side="left", fill="both", expand=True)
    sb = ttk.Scrollbar(frm, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=sb.set)
    sb.pack(side="left", fill="y")
    empty_hint = ttk.Label(
        tree, text="Nothing yet - paste a show link in the omnibox, then click "
                   "\"Add the omnibox link\".",
        style="Muted.TLabel", justify="center")

    def refresh():
        for iid in tree.get_children():
            tree.delete(iid)
        rows = watch.load()
        for it in rows:
            tree.insert("", "end", iid=it["id"], values=(
                it.get("title") or it["url"],
                len(it.get("episodes") or []),
                it.get("service_name") or it.get("service") or ""))
        if rows:
            empty_hint.place_forget()
        else:
            empty_hint.place(relx=0.5, rely=0.45, anchor="center")
    refresh()

    btns = ttk.Frame(win, padding=(12, 0, 12, 12))
    btns.pack(fill="x")

    def add_url():
        url = (url_provider() or "").strip() if url_provider else ""
        if not url:
            messagebox.showinfo("Watchlists", "Paste a show page link in the omnibox first.",
                                parent=win)
            return
        backlog = bool(backlog_var.get())
        btn_add.state(["disabled"])

        def work():
            return watch.add(url, backlog=backlog, log=config.log("watch"))

        def done(ok, item):
            btn_add.state(["!disabled"])
            if not ok:
                messagebox.showerror("Watchlists",
                                     "Couldn't read that show page:\n%s" % item, parent=win)
                return
            refresh()
            messagebox.showinfo("Watchlists",
                                "Watching %s\n%d episode(s) on record\nnew ones will be "
                                "queued when you check" % (
                                    item["title"], len(item["episodes"])), parent=win)
        _run_bg(win, work, done)

    def remove_sel():
        sel = tree.selection()
        if not sel:
            return
        for iid in sel:
            watch.remove(iid)
        refresh()

    def check_now():
        btn_check.state(["disabled"])

        def done(ok, res):
            btn_check.state(["!disabled"])
            if not ok:
                messagebox.showerror("Watchlists", "Check failed: %s" % res, parent=win)
                return
            refresh()
            new = sum(r.get("new", 0) for r in res if r.get("ok"))
            fails = sum(1 for r in res if not r.get("ok"))
            messagebox.showinfo("Watchlists", "%d watched show(s) checked\n%d new episode(s)%s"
                                % (len(res), new,
                                   "\n%d failed (see log)" % fails if fails else ""),
                                parent=win)
        _run_bg(win, lambda: watch.check_all(queue=queue, log=config.log("watch")), done)

    backlog_var = tk.BooleanVar(value=False)
    ttk.Checkbutton(btns, text="include back catalog", variable=backlog_var).pack(
        side="left", padx=(8, 0))
    btn_add = ttk.Button(btns, text="Add the omnibox link", command=add_url)
    btn_add.pack(side="left")
    ttk.Button(btns, text="Remove selected", command=remove_sel).pack(side="left", padx=(8, 0))
    btn_check = ttk.Button(btns, text="Check now", command=check_now)
    btn_check.pack(side="left", padx=(8, 0))
    ttk.Label(btns, text="new episodes are queued automatically",
              style="Muted.TLabel").pack(side="right")


def subscription_dialog(root, url_provider=None, queue=None):
    """Subscriptions: RSS/Atom/podcast feeds and playlist/channel links.
    New entries are queued automatically up to each subscription's newest-N."""
    from .. import subscriptions
    win = tk.Toplevel(root)
    win.title("Subscriptions")
    win.geometry("760x460")
    win.configure(bg=theme.col("bg"))
    win.transient(root)
    bind_escape(win)
    frm = ttk.Frame(win, padding=12)
    frm.pack(fill="both", expand=True)

    cols = ("title", "seen", "newest", "keep", "url")
    tree = ttk.Treeview(frm, columns=cols, show="headings", height=12)
    for c, w, t in (("title", 230, "Feed / playlist"), ("seen", 60, "Seen"),
                    ("newest", 60, "Newest"), ("keep", 60, "Keep"),
                    ("url", 320, "Source")):
        tree.heading(c, text=t, anchor="w")
        tree.column(c, width=w, anchor="w", stretch=(c in ("title", "url")))
    tree.pack(side="left", fill="both", expand=True)
    sb = ttk.Scrollbar(frm, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=sb.set)
    sb.pack(side="left", fill="y")
    empty_hint = ttk.Label(
        tree, text="Nothing yet - paste a feed, podcast or playlist link in the "
                   "omnibox, then click \"Add the omnibox link\".",
        style="Muted.TLabel", justify="center")

    def refresh():
        for iid in tree.get_children():
            tree.delete(iid)
        rows = subscriptions.load()
        for it in rows:
            tree.insert("", "end", iid=it["id"], values=(
                it.get("title") or it["url"],
                len(it.get("seen") or []),
                it.get("limit") if it.get("limit") else "all",
                it.get("keep_latest") or "-",
                it.get("url") or ""))
        if rows:
            empty_hint.place_forget()
        else:
            empty_hint.place(relx=0.5, rely=0.45, anchor="center")
    refresh()

    opts = ttk.Frame(win, padding=(12, 0, 12, 4))
    opts.pack(fill="x")
    ttk.Label(opts, text="Newest per check").pack(side="left")
    limit_var = tk.StringVar(value="1")
    ttk.Entry(opts, textvariable=limit_var, width=4).pack(side="left", padx=(4, 0))
    ttk.Label(opts, text="Keep latest").pack(side="left", padx=(10, 0))
    keep_var = tk.StringVar(value="0")
    ttk.Entry(opts, textvariable=keep_var, width=4).pack(side="left", padx=(4, 0))
    sub_audio_var = tk.BooleanVar(value=False)
    ttk.Checkbutton(opts, text="Audio only", variable=sub_audio_var).pack(
        side="left", padx=(10, 0))
    ttk.Label(opts, text="(0 = all / unlimited)", style="Muted.TLabel").pack(side="right")

    btns = ttk.Frame(win, padding=(12, 0, 12, 12))
    btns.pack(fill="x")

    def add_url():
        url = (url_provider() or "").strip() if url_provider else ""
        if not url:
            messagebox.showinfo("Subscriptions",
                                "Paste a feed, podcast or playlist link in the omnibox first.",
                                parent=win)
            return
        try:
            limit = max(0, int(str(limit_var.get()).strip() or "0"))
            keep = max(0, int(str(keep_var.get()).strip() or "0"))
        except ValueError:
            messagebox.showerror(
                "Subscriptions",
                "Newest per check and Keep latest must be whole numbers (0 = all / unlimited).",
                parent=win)
            return
        audio_only = bool(sub_audio_var.get())
        btn_add.state(["disabled"])

        def work():
            return subscriptions.add(
                url, limit=limit, keep_latest=keep,
                audio_only=audio_only, log=config.log("sub"))

        def done(ok, item):
            btn_add.state(["!disabled"])
            if not ok:
                messagebox.showerror("Subscriptions", "Couldn't read that feed:\n%s" % item,
                                     parent=win)
                return
            refresh()
            messagebox.showinfo("Subscriptions",
                                "Subscribed to %s\nnew entries will be queued when checked."
                                % item.get("title"), parent=win)
        _run_bg(win, work, done)

    def import_opml():
        p = filedialog.askopenfilename(
            title="Import OPML subscriptions",
            filetypes=[("OPML files", "*.opml *.xml"), ("All files", "*.*")])
        if not p:
            return
        try:
            res = subscriptions.import_opml(p, log=config.log("sub"))
        except Exception as ex:
            messagebox.showerror("Subscriptions", "Import failed:\n%s" % ex, parent=win)
            return
        refresh()
        messagebox.showinfo("Subscriptions",
                            "imported %d subscription(s), %d already present%s"
                            % (len(res["added"]), res["skipped"],
                               "\n%d failed" % len(res["failed"]) if res["failed"] else ""),
                            parent=win)

    def remove_sel():
        sel = tree.selection()
        if not sel:
            return
        for iid in sel:
            subscriptions.remove(iid)
        refresh()

    def check_now():
        btn_check.state(["disabled"])

        def done(ok, res):
            btn_check.state(["!disabled"])
            if not ok:
                messagebox.showerror("Subscriptions", "Check failed: %s" % res, parent=win)
                return
            refresh()
            new = sum(r.get("new", 0) for r in res if r.get("ok"))
            fails = sum(1 for r in res if not r.get("ok"))
            messagebox.showinfo("Subscriptions",
                                "%d subscription(s) checked\n%d new item(s) queued%s"
                                % (len(res), new,
                                   "\n%d failed (see log)" % fails if fails else ""),
                                parent=win)
        _run_bg(win, lambda: subscriptions.check_all(queue=queue, log=config.log("sub")), done)

    btn_add = ttk.Button(btns, text="Add the omnibox link", command=add_url)
    btn_add.pack(side="left")
    ttk.Button(btns, text="Import OPML...", command=import_opml).pack(side="left", padx=(8, 0))
    ttk.Button(btns, text="Remove selected", command=remove_sel).pack(side="left", padx=(8, 0))
    btn_check = ttk.Button(btns, text="Check now", command=check_now)
    btn_check.pack(side="left", padx=(8, 0))
    ttk.Label(btns, text="new entries are queued automatically",
              style="Muted.TLabel").pack(side="right")


def dvr_dialog(root, url_provider=None, queue=None):
    """Scheduled live recordings (DVR): add one-off/recurring jobs, list, cancel."""
    from .. import dvr
    win = tk.Toplevel(root)
    win.title("Scheduled recordings (DVR)")
    win.geometry("820x500")
    win.configure(bg=theme.col("bg"))
    win.transient(root)
    bind_escape(win)
    frm = ttk.Frame(win, padding=12)
    frm.pack(fill="both", expand=True)

    form = ttk.Frame(frm)
    form.pack(fill="x", pady=(0, 8))
    ttk.Label(form, text="Channel URL").grid(row=0, column=0, sticky="w")
    url_var = tk.StringVar(value=(url_provider() or "") if url_provider else "")
    ttk.Entry(form, textvariable=url_var, width=52).grid(row=0, column=1, columnspan=5,
                                                         sticky="we", padx=(6, 0))
    ttk.Label(form, text="Start").grid(row=1, column=0, sticky="w", pady=(4, 0))
    import time as _time
    at_var = tk.StringVar(value=_time.strftime("%Y-%m-%d %H:%M",
                                               _time.localtime(_time.time() + 300)))
    ttk.Entry(form, textvariable=at_var, width=20).grid(row=1, column=1, sticky="w",
                                                        padx=(6, 0), pady=(4, 0))
    ttk.Label(form, text="Minutes").grid(row=1, column=2, sticky="e", pady=(4, 0))
    dur_var = tk.StringVar(value="60")
    ttk.Entry(form, textvariable=dur_var, width=6).grid(row=1, column=3, sticky="w",
                                                        padx=(4, 0), pady=(4, 0))
    ttk.Label(form, text="Recur").grid(row=1, column=4, sticky="e", pady=(4, 0))
    recur_var = tk.StringVar(value="once")
    ttk.Combobox(form, textvariable=recur_var, width=9, state="readonly",
                 values=["once", "daily", "weekly", "weekdays"]).grid(
        row=1, column=5, sticky="w", padx=(4, 0), pady=(4, 0))
    ttk.Label(form, text="Pad start/end (s)").grid(row=2, column=0, sticky="w", pady=(4, 0))
    pad_s = tk.StringVar(value="0")
    pad_e = tk.StringVar(value="0")
    pad_row = ttk.Frame(form)
    pad_row.grid(row=2, column=1, sticky="w", padx=(6, 0), pady=(4, 0))
    ttk.Entry(pad_row, textvariable=pad_s, width=6).pack(side="left")
    ttk.Label(pad_row, text="/").pack(side="left", padx=3)
    ttk.Entry(pad_row, textvariable=pad_e, width=6).pack(side="left")
    ttk.Label(form, text="Times are local; use fta dvr channels to list live channels.",
              style="Muted.TLabel").grid(row=2, column=2, columnspan=4, sticky="w",
                                         pady=(4, 0))
    form.columnconfigure(1, weight=1)

    cols = ("when", "title", "service", "status", "recur", "duration", "url")
    tree = ttk.Treeview(frm, columns=cols, show="headings", height=12, selectmode="extended")
    for c, w, t in (("when", 125, "Start"), ("title", 180, "Title"),
                    ("service", 70, "Service"), ("status", 75, "Status"),
                    ("recur", 65, "Recur"), ("duration", 65, "Secs"),
                    ("url", 220, "URL")):
        tree.heading(c, text=t, anchor="w")
        tree.column(c, width=w, anchor="w", stretch=(c in ("title", "url")))
    tree.pack(fill="both", expand=True)
    sb = ttk.Scrollbar(frm, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=sb.set)
    sb.pack(side="right", fill="y")

    def refresh():
        for iid in tree.get_children():
            tree.delete(iid)
        for it in dvr.load():
            if not isinstance(it, dict) or not it.get("id"):
                continue
            try:
                start_at = int(it.get("start_at") or 0)
            except (TypeError, ValueError):
                start_at = 0
            try:
                duration = int(it.get("duration") or 0)
            except (TypeError, ValueError):
                duration = 0
            when = _time.strftime("%Y-%m-%d %H:%M",
                                  _time.localtime(start_at))
            tree.insert("", "end", iid=str(it["id"]), values=(
                when, it.get("title") or "", it.get("service") or "",
                it.get("status") or "", it.get("recur") or "once",
                duration, it.get("url") or ""))
    refresh()

    def add_job(at_value=None):
        url = (url_var.get() or "").strip()
        if not url:
            messagebox.showinfo("DVR", "Enter or paste a live channel URL first.", parent=win)
            return
        try:
            mins = float(str(dur_var.get() or "60").strip())
            if mins <= 0:
                raise ValueError
        except ValueError:
            messagebox.showerror("DVR", "Minutes must be a positive number.", parent=win)
            return
        try:
            try:
                pad_start = int(str(pad_s.get() or "0").strip() or "0")
                pad_end = int(str(pad_e.get() or "0").strip() or "0")
            except ValueError:
                raise ValueError
            if pad_start < 0 or pad_end < 0:
                raise ValueError
        except ValueError:
            messagebox.showerror(
                "DVR", "Pad start/end must be whole seconds (0 or more).", parent=win)
            return
        try:
            at = at_value or at_var.get().strip()
            rec = "" if at_value == "now" else recur_var.get().strip()
            job = dvr.add(url, at, duration=int(mins * 60),
                          pad_start=pad_start, pad_end=pad_end,
                          recur="" if rec == "once" else rec,
                          log=config.log("dvr"))
        except Exception as ex:
            messagebox.showerror("DVR", "Couldn't schedule that recording:\n%s" % ex,
                                 parent=win)
            return
        refresh()
        messagebox.showinfo("DVR", "scheduled %s at %s" % (
            job.get("title"), _time.strftime("%Y-%m-%d %H:%M",
                                             _time.localtime(job["start_at"]))),
                            parent=win)

    def remove_sel():
        for iid in tree.selection():
            dvr.remove(iid)
        refresh()

    def cancel_sel():
        for iid in tree.selection():
            dvr.cancel(iid)
        refresh()

    def channels_btn():
        btn_channels.state(["disabled"])

        def show_channels(ok, rows):
            btn_channels.state(["!disabled"])
            if not ok:
                messagebox.showerror("DVR", "Couldn't read live channels:\n%s" % rows,
                                     parent=win)
                return
            cw = tk.Toplevel(win)
            cw.title("Live channels (double-click to use)")
            cw.geometry("680x420")
            cw.configure(bg=theme.col("bg"))
            cw.transient(win)
            bind_escape(cw)
            ct = ttk.Treeview(cw, columns=("svc", "title", "url"), show="headings")
            for c, w, t in (("svc", 80, "Service"), ("title", 240, "Channel"),
                            ("url", 330, "URL")):
                ct.heading(c, text=t, anchor="w")
                ct.column(c, width=w, anchor="w", stretch=(c == "title"))
            for r in rows:
                ct.insert("", "end", values=(r["service_name"], r["title"], r["url"]))
            ct.pack(fill="both", expand=True, padx=8, pady=8)

            def pick(_e=None):
                sel = ct.selection()
                if sel:
                    vals = ct.item(sel[0], "values")
                    if len(vals) >= 3:
                        url_var.set(vals[2])
                cw.destroy()
            ct.bind("<Double-1>", pick)
            ttk.Button(cw, text="Close", command=cw.destroy).pack(pady=(0, 8))
        _run_bg(win, lambda: dvr.channels(log=config.log("dvr")), show_channels)

    btns = ttk.Frame(win, padding=(12, 0, 12, 12))
    btns.pack(fill="x")
    ttk.Button(btns, text="Add scheduled recording", style="Accent.TButton",
               command=lambda: add_job()).pack(side="left")
    ttk.Button(btns, text="Record now", command=lambda: add_job("now")).pack(side="left", padx=(8, 0))
    btn_channels = ttk.Button(btns, text="Live channels...", command=channels_btn)
    btn_channels.pack(side="left", padx=(8, 0))
    ttk.Button(btns, text="Cancel selected", command=cancel_sel).pack(side="left", padx=(8, 0))
    ttk.Button(btns, text="Remove selected", command=remove_sel).pack(side="left", padx=(8, 0))
    ttk.Label(btns, text="due recordings start automatically", style="Muted.TLabel").pack(side="right")


def torrent_dialog(root, path, on_created=None, on_closed=None):
    """Create a local .torrent file for one downloaded file or folder."""
    from .. import torrent as torrent_mod
    from ..sizes import size_text
    src = Path(path)
    win = tk.Toplevel(root)
    win.title("Create .torrent")
    win.geometry("680x580")
    win.configure(bg=theme.col("bg"))
    win.transient(root)
    state = {"closed": False}

    def close():
        if state["closed"]:
            return
        state["closed"] = True
        try:
            win.destroy()
        except Exception:
            pass
        if on_closed:
            try:
                on_closed()
            except Exception:
                pass

    win.protocol("WM_DELETE_WINDOW", close)
    bind_escape(win, close)
    frm = ttk.Frame(win, padding=12)
    frm.pack(fill="both", expand=True)

    ttk.Label(frm, text="Create a .torrent file", style="Head.TLabel").pack(anchor="w")
    ttk.Label(
        frm,
        text="Only share content you own or have permission to distribute. "
             "FTA creates a local .torrent file only - it does not upload, seed, "
             "open ports, or contact trackers.",
        style="Muted.TLabel", justify="left", wraplength=620).pack(anchor="w", pady=(4, 10))

    try:
        if src.is_dir():
            size = sum(p.stat().st_size for p in src.rglob("*") if p.is_file())
            kind = "Folder"
        else:
            size = src.stat().st_size
            kind = "File"
        source_text = "%s: %s (%s)" % (kind, src.name, size_text(size))
    except OSError as ex:
        source_text = "Source: %s (%s)" % (src, ex)
    ttk.Label(frm, text=source_text, wraplength=620).pack(anchor="w")

    out_row = ttk.Frame(frm)
    out_row.pack(fill="x", pady=(10, 0))
    ttk.Label(out_row, text="Save as").pack(side="left")
    out_var = tk.StringVar(value=str(torrent_mod.default_torrent_path(src)))
    out_entry = ttk.Entry(out_row, textvariable=out_var)
    out_entry.pack(side="left", fill="x", expand=True, padx=(6, 0))

    def browse():
        current = Path(out_var.get().strip() or torrent_mod.default_torrent_path(src))
        picked = filedialog.asksaveasfilename(
            title="Save .torrent as", defaultextension=".torrent",
            initialdir=str(current.parent), initialfile=current.name,
            filetypes=[("Torrent files", "*.torrent"), ("All files", "*.*")],
            parent=win)
        if picked:
            out_var.set(picked)

    ttk.Button(out_row, text="Browse...", command=browse).pack(side="left", padx=(6, 0))

    ttk.Label(frm, text="Trackers (optional; one URL per line; leave blank for DHT/PEX)").pack(
        anchor="w", pady=(12, 0))
    trackers = tk.Text(frm, height=4, wrap="word", **theme.text_kw(),
                       relief="flat", font=("Consolas", 9), padx=4, pady=3)
    trackers.pack(fill="x", pady=(4, 0))

    comment_row = ttk.Frame(frm)
    comment_row.pack(fill="x", pady=(10, 0))
    ttk.Label(comment_row, text="Comment").pack(side="left")
    comment_var = tk.StringVar()
    ttk.Entry(comment_row, textvariable=comment_var).pack(
        side="left", fill="x", expand=True, padx=(6, 0))

    priv_var = tk.BooleanVar(value=False)
    ttk.Checkbutton(frm, text="Private torrent (disable DHT and peer exchange)",
                    variable=priv_var).pack(anchor="w", pady=(8, 0))

    status = ttk.Label(frm, text="", style="Muted.TLabel", wraplength=620)
    status.pack(anchor="w", pady=(10, 0))

    def create():
        out = out_var.get().strip()
        if not out:
            messagebox.showwarning("Create .torrent", "Choose a filename for the .torrent file.",
                                   parent=win)
            return
        text = trackers.get("1.0", "end").strip()
        try:
            torrent_mod.parse_trackers(text)
        except ValueError as ex:
            messagebox.showerror("Create .torrent", str(ex), parent=win)
            return
        btn_create.state(["disabled"])
        status.configure(text="Hashing file(s) and creating .torrent...")

        def done(ok, res):
            if not ok:
                btn_create.state(["!disabled"])
                status.configure(text="Couldn't create .torrent")
                messagebox.showerror("Create .torrent",
                                     "Couldn't create the torrent:\n%s" % str(res)[:500],
                                     parent=win)
                return
            status.configure(text="Created: %s" % res.get("path", out))
            if on_created:
                try:
                    on_created(res)
                except Exception:
                    pass
            messagebox.showinfo(
                "FTA",
                "Created torrent:\n%s\n\nInfo hash: %s" % (
                    res.get("path", out), res.get("info_hash", "")),
                parent=win)
            close()

        _run_bg(win, lambda: torrent_mod.create_torrent(
            src, output=out, trackers=text, comment=comment_var.get(),
            private=bool(priv_var.get())), done)

    btns = ttk.Frame(frm)
    btns.pack(fill="x", pady=(14, 0))
    btn_create = ttk.Button(btns, text="Create .torrent", style="Accent.TButton",
                            command=create)
    btn_create.pack(side="left")
    ttk.Button(btns, text="Cancel", command=close).pack(side="right")


def discover_dialog(root, query="", region="", queue=None):
    """Plex-style cross-service search: titles plus every provider carrying them."""
    from .. import discovery
    win = tk.Toplevel(root)
    win.title("Find a show or movie")
    win.geometry("900x640")
    win.configure(bg=theme.col("bg"))
    win.transient(root)
    bind_escape(win)
    frm = ttk.Frame(win, padding=12)
    frm.pack(fill="both", expand=True)

    top = ttk.Frame(frm)
    top.pack(fill="x", pady=(0, 8))
    ttk.Label(top, text="Title").pack(side="left")
    q_var = tk.StringVar(value=query or "")
    ent = ttk.Entry(top, textvariable=q_var, width=42)
    ent.pack(side="left", padx=(6, 0))
    ttk.Label(top, text="Region").pack(side="left", padx=(10, 0))
    reg_var = tk.StringVar(value=(region or "AU").upper())
    ttk.Combobox(top, textvariable=reg_var, width=5, state="readonly",
                 values=["AU", "NZ", "UK", "US", "CA"]).pack(side="left", padx=(4, 0))
    status = ttk.Label(top, text="", style="Muted.TLabel")
    status.pack(side="right")

    cols = ("title", "year", "kind", "available")
    tree = ttk.Treeview(frm, columns=cols, show="headings", height=9)
    for c, w, t in (("title", 260, "Title"), ("year", 60, "Year"),
                    ("kind", 80, "Type"), ("available", 420, "Available on")):
        tree.heading(c, text=t, anchor="w")
        tree.column(c, width=w, anchor="w", stretch=(c in ("title", "available")))
    tree.pack(fill="x")
    detail = tk.Text(frm, height=11, **theme.text_kw(),
                     relief="flat", wrap="word", font=("Consolas", 9), state="disabled",
                     padx=6, pady=4)
    detail.pack(fill="both", expand=True, pady=(8, 0))

    source_bar = ttk.Frame(frm)
    source_bar.pack(fill="x", pady=(6, 0))
    ttk.Label(source_bar, text="Source").pack(side="left")
    source_var = tk.StringVar()
    source_box = ttk.Combobox(source_bar, textvariable=source_var, state="readonly",
                              width=58, values=[])
    source_box.pack(side="left", padx=(6, 0))
    btn_queue_source = ttk.Button(source_bar, text="Queue selected source",
                                  command=lambda: queue_source())
    btn_queue_source.pack(side="left", padx=(6, 0))
    btn_open_source = ttk.Button(source_bar, text="Open source",
                                 command=lambda: open_source())
    btn_open_source.pack(side="left", padx=(4, 0))
    if queue is None:
        btn_queue_source.state(["disabled"])

    local_bar = ttk.Frame(frm)
    local_bar.pack(fill="x", pady=(6, 0))
    ttk.Label(local_bar, text="Local match").pack(side="left")
    local_var = tk.StringVar()
    local_box = ttk.Combobox(local_bar, textvariable=local_var, state="readonly",
                             width=54, values=[])
    local_box.pack(side="left", padx=(6, 0))
    local_map = {}

    current = {"res": None, "rows": [], "sources": {}}

    def selected_row():
        sel = tree.selection()
        if not sel:
            return None
        try:
            idx = int(sel[0])
        except ValueError:
            return None
        rows = current.get("rows") or []
        return rows[idx] if 0 <= idx < len(rows) else None

    def source_selected():
        return current["sources"].get(source_var.get()) or {}

    def update_source_buttons():
        src = source_selected()
        url = str(src.get("url") or "")
        if url:
            btn_open_source.state(["!disabled"])
        else:
            btn_open_source.state(["disabled"])
        if queue is not None and url and src.get("queueable"):
            btn_queue_source.state(["!disabled"])
        else:
            btn_queue_source.state(["disabled"])

    def queue_source():
        src = source_selected()
        url = str(src.get("url") or "")
        if not url:
            status.configure(text="no source selected")
            return
        if queue is None:
            status.configure(text="download queue unavailable")
            return
        if not src.get("queueable"):
            status.configure(text="%s isn't an FTA-downloadable source - use Open source" % (
                src.get("name") or "that service"))
            return
        try:
            queue.add(url)
            status.configure(text="queued from %s: %s" % (
                src.get("name") or "service", url[:60]))
        except Exception as ex:
            status.configure(text="queue failed: %s" % str(ex)[:60])

    def open_source():
        src = source_selected()
        url = str(src.get("url") or "")
        if not url:
            status.configure(text="no source selected")
            return
        import webbrowser
        webbrowser.open(url)
        status.configure(text="opened %s" % (src.get("name") or url[:60]))

    def open_justwatch():
        row = selected_row()
        url = ""
        if row:
            data = row.get("data") or {}
            url = str(data.get("justwatch_url") or "")
        if not url:
            url = "https://www.justwatch.com/au/search?q=" + quote(q_var.get().strip())
        import webbrowser
        webbrowser.open(url)
        status.configure(text="opened JustWatch")

    def queue_local():
        url = local_map.get(local_var.get()) or ""
        if not url:
            status.configure(text="no local match selected")
            return
        if queue is None:
            status.configure(text="download queue unavailable")
            return
        try:
            queue.add(url)
            status.configure(text="queued: %s" % url[:60])
        except Exception as ex:
            status.configure(text="queue failed: %s" % str(ex)[:60])

    def set_sources(sources):
        current["sources"] = {}
        labels = []
        for src in sources:
            url = str(src.get("url") or "")
            if not url:
                continue
            label = "%s [%s]%s" % (
                src.get("name") or "service",
                src.get("kind_label") or src.get("kind") or "",
                " - FTA queue" if src.get("queueable") else "")
            base = label
            n = 2
            while label in current["sources"]:
                label = "%s (%d)" % (base, n)
                n += 1
            current["sources"][label] = src
            labels.append(label)
        source_box["values"] = labels
        if labels:
            # Prefer the first FTA-downloadable source, otherwise the first offer.
            pick = labels[0]
            for label in labels:
                if current["sources"][label].get("queueable"):
                    pick = label
                    break
            source_var.set(pick)
        else:
            source_var.set("")
        update_source_buttons()

    def show_detail(_e=None):
        row = selected_row()
        if not row:
            set_sources([])
            return
        data = row.get("data") or {}
        lines = []
        sources = []
        if row.get("kind") == "availability":
            year = (" (%s)" % data["year"]) if data.get("year") else ""
            lines.append("%s%s - %s" % (data.get("title") or "?", year,
                                        data.get("object_type") or "Title"))
            if data.get("summary"):
                lines.append(data["summary"])
            lines.append("")
            lines.append("Available on:")
            providers = data.get("providers") or []
            if not providers:
                lines.append("  No streaming providers listed for this region.")
            for p in providers:
                tag = "  [FTA queue]" if p.get("queueable") else ""
                lines.append("  %s - %s%s" % (
                    p.get("name") or "?", p.get("kind_label") or "", tag))
                for o in p.get("offers") or []:
                    extra = " ".join(x for x in (o.get("label"), o.get("quality"),
                                                 o.get("price")) if x)
                    lines.append("      %s  %s" % (extra, o.get("url") or ""))
                if not p.get("offers") and p.get("url"):
                    lines.append("      " + p["url"])
                sources.append(p)
            if data.get("justwatch_url"):
                lines.append("")
                lines.append("More info: " + data["justwatch_url"])
        else:
            year = (" (%s)" % data["year"]) if data.get("year") else ""
            net = (" - " + data["network"]) if data.get("network") else ""
            lines.append("%s%s%s" % (data.get("name") or "?", year, net))
            if data.get("summary"):
                lines.append(data["summary"])
            if data.get("providers"):
                lines.append("")
                lines.append("Available on:")
                for p in data.get("providers") or []:
                    tag = "  [FTA queue]" if p.get("queueable") else ""
                    lines.append("  %s - %s%s" % (
                        p.get("name") or "?", p.get("kind_label") or "", tag))
                    sources.append(p)
            if data.get("services"):
                lines.append("")
                for svc in data.get("services") or []:
                    lines.append("service: %s (%s)  %s" % (
                        svc.get("name") or "", svc.get("id") or "",
                        svc.get("search_url") or ""))
                    if svc.get("search_url"):
                        sources.append({"name": svc.get("name") or svc.get("id"),
                                        "url": svc.get("search_url"),
                                        "kind_label": "search", "queueable": False})
        detail.configure(state="normal")
        detail.delete("1.0", "end")
        detail.insert("1.0", "\n".join(lines))
        detail.configure(state="disabled")
        set_sources(sources)

    def populate(res):
        current["res"] = res
        for iid in tree.get_children():
            tree.delete(iid)
        local_map.clear()
        local_labels = []
        for row in res.get("local") or []:
            u = str(row.get("url") or "")
            if not u:
                continue
            label = "[%s] %s" % (row.get("kind") or "local",
                                 row.get("title") or u)
            if label not in local_map:
                local_map[label] = u
                local_labels.append(label)
        local_box["values"] = local_labels
        local_var.set(local_labels[0] if local_labels else "")
        current["rows"] = []
        if res.get("error"):
            detail.configure(state="normal")
            detail.delete("1.0", "end")
            detail.insert("1.0", "Search failed: %s" % res["error"])
            detail.configure(state="disabled")
            set_sources([])
            return
        availability = res.get("availability") or []
        shows = res.get("shows") or []
        if availability:
            for a in availability:
                i = len(current["rows"])
                current["rows"].append({"kind": "availability", "data": a})
                providers = a.get("providers") or []
                names = [p.get("name") or "?" for p in providers]
                avail = ", ".join(names[:4])
                if len(names) > 4:
                    avail += " +%d more" % (len(names) - 4)
                tree.insert("", "end", iid=str(i), values=(
                    a.get("title") or "", a.get("year") or "",
                    a.get("object_type") or "", avail or "No providers listed"))
        else:
            for sh in shows:
                i = len(current["rows"])
                current["rows"].append({"kind": "show", "data": sh})
                svcs = ", ".join(s.get("name") or "?"
                                 for s in (sh.get("services") or []))
                tree.insert("", "end", iid=str(i), values=(
                    sh.get("name") or "", sh.get("year") or "",
                    sh.get("network") or "", svcs))
        if current["rows"]:
            tree.selection_set("0")
            show_detail()
        else:
            detail.configure(state="normal")
            detail.delete("1.0", "end")
            detail.insert("1.0", "No matches found.")
            detail.configure(state="disabled")
            set_sources([])

    tree.bind("<<TreeviewSelect>>", show_detail)
    tree.bind("<Double-1>", lambda _e: queue_source())
    source_box.bind("<<ComboboxSelected>>", lambda _e: update_source_buttons())

    search_seq = {"n": 0}

    def do_search(_e=None):
        q = q_var.get().strip()
        if not q:
            return
        search_seq["n"] += 1
        seq = search_seq["n"]
        status.configure(text="searching across services...")

        def work():
            try:
                return discovery.discover(
                    q, region=reg_var.get(),
                    fetch_availability=discovery.search_availability)
            except Exception as ex:
                return {"shows": [], "local": [], "search_links": [],
                        "availability": [], "error": str(ex)}

        def done(ok, res):
            if seq != search_seq["n"]:
                return  # a newer search already started; drop the stale reply
            if not ok:
                res = {"shows": [], "local": [], "search_links": [],
                       "availability": [], "error": str(res)}
            populate(res)
            if res.get("error"):
                status.configure(text="search failed")
            elif res.get("availability"):
                status.configure(text="%d title(s) across services" % len(res["availability"]))
            else:
                status.configure(text="%d result(s)" % len(res.get("shows") or []))
        _run_bg(win, work, done)

    ent.bind("<Return>", do_search)
    btns = ttk.Frame(frm)
    btns.pack(fill="x", pady=(8, 0))
    ttk.Button(btns, text="Search", style="Accent.TButton", command=do_search).pack(side="left")
    btn_local = ttk.Button(btns, text="Queue local match", command=queue_local)
    btn_local.pack(side="left", padx=(8, 0))
    if queue is None:
        btn_local.state(["disabled"])
    ttk.Button(btns, text="Open JustWatch", command=open_justwatch).pack(side="left", padx=(8, 0))
    ttk.Button(btns, text="Close", command=win.destroy).pack(side="right")
    ent.focus_set()
    if (query or "").strip():
        win.after(60, do_search)


def library_tools_dialog(root, on_changed=None):
    """Verify / Repair / Organize / Duplicates - the GUI path for library upkeep."""
    from .. import library
    win = tk.Toplevel(root)
    win.title("Library tools")
    win.geometry("680x460")
    win.configure(bg=theme.col("bg"))
    win.transient(root)
    bind_escape(win)
    frm = ttk.Frame(win, padding=12)
    frm.pack(fill="both", expand=True)
    ttk.Label(frm, text="Keep the library healthy: verify hashes, re-download "
                        "missing/corrupt files, sort into Plex/Jellyfin/Kodi "
                        "folders, or remove duplicate copies.",
              style="Muted.TLabel", wraplength=620, justify="left").pack(anchor="w")
    out = tk.Text(frm, height=16, **theme.text_kw(),
                  relief="flat", wrap="word", font=("Consolas", 9), state="disabled",
                  padx=6, pady=4)
    out.pack(fill="both", expand=True, pady=(8, 0))

    def log(text):
        out.configure(state="normal")
        out.insert("end", text + "\n")
        out.see("end")
        out.configure(state="disabled")

    def changed():
        if on_changed:
            try:
                on_changed()
            except Exception:
                pass

    def bg_run(btn, work, finish):
        """Disable |btn| while |work| runs off the Tk thread; hand its result
        to |finish| on the main thread."""
        btn.state(["disabled"])

        def done(ok, val):
            btn.state(["!disabled"])
            if not ok:
                log("error: %s" % val)
                return
            finish(val)
        _run_bg(win, work, done)

    def run_verify():
        def finish(r):
            for row in r["rows"]:
                if row["status"] != "ok":
                    log("%s: %s" % (row["status"], row["file"]))
            log("verified %d file(s): %d ok, %d missing, %d corrupt" % (
                r["checked"], r["ok"], r["missing"], r["corrupt"]))
        bg_run(btn_verify, library.verify, finish)

    def run_repair():
        def finish(res):
            for row in res["rows"]:
                if row["action"] == "failed":
                    log("failed: %s (%s)" % (row["file"], row.get("error", "")))
                elif row["action"] == "skipped":
                    log("skipped: %s (%s)" % (row["file"], row.get("error", "")))
                elif row["action"] == "repaired":
                    log("repaired: %s" % row["file"])
            log("repair: %d planned, %d repaired, %d failed, %d skipped" % (
                res["planned"], res["repaired"], res["failed"], res["skipped"]))
            changed()
        bg_run(btn_repair, library.repair, finish)

    def run_organize():
        cfg = config.settings()
        layout = str(cfg.get("library_layout") or "plex")
        if layout in ("", "flat", "none"):
            layout = "plex"

        def finish(res):
            for row in res["skipped"]:
                log("skipped: %s (%s)" % (row["file"], row.get("reason", "target exists")))
            for row in res["errors"]:
                log("error: %s (%s)" % (row["file"], row.get("error", "")))
            log("organize [%s]: %d moved, %d skipped, %d errors" % (
                layout, res["moved"], len(res["skipped"]), len(res["errors"])))
            changed()
        bg_run(btn_organize, lambda: library.organize(layout=layout), finish)

    def run_dupes():
        def finish(groups):
            if not groups:
                log("no duplicate files found")
                return
            for g in groups:
                log("duplicate group %s:" % g["sha256"][:16])
                for f in g["files"]:
                    log("  " + f)
            if messagebox.askyesno("Library tools", "Remove the extra copies and keep "
                                   "one of each duplicate group?", parent=win):
                def finish_rm(res):
                    for f in res["removed"]:
                        log("removed duplicate: " + f)
                    log("removed %d duplicate file(s)" % len(res["removed"]))
                    changed()
                bg_run(btn_dupes, library.remove_duplicates, finish_rm)
        bg_run(btn_dupes, library.find_duplicates, finish)

    btns = ttk.Frame(frm)
    btns.pack(fill="x", pady=(8, 0))
    btn_verify = ttk.Button(btns, text="Verify library", command=run_verify)
    btn_verify.pack(side="left")
    btn_repair = ttk.Button(btns, text="Repair missing/corrupt", command=run_repair)
    btn_repair.pack(side="left", padx=(6, 0))
    btn_organize = ttk.Button(btns, text="Organize into folders", command=run_organize)
    btn_organize.pack(side="left", padx=(6, 0))
    btn_dupes = ttk.Button(btns, text="Find/remove duplicates", command=run_dupes)
    btn_dupes.pack(side="left", padx=(6, 0))
    ttk.Button(btns, text="Close", command=win.destroy).pack(side="right")


def archive_dialog(root):
    """Internet Archive search and Wayback Machine lookup/download."""
    from .. import archiver
    win = tk.Toplevel(root)
    win.title("Archive search & Wayback")
    win.geometry("720x480")
    win.configure(bg=theme.col("bg"))
    win.transient(root)
    bind_escape(win)
    frm = ttk.Frame(win, padding=12)
    frm.pack(fill="both", expand=True)
    row = ttk.Frame(frm)
    row.pack(fill="x")
    ttk.Label(row, text="Search the Internet Archive").pack(side="left")
    q_var = tk.StringVar()
    ent = ttk.Entry(row, textvariable=q_var, width=40)
    ent.pack(side="left", padx=(6, 0))
    ttk.Label(row, text="Media").pack(side="left", padx=(8, 0))
    mt_var = tk.StringVar(value="")
    ttk.Combobox(row, textvariable=mt_var, width=10, state="readonly",
                 values=["", "movies", "audio", "texts"]).pack(side="left", padx=(4, 0))
    out = tk.Text(frm, height=18, **theme.text_kw(),
                  relief="flat", wrap="word", font=("Consolas", 9), state="disabled",
                  padx=6, pady=4)
    out.pack(fill="both", expand=True, pady=(8, 0))

    def log(text):
        out.configure(state="normal")
        out.insert("end", text + "\n")
        out.see("end")
        out.configure(state="disabled")

    def do_search(_e=None):
        q = q_var.get().strip()
        if not q:
            return
        log("searching archive.org: " + q)

        def work():
            try:
                return archiver.archive_search(q, rows=20, mediatype=mt_var.get())
            except Exception as ex:
                return {"error": str(ex)}

        def done(ok, docs):
            if not ok:
                log("search failed: %s" % docs)
                return
            if isinstance(docs, dict) and docs.get("error"):
                log("search failed: %s" % docs["error"])
                return
            if not docs:
                log("no items found")
                return
            for d in docs:
                log("%-42s %s" % ((d["title"] or d["identifier"])[:42], d["url"]))
            log("%d item(s) - paste a details URL into the omnibox to download" % len(docs))
        _run_bg(win, work, done)

    ent.bind("<Return>", do_search)

    def wayback():
        url = q_var.get().strip()
        if not url.startswith(("http://", "https://")):
            url = ""
        if not url:
            log("enter a URL (https://...) in the box above")
            return

        def done(ok, info):
            if not ok:
                log("Wayback lookup failed: %s" % info)
                return
            if not info:
                log("no Wayback snapshot found for " + url)
                return
            log("snapshot: " + info["url"])
            log("timestamp: %s  status: %s" % (info["timestamp"], info["status"]))
        _run_bg(win, lambda: archiver.wayback_lookup(url), done)

    btns = ttk.Frame(frm)
    btns.pack(fill="x", pady=(8, 0))
    ttk.Button(btns, text="Search", style="Accent.TButton",
               command=do_search).pack(side="left")
    ttk.Button(btns, text="Find Wayback snapshot", command=wayback).pack(side="left", padx=(8, 0))
    ttk.Button(btns, text="Close", command=win.destroy).pack(side="right")


def shortcuts_dialog(root):
    """Reference card for every keyboard shortcut and mouse gesture."""
    win = tk.Toplevel(root)
    win.title("Keyboard shortcuts")
    win.geometry("620x580")
    win.configure(bg=theme.col("bg"))
    win.transient(root)
    bind_escape(win)
    frm = ttk.Frame(win, padding=14)
    frm.pack(fill="both", expand=True)
    ttk.Label(frm, text="Keyboard shortcuts and mouse gestures", style="Head.TLabel").pack(
        anchor="w", pady=(0, 10))
    rows = [
        ("Ctrl+L", "Focus the link box"),
        ("Enter / Ctrl+Enter", "Fetch links in the link box"),
        ("Ctrl+V", "Paste a copied link (outside text boxes)"),
        ("Esc", "Clear the link box / close a dialog"),
        ("Ctrl+F", "Focus the current tab's filter (or the link box)"),
        ("Ctrl+1 … Ctrl+5", "Switch tabs: Home, Queue, Library, Services, Log"),
        ("F5", "Refresh Library and Services"),
        ("Delete", "Remove the selected queue item"),
        ("Enter / double-click", "Reveal the selected file in Explorer or open the service site"),
        ("Ctrl+C", "Copy the selected service link or library source link"),
        ("Ctrl+,", "Open Settings"),
        ("Ctrl+O", "Open the downloads folder"),
        ("Ctrl+Q", "Quit (asks when downloads are active)"),
        ("Close (X)", "In system-tray mode, hides FTA to the tray; downloads continue"),
        ("Tray icon", "Double-click to reopen; right-click to open, open downloads, check updates or quit"),
        ("F1", "Show this shortcut list"),
        ("Right-click", "Context menu: open, copy link, retry, cancel, remove"),
    ]
    grid = ttk.Frame(frm)
    grid.pack(fill="both", expand=True)
    for i, (shortcut, what) in enumerate(rows):
        ttk.Label(grid, text=shortcut, style="Key.TLabel").grid(
            row=i, column=0, sticky="w", padx=(0, 14), pady=3)
        ttk.Label(grid, text=what).grid(row=i, column=1, sticky="w", pady=3)
    grid.columnconfigure(1, weight=1)
    btns = ttk.Frame(frm)
    btns.pack(fill="x", pady=(10, 0))
    ttk.Button(btns, text="Close", style="Accent.TButton",
               command=win.destroy).pack(side="right")


def _skip_update_version(version):
    """Remember the release version the user chose to skip."""
    ver = str(version or "")
    try:
        config.save_settings({"skipped_version": ver})
    except Exception:
        pass
    return ver


def _install_app_update(root, info, rollback=False):
    """Download, verify, stage and start installing a release (or rollback)."""
    from .. import updater
    latest = str(info.get("version") or info.get("latest") or "?")
    win = tk.Toplevel(root)
    win.title("Updating FTA")
    win.transient(root)
    win.resizable(False, False)
    win.configure(bg=theme.col("bg"))
    frm = ttk.Frame(win, padding=14)
    frm.pack(fill="both", expand=True)
    ttk.Label(frm, text="Downloading and verifying FTA v%s..." % latest).pack(anchor="w")
    bar = ttk.Progressbar(frm, mode="indeterminate", length=360)
    bar.pack(fill="x", pady=(10, 0))
    bar.start(12)
    try:
        win.protocol("WM_DELETE_WINDOW", lambda: None)
    except Exception:
        pass

    def done(ok, val):
        try:
            bar.stop()
        except Exception:
            pass
        try:
            win.destroy()
        except Exception:
            pass
        if not ok:
            if rollback:
                msg = ("Couldn't install v%s:\n\n%s\n\nYou can download it from "
                       "the release page instead." % (latest, val))
            else:
                msg = "Couldn't install the update:\n%s" % val
            messagebox.showerror("FTA", msg, parent=root)
            return
        try:
            updater.start_installer(val)
        except Exception as ex:
            messagebox.showerror("FTA", "Couldn't start the update installer:\n%s"
                                 % ex, parent=root)
            return
        try:
            config.save_settings({
                "running_beta": bool(info.get("prerelease")),
                "skipped_version": "",
            })
        except Exception:
            pass
        app = getattr(root, "_fta_app", None)
        if app is not None and hasattr(app, "_exit_for_update"):
            root.after(100, app._exit_for_update)
        else:
            root.after(100, root.destroy)

    if rollback:
        work = lambda: updater.stage_update(info, rollback=True)
    else:
        work = lambda: updater.stage_update(info)
    _run_bg(win, work, done)


def _offer_update(root, res, force=False):
    """Offer one-click install of a newer release (portable zip builds)."""
    from .. import updater
    latest = str(res.get("latest") or "?")
    cur = str(res.get("current") or "")
    asset = updater.pick_update_asset(res)
    if not updater.can_self_update() or asset is None or root is None:
        msg = ("New FTA release available: v%s (you have %s)\n%s"
               % (latest, cur, res.get("url") or ""))
        if not updater.can_self_update():
            msg += ("\n\nOne-click install works for the portable zip release; "
                    "download the release zip to update this copy.")
        elif asset is None:
            msg += "\n\nThe release has no downloadable zip asset."
        messagebox.showinfo("FTA", msg, parent=root)
        return
    beta = bool(res.get("prerelease"))
    win = tk.Toplevel(root)
    win.title("Beta" if beta else "FTA v%s" % latest)
    win.transient(root)
    try:
        win.configure(bg=theme.col("bg"))
    except Exception:
        pass
    ttk.Label(win, text="FTA v%s is out%s - you have v%s."
              % (latest, " (a beta)" if beta else "", cur or VERSION),
              font=("Segoe UI", 11, "bold")).pack(anchor="w", padx=14, pady=(14, 6))
    notes = tk.Text(win, width=80, height=14, wrap="word", relief="flat")
    notes.insert("1.0", (res.get("notes") or "").replace("\r\n", "\n").strip()
                 or "(no notes)")
    notes.config(state="disabled")
    notes.pack(fill="both", expand=True, padx=14, pady=4)
    ttk.Label(win, wraplength=560, justify="left", text=(
        "Update now downloads it, closes FTA, puts the new files in this folder "
        "and starts it again. Your settings, cookies, device files, history and "
        "downloads are kept.")).pack(anchor="w", padx=14, pady=6)
    b = ttk.Frame(win)
    b.pack(fill="x", padx=14, pady=(4, 14))
    ttk.Button(b, text="Update now", style="Accent.TButton",
               command=lambda: (win.destroy(),
                                _install_app_update(root, res, rollback=False))).pack(side="left")

    def open_page():
        import webbrowser
        url = str(res.get("url") or "")
        if url:
            webbrowser.open(url)
    ttk.Button(b, text="Open the release page", command=open_page).pack(side="left", padx=6)
    ttk.Button(b, text="Later", command=win.destroy).pack(side="right")
    ttk.Button(b, text="Skip this version",
               command=lambda: (_skip_update_version(latest), win.destroy())).pack(
        side="right", padx=6)
    return win


def rollback_dialog(root, releases=None):
    """'Install a different version': pick a stable release to install.
    Releases below ROLLBACK_FLOOR are greyed out, the running version is
    marked 'this one'; installing uses the same verified update path."""
    if releases is not None:
        return _show_rollback_dialog(root, releases)
    from .. import updater

    def done(ok, val):
        if not ok:
            messagebox.showerror(
                "FTA", "Couldn't ask GitHub for the list of versions:\n\n%s" % val,
                parent=root)
            return
        _show_rollback_dialog(root, val)
    _run_bg(root, updater.rollback_releases, done)
    return None


def _show_rollback_dialog(root, releases):
    from .. import updater
    win = tk.Toplevel(root)
    win.title("Install a different version")
    win.transient(root)
    try:
        win.configure(bg=theme.col("bg"))
    except Exception:
        pass
    ttk.Label(win, text="Choose a version to install",
              font=("Segoe UI", 11, "bold")).pack(anchor="w", padx=14, pady=(14, 4))
    ttk.Label(win, wraplength=580, justify="left", text=(
        "Your settings, queue, history and downloads are kept. A copy of your "
        "settings is saved as settings.json.pre-rollback first. Versions before "
        "v%s can't be installed this way."
        % ".".join(str(x) for x in updater.ROLLBACK_FLOOR))).pack(
        anchor="w", padx=14, pady=4)
    by = {r["version"]: r for r in releases}
    tv = ttk.Treeview(win, columns=("version", "what"), show="headings",
                      selectmode="browse",
                      height=min(12, max(3, len(releases))))
    tv.heading("version", text="Version")
    tv.heading("what", text="")
    tv.column("version", width=130, anchor="w")
    tv.column("what", width=400, anchor="w")
    tv.tag_configure("off", foreground="#888")
    for r in releases:
        why = r.get("why") or ("this one" if r.get("current") else "")
        tv.insert("", "end", iid=r["version"], values=("v" + r["version"], why),
                  tags=() if r.get("selectable") else ("off",))
    tv.pack(fill="both", expand=True, padx=14, pady=4)
    note = tk.StringVar(value="")
    ttk.Label(win, textvariable=note, foreground="#888").pack(anchor="w", padx=14)
    b = ttk.Frame(win)
    b.pack(fill="x", padx=14, pady=(4, 14))
    install = ttk.Button(b, text="Install this version", state="disabled")

    def picked(*_a):
        sel = tv.selection()
        row = by.get(sel[0]) if sel else None
        ok = bool(row and row.get("selectable"))
        install.configure(state="normal" if ok else "disabled")
        if not row:
            note.set("")
        elif ok:
            note.set("Install v%s - settings, queue, history and downloads are kept."
                     % row["version"])
        elif row.get("current"):
            note.set("v%s is the version you're running already." % row["version"])
        else:
            note.set("v%s: %s" % (row["version"], row.get("why") or "can't be installed"))

    def go():
        sel = tv.selection()
        row = by.get(sel[0]) if sel else None
        if not row or not row.get("selectable"):
            return
        win.destroy()
        _install_app_update(root, row, rollback=True)

    install.configure(command=go)
    tv.bind("<<TreeviewSelect>>", picked)
    install.pack(side="left")
    ttk.Button(b, text="Cancel", command=win.destroy).pack(side="right")
    return win


def install_check_dialog(root, log_fn=None):
    """'Check the installation': look the install over and repair what's broken."""
    from .. import updater
    log = log_fn or config.log("selfcheck").info

    def done(ok, val):
        if not ok:
            messagebox.showerror("FTA", "The install check couldn't finish:\n%s" % val,
                                 parent=root)
            return
        if val:
            messagebox.showinfo("FTA", "Install check finished:\n\n%s" % "\n".join(val),
                                parent=root)
        else:
            messagebox.showinfo("FTA", "The installation looks complete (v%s)." % VERSION,
                                parent=root)
    _run_bg(root, lambda: updater.install_selfcheck(log=log), done)


def maintenance_dialog(root, log_path=None, on_restored=None):
    """Backup/restore, redacted log export, update check, app checkup."""
    which = (log_path or "").lower()
    if which == "backup":
        from .. import backup as backup_mod
        p = filedialog.asksaveasfilename(
            title="Back up FTA settings", defaultextension=".zip",
            initialfile="fta-backup.zip", filetypes=[("Zip files", "*.zip")])
        if not p:
            return

        def done(ok, res):
            if not ok:
                messagebox.showerror("FTA", "Backup failed: %s" % res, parent=root)
                return
            messagebox.showinfo("FTA", "Backup saved: %s\n%d file(s)" % (
                res["path"], len(res["files"])), parent=root)
        _run_bg(root, lambda: backup_mod.create_backup(p), done)
        return
    if which == "restore":
        from .. import backup as restore_mod
        p = filedialog.askopenfilename(
            title="Restore FTA settings backup",
            filetypes=[("Zip files", "*.zip"), ("All files", "*.*")])
        if not p:
            return
        if not messagebox.askyesno("FTA", "Restore settings/history from this "
                                   "backup? Cookies and CDM files are never touched.",
                                   parent=root):
            return

        def done(ok, res):
            if not ok:
                messagebox.showerror("FTA", "Restore failed: %s" % res, parent=root)
                return
            messagebox.showinfo("FTA", "Restored %d file(s)" % len(res["restored"]),
                                parent=root)
            if on_restored:
                try:
                    on_restored()
                except Exception:
                    pass
        _run_bg(root, lambda: restore_mod.restore_backup(p), done)
        return
    if which == "log":
        from .. import diagnostics

        def done(ok, res):
            if not ok:
                messagebox.showerror("FTA", "Log export failed: %s" % res, parent=root)
                return
            messagebox.showinfo("FTA", "Redacted log saved:\n%s" % res["path"], parent=root)
        _run_bg(root, diagnostics.export_logs, done)
        return
    if which == "update":
        from .. import updater

        def done(ok, res):
            if not ok:
                messagebox.showerror("FTA", "Couldn't check for updates:\n%s"
                                     % res, parent=root)
                return
            if not res.get("ok"):
                messagebox.showwarning("FTA", "Couldn't check for updates:\n%s"
                                       % (res.get("error") or "unavailable"), parent=root)
            elif res.get("update_available"):
                _offer_update(root, res)
            else:
                messagebox.showinfo("FTA", "FTA %s is up to date (latest: v%s)"
                                    % (res["current"], res["latest"]), parent=root)
        _run_bg(root, updater.check, done)
        return
    if which == "checkup":
        lines = []
        try:
            from .. import VERSION, engines, keys, licenses, relay, cookies
            import platform
            lines.append("FTA %s | Python %s | %s" % (
                VERSION, platform.python_version(), platform.system()))
            lines.append("home: %s" % config.install_dir())
            tool_txt = ", ".join("%s=%s" % (t, "ok" if engines.find_tool(t) else "MISSING")
                                 for t in ("yt-dlp", "ffmpeg", "ffprobe", "N_m3u8DL-RE"))
            lines.append("tools: " + tool_txt)
            kst = keys.status()
            rmt = kst.get("remote") or {}
            lines.append("key layer: %s | device: %s | hosted CDM: %s" % (
                "ready" if kst["ready"] else "waiting for a device file",
                kst["device"] or "not set",
                ("on (%s)" % rmt.get("url", "")) if rmt.get("enabled") else "off"))
            lines.append("relays: user=%d use_free=%s" % (
                len(relay.load_relays()),
                config.settings().get("use_free_relays", False)))
            lines.append("cookies: %d service session(s)" % len(cookies.status()))
            lines.append("license endpoints: %d" % len(licenses.load_map()))
        except Exception as ex:
            lines.append("checkup error: %s" % ex)
        messagebox.showinfo("FTA app checkup", "\n".join(lines), parent=root)


def relay_dialog(root):
    """Region relays: status, speed test, per-service route editor, free toggle."""
    win = tk.Toplevel(root)
    win.title("Region relays")
    win.geometry("680x520")
    win.configure(bg=theme.col("bg"))
    win.transient(root)
    bind_escape(win)
    frm = ttk.Frame(win, padding=12)
    frm.pack(fill="both", expand=True)
    cfg = config.settings()
    free_var = tk.BooleanVar(value=bool(cfg.get("use_free_relays", False)))

    def toggle():
        try:
            config.save_settings({"use_free_relays": bool(free_var.get())})
        except Exception as ex:
            messagebox.showerror("FTA", "Couldn't save that setting: %s" % ex, parent=win)
    ttk.Checkbutton(frm, text="Use free public relays for geo-gated services (no setup)",
                    variable=free_var, command=toggle).pack(anchor="w")
    ttk.Label(frm, text="Your own relays (always win over free ones):",
              style="Muted.TLabel").pack(anchor="w", pady=(10, 2))

    cols = ("id", "region", "url", "state")
    tree = ttk.Treeview(frm, columns=cols, show="headings", height=7)
    for c, w, t in (("id", 80, "ID"), ("region", 55, "Region"),
                    ("url", 300, "Relay"), ("state", 150, "Status / latency")):
        tree.heading(c, text=t, anchor="w")
        tree.column(c, width=w, anchor="w", stretch=(c == "url"))
    tree.pack(fill="x")

    def relay_state(r):
        if r.get("healthy") is False:
            return "failed" + ((" %s" % r.get("exit_country")) if r.get("exit_country") else "")
        bits = []
        if r.get("latency") is not None:
            bits.append("%.2fs" % float(r.get("latency") or 0))
        if r.get("exit_country"):
            bits.append(str(r.get("exit_country")))
        if r.get("healthy") is True:
            bits.append("ok")
        return " ".join(bits) or "not tested"

    def fill_relays():
        for iid in tree.get_children():
            tree.delete(iid)
        for i, r in enumerate(relay.load_relays()):
            tree.insert("", "end", iid=str(r.get("id") or "relay-%d" % i), values=(
                r.get("id"), r.get("region"), relay.mask_proxy(r.get("url")),
                relay_state(r)))
    fill_relays()
    if not relay.load_relays():
        ttk.Label(frm, text="none saved - add one: fta relay add uk1 UK http://user:pass@host:port",
                  style="Muted.TLabel").pack(anchor="w")

    routes_lbl = ttk.Label(frm, text="", style="Muted.TLabel", justify="left")

    def fill_routes():
        routes = relay.load_routes()
        if routes:
            routes_lbl.configure(text="Routes: " + ", ".join(
                "%s -> %s" % (k, v) for k, v in sorted(routes.items())))
        else:
            routes_lbl.configure(text="Routes: none (automatic by service region)")
    fill_routes()
    routes_lbl.pack(anchor="w", pady=(6, 0))

    def speed_all():
        btn_speed.state(["disabled"])
        status.configure(text="testing relays...")

        def done(ok, res):
            btn_speed.state(["!disabled"])
            if not ok:
                status.configure(text="speed test failed: %s" % res)
                return
            fill_relays()
            status.configure(text="speed test done")
        _run_bg(win, lambda: relay.benchmark_relays(log=config.log("relay")), done)

    status = ttk.Label(frm, text="", style="Muted.TLabel")
    status.pack(anchor="w", pady=(4, 0))

    def route_editor():
        rw = tk.Toplevel(win)
        rw.title("Route a service through a relay")
        rw.configure(bg=theme.col("bg"))
        rw.transient(win)
        bind_escape(rw)
        rf = ttk.Frame(rw, padding=12)
        rf.pack(fill="both", expand=True)
        ttk.Label(rf, text="Service ID (e.g. bbc-iplayer, sbs-ondemand)").grid(
            row=0, column=0, sticky="w")
        svc_var = tk.StringVar()
        ttk.Entry(rf, textvariable=svc_var, width=26).grid(row=1, column=0, sticky="w",
                                                           pady=(2, 8))
        ttk.Label(rf, text="Relay").grid(row=2, column=0, sticky="w")
        ids = ["direct (none)"] + [r.get("id") for r in relay.load_relays()]
        relay_var = tk.StringVar(value=ids[0] if ids else "direct (none)")
        ttk.Combobox(rf, textvariable=relay_var, values=ids, width=24,
                     state="readonly").grid(row=3, column=0, sticky="w", pady=(2, 8))

        def save_route():
            sid = svc_var.get().strip()
            if not sid:
                messagebox.showerror("Relays", "Enter a service ID.", parent=rw)
                return
            rid = relay_var.get()
            try:
                relay.set_route(sid, None if rid.startswith("direct") else rid)
            except Exception as ex:
                messagebox.showerror("FTA", "Couldn't save that route: %s" % ex,
                                     parent=rw)
                return
            fill_routes()
            rw.destroy()
        rf.columnconfigure(1, weight=1)
        ttk.Button(rf, text="Save route", style="Accent.TButton",
                   command=save_route).grid(row=4, column=0, sticky="w")
        ttk.Button(rf, text="Cancel", command=rw.destroy).grid(row=4, column=1, sticky="e")

    ttk.Label(frm, text="Free relay pools (cached exit checks):",
              style="Muted.TLabel").pack(anchor="w", pady=(8, 2))
    try:
        from .. import freeproxy
        cache = freeproxy.load_cache()
        if not cache:
            ttk.Label(frm, text="none yet - they are fetched on first use (or: fta relay free UK)",
                      style="Muted.TLabel").pack(anchor="w")
        for code, entry in sorted(cache.items()):
            n = len([p for p in (entry.get("proxies") or []) if isinstance(p, dict)])
            ttk.Label(frm, text="%s: %d working" % (code, n),
                      style="Muted.TLabel").pack(anchor="w")
    except Exception:
        pass
    ttk.Label(frm, text=("Traffic to geo-gated services goes through the relay; everything "
                         "else connects directly. Your cookie files are never sent through "
                         "a free relay."), style="Muted.TLabel", wraplength=620,
              justify="left").pack(anchor="w", pady=(8, 0))
    btns = ttk.Frame(frm)
    btns.pack(fill="x", pady=(8, 0))
    btn_speed = ttk.Button(btns, text="Test speed", command=speed_all)
    btn_speed.pack(side="left")
    ttk.Button(btns, text="Route service...", command=route_editor).pack(side="left", padx=(8, 0))
    ttk.Button(btns, text="Close", command=win.destroy).pack(side="right")
