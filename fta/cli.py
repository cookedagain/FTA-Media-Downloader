"""FTA - Media Downloader command line: `python -m fta.cli <command>`.

Commands:
  probe URL                  inspect what FTA resolves for a link
  get URL                    resolve and download (see --help for flags)
  batch FILE                 download a list of URLs/playlists (one per line, - for stdin)
  services                   list or check the service registry
  find <title>               title search across streaming services (TVmaze, local library)
  history [query]            list/search download history, stats, JSON or CSV
  playlist                   export existing library files as an .m3u8 playlist
  verify | repair | organize | dupes   library maintenance
  sub ...                    RSS/Atom/podcast/playlist subscriptions
  watch ...                  watchlists for show pages
  dvr ...                    scheduled live recordings
  archive ...                Internet Archive search and Wayback lookups
  cookies ...                per-service browser session cookies
  cdm | license | key ...    key layer, license endpoints and saved keys
  relay ...                  region relays and routing
  backup | restore | log     settings backup, restore and log export/tail
  settings ...               read or change saved settings
  update | doctor            engine updates, release check and diagnostics
  completion SHELL           print a bash or PowerShell completion script
"""
from __future__ import annotations

import argparse
import io
import sys

from . import VERSION, config, pipeline, registry, relay
from .model import FtaError


_utf8_wrappers = []


def _utf8_out():
    try:
        if any(sys.stdout is w for w in _utf8_wrappers):
            return
        if not hasattr(sys.stdout, "buffer"):
            return
        w = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8",
                            errors="replace")
        _utf8_wrappers.append(w)
        sys.stdout = w
    except Exception:
        pass


def cmd_probe(args):
    url = args.url
    svc = registry.match(url)
    as_json = bool(getattr(args, "json", False))
    svc_info = ({"name": svc.name, "id": svc.id, "regions": list(svc.regions)}
                if svc else None)
    log = config.log("probe")
    if not as_json:
        print("service:", (svc.name + " (" + svc.id + ", " + ",".join(svc.regions) + ")") if svc else "unmatched")
        log.listeners.append(lambda line: print("  " + line.split("] ", 1)[-1]))
    try:
        plan = pipeline.resolve(url, log=log)
    except FtaError as ex:
        if as_json:
            import json
            print(json.dumps({"ok": False, "service": svc_info,
                              "url": url, "error": str(ex)}, ensure_ascii=False))
        else:
            print("result: NOT RESOLVED -", ex)
        return 2
    episodes = []
    for e in (plan.extra.get("episodes") or []):
        if isinstance(e, dict):
            episodes.append({"title": str(e.get("title") or ""),
                             "url": str(e.get("url") or "")})
        else:
            episodes.append({"title": "", "url": str(e)})
    if as_json:
        import json
        print(json.dumps({
            "ok": True, "url": url, "service": svc_info,
            "title": plan.title or "", "engine": plan.engine,
            "notes": plan.notes or "",
            "streams": [{"kind": s.kind, "quality": s.quality,
                         "url": s.url, "source": s.source} for s in plan.streams],
            "episodes": episodes,
        }, ensure_ascii=False, indent=1))
        return 0
    print("title:", plan.title or "(untitled)")
    print("engine:", plan.engine, "| notes:", plan.notes or "-")
    for s in plan.streams[:12]:
        print("  stream: %-5s %-8s %s  [%s]" % (s.kind, s.quality, s.url[:110], s.source))
    print("streams total:", len(plan.streams))
    eps = plan.extra.get("episodes") or []
    if eps:
        print("episodes: %d" % len(eps))
        for e in eps[:15]:
            print("  ep:", str((e.get("url") if isinstance(e, dict) else e) or "")[:120])
    return 0


def _dl_opts(args):
    """Download option overrides from the CLI flags (None = use settings)."""
    opts = {}
    q = getattr(args, "quality", None)
    if q:
        opts["quality"] = q
    cont = getattr(args, "container", None)
    if cont is not None:
        opts["container"] = "" if cont == "auto" else cont
    af = getattr(args, "audio_format", None)
    if af:
        opts["audio_format"] = af
    ac = getattr(args, "audio_codec", None)
    if ac is not None:
        opts["audio_track"] = "" if ac == "auto" else ac
    al = getattr(args, "audio_lang", None)
    if al is not None:
        opts["audio_lang"] = al
    sub = getattr(args, "subs", None)
    if sub:
        opts["subtitle_mode"] = sub
    sl = getattr(args, "sub_langs", None)
    if sl:
        opts["subtitle_langs"] = sl
    th = getattr(args, "threads", None)
    if th is not None:
        opts["threads"] = int(th)
    rl = getattr(args, "rate_limit", None)
    if rl is not None:
        opts["rate_limit_kbps"] = max(0, int(rl))
    return opts


def _add_download_opts(p):
    p.add_argument("--quality", choices=["best", "2160p", "1080p", "720p", "480p"],
                   default=None)
    p.add_argument("--container", choices=["auto", "mp4", "mkv"], default=None)
    p.add_argument("--audio-format", dest="audio_format",
                   choices=["mp3", "m4a", "flac", "opus", "vorbis", "wav"],
                   default=None)
    p.add_argument("--audio-codec", dest="audio_codec",
                   choices=["auto", "ec-3", "ac-3", "aac", "opus"], default=None)
    p.add_argument("--audio-lang", dest="audio_lang", default=None)
    p.add_argument("--subs", choices=["embed", "srt", "none"], default=None,
                   help="subtitle handling: embed, separate srt files, or none")
    p.add_argument("--sub-langs", dest="sub_langs", default=None,
                   help="subtitle language pattern, e.g. en.*,en or en,fr")
    p.add_argument("--threads", type=int, default=None,
                   help="concurrent fragment downloads (0/1 = off)")
    p.add_argument("--rate-limit", dest="rate_limit", type=int, default=None,
                   help="bandwidth cap in KB/s for yt-dlp (0 = unlimited)")


def cmd_completion(args):
    commands = ("probe get batch services find history playlist verify repair organize "
                "dupes sub watch dvr archive cookies cdm license key relay backup "
                "restore log update doctor completion")
    shell = args.shell
    if shell == "bash":
        print("# fta bash completion: source this file or put it in /etc/bash_completion.d")
        print("_fta_complete() {")
        print("  local cur=\"${COMP_WORDS[COMP_CWORD]}\"")
        print("  if [ $COMP_CWORD -eq 1 ]; then")
        print("    COMPREPLY=( $(compgen -W \"%s\" -- \"$cur\") )" % commands)
        print("    return 0")
        print("  fi")
        print("  case \"${COMP_WORDS[1]}\" in")
        print("    probe) COMPREPLY=( $(compgen -W \"--json\" -- \"$cur\") ) ;;")
        print("    batch) COMPREPLY=( $(compgen -W \"--out --audio --duration "
              "--quality --container --audio-format --audio-codec --audio-lang "
              "--subs --sub-langs --threads --rate-limit --hook --archive "
              "--skip-existing --jobs --dry-run\" -- \"$cur\") ) ;;")
        print("    get) COMPREPLY=( $(compgen -W \"--json --out --audio --duration "
              "--quality --container --audio-format --audio-codec --audio-lang "
              "--subs --sub-langs --threads --rate-limit --hook --archive\" -- \"$cur\") ) ;;")
        print("    services) COMPREPLY=( $(compgen -W \"--json --region --status "
              "--search --check --workers\" -- \"$cur\") ) ;;")
        print("    doctor) COMPREPLY=( $(compgen -W \"--json\" -- \"$cur\") ) ;;")
        print("    history) COMPREPLY=( $(compgen -W \"--limit --json --csv --stats --ok --failed --service --since --days\" -- \"$cur\") ) ;;")
        print("    playlist) COMPREPLY=( $(compgen -W \"--out --root --search --service\" -- \"$cur\") ) ;;")
        print("    verify|repair|organize|dupes) COMPREPLY=( $(compgen -W \"--json --root "
              "--library --dry-run --delete --layout plex jellyfin kodi flat\" -- \"$cur\") ) ;;")
        print("    log) COMPREPLY=( $(compgen -W \"export tail --lines --redact\" -- \"$cur\") ) ;;")
        print("    settings) COMPREPLY=( $(compgen -W \"list get set --json\" -- \"$cur\") ) ;;")
        print("    update) COMPREPLY=( $(compgen -W \"--force --check --install --rollback --beta --self-check --tools\" -- \"$cur\") ) ;;")
        print("  esac")
        print("}")
        print("complete -F _fta_complete fta")
        return 0
    if shell == "powershell":
        print("# fta PowerShell completion: add this to $PROFILE then start a new shell")
        print("Register-ArgumentCompleter -Native -CommandName fta -ScriptBlock {")
        print("    param($wordToComplete, $commandAst, $cursorPosition)")
        print("    $tokens = $commandAst.CommandElements")
        print("    $words = @()")
        print("    if ($tokens.Count -le 1) {")
        print("        $words = \"%s\".Split(\" \")" % commands)
        print("    } else {")
        print("        $cmd = $tokens[1].Extent.Text")
        print("        $map = @{")
        print("            'probe' = '--json'")
        print("            'get' = '--json --out --audio --duration --quality --container "
              "--audio-format --audio-codec --audio-lang --subs --sub-langs "
              "--threads --rate-limit --hook --archive'")
        print("            'batch' = '--out --audio --duration --quality --container "
              "--audio-format --audio-codec --audio-lang --subs --sub-langs "
              "--threads --rate-limit --hook --archive --skip-existing --jobs --dry-run'")
        print("            'services' = '--json --region --status --search --check --workers'")
        print("            'history' = '--limit --json --csv --stats --ok --failed "
              "--service --since --days'")
        print("            'playlist' = '--out --root --search --service'")
        print("            'log' = 'export tail --lines --redact'")
        print("            'settings' = 'list get set --json'")
        print("            'doctor' = '--json'")
        print("            'verify' = '--json --library'")
        print("            'repair' = '--json --root --dry-run'")
        print("            'organize' = '--json --root --dry-run --layout plex jellyfin kodi flat'")
        print("            'dupes' = '--json --root --delete'")
        print("            'update' = '--force --check --install --rollback --beta --self-check --tools'")
        print("        }")
        print("        if ($map.ContainsKey($cmd)) { $words = $map[$cmd].Split(\" \") }")
        print("    }")
        print("    $words | Where-Object { $_ -like \"$wordToComplete*\" } | ForEach-Object {")
        print("        [System.Management.Automation.CompletionResult]::new($_, $_, "
              "'ParameterValue', $_)")
        print("    }")
        print("}")
        return 0
    return 1


