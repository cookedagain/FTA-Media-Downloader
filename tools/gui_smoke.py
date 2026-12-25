"""Headless GUI smoke: build the window withdrawn, exercise the widgets, exit."""
import sys
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fta.gui.app import FtaApp  # noqa: E402


def main():
    from unittest import mock
    from fta import pipeline
    from fta.model import ResolveError

    root = tk.Tk()
    root.withdraw()
    with mock.patch("fta.browsers.collect_for_service",
                    side_effect=AssertionError("browser scan at startup")), \
            mock.patch("fta.browsers.import_from_browser",
                       side_effect=AssertionError("browser scan at startup")):
        app = FtaApp(root, smoke=True)
        root.update()
    assert app._omni() == "", "omnibox starts with placeholder, not a value"
    assert app.url_var.get() == app._OMNI_HINT
    # simple mode opens on Home, hides expert tabs, and has friendly service tiles
    assert app.simple_mode is True
    assert app.nb.index(app.nb.select()) == 0
    assert str(app.nb.tab(app.services_frame, "state")) == "hidden"
    assert not app.adv_bar.winfo_manager()
    assert not app.detect_btns.winfo_manager()
    app._show_tab(3)  # hidden expert tab is ignored in simple mode
    assert app.nb.index(app.nb.select()) == 0
    assert len(app.tile_btns) >= 8, app.tile_btns
    assert hasattr(app, "recent") and hasattr(app, "detect_lbl")
    # pasting/typing a link reveals the contextual follow/subscribe/schedule strip
    app.url_var.set("https://www.7plus.com.au/home-and-away?episode-id=HAAW39-702")
    root.update()
    assert app.detect_btns.winfo_manager() == "pack"
    app._set_omni("")
    root.update()
    assert not app.detect_btns.winfo_manager()
    # services tab filled, queue empty, fetch adds an item
    n = len(app.svc_tree.get_children())
    assert n >= 120, n
    with mock.patch.object(pipeline, "resolve", side_effect=ResolveError("smoke")), \
            mock.patch.object(pipeline, "download", side_effect=ResolveError("smoke")):
        app.url_var.set("https://www.netflix.com/title/80057281")
        app.on_fetch()
        app._drain()
        root.update()
        assert app.detect_btns.winfo_manager()
        deadline = __import__("time").time() + 5
        while not app._items and __import__("time").time() < deadline:
            app._drain()
            root.update()
            __import__("time").sleep(0.02)
        assert len(app._items) == 1, app._items
        deadline = __import__("time").time() + 5
        while __import__("time").time() < deadline:
            app._drain()
            root.update()
            if list(app._items.values())[0].status in ("done", "error"):
                break
            __import__("time").sleep(0.02)
        assert list(app._items.values())[0].status == "error"
    # queue: extended selection, filter hides non-matching rows, retry-failed works
    assert str(app.tree.cget("selectmode")) == "extended"
    only_iid = app.tree.get_children()[0]
    app.tree.selection_set(only_iid)
    assert [it.id for it in app._sel_items()] == [only_iid]
    app.q_filter_var.set("no-such-queue-row-zzz")
    root.update()
    assert app.tree.get_children() == ()
    app._clear_q_filter()
    root.update()
    assert len(app.tree.get_children()) == 1
    with mock.patch.object(pipeline, "resolve", side_effect=ResolveError("smoke")), \
            mock.patch.object(pipeline, "download", side_effect=ResolveError("smoke")):
        app.on_retry_failed()
    deadline = __import__("time").time() + 5
    while __import__("time").time() < deadline:
        app._drain()
        root.update()
        if len(app._items) >= 2 and all(
                it.status in ("done", "error", "canceled")
                for it in app._items.values()):
            break
        __import__("time").sleep(0.02)
    assert len(app._items) >= 2
    app._fill_library()
    app._fill_services()
    root.update()
    # dialog async helper delivers results on the main thread via after
    from fta.gui import dialogs
    dlgres = []
    dialogs._run_bg(root, lambda: 42, lambda ok, v: dlgres.append((ok, v)))
    for _ in range(100):
        root.update()
        if dlgres:
            break
        __import__("time").sleep(0.02)
    assert dlgres == [(True, 42)], dlgres
    # tools dialogs construct cleanly (opened then closed)
    dialogs.cookie_dialog(root, service_id="7plus")
    root.update()
    dialogs.service_help_dialog(root, "7plus")
    root.update()
    dialogs.relay_dialog(root)
    root.update()
    dialogs.device_dialog(root)
    root.update()
    dialogs.keys_dialog(root)
    root.update()
    # compact simple settings (default)
    dialogs.settings_dialog(root)
    root.update()
    sdlg = [w for w in root.winfo_children()
            if isinstance(w, tk.Toplevel) and w.title() == "Settings"][-1]
    texts = []
    labels = []

    def _walk(w):
        for c in w.winfo_children():
            if c.winfo_class() == "TButton":
                texts.append(c.cget("text"))
            if c.winfo_class() in ("TLabel", "TCheckbutton", "Checkbutton"):
                labels.append(str(c.cget("text")))
            _walk(c)
    _walk(sdlg)
    assert "Save" in texts and "Cancel" in texts, texts
    assert "Advanced settings..." in texts, texts
    assert any("Quality" in x for x in labels), labels
    assert any("Include subtitles" in x for x in labels), labels
    assert any("Watch clipboard" in x for x in labels), labels
    assert any("system tray" in x for x in labels), labels
    sdlg.destroy()
    # full settings dialog: scrollable body + a fixed footer with visible Save/Cancel
    dialogs.settings_dialog(root, simple=False)
    root.update()
    sdlg = [w for w in root.winfo_children()
            if isinstance(w, tk.Toplevel) and w.title() == "Settings"][-1]
    sfw = sdlg.winfo_children()[0]
    assert str(sfw.pack_info().get("side")) == "bottom"
    texts = []
    labels = []
    canvases = []

    def _walk(w):
        for c in w.winfo_children():
            if c.winfo_class() == "TButton":
                texts.append(c.cget("text"))
            if c.winfo_class() in ("TLabel", "TCheckbutton", "Checkbutton"):
                labels.append(str(c.cget("text")))
            if isinstance(c, tk.Canvas):
                canvases.append(c)
            _walk(c)
    _walk(sdlg)
    assert "Save" in texts and "Cancel" in texts, texts
    assert canvases, "settings body should be scrollable"
    assert any("Bandwidth limit" in x for x in labels), labels
    assert any("Auto-retry failed" in x for x in labels), labels
    assert any("system tray" in x for x in labels), labels
    sdlg.destroy()
    from fta.model import MediaPlan
    ep_plan = MediaPlan(title="Smoke Show", extra={"episodes": [
        {"title": "E1", "url": "https://example.com/ep1"},
        {"title": "E2", "url": "https://example.com/ep2"},
        {"title": "E3", "url": "https://example.com/ep3"}]})
    root.after(80, lambda: [w.destroy() for w in list(root.winfo_children())
                            if isinstance(w, tk.Toplevel)])
    picked = dialogs.episode_picker_dialog(root, ep_plan)
    assert picked == [], picked  # destroyed window = nothing queued
    root.update()
    dialogs.watchlist_dialog(root, url_provider=lambda: "https://example.com/show",
                             queue=app.q)
    root.update()
    dialogs.subscription_dialog(root, url_provider=lambda: "https://example.com/feed.xml",
                                queue=app.q)
    root.update()
    dialogs.dvr_dialog(root, url_provider=lambda: "https://gem.cbc.ca/live/cbc-news-network",
                       queue=app.q)
    root.update()
    dialogs.discover_dialog(root)
    root.update()
    dialogs.library_tools_dialog(root)
    root.update()
    dialogs.archive_dialog(root)
    root.update()
    dialogs.shortcuts_dialog(root)
    root.update()
    dialogs._show_rollback_dialog(root, [
        {"version": "1.2.0", "selectable": True, "why": "", "current": False},
        {"version": "1.1.4", "selectable": False, "why": "this one", "current": True},
    ])
    root.update()
    # themes: dark default, switch to light (applies to open widgets), back
    from fta.gui import theme as _theme
    app.apply_theme("light")
    root.update()
    assert app.pal["bg"] == _theme.PALETTES["light"]["bg"]
    assert app.root.cget("bg") == _theme.PALETTES["light"]["bg"]
    assert app.log_text.cget("bg") == _theme.PALETTES["light"]["panel"]
    app.apply_theme("dark")
    root.update()
    assert app.root.cget("bg") == _theme.PALETTES["dark"]["bg"]
    assert app.log_text.cget("bg") == _theme.PALETTES["dark"]["panel"]
    for w in list(root.winfo_children()):
        if isinstance(w, tk.Toplevel):
            w.destroy()
    assert app._looks_like_url("https://example.com/watch/1")
    assert not app._looks_like_url("just some text")
    assert not app._looks_like_url("https://example.com/has space")
    # interface chrome: icon, shortcuts, context menus, library filter
    assert getattr(app, "_icon", None) is not None
    for seq in ("<Control-l>", "<Control-Return>", "<Control-f>", "<F5>",
                "<F1>", "<Control-comma>", "<Control-q>", "<Control-1>",
                "<Control-4>", "<Escape>"):
        assert root.bind(seq), "shortcut %s" % seq
    assert isinstance(app._qmenu, tk.Menu) and isinstance(app._lmenu, tk.Menu)
    app.apply_theme("light")
    root.update()
    assert app.root.cget("bg") == _theme.PALETTES["light"]["bg"]
    assert app.log_text.cget("bg") == _theme.PALETTES["light"]["panel"]
    app.apply_theme("dark")
    root.update()
    assert app.root.cget("bg") == _theme.PALETTES["dark"]["bg"]
    app.search_var.set("netflix")
    app._run_service_search()
    assert app._clear_svc_search() == "break"
    assert app.search_var.get() == ""
    assert len(app.svc_tree.get_children()) == n
    app.lib_filter_var.set("zzz")
    app._fill_library()
    assert app._clear_lib_filter() == "break"
    assert app.lib_filter_var.get() == ""
    app._fill_library()
    all_rows = len(app.lib.get_children())
    app.lib_filter_var.set("no-such-title-zzz")
    app._fill_library()
    assert len(app.lib.get_children()) == 0
    assert "0 shown" in app.lib_lbl.cget("text")
    app.lib_filter_var.set("")
    app._fill_library()
    assert len(app.lib.get_children()) == all_rows
    app._sort_library("title")
    assert app._lib_sort == ("title", False)
    app._sort_library("title")
    assert app._lib_sort == ("title", True)
    assert len(app.lib.get_children()) == all_rows
    assert "▲" in str(app.lib.heading("title").get("text")) or \
        "▼" in str(app.lib.heading("title").get("text"))
    assert "Play in default player" in str(app._lmenu.entrycget(0, "label"))
    # service search filter (debounced work path)
    app.search_var.set("netflix")
    app._run_service_search()
    assert 0 < len(app.svc_tree.get_children()) < n
    app.search_var.set("")
    app._run_service_search()
    assert len(app.svc_tree.get_children()) == n
    # simple/advanced toggle brings the expert tabs back and hides them again
    app.toggle_mode()
    root.update()
    assert app.simple_mode is False
    assert str(app.nb.tab(app.services_frame, "state")) != "hidden"
    assert app.adv_bar.winfo_manager() == "pack"
    app.toggle_mode()
    root.update()
    assert app.simple_mode is True
    assert str(app.nb.tab(app.services_frame, "state")) == "hidden"
    assert not app.adv_bar.winfo_manager()
    # system-tray icon module and app tray wiring start and stop cleanly
    from fta import tray as _tray
    from fta.gui import app as _app_mod
    _ticon = _tray.TrayIcon(callbacks={"show": lambda: None},
                            png_base64=_app_mod._ICON_B64)
    assert _ticon.start()
    _ticon.set_tooltip("FTA smoke")
    _ticon.stop()
    app._start_tray()
    if app._tray is not None:
        assert "FTA" in app._tray_tip()
        app._tray.stop()
        app._tray = None
    # first-run wizard constructs cleanly without advancing into tool install
    dialogs.onboarding_dialog(root, start_step=0)
    root.update()
    app.q.stop()
    root.destroy()
    print("GUI smoke OK: %d services listed, fetch queued and handled an item, dialogs OK" % n)
    return 0


if __name__ == "__main__":
    sys.exit(main())