def cmd_get(args):
    import json
    as_json = bool(getattr(args, "json", False))
    log = config.log("cli")
    if not as_json:
        log.listeners.append(lambda line: print("  " + line.split("] ", 1)[-1]))
    opts = _dl_opts(args)
    episode_rows = []
    try:
        plan = pipeline.resolve(args.url, log=log)
        if not as_json:
            print("title:", plan.title or "(untitled)")
        eps = plan.extra.get("episodes") or []
        if eps and not plan.streams:
            # a show/playlist link resolves to an episode list: download each
            if not as_json:
                print("show/playlist: %d episode(s) - downloading all" % len(eps))
            files, fails = [], 0
            for j, ep in enumerate(eps, 1):
                u = ep.get("url") if isinstance(ep, dict) else ep
                label = (ep.get("title") if isinstance(ep, dict) else "") or str(u)[:70]
                try:
                    p2 = pipeline.resolve(u, log=log)
                    r2 = pipeline.download(
                        p2, outdir=args.out, log=log, progress=lambda kind, d: None,
                        audio_only=(True if getattr(args, "audio", False) else None),
                        post_hook=(args.hook or None),
                        duration=int(getattr(args, "duration", 0) or 0),
                        archive_mode=(True if getattr(args, "archive", False) else None),
                        **opts)
                    got = r2.get("files", []) if isinstance(r2, dict) else []
                    files.extend(got)
                    episode_rows.append({"title": label, "url": str(u),
                                         "ok": True, "files": got, "error": ""})
                    if not as_json:
                        print("  [%d/%d] %s -> %s" % (j, len(eps), label[:60],
                                                      ", ".join(got) or "(nothing)"))
                except Exception as ex:
                    fails += 1
                    episode_rows.append({"title": label, "url": str(u),
                                         "ok": False, "files": [], "error": str(ex)})
                    if not as_json:
                        print("  [%d/%d] failed: %s" % (j, len(eps), ex))
            if as_json:
                print(json.dumps({
                    "ok": bool(files), "url": args.url,
                    "title": plan.title or "", "engine": plan.engine,
                    "service": plan.service or "", "files": files,
                    "episodes": episode_rows,
                    "failed": fails,
                }, ensure_ascii=False, indent=1))
            else:
                print("saved:", ", ".join(files) or "(nothing)")
                if fails:
                    print("%d episode(s) failed" % fails)
            return 0 if files else 1
        res = pipeline.download(plan, outdir=args.out, log=log,
                                progress=lambda kind, d: None,
                                audio_only=(True if getattr(args, "audio", False) else None),
                                post_hook=(args.hook or None),
                                duration=int(getattr(args, "duration", 0) or 0),
                                archive_mode=(True if getattr(args, "archive", False) else None),
                                **opts)
    except FtaError as ex:
        if as_json:
            print(json.dumps({"ok": False, "url": args.url, "files": [],
                              "episodes": episode_rows, "error": str(ex)},
                             ensure_ascii=False, indent=1))
        else:
            print("failed:", ex)
        return 2
    files = res.get("files", []) if isinstance(res, dict) else []
    if as_json:
        print(json.dumps({
            "ok": bool(files), "url": args.url, "title": plan.title or "",
            "engine": plan.engine, "service": plan.service or "",
            "files": files, "episodes": [],
        }, ensure_ascii=False, indent=1))
    else:
        print("saved:", ", ".join(files) or "(nothing)")
    return 0 if files else 1


def cmd_services(args):
    import json
    as_json = bool(getattr(args, "json", False))
    svcs = registry.all_services()
    search = (getattr(args, "search", "") or "").strip().lower()
    if search:
        def _svc_matches(s):
            hay = " ".join((
                str(getattr(s, "name", "") or ""),
                str(getattr(s, "id", "") or ""),
                str(getattr(s, "category", "") or ""),
                str(getattr(s, "access", "") or ""),
                str(getattr(s, "auth", "") or ""),
                str(getattr(s, "note", "") or ""),
                str(getattr(s, "origin", "") or ""),
                " ".join(str(h) for h in (getattr(s, "hosts", None) or [])),
            )).lower()
            return search in hay
        svcs = [s for s in svcs if _svc_matches(s)]
    origin = str(getattr(args, "origin", "") or "").strip().lower()
    if origin in ("yt-dlp", "catalogue", "catalog"):
        svcs = [s for s in svcs if getattr(s, "origin", "curated") == "yt-dlp"]
    elif origin == "curated":
        svcs = [s for s in svcs if getattr(s, "origin", "curated") == "curated"]
    if args.region:
        svcs = [s for s in svcs if args.region.lower() in [r.lower() for r in s.regions]]
    if args.status:
        want = args.status.lower()
        svcs = [s for s in svcs if s.status == want]
    if getattr(args, "check", False):
        from . import health
        n = len(svcs)
        if not as_json:
            print("checking %d service%s..." % (n, "" if n == 1 else "s"))
        last = [0]

        def prog(_r, done, total):
            if not as_json and (done - last[0] >= 50 or done == total):
                last[0] = done
                print("  %d/%d" % (done, total))
        res = health.sweep(svcs, workers=int(args.workers or 8), progress=prog)
        counts = health.summary(res)
        if as_json:
            print(json.dumps({"verdicts": counts, "results": res},
                             ensure_ascii=False, indent=1))
            return 0
        print("verdicts: " + (", ".join("%s=%d" % kv for kv in sorted(counts.items()))
                              or "none"))
        for r in sorted(res, key=lambda x: (x["verdict"] != "dead", x["verdict"] != "blocked")):
            if r["verdict"] in ("dead", "blocked"):
                print("  %-8s %-12s %s" % (r["verdict"], r["id"], r.get("detail", "")[:60]))
        return 0
    if as_json:
        rows = []
        for s in sorted(svcs, key=lambda x: (x.regions[0] if x.regions else "", x.name.lower())):
            rows.append({
                "id": s.id, "name": s.name, "regions": list(s.regions),
                "category": s.category, "access": s.access, "auth": s.auth,
                "drm": s.drm, "status": s.status, "note": s.note,
                "origin": getattr(s, "origin", "curated"),
            })
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return 0
    for s in sorted(svcs, key=lambda x: (x.regions[0] if x.regions else "", x.name.lower())):
        st = " [%s]" % s.status if s.status else ""
        print("%-24s %-4s %-6s %-8s %s%s" % (s.name, ",".join(s.regions), s.category,
                                             s.access, s.id, st))
    print(len(svcs), "services")
    return 0


def cmd_relay(args):
    action = args.action
    if action == "add":
        relay.add_relay(args.id, args.region, args.url, note=args.note or "")
        print("relay %s (%s) saved" % (args.id, args.region.upper()))
        return 0
    if action == "remove":
        print("removed" if relay.remove_relay(args.id) else "no relay named " + args.id)
        return 0
    if action == "route":
        service = args.service or args.id
        relay_id = args.relay_id or args.region or "none"
        relay.set_route(service, None if relay_id in ("", "none") else relay_id)
        print("route %s -> %s" % (service, relay_id or "direct"))
        return 0
    if action == "free":
        from . import freeproxy
        region = (args.id or args.region or "UK")
        res = freeproxy.scan(region)
        total = 0
        for code, rows in res.items():
            print("free relays for %s: %d working" % (code, len(rows)))
            for r in rows[:10]:
                print("  %-4s %.1fs %s" % (r.get("country"), r.get("latency", 0.0), r.get("url")))
            total += len(rows)
        return 0 if total else 1
    if action == "list":
        rows = relay.load_relays()
        if not rows:
            print("no relays saved. add one: fta relay add uk1 UK http://user:pass@host:port")
        for r in rows:
            print("%-10s %-4s %s  %s" % (r.get("id"), r.get("region"),
                                          relay.mask_proxy(r.get("url")), r.get("note", "")))
        routes = relay.load_routes()
        for sid, rid in sorted(routes.items()):
            print("route:", sid, "->", rid)
        try:
            from . import freeproxy
            cache = freeproxy.load_cache()
            for code, entry in sorted(cache.items()):
                if not isinstance(entry, dict):
                    continue
                rows = entry.get("proxies")
                n = len(rows) if isinstance(rows, list) else 0
                try:
                    checked = float(entry.get("checked") or 0)
                except (TypeError, ValueError):
                    checked = 0.0
                age = int((__import__("time").time() - checked) // 60)
                print("free pool %s: %d working (checked %d min ago)" % (code, n, age))
        except Exception:
            pass
        return 0
    if action == "check":
        rows = relay.load_relays()
        if args.id:
            rows = [r for r in rows if r.get("id") == args.id]
        if not rows:
            print("no relay to check")
            return 1
        bad = 0
        for r in rows:
            try:
                info = relay.check_relay(r["url"])
                ok = info["country"].upper() == str(r.get("region") or "").upper()
                print("%-10s exits in %s (%s) %s" % (
                    r.get("id"), info["country"] or "?", info["ip"],
                    "OK" if ok else "expected " + str(r.get("region"))))
                if not ok:
                    bad += 1
            except Exception as ex:
                print("%-10s FAILED: %s" % (r.get("id"), str(ex)[:120]))
                bad += 1
        return 1 if bad else 0
    if action in ("speed", "bench"):
        target = (args.id or args.region or "").strip()
        rows = relay.load_relays()
        is_id = any(r.get("id") == target for r in rows)
        log = config.log("relay")
        log.listeners.append(lambda line: print("  " + line.split("] ", 1)[-1]))
        res = relay.benchmark_relays(relay_id=target if is_id else "",
                                     region="" if is_id else target, log=log)
        if not res:
            print("no relays to test" + ((" for " + target) if target else ""))
            return 1
        for r in res:
            print("%-10s %-4s %-8s %6.2fs  %s  %s%s" % (
                r.get("id"), r.get("region"), r.get("country") or "-",
                float(r.get("latency") or 0), relay.mask_proxy(r.get("url")),
                r.get("ip") or "", ("  FAILED: " + r["error"]) if r.get("error") else ""))
        return 0 if any(r.get("ok") for r in res) else 1
    if action == "best":
        region = (args.id or args.region or "").strip().upper()
        if not region:
            print("usage: fta relay best REGION [--service SERVICE]")
            return 2
        log = config.log("relay")
        log.listeners.append(lambda line: print("  " + line.split("] ", 1)[-1]))
        best = relay.pick_fastest(region, log=log)
        if not best:
            print("no working relays for %s - add one: fta relay add <id> %s <url>, "
                  "or cache free relays: fta relay free %s" % (region, region, region))
            return 1
        print("fastest %s relay for %s: %s  %.2fs  %s%s" % (
            best["kind"], region, relay.mask_proxy(best["url"]),
            float(best.get("latency") or 0),
            best.get("country") or "",
            ("  id=" + best["id"]) if best.get("id") else ""))
        if args.service:
            if best["kind"] == "user":
                relay.set_route(args.service, best["id"])
                print("route %s -> %s" % (args.service, best["id"]))
            else:
                print("note: free relays are chosen automatically by region; "
                      "add a user relay to pin a route")
        return 0
    print("usage: fta relay add|list|check|remove|route|free|speed|bench|best")
    return 1


def cmd_batch(args):
    """Download a list of URLs (file: one per line, # comments ok; or - for stdin)."""
    from pathlib import Path
    import threading
    log = config.log("cli")
    out_lock = threading.Lock()

    def emit(line):
        with out_lock:
            print(line)

    log.listeners.append(
        lambda line: emit("  " + line.split("] ", 1)[-1]))
    src = args.file
    try:
        if src == "-":
            lines = sys.stdin.read().splitlines()
        else:
            lines = Path(src).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as ex:
        print("couldn't read %s (%s)" % (src, ex))
        return 2
    urls = [l.strip() for l in lines if l.strip() and not l.strip().startswith("#")]
    if not urls:
        print("no URLs in", src)
        return 2
    print("batch: %d URL(s)" % len(urls))
    ok = fail = skipped = 0
    done_urls = set()
    if getattr(args, "skip_existing", False):
        from . import library
        done_urls = library.downloaded_urls(require_files=True)
    if getattr(args, "dry_run", False):
        would_skip = 0
        for i, u in enumerate(urls, 1):
            skip = u in done_urls
            would_skip += 1 if skip else 0
            print("[%d/%d] %s%s" % (
                i, len(urls), u[:110],
                " (already downloaded, would skip)" if skip else ""))
        print("batch dry run: %d URL(s), %d would skip" % (len(urls), would_skip))
        return 0
    audio = True if args.audio else None
    hook = args.hook or None
    arch = True if getattr(args, "archive", False) else None
    duration = int(getattr(args, "duration", 0) or 0)
    opts = _dl_opts(args)

    def run_one(idx, u, out):
        if u in done_urls:
            out("[%d/%d] %s" % (idx, len(urls), u[:110]))
            out("  skipped (already downloaded, file exists)")
            return 0, 0, 1
        out("[%d/%d] %s" % (idx, len(urls), u[:110]))
        okc = failc = 0
        try:
            plan = pipeline.resolve(u, log=log)
            eps = plan.extra.get("episodes") or []
            if eps and not plan.streams:
                out("  (%d episodes - expanding)" % len(eps))
                skipped_ep = 0
                for j, ep in enumerate(eps, 1):
                    eu = ep.get("url") if isinstance(ep, dict) else ep
                    if eu in done_urls:
                        out("  ep %d/%d skipped (already downloaded, file exists)" % (
                            j, len(eps)))
                        skipped_ep += 1
                        continue
                    try:
                        p2 = pipeline.resolve(eu, log=log)
                        r = pipeline.download(p2, outdir=args.out, log=log,
                                              progress=lambda *a: None, audio_only=audio,
                                              post_hook=hook, duration=duration,
                                              archive_mode=arch, **opts)
                        got = r.get("files", []) if isinstance(r, dict) else []
                        out("  ep %d/%d -> %s" % (
                            j, len(eps), ", ".join(got) or "(nothing)"))
                        if got:
                            okc += 1
                        else:
                            failc += 1
                    except Exception as ex:
                        out("  ep %d ERROR: %s" % (j, ex))
                        failc += 1
                return okc, failc, skipped_ep
            res = pipeline.download(plan, outdir=args.out, log=log,
                                    progress=lambda *a: None, audio_only=audio,
                                    post_hook=hook, duration=duration,
                                    archive_mode=arch, **opts)
            got = res.get("files", []) if isinstance(res, dict) else []
            out("  saved: " + (", ".join(got) or "(nothing)"))
            if got:
                okc += 1
            else:
                failc += 1
        except Exception as ex:
            out("  ERROR: %s" % ex)
            failc += 1
        return okc, failc, 0

    try:
        jobs = max(1, int(getattr(args, "jobs", 1) or 1))
    except (TypeError, ValueError):
        jobs = 1
    if jobs <= 1 or len(urls) <= 1:
        for i, u in enumerate(urls, 1):
            a, b, c = run_one(i, u, emit)
            ok += a
            fail += b
            skipped += c
    else:
        from concurrent.futures import ThreadPoolExecutor

        def parallel_one(item):
            idx, u = item
            buf = []
            a, b, c = run_one(idx, u, buf.append)
            with out_lock:
                for line in buf:
                    print(line)
                try:
                    sys.stdout.flush()
                except Exception:
                    pass
            return a, b, c

        with ThreadPoolExecutor(max_workers=min(jobs, len(urls))) as pool:
            for a, b, c in pool.map(parallel_one, enumerate(urls, 1)):
                ok += a
                fail += b
                skipped += c
    print("batch done: %d ok, %d failed%s" % (
        ok, fail, ", %d skipped" % skipped if skipped else ""))
    return 0 if fail == 0 else 1


def cmd_cookies(args):
    from . import cookies as ck
    action = args.action
    if action == "list":
        rows = ck.status()
        if not rows:
            print("no cookie files saved (config/cookies/<service-id>.txt)")
        for r in rows:
            print("%-16s %-24s %3d cookies  %s" % (r["service"], r["name"], r["cookies"], r["path"]))
        return 0
    if action == "remove":
        print("removed" if ck.remove(args.service or "") else "no cookie file for " + str(args.service))
        return 0
    if action == "check":
        if not args.service:
            print("usage: fta cookies check <service-id>")
            return 2
        res = ck.check(args.service)
        print(res["message"])
        return 0 if res.get("ok") else 2
    if action == "from-browser":
        if not args.service:
            print("usage: fta cookies from-browser <service-id> "
                  "[--browser firefox|waterfox|librewolf|palemoon|chrome|edge|"
                  "brave|opera|vivaldi|chromium]")
            return 2
        from . import browsers as br
        want = [args.browser] if args.browser else None
        res = br.import_from_browser(args.service, browsers=want)
        if not res.get("ok"):
            print("failed:", res.get("error"))
            return 2
        by = ", ".join("%s: %d" % (k, v) for k, v in (res.get("by_browser") or {}).items())
        print("imported %d cookie(s) for %s from %s -> %s" % (
            res["written"], res.get("service"), by or "browser", res["path"]))
        return 0
    if action == "import":
        if not args.service or not args.value:
            print("usage: fta cookies import SERVICE FILE-OR-TEXT [--domain HOST]")
            return 2
        from pathlib import Path
        p = Path(args.value)
        if p.is_file():
            res = ck.import_file(args.service, p, domain=args.domain or "")
        else:
            res = ck.import_text(args.service, args.value, domain=args.domain or "")
        if not res.get("ok"):
            print("failed:", res.get("error"))
            return 2
        print("imported %d cookie(s) for %s (%s) -> %s" % (
            res["written"], res.get("service"), args.service, res["path"]))
        return 0
    print("usage: fta cookies list|import|remove|check|from-browser")
    return 1


def cmd_cdm(args):
    from . import keys
    action = args.action or "status"
    if action == "status":
        st = keys.status()
        print("device file:", st["device"] or "not set (put a .wvd in config/cdm/ or run: fta cdm set FILE)")
        print("key library:", "ready" if st["library"] else "missing")
        remote = st.get("remote") or {}
        print("hosted CDM:", "on (%s)" % remote.get("url", "")
              if remote.get("enabled") else "off (fta cdm remote on)")
        print("cached titles:", st["cached_titles"])
        print("ready:", "yes" if st["ready"] else "no")
        return 0 if st["ready"] else 1
    if action == "set":
        val = (args.service or "").strip()
        if not val:
            print("usage: fta cdm set <file.wvd | base64-text | @base64-file>")
            return 2
        from pathlib import Path
        if val.startswith("@"):
            p = Path(val[1:])
            text = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""
            ok, msg = keys.install_device_base64(text) if text else (False, "couldn't read " + val[1:])
        elif Path(val).is_file():
            ok, msg = keys.install_device(val)
        else:
            ok, msg = keys.install_device_base64(val)
        print(msg)
        return 0 if ok else 1
    if action == "remote":
        val = (args.service or "").strip().lower()
        if val in ("on", "off"):
            from . import config
            config.save_settings({"remote_cdm": val == "on"})
            print("hosted CDM service:", "on" if val == "on" else "off")
            return 0
        if val.startswith("http"):
            from . import config
            config.save_settings({"key_service_url": val.rstrip("/")})
            print("hosted CDM service URL:", val.rstrip("/"))
            return 0
        print("usage: fta cdm remote on|off|https://service-url")
        return 1
    print("usage: fta cdm status|set FILE|remote on|off|URL")
    return 1


def cmd_license(args):
    from . import licenses
    action = args.action or "list"
    if action == "list":
        rows = licenses.load_map()
        if not rows:
            print("no license endpoints saved (add: fta license set SERVICE URL)")
        for sid, row in sorted(rows.items()):
            url = row.get("url", "") if isinstance(row, dict) else ""
            print("%-16s %s" % (sid, url))
        return 0
    if action == "set":
        if not args.service or not args.region:
            print("usage: fta license set SERVICE URL [--header K=V]...")
            return 2
        headers = {}
        for h in args.header or []:
            if "=" in h:
                k, v = h.split("=", 1)
                headers[k.strip()] = v.strip()
        licenses.set_entry(args.service, args.region, headers)
        print("license endpoint saved for", args.service)
        return 0
    if action == "remove":
        print("removed" if licenses.remove_user(args.service or "") else "no user entry for " + str(args.service))
        return 0
    print("usage: fta license list|set|remove")
    return 1


def cmd_key(args):
    from . import keys
    action = args.action or "list"
    if action == "list":
        rows = keys.list_manual_keys()
        if not rows:
            print("no saved keys (add one: fta key add KID:KEY)")
        for r in rows:
            print("%s  %s" % (r["kid"], r["key"]))
        return 0
    if action == "add":
        if not args.kid_key:
            print("usage: fta key add KID:KEY")
            return 2
        ok, msg = keys.add_manual_key(args.kid_key)
        print(msg)
        return 0 if ok else 1
    if action == "remove":
        if not args.kid_key:
            print("usage: fta key remove KID")
            return 2
        print("removed" if keys.remove_manual_key(args.kid_key)
              else "no saved key for " + str(args.kid_key))
        return 0
    if action == "fetch":
        if not args.kid_key:
            print("usage: fta key fetch <pssh | manifest-url> [license-url]")
            return 2
        from . import keyserver
        target = args.kid_key
        lic = (args.extra or "").strip()
        pssh = target
        if target.startswith("http"):
            probe = keys.probe_protection(target)
            pssh = probe.get("pssh") or ""
            if not lic:
                lic = probe.get("license_url") or ""
            if not pssh and probe.get("kid"):
                pssh = keys.pssh_from_kid(probe["kid"])
        if not pssh:
            print("no PSSH/key id found in", target[:80])
            return 1
        try:
            got = keyserver.fetch_keys_remote(pssh, lic)
        except Exception as ex:
            print("key fetch failed:", ex)
            return 1
        for k in got:
            print(k["kid"], k["key"])
        return 0
    print("usage: fta key list | add KID:KEY | remove KID | fetch <pssh|url> [license-url]")
    return 1


def cmd_watch(args):
    from . import watch
    action = args.action or "list"
    if action == "add":
        if not args.target:
            print("usage: fta watch add <show-url> [--backlog]")
            return 2
        item = watch.add(args.target, backlog=bool(args.backlog),
                         log=config.log("watch"))
        print("watching %s (%s) - %d episode%s on record" % (
            item["title"], item["id"],
            len(item["episodes"]), "" if len(item["episodes"]) == 1 else "s"))
        return 0
    if action == "remove":
        print("removed" if watch.remove(args.target) else "no watch item " + str(args.target))
        return 0
    if action == "check":
        wlog = config.log("watch")

        def wdl(url):
            plan = pipeline.resolve(url, log=wlog)
            return pipeline.download(plan, log=wlog)

        target = (getattr(args, "target", "") or "").strip()
        if target:
            res = [watch.check(target, download=wdl, log=wlog)]
            if not res[0].get("ok") and res[0].get("error") == "no such watch item":
                print("no watch item " + target)
                return 1
        else:
            res = watch.check_all(download=wdl, log=wlog)
        new = sum(r.get("new", 0) for r in res if r.get("ok"))
        fails = sum(1 for r in res if not r.get("ok"))
        for r in res:
            if not r.get("ok"):
                print("  %-32s check failed (%s)" % (r.get("item", "?"), r.get("error", "")))
            elif r.get("new"):
                tail = (" (%d file(s))" % len(r.get("files") or [])) if r.get("files") else ""
                print("  %-32s %d new episode(s) downloaded%s" % (
                    r["item"], r["new"], tail))
            else:
                print("  %-32s no new episodes" % r["item"])
        print("checked %d watch item(s): %d new episode(s)%s" % (
            len(res), new, ", %d failed" % fails if fails else ""))
        return 0 if not fails else 1
    rows = watch.load()
    if not rows:
        print("not watching anything yet (add: fta watch add <show-url>)")
    for it in rows:
        eps = it.get("episodes")
        print("%-10s %-36s %3d episode(s)  %s" % (
            str(it.get("id") or ""), str(it.get("title") or "")[:36],
            len(eps) if isinstance(eps, list) else 0,
            str(it.get("url") or "")))
    return 0


def cmd_backup(args):
    from . import backup
    try:
        res = backup.create_backup(args.out or None)
    except Exception as ex:
        print("backup failed:", ex)
        return 1
    print("backup saved: %s (%d files, %d bytes)" % (
        res["path"], len(res["files"]), res["size"]))
    for f in res["files"]:
        print("  " + f)
    return 0


def cmd_restore(args):
    from . import backup
    try:
        res = backup.restore_backup(args.file, dry_run=bool(args.dry_run))
    except Exception as ex:
        print("restore failed:", ex)
        return 1
    for f in res["restored"]:
        print(("would restore: " if res["dry_run"] else "restored: ") + f)
    for f in res["skipped"]:
        print("skipped: " + f)
    print("restore%s: %d file(s)" % (" (dry run)" if res["dry_run"] else "",
                                     len(res["restored"])))
    return 0


def cmd_log(args):
    from . import diagnostics
    action = getattr(args, "action", "export") or "export"
    if action == "tail":
        try:
            n = max(1, int(getattr(args, "lines", 50) or 50))
        except (TypeError, ValueError):
            print("log: --lines must be a positive number")
            return 2
        path = config.logs_dir() / "fta.log"
        lines = config.tail_lines(path, limit=n)
        if not lines:
            print("no log entries yet (%s)" % path)
            return 0
        text = "\n".join(lines)
        if getattr(args, "redact", False):
            text = diagnostics.redact_text(text)
        print(text)
        return 0
    if action != "export":
        print("usage: fta log export [FILE] | fta log tail [-n N] [--redact]")
        return 1
    try:
        res = diagnostics.export_logs(args.target or None)
    except Exception as ex:
        print("log export failed:", ex)
        return 1
    print("redacted log saved: %s (%d lines, %d bytes)" % (
        res["path"], res["lines"], res["bytes"]))
    return 0


def cmd_settings(args):
    """Read or change saved settings (list, get KEY, set KEY VALUE)."""
    import json
    action = getattr(args, "action", "list") or "list"
    key = getattr(args, "key", "") or ""
    defaults = config.DEFAULTS
    if action == "list":
        vals = config.settings()
        if getattr(args, "json", False):
            print(json.dumps(vals, ensure_ascii=False, indent=1))
            return 0
        for k in sorted(vals):
            v = vals[k]
            if isinstance(v, bool):
                shown = "true" if v else "false"
            else:
                shown = str(v)
            print("%-26s %s" % (k, shown))
        return 0
    if not key:
        print("usage: fta settings get KEY | fta settings set KEY VALUE")
        return 2
    if key not in defaults:
        print("unknown setting: %s" % key)
        return 2
    if action == "get":
        v = config.settings().get(key, defaults[key])
        if getattr(args, "json", False):
            print(json.dumps(v, ensure_ascii=False))
        elif isinstance(v, bool):
            print("true" if v else "false")
        else:
            print(v)
        return 0
    if action == "set":
        raw_value = getattr(args, "value", None)
        if raw_value is None:
            print("usage: fta settings set KEY VALUE")
            return 2
        default = defaults[key]
        raw = str(raw_value)
        try:
            if isinstance(default, bool):
                low = raw.strip().lower()
                if low in ("1", "true", "yes", "on"):
                    value = True
                elif low in ("0", "false", "no", "off"):
                    value = False
                else:
                    raise ValueError("expected true/false")
            elif isinstance(default, int):
                value = int(raw.strip())
            elif isinstance(default, float):
                value = float(raw.strip())
            else:
                value = raw
        except ValueError as ex:
            print("invalid value for %s: %s" % (key, ex))
            return 2
        if key == "when_done" and value not in config.WHEN_DONE_CHOICES:
            print("invalid value for when_done: choose Nothing, Sleep or Shut down")
            return 2
        if key == "presets" and not config.valid_presets(value):
            print("invalid value for presets: expected a JSON object of "
                  "name -> {option: value}")
            return 2
        if key == "layout":
            try:
                layout_ok = isinstance(json.loads(value), dict)
            except (TypeError, ValueError):
                layout_ok = False
            if not layout_ok:
                print("invalid value for layout: expected a JSON object")
                return 2
        config.save_settings({key: value})
        print("%s = %s" % (key, json.dumps(value, ensure_ascii=False)))
        return 0
    print("usage: fta settings list | get KEY | set KEY VALUE")
    return 1


def cmd_update(args):
    """Refresh the engines in bin/: yt-dlp self-updates; ffmpeg/N_m3u8DL-RE
    are reinstalled from their latest builds with --force. --check asks
    GitHub Releases for a newer FTA version; --install downloads, verifies
    and installs it, then restarts FTA after this command exits. --rollback
    VERSION installs a different stable release; --beta includes pre-releases;
    --self-check looks the installation over and repairs what it can."""
    rollback_ver = str(getattr(args, "rollback", "") or "").strip()
    if rollback_ver:
        from . import updater
        try:
            rows = updater.rollback_releases()
        except Exception as ex:
            print("couldn't list FTA releases:", str(ex)[:200])
            return 1
        want = rollback_ver.lstrip("vV")
        row = next((r for r in rows if r.get("version") == want), None)
        if row is None:
            avail = ", ".join("v%s" % r["version"] for r in rows
                              if r.get("selectable")) or "none"
            print("no stable FTA release v%s was found (can install: %s)"
                  % (want, avail))
            return 1
        if not row.get("selectable"):
            print("can't install v%s: %s" % (want, row.get("why") or "not selectable"))
            return 1
        import os
        try:
            staged = updater.stage_update(row, rollback=True)
            updater.start_installer(staged, parent_pid=os.getpid())
        except Exception as ex:
            print("couldn't install v%s:" % want, str(ex)[:200])
            return 1
        print("update staged; FTA will install v%s and restart when this "
              "command exits" % want)
        return 0
    if getattr(args, "self_check", False):
        from . import updater
        found = updater.install_selfcheck(log=print)
        return 0 if found is not None else 1
    extras_failed = False
    if getattr(args, "extras", False):
        from . import bootstrap
        res = bootstrap.ensure_extras(
            quiet=False, force=bool(getattr(args, "force", False)))
        if res:
            print("optional tools: " + ", ".join(
                "%s=%s" % (k, ("ok" if v == "ok" else v))
                for k, v in res.items()))
        else:
            print("no optional tools to install")
        extras_failed = any(v != "ok" for v in res.values())
    if getattr(args, "tools", False):
        from . import bootstrap
        res = bootstrap.update_all_tools(log=print, force=True)
        bad = any(isinstance(r, str) and r.startswith(("kept", "couldn't"))
                  for r in res.values())
        if not res:
            print("no helper tools to check")
        elif not bad:
            print("helper tools checked")
        return 1 if (bad or extras_failed) else 0
    if getattr(args, "check", False) or getattr(args, "install", False) or \
            getattr(args, "beta", False):
        from . import updater
        res = updater.check(beta=True) if getattr(args, "beta", False) else updater.check()
        if not res.get("ok"):
            print("couldn't check for updates:", res.get("error") or "unknown error")
            return 1
        if res.get("update_available"):
            print("new FTA release available: v%s (you have %s)%s" % (
                res["latest"], res["current"],
                " [beta]" if res.get("prerelease") else ""))
            if res.get("url"):
                print("  " + res["url"])
            if getattr(args, "install", False):
                import os
                try:
                    staged = updater.stage_update(res)
                    updater.start_installer(staged, parent_pid=os.getpid())
                except Exception as ex:
                    print("couldn't install update:", str(ex)[:200])
                    return 1
                print("update staged; FTA will install it and restart when "
                      "this command exits")
        else:
            print("FTA %s is up to date (latest release: v%s)" % (
                res["current"], res["latest"]))
        return 1 if extras_failed else 0
    import subprocess
    from . import engines
    ydl = engines.ytdlp_path()
    if not ydl:
        print("yt-dlp is not installed (run the Setup wizard or FTA.bat again)")
        return 1
    print("updating yt-dlp ...")
    try:
        p = subprocess.run([ydl, "-U"], capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        print("  yt-dlp update timed out")
        return 1
    except OSError as ex:
        print("  yt-dlp update failed: %s" % ex)
        return 1
    out = ((p.stdout or "") + (p.stderr or "")).strip()
    for line in out.splitlines()[-3:]:
        print("  " + line)
    failed = p.returncode != 0 or extras_failed
    if p.returncode != 0:
        print("  yt-dlp update exited with status %d" % p.returncode)
    if args.force:
        from . import bootstrap
        try:
            bootstrap.install_ffmpeg(force=True)
            print("  ffmpeg/ffprobe: latest build installed")
        except Exception as ex:
            failed = True
            print("  ffmpeg reinstall failed: %s" % str(ex)[:120])
        try:
            bootstrap.install_nm3u8dl(force=True)
            print("  N_m3u8DL-RE: latest build installed")
        except Exception as ex:
            failed = True
            print("  N_m3u8DL-RE reinstall failed: %s" % str(ex)[:120])
    for t in ("yt-dlp", "ffmpeg", "N_m3u8DL-RE"):
        print("%-12s %s" % (t, "ok" if engines.find_tool(t) else "MISSING"))
    if getattr(args, "extras", False):
        for t in ("streamlink", "lux", "ytarchive", "aria2c", "deno"):
            print("%-12s %s" % (t, "ok" if engines.optional_tool(t)
                                else "optional/missing"))
    return 1 if failed else 0


def cmd_history(args):
    """List/search download history, with optional JSON, CSV or stats output."""
    import json
    from . import library
    query = " ".join(getattr(args, "query", None) or []).strip()
    ok_filter = None
    if getattr(args, "failed", False) and not getattr(args, "ok_only", False):
        ok_filter = False
    elif getattr(args, "ok_only", False) and not getattr(args, "failed", False):
        ok_filter = True
    elif getattr(args, "ok_only", False) and getattr(args, "failed", False):
        print("history: choose either --ok or --failed, not both")
        return 2
    cutoff = ""
    since = (getattr(args, "since", "") or "").strip()
    try:
        days = int(getattr(args, "days", 0) or 0)
    except (TypeError, ValueError):
        print("history: --days must be a positive number")
        return 2
    if since or days:
        import datetime as _dt
        import time as _time
        if since:
            parsed = None
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
                try:
                    parsed = _dt.datetime.strptime(since.replace("T", " "), fmt)
                    break
                except ValueError:
                    continue
            if parsed is None:
                print("history: invalid --since (use YYYY-MM-DD or 'YYYY-MM-DD HH:MM')")
                return 2
            cutoff = parsed.strftime("%Y-%m-%d %H:%M:%S")
        if days:
            if days < 1:
                print("history: --days must be 1 or more")
                return 2
            dcut = _dt.datetime.fromtimestamp(
                _time.time() - days * 86400).strftime("%Y-%m-%d %H:%M:%S")
            cutoff = max(cutoff, dcut) if cutoff else dcut
    rows = library.search_history(
        query, limit=int(getattr(args, "limit", 0) or 0), ok=ok_filter,
        service=getattr(args, "service", "") or "", since=cutoff)
    csv_path = getattr(args, "csv", "") or ""
    if csv_path:
        try:
            n = library.export_history_csv(csv_path, rows=rows)
        except OSError as ex:
            print("history export failed:", ex)
            return 1
        if not getattr(args, "json", False):
            print("exported %d history row(s) to %s" % (n, csv_path))
    if getattr(args, "json", False) and getattr(args, "stats", False):
        print(json.dumps(library.history_stats(rows), ensure_ascii=False,
                         indent=1))
        return 0
    if getattr(args, "json", False):
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return 0
    if getattr(args, "stats", False):
        st = library.history_stats(rows)
        print("history: %d download(s), %d ok, %d failed, %d file(s)" % (
            st["total"], st["ok"], st["failed"], st["files"]))
        if st["last"]:
            print("last download:", st["last"])
        for name, bucket in st["services"].items():
            print("  %-20s %4d total (%d ok, %d failed)" % (
                name[:20], bucket["total"], bucket["ok"], bucket["failed"]))
        return 0
    if csv_path:
        return 0
    if not rows:
        print("no history entries matched %r" % query if query
              else "no download history yet")
        return 0
    for r in rows:
        files = r.get("files") or []
        tail = ""
        if files:
            tail = str(files[0]).replace("\\", "/").rsplit("/", 1)[-1]
        elif r.get("error"):
            tail = str(r["error"])
        status = "" if r.get("ok", True) else " [failed]"
        print("%-19s %-14s %s%s  (%d file(s)) %s" % (
            str(r.get("at") or "")[:19],
            str(r.get("service_name") or r.get("service") or "-")[:14],
            str(r.get("title") or "")[:56], status, len(files), tail[:70]))
    print("%d history entr%s" % (len(rows), "y" if len(rows) == 1 else "ies"))
    return 0


def cmd_playlist(args):
    """Export existing library media to an extended M3U8 playlist."""
    from . import library
    out = getattr(args, "out", None) or str(
        config.downloads_dir() / "fta-library.m3u8")
    try:
        n = library.export_playlist(
            out, root=getattr(args, "root", None) or None,
            query=getattr(args, "search", "") or "",
            service=getattr(args, "service", "") or "")
    except OSError as ex:
        print("playlist export failed:", ex)
        return 1
    print("playlist: %d file(s) -> %s" % (n, out))
    return 0


def cmd_verify(args):
    """Re-hash the library against the archive sidecars; flag missing/corrupt."""
    import json
    from . import library
    root = getattr(args, "library", None) or None
    report = library.verify(root=root)
    if getattr(args, "json", False):
        print(json.dumps(report, ensure_ascii=False, indent=1))
    else:
        for r in report["rows"]:
            if r["status"] == "missing":
                print("missing: %s" % r["file"])
            elif r["status"] == "corrupt":
                print("corrupt: %s (sidecar sha256 mismatch)" % r["file"])
        print("verified %d file(s): %d ok, %d missing, %d corrupt" % (
            report["checked"], report["ok"], report["missing"], report["corrupt"]))
    return 0 if not (report["missing"] or report["corrupt"]) else 1


def cmd_repair(args):
    """Re-download missing/corrupt library files from history."""
    import json
    from . import library
    as_json = bool(getattr(args, "json", False))
    log = config.log("repair")
    if not as_json:
        log.listeners.append(lambda line: print("  " + line.split("] ", 1)[-1]))
    res = library.repair(root=getattr(args, "root", None) or None,
                         dry_run=bool(getattr(args, "dry_run", False)), log=log)
    if as_json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        for row in res["rows"]:
            if row["action"] == "skipped":
                print("skipped: %s (%s)" % (row["file"], row.get("error", "")))
            elif row["action"] == "failed":
                print("failed: %s (%s)" % (row["file"], row.get("error", "")))
            elif row["action"] == "would-repair":
                print("would repair: %s (%s)" % (row["file"], row["status"]))
            elif row["action"] == "repaired":
                print("repaired: %s -> %s" % (row["file"], ", ".join(row.get("files") or [])))
                if row.get("backup"):
                    print("  corrupt copy kept at %s" % row["backup"])
        print("repair%s: %d planned, %d repaired, %d failed, %d skipped" % (
            " (dry run)" if res["dry_run"] else "", res["planned"], res["repaired"],
            res["failed"], res["skipped"]))
    return 0 if not res["failed"] else 1


def cmd_organize(args):
    """Move library files into the Show/Season folder layout."""
    import json
    from . import library
    layout = getattr(args, "layout", None) or config.settings().get("library_layout") or "plex"
    as_json = bool(getattr(args, "json", False))
    log = config.log("organize")
    if as_json:
        log.listeners = []
    res = library.organize(layout=layout, root=getattr(args, "root", None) or None,
                           dry_run=bool(getattr(args, "dry_run", False)),
                           log=log)
    if as_json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        for row in res["planned"]:
            print("would move: %s -> %s" % (row["file"], row["target"]))
        for row in res["skipped"]:
            print("skipped: %s (%s)" % (row["file"], row.get("reason", "target exists")))
        for row in res["errors"]:
            print("error: %s (%s)" % (row["file"], row.get("error", "")))
        print("organize%s [%s]: %d moved, %d planned, %d skipped, %d errors" % (
            " (dry run)" if res["dry_run"] else "", layout, res["moved"],
            len(res["planned"]), len(res["skipped"]), len(res["errors"])))
    return 0 if not res["errors"] else 1


def cmd_dupes(args):
    """Find duplicate library files by SHA-256 (optionally remove extras)."""
    import json
    from . import library
    root = getattr(args, "root", None) or None
    groups = library.find_duplicates(root=root)
    as_json = bool(getattr(args, "json", False))
    removed = None
    if getattr(args, "delete", False):
        removed = library.remove_duplicates(root=root, dry_run=False,
                                            log=config.log("dupes"))
    if as_json:
        print(json.dumps({"groups": groups, "removed": removed},
                         ensure_ascii=False, indent=1))
        return 0
    if not groups:
        print("no duplicate files found")
        return 0
    for g in groups:
        print("duplicate group %s:" % g["sha256"][:16])
        for f in g["files"]:
            print("  " + f)
    if removed is not None:
        for f in removed["removed"]:
            print("removed duplicate:", f)
        print("removed %d duplicate file(s), kept %d" % (
            len(removed["removed"]), len(removed["kept"])))
    else:
        print("%d duplicate group(s); re-run with --delete to remove the extra copies" % len(groups))
    return 0


def cmd_sub(args):
    """Subscriptions: feeds/podcasts/playlists auto-download unseen entries."""
    from . import subscriptions
    action = args.action or "list"
    log = config.log("cli")
    log.listeners.append(lambda line: print("  " + line.split("] ", 1)[-1]))
    if action == "add":
        if not args.target:
            print("usage: fta sub add <feed-or-playlist-url> [--limit N] "
                  "[--keep-latest N] [--audio] [--backlog]")
            return 2
        try:
            item = subscriptions.add(
                args.target, title=args.title or "", backlog=bool(args.backlog),
                limit=int(args.limit), keep_latest=int(args.keep_latest),
                audio_only=bool(args.audio), log=log)
        except Exception as ex:
            print("failed:", ex)
            return 2
        print("subscribed %s (%s) - %d seen entries, newest %s per check at most%s" % (
            item["title"], item["id"], len(item.get("seen") or []),
            item.get("limit") if item.get("limit") else "all",
            ", keeping latest %d" % item["keep_latest"] if item.get("keep_latest") else ""))
        return 0
    if action == "remove":
        print("removed" if subscriptions.remove(args.target or "") else
              "no subscription " + str(args.target))
        return 0
    if action == "import":
        if not args.target:
            print("usage: fta sub import <file.opml>")
            return 2
        try:
            res = subscriptions.import_opml(
                args.target, backlog=bool(args.backlog), limit=int(args.limit),
                keep_latest=int(args.keep_latest), audio_only=bool(args.audio),
                log=log)
        except Exception as ex:
            print("failed:", ex)
            return 2
        for row in res["added"]:
            print("  + %-34s %s" % (row["title"][:34], row["url"]))
        for row in res["failed"]:
            print("  failed: %s (%s)" % (row["url"], row["error"]))
        print("imported %d subscription(s), %d already present, %d failed" % (
            len(res["added"]), res["skipped"], len(res["failed"])))
        return 0 if not res["failed"] else 1

    def dl(url, audio_only=False):
        plan = pipeline.resolve(url, log=log)
        return pipeline.download(plan, log=log,
                                 audio_only=(True if audio_only else None))

    if action == "check":
        if args.target:
            res = [subscriptions.check(args.target, download=dl, log=log)]
        else:
            res = subscriptions.check_all(download=dl, log=log)
        new = sum(r.get("new", 0) for r in res if r.get("ok"))
        fails = sum(1 for r in res if not r.get("ok"))
        for r in res:
            if not r.get("ok"):
                print("  %-32s check failed (%s)" % (r.get("item", "?"), r.get("error", "")))
            elif r.get("new"):
                tail = " (%d file(s), %d old pruned)" % (
                    len(r.get("files") or []), r.get("pruned") or 0) if (
                    r.get("files") or r.get("pruned")) else ""
                print("  %-32s %d new item(s)%s" % (r["item"], r["new"], tail))
            elif r.get("error"):
                print("  %-32s no new items (%s)" % (r["item"], r.get("error")))
            else:
                print("  %-32s no new items" % r["item"])
        print("checked %d subscription(s): %d new item(s)%s" % (
            len(res), new, ", %d failed" % fails if fails else ""))
        return 0 if not fails else 1
    rows = subscriptions.load()
    if not rows:
        print("no subscriptions yet (add: fta sub add <feed-or-playlist-url>)")
    for it in rows:
        print("%-10s %-36s %3d seen  %s" % (
            it["id"], (it.get("title") or "")[:36],
            len(it.get("seen") or []), it["url"]))
    return 0


def cmd_archive(args):
    """Internet Archive search and Wayback Machine snapshot lookup."""
    from . import archiver
    action = args.action or "search"
    target = " ".join(args.target or []).strip()
    log = config.log("archive")
    log.listeners.append(lambda line: print("  " + line.split("] ", 1)[-1]))
    if action == "search":
        if not target:
            print("usage: fta archive search <query> [--rows N] [--mediatype movies]")
            return 2
        try:
            docs = archiver.archive_search(target, rows=int(args.rows or 20),
                                           mediatype=args.mediatype or "", log=log)
        except Exception as ex:
            print("failed:", ex)
            return 2
        if not docs:
            print("no Internet Archive items found for", target)
            return 1
        for d in docs:
            print("%-36s %s" % ((d["title"] or d["identifier"])[:36], d["url"]))
        print("%d item(s)" % len(docs))
        return 0
    if action == "wayback":
        if not target:
            print("usage: fta archive wayback <url> [--timestamp YYYYMMDD] [--download]")
            return 2
        info = archiver.wayback_lookup(target, timestamp=args.timestamp or "")
        if not info:
            print("no Wayback Machine snapshot found for", target)
            return 1
        print("snapshot:", info["url"])
        print("timestamp:", info["timestamp"], "status:", info["status"])
        if args.download:
            try:
                plan = pipeline.resolve(info["url"], log=log)
                res = pipeline.download(plan, outdir=args.out or None, log=log,
                                        archive_mode=True)
            except Exception as ex:
                print("failed:", ex)
                return 2
            print("saved:", ", ".join(res.get("files") or []) or "(nothing)")
            return 0 if res.get("files") else 1
        return 0
    return 1


def cmd_dvr(args):
    """Scheduled live recordings: add, list, remove, cancel, channels, tick, run."""
    import time as _time
    from . import dvr
    action = args.action or "list"
    log = config.log("dvr")
    log.listeners.append(lambda line: print("  " + line.split("] ", 1)[-1]))
    if action == "add":
        if not args.target or not args.at:
            print("usage: fta dvr add <live-channel-url> --at 'YYYY-MM-DD HH:MM' "
                  "[--duration 3600|90m|2h] [--pad-start S] [--pad-end S] "
                  "[--recur daily|weekly|weekdays] [--title T]")
            return 2
        try:
            job = dvr.add(args.target, args.at, duration=args.duration,
                          pad_start=args.pad_start, pad_end=args.pad_end,
                          recur=args.recur, title=args.title or "",
                          service=args.service or "", log=log)
        except Exception as ex:
            print("failed:", ex)
            return 2
        print("scheduled %s (%s) at %s for %ds%s" % (
            job["title"], job["id"],
            _time.strftime("%Y-%m-%d %H:%M:%S", _time.localtime(job["start_at"])),
            job["duration"], (" (%s)" % job["recur"]) if job.get("recur") else ""))
        return 0
    if action == "remove":
        print("removed" if dvr.remove(args.target or "") else "no recording " + str(args.target))
        return 0
    if action == "cancel":
        print("canceled" if dvr.cancel(args.target or "") else "no scheduled recording " + str(args.target))
        return 0
    if action == "channels":
        rows = dvr.channels(args.target or "", log=log)
        for r in rows:
            print("%-8s %-34s %s" % (r["service"], (r.get("title") or "")[:34], r["url"]))
        print("%d live channel(s)" % len(rows))
        return 0 if rows else 1

    def dl(url, duration=0, job_id=""):
        plan = pipeline.resolve(url, log=log)
        return pipeline.download(plan, log=log, duration=int(duration or 0))

    if action == "tick":
        res = dvr.tick(download=dl, log=log)
        failed = 0
        for s in res["started"]:
            if s.get("ok") is False:
                failed += 1
                print("recording failed: %s (%s) -> %s" % (
                    s["title"], s.get("error", "failed"), s["url"]))
            else:
                print("recording %s (%ds) -> %s" % (s["title"], s["duration"], s["url"]))
        for m in res["missed"]:
            print("missed:", m)
        print("dvr tick: %d started, %d missed%s" % (
            len(res["started"]), len(res["missed"]),
            (", %d failed" % failed) if failed else ""))
        return 0 if not failed else 1
    if action == "run":
        interval = max(1, int(args.interval or 5))
        print("DVR scheduler running every %ds (Ctrl+C to stop)" % interval)
        try:
            while True:
                res = dvr.tick(download=dl, log=log)
                for s in res["started"]:
                    print("recording %s (%ds) -> %s" % (s["title"], s["duration"], s["url"]))
                for m in res["missed"]:
                    print("missed:", m)
                _time.sleep(interval)
        except KeyboardInterrupt:
            print("DVR scheduler stopped")
        return 0
    rows = dvr.load()
    if not rows:
        print("no scheduled recordings (add: fta dvr add <url> --at 'YYYY-MM-DD HH:MM')")
    for it in rows:
        try:
            start_at = int(it.get("start_at") or 0)
        except (TypeError, ValueError):
            start_at = 0
        try:
            duration = int(it.get("duration") or 0)
        except (TypeError, ValueError):
            duration = 0
        when = _time.strftime("%Y-%m-%d %H:%M", _time.localtime(start_at))
        print("%-10s %-16s %-10s %-9s %5ds %-8s %-30s %s" % (
            str(it.get("id") or ""), when, str(it.get("status") or ""),
            it.get("recur") or "once", duration,
            it.get("service") or "-", str(it.get("title") or "")[:30],
            str(it.get("url") or "")))
    return 0


def cmd_find(args):
    """Paste-a-title discovery across streaming services (JustWatch), TVmaze,
    the FTA registry and the local library."""
    import json as _json
    from . import discovery
    q = " ".join(args.query or []).strip()
    if not q:
        print("usage: fta find <title> [--region AU] [--json]")
        return 2
    region = getattr(args, "region", "") or ""
    try:
        res = discovery.discover(
            q, region=region,
            fetch_availability=discovery.search_availability)
    except Exception as ex:
        print("failed:", ex)
        return 2
    if getattr(args, "json", False):
        print(_json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if (res["shows"] or res["local"] or res.get("availability")) else 1
    print("Search: %s%s" % (res["query"], (" [%s]" % res["region"]) if res["region"] else ""))
    availability = res.get("availability") or []
    if availability:
        print("Available across services%s:" % (
            (" (%s)" % (res["region"] or "AU"))))
        for i, row in enumerate(availability, 1):
            year = (" (%s)" % row["year"]) if row.get("year") else ""
            print("%d. %s%s [%s]" % (i, row.get("title") or "?",
                                      year, row.get("object_type") or "Title"))
            if row.get("summary"):
                print("   " + row["summary"][:150])
            for p in row.get("providers") or []:
                print("   %-32s %-14s%s  %s" % (
                    (p.get("name") or "?")[:32], p.get("kind_label") or "",
                    (" [FTA queue]" if p.get("queueable") else ""),
                    p.get("url") or ""))
            if row.get("justwatch_url"):
                print("   more info: " + row["justwatch_url"])
    if not res["shows"] and not availability:
        print("  no shows/movies matched")
    if not availability:
        for i, show in enumerate(res["shows"], 1):
            year = (" (%s)" % show["year"]) if show.get("year") else ""
            net = (" - %s" % show["network"]) if show.get("network") else ""
            print("%d. %s%s%s" % (i, show.get("name") or "?", year, net))
            if show.get("summary"):
                print("   " + show["summary"][:150])
            for svc in show.get("services") or []:
                print("   service: %s (%s)%s" % (
                    svc["name"], svc["id"],
                    ("  " + svc["search_url"]) if svc.get("search_url") else ""))
    if res["local"]:
        print("Local matches:")
        for row in res["local"]:
            print("  [%s] %s  %s" % (row["kind"], row["title"], row["url"]))
    if res["search_links"] and not availability:
        print("Search links:")
        for row in res["search_links"]:
            print("  %-18s %s" % (row["name"][:18], row["url"]))
    return 0 if (res["shows"] or res["local"] or availability) else 1


def cmd_doctor(args):
    import json
    import platform
    from . import cookies, keys, licenses, relay, freeproxy, engines
    as_json = bool(getattr(args, "json", False))
    info = {
        "version": VERSION,
        "python": platform.python_version(),
        "system": platform.system(),
        "home": str(config.install_dir()),
        "tools": {},
        "libraries": {},
        "key_layer": {},
        "relays": {},
    }
    import importlib
    try:
        importlib.import_module("tkinter")
        tk = "ok"
    except Exception:
        tk = "missing"
    info["tkinter"] = tk
    for t in ("yt-dlp", "ffmpeg", "ffprobe", "N_m3u8DL-RE"):
        info["tools"][t] = "ok" if engines.find_tool(t) else "MISSING"
    info["optional_tools"] = {
        t: ("ok" if engines.optional_tool(t) else "optional/missing")
        for t in ("streamlink", "lux", "ytarchive", "aria2c", "deno")
    }
    try:
        libs_dir = config.libs_dir()
        if libs_dir.is_dir() and str(libs_dir) not in sys.path:
            sys.path.insert(0, str(libs_dir))
    except Exception:
        pass
    for mod in ("requests", "socks", "Crypto", "pywidevine"):
        try:
            importlib.import_module(mod)
            info["libraries"][mod] = "ok"
        except Exception:
            info["libraries"][mod] = "missing"
    try:
        kst = keys.status()
        info["key_layer"] = {
            "ready": bool(kst["ready"]), "device": kst["device"] or "",
            "state": "ready" if kst["ready"] else "waiting for a device file",
        }
    except Exception as ex:
        info["key_layer"] = {"ready": False, "device": "",
                             "state": "error (%s)" % ex}
    from . import registry as _reg
    drm_count = len(_reg.drm_services())
    total_svcs = len(_reg.all_services())
    info["services"] = {
        "curated": len(_reg.curated_services()),
        "yt_dlp_catalogue": len(_reg.catalogue_services()),
        "total": total_svcs,
    }
    info["key_layer_coverage"] = {"drm_services": drm_count, "services": total_svcs}
    cfg = config.settings()
    info["relays"] = {
        "user": len(relay.load_relays()),
        "free_pools": sorted(freeproxy.load_cache().keys()),
        "use_free_relays": bool(cfg.get("use_free_relays", False)),
    }
    info["cookies"] = len(cookies.status())
    info["license_endpoints"] = len(licenses.load_map())
    if as_json:
        print(json.dumps(info, ensure_ascii=False, indent=1))
        return 0
    print("FTA %s | Python %s | %s" % (info["version"], info["python"], info["system"]))
    print("home:", info["home"])
    print("tkinter:", tk)
    print("tools:", ", ".join("%s=%s" % kv for kv in info["tools"].items()))
    print("optional tools:", ", ".join(
        "%s=%s" % kv for kv in info["optional_tools"].items()))
    print("services: %d curated + %d yt-dlp catalogue = %d" % (
        info["services"]["curated"], info["services"]["yt_dlp_catalogue"],
        info["services"]["total"]))
    print("libraries:", ", ".join("%s=%s" % kv for kv in info["libraries"].items()))
    kl = info["key_layer"]
    print("key layer:", kl.get("state", ""), "| device:", kl.get("device") or "not set")
    print("key layer coverage: %d of %d services declare protected streams"
          % (drm_count, total_svcs))
    rel = info["relays"]
    print("relays: user=%d free_pools=%s use_free_relays=%s" % (
        rel["user"], ",".join(rel["free_pools"]) or "none", rel["use_free_relays"]))
    print("cookies:", info["cookies"], "service session(s)")
    print("license endpoints:", info["license_endpoints"])
    return 0


def main(argv=None):
    try:
        return _main(argv)
    except FtaError as ex:
        print("error:", ex)
        return 2


def _main(argv=None):
    _utf8_out()
    ap = argparse.ArgumentParser(prog="fta")
    ap.add_argument("--version", action="version", version="FTA " + VERSION)
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("probe")
    p.add_argument("url")
    p.add_argument("--json", action="store_true",
                   help="print the resolved plan as JSON")
    g = sub.add_parser("get")
    g.add_argument("url")
    g.add_argument("--json", action="store_true",
                   help="print the download result as JSON (logs suppressed)")
    g.add_argument("--out", default=None)
    g.add_argument("--audio", action="store_true",
                   help="extract audio only (format from Settings > Audio)")
    g.add_argument("--duration", type=int, default=0,
                   help="cap the recording at N seconds (live taping)")
    g.add_argument("--hook", default="", help="post-download command ({file} {title} {service})")
    g.add_argument("--archive", action="store_true",
                   help="archive mode: save the source page snapshot + metadata hash")
    _add_download_opts(g)
    b = sub.add_parser("batch")
    b.add_argument("file", help="text file with one URL per line (- for stdin)")
    b.add_argument("--out", default=None)
    b.add_argument("--audio", action="store_true",
                   help="extract audio only (format from Settings > Audio)")
    b.add_argument("--duration", type=int, default=0,
                   help="cap each recording at N seconds (live taping)")
    b.add_argument("--hook", default="", help="post-download command ({file} {title} {service})")
    b.add_argument("--archive", action="store_true",
                   help="archive mode: save the source page snapshot + metadata hash")
    b.add_argument("--skip-existing", dest="skip_existing", action="store_true",
                   help="skip URLs already in history whose downloaded file still exists")
    b.add_argument("--dry-run", dest="dry_run", action="store_true",
                   help="list the URLs and what --skip-existing would skip, without downloading")
    b.add_argument("--jobs", type=int, default=1,
                   help="download up to N URLs in parallel (default 1)")
    _add_download_opts(b)
    w = sub.add_parser("watch")
    w.add_argument("action", nargs="?", default="list", choices=["add", "list", "remove", "check"])
    w.add_argument("target", nargs="?", default="",
                   help="show URL for add / watch id for remove or check")
    w.add_argument("--backlog", action="store_true",
                   help="also queue everything already listed")
    cp = sub.add_parser("completion", help="print a bash or PowerShell completion script")
    cp.add_argument("shell", nargs="?", default="bash",
                    choices=["bash", "powershell"])
    s = sub.add_parser("services")
    s.add_argument("--region", default=None)
    s.add_argument("--status", default="", help="filter: ok|blocked|dead")
    s.add_argument("--search", default="", metavar="TEXT",
                   help="only show services matching name/id/host/category/access/note")
    s.add_argument("--origin", default="",
                   choices=["", "curated", "yt-dlp", "catalogue"],
                   help="filter by curated services or the generated yt-dlp catalogue")
    s.add_argument("--check", action="store_true",
                   help="live-check services (slow sweep, verdicts saved)")
    s.add_argument("--workers", type=int, default=8)
    s.add_argument("--json", action="store_true", help="print services/report as JSON")
    r = sub.add_parser("relay")
    r.add_argument("action", choices=["add", "list", "check", "remove", "route", "free",
                                      "speed", "bench", "best"])
    r.add_argument("id", nargs="?", default=None)
    r.add_argument("region", nargs="?", default="")
    r.add_argument("url", nargs="?", default="")
    r.add_argument("--note", default="")
    r.add_argument("--service", default="")
    r.add_argument("--relay-id", dest="relay_id", default="")
    c = sub.add_parser("cookies")
    c.add_argument("action", choices=["list", "import", "remove", "check", "from-browser"])
    c.add_argument("service", nargs="?", default="")
    c.add_argument("value", nargs="?", default="")
    c.add_argument("--domain", default="")
    c.add_argument("--browser", default="",
                   choices=["", "firefox", "waterfox", "librewolf", "palemoon",
                            "chrome", "edge", "brave", "opera", "vivaldi", "chromium"])
    d = sub.add_parser("cdm")
    d.add_argument("action", nargs="?", default="status", choices=["status", "set", "remote"])
    d.add_argument("service", nargs="?", default="")
    lic = sub.add_parser("license")
    lic.add_argument("action", choices=["list", "set", "remove"])
    lic.add_argument("service", nargs="?", default="")
    lic.add_argument("region", nargs="?", default="")
    lic.add_argument("--header", action="append", default=[])
    kk = sub.add_parser("key",
                        help="saved content keys (decrypt without a license call)")
    kk.add_argument("action", nargs="?", default="list", choices=["list", "add", "remove", "fetch"])
    kk.add_argument("kid_key", nargs="?", default="")
    kk.add_argument("extra", nargs="?", default="")
    dc = sub.add_parser("doctor")
    dc.add_argument("--json", action="store_true", help="print the report as JSON")
    u = sub.add_parser("update")
    u.add_argument("--force", action="store_true",
                   help="also reinstall ffmpeg/N_m3u8DL-RE from their latest builds")
    u.add_argument("--check", action="store_true",
                   help="check GitHub Releases for a newer FTA version")
    u.add_argument("--install", action="store_true",
                   help="download, verify and install a newer FTA release, "
                        "then restart (implies --check)")
    u.add_argument("--rollback", metavar="VERSION", default="",
                   help="install a different stable FTA release (e.g. 1.1.4)")
    u.add_argument("--beta", action="store_true",
                   help="include GitHub pre-releases when checking for an update")
    u.add_argument("--self-check", dest="self_check", action="store_true",
                   help="check the installation and repair what can be repaired")
    u.add_argument("--tools", action="store_true",
                   help="check every helper tool (ffmpeg, N_m3u8DL-RE) for a newer build")
    u.add_argument("--extras", action="store_true",
                   help="install optional helper tools (Streamlink, Lux, ytarchive, "
                        "aria2c, Deno) for extra site coverage")
    bk = sub.add_parser("backup")
    bk.add_argument("--out", default=None)
    rs = sub.add_parser("restore")
    rs.add_argument("file")
    rs.add_argument("--dry-run", dest="dry_run", action="store_true")
    lg = sub.add_parser("log")
    lg.add_argument("action", nargs="?", default="export", choices=["export", "tail"])
    lg.add_argument("target", nargs="?", default="")
    lg.add_argument("-n", "--lines", type=int, default=50,
                    help="number of lines to show with 'log tail' (default 50)")
    lg.add_argument("--redact", action="store_true",
                    help="mask tokens and usernames in 'log tail' output")
    st = sub.add_parser("settings", help="read or change saved settings")
    st.add_argument("action", nargs="?", default="list",
                    choices=["list", "get", "set"])
    st.add_argument("key", nargs="?", default="")
    st.add_argument("value", nargs="?", default=None)
    st.add_argument("--json", action="store_true",
                    help="print settings/values as JSON")
    hs = sub.add_parser("history",
                        help="list/search download history; JSON, CSV and stats output")
    hs.add_argument("query", nargs="*", help="optional words to filter on")
    hs.add_argument("--limit", type=int, default=0,
                    help="show at most N entries (0 = all)")
    hs.add_argument("--json", action="store_true", help="print matching rows as JSON")
    hs.add_argument("--csv", default="", help="export matching rows to a CSV file")
    hs.add_argument("--stats", action="store_true",
                    help="print summary counts (total, ok/failed, per-service)")
    hs.add_argument("--ok", dest="ok_only", action="store_true",
                    help="only show successful downloads")
    hs.add_argument("--failed", action="store_true",
                    help="only show failed downloads")
    hs.add_argument("--service", default="", metavar="SVC",
                    help="only show entries for this service id or name")
    hs.add_argument("--since", default="", metavar="WHEN",
                    help="only show entries at/after WHEN (YYYY-MM-DD or 'YYYY-MM-DD HH:MM')")
    hs.add_argument("--days", type=int, default=0, metavar="N",
                    help="only show entries from the last N days")
    pl = sub.add_parser("playlist",
                        help="export existing library media as an .m3u8 playlist")
    pl.add_argument("--out", default=None,
                    help="playlist path (default: downloads/fta-library.m3u8)")
    pl.add_argument("--root", default=None,
                    help="library folder to scan (default: settings/downloads)")
    pl.add_argument("--search", default="",
                    help="only include entries matching all words")
    pl.add_argument("--service", default="",
                    help="only include entries from this service id/name")
    vp = sub.add_parser("verify")
    vp.add_argument("--library", default=None,
                    help="verify a library folder (also scans its sidecars)")
    vp.add_argument("--json", action="store_true", help="print the report as JSON")
    rp = sub.add_parser("repair")
    rp.add_argument("--root", default=None)
    rp.add_argument("--dry-run", dest="dry_run", action="store_true")
    rp.add_argument("--json", action="store_true", help="print the report as JSON")
    og = sub.add_parser("organize")
    og.add_argument("--layout", default=None,
                    choices=["plex", "jellyfin", "kodi", "flat"])
    og.add_argument("--root", default=None)
    og.add_argument("--dry-run", dest="dry_run", action="store_true")
    og.add_argument("--json", action="store_true", help="print the report as JSON")
    dp = sub.add_parser("dupes")
    dp.add_argument("--root", default=None)
    dp.add_argument("--delete", action="store_true")
    dp.add_argument("--json", action="store_true", help="print the report as JSON")
    sb = sub.add_parser("sub")
    sb.add_argument("action", nargs="?", default="list",
                    choices=["add", "list", "remove", "check", "import"])
    sb.add_argument("target", nargs="?", default="",
                    help="feed/playlist URL for add, id for remove/check, OPML file for import")
    sb.add_argument("--title", default="")
    sb.add_argument("--limit", type=int, default=1,
                    help="newest N unseen entries per check (0 = all)")
    sb.add_argument("--keep-latest", dest="keep_latest", type=int, default=0,
                    help="keep only the newest N downloaded items (0 = unlimited)")
    sb.add_argument("--audio", action="store_true",
                    help="extract audio only (format from Settings > Audio)")
    sb.add_argument("--backlog", action="store_true",
                    help="queue everything already listed on the first check")
    ar = sub.add_parser("archive")
    ar.add_argument("action", nargs="?", default="search",
                    choices=["search", "wayback"])
    ar.add_argument("target", nargs="+", help="search query or URL")
    ar.add_argument("--rows", type=int, default=20)
    ar.add_argument("--mediatype", default="")
    ar.add_argument("--timestamp", default="")
    ar.add_argument("--download", action="store_true",
                    help="resolve + download the Wayback snapshot (archive mode)")
    ar.add_argument("--out", default=None)
    dv = sub.add_parser("dvr")
    dv.add_argument("action", nargs="?", default="list",
                    choices=["add", "list", "remove", "cancel", "channels", "tick", "run"])
    dv.add_argument("target", nargs="?", default="",
                    help="channel URL for add / job id for remove/cancel / service for channels")
    dv.add_argument("--at", default="",
                    help="local time: 'YYYY-MM-DD HH:MM', 'HH:MM', 'now', 'in 30m'")
    dv.add_argument("--duration", default="3600",
                    help="recording length in seconds or e.g. 90m, 2h")
    dv.add_argument("--pad-start", dest="pad_start", type=int, default=0)
    dv.add_argument("--pad-end", dest="pad_end", type=int, default=0)
    dv.add_argument("--recur", default="", choices=["", "daily", "weekly", "weekdays"])
    dv.add_argument("--title", default="")
    dv.add_argument("--service", default="")
    dv.add_argument("--interval", type=int, default=5)
    fp = sub.add_parser("find")
    fp.add_argument("query", nargs="+", help="show or movie title")
    fp.add_argument("--region", default="")
    fp.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "probe":
        return cmd_probe(a)
    if a.cmd == "get":
        return cmd_get(a)
    if a.cmd == "batch":
        return cmd_batch(a)
    if a.cmd == "services":
        return cmd_services(a)
    if a.cmd == "relay":
        if a.action == "add" and not (a.id and a.region and a.url):
            print("usage: fta relay add ID REGION URL")
            return 2
        if a.action == "route" and not (a.service or a.id):
            print("usage: fta relay route SERVICE RELAY")
            return 2
        return cmd_relay(a)
    if a.cmd == "cookies":
        return cmd_cookies(a)
    if a.cmd == "cdm":
        return cmd_cdm(a)
    if a.cmd == "license":
        return cmd_license(a)
    if a.cmd == "key":
        return cmd_key(a)
    if a.cmd == "watch":
        return cmd_watch(a)
    if a.cmd == "doctor":
        return cmd_doctor(a)
    if a.cmd == "completion":
        return cmd_completion(a)
    if a.cmd == "update":
        return cmd_update(a)
    if a.cmd == "backup":
        return cmd_backup(a)
    if a.cmd == "restore":
        return cmd_restore(a)
    if a.cmd == "log":
        return cmd_log(a)
    if a.cmd == "settings":
        return cmd_settings(a)
    if a.cmd == "history":
        return cmd_history(a)
    if a.cmd == "playlist":
        return cmd_playlist(a)
    if a.cmd == "verify":
        return cmd_verify(a)
    if a.cmd == "repair":
        return cmd_repair(a)
    if a.cmd == "organize":
        return cmd_organize(a)
    if a.cmd == "dupes":
        return cmd_dupes(a)
    if a.cmd == "sub":
        return cmd_sub(a)
    if a.cmd == "archive":
        return cmd_archive(a)
    if a.cmd == "dvr":
        return cmd_dvr(a)
    if a.cmd == "find":
        return cmd_find(a)
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
