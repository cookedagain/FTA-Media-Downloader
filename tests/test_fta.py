import io
import json
import hashlib
import os
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fta import config, keys as drm, engines, pipeline, registry  # noqa: E402
from fta.model import MediaPlan, StreamVariant, ResolveError  # noqa: E402
from fta.queue import DownloadQueue  # noqa: E402
from fta.resolvers import generic, previews  # noqa: E402


class TempHome(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_home = os.environ.get("FTA_HOME")
        os.environ["FTA_HOME"] = self.tmp.name
        config.reset_cache()
        try:
            from fta.resolvers import au as _au, fast as _fast
            _au._EPG_CACHE.update({"at": 0.0, "data": []})
            _au._AUTH_KEY_CACHE.update({"at": 0.0, "key": ""})
            _fast._LINEUP_CACHE.update({"at": 0.0, "data": []})
        except Exception:
            pass

    def tearDown(self):
        config.reset_cache()
        if self.old_home is None:
            os.environ.pop("FTA_HOME", None)
        else:
            os.environ["FTA_HOME"] = self.old_home
        self.tmp.cleanup()


class BootstrapTests(unittest.TestCase):
    def test_check_libs_reports_runtime_modules(self):
        from fta import bootstrap
        st = bootstrap.check_libs()
        self.assertEqual(set(st.keys()), {"requests", "socks", "Crypto", "pywidevine"})

    def test_ensure_libs_installs_only_when_missing(self):
        from fta import bootstrap
        with mock.patch.object(bootstrap, "check_libs", return_value={"requests": True, "socks": True, "Crypto": True, "pywidevine": True}), \
                mock.patch.object(bootstrap, "install_libs") as il:
            self.assertTrue(bootstrap.ensure_libs(quiet=True))
            il.assert_not_called()
        with mock.patch.object(bootstrap, "check_libs", side_effect=[{"requests": False}, {"requests": True}]), \
                mock.patch.object(bootstrap, "install_libs"):
            self.assertTrue(bootstrap.ensure_libs(quiet=True))

    def test_install_libs_fallback_pins_match_requirements_txt(self):
        from fta import bootstrap
        req_lines = [
            ln.strip() for ln in (ROOT / "requirements.txt").read_text(
                encoding="utf-8").splitlines()
            if ln.strip() and not ln.strip().startswith("#")]
        self.assertEqual(set(req_lines), set(bootstrap.FALLBACK_REQUIREMENTS))
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            libs = root / "libs"
            cap = {}

            def fake_call(args, **kw):
                cap["args"] = args
                return 0

            with mock.patch.object(bootstrap.config, "libs_dir", return_value=libs), \
                    mock.patch.object(bootstrap.config, "code_dir", return_value=root), \
                    mock.patch.object(bootstrap.subprocess, "call", side_effect=fake_call):
                self.assertTrue(bootstrap.install_libs())
            for pin in bootstrap.FALLBACK_REQUIREMENTS:
                self.assertIn(pin, cap["args"])
            self.assertNotIn("2.32.5", " ".join(cap["args"]))

    def test_install_libs_keeps_pip_temp_on_target_drive(self):
        from fta import bootstrap
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            libs = root / "libs"
            (root / "requirements.txt").write_text("requests>=2.32.5\n", encoding="utf-8")
            cap = {}

            def fake_call(args, **kw):
                cap["args"] = args
                cap["env"] = kw.get("env") or {}
                return 0

            with mock.patch.object(bootstrap.config, "libs_dir", return_value=libs), \
                    mock.patch.object(bootstrap.config, "code_dir", return_value=root), \
                    mock.patch.object(bootstrap.subprocess, "call", side_effect=fake_call):
                self.assertTrue(bootstrap.install_libs())
            self.assertIn("--target", cap["args"])
            self.assertIn(str(libs), cap["args"])
            for key in ("TEMP", "TMP", "TMPDIR"):
                self.assertTrue(Path(cap["env"][key]).is_relative_to(root))
            self.assertFalse(list(root.glob(".fta-pip-*")))


class RegistryTests(unittest.TestCase):
    def test_known_hosts(self):
        self.assertEqual(registry.match("https://www.bbc.co.uk/iplayer/episode/abc").id, "bbc-iplayer")
        self.assertEqual(registry.match("https://www.netflix.com/title/1").id, "netflix")
        self.assertEqual(registry.match("https://youtu.be/xyz").id, "youtube")
        self.assertEqual(registry.match("https://www.sbs.com.au/ondemand/x").id, "sbs-ondemand")

    def test_unknown_host(self):
        self.assertIsNone(registry.match("https://example.invalid/watch/1"))

    def test_registry_loads_all_regions(self):
        svcs = registry.all_services()
        self.assertGreaterEqual(len(svcs), 120)
        regs = set(registry.regions_present())
        for r in ("UK", "US", "CA", "AU", "NZ", "FR", "DE", "JP", "KR", "IN", "BR"):
            self.assertIn(r, regs)
        self.assertTrue(all(s.hosts for s in svcs))

    def test_categories_and_access(self):
        self.assertEqual(registry.get("netflix").access, "preview")
        self.assertEqual(registry.get("bbc-iplayer").access, "geo")
        self.assertEqual(registry.get("abc-iview").access, "open")
        self.assertEqual(registry.get("tvnz").access, "signin")
        self.assertEqual(registry.get("disneyplus").access, "signin")
        self.assertEqual(registry.get("youtube").category, "ugc")

    def test_lost_media_archive_and_adult_swim(self):
        self.assertGreaterEqual(len(registry.all_services()), 420)
        aswim = registry.get("adultswim")
        self.assertIsNotNone(aswim)
        self.assertEqual(aswim.access, "geo")
        self.assertEqual(registry.match("https://www.adultswim.com/videos/infomercials/x").id, "adultswim")
        arch = registry.get("archive")
        self.assertEqual(arch.resolver, "archive")
        self.assertEqual(arch.category, "archive")
        for url, sid in (("https://www.mtv.com/shows/x", "mtv-us"),
                         ("https://www.c-span.org/video/x", "cspan"),
                         ("https://www.nba.com/watch/x", "nba"),
                         ("https://commons.wikimedia.org/wiki/File:X.webm", "wikimedia"),
                         ("https://www.acfun.cn/v/ac1", "acfun"),
                         ("https://www.criterionchannel.com/x", "criterion"),
                         ("https://www.nhl.com/x", "nhl")):
            self.assertEqual(registry.match(url).id, sid, url)

    def test_registry_data_quality(self):
        svcs = registry.all_services()
        ids = [s.id for s in svcs]
        self.assertEqual(len(ids), len(set(ids)))
        for s in svcs:
            self.assertIn(s.category, registry.CATEGORIES, s.id)
            self.assertIn(s.access, registry.ACCESS_LABELS, s.id)
            self.assertTrue(s.name.strip(), s.id)
            self.assertTrue(s.regions, s.id)
            self.assertTrue(s.hosts, s.id)
            for h in s.hosts:
                self.assertEqual(h, h.lower(), s.id)
                self.assertNotIn("/", h, s.id)
                self.assertNotIn(" ", h, s.id)


    def test_drm_services_flagged(self):
        flagged = registry.drm_services()
        self.assertGreaterEqual(len(flagged), 40)
        self.assertEqual(registry.get("netflix").drm, "widevine")
        self.assertEqual(registry.get("9now").drm, "widevine")
        self.assertEqual(registry.get("youtube").drm, "")

    def test_registry_services_added(self):
        # the last registry gaps vs the commercial all-in-one module lists
        for sid in ("udemy", "coursera", "reelshort", "familyclub",
                    "danime", "wowow", "waipu"):
            s = registry.get(sid)
            self.assertIsNotNone(s, sid)
            self.assertTrue(s.hosts, sid)
            self.assertTrue(s.home, sid)
        self.assertEqual(registry.get("waipu").regions, ["DE"])
        self.assertEqual(registry.get("danime").regions, ["JP"])
        self.assertEqual(registry.get("udemy").access, "signin")
        self.assertEqual(registry.get("reelshort").access, "open")
        self.assertGreaterEqual(len(registry.all_services()), 1028)

    def test_fifth_catalog_expansion(self):
        self.assertGreaterEqual(len(registry.all_services()), 1000)
        for url, sid in (("https://www.mrtv.gov.mm/x", "mrtvmm"),
                         ("https://viafree.com/x", "viafree"),
                         ("https://mizzima.com/x", "mizzima"),
                         ("https://www.britishpathe.com/x", "britishpathe"),
                         ("https://www.criticalpast.com/x", "criticalpast"),
                         ("https://www.tagesschau.de/x", "tagesschau"),
                         ("https://kantipurtv.com/x", "kantipurtv"),
                         ("https://watch.plex.tv/x", "plex"),
                         ("https://www.uefa.tv/x", "uefatv"),
                         ("https://www.fifa.com/fifaplus/x", "fifaplus"),
                         ("https://uktvplay.co.uk/x", "uktvplay"),
                         ("https://www.royatv.com/x", "royatv")):
            self.assertEqual(registry.match(url).id, sid, url)

    def test_fourth_catalog_expansion(self):
        self.assertGreaterEqual(len(registry.all_services()), 870)
        for url, sid in (("https://www.nfb.ca/film/x", "nfb"),
                         ("https://www.tv5monde.com/x", "tv5monde"),
                         ("https://podcasts.apple.com/us/podcast/x", "applepodcasts"),
                         ("https://www.washingtonpost.com/video/x", "washingtonpost"),
                         ("https://www.funk.net/x", "funk"),
                         ("https://www.wdr.de/x", "wdr"),
                         ("https://www.pgatour.com/x", "pgatour"),
                         ("https://www.espn.com/x", "espn"),
                         ("https://plus.espn.com/x", "espnplus"),
                         ("https://www.bundesliga.com/x", "bundesliga"),
                         ("https://www.24ur.com/x", "poptvsi"),
                         ("https://www.megogo.net/x", "megogo")):
            self.assertEqual(registry.match(url).id, sid, url)

    def test_world_catalog_expansion(self):
        self.assertGreaterEqual(len(registry.all_services()), 730)
        for url, sid in (("https://www.ina.fr/ina-eclaire-actu/video/x", "ina"),
                         ("https://www.1plus1.ua/x", "1plus1"),
                         ("https://www.kanald.com.tr/x", "kanaldtr"),
                         ("https://www.channelstv.com/x", "channelstv"),
                         ("https://www.viu.com/ott/au/en/x", "viu"),
                         ("https://www.viu.tv/x", "viu"),
                         ("https://www.bongobd.com/x", "bongobd"),
                         ("https://www.kbs.co.kr/x", "kbs"),
                         ("https://www.raiplay.it/x", "raiplay"),
                         ("https://www.loc.gov/item/x", "loc"),
                         ("https://www.redbull.com/int-en/tv/x", "redbulltv"),
                         ("https://www.tvn24.pl/x", "tvn-pl")):
            self.assertEqual(registry.match(url).id, sid, url)
        self.assertEqual(registry.get("ina").category, "archive")
        self.assertEqual(registry.get("loc").category, "archive")

    def test_full_catalog_added(self):
        self.assertGreaterEqual(len(registry.all_services()), 300)
        for url, sid in (("https://mubi.com/en/films/x", "mubi"),
                         ("https://www.hidive.com/stream/x", "hidive"),
                         ("https://www.tsn.ca/nhl/video/x", "tsn"),
                         ("https://www.raiplay.it/video/x", "raiplay"),
                         ("https://shahid.mbc.net/en/x", "shahid"),
                         ("https://www.6play.fr/x", "m6"),
                         ("https://www.sooplive.co.kr/x", "soop"),
                         ("https://www.britbox.com/au/x", "britbox"),
                         ("https://www.xumo.tv/channel/x", "xumo"),
                         ("https://www.rtp.pt/play/x", "rtp"),
                         ("https://www.dazn.com/x", "dazn"),
                         ("https://www.nhkworld-japan.nhk.or.jp/x", "nhkworld")):
            self.assertEqual(registry.match(url).id, sid, url)

    def test_no_host_specs_contain_paths(self):
        for s in registry.all_services():
            for h in s.hosts:
                self.assertNotIn("/", h, "%s: %r" % (s.id, h))
                self.assertNotIn(" ", h, "%s: %r" % (s.id, h))

    def test_ugc_and_audio_hosts_added(self):
        for url, sid in (("https://x.com/u/status/1", "x"),
                         ("https://twitter.com/u/status/1", "x"),
                         ("https://www.instagram.com/reel/abc/", "instagram"),
                         ("https://vm.tiktok.com/ZM123/", "tiktok"),
                         ("https://www.reddit.com/r/a/comments/x/y/", "reddit"),
                         ("https://soundcloud.com/a/b", "soundcloud"),
                         ("https://artist.bandcamp.com/track/song", "bandcamp"),
                         ("https://kick.com/someone", "kick"),
                         ("https://www.ted.com/talks/x", "ted")):
            self.assertEqual(registry.match(url).id, sid, url)
        self.assertGreaterEqual(len(registry.all_services()), 150)

    def test_public_radio_services_added(self):
        for url, sid in (("https://wfmu.org/playlists/shows/1", "wfmu"),
                         ("https://radio.garden/listen/abc", "radiogarden"),
                         ("https://www.dublab.com/episodes/abc", "dublab"),
                         ("https://radioparadise.com/player", "radioparadise")):
            svc = registry.match(url)
            self.assertIsNotNone(svc, url)
            self.assertEqual(svc.id, sid, url)
            self.assertEqual(svc.access, "open")
            self.assertEqual(svc.category, "audio")


class ModelTests(unittest.TestCase):

    def test_best_stream_prefers_clear(self):
        p = MediaPlan(streams=[
            StreamVariant("https://x/a.m3u8", kind="hls", drm="widevine"),
            StreamVariant("https://x/b.mp4", kind="mp4"),
        ])
        self.assertEqual(p.best_stream(allow_drm=False).url, "https://x/b.mp4")
        self.assertEqual(p.best_stream(allow_drm=True).url, "https://x/a.m3u8")
        hq = MediaPlan(streams=[
            StreamVariant("https://x/low", kind="hls", quality="720p"),
            StreamVariant("https://x/high", kind="hls", quality="1080p"),
        ])
        self.assertEqual(hq.best_stream().url, "https://x/high")

    def test_roundtrip(self):
        p = MediaPlan(title="T", streams=[StreamVariant("u", kind="hls")])
        q = MediaPlan.from_dict(p.to_dict())
        self.assertEqual(q.title, "T")
        self.assertEqual(q.streams[0].kind, "hls")


class EngineParseTests(unittest.TestCase):
    def test_parse_ytdlp_info(self):
        info = {
            "title": "Example", "extractor_key": "Generic", "webpage_url": "https://x/page",
            "formats": [
                {"url": "https://x/a.m3u8", "protocol": "m3u8_native", "ext": "mp4", "height": 1080},
                {"url": "https://x/b.mp4", "protocol": "https", "ext": "mp4", "height": 720},
                {"url": "https://x/c.mhtml", "protocol": "mhtml"},
            ],
            "subtitles": {"en": [{"url": "https://x/s.vtt"}]},
            "thumbnail": "https://x/t.jpg",
        }
        p = engines.parse_ytdlp_info(info, "https://x/page")
        self.assertEqual(p.title, "Example")
        self.assertEqual(len(p.streams), 2)
        self.assertEqual(p.streams[0].kind, "hls")
        self.assertEqual(p.streams[0].quality, "1080p")
        self.assertEqual(p.streams[1].kind, "mp4")
        self.assertEqual(p.subtitles, ["https://x/s.vtt"])
        self.assertEqual(p.extra["extractor"], "Generic")


class MockNet:
    """Context manager swapping the resolver's network helpers."""
    def __init__(self, pages=None, manifest=True):
        self.pages = pages or {}
        self.manifest = manifest

    def __enter__(self):
        import fta.net as fnet
        self.p_fetch = mock.patch.object(fnet, "fetch_text", side_effect=self._fetch)
        self.p_bytes = mock.patch.object(fnet, "fetch_bytes",
                                        side_effect=lambda *a, **k: b"#EXTM3U\n")
        self.p_gtext = mock.patch.object(fnet, "fetch_text", side_effect=self._fetch)
        self.p_proof = self.p_bytes
        self.p_pf = self.p_bytes
        self.p_fetch.start(); self.p_bytes.start()
        return self

    def _fetch(self, url, **kw):
        for key, val in self.pages.items():
            if key in url:
                return val
        raise OSError("no fixture for " + url)

    def __exit__(self, *exc):
        self.p_fetch.stop()
        self.p_bytes.stop()


class PreviewTests(TempHome):
    def test_netflix(self):
        page = ('<meta property="og:title" content="Stranger Things | Netflix" />'
                '<meta property="og:video" content="https://cdn/x.mp4?a=1&amp;b=2" />')
        with MockNet({"netflix.com": page}):
            plan = previews.netflix_preview("https://www.netflix.com/title/1")
        self.assertEqual(plan.title, "Stranger Things")
        self.assertEqual(plan.streams[0].url, "https://cdn/x.mp4?a=1&b=2")
        self.assertEqual(plan.streams[0].kind, "mp4")
        self.assertFalse(plan.streams[0].drm)
        self.assertIn("Netflix account", plan.notes)

    def test_netflix_no_preview(self):
        with MockNet({"netflix.com": '<meta property="og:title" content="X | Netflix">'}):
            with self.assertRaises(ResolveError):
                previews.netflix_preview("https://www.netflix.com/title/9")

    def test_apple_show(self):
        page = ('<meta property="og:title" content="Silo \u2013 Apple TV+" />'
                '<meta property="og:video" content="https://cdn/trailer.m3u8" />')
        with MockNet({"tv.apple.com": page}):
            plan = previews.apple_preview("https://tv.apple.com/us/show/silo/x")
        self.assertEqual(plan.title, "Silo")
        self.assertEqual(plan.streams[0].kind, "hls")

    def test_apple_episode_hops_to_show(self):
        ep = '<meta property="og:title" content="Silo: Freedom Day (Season 1, Episode 1) \u2013 Apple TV+" />'
        show = ('<meta property="og:title" content="Silo \u2013 Apple TV+" />'
                '<meta property="og:video" content="https://cdn/show.m3u8" />')
        pages = {"episode": ep, "umc.cmc.abc123": show}
        ep_html = ep + '<a href="https://tv.apple.com/us/show/silo/umc.cmc.abc123">Silo</a>'
        pages["episode"] = ep_html
        with MockNet(pages):
            plan = previews.apple_preview("https://tv.apple.com/us/episode/episode/umc.cmc.zzz")
        self.assertEqual(plan.streams[0].url, "https://cdn/show.m3u8")

    def test_pplus_show_embedded(self):
        page = ('<meta property="og:title" content="Star Trek: Strange New Worlds - Watch on Paramount+" />'
                '<script>var x="https://splice.paramountplus.com/api/sas/show/123/US/en-us/previewhls"</script>')
        with MockNet({"paramountplus.com": page}):
            plan = previews.pplus_preview("https://www.paramountplus.com/shows/star-trek/")
        self.assertEqual(plan.title, "Star Trek: Strange New Worlds")
        self.assertEqual(plan.streams[0].kind, "hls")
        self.assertIn("/sas/show/123/US/en-us/previewhls", plan.streams[0].url)

    def test_pplus_movie_built_and_proved(self):
        page = '<meta property="og:title" content="Some Movie - Watch on Paramount+" />'
        with MockNet({"paramountplus.com": page}):
            plan = previews.pplus_preview("https://www.paramountplus.com/au/movies/video/abc123/some-movie/")
        self.assertIn("/sas/movie/abc123/AU/en-au/previewhls", plan.streams[0].url)

    def test_pplus_bad_stream_refused(self):
        page = '<meta property="og:title" content="Movie" />'
        with MockNet({"paramountplus.com": page}):
            with mock.patch("fta.net.fetch_bytes", return_value=b"<html>nope"):
                with self.assertRaises(ResolveError):
                    previews.pplus_preview("https://www.paramountplus.com/au/movies/video/abc123/x/")

    def test_pplus_episode_title(self):
        page = ("<meta property=\"og:title\" content=\"NCIS Season 22 Episode 5: Bad Guy - Watch on Paramount+\" />"
                '<script>try.Show = {"id": 42}</script>')
        with MockNet({"paramountplus.com": page}):
            plan = previews.pplus_preview("https://www.paramountplus.com/shows/ncis/")
        self.assertEqual(plan.title, "NCIS S22E05 - Bad Guy")

    def test_plex(self):
        page = ('<meta property="og:title" content="Klaus - Free Movie | Plex" />'
                '{"streamUrl":"provider://tv.plex.provider.discover/library/metadata/aabbcc/extras/ddeeff"}')
        with MockNet({"watch.plex.tv": page}):
            with mock.patch.object(previews, "plex_anon_token", return_value="TOK123"):
                plan = previews.plex_preview("https://watch.plex.tv/movie/klaus")
        self.assertEqual(plan.title, "Klaus - Free Movie")
        self.assertIn("vod.provider.plex.tv/library/metadata/aabbcc/extras/ddeeff/parts/hls.m3u8", plan.streams[0].url)
        self.assertIn("x-plex-token=TOK123", plan.streams[0].url)

    def test_plex_encoded_link(self):
        page = ('<meta property="og:title" content="24" />'
                '/watch/video?uri=provider%3A%2F%2Ftv.plex.provider.discover%2Flibrary%2Fmetadata%2Faa11'
                '%2Fextras%2Fbb22')
        with MockNet({"watch.plex.tv": page}):
            with mock.patch.object(previews, "plex_anon_token", return_value="T"):
                plan = previews.plex_preview("https://watch.plex.tv/show/24")
        self.assertIn("metadata/aa11/extras/bb22", plan.streams[0].url)

    def test_plex_no_trailer(self):
        with MockNet({"watch.plex.tv": '<meta property="og:title" content="Abbott Elementary" />'}):
            with self.assertRaises(ResolveError):
                previews.plex_preview("https://watch.plex.tv/show/abbott-elementary")

    def test_stan_trailer(self):
        page = ('<meta property="og:title" content="Watch Bump TV Show | Every Episode | Stan Originals" />'
                '<a href="https://www.youtube.com/embed/AbC123?autoplay=1" data-video="true">Season 5 - Trailer</a>'
                '<a href="https://www.youtube.com/embed/ZZZ999?autoplay=1">Behind the scenes</a>')
        with MockNet({"stan.com.au": page}):
            plan = previews.stan_preview("https://www.stan.com.au/watch/bump")
        self.assertEqual(plan.title, "Bump - Season 5 - Trailer")
        self.assertEqual(plan.streams[0].url, "https://www.youtube.com/watch?v=AbC123")
        self.assertEqual(plan.streams[0].kind, "embed")

    def test_stan_title_shapes(self):
        cases = {
            "Watch Alex Rider Online | Stream Seasons 1-3 Now | Stan": "Alex Rider",
            "Stream Avarice Online | Download and Watch HD Movies | Stan": "Avarice",
            "Watch Bump TV Show | Every Episode | Stan Originals": "Bump",
        }
        for raw, want in cases.items():
            self.assertEqual(previews.clean_title(raw, stan=True), want)

    def test_live_og_titles_strip_watch_prefix(self):
        self.assertEqual(previews.clean_title(
            "Watch Stranger Things | Netflix Official Site"), "Stranger Things")
        self.assertEqual(previews.clean_title(
            "Watch Silo - Show - Apple TV"), "Silo")
        self.assertEqual(previews.clean_title(
            "NCIS - Watch on Paramount+ Australia"), "NCIS")

    def test_stan_no_trailer(self):
        with MockNet({"stan.com.au": '<meta property="og:title" content="Watch Alex Rider | Stan" />'}):
            with self.assertRaises(ResolveError):
                previews.stan_preview("https://www.stan.com.au/watch/alex-rider")


class FeedTests(TempHome):
    RSS = ('<?xml version="1.0"?><rss version="2.0"><channel><title>My Show</title>'
           '<item><title><![CDATA[Episode Two]]></title>'
           '<enclosure url="https://cdn/ep2.mp3" type="audio/mpeg"/></item>'
           '<item><title>Episode One</title>'
           '<enclosure url="https://cdn/ep1.mp3" type="audio/mpeg"/></item>'
           '</channel></rss>')

    def test_page_linking_feed(self):
        page = ('<html><head><link href="https://example.com/feed.rss" '
                'type="application/rss+xml" rel="alternate"></head><body>hi</body></html>')
        with MockNet({"example.com/show": page, "example.com/feed.rss": self.RSS}):
            plan = generic.resolve_generic("https://example.com/show")
        self.assertEqual(plan.title, "My Show")
        self.assertEqual(plan.streams[0].url, "https://cdn/ep2.mp3")
        self.assertEqual(plan.extra["episodes"], [{"title": "Episode One", "url": "https://cdn/ep1.mp3"}])
        self.assertIn("feed", plan.notes)

    def test_direct_feed_url(self):
        with MockNet({"example.com/feed.rss": self.RSS}):
            plan = generic.resolve_generic("https://example.com/feed.rss")
        self.assertEqual(plan.streams[0].url, "https://cdn/ep2.mp3")
        self.assertEqual(plan.extra["feed"], "https://example.com/feed.rss")

    def test_find_feed_url_variants(self):
        from fta.resolvers import feeds
        self.assertEqual(feeds.find_feed_url(
            '<link rel="alternate" type="application/atom+xml" href="/atom.xml">',
            "https://x.test/page"), "https://x.test/atom.xml")
        self.assertEqual(feeds.find_feed_url(
            '<a href="https://x.test/show.rss">RSS</a>', "https://x.test/page"),
            "https://x.test/show.rss")
        self.assertEqual(feeds.find_feed_url('<a href="/about">About</a>', "https://x.test/"), "")

    def test_feed_without_enclosures_reports(self):
        rss = "<rss><channel><title>No media</title></channel></rss>"
        with MockNet({"example.com/feed.rss": rss}):
            with self.assertRaises(ResolveError) as cm:
                generic.resolve_generic("https://example.com/feed.rss")
        self.assertIn("no media items", str(cm.exception))


class GenericResolverTests(TempHome):
    def test_video_tag_relative_src(self):
        html = ('<title>Clip page</title><video controls src="/media/clip.mp4?t=2"></video>')
        with MockNet({"example.com": html}):
            plan = generic.resolve_generic("https://example.com/watch/5")
        self.assertEqual(plan.title, "Clip page")
        self.assertEqual(plan.streams[0].url, "https://example.com/media/clip.mp4?t=2")
        self.assertEqual(plan.streams[0].kind, "mp4")

    def test_source_tag_webm(self):
        html = '<video><source src="https://cdn/clip.webm" type="video/webm"></video>'
        with MockNet({"example.com": html}):
            plan = generic.resolve_generic("https://example.com/watch/6")
        self.assertEqual(plan.streams[0].kind, "webm")

    def test_youtube_iframe_embed(self):
        html = ('<meta property="og:title" content="My Clip" />'
                '<iframe src="https://www.youtube.com/embed/dQw4w9WgXcQ?rel=0"></iframe>')
        with MockNet({"example.com": html}):
            plan = generic.resolve_generic("https://example.com/post/1")
        self.assertEqual(plan.streams[0].url, "https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        self.assertEqual(plan.streams[0].kind, "embed")
        self.assertEqual(plan.title, "My Clip")

    def test_youtu_be_and_vimeo_dailymotion_embeds(self):
        for src, want in (
            ("https://www.youtube-nocookie.com/embed/abcDEF12345", "https://www.youtube.com/watch?v=abcDEF12345"),
            ("https://player.vimeo.com/video/76979871", "https://vimeo.com/76979871"),
            ("https://www.dailymotion.com/embed/video/x84f1on", "https://www.dailymotion.com/video/x84f1on"),
        ):
            html = '<iframe src="%s"></iframe>' % src
            with MockNet({"example.com": html}):
                plan = generic.resolve_generic("https://example.com/x")
            self.assertEqual(plan.streams[0].url, want)
            self.assertEqual(plan.streams[0].kind, "embed")

    def test_unknown_iframe_ignored(self):
        html = '<iframe src="https://ads.example.net/banner.html"></iframe>'
        with MockNet({"example.com": html}):
            with self.assertRaises(ResolveError):
                generic.resolve_generic("https://example.com/x")

    def test_direct_media_link(self):
        plan = generic.direct_media_plan("https://cdn.example/videos/My%20Clip.m3u8?token=1")
        self.assertEqual(plan.streams[0].kind, "hls")
        self.assertEqual(plan.title, "My Clip")
        self.assertEqual(plan.streams[0].source, "direct link")
        self.assertTrue(plan.extra["direct_link"])
        plan = generic.direct_media_plan("https://cdn.example/audio/episode_42.mp3")
        self.assertEqual(plan.streams[0].kind, "mp4")
        self.assertEqual(plan.title, "episode 42")
        self.assertIsNone(generic.direct_media_plan("https://example.com/watch/1"))

    def test_direct_link_resolves_without_network(self):
        with mock.patch.object(pipeline, "resolve", wraps=pipeline.resolve):
            with MockNet({}):
                plan = pipeline.resolve("https://cdn.example/v/clip.mp4", log=mock.Mock())
        self.assertEqual(plan.streams[0].url, "https://cdn.example/v/clip.mp4")
        self.assertEqual(plan.streams[0].kind, "mp4")

    def test_og_video_mp4(self):
        html = ('<meta property="og:title" content="Clip" />'
                '<meta property="og:video" content="https://cdn/clip.mp4" />')
        with MockNet({"example.com": html}):
            plan = generic.resolve_generic("https://example.com/watch/1")
        self.assertEqual(plan.title, "Clip")
        self.assertEqual(plan.streams[0].url, "https://cdn/clip.mp4")
        self.assertEqual(plan.streams[0].kind, "mp4")

    def test_embedded_m3u8(self):
        html = ('<title>x</title><script>var src="https:\\/\\/cdn\\/live.m3u8?t=1";</script>')
        with MockNet({"example.com": html}):
            plan = generic.resolve_generic("https://example.com/watch/2")
        self.assertEqual(plan.streams[0].kind, "hls")
        self.assertIn("live.m3u8", plan.streams[0].url)

    def test_jsonld(self):
        html = ('<script type="application/ld+json">{"@type":"VideoObject",'
                '"contentUrl":"https://cdn/v.mp4"}</script>')
        with MockNet({"example.com": html}):
            plan = generic.resolve_generic("https://example.com/watch/3")
        self.assertEqual(plan.streams[0].url, "https://cdn/v.mp4")

    def test_nothing(self):
        with MockNet({"example.com": "<html>plain</html>"}):
            with self.assertRaises(ResolveError):
                generic.resolve_generic("https://example.com/watch/4")




class DrmTests(TempHome):
    MPD = ('<MPD><ContentProtection schemeIdUri="urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed">'
           '<cenc:pssh>AAAA</cenc:pssh></ContentProtection>'
           '<ContentProtection default_KID="00112233-4455-6677-8899-aabbccddeeff"/></MPD>')

    def test_parse_mpd(self):
        r = drm.parse_mpd_protection(self.MPD)
        self.assertEqual(r["pssh"], "AAAA")
        self.assertEqual(r["kid"], "00112233445566778899aabbccddeeff")
        self.assertEqual(r["system"], "widevine")

    def test_parse_hls(self):
        r = drm.parse_hls_protection('#EXTM3U\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI="skd://abc"')
        self.assertEqual(r["kid"], "abc")

    def test_key_cache(self):
        keys = [{"kid": "aa", "key": "bb", "type": "CONTENT"}]
        drm.put_cached_keys(keys, pssh="P1", service="svc")
        self.assertEqual(drm.cached_keys("P1")["keys"], keys)
        self.assertEqual(drm.cached_keys("P2"), [])

    def test_fetch_keys_without_device(self):
        with self.assertRaises(drm.KeyError_):
            drm.fetch_keys("P1", "https://lic/x", log=None)

    def test_key_layer_unavailable_message_is_neutral(self):
        self.assertIn("device file", drm.KEY_LAYER_UNAVAILABLE)
        self.assertNotIn("DRM", drm.KEY_LAYER_UNAVAILABLE.upper())

    def test_key_strings(self):
        self.assertEqual(drm.key_strings([{"kid": "aa", "key": "bb"}]), ["aa:bb"])
        self.assertEqual(drm.key_strings([{"kid": "", "key": "bb"}]), ["bb"])

    def test_manual_key_add_list_remove(self):
        ok, _msg = drm.add_manual_key(
            "11223344-5566-7788-99AA-bbccddeeff00:a1b2c3d4e5f60718293a4b5c6d7e8f90")
        self.assertTrue(ok)
        rows = drm.list_manual_keys()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kid"], "112233445566778899aabbccddeeff00")
        self.assertEqual(rows[0]["key"], "a1b2c3d4e5f60718293a4b5c6d7e8f90")
        # urn:uuid: and = separators are accepted too
        self.assertTrue(drm.add_manual_key(
            "urn:uuid:11223344-5566-7788-99aa-bbccddeeff00="
            "a1b2c3d4e5f60718293a4b5c6d7e8f90")[0])
        self.assertFalse(drm.add_manual_key("nope")[0])
        self.assertFalse(drm.add_manual_key("kid:zzzz")[0])
        self.assertTrue(drm.remove_manual_key("11223344-5566-7788-99AA-bbccddeeff00"))
        self.assertFalse(drm.list_manual_keys())
        self.assertFalse(drm.remove_manual_key("deadbeef" * 4))

    def test_known_keys_by_kid_then_pssh(self):
        drm.put_cached_keys([{"kid": "aa", "key": "bb", "type": "CONTENT"}],
                            kid="aabb", service="manual")
        drm.put_cached_keys([{"kid": "cc", "key": "dd", "type": "CONTENT"}],
                            pssh="PSSH1", service="svc")
        self.assertEqual(drm.known_keys(kid="aabb")[0]["key"], "bb")
        self.assertEqual(drm.known_keys(kid="AA-BB")[0]["key"], "bb")
        self.assertEqual(drm.known_keys(pssh="PSSH1")[0]["key"], "dd")
        # kid wins over pssh when both match different entries
        self.assertEqual(drm.known_keys(pssh="PSSH1", kid="aabb")[0]["key"], "bb")
        self.assertFalse(drm.known_keys(pssh="other", kid="other", content_id="other"))

    def test_remote_cdm_exchange(self):
        import base64 as b64
        import json as _json
        from fta import keyserver
        chal = b"CHALLENGE-BYTES"
        gen = _json.dumps({"id": "S1",
                           "request": b64.b64encode(chal).decode()}).encode()
        ext = _json.dumps({"keys": [
            {"type": "SIGNING", "kid": "00", "key": "aa"},
            {"type": "CONTENT", "kid": "AABB-CCDD", "key": "cc"}]}).encode()

        def fake(url, headers=None, timeout=0, data=None, method="GET",
                 cookie_file=None):
            if url.endswith("/v1/generate"):
                return url, 200, gen
            if url.endswith("/v1/extract"):
                body = _json.loads(data.decode())
                self.assertEqual(body["id"], "S1")
                self.assertEqual(body["response"],
                                 b64.b64encode(b"LICBYTES").decode())
                return url, 200, ext
            # the license POST itself carries the decoded challenge
            self.assertEqual(data, chal)
            self.assertEqual(method, "POST")
            return url, 200, b"LICBYTES"

        with mock.patch("fta.net.request_bytes", side_effect=fake):
            got = keyserver.fetch_keys_remote("PSSH", "https://lic/x",
                                              service="svc", log=None)
        self.assertEqual(got, [{"kid": "aabbccdd", "key": "cc", "type": "CONTENT"}])
        # cached like any other key source
        self.assertEqual(drm.cached_keys("PSSH")["keys"], got)
        # hosted service answers non-200 -> clean error
        with mock.patch("fta.net.request_bytes", return_value=("u", 503, b"")):
            with self.assertRaises(drm.KeyError_):
                keyserver.fetch_keys_remote("PSSH2", "https://lic/x", log=None)

    def test_keyserver_settings(self):
        from fta import keyserver
        self.assertFalse(keyserver.enabled())
        self.assertEqual(keyserver.service_url(), keyserver.DEFAULT_URL)
        config.save_settings({"remote_cdm": True, "key_service_url": "https://x.example/"})
        self.assertTrue(keyserver.enabled())
        self.assertEqual(keyserver.service_url(), "https://x.example")
        config.save_settings({"remote_cdm": False})

    def test_cli_key_add_list_remove(self):
        from fta import cli as fcli
        import contextlib
        import io as _io
        kid = "112233445566778899aabbccddeeff00"
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["key", "add", kid + ":" + "ab" * 16])
        self.assertEqual(rc, 0)
        self.assertIn("key saved", buf.getvalue())
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["key", "list"])
        self.assertEqual(rc, 0)
        self.assertIn(kid, buf.getvalue())
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["key", "remove", kid])
        self.assertEqual(rc, 0)
        self.assertIn("removed", buf.getvalue())
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["key", "add", "not-a-key"])
        self.assertEqual(rc, 1)

    def test_fetch_keys_with_fake_cdm(self):
        class K:
            kid = bytes.fromhex("00112233")
            key = bytes.fromhex("aabbccdd")
            type = "CONTENT"
        class FakeCdm:
            common_privacy_cert = "CERT"
            def open(self): return "S1"
            def set_service_certificate(self, *a): pass
            def generate_challenge(self, sid, pssh): return b"CHAL"
            def parse_license(self, sid, body): return [K()]
            def close(self, sid): pass
        drm.put_cached_keys([], pssh="")
        with mock.patch.object(drm, "_load_cdm", return_value=FakeCdm()):
            with mock.patch("fta.net.request_bytes", return_value=("u", 200, b"LIC")) as rb:
                keys = drm.fetch_keys("UFBZU1NI", "https://lic/x", service="svc", log=None)
        self.assertEqual(keys[0]["key"], "aabbccdd")
        self.assertEqual(rb.call_args.kwargs["data"], b"CHAL")
        # cached now
        with mock.patch("fta.net.request_bytes", side_effect=AssertionError("should not call")):
            self.assertEqual(drm.fetch_keys("UFBZU1NI", "https://lic/x")[0]["key"], "aabbccdd")

    def test_fetch_keys_with_pywidevine_1_9_api(self):
        import types
        import uuid
        from fta import keys as drm

        class K:
            kid = uuid.UUID("00112233-4455-6677-8899-aabbccddeeff")
            key = bytes.fromhex("aabbccdd")
            type = "CONTENT"

        class FakeCdm:
            common_privacy_cert = "CERT"

            def __init__(self):
                self.pssh = None
                self.parsed = False

            def open(self):
                return b"S1"

            def set_service_certificate(self, *a):
                pass

            def get_license_challenge(self, sid, pssh):
                self.pssh = pssh
                return b"CHAL"

            def parse_license(self, sid, body):
                self.parsed = True
                return None

            def get_keys(self, sid, type_=None):
                return [K()]

            def close(self, sid):
                pass

        pkg = types.ModuleType("pywidevine")
        pkg.__path__ = []
        pssh_mod = types.ModuleType("pywidevine.pssh")

        class PSSH:
            def __init__(self, data):
                self.data = data
        pssh_mod.PSSH = PSSH
        cdm = FakeCdm()
        drm.put_cached_keys([], pssh="PSSH-NEW")
        with mock.patch.dict(sys.modules, {"pywidevine": pkg, "pywidevine.pssh": pssh_mod}), \
                mock.patch.object(drm, "_load_cdm", return_value=cdm), \
                mock.patch("fta.net.request_bytes", return_value=("u", 200, b"LIC")):
            keys = drm.fetch_keys("PSSH-NEW", "https://lic/x")
        self.assertEqual(keys[0]["kid"], "00112233445566778899aabbccddeeff")
        self.assertEqual(keys[0]["key"], "aabbccdd")
        self.assertEqual(cdm.pssh.data, "PSSH-NEW")
        self.assertTrue(cdm.parsed)


class PipelineTests(TempHome):
    def test_resolve_uses_preview_resolver(self):
        page = ('<meta property="og:title" content="T | Netflix" />'
                '<meta property="og:video" content="https://cdn/x.mp4" />')
        with MockNet({"netflix.com": page}):
            plan = pipeline.resolve("https://www.netflix.com/title/1", log=mock.Mock())
        self.assertEqual(plan.service, "netflix")
        self.assertEqual(plan.service_name, "Netflix")
        self.assertTrue(plan.extra.get("preview"))

    def test_resolve_unknown_link_fails(self):
        with MockNet({}):
            with self.assertRaises(ResolveError):
                pipeline.resolve("https://nowhere.invalid/x", log=mock.Mock())

    def test_download_preview_mp4_targets_media(self):
        page = ('<meta property="og:title" content="T | Netflix" />'
                '<meta property="og:video" content="https://cdn/x.mp4" />')
        with MockNet({"netflix.com": page}):
            plan = pipeline.resolve("https://www.netflix.com/title/1", log=mock.Mock())
        calls = []
        def fake_dl(url, outdir, **kw):
            calls.append((url, kw))
            return [str(Path(outdir) / "out.mp4")]
        with mock.patch.object(engines, "ytdlp_download", side_effect=fake_dl):
            res = pipeline.download(plan, outdir=self.tmp.name, log=mock.Mock())
        self.assertTrue(res["ok"])
        self.assertEqual(calls[0][0], "https://cdn/x.mp4")
        hist = pipeline.read_history()
        self.assertEqual(hist[-1]["url"], "https://www.netflix.com/title/1")
        self.assertEqual(hist[-1]["title"], "T")

    def test_playlist_link_expands_into_episodes(self):
        pl = {"title": "My Playlist", "entries": [
            {"title": "One", "url": "https://www.youtube.com/watch?v=aaaaaaaaaaa"},
            {"title": "Two", "url": "https://www.youtube.com/watch?v=bbbbbbbbbbb"}]}
        with mock.patch.object(engines, "ytdlp_path", return_value="yt-dlp"), \
                mock.patch.object(engines, "ytdlp_playlist_entries", return_value=pl):
            with MockNet({}):
                plan = pipeline.resolve("https://www.youtube.com/playlist?list=PL123",
                                        log=mock.Mock())
        self.assertEqual(plan.title, "My Playlist")
        self.assertEqual(len(plan.extra["episodes"]), 2)
        self.assertTrue(plan.extra.get("expand"))
        self.assertEqual(plan.streams, [])

    def test_embed_subs_flag_when_ffmpeg_present(self):
        from fta import engines as eng

        class FakeProc:
            returncode = 0
            def __init__(self, cmd):
                self.cmd = cmd
                self.stdout = iter([])
            def wait(self, timeout=None):
                return 0
            def kill(self):
                pass

        captured = {}

        def fake_run(cmd, **kw):
            captured["cmd"] = cmd
            return FakeProc(cmd)

        with mock.patch.object(eng, "ytdlp_path", return_value="yt-dlp"), \
                mock.patch.object(eng, "find_tool", return_value="ffmpeg"), \
                mock.patch.object(eng, "_run", side_effect=fake_run):
            eng.ytdlp_download("https://x/y", Path(self.tmp.name), write_subs=True,
                               embed_subs=True)
        self.assertIn("--embed-subs", captured["cmd"])
        self.assertIn("--convert-subs", captured["cmd"])
        self.assertIn("srt", captured["cmd"])

    def test_subtitle_mode_and_track_selection(self):
        from fta import engines as eng

        class FakeProc:
            returncode = 0
            def __init__(self, cmd):
                self.cmd = cmd
                self.stdout = iter([])
            def wait(self, timeout=None):
                return 0
            def kill(self):
                pass

        captured = {}

        def fake_run(cmd, **kw):
            captured["cmd"] = cmd
            return FakeProc(cmd)

        def run_dl(**kw):
            captured.clear()
            with mock.patch.object(eng, "ytdlp_path", return_value="yt-dlp"), \
                    mock.patch.object(eng, "find_tool", return_value="ffmpeg"), \
                    mock.patch.object(eng, "_run", side_effect=fake_run):
                eng.ytdlp_download("https://x/y", Path(self.tmp.name), **kw)
            return captured["cmd"]

        # subtitle handling choices: embed (default), separate SRT, off
        cmd = run_dl(write_subs=True, embed_subs=True, sub_mode="embed")
        self.assertIn("--embed-subs", cmd)
        cmd = run_dl(write_subs=True, embed_subs=True, sub_mode="srt")
        self.assertIn("--write-subs", cmd)
        self.assertNotIn("--embed-subs", cmd)
        self.assertIn("--convert-subs", cmd)
        self.assertIn("srt", cmd)
        cmd = run_dl(write_subs=True, embed_subs=True, sub_mode="none")
        self.assertNotIn("--write-subs", cmd)
        # audio tier + language (EAC3 5.1 / AC3 5.1 / AAC 2.0)
        cmd = run_dl(audio_lang="en", audio_codec="ec-3")
        self.assertEqual(cmd[cmd.index("-S") + 1], "lang:en,acodec:ec-3")
        cmd = run_dl(audio_codec="ac-3")
        self.assertEqual(cmd[cmd.index("-S") + 1], "acodec:ac-3")
        cmd = run_dl()
        self.assertNotIn("-S", cmd)
        # fast mode: concurrent fragment downloads
        cmd = run_dl(threads=8)
        self.assertEqual(cmd[cmd.index("-N") + 1], "8")
        cmd = run_dl(threads=0)
        self.assertNotIn("-N", cmd)
        cmd = run_dl(threads=1)
        self.assertNotIn("-N", cmd)

    def test_sub_failure_does_not_kill_download(self):
        from fta import engines as eng

        class FakeProc:
            returncode = 1
            def __init__(self, cmd):
                self.cmd = cmd
                self.stdout = iter(["[download] 100% of 1.00MiB",
                                    "ERROR: Unable to download video subtitles "
                                    "for 'en-de': HTTP Error 429: Too Many Requests"])
            def wait(self, timeout=None):
                return 1
            def kill(self):
                pass

        # media is produced during the run (before the process returns)
        media = Path(self.tmp.name) / "out.mp4"
        make_media = [True]

        def fake_run(cmd, **kw):
            if make_media[0]:
                media.write_bytes(b"x")
            return FakeProc(cmd)

        with mock.patch.object(eng, "ytdlp_path", return_value="yt-dlp"), \
                mock.patch.object(eng, "find_tool", return_value=None), \
                mock.patch.object(eng, "_run", side_effect=fake_run):
            files = eng.ytdlp_download("https://x/y", Path(self.tmp.name),
                                       name="out.%(ext)s", write_subs=False)
        self.assertEqual(files, [str(media)])
        # and with no media produced the failure is still fatal
        make_media[0] = False
        media.unlink(missing_ok=True)
        with mock.patch.object(eng, "ytdlp_path", return_value="yt-dlp"), \
                mock.patch.object(eng, "find_tool", return_value=None), \
                mock.patch.object(eng, "_run", side_effect=fake_run):
            with self.assertRaises(eng.DownloadError):
                eng.ytdlp_download("https://x/y", Path(self.tmp.name),
                                   name="out.%(ext)s", write_subs=False)

    def test_audio_only_download_uses_extract_audio(self):
        page = ('<meta property="og:title" content="Song | Netflix" />'
                '<meta property="og:video" content="https://cdn/song.mp4" />')
        with MockNet({"netflix.com": page}):
            plan = pipeline.resolve("https://www.netflix.com/title/1", log=mock.Mock())
        with mock.patch.object(engines, "ytdlp_download",
                               return_value=[str(Path(self.tmp.name) / "song.mp3")]) as dl:
            res = pipeline.download(plan, outdir=self.tmp.name, log=mock.Mock(), audio_only=True)
        self.assertTrue(res["ok"])
        self.assertIn("-x", dl.call_args.kwargs["extra_args"])
        self.assertEqual(dl.call_args.args[0], "https://cdn/song.mp4")

    def test_settings_persist(self):
        config.save_settings({"max_concurrent": 3})
        config.reset_cache()
        self.assertEqual(config.settings()["max_concurrent"], 3)


class QualityTests(TempHome):
    def test_quality_cap_parsing(self):
        self.assertEqual(pipeline.quality_cap(""), 0)
        self.assertEqual(pipeline.quality_cap("best"), 0)
        self.assertEqual(pipeline.quality_cap("auto"), 0)
        self.assertEqual(pipeline.quality_cap("4k"), 2160)
        self.assertEqual(pipeline.quality_cap("2160p"), 2160)
        self.assertEqual(pipeline.quality_cap("1080p"), 1080)
        self.assertEqual(pipeline.quality_cap("720"), 720)
        self.assertEqual(pipeline.quality_cap("nonsense"), 0)
        self.assertEqual(pipeline.quality_cap("99999p"), 0)

    def test_ytdlp_format_for(self):
        self.assertEqual(pipeline.ytdlp_format_for(0), "")
        self.assertEqual(pipeline.ytdlp_format_for(720),
                         "bv*[height<=720]+ba/b[height<=720]/bv*+ba/b")

    def test_pick_variant_quality(self):
        s2160 = StreamVariant("h2160", kind="dash", quality="2160p")
        s1080 = StreamVariant("h1080", kind="dash", quality="1080p")
        s720 = StreamVariant("h720", kind="dash", quality="720p")
        plan = MediaPlan(streams=[s2160, s1080, s720])
        self.assertIs(pipeline.pick_variant_quality(plan, 0), s2160)
        self.assertIs(pipeline.pick_variant_quality(plan, 1080), s1080)
        self.assertIs(pipeline.pick_variant_quality(plan, 720), s720)
        # nothing under the cap -> overall best (no silent quality loss)
        self.assertIs(pipeline.pick_variant_quality(plan, 480), s2160)
        # single-stream plans never get filtered
        single = MediaPlan(streams=[s720])
        self.assertIs(pipeline.pick_variant_quality(single, 480), s720)
        # best (no cap) is by height, not the order the resolver listed streams
        self.assertIs(pipeline.pick_variant_quality(
            MediaPlan(streams=[s720, s1080, s2160]), 0), s2160)

    def test_audio_format_setting_reaches_ytdlp(self):
        from fta import engines
        config.save_settings({"audio_format": "flac"})
        plan = MediaPlan(title="Song", extra={"ytdlp_url": "https://x/a"})
        with mock.patch.object(engines, "ytdlp_download",
                               return_value=["f.flac"]) as y:
            res = pipeline.download(plan, outdir=str(Path(self.tmp.name) / "dl-a"),
                                    audio_only=True)
        args = y.call_args.kwargs["extra_args"]
        self.assertIn("--audio-format", args)
        self.assertEqual(args[args.index("--audio-format") + 1], "flac")
        # relative engine paths resolve against the outdir: the sidecar never
        # lands in the current working directory
        self.assertEqual(len(res["sidecars"]), 1)
        self.assertTrue(res["sidecars"][0].startswith(
            str(Path(self.tmp.name) / "dl-a")))

    def test_container_preference_reaches_ytdlp(self):
        from fta import engines
        config.save_settings({"container_preference": "mkv",
                              "quality_preference": "720p"})
        plan = MediaPlan(engine="yt-dlp", extra={"ytdlp_url": "https://x/y"})
        with mock.patch.object(engines, "ytdlp_download",
                               return_value=["f.mkv"]) as y:
            pipeline.download(plan, outdir=str(Path(self.tmp.name) / "dl-b"))
        self.assertEqual(y.call_args.kwargs["container"], "mkv")
        self.assertEqual(y.call_args.kwargs["fmt"],
                         "bv*[height<=720]+ba/b[height<=720]/bv*+ba/b")

    def test_bad_quality_settings_fall_back(self):
        config.save_settings({"quality_preference": "bogus",
                              "audio_format": "ogg-invalid",
                              "container_preference": "avi"})
        self.assertEqual(pipeline.quality_cap(
            config.settings()["quality_preference"]), 0)
        plan = MediaPlan(engine="yt-dlp", extra={"ytdlp_url": "https://x/z"})
        with mock.patch.object(engines, "ytdlp_download", return_value=["f"]):
            pipeline.download(plan, outdir=str(Path(self.tmp.name) / "dl-c"))

    def test_track_settings_reach_ytdlp(self):
        from fta import engines
        config.save_settings({"subtitle_mode": "srt",
                              "audio_language": "ja",
                              "audio_codec": "ec-3",
                              "download_threads": 8})
        plan = MediaPlan(engine="yt-dlp", extra={"ytdlp_url": "https://x/t"})
        with mock.patch.object(engines, "ytdlp_download",
                               return_value=["f.mp4"]) as y:
            pipeline.download(plan, outdir=str(Path(self.tmp.name) / "dl-t"))
        kw = y.call_args.kwargs
        self.assertEqual(kw["sub_mode"], "srt")
        self.assertEqual(kw["audio_lang"], "ja")
        self.assertEqual(kw["audio_codec"], "ec-3")
        self.assertEqual(kw["threads"], 8)

    def test_bad_track_settings_fall_back(self):
        from fta import engines
        config.save_settings({"subtitle_mode": "burned-in",
                              "audio_codec": "dts",
                              "download_threads": "lots"})
        plan = MediaPlan(engine="yt-dlp", extra={"ytdlp_url": "https://x/u"})
        with mock.patch.object(engines, "ytdlp_download",
                               return_value=["f.mp4"]) as y:
            pipeline.download(plan, outdir=str(Path(self.tmp.name) / "dl-u"))
        kw = y.call_args.kwargs
        self.assertEqual(kw["sub_mode"], "embed")
        self.assertEqual(kw["audio_codec"], "")
        self.assertEqual(kw["threads"], 0)


class QueueTests(TempHome):
    def _wait(self, q, timeout=5):
        t0 = time.time()
        while time.time() - t0 < timeout:
            if all(it.status in ("done", "error", "canceled") for it in q.items):
                return True
            time.sleep(0.02)
        return False

    def test_queue_success_and_error(self):
        events = []
        q = DownloadQueue(max_workers=2, outdir=self.tmp.name, log=mock.Mock())
        q.add_listener(lambda k, it: events.append((k, it.status)))
        def fake_resolve(url, log=None):
            if "bad" in url:
                raise ResolveError("nope")
            return MediaPlan(title="Vid", service="netflix", service_name="Netflix",
                             page_url=url, streams=[StreamVariant(url, kind="mp4")])
        def fake_download(plan, outdir=None, progress=None, log=None, **kw):
            if progress:
                progress("progress", {"percent": 50.0, "speed": "1.2MiB/s",
                                      "eta": "00:05"})
            return {"ok": True, "files": [str(Path(self.tmp.name) / "v.mp4")]}
        with mock.patch.object(pipeline, "resolve", side_effect=fake_resolve), \
                mock.patch.object(pipeline, "download", side_effect=fake_download):
            a = q.add("https://www.netflix.com/title/good")
            b = q.add("https://www.netflix.com/title/bad")
            self.assertTrue(self._wait(q))
        self.assertEqual(a.status, "done")
        self.assertEqual(a.title, "Vid")
        self.assertEqual(a.speed, "1.2MiB/s")
        self.assertEqual(a.eta, "00:05")
        self.assertEqual(b.status, "error")
        self.assertIn("nope", b.error)
        q.stop()

    def test_cancel_queued(self):
        q = DownloadQueue(max_workers=1, outdir=self.tmp.name, log=mock.Mock())
        # occupy the worker
        import threading
        gate = threading.Event()
        def fake_resolve(url, log=None):
            gate.wait(1)
            return MediaPlan(title="x", streams=[StreamVariant("u", kind="mp4")])
        with mock.patch.object(pipeline, "resolve", side_effect=fake_resolve), \
                mock.patch.object(pipeline, "download", return_value={"ok": True, "files": []}):
            q.add("https://x/1")
            time.sleep(0.1)
            b = q.add("https://x/2")
            q.cancel(b.id)
            gate.set()
            self.assertTrue(self._wait(q))
        self.assertEqual(b.status, "canceled")
        q.stop()

    def test_show_page_expands_into_episodes(self):
        events = []
        q = DownloadQueue(max_workers=2, outdir=self.tmp.name, log=mock.Mock())
        q.add_listener(lambda k, it: events.append((k, it)))

        def fake_resolve(url, log=None):
            if "show" in url:
                return MediaPlan(title="A Show", service="7plus", service_name="7plus",
                                 page_url=url, streams=[],
                                 extra={"episodes": [{"title": "E1", "url": "https://x/ep1"},
                                                     {"title": "E2", "url": "https://x/ep2"}]})
            return MediaPlan(title=url.rsplit("/", 1)[-1], service="7plus", service_name="7plus",
                             page_url=url, streams=[StreamVariant(url, kind="mp4")])

        with mock.patch.object(pipeline, "resolve", side_effect=fake_resolve), \
                mock.patch.object(pipeline, "download",
                                  return_value={"ok": True, "files": [str(Path(self.tmp.name) / "x.mp4")]}):
            show = q.add("https://x/show")
            self.assertTrue(self._wait(q))
        self.assertEqual(show.status, "done")
        self.assertIn("2 episodes queued", show.title)
        urls = sorted(it.url for it in q.items)
        self.assertEqual(urls, ["https://x/ep1", "https://x/ep2", "https://x/show"])
        self.assertEqual(sum(1 for it in q.items if it.status == "done"), 3)
        q.stop()

    def _eps_plan(self, url="https://x/show"):
        return MediaPlan(title="A Show", service="7plus", service_name="7plus",
                         page_url=url, streams=[],
                         extra={"episodes": [{"title": "E1", "url": "https://x/ep1"},
                                             {"title": "E2", "url": "https://x/ep2"},
                                             {"title": "E3", "url": "https://x/ep3"}]})

    def test_episode_picker_queues_subset(self):
        q = DownloadQueue(max_workers=1, outdir=self.tmp.name, log=mock.Mock(),
                          episode_picker=lambda plan, item: plan.extra["episodes"][:1])
        with mock.patch.object(pipeline, "resolve", return_value=self._eps_plan()), \
                mock.patch.object(pipeline, "download",
                                  return_value={"ok": True, "files": []}):
            show = q.add("https://x/show")
            self.assertTrue(self._wait(q))
        self.assertEqual(show.status, "done")
        self.assertIn("1 episodes queued", show.title)
        self.assertEqual([it.url for it in q.items[1:]], ["https://x/ep1"])
        q.stop()

    def test_episode_picker_cancel_queues_nothing(self):
        q = DownloadQueue(max_workers=1, outdir=self.tmp.name, log=mock.Mock(),
                          episode_picker=lambda plan, item: [])
        with mock.patch.object(pipeline, "resolve", return_value=self._eps_plan()):
            show = q.add("https://x/show")
            self.assertTrue(self._wait(q))
        self.assertEqual(show.status, "canceled")
        self.assertIn("no episodes selected", show.title)
        self.assertEqual(len(q.items), 1)
        q.stop()

    def test_episode_picker_error_queues_all(self):
        def boom(plan, item):
            raise RuntimeError("dialog died")
        q = DownloadQueue(max_workers=1, outdir=self.tmp.name, log=mock.Mock(),
                          episode_picker=boom)
        with mock.patch.object(pipeline, "resolve", return_value=self._eps_plan()), \
                mock.patch.object(pipeline, "download",
                                  return_value={"ok": True, "files": []}):
            show = q.add("https://x/show")
            self.assertTrue(self._wait(q))
        self.assertIn("3 episodes queued", show.title)
        q.stop()

    def test_episode_picker_off_setting_queues_all(self):
        config.save_settings({"ask_episodes": False})
        q = DownloadQueue(max_workers=1, outdir=self.tmp.name, log=mock.Mock(),
                          episode_picker=lambda plan, item: [])
        with mock.patch.object(pipeline, "resolve", return_value=self._eps_plan()), \
                mock.patch.object(pipeline, "download",
                                  return_value={"ok": True, "files": []}):
            show = q.add("https://x/show")
            self.assertTrue(self._wait(q))
        self.assertIn("3 episodes queued", show.title)
        q.stop()


class AustraliaTests(TempHome):
    def _run(self, fn, pages):
        with MockNet(pages):
            return fn()

    def test_iview_video_delegates_to_ytdlp(self):
        from fta.resolvers import au
        self.assertIsNone(au.iview("https://iview.abc.net.au/video/DO2563H001S00"))

    def test_iview_show_expands(self):
        from fta.resolvers import au
        page = ('<meta property="og:title" content="Choir of Hard Knocks" />'
                '<a href="/video/DO2563H001S00">Ep 1</a><a href="/video/DO2563H002S00">Ep 2</a>')
        plan = self._run(lambda: au.iview("https://iview.abc.net.au/show/choir"),
                         {"iview.abc.net.au": page})
        self.assertEqual(plan.title, "Choir of Hard Knocks")
        self.assertEqual([e["url"] for e in plan.extra["episodes"]],
                         ["https://iview.abc.net.au/video/DO2563H001S00",
                          "https://iview.abc.net.au/video/DO2563H002S00"])

    def test_iview_show_uses_embedded_episode_titles(self):
        from fta.resolvers import au
        page = ('<meta property="og:title" content="Call The Midwife: Christmas Special (2025)" />'
                '<script>self.__next_f.push([1,"{\\"id\\":\\"ZW5251A001S00\\",'
                '\\"key\\":\\"item-329218-series-329218-1-item-ZW5251A001S00\\",'
                '\\"title\\":\\"Call The Midwife: Christmas Special (2025)\\",'
                '\\"subtitle\\":\\"Episode 1\\"}"])</script>'
                '<a href="/video/ZW5251A001S00">Watch</a>')
        plan = self._run(lambda: au.iview("https://iview.abc.net.au/show/call-the-midwife-christmas-special-2025"),
                         {"iview.abc.net.au": page})
        self.assertEqual(plan.extra["episodes"][0]["title"],
                         "Call The Midwife: Christmas Special (2025) - Episode 1")
        self.assertEqual(plan.extra["episodes"][0]["url"],
                         "https://iview.abc.net.au/video/ZW5251A001S00")

    def test_sevenplus_show_expands(self):
        from fta.resolvers import au
        data = ('{"a":{"contentLink":{"url":"/home-and-away?episode-id=HAAW39-702"},'
                '"title":"Home and Away - 08 Dec 2026"},'
                '"b":{"contentLink":"https://7plus.com.au/home-and-away?episode-id=HAAW39-705",'
                '"title":"Home and Away - 10 Dec 2026"}}')
        plan = self._run(lambda: au.sevenplus("https://7plus.com.au/home-and-away"),
                         {"component-cdn.swm.digital": data})
        self.assertEqual(len(plan.extra["episodes"]), 2)
        self.assertEqual(plan.extra["episodes"][0]["url"],
                         "https://7plus.com.au/home-and-away?episode-id=HAAW39-702")
        self.assertIsNone(au.sevenplus("https://7plus.com.au/home-and-away?episode-id=HAAW39-702"))

    def test_ninenow_show_expands(self):
        from fta.resolvers import au
        data = '{"x":"https://www.9now.com.au/married-at-first-sight/season-13/episode-1","y":"married-at-first-sight/season-13/episode-2"}'
        plan = self._run(lambda: au.ninenow("https://www.9now.com.au/married-at-first-sight"),
                         {"api.9now.com.au": data})
        self.assertEqual([e["url"] for e in plan.extra["episodes"]],
                         ["https://www.9now.com.au/married-at-first-sight/season-13/episode-1",
                          "https://www.9now.com.au/married-at-first-sight/season-13/episode-2"])
        self.assertIsNone(au.ninenow("https://www.9now.com.au/married-at-first-sight/season-13/episode-1"))

    def test_ninenow_clips_and_season_pages(self):
        from fta.resolvers import au
        payload = {"data": {"getTvSeriesPage": {"content": {"tabs": [{
            "cards": [{
                "primaryTitle": {"metadata": [{"text": "Your News | Sydney Fish Market"}]},
                "actions": [{"location": {
                    "tvSeriesSlug": "today", "seasonSlug": "season-2026",
                    "slug": "clip-cmy4ybk0s00200goyzsna68d1",
                    "locationType": "SHORTFORM_WATCH"}}]
            }]
        }]}}}}
        raw = json.dumps(payload)
        seen = []
        with mock.patch.object(au.net, "fetch_text",
                               side_effect=lambda url, **kw: seen.append(url) or raw):
            plan = au.ninenow("https://www.9now.com.au/today/season-2026")
        self.assertIn("season=season-2026", seen[0])
        self.assertEqual(len(plan.extra["episodes"]), 1)
        ep = plan.extra["episodes"][0]
        self.assertEqual(ep["title"], "Your News | Sydney Fish Market")
        self.assertTrue(ep["url"].endswith("/today/season-2026/clip-cmy4ybk0s00200goyzsna68d1"))
        self.assertIsNone(au.ninenow(
            "https://www.9now.com.au/today/season-2026/clip-cmy4ybk0s00200goyzsna68d1"))

    def test_tenplay_show_dedupes_and_titles(self):
        from fta.resolvers import au
        page = ('<a href="/gogglebox/sh190320ozn/video/tpv261217topdc">Watch Latest</a>'
                '<a aria-label="Play Ep.12" href="/show/gogglebox/season-24/episodes/video/tpv261217topdc">'
                '<span>1h 9m Ep.12</span></a>'
                '<a aria-label="Play Ep.11" href="/show/gogglebox/season-24/episodes/video/tpv261210uyhkw">'
                '<span>47m Ep.11</span></a>')
        plan = self._run(lambda: au.tenplay("https://10.com.au/show/gogglebox"),
                         {"10.com.au": page})
        eps = plan.extra["episodes"]
        self.assertEqual(len(eps), 2)
        self.assertEqual(eps[0]["title"], "Ep.12")
        self.assertEqual(eps[0]["url"],
                         "https://10.com.au/show/gogglebox/season-24/episodes/video/tpv261217topdc")
        self.assertEqual(eps[1]["title"], "Ep.11")

    def test_tenplay_show_expands(self):
        from fta.resolvers import au
        page = ('<a href="/show/big-brother/season-1/episodes/video/tpv261203fhtcp">Ep</a>'
                '<a href="/show/big-brother/season-1/episodes/video/tpv261203iudat">Ep2</a>')
        plan = self._run(lambda: au.tenplay("https://10.com.au/show/big-brother/sh251001ntbfa"),
                         {"10.com.au": page})
        self.assertEqual(len(plan.extra["episodes"]), 2)
        self.assertEqual(plan.extra["episodes"][0]["url"],
                         "https://10.com.au/show/big-brother/season-1/episodes/video/tpv261203fhtcp")
        self.assertIsNone(au.tenplay("https://10.com.au/show/big-brother/season-1/episodes/video/tpv261203fhtcp"))

    def test_tenplay_video_uses_saved_browser_session(self):
        from fta import tenplay_auth
        from fta.resolvers import au
        tenplay_auth.save_session({"accessToken": "access-old",
                                   "refreshToken": "refresh-old",
                                   "expiresAt": str(time.time() + 3600)})
        url = "https://10.com.au/gogglebox/sh190320ozn/video/tpv261217topdc"
        meta = {"subtitle": "Gogglebox - S24 Ep. 12",
                "playbackApiEndpoint": "https://10.com.au/api/v1/videos/playback/tpv261217topdc"}
        calls = []

        def fake_json(url, **kw):
            if "pubads.g.doubleclick.net" in url:
                return {"stream_manifest": "https://dai.example/master.m3u8"}
            return meta

        def fake_bytes(url, **kw):
            calls.append(kw)
            return (url, 200,
                    b'{"dai":{"contentSourceId":"cs1","videoId":"vv1"}}',
                    {"x-dai-auth": "dai-secret"})

        with mock.patch.object(au.net, "fetch_json", side_effect=fake_json), \
                mock.patch.object(au.net, "request_bytes", side_effect=fake_bytes):
            plan = au.tenplay(url)
        self.assertEqual(plan.title, "Gogglebox - S24 Ep. 12")
        self.assertEqual(plan.auth, "session")
        self.assertEqual(plan.streams[0].url, "https://dai.example/master.m3u8")
        self.assertEqual(calls[0]["headers"]["Authorization"], "Bearer access-old")
        self.assertTrue(calls[0]["with_headers"])

    def test_tenplay_video_without_session_still_delegates(self):
        from fta.resolvers import au
        self.assertIsNone(au.tenplay(
            "https://10.com.au/gogglebox/sh190320ozn/video/tpv261217topdc"))

    def test_tenplay_firefox_storage_import_and_refresh(self):
        import sqlite3
        from fta import browsers, tenplay_auth
        root = Path(self.tmp.name) / "firefox-profiles"
        storage = root / "abc.default" / "storage" / "default" / "https+++10.com.au" / "ls"
        storage.mkdir(parents=True)
        db = storage / "data.sqlite"
        con = sqlite3.connect(str(db))
        con.execute("CREATE TABLE data (key TEXT, value TEXT)")
        con.executemany("INSERT INTO data VALUES (?, ?)", [
            ("tu_accesstoken", "access-old"),
            ("tu_refreshtoken", "refresh-old"),
            ("tu_expiresat", "1"),
        ])
        con.commit()
        con.close()
        with mock.patch.object(browsers, "_FIREFOX_ROOTS", (("firefox", root),)):
            res = tenplay_auth.import_browser_session()
        self.assertTrue(res["ok"])
        self.assertTrue(tenplay_auth.session_exists())
        with mock.patch("fta.net.fetch_json", return_value={
                "accessToken": "access-new", "refreshToken": "refresh-new",
                "expiresAt": str(time.time() + 3600)}):
            self.assertEqual(tenplay_auth.access_token(), "access-new")
        self.assertEqual(tenplay_auth.load_session()["refreshToken"], "refresh-new")

    def test_sbs_show_expands_from_ldjson(self):
        from fta.resolvers import au
        import json as _json
        ld = _json.dumps({"mainEntity": {"@type": "TVSeries", "containsSeason": [
            {"episode": [
                {"@id": "https://www.sbs.com.au/ondemand/tv-series/hudson-and-rex/season-1/ep1/2219837507654",
                 "name": "Episode 1"}]}]}})
        page = ('<script type="application/ld+json">%s</script>' % ld)
        plan = self._run(lambda: au.sbs("https://www.sbs.com.au/ondemand/tv-series/hudson-and-rex"),
                         {"sbs.com.au": page})
        self.assertEqual(len(plan.extra["episodes"]), 1)
        self.assertEqual(plan.extra["episodes"][0]["title"], "Episode 1")

    def test_sbs_video_without_session_explains(self):
        from fta.resolvers import au

        def fake_bytes(*a, **k):
            raise RuntimeError("HTTP 401 for x")
        page = '<meta property="og:title" content="Watch The Handmaiden | Stream free on SBS On Demand" />'
        with MockNet({"sbs.com.au": page}):
            with mock.patch.object(au.net, "request_bytes", side_effect=fake_bytes):
                with self.assertRaises(ResolveError) as cm:
                    au.sbs("https://www.sbs.com.au/ondemand/video/2291168323760")
        self.assertIn("sbs.txt", str(cm.exception))

    def test_sbs_video_streams_from_playback(self):
        from fta.resolvers import au
        import json as _json
        page = '<meta property="og:title" content="Watch The Handmaiden | Stream free on SBS On Demand" />'
        body = _json.dumps({"streamProviders": [
            {"url": "https://cdn/x.m3u8", "type": "hls"},
            {"url": "https://cdn/x.mpd", "type": "dash"}]}).encode()
        with MockNet({"sbs.com.au": page}):
            with mock.patch.object(au.net, "request_bytes", return_value=("u", 200, body)):
                plan = au.sbs("https://www.sbs.com.au/ondemand/video/2291168323760")
        self.assertEqual(plan.title, "The Handmaiden")
        self.assertEqual([s.kind for s in plan.streams], ["hls", "dash"])

    def test_sbs_auth_key_discovered_from_page_script(self):
        from fta.resolvers import au
        page = ('<link href="/ondemand/assets/abc/app-config-x.js">'
                '<link href="/ondemand/assets/abc/queries-xyz.js">')
        script = ('var c=new Ac({apiHost:ru("https://auth.sbs.com.au"),'
                  'apiKey:"11111111-2222-3333-4444-555555555555",logger:o});')
        with MockNet({"queries-xyz.js": script}):
            self.assertEqual(au._sbs_auth_key(page),
                             "11111111-2222-3333-4444-555555555555")

    def test_sbs_access_token_sends_cookie_and_discovered_key(self):
        from fta.resolvers import au
        cookies = config.config_dir() / "cookies"
        cookies.mkdir(parents=True, exist_ok=True)
        (cookies / "sbs.txt").write_text(
            "#HttpOnly_.sbs.com.au\tTRUE\t/\tTRUE\t0\tauth.refresh-token\trt123\n",
            encoding="utf-8")
        page = '<link href="/ondemand/assets/abc/queries-xyz.js">'
        script = 'apiKey:"11111111-2222-3333-4444-555555555555"'
        seen = {}

        def fake_bytes(url, **kw):
            seen["url"] = url
            seen["headers"] = kw.get("headers") or {}
            seen["with_headers"] = kw.get("with_headers")
            return ("https://auth.sbs.com.au/refresh", 200,
                    b'{"accessToken": "tok"}',
                    {"Set-Cookie": "auth.refresh-token=rtNEW; Path=/; "
                                   "Domain=sbs.com.au; HttpOnly; Secure"})
        with mock.patch.object(au.net, "fetch_text", return_value=script), \
                mock.patch.object(au.net, "request_bytes", side_effect=fake_bytes):
            tok = au._sbs_access_token(page)
        self.assertEqual(tok, "tok")
        self.assertIn("auth.sbs.com.au/refresh", seen["url"])
        self.assertEqual(seen["headers"].get("Cookie"), "auth.refresh-token=rt123")
        self.assertEqual(seen["headers"].get("x-api-key"),
                         "11111111-2222-3333-4444-555555555555")
        self.assertTrue(seen["with_headers"])
        saved = (cookies / "sbs.txt").read_text(encoding="utf-8")
        self.assertIn("auth.refresh-token\trtNEW", saved)
        self.assertNotIn("rt123", saved)


    def test_sbs_live_guide_and_resolver(self):
        from fta.resolvers import au
        epg = json.dumps({"items": [
            {"channel": {"id": "c1", "title": "SBS HD NSW", "v3ChannelCode": "SBS1",
                         "ibmsChannelCode": "SBST", "mpxMediaID": 1726824003663},
             "entries": []},
            {"channel": {"id": "c2", "title": "SBS VICELAND", "v3ChannelCode": "SBSVICELAND",
                         "mpxMediaID": 1726825539595},
             "entries": []}]})
        with MockNet({"guides-v2": epg}):
            chans = au.sbs_live_channels()
        self.assertEqual([c["slug"] for c in chans], ["sbs1", "sbsviceland"])
        self.assertEqual(chans[0]["url"], "https://www.sbs.com.au/ondemand/live/sbs1")
        with MockNet({"guides-v2": epg}):
            root = au.sbs("https://www.sbs.com.au/ondemand/live")
        self.assertTrue(root.extra["expand"])
        self.assertEqual(len(root.extra["episodes"]), 2)
        seen = {}

        def fake_playback(video_id, log=None, page_text=""):
            seen["id"] = video_id
            return [StreamVariant("https://cdn/live.m3u8", kind="hls")]
        with MockNet({"guides-v2": epg}), \
                mock.patch.object(au, "sbs_playback", side_effect=fake_playback):
            plan = au.sbs("https://www.sbs.com.au/ondemand/live/sbs1")
        self.assertEqual(seen["id"], "1726824003663")
        self.assertEqual(plan.title, "SBS HD NSW (live)")
        self.assertEqual(plan.streams[0].kind, "hls")
        self.assertIn("SBS live", plan.extra["download_name"])
        with MockNet({"guides-v2": epg}):
            with self.assertRaises(ResolveError):
                au.sbs("https://www.sbs.com.au/ondemand/live/no-such-channel")

    def test_sbs_epg_uses_cache(self):
        from fta import net as fnet
        from fta.resolvers import au
        epg = json.dumps({"items": [
            {"channel": {"id": "c1", "title": "SBS HD NSW", "v3ChannelCode": "SBS1",
                         "mpxMediaID": 1726824003663}, "entries": []}]})
        with mock.patch.object(fnet, "fetch_text", return_value=epg):
            first = au.sbs_live_channels()
        self.assertEqual(len(first), 1)
        with mock.patch.object(fnet, "fetch_text",
                               side_effect=OSError("must not refetch")):
            second = au.sbs_live_channels()
        self.assertEqual(second, first)


class NewZealandTests(TempHome):
    def test_threenow_episode_resolves_protected_dash(self):
        from fta.resolvers import nz
        import json as _json
        cat = _json.dumps({"name": "Listed Britain", "seasons": [{"seasonNumber": 1, "episodes": [
            {"videoId": "mac_11966262", "episode": 1, "name": "Episode 1",
             "externalMediaId": "6407562520112"}]}]})
        play = _json.dumps({"sources": [
            {"src": "https://manifest.prod.boltdns.net/x/fairplay/master.m3u8",
             "type": "application/x-mpegURL", "key_systems": {"com.apple.fps.1_0": {}}},
            {"src": "https://manifest.prod.boltdns.net/x/bccenc/manifest.mpd",
             "type": "application/dash+xml",
             "key_systems": {"com.widevine.alpha": {"license_url": "https://lic/x"}}}]})
        pages = {"now-api.fullscreen.nz/v5/shows/mac_sh_183687": cat,
                 "www.threenow.co.nz": '<script>window.__policy="BCpkADawqTESTPOLICYKEY012345678901234567890";</script>',
                 "edge.api.brightcove.com": play}
        with MockNet(pages):
            plan = nz.threenow("https://www.threenow.co.nz/shows/listed/episode-1/mac_sh_183687/mac_11966262")
        self.assertEqual(plan.service, "threenow")
        self.assertEqual(plan.streams[0].kind, "dash")
        self.assertEqual(plan.streams[0].drm, "widevine")
        self.assertEqual(plan.extra["license_url"], "https://lic/x")
        self.assertIn("S01E01", plan.title)

    def test_threenow_show_expands(self):
        from fta.resolvers import nz
        import json as _json
        cat = _json.dumps({"name": "Listed Britain", "seasons": [{"seasonNumber": 1, "episodes": [
            {"videoId": "mac_1", "episode": 1, "name": "One", "externalMediaId": "m1"},
            {"videoId": "mac_2", "episode": 2, "name": "Two", "externalMediaId": "m2"}]}]})
        with MockNet({"now-api.fullscreen.nz": cat}):
            plan = nz.threenow("https://www.threenow.co.nz/shows/listed/mac_sh_183687")
        urls = [e["url"] for e in plan.extra["episodes"]]
        self.assertEqual(urls, [
            "https://www.threenow.co.nz/shows/listed/episode-1/mac_sh_183687/mac_1",
            "https://www.threenow.co.nz/shows/listed/episode-2/mac_sh_183687/mac_2"])

    def test_rnz_programme_reads_feed(self):
        from fta.resolvers import nz
        page = '<a href="https://www.rnz.co.nz/podcasts/the-detail.rss">RSS</a>'
        rss = ('<rss><channel><item><title>Episode One</title>'
               '<enclosure url="https://cdn/ep1.mp3" type="audio/mpeg"/></item>'
               '<item><title>Episode Two</title>'
               '<enclosure url="https://cdn/ep2.mp3" type="audio/mpeg"/></item></channel></rss>')
        with MockNet({"programmes/the-detail": page, "the-detail.rss": rss}):
            plan = nz.rnz("https://www.rnz.co.nz/programmes/the-detail")
        self.assertEqual(plan.title, "Episode One")
        self.assertEqual(plan.streams[0].url, "https://cdn/ep1.mp3")
        self.assertEqual(plan.extra["episodes"][0]["url"], "https://cdn/ep2.mp3")

    def test_tvnz_explains_account(self):
        from fta.resolvers import nz
        with self.assertRaises(ResolveError) as cm:
            nz.tvnz("https://www.tvnz.co.nz/tvseries/shortland-street")
        self.assertIn("TVNZ+ account", str(cm.exception))


class RelayTests(TempHome):
    def setUp(self):
        super().setUp()
        os.environ.pop("FTA_PROXY", None)
        config.save_settings({"use_free_relays": False})

    def tearDown(self):
        os.environ.pop("FTA_PROXY", None)
        super().tearDown()

    def test_add_list_remove(self):
        from fta import relay
        relay.add_relay("uk1", "uk", "http://u:p@192.0.2.10:8899", note="vps")
        rows = relay.load_relays()
        self.assertEqual(rows[0]["region"], "UK")
        self.assertTrue(relay.remove_relay("uk1"))
        self.assertEqual(relay.load_relays(), [])
        self.assertFalse(relay.remove_relay("uk1"))

    def test_geo_route_matches_region(self):
        from fta import relay
        relay.add_relay("uk1", "UK", "http://u:p@192.0.2.10:8899")
        relay.add_relay("us1", "US", "socks5://u:p@192.0.2.20:1080")
        self.assertEqual(relay.proxy_for_url("https://www.bbc.co.uk/iplayer/episode/x"),
                         "http://u:p@192.0.2.10:8899")
        # a non-geo service stays direct even with relays saved
        self.assertIsNone(relay.proxy_for_url("https://www.netflix.com/title/1"))
        self.assertIsNone(relay.proxy_for_url("https://www.stan.com.au/watch/bump"))

    def test_no_relay_for_that_region(self):
        from fta import relay
        relay.add_relay("us1", "US", "http://u:p@192.0.2.20:8899")
        self.assertIsNone(relay.proxy_for_url("https://www.bbc.co.uk/iplayer/episode/x"))

    def test_explicit_route_overrides(self):
        from fta import relay
        relay.add_relay("uk1", "UK", "http://u:p@192.0.2.10:8899")
        relay.set_route("sbs-ondemand", "uk1")
        self.assertEqual(relay.proxy_for_url("https://www.sbs.com.au/ondemand/video/1"),
                         "http://u:p@192.0.2.10:8899")
        relay.set_route("sbs-ondemand", "")  # empty -> direct
        self.assertIsNone(relay.proxy_for_url("https://www.sbs.com.au/ondemand/video/1"))

    def test_env_override(self):
        from fta import relay
        os.environ["FTA_PROXY"] = "socks5://127.0.0.1:9050"
        self.assertEqual(relay.proxy_for_url("https://anything.example/x"),
                         "socks5://127.0.0.1:9050")

    def test_normalize_and_mask(self):
        from fta import relay
        self.assertEqual(relay.normalize_proxy("socks5://u:p@h:1"), "socks5h://u:p@h:1")
        self.assertEqual(relay.normalize_proxy("http://h:1"), "http://h:1")
        self.assertEqual(relay.mask_proxy("http://u:secret@h:1"), "http://***@h:1")

    def test_check_relay_parses_exit_country(self):
        from fta import relay
        with mock.patch("fta.net._proxy_fetch_text",
                        return_value='{"ip":"203.0.113.20","country":"GB","region":"England","city":"London"}'):
            info = relay.check_relay("http://u:p@192.0.2.10:8899")
        self.assertEqual(info["country"], "GB")
        self.assertEqual(info["ip"], "203.0.113.20")

    def test_net_uses_proxy_path_for_geo_url(self):
        from fta import net as fnet
        with mock.patch("fta.relay.resolve_proxy_for_url",
                        return_value=("user", "http://u:p@192.0.2.10:8899")):
            with mock.patch.object(fnet, "_proxy_request",
                                   return_value=("https://x/final", 200, b"OK")) as pr:
                final, status, raw = fnet.request_bytes("https://www.bbc.co.uk/x")
        self.assertEqual(raw, b"OK")
        pr.assert_called_once()

    def test_direct_path_when_no_relay(self):
        from fta import net as fnet
        cm = mock.MagicMock()
        cm.__enter__.return_value.geturl.return_value = "https://x"
        cm.__enter__.return_value.status = 200
        cm.__enter__.return_value.read.return_value = b"DIRECT"
        opener = mock.MagicMock()
        opener.open.return_value = cm
        with mock.patch("fta.relay.resolve_proxy_for_url", return_value=(None, None)):
            with mock.patch.object(fnet, "_proxy_request", side_effect=AssertionError("no proxy")):
                with mock.patch.object(fnet, "build_opener", return_value=opener):
                    final, status, raw = fnet.request_bytes("https://x/y")
        self.assertEqual(raw, b"DIRECT")

    def test_ytdlp_gets_proxy_args(self):
        from fta import engines
        captured = {}

        class FakeProc:
            returncode = 0
            def __init__(self, cmd):
                captured["cmd"] = cmd
                self.stdout = iter([])
            def wait(self, timeout=None):
                return 0
            def kill(self):
                pass

        with mock.patch.object(engines, "ytdlp_path", return_value="yt-dlp"), \
                mock.patch.object(engines, "_run", side_effect=lambda cmd, **k: FakeProc(cmd)):
            engines.ytdlp_download("https://x/y", Path(self.tmp.name),
                                   proxy="http://u:p@192.0.2.10:8899")
        self.assertIn("--proxy", captured["cmd"])
        self.assertIn("http://u:p@192.0.2.10:8899", captured["cmd"])

    def test_nm3u8dl_gets_proxy_args(self):
        from fta import engines
        from fta.model import DownloadError
        captured = {}

        class FakeProc:
            returncode = 0
            def __init__(self, cmd):
                captured["cmd"] = cmd
                self.stdout = iter([])
            def wait(self, timeout=None):
                return 0
            def kill(self):
                pass

        with mock.patch.object(engines, "find_tool", return_value="N_m3u8DL-RE"), \
                mock.patch.object(engines, "_run", side_effect=lambda cmd, **k: FakeProc(cmd)):
            with self.assertRaises(DownloadError):
                engines.nm3u8dl_download("https://x/m.m3u8", Path(self.tmp.name), "v",
                                         proxy="socks5://127.0.0.1:9050")
        self.assertIn("--custom-proxy", captured["cmd"])
        self.assertIn("socks5://127.0.0.1:9050", captured["cmd"])

    def test_pipeline_download_passes_proxy_for_geo_service(self):
        from fta import relay
        relay.add_relay("uk1", "UK", "http://u:p@192.0.2.10:8899")
        plan = MediaPlan(service="bbc-iplayer", service_name="BBC iPlayer",
                         title="Show", page_url="https://www.bbc.co.uk/iplayer/episode/x",
                         streams=[StreamVariant("https://cdn/x.m3u8", kind="hls")])
        with mock.patch.object(engines, "find_tool", return_value=None), \
                mock.patch.object(engines, "ytdlp_download",
                                  return_value=[str(Path(self.tmp.name) / "x.mp4")]) as dl:
            pipeline.download(plan, outdir=self.tmp.name, log=mock.Mock())
        self.assertEqual(dl.call_args.kwargs.get("proxy"), "http://u:p@192.0.2.10:8899")

    def test_pipeline_explicit_user_relay_keeps_cookies(self):
        from fta import relay
        relay.add_relay("uk1", "UK", "http://u:p@192.0.2.10:8899")
        cookie = Path(self.tmp.name) / "cookies.txt"
        cookie.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        plan = MediaPlan(service="bbc-iplayer", service_name="BBC iPlayer",
                         title="Show", page_url="https://www.bbc.co.uk/iplayer/episode/x",
                         streams=[], engine="yt-dlp",
                         extra={"cookie_file": str(cookie),
                                "ytdlp_url": "https://www.bbc.co.uk/iplayer/episode/x"})
        with mock.patch.object(engines, "ytdlp_download",
                               return_value=[str(Path(self.tmp.name) / "x.mp4")]) as dl:
            pipeline.download(plan, outdir=self.tmp.name, log=mock.Mock())
        self.assertEqual(dl.call_args.kwargs.get("cookie_file"), str(cookie))
        passed = dl.call_args.kwargs.get("proxy")
        self.assertTrue(getattr(passed, "trusted", False))

    def test_pipeline_hls_uses_resolver_download_name(self):
        # the hls branch must not fall back to the manifest's own name
        # ("master 2026-12-22 22_51.mp4") - the resolver's download_name wins
        plan = MediaPlan(service="cbcgem", service_name="CBC Gem",
                         title="CBC News Network (live)",
                         page_url="https://gem.cbc.ca/live/cbc-news-network",
                         streams=[StreamVariant("https://cdn/x.m3u8", kind="hls")],
                         extra={"download_name": "CBC News Network [CBC live].mp4",
                                "proxy": ""})
        with mock.patch.object(engines, "find_tool", return_value=None), \
                mock.patch.object(engines, "ytdlp_download",
                                  return_value=[str(Path(self.tmp.name) / "x.mp4")]) as dl:
            pipeline.download(plan, outdir=self.tmp.name, log=mock.Mock(),
                              duration=15)
        self.assertEqual(dl.call_args.kwargs.get("name"),
                         "CBC News Network [CBC live].mp4")
        self.assertEqual(dl.call_args.kwargs.get("duration"), 15)

    def test_pipeline_hls_duration_reaches_ytdlp(self):
        plan = MediaPlan(service="cbcgem", service_name="CBC Gem",
                         title="CBC News Network (live)",
                         page_url="https://gem.cbc.ca/live/cbc-news-network",
                         streams=[StreamVariant("https://cdn/x.m3u8", kind="hls")],
                         extra={"proxy": ""})
        with mock.patch.object(engines, "find_tool", return_value=None), \
                mock.patch.object(engines, "ytdlp_download",
                                  return_value=[str(Path(self.tmp.name) / "x.mp4")]) as dl:
            pipeline.download(plan, outdir=self.tmp.name, log=mock.Mock(),
                              duration=30)
        self.assertEqual(dl.call_args.kwargs.get("duration"), 30)


class FreeRelayTests(TempHome):
    def setUp(self):
        super().setUp()
        config.save_settings({"use_free_relays": False})

    def test_parse_proxy_line(self):
        from fta import freeproxy
        self.assertEqual(freeproxy.parse_proxy_line("192.0.2.10:8080"), "http://192.0.2.10:8080")
        self.assertEqual(freeproxy.parse_proxy_line("socks5://203.0.113.30:1080", "socks5"),
                         "socks5://203.0.113.30:1080")
        self.assertEqual(freeproxy.parse_proxy_line("http://203.0.113.20:3128/"), "http://203.0.113.20:3128")
        self.assertIsNone(freeproxy.parse_proxy_line("# comment"))
        self.assertIsNone(freeproxy.parse_proxy_line("not-a-proxy"))
        self.assertIsNone(freeproxy.parse_proxy_line("192.0.2.10:99999"))

    def test_region_codes(self):
        from fta import freeproxy
        self.assertEqual(freeproxy.region_codes(["UK"]), ["GB"])
        self.assertEqual(freeproxy.region_codes(["GB"]), ["GB"])
        self.assertEqual(freeproxy.region_codes(["IE"]), ["IE"])
        self.assertEqual(freeproxy.region_codes(["UK", "IE"]), ["GB", "IE"])

    def test_discover_filters_by_country_and_caches(self):
        from fta import freeproxy
        cands = ["http://198.51.100.10:80", "http://198.51.100.20:80"]

        def fake_test(url, timeout=0):
            if url.endswith("198.51.100.10:80"):
                return {"url": url, "country": "GB", "latency": 0.9}
            return {"url": url, "country": "US", "latency": 0.4}

        with mock.patch.object(freeproxy, "collect_candidates", return_value=cands), \
                mock.patch.object(freeproxy, "_test_proxy", side_effect=fake_test):
            found = freeproxy.discover(["GB", "US"])
        self.assertEqual([r["url"] for r in found["GB"]], ["http://198.51.100.10:80"])
        self.assertEqual(freeproxy.pool("GB"), ["http://198.51.100.10:80"])
        self.assertEqual(freeproxy.pool("US"), ["http://198.51.100.20:80"])

    def test_pick_uses_fresh_cache_then_rediscovers(self):
        from fta import freeproxy
        freeproxy.save_cache({"GB": {"checked": time.time(), "proxies": [
            {"url": "http://198.51.100.10:80", "country": "GB", "latency": 1.0}]}})
        self.assertEqual(freeproxy.pick(["UK"]), "http://198.51.100.10:80")
        # stale cache -> discovery
        freeproxy.save_cache({"GB": {"checked": time.time() - freeproxy.TTL - 5, "proxies": [
            {"url": "http://198.51.100.10:80", "country": "GB", "latency": 1.0}]}})
        with mock.patch.object(freeproxy, "discover",
                               return_value={"GB": [{"url": "http://203.0.113.20:80", "country": "GB"}]}):
            self.assertEqual(freeproxy.pick(["UK"]), "http://203.0.113.20:80")

    def test_pick_none_when_recent_scan_found_nothing(self):
        from fta import freeproxy
        freeproxy.save_cache({"GB": {"checked": time.time(), "proxies": []}})
        with mock.patch.object(freeproxy, "discover", side_effect=AssertionError("no rescan")):
            self.assertIsNone(freeproxy.pick(["UK"]))

    def test_report_failure_drops_proxy(self):
        from fta import freeproxy
        freeproxy.save_cache({"GB": {"checked": time.time(), "proxies": [
            {"url": "http://198.51.100.10:80", "country": "GB"},
            {"url": "http://198.51.100.30:80", "country": "GB"}]}})
        freeproxy.report_failure("http://198.51.100.10:80")
        self.assertEqual(freeproxy.pool("GB"), ["http://198.51.100.30:80"])

    def test_prune_expired_drops_stale_empty_pools(self):
        from fta import freeproxy
        old = time.time() - freeproxy.RETRY_AGE * 4
        freeproxy.save_cache({
            "GB": {"checked": old, "proxies": []},
            "US": {"checked": time.time(), "proxies": [
                {"url": "http://198.51.100.20:80", "country": "US", "latency": 0.5}]},
        })
        self.assertEqual(freeproxy.prune_expired(), 1)
        self.assertNotIn("GB", freeproxy.load_cache())
        self.assertIn("US", freeproxy.load_cache())

    def test_relay_falls_back_to_free_for_geo_only(self):
        from fta import relay, freeproxy
        config.save_settings({"use_free_relays": True})
        with mock.patch.object(freeproxy, "pick", return_value="http://203.0.113.10:80"):
            self.assertEqual(relay.resolve_proxy("bbc-iplayer"), ("free", "http://203.0.113.10:80"))
            self.assertEqual(relay.resolve_proxy("netflix"), (None, None))
            self.assertEqual(relay.proxy_for_url("https://www.itv.com/watch/x"), "http://203.0.113.10:80")

    def test_user_relay_beats_free_and_free_can_be_disabled(self):
        from fta import relay, freeproxy
        relay.add_relay("uk1", "UK", "http://u:p@192.0.2.10:8899")
        with mock.patch.object(freeproxy, "pick", return_value="http://203.0.113.10:80"):
            self.assertEqual(relay.resolve_proxy("bbc-iplayer"),
                             ("user", "http://u:p@192.0.2.10:8899"))
        relay.remove_relay("uk1")
        config.save_settings({"use_free_relays": False})
        with mock.patch.object(freeproxy, "pick", return_value="http://203.0.113.10:80"):
            self.assertEqual(relay.resolve_proxy("bbc-iplayer"), (None, None))

    def test_pipeline_drops_cookies_when_free_relay_used(self):
        page = ('<meta property="og:title" content="T | Netflix" />'
                '<meta property="og:video" content="https://cdn/x.mp4" />')
        cdir = config.config_dir() / "cookies"
        cdir.mkdir(parents=True, exist_ok=True)
        (cdir / "netflix.txt").write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        with MockNet({"netflix.com": page}):
            with mock.patch.object(pipeline, "relay_uses_free", return_value=True):
                plan = pipeline.resolve("https://www.netflix.com/title/1", log=mock.Mock())
        self.assertIsNone(plan.extra.get("cookie_file"))
        self.assertEqual(plan.auth, "none")
        with MockNet({"netflix.com": page}):
            with mock.patch.object(pipeline, "relay_uses_free", return_value=False):
                plan = pipeline.resolve("https://www.netflix.com/title/1", log=mock.Mock())
        self.assertTrue(plan.extra.get("cookie_file"))
        self.assertEqual(plan.auth, "cookies")


class CookieTests(TempHome):
    def test_import_netscape_filters_by_service_host(self):
        from fta import cookies
        text = ("# Netscape HTTP Cookie File\n"
                ".disneyplus.com\tTRUE\t/\tTRUE\t0\tsp_token\tabc\n"
                ".other.example\tTRUE\t/\tFALSE\t0\tfoo\tbar\n"
                "#HttpOnly_.disneyplus.com\tTRUE\t/\tTRUE\t0\thttp_only\txyz\n")
        res = cookies.import_text("disneyplus", text)
        self.assertTrue(res["ok"])
        self.assertEqual(res["written"], 2)
        self.assertEqual(res["skipped"], 1)
        rows = cookies.parse_netscape_rows(Path(res["path"]).read_text(encoding="utf-8"))
        self.assertEqual(sorted(r[5] for r in rows), ["http_only", "sp_token"])
        # findable via the pipeline helper
        self.assertTrue(cookies.file_for("disneyplus").endswith("disneyplus.txt"))

    def test_import_cookie_header_string(self):
        from fta import cookies
        res = cookies.import_text("netflix", "sessionId=abc123; NetflixId=zzz; Path=/")
        self.assertTrue(res["ok"])
        self.assertEqual(res["written"], 2)
        rows = cookies.parse_netscape_rows(Path(res["path"]).read_text(encoding="utf-8"))
        self.assertEqual({r[5]: r[6] for r in rows}, {"sessionId": "abc123", "NetflixId": "zzz"})
        self.assertTrue(all(r[0] == ".netflix.com" for r in rows))

    def test_import_set_cookie_lines(self):
        from fta import cookies
        text = ("Set-Cookie: a=1; Path=/; Secure; Domain=.disneyplus.com\n"
                "Set-Cookie: b=2; Domain=.disneyplus.com; HttpOnly\n")
        res = cookies.import_text("disneyplus", text)
        self.assertTrue(res["ok"])
        rows = cookies.parse_netscape_rows(Path(res["path"]).read_text(encoding="utf-8"))
        self.assertEqual({r[5]: r[6] for r in rows}, {"a": "1", "b": "2"})

    def test_import_file_and_status_and_remove(self):
        from fta import cookies
        f = Path(self.tmp.name) / "cookies.txt"
        f.write_text(".netflix.com\tTRUE\t/\tTRUE\t0\tNetflixId\tq\n", encoding="utf-8")
        res = cookies.import_file("netflix", f)
        self.assertTrue(res["ok"])
        st = cookies.status()
        self.assertEqual(len(st), 1)
        self.assertEqual(st[0]["service"], "netflix")
        self.assertEqual(st[0]["cookies"], 1)
        self.assertTrue(cookies.remove("netflix"))
        self.assertEqual(cookies.status(), [])

    def test_unknown_service_and_empty_text(self):
        from fta import cookies
        self.assertFalse(cookies.import_text("nope-not-a-service", "a=b")["ok"])
        self.assertFalse(cookies.import_text("netflix", "")["ok"])

    def test_import_keeps_all_when_hosts_dont_match(self):
        from fta import cookies
        text = ".someotherdomain.org\tTRUE\t/\tTRUE\t0\tsess\t1\n"
        res = cookies.import_text("disneyplus", text)
        self.assertTrue(res["ok"])
        self.assertEqual(res["written"], 1)




class LicenseTests(TempHome):
    def test_set_load_remove(self):
        from fta import licenses
        licenses.set_entry("svc-a", "https://lic.example/{content_id}", {"X-Key": "1"}, note="n")
        m = licenses.load_map()
        self.assertEqual(m["svc-a"]["url"], "https://lic.example/{content_id}")
        self.assertTrue(licenses.remove_user("svc-a"))
        self.assertNotIn("svc-a", licenses.load_map())

    def test_for_plan_substitutes_content_id(self):
        from fta import licenses
        licenses.set_entry("svc-a", "https://lic.example/{content_id}?t=1", {"X-Key": "1"})
        plan = MediaPlan(service="svc-a", title="T",
                         streams=[StreamVariant("https://x", kind="dash", drm="widevine")],
                         extra={"content_id": "ABC123"})
        lic = licenses.for_plan(plan)
        self.assertEqual(lic["url"], "https://lic.example/ABC123?t=1")
        self.assertEqual(lic["headers"], {"X-Key": "1"})
        self.assertIsNone(licenses.for_plan(MediaPlan(service="", extra={})))

    def test_pipeline_ensure_keys_uses_license_map(self):
        from fta import keyserver, licenses, keys as keymod
        licenses.set_entry("svc-a", "https://lic.example/{content_id}", {"X-Key": "1"})
        plan = MediaPlan(service="svc-a", title="T", streams=[], extra={"content_id": "CID"})
        v = StreamVariant("https://x/m.mpd", kind="dash", drm="widevine")
        with mock.patch.object(keyserver, "enabled", return_value=False), \
                mock.patch.object(keymod, "probe_protection", return_value={}), \
                mock.patch.object(keymod, "fetch_keys",
                                  return_value=[{"kid": "aa", "key": "bb", "type": "CONTENT"}]) as fk:
            out = pipeline._ensure_keys(plan, v, mock.Mock())
        self.assertEqual(out, ["aa:bb"])
        args, kwargs = fk.call_args
        self.assertEqual(args[1], "https://lic.example/CID")
        self.assertEqual(kwargs["headers"], {"X-Key": "1"})

    def test_pipeline_ensure_keys_no_endpoint_message(self):
        from fta.model import DownloadError
        from fta import keys as keymod
        plan = MediaPlan(service="unknown-svc", title="T", streams=[], extra={})
        v = StreamVariant("https://x/m.mpd", kind="dash", drm="widevine")
        with mock.patch.object(keymod, "probe_protection", return_value={}):
            with self.assertRaises(DownloadError) as cm:
                pipeline._ensure_keys(plan, v, mock.Mock())
        self.assertIn("license set", str(cm.exception))
        self.assertIn("key add", str(cm.exception))

    def test_pipeline_ensure_keys_bypasses_license_with_known_key(self):
        from fta import keys as keymod
        kid = "00112233445566778899aabbccddeeff"
        plan = MediaPlan(service="unknown-svc", title="T", streams=[], extra={})
        v = StreamVariant("https://x/m.mpd", kind="dash", drm="widevine", kid=kid)
        keymod.put_cached_keys(
            [{"kid": kid, "key": "ab" * 16, "type": "CONTENT"}],
            kid=kid, service="manual")
        with mock.patch.object(keymod, "probe_protection", return_value={}):
            out = pipeline._ensure_keys(plan, v, mock.Mock())
        self.assertEqual(out, ["%s:%s" % (kid, "ab" * 16)])

    def test_pipeline_ensure_keys_remote_cdm_when_no_device(self):
        from fta import keyserver, licenses, keys as keymod
        licenses.set_entry("svc-remote", "https://lic.example/{content_id}", {})
        plan = MediaPlan(service="svc-remote", title="T", streams=[],
                         extra={"content_id": "CID"})
        v = StreamVariant("https://x/m.mpd", kind="dash", drm="widevine")
        with mock.patch.object(keyserver, "enabled", return_value=True), \
                mock.patch.object(keymod, "key_layer_ready", return_value=False), \
                mock.patch.object(keymod, "probe_protection", return_value={}), \
                mock.patch.object(keyserver, "fetch_keys_remote",
                                  return_value=[{"kid": "aa", "key": "bb",
                                                 "type": "CONTENT"}]) as fr:
            out = pipeline._ensure_keys(plan, v, mock.Mock())
        self.assertEqual(out, ["aa:bb"])
        self.assertEqual(fr.call_args.kwargs["content_id"], "CID")

    def test_pipeline_ensure_keys_prefers_local_device(self):
        from fta import keyserver, licenses, keys as keymod
        licenses.set_entry("svc-local", "https://lic.example/x", {})
        plan = MediaPlan(service="svc-local", title="T", streams=[], extra={})
        v = StreamVariant("https://x/m.mpd", kind="dash", drm="widevine")
        with mock.patch.object(keyserver, "enabled", return_value=True), \
                mock.patch.object(keymod, "key_layer_ready", return_value=True), \
                mock.patch.object(keymod, "probe_protection", return_value={}), \
                mock.patch.object(keymod, "fetch_keys",
                                  return_value=[{"kid": "aa", "key": "bb",
                                                 "type": "CONTENT"}]):
            out = pipeline._ensure_keys(plan, v, mock.Mock())
        self.assertEqual(out, ["aa:bb"])

    def test_pipeline_ensure_keys_falls_back_to_remote(self):
        from fta import keyserver, licenses, keys as keymod
        from fta.model import KeyError_ as KeyErr
        licenses.set_entry("svc-fallback", "https://lic.example/x", {})
        plan = MediaPlan(service="svc-fallback", title="T", streams=[], extra={})
        v = StreamVariant("https://x/m.mpd", kind="dash", drm="widevine")
        with mock.patch.object(keyserver, "enabled", return_value=True), \
                mock.patch.object(keymod, "key_layer_ready", return_value=True), \
                mock.patch.object(keymod, "probe_protection", return_value={}), \
                mock.patch.object(keymod, "fetch_keys",
                                  side_effect=KeyErr("device broke")), \
                mock.patch.object(keyserver, "fetch_keys_remote",
                                  return_value=[{"kid": "cc", "key": "dd",
                                                 "type": "CONTENT"}]) as fr:
            out = pipeline._ensure_keys(plan, v, mock.Mock())
        self.assertEqual(out, ["cc:dd"])
        self.assertTrue(fr.called)

    def test_pipeline_ensure_keys_no_device_no_remote_raises(self):
        from fta import keyserver, licenses, keys as keymod
        licenses.set_entry("svc-noremote", "https://lic.example/x", {})
        plan = MediaPlan(service="svc-noremote", title="T", streams=[], extra={})
        v = StreamVariant("https://x/m.mpd", kind="dash", drm="widevine")
        with mock.patch.object(keyserver, "enabled", return_value=False), \
                mock.patch.object(keymod, "key_layer_ready", return_value=False), \
                mock.patch.object(keymod, "probe_protection", return_value={}):
            with self.assertRaises(Exception):
                pipeline._ensure_keys(plan, v, mock.Mock())

    def test_pssh_from_kid_builds_widevine_box(self):
        import base64
        kid = "11223344556677889900aabbccddeeff"
        pssh = drm.pssh_from_kid(kid)
        raw = base64.b64decode(pssh)
        self.assertIn(b"pssh", raw[:8])
        self.assertIn(bytes.fromhex("edef8ba979d64acea3c827dcd51d21ed"), raw)
        self.assertIn(bytes.fromhex(kid), raw)
        # dashed / urn forms work too
        self.assertEqual(drm.pssh_from_kid("11223344-5566-7788-9900-aabbccddeeff"), pssh)
        self.assertEqual(drm.pssh_from_kid("urn:uuid:" + kid), pssh)
        self.assertEqual(drm.pssh_from_kid(""), "")

    def test_parse_mpd_protection_finds_laurl(self):
        mpd = ('<MPD><Period><AdaptationSet>'
               '<ContentProtection schemeIdUri="urn:mpeg:dash:mp4protection:2011" value="cenc" '
               'cenc:default_KID="01020304-0506-4708-890a-bc0d0e0f1011"/>'
               '<cenc:pssh>AAAAWBhwFw==</cenc:pssh>'
               '<LaURL>https://lic.example/widevine</LaURL>'
               '</ContentProtection></AdaptationSet></Period></MPD>')
        out = drm.parse_mpd_protection(mpd)
        self.assertEqual(out["pssh"], "AAAAWBhwFw==")
        self.assertEqual(out["kid"], "0102030405064708890abc0d0e0f1011")
        self.assertEqual(out["license_url"], "https://lic.example/widevine")
        self.assertEqual(out["system"], "widevine")

    def test_parse_mpd_protection_laurl_attribute(self):
        mpd = ('<ContentProtection laurl="https://lic.example/wv?k=1" '
               'cenc:default_KID="aabbccddeeff00112233445566778899"/>')
        out = drm.parse_mpd_protection(mpd)
        self.assertEqual(out["license_url"], "https://lic.example/wv?k=1")
        self.assertEqual(out["kid"], "aabbccddeeff00112233445566778899")

    def test_probe_protection_reads_manifest(self):
        from fta import net as fnet
        mpd = ('<MPD><cenc:pssh>AAAAWBhwFw==</cenc:pssh>'
               '<LaURL>https://lic.example/wv</LaURL></MPD>')
        with mock.patch.object(fnet, "request_bytes",
                               return_value=("https://cdn/m.mpd", 200, mpd.encode())):
            out = drm.probe_protection("https://cdn/m.mpd")
        self.assertEqual(out["pssh"], "AAAAWBhwFw==")
        self.assertEqual(out["license_url"], "https://lic.example/wv")

    def test_probe_protection_survives_network_error(self):
        from fta import net as fnet
        with mock.patch.object(fnet, "request_bytes", side_effect=OSError("no dns")):
            self.assertEqual(drm.probe_protection("https://cdn/m.mpd"), {})

    def test_ensure_keys_learns_license_from_manifest(self):
        from fta import keyserver, licenses, keys as keymod
        plan = MediaPlan(service="svc-learn", title="T", streams=[], extra={})
        v = StreamVariant("https://cdn/m.mpd", kind="dash", drm="widevine")
        probe = {"pssh": "AAAAWBhwFw==", "kid": "",
                 "system": "widevine", "license_url": "https://lic.example/wv"}
        with mock.patch.object(keyserver, "enabled", return_value=False), \
                mock.patch.object(keymod, "probe_protection", return_value=probe), \
                mock.patch.object(keymod, "fetch_keys",
                                  return_value=[{"kid": "aa", "key": "bb", "type": "CONTENT"}]) as fk:
            pipeline._ensure_keys(plan, v, mock.Mock())
        args, kwargs = fk.call_args
        self.assertEqual(args[0], "AAAAWBhwFw==")
        self.assertEqual(args[1], "https://lic.example/wv")
        m = licenses.load_map()
        self.assertEqual(m["svc-learn"]["url"], "https://lic.example/wv")
        self.assertIn("learned", m["svc-learn"]["note"])

    def test_ensure_keys_builds_pssh_from_kid(self):
        from fta import keyserver, keys as keymod
        plan = MediaPlan(service="svc-kid", title="T", streams=[],
                         extra={"license_url": "https://lic.example/wv"})
        v = StreamVariant("https://cdn/m.mpd", kind="dash", drm="widevine",
                          kid="11223344556677889900aabbccddeeff")
        with mock.patch.object(keyserver, "enabled", return_value=False), \
                mock.patch.object(keymod, "probe_protection", return_value={}), \
                mock.patch.object(keymod, "fetch_keys",
                                  return_value=[{"kid": "11223344556677889900aabbccddeeff",
                                                 "key": "bb", "type": "CONTENT"}]) as fk:
            pipeline._ensure_keys(plan, v, mock.Mock())
        import base64
        self.assertIn(bytes.fromhex("11223344556677889900aabbccddeeff"),
                      base64.b64decode(fk.call_args.args[0]))

    def test_learn_never_clobbers_user_entry(self):
        from fta import licenses
        licenses.set_entry("svc-a", "https://user.example/lic")
        self.assertFalse(licenses.learn("svc-a", "https://other.example/lic"))
        self.assertEqual(licenses.load_map()["svc-a"]["url"], "https://user.example/lic")
        self.assertTrue(licenses.learn("svc-new", "https://new.example/lic"))
        self.assertEqual(licenses.load_map()["svc-new"]["url"], "https://new.example/lic")


class RelayHealthTests(TempHome):
    def test_health_pass_marks_dead_and_skips_them(self):
        from fta import relay
        relay.save_relays([
            {"id": "uk1", "region": "UK", "url": "http://a:1"},
            {"id": "us1", "region": "US", "url": "http://b:2"},
        ])
        with mock.patch.object(relay, "check_relay",
                               side_effect=[{"country": "GB"}, RuntimeError("timeout")]):
            res = relay.health_pass(log=mock.Mock())
        self.assertEqual([r["healthy"] for r in res], [True, False])
        rows = {r["id"]: r for r in relay.load_relays()}
        self.assertTrue(rows["uk1"]["healthy"])
        self.assertEqual(rows["uk1"]["exit_country"], "GB")
        self.assertFalse(rows["us1"]["healthy"])
        self.assertIn("last_ok", rows["uk1"])
        self.assertIn("last_fail", rows["us1"])
        self.assertEqual([r["id"] for r in relay.healthy_relays()], ["uk1"])


class UpdateVerifyTests(TempHome):
    def test_update_reports_tool_state(self):
        import contextlib
        import io as _io
        from fta import cli as fcli
        with mock.patch("subprocess.run",
                        return_value=mock.Mock(stdout="yt-dlp is up to date",
                                               stderr="", returncode=0)) as rp, \
                mock.patch.object(engines, "ytdlp_path", return_value="C:/bin/yt-dlp.exe"), \
                mock.patch.object(engines, "find_tool", return_value="C:/bin/x.exe"):
            buf = _io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = fcli.main(["update"])
        self.assertEqual(rc, 0)
        self.assertIn("yt-dlp is up to date", buf.getvalue())
        rp.assert_called_once()

    def test_update_check_fails_quietly_offline_404_rate_limit(self):
        from fta import net, updater
        with mock.patch.object(net, "fetch_text", side_effect=OSError("getaddrinfo failed")):
            res = updater.check(current="1.0.0")
        self.assertFalse(res["ok"])
        self.assertFalse(res["update_available"])
        self.assertEqual(res["latest"], "")
        self.assertIn("getaddrinfo", res["error"])
        with mock.patch.object(net, "fetch_text",
                               side_effect=net.HttpError(404, updater.API_URL)):
            res = updater.check(current="1.0.0")
        self.assertFalse(res["ok"])
        self.assertFalse(res["update_available"])
        self.assertIn("no public release metadata", res["error"])
        for status in (403, 429):
            with mock.patch.object(net, "fetch_text",
                                   side_effect=net.HttpError(status, updater.API_URL,
                                                             b"API rate limit exceeded")):
                res = updater.check(current="1.0.0")
            self.assertFalse(res["ok"])
            self.assertFalse(res["update_available"])
            self.assertIn("rate limit", res["error"])

    def test_verify_flags_missing_and_mismatch(self):
        import contextlib
        import hashlib
        import io as _io
        from fta import cli as fcli, config as cfg
        p = Path(self.tmp.name) / "keep.mp4"
        p.write_bytes(b"good-bytes")
        h = hashlib.sha256(b"good-bytes").hexdigest()
        (Path(self.tmp.name) / "keep.fta.json").write_text(
            json.dumps({"files": [{"sha256": h}]}), encoding="utf-8")
        gone = str(Path(self.tmp.name) / "gone.mp4")
        bad = Path(self.tmp.name) / "bad.mp4"
        bad.write_bytes(b"corrupted")
        (Path(self.tmp.name) / "bad.fta.json").write_text(
            json.dumps({"files": [{"sha256": "00" * 32}]}), encoding="utf-8")
        rows = [{"files": [str(p), gone, str(bad)]}]
        cfg.data_dir().mkdir(parents=True, exist_ok=True)
        (cfg.data_dir() / "history.jsonl").write_text(
            "\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["verify"])
        out = buf.getvalue()
        self.assertEqual(rc, 1)
        self.assertIn("missing", out)
        self.assertIn("corrupt: " + str(bad), out)
        self.assertIn("verified 3 file(s): 1 ok, 1 missing, 1 corrupt", out)


class CbcLiveTests(TempHome):
    # a server-rendered live-section page (real shape, trimmed)
    ITEM_TV = {"key": "44-1723589938", "url": "/channel/cbc-tv-ottawa",
               "title": "CBC TV Ottawa", "formattedIdMedia": "15732",
               "type": "Live"}
    ITEM_NEWS = {"key": "16-413430", "url": "/channel/cbc-news-network",
                 "title": "CBC News Network", "formattedIdMedia": "15718",
                 "type": "Live"}
    ITEM_EVENT = {"key": "41318", "url": "live-event/41318",
                  "title": "Information Morning", "formattedIdMedia": "15625",
                  "type": "Live"}
    DATA = ('<script id="__NEXT_DATA__" type="application/json">%s</script>'
            % json.dumps({"props": {"pageProps": {"data": {"lineups": {
                "totalPages": 1, "results": [
                    {"title": "Featured",
                     "items": [ITEM_TV, ITEM_NEWS, ITEM_EVENT]},
                ]}}}}}))

    @staticmethod
    def _validate_json(url_field, error_code=0):
        return json.dumps({"errorCode": error_code, "url": url_field,
                           "message": "geo-block" if error_code == 1 else None})

    def test_relay_chain_token_and_download_share_exit(self):
        from fta import net as fnet
        from fta.resolvers import cbc_live
        token = self._validate_json(
            "https://cbcrclinear-tor2.akamaized.net/hls/live/20000042/x/master.m3u8?hdnts=st=1~exp=2~hmac=a")
        with mock.patch.object(fnet, "fetch_text", side_effect=[self.DATA]), \
                mock.patch.object(fnet, "_proxy_fetch_text",
                                  side_effect=[token, "#EXTM3U\n..."]) as pf, \
                mock.patch("fta.relay.proxy_for_service",
                           return_value="http://ca-relay:3128"):
            plan = cbc_live.cbc_live("https://gem.cbc.ca/live/16")
        # validation call went through the relay; the download is pinned to it
        self.assertEqual(plan.extra.get("proxy"), "http://ca-relay:3128")
        self.assertIn("hdnts=", plan.streams[0].url)
        self.assertEqual(pf.call_count, 2)

    def test_no_relay_means_direct(self):
        from fta import net as fnet
        from fta.resolvers import cbc_live
        tok = self._validate_json("https://amagi/x.m3u8")
        with mock.patch.object(fnet, "fetch_text",
                               side_effect=[self.DATA, tok, "#EXTM3U\n..."]), \
                mock.patch.object(fnet, "_proxy_fetch_text") as pf, \
                mock.patch("fta.relay.proxy_for_service", return_value=None):
            plan = cbc_live.cbc_live("https://gem.cbc.ca/channel/cbc-tv-ottawa")
        self.assertEqual(plan.service, "cbcgem")
        self.assertEqual(plan.title, "CBC TV Ottawa (live)")
        self.assertEqual(plan.streams[0].kind, "hls")
        self.assertEqual(plan.extra.get("proxy"), "")
        pf.assert_not_called()
        self.assertIn("[CBC live]", plan.extra["download_name"])

    def test_live_event_and_geo_error(self):
        from fta import net as fnet
        from fta.resolvers import cbc_live
        from fta.model import ResolveError
        tok = self._validate_json("https://cbcrclinear/x.m3u8")
        with mock.patch.object(fnet, "fetch_text",
                               side_effect=[self.DATA, tok, "#EXTM3U\n..."]), \
                mock.patch.object(fnet, "_proxy_fetch_text"), \
                mock.patch("fta.relay.proxy_for_service", return_value=None):
            plan = cbc_live.cbc_live("https://gem.cbc.ca/live-event/41318")
        self.assertEqual(plan.title, "Information Morning (live)")
        # geo-block: errorCode 1 -> clear relay hint
        geo = self._validate_json("", error_code=1)
        with mock.patch.object(fnet, "fetch_text", side_effect=[self.DATA, geo]), \
                mock.patch("fta.relay.proxy_for_service", return_value=None):
            with self.assertRaises(ResolveError) as cm:
                cbc_live.cbc_live("https://gem.cbc.ca/live-event/41318")
        self.assertIn("relay", str(cm.exception))

    def test_no_match_and_non_live(self):
        from fta import net as fnet
        from fta.resolvers import cbc_live
        from fta.model import ResolveError
        with mock.patch.object(fnet, "fetch_text", return_value=self.DATA):
            with self.assertRaises(ResolveError) as cm:
                cbc_live.cbc_live("https://gem.cbc.ca/live/999999")
        self.assertIn("lineup", str(cm.exception))
        self.assertIsNone(cbc_live.cbc_live(
            "https://gem.cbc.ca/media/schitts-creek/s06e01"))

    def test_live_channels_dedupes(self):
        from fta import net as fnet
        from fta.resolvers import cbc_live
        data = ('<script id="__NEXT_DATA__" type="application/json">%s</script>'
                % json.dumps({"props": {"pageProps": {"data": {"lineups": {
                    "results": [
                        {"title": "A", "items": [self.ITEM_TV, self.ITEM_NEWS]},
                        {"title": "B", "items": [dict(self.ITEM_TV)]},
                    ]}}}}}))
        with mock.patch.object(fnet, "fetch_text", return_value=data):
            chans = cbc_live.live_channels()
        self.assertEqual(len(chans), 2)
        self.assertEqual([c["id_media"] for c in chans], ["15732", "15718"])

    def test_slug_live_url_and_id_media_match(self):
        from fta import net as fnet
        from fta.resolvers import cbc_live
        tok = self._validate_json("https://amagi/x.m3u8")
        for url in ("https://gem.cbc.ca/live/cbc-news-network",
                    "https://gem.cbc.ca/live/15718"):
            with mock.patch.object(fnet, "fetch_text",
                                   side_effect=[self.DATA, tok, "#EXTM3U\n..."]), \
                    mock.patch("fta.relay.proxy_for_service",
                               return_value=None):
                plan = cbc_live.cbc_live(url)
            self.assertEqual(plan.title, "CBC News Network (live)", url)

    def test_dead_relay_is_a_clear_error(self):
        from fta import net as fnet
        from fta.resolvers import cbc_live
        from fta.model import ResolveError
        tok = self._validate_json(
            "https://cbcrclinear-tor2.akamaized.net/x/master.m3u8?hdnts=st=1")
        with mock.patch.object(fnet, "fetch_text",
                               side_effect=[self.DATA]), \
                mock.patch.object(fnet, "_proxy_fetch_text",
                                  side_effect=[tok, Exception("conn reset")]), \
                mock.patch("fta.relay.proxy_for_service",
                           return_value="http://ca-relay:3128"):
            with self.assertRaises(ResolveError) as cm:
                cbc_live.cbc_live("https://gem.cbc.ca/live/16")
        self.assertIn("relay", str(cm.exception))
        self.assertIn("rejected", str(cm.exception))


class EngineDurationTests(TempHome):
    def test_ytdlp_duration_args(self):
        from fta import engines
        outdir = Path(self.tmp.name)
        calls = []

        class P:
            stdout = iter([])
            returncode = 0

            def wait(self, timeout=None):
                pass

        def fake_run(cmd, timeout=None, env=None):
            calls.append(list(cmd))
            (outdir / "dummy.mp4").write_bytes(b"x")  # media made during the run
            return P()

        with mock.patch.object(engines, "ytdlp_path", return_value="y.exe"), \
                mock.patch.object(engines, "_run", side_effect=fake_run):
            files = engines.ytdlp_download(
                "https://example.invalid/live.m3u8", outdir, duration=15)
        self.assertEqual(files, [str(outdir / "dummy.mp4")])
        cmd = calls[0]
        self.assertIn("--downloader", cmd)
        self.assertIn("ffmpeg", cmd)
        self.assertIn("ffmpeg_i:-t 15", cmd)
        # live subtitle playlists never end; a capped recording skips them
        self.assertNotIn("--write-subs", cmd)
        self.assertNotIn("--embed-subs", cmd)

    def test_ytdlp_no_duration_no_downloader_args(self):
        from fta import engines
        outdir = Path(self.tmp.name)
        (outdir / "dummy.mp4").write_bytes(b"x")
        calls = []

        class P:
            stdout = iter([])
            returncode = 0

            def wait(self, timeout=None):
                pass

        def fake_run(cmd, timeout=None, env=None):
            calls.append(list(cmd))
            return P()

        with mock.patch.object(engines, "ytdlp_path", return_value="y.exe"), \
                mock.patch.object(engines, "_run", side_effect=fake_run):
            engines.ytdlp_download("https://example.invalid/x.mp4", outdir)
        self.assertNotIn("--downloader", calls[0])

    def test_nm3u8dl_live_limit_args(self):
        from fta import engines
        outdir = Path(self.tmp.name)
        (outdir / "test.mp4").write_bytes(b"x")
        calls = []

        class P:
            stdout = iter([])
            returncode = 0

            def wait(self, timeout=None):
                pass

        def fake_run(cmd, timeout=None, env=None):
            calls.append(list(cmd))
            (outdir / "test.mp4").write_bytes(b"new-media")
            return P()

        with mock.patch.object(engines, "find_tool", return_value="N.exe"), \
                mock.patch.object(engines, "_run", side_effect=fake_run):
            out = engines.nm3u8dl_download("https://example.invalid/x.m3u8",
                                           outdir, "test", live_limit=15)
        self.assertEqual(out, str(outdir / "test.mp4"))
        self.assertIn("--live-record-limit", calls[0])
        self.assertIn("00:00:15", calls[0])

    def test_nm3u8dl_keyed_download_falls_back_to_ffmpeg_engine(self):
        from fta import engines
        outdir = Path(self.tmp.name)
        (outdir / "test.mp4").write_bytes(b"x")
        calls = []

        class P:
            stdout = iter([])
            returncode = 0

            def wait(self, timeout=None):
                pass

        def fake_run(cmd, timeout=None, env=None):
            calls.append(list(cmd))
            (outdir / "test.mp4").write_bytes(b"new-media")
            return P()

        def tools(name):
            return "N.exe" if name == "N_m3u8DL-RE" else None

        with mock.patch.object(engines, "find_tool", side_effect=tools), \
                mock.patch.object(engines, "_run", side_effect=fake_run):
            engines.nm3u8dl_download("https://example.invalid/x.mpd",
                                     outdir, "test", keys=["aa:bb"],
                                     extra_args=["--custom-range", "0-5"])
        cmd = calls[0]
        self.assertIn("--key", cmd)
        self.assertIn("aa:bb", cmd)
        self.assertEqual(cmd[cmd.index("--decryption-engine") + 1], "FFMPEG")
        self.assertIn("--custom-range", cmd)

    def test_nm3u8dl_keyed_download_respects_mp4decrypt_or_explicit_engine(self):
        from fta import engines
        outdir = Path(self.tmp.name)
        (outdir / "test.mp4").write_bytes(b"x")
        calls = []

        class P:
            stdout = iter([])
            returncode = 0

            def wait(self, timeout=None):
                pass

        def fake_run(cmd, timeout=None, env=None):
            calls.append(list(cmd))
            # vary the size too: NTFS mtime granularity may hide a fast rewrite
            (outdir / "test.mp4").write_bytes(
                b"new-media-%d" % len(calls) + b"x" * len(calls))
            return P()

        def tools(name):
            return "tool.exe"

        with mock.patch.object(engines, "find_tool", side_effect=tools), \
                mock.patch.object(engines, "_run", side_effect=fake_run):
            engines.nm3u8dl_download("https://example.invalid/x.mpd",
                                     outdir, "test", keys=["aa:bb"])
        self.assertNotIn("--decryption-engine", calls[0])
        with mock.patch.object(engines, "find_tool", side_effect=tools), \
                mock.patch.object(engines, "_run", side_effect=fake_run):
            engines.nm3u8dl_download("https://example.invalid/x.mpd", outdir, "test",
                                     keys=["aa:bb"],
                                     extra_args=["--decryption-engine", "MP4DECRYPT"])
        cmd = calls[1]
        self.assertEqual(cmd.count("--decryption-engine"), 1)
        self.assertEqual(cmd[cmd.index("--decryption-engine") + 1], "MP4DECRYPT")




class PlayReadyTests(TempHome):
    PR_SYSID = "9a04f379-89d6-4d57-b7ce-8c2a9a57e7b4"

    @staticmethod
    def _pr_pssh_b64(guid=(0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15)):
        """A well-formed PlayReady PSSH box (system id + PRO with one KID)."""
        import base64
        import struct
        g = bytes(guid)
        kid_b64 = base64.b64encode(g).decode()
        pro_xml = ("<WRMHEADER><DATA><KID>%s</KID></DATA></WRMHEADER>" % kid_b64).encode()
        rec = struct.pack("<HH", 1, len(pro_xml)) + pro_xml
        pro = struct.pack("<IH", len(rec) + 6, 1) + rec
        sysid = bytes.fromhex(PlayReadyTests.PR_SYSID.replace("-", ""))
        box = (struct.pack(">I", len(pro) + 32) + b"pssh" + b"\x00" * 4
               + sysid + struct.pack("<I", len(pro)) + pro)
        return base64.b64encode(box).decode()

    def test_parse_playready_pssh_kid(self):
        from fta import keys
        kid = keys.parse_playready_pssh(self._pr_pssh_b64())
        # first three GUID fields arrive byte-swapped inside the PRO
        self.assertEqual(kid, "030201000504070608090a0b0c0d0e0f")

    def test_parse_playready_rejects_other_boxes(self):
        import base64
        import struct
        from fta import keys
        # a Widevine PSSH box is not PlayReady
        sysid = bytes.fromhex(keys._WV_SYSTEM_ID.replace("-", ""))
        box = struct.pack(">I", 36) + b"pssh" + b"\x00" * 4 + sysid + struct.pack("<I", 0)
        self.assertEqual(keys.parse_playready_pssh(base64.b64encode(box).decode()), "")
        self.assertEqual(keys.parse_playready_pssh(""), "")
        self.assertEqual(keys.parse_playready_pssh("!!!not base64!!!"), "")

    def test_mpd_with_playready_pssh(self):
        from fta import keys
        mpd = ('<MPD><Period><AdaptationSet><ContentProtection>'
               '<cenc:pssh>%s</cenc:pssh></ContentProtection>'
               '</AdaptationSet></Period></MPD>' % self._pr_pssh_b64())
        out = keys.parse_mpd_protection(mpd)
        self.assertEqual(out["system"], "playready")
        self.assertEqual(out["kid"], "030201000504070608090a0b0c0d0e0f")
        # a widevine pssh still reads as widevine
        wv = ('<MPD><ContentProtection schemeIdUri="urn:mpeg:dash:mp4protection:2011"/>'
              '<cenc:pssh>%s</cenc:pssh></MPD>'
              % keys.pssh_from_kid("a" * 32))
        out2 = keys.parse_mpd_protection(wv)
        self.assertEqual(out2["system"], "widevine")


class LibraryMetadataTests(TempHome):
    def test_split_series_title(self):
        from fta import metadata
        s = metadata.split_series_title("The Rifleman S03E14 - The Guest")
        self.assertEqual(s["show"], "The Rifleman")
        self.assertEqual((s["season"], s["episode"]), (3, 14))
        self.assertEqual(s["after"], "The Guest")
        s2 = metadata.split_series_title("Casualty (1986) S12E01")
        self.assertEqual(s2["show"], "Casualty")
        self.assertEqual(s2["year"], 1986)
        self.assertIsNone(metadata.split_series_title("Just a Movie")["season"])

    def test_tvmaze_lookup_and_cache(self):
        from fta import metadata, net as fnet
        body = json.dumps([{"show": {"id": 1234, "name": "The Rifleman",
                                     "premiered": "1958-09-30",
                                     "network": {"name": "ABC"},
                                     "genres": ["Western"],
                                     "summary": "<p>A western.</p>",
                                     "url": "https://tvmaze.com/shows/1"}}]).encode()
        with mock.patch.object(fnet, "request_bytes", return_value=("u", 200, body)) as rb:
            meta = metadata.tvmaze_lookup("the rifleman")
        self.assertEqual(meta["tvmaze_id"], 1234)
        self.assertEqual(meta["year"], 1958)
        self.assertEqual(meta["network"], "ABC")
        self.assertEqual(meta["summary"], "A western.")
        # second call hits the cache, not the network
        with mock.patch.object(fnet, "request_bytes", side_effect=OSError("no")):
            self.assertEqual(metadata.tvmaze_lookup("the rifleman")["tvmaze_id"], 1234)
        rb.assert_called_once()
        # network failure -> empty, no cache poison
        self.assertEqual(metadata.tvmaze_lookup("totally unknown show xyz"), {})

    def test_write_nfo_episode_and_movie(self):
        from fta import metadata
        from pathlib import Path as P
        plan = MediaPlan(title="The Rifleman S03E14 - The Guest", service="svc",
                         service_name="Service X", page_url="https://x/w",
                         notes="n", extra={"tvmaze": {"tvmaze_id": 1234, "name": "The Rifleman",
                                                      "summary": "A western.",
                                                      "genres": ["Western"],
                                                      "premiered": "1958-09-30"}})
        f = P(self.tmp.name) / "The Rifleman S03E14 - The Guest.mp4"
        f.write_bytes(b"x")
        nfo = metadata.write_library_nfos([str(f)], plan)
        self.assertEqual(len(nfo), 1)
        xml = P(nfo[0]).read_text(encoding="utf-8")
        self.assertIn("<episodedetails>", xml)
        self.assertIn("<showtitle>The Rifleman</showtitle>", xml)
        self.assertIn("<season>3</season>", xml)
        self.assertIn("<episode>14</episode>", xml)
        self.assertIn('<uniqueid type="tvmaze" default="true">1234</uniqueid>', xml)
        self.assertIn("<studio>Service X</studio>", xml)
        # movie flavor for a plain title
        plan2 = MediaPlan(title="Some Film", service="svc", streams=[], extra={})
        f2 = P(self.tmp.name) / "Some Film.mp4"
        f2.write_bytes(b"x")
        nfo2 = metadata.write_library_nfos([str(f2)], plan2)
        xml2 = P(nfo2[0]).read_text(encoding="utf-8")
        self.assertIn("<movie>", xml2)
        self.assertIn("<title>Some Film</title>", xml2)

    def test_nfos_skip_audio_files(self):
        from fta import metadata
        from pathlib import Path as P
        plan = MediaPlan(title="Song", service="svc", streams=[], extra={})
        f = P(self.tmp.name) / "Song.mp3"
        f.write_bytes(b"x")
        self.assertEqual(metadata.write_library_nfos([str(f)], plan), [])

    def test_pipeline_writes_nfo_and_episode_naming(self):
        page = ('<meta property="og:title" content="NFO Show S02E05 - Pilot" />'
                '<meta property="og:video" content="https://cdn/nfo.mp4" />')
        with MockNet({"example.com": page}):
            plan = pipeline.resolve("https://example.com/watch/nfo", log=mock.Mock())

        def fake_dl(url, outdir, **kw):
            p = Path(outdir) / "NFO Show S02E05 - Pilot.mp4"
            p.write_bytes(b"x")
            return [str(p)]
        with mock.patch.object(engines, "ytdlp_download", side_effect=fake_dl) as dl, \
                mock.patch("fta.metadata.tvmaze_lookup", return_value={}):
            res = pipeline.download(plan, outdir=self.tmp.name, log=mock.Mock())
        self.assertEqual(len(res["nfo"]), 1)
        self.assertTrue(Path(res["nfo"][0]).is_file())
        # library naming applied for SxxEyy titles without explicit name
        args, kwargs = dl.call_args
        self.assertEqual(kwargs.get("name"), "NFO Show S02E05 - Pilot.%(ext)s")
        # explicit name wins over library naming
        with mock.patch.object(engines, "ytdlp_download", side_effect=fake_dl) as dl2, \
                mock.patch("fta.metadata.tvmaze_lookup", return_value={}):
            pipeline.download(plan, outdir=self.tmp.name, log=mock.Mock(),
                              name="My Name.%(ext)s")
        args2, kwargs2 = dl2.call_args
        self.assertEqual(kwargs2.get("name"), "My Name.%(ext)s")

    def test_nfo_disabled_leaves_no_nfo(self):
        from fta import config as cfg
        page = ('<meta property="og:title" content="NFO Show S02E05 - Pilot" />'
                '<meta property="og:video" content="https://cdn/nfo.mp4" />')
        with MockNet({"example.com": page}):
            plan = pipeline.resolve("https://example.com/watch/nfo", log=mock.Mock())
        old = cfg.settings().get("write_nfo", True)
        cfg.save_settings({"write_nfo": False})
        try:
            def fake_dl(url, outdir, **kw):
                p = Path(outdir) / "NFO Show S02E05 - Pilot.mp4"
                p.write_bytes(b"x")
                return [str(p)]
            with mock.patch.object(engines, "ytdlp_download", side_effect=fake_dl):
                res = pipeline.download(plan, outdir=self.tmp.name, log=mock.Mock())
            self.assertEqual(res.get("nfo"), [])
        finally:
            cfg.save_settings({"write_nfo": bool(old)})


class WatchlistTests(TempHome):
    def _plan(self, urls):
        eps = [{"title": "Ep %s" % u[-1], "url": u} for u in urls]
        return MediaPlan(title="My Show", service="svc-x", streams=[],
                         extra={"episodes": eps, "expand": True})

    def test_add_marks_seen_and_check_queues_new(self):
        from fta import watch
        urls = ["https://x/ep1", "https://x/ep2"]
        fake = mock.Mock(side_effect=[self._plan(urls), self._plan(urls + ["https://x/ep3"])])
        item = watch.add("https://x/show", resolve=fake)
        self.assertEqual(item["episodes"], urls)
        q = mock.Mock()
        rep = watch.check(item["id"], queue=q, resolve=fake)
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["new"], 1)
        q.add_many.assert_called_once_with(["https://x/ep3"])
        rows = watch.load()
        self.assertEqual(rows[0]["episodes"], urls + ["https://x/ep3"])

    def test_check_no_new_does_not_queue(self):
        from fta import watch
        urls = ["https://x/ep1"]
        fake = mock.Mock(side_effect=[self._plan(urls), self._plan(urls)])
        item = watch.add("https://x/show", resolve=fake)
        q = mock.Mock()
        rep = watch.check(item["id"], queue=q, resolve=fake)
        self.assertEqual(rep["new"], 0)
        q.add_many.assert_not_called()

    def test_add_backlog_leaves_all_unseen(self):
        from fta import watch
        fake = mock.Mock(return_value=self._plan(["https://x/ep1", "https://x/ep2"]))
        item = watch.add("https://x/show", backlog=True, resolve=fake)
        self.assertEqual(item["episodes"], [])
        q = mock.Mock()
        fake2 = mock.Mock(return_value=self._plan(["https://x/ep1", "https://x/ep2"]))
        rep = watch.check(item["id"], queue=q, resolve=fake2)
        self.assertEqual(rep["new"], 2)

    def test_remove_and_missing(self):
        from fta import watch
        fake = mock.Mock(return_value=self._plan(["https://x/ep1"]))
        item = watch.add("https://x/show", resolve=fake)
        self.assertTrue(watch.remove(item["id"]))
        self.assertFalse(watch.remove(item["id"]))
        rep = watch.check("nopes", queue=None, resolve=fake)
        self.assertFalse(rep["ok"])

    def test_episode_keys_skip_broken_entries(self):
        from fta import watch
        plan = MediaPlan(title="T", streams=[],
                         extra={"episodes": [{"title": "a"}, {"url": "https://x/1"},
                                             "junk", {}]})
        self.assertEqual(watch.episode_keys(plan), ["a", "https://x/1"])


class XumoTests(TempHome):
    LINEUP = ('{"channel": {"item": ['
              '{"guid": {"value": "99951216"}, "title": "The Rifleman", "number": 1107,'
              ' "genre": [{"value": "Westerns & Country"}],'
              ' "properties": {"is_live": "true"}},'
              '{"guid": {"value": "42"}, "title": "News", "properties": {"is_live": "true"}},'
              '"junk"]}}')

    def test_live_channels_parses_lineup(self):
        from fta import net as fnet
        from fta.resolvers import fast
        with mock.patch.object(fnet, "fetch_text", return_value=self.LINEUP):
            chans = fast.live_channels()
        self.assertEqual(len(chans), 2)
        self.assertEqual(chans[0]["id"], "99951216")
        self.assertEqual(chans[0]["title"], "The Rifleman")
        self.assertEqual(chans[0]["genre"], "Westerns & Country")
        self.assertTrue(chans[0]["is_live"])

    def test_xumo_live_resolves_onnow_stream(self):
        from fta import net as fnet
        from fta.resolvers import fast
        onnow = json.dumps({"id": "XM0ABC123XYZ", "channelId": 99951216})
        detail = json.dumps({"providers": [
            {"title": "FilmRise", "sources": [
                {"uri": "https://live-content.xumo.com/260/content/XM0ABC123XYZ/"
                        "22126011/0.m3u8", "width": 576},
                {"uri": "https://live-content.xumo.com/260/content/XM0ABC123XYZ/"
                        "22126011/master.m3u8", "width": 576},
            ]}]})
        seen = []

        def fake_fetch(url, timeout=25, **kw):
            seen.append(url)
            if "onnow.json" in url:
                return onnow
            if "/asset/XM0ABC123XYZ.json" in url:
                return detail
            return self.LINEUP

        with mock.patch.object(fnet, "fetch_text", side_effect=fake_fetch):
            plan = fast.xumo("https://play.xumo.com/live/99951216", log=mock.Mock())
        self.assertEqual(plan.service, "xumo")
        self.assertEqual(plan.title, "The Rifleman (live)")
        self.assertEqual(plan.streams[0].kind, "hls")
        self.assertIn("master.m3u8", plan.streams[0].url)
        self.assertTrue(any("onnow.json" in u for u in seen))
        self.assertIn("Xumo live", plan.extra["download_name"])
        self.assertEqual(plan.extra.get("proxy"), "")

    def test_xumo_non_live_url_returns_none(self):
        from fta.resolvers import fast
        self.assertIsNone(fast.xumo("https://play.xumo.com/movies/123"))

    def test_xumo_onnow_error_message_mentions_relay(self):
        from fta import net as fnet
        from fta.resolvers import fast
        with mock.patch.object(fnet, "fetch_text",
                               side_effect=[self.LINEUP, OSError("HTTP 400")]):
            with self.assertRaises(ResolveError) as cm:
                fast.xumo("https://play.xumo.com/live/42")
        self.assertIn("relay", str(cm.exception))

    def test_live_channels_uses_cache(self):
        from fta import net as fnet
        from fta.resolvers import fast
        with mock.patch.object(fnet, "fetch_text", return_value=self.LINEUP):
            first = fast.live_channels()
        self.assertEqual(len(first), 2)
        with mock.patch.object(fnet, "fetch_text",
                               side_effect=OSError("must not refetch")):
            second = fast.live_channels()
        self.assertEqual(second, first)

    def test_xumo_asset_fallback_qs(self):
        from fta import net as fnet
        from fta.resolvers import fast
        onnow = json.dumps({"id": "XM0FALLBACK1", "channelId": 99951216})
        full = json.dumps({"id": "XM0FALLBACK1", "title": "Fallback Show",
                           "providers": [{"sources": [
                               {"uri": "https://live-content.xumo.com/260/content/"
                                       "XM0FALLBACK1/1/master.m3u8", "width": 720}]}]})
        calls = []

        def fake_fetch(url, timeout=25, **kw):
            calls.append(url)
            if "onnow.json" in url:
                return onnow
            if "/asset/XM0FALLBACK1.json" in url:
                if "VIDEO_QS" in url or "connectorId&f=title&f=providers&f=descriptions" in url:
                    return full
                return json.dumps({"id": "XM0FALLBACK1"})
            return self.LINEUP

        with mock.patch.object(fnet, "fetch_text", side_effect=fake_fetch):
            plan = fast.xumo("https://play.xumo.com/live/99951216", log=mock.Mock())
        self.assertIn("master.m3u8", plan.streams[0].url)
        asset_calls = [u for u in calls if "/asset/XM0FALLBACK1.json" in u]
        self.assertGreaterEqual(len(asset_calls), 2)


class HealthSweepTests(TempHome):
    def test_check_service_verdicts(self):
        from fta import health, net as fnet
        good = registry.get("youtube")
        with mock.patch.object(fnet, "request_bytes", return_value=("u", 200, b"<html>")):
            r = health.check_service(good)
        self.assertEqual(r["verdict"], "ok")
        with mock.patch.object(fnet, "request_bytes",
                               side_effect=fnet.HttpError(403, "u", b"")):
            r = health.check_service(good)
        self.assertEqual(r["verdict"], "blocked")
        self.assertIn("403", r["detail"])
        with mock.patch.object(fnet, "request_bytes", side_effect=OSError("dns fail")):
            r = health.check_service(good)
        self.assertEqual(r["verdict"], "dead")
        self.assertIn("dns", r["detail"])

    def test_sweep_stores_verdicts_as_user_state(self):
        from fta import health
        svcs = registry.all_services()[:6]
        # deterministic per service: position 3 is the dead one
        assigned = {s.id: v for s, bucket in zip(svcs, ["ok", "ok", "blocked", "dead", "ok", "ok"])
                    for v in [bucket]}
        with mock.patch.object(health, "check_service",
                               side_effect=lambda s, timeout=12:
                               {"id": s.id, "verdict": assigned[s.id],
                                "detail": "", "at": 1}):
            res = health.sweep(svcs, workers=3)
        self.assertEqual(len(res), 6)
        self.assertEqual(health.summary(res),
                         {"ok": 4, "blocked": 1, "dead": 1})
        # verdicts overlay user state, tracked services.json stays clean
        self.assertEqual(registry.get(svcs[3].id).status, "dead")
        p = config.data_dir() / "service_status.json"
        self.assertTrue(p.is_file())
        rows = json.loads(p.read_text(encoding="utf-8"))
        self.assertIn(svcs[3].id, rows)
        # a registry reload overlays the same verdicts
        registry.reload()
        self.assertEqual(registry.get(svcs[3].id).status, "dead")
        self.assertEqual(registry.get(svcs[0].id).status, "ok")

    def test_dead_services_helper(self):
        from fta import health
        svcs = registry.all_services()[:4]
        with mock.patch.object(health, "check_service",
                               side_effect=lambda s, timeout=12:
                               {"id": s.id, "verdict": "dead", "detail": "", "at": 1}):
            health.sweep(svcs, workers=4)
        dead = health.dead_services()
        self.assertTrue(dead)
        self.assertTrue(all(s.status == "dead" for s in dead))




class KeyLayerTests(TempHome):
    def test_status_without_device(self):
        from fta import keys
        st = keys.status()
        # hosted CDM is off by default; without a device the key layer isn't ready
        self.assertFalse(st["ready"])
        self.assertEqual(st["device"], "")
        self.assertTrue(st["library"])
        self.assertFalse(st["remote"]["enabled"])
        config.save_settings({"remote_cdm": True})
        st = keys.status()
        self.assertTrue(st["ready"])
        self.assertTrue(st["remote"]["enabled"])

    def test_status_without_device_or_remote(self):
        from fta import keys
        config.save_settings({"remote_cdm": False})
        st = keys.status()
        self.assertFalse(st["ready"])
        self.assertFalse(st["remote"]["enabled"])

    def test_install_device_validated_and_copied(self):
        from fta import keys
        src = Path(self.tmp.name) / "my.wvd"
        src.write_bytes(b"device-bytes")
        with mock.patch.object(keys, "_validate_device", return_value=(True, "device file loaded")):
            ok, msg = keys.install_device(src)
        self.assertTrue(ok)
        self.assertIn("device.wvd", msg)
        self.assertEqual(keys.find_device().read_bytes(), b"device-bytes")
        self.assertTrue(keys.status()["ready"])

    def test_install_device_rejects_invalid(self):
        from fta import keys
        src = Path(self.tmp.name) / "bad.wvd"
        src.write_bytes(b"nope")
        with mock.patch.object(keys, "_validate_device", return_value=(False, "bad file")):
            ok, msg = keys.install_device(src)
        self.assertFalse(ok)
        self.assertIsNone(keys.find_device())

    def test_install_device_requires_wvd_suffix(self):
        from fta import keys
        src = Path(self.tmp.name) / "device.bin"
        src.write_bytes(b"x")
        ok, msg = keys.install_device(src)
        self.assertFalse(ok)
        self.assertIn(".wvd", msg)

    def test_install_device_base64(self):
        import base64
        from fta import keys
        blob = b"WVD\x00" + b"device-payload-bytes"
        text = base64.b64encode(blob).decode()
        with mock.patch.object(keys, "_validate_device", return_value=(True, "device file loaded")):
            ok, msg = keys.install_device_base64(text)
        self.assertTrue(ok, msg)
        self.assertEqual(keys.find_device().read_bytes(), blob)

    def test_install_device_base64_rejects_garbage(self):
        from fta import keys
        ok, msg = keys.install_device_base64("this is not base64 !!!")
        self.assertFalse(ok)
        ok2, msg2 = keys.install_device_base64("aGVsbG8gd29ybGQgdGhpcyBpcyBub3QgYSB3dmQ=")
        self.assertFalse(ok2)
        self.assertIn("WVD", msg2)
        self.assertIsNone(keys.find_device())

    def test_base64_via_env_is_materialized(self):
        import base64
        from fta import keys
        blob = b"WVD\x00env-device-bytes"
        os.environ["FTA_CDM_B64"] = base64.b64encode(blob).decode()
        try:
            dev = keys.find_device()
            self.assertIsNotNone(dev)
            self.assertEqual(dev.read_bytes(), blob)
            self.assertTrue(dev.name.endswith(".wvd"))
        finally:
            os.environ.pop("FTA_CDM_B64", None)

    def test_base64_device_file_in_config(self):
        import base64
        from fta import keys
        d = keys.cdm_dir()
        d.mkdir(parents=True, exist_ok=True)
        blob = b"WVD\x00file-device-bytes"
        (d / "device.b64").write_text(base64.b64encode(blob).decode(), encoding="utf-8")
        dev = keys.find_device()
        self.assertEqual(dev.read_bytes(), blob)


class BrowserCookieTests(TempHome):
    def _firefox_db(self, rows):
        import sqlite3
        db = Path(self.tmp.name) / "cookies.sqlite"
        con = sqlite3.connect(str(db))
        con.execute("CREATE TABLE moz_cookies (host TEXT, name TEXT, value TEXT, path TEXT, "
                    "expiry INTEGER, isSecure INTEGER, isHttpOnly INTEGER)")
        for r in rows:
            con.execute("INSERT INTO moz_cookies VALUES (?,?,?,?,?,?,?)", r)
        con.commit()
        con.close()
        return db

    def _chromium_db(self, rows):
        import sqlite3
        db = Path(self.tmp.name) / "Cookies"
        con = sqlite3.connect(str(db))
        con.execute("CREATE TABLE cookies (host_key TEXT, name TEXT, value TEXT, "
                    "encrypted_value BLOB, path TEXT, expires_utc INTEGER, is_secure INTEGER, "
                    "is_httponly INTEGER)")
        for r in rows:
            con.execute("INSERT INTO cookies VALUES (?,?,?,?,?,?,?,0)", r)
        con.commit()
        con.close()
        return db

    def test_firefox_read_filters_hosts(self):
        from fta import browsers
        db = self._firefox_db([
            (".netflix.com", "NetflixId", "v1", "/", 1900000000, 1, 1),
            ("www.netflix.com", "flwssn", "x", "/", 1900000000, 0, 0),
            (".example.org", "other", "y", "/", 1900000000, 1, 0),
        ])
        rows = browsers.read_firefox_hosts(["netflix.com"], db_path=db)
        self.assertEqual(sorted(r[1] for r in rows), ["NetflixId", "flwssn"])
        self.assertTrue(rows[0][4])  # secure flag preserved

    def _aes(self):
        libs = str(config.libs_dir())
        if libs not in sys.path:
            sys.path.insert(0, libs)
        from Crypto.Cipher import AES
        return AES

    def test_chromium_plain_and_aesgcm_values(self):
        import hashlib
        from fta import browsers
        AES = self._aes()
        key = b"K" * 32
        host = ".netflix.com"
        value = "secret-session-value"
        nonce = b"N" * 12
        c = AES.new(key, AES.MODE_GCM, nonce=nonce)
        ct, tag = c.encrypt_and_digest(hashlib.sha256(host.encode()).digest() + value.encode())
        blob = b"v10" + nonce + ct + tag
        db = self._chromium_db([
            (host, "enc", "", blob, "/", 0, 1),
            (".netflix.com", "plain", "p1", b"", "/", 0, 0),
            (".other.com", "x", "y", b"", "/", 0, 0),
        ])
        rows = browsers.read_chromium_hosts(["netflix.com"], db_path=db, root_dir=None, key=key)
        got = {r[1]: r[2] for r in rows}
        self.assertEqual(got, {"enc": value, "plain": "p1"})

    def test_chromium_legacy_v10_without_host_prefix(self):
        from fta import browsers
        AES = self._aes()
        key = b"Z" * 32
        nonce = b"Q" * 12
        c = AES.new(key, AES.MODE_GCM, nonce=nonce)
        ct, tag = c.encrypt_and_digest(b"legacy-value")
        blob = b"v10" + nonce + ct + tag
        self.assertEqual(browsers._decrypt_chromium(blob, key, ".x.com"), "legacy-value")

    def test_chromium_expires_conversion(self):
        from fta import browsers
        # 2026-01-01T00:00:00Z in Chrome epoch microseconds
        chrome_us = (1767225600 + 11644473600) * 1_000_000
        self.assertEqual(browsers._chromium_expires(chrome_us), 1767225600)
        self.assertEqual(browsers._chromium_expires(0), 0)

    def test_import_from_browser_writes_file(self):
        from fta import browsers
        fake = {"rows": [(".netflix.com", "NetflixId", "abc", "/", True, 0),
                         (".netflix.com", "SecureNetflixId", "xyz", "/", True, 0)],
                "by_browser": {"chrome": 2}, "hosts": ["netflix.com"]}
        with mock.patch.object(browsers, "collect_for_service", return_value=fake):
            res = browsers.import_from_browser("netflix")
        self.assertTrue(res["ok"])
        self.assertEqual(res["written"], 2)
        from fta import cookies
        rows = cookies.parse_netscape_rows(Path(res["path"]).read_text(encoding="utf-8"))
        self.assertEqual({r[5]: r[6] for r in rows},
                         {"NetflixId": "abc", "SecureNetflixId": "xyz"})

    def test_import_from_browser_none_found(self):
        from fta import browsers
        fake = {"rows": [], "by_browser": {}, "hosts": ["netflix.com"]}
        with mock.patch.object(browsers, "collect_for_service", return_value=fake):
            res = browsers.import_from_browser("netflix")
        self.assertFalse(res["ok"])
        self.assertIn("sign in", res["error"])
        self.assertFalse(browsers.import_from_browser("nope-not-a-service")["ok"])

    def test_chromium_v20_and_v11_are_not_supported(self):
        import hashlib
        from fta import browsers
        AES = self._aes()
        key = b"A" * 32
        host = ".netflix.com"
        value = "v20-session-value"
        nonce = b"X" * 12
        c = AES.new(key, AES.MODE_GCM, nonce=nonce)
        ct, tag = c.encrypt_and_digest(
            hashlib.sha256(host.encode()).digest() + value.encode())
        blob = b"v20" + nonce + ct + tag
        self.assertEqual(browsers._decrypt_chromium(blob, key, host), "")
        self.assertEqual(browsers._decrypt_chromium(b"v11" + nonce + b"x" * 40, key, host), "")

    def test_chromium_v20_skip_is_counted_as_locked(self):
        from fta import browsers
        blob = b"v20" + b"Y" * 12 + b"\x01" * 40  # app-bound: unsupported
        db = self._chromium_db([(".netflix.com", "ab", "", blob, "/", 0, 1)])
        stats = {}
        rows = browsers.read_chromium_hosts(["netflix.com"], db_path=db,
                                            root_dir=None, key=None, stats=stats)
        self.assertEqual(rows, [])
        self.assertEqual(stats, {"v20": 1})
        plain = browsers.read_chromium_hosts(["netflix.com"], db_path=db,
                                             root_dir=None, key=None)
        self.assertEqual(plain, [])  # no stats dict: same graceful skip

    def test_chromium_busy_db_is_reported(self):
        from fta import browsers
        missing = Path(self.tmp.name) / "nope" / "Cookies"
        stats = {}
        rows = browsers.read_chromium_hosts(["netflix.com"], db_path=missing,
                                            root_dir=None, stats=stats)
        self.assertEqual(rows, [])
        self.assertEqual(stats, {"in_use": 1})

    def _v20_root(self):
        import sqlite3
        root = Path(self.tmp.name) / "Chrome" / "User Data"
        net = root / "Default" / "Network"
        net.mkdir(parents=True)
        blob = b"v20" + b"\x03" * 12 + b"\x01" * 40
        con = sqlite3.connect(str(net / "Cookies"))
        con.execute("CREATE TABLE cookies (host_key TEXT, name TEXT, value TEXT, "
                    "encrypted_value BLOB, path TEXT, expires_utc INTEGER, "
                    "is_secure INTEGER, is_httponly INTEGER)")
        con.execute("INSERT INTO cookies VALUES (?,?,?,?,?,?,?,0)",
                    (".netflix.com", "ab", "", blob, "/", 0, 1))
        con.commit()
        con.close()
        return root, net / "Cookies"

    def test_collect_reports_unsupported_v20(self):
        from fta import browsers
        root, db = self._v20_root()
        with mock.patch.object(browsers, "_firefox_dbs", return_value=[]), \
             mock.patch.object(browsers, "_CHROMIUM_ROOTS",
                               [("chrome", root)]), \
             mock.patch.object(browsers, "_chromium_dbs",
                               return_value=[("chrome", "Default", db, root)]), \
             mock.patch.object(browsers, "_chromium_master_key",
                               return_value=None):
            got = browsers.collect_for_service("netflix",
                                               browsers=["chrome"])
        self.assertEqual(got["rows"], [])
        self.assertEqual(got["locked"], {"chrome": 1})
        self.assertEqual(got["busy"], [])

    def test_collect_reports_busy_browser(self):
        from fta import browsers
        root = Path(self.tmp.name) / "Edge" / "User Data"
        root.mkdir(parents=True)
        with mock.patch.object(browsers, "_firefox_dbs", return_value=[]), \
             mock.patch.object(browsers, "_CHROMIUM_ROOTS",
                               [("edge", root)]), \
             mock.patch.object(browsers, "_chromium_dbs",
                               return_value=[("edge", "Default",
                                              root / "nope", root)]), \
             mock.patch.object(browsers, "_chromium_master_key",
                               return_value=None):
            got = browsers.collect_for_service("netflix", browsers=["edge"])
        self.assertEqual(got["rows"], [])
        self.assertEqual(got["busy"], ["edge"])
        self.assertEqual(got["locked"], {})

    def test_import_error_explains_unsupported_v20(self):
        from fta import browsers
        fake = {"rows": [], "by_browser": {}, "hosts": ["netflix.com"],
                "locked": {"chrome": 26}, "busy": []}
        with mock.patch.object(browsers, "collect_for_service",
                               return_value=fake):
            res = browsers.import_from_browser("netflix", browsers=["chrome"])
        self.assertFalse(res["ok"])
        self.assertIn("v20 app-bound encrypted", res["error"])
        self.assertIn("not supported", res["error"])
        self.assertIn("Chrome", res["error"])
        self.assertIn("26 matching cookies", res["error"])
        self.assertIn("Firefox", res["error"])
        self.assertIn("paste cookies manually", res["error"])
        self.assertIn("fta cookies import netflix", res["error"])
        self.assertEqual(res["locked"], {"chrome": 26})

    def test_import_error_tells_to_close_a_running_browser(self):
        from fta import browsers
        fake = {"rows": [], "by_browser": {}, "hosts": ["netflix.com"],
                "locked": {}, "busy": ["chrome"]}
        with mock.patch.object(browsers, "collect_for_service",
                               return_value=fake):
            res = browsers.import_from_browser("netflix")
        self.assertFalse(res["ok"])
        self.assertIn("has its cookie database locked", res["error"])
        self.assertIn("close chrome and try again", res["error"])
        self.assertNotIn("v20", res["error"])

    def test_no_v20_or_browser_debugging_helpers(self):
        from fta import browsers
        for attr in ("_ELEVATOR", "_APPB_CACHE", "_elevator_decrypt",
                     "_app_bound_key", "_cdp_cookie_rows", "_cdp_one_profile",
                     "_repair_hkcu_typelib", "_browser_exe", "_ws_connect"):
            self.assertFalse(hasattr(browsers, attr), attr)

    def test_opera_root_doubles_as_the_profile(self):
        import sqlite3
        from fta import browsers
        root = Path(self.tmp.name) / "Opera Stable"
        net = root / "Network"
        net.mkdir(parents=True)
        con = sqlite3.connect(str(net / "Cookies"))
        con.execute("CREATE TABLE cookies (host_key TEXT, name TEXT, value TEXT, "
                    "encrypted_value BLOB, path TEXT, expires_utc INTEGER, "
                    "is_secure INTEGER, is_httponly INTEGER)")
        con.close()
        with mock.patch.object(browsers, "_CHROMIUM_ROOTS", [("opera", root)]):
            dbs = browsers._chromium_dbs()
        self.assertEqual([(b, prof) for b, prof, _db, _r in dbs],
                         [("opera", "Opera Stable")])

    def test_firefox_family_discovery(self):
        import sqlite3
        from fta import browsers
        roots = []
        for name in ("firefox", "waterfox", "librewolf", "palemoon"):
            profs = Path(self.tmp.name) / name / "Profiles"
            prof = profs / "abc.default"
            prof.mkdir(parents=True)
            con = sqlite3.connect(str(prof / "cookies.sqlite"))
            con.execute("CREATE TABLE moz_cookies (host TEXT, name TEXT, "
                        "value TEXT, path TEXT, expiry INTEGER, isSecure INTEGER, "
                        "isHttpOnly INTEGER)")
            con.close()
            roots.append((name, profs))
        (roots[0][1] / "no-db").mkdir()  # a profile without a cookie db
        with mock.patch.object(browsers, "_FIREFOX_ROOTS", roots):
            dbs = browsers._firefox_dbs()
        self.assertEqual([b for b, _db in dbs],
                         ["firefox", "waterfox", "librewolf", "palemoon"])

    def test_collect_for_service_filters_families(self):
        from fta import browsers
        ff_rows = [(".netflix.com", "FF", "1", "/", True, 0)]
        cr_rows = [(".netflix.com", "CR", "2", "/", True, 0)]
        root = Path(self.tmp.name) / "root"
        root.mkdir()
        db = Path(self.tmp.name) / "Cookies"
        db.write_bytes(b"")
        with mock.patch.object(browsers, "_firefox_dbs",
                               return_value=[("firefox", Path("x"))]), \
             mock.patch.object(browsers, "read_firefox_hosts",
                               return_value=ff_rows) as rf, \
             mock.patch.object(browsers, "_CHROMIUM_ROOTS", [("chrome", root)]), \
             mock.patch.object(browsers, "_chromium_dbs",
                               return_value=[("chrome", "Default", db, root)]), \
             mock.patch.object(browsers, "_chromium_master_key",
                               return_value=None), \
             mock.patch.object(browsers, "read_chromium_hosts",
                               return_value=cr_rows) as rc:
            got = browsers.collect_for_service("netflix", browsers=["firefox"])
            self.assertEqual([r[1] for r in got["rows"]], ["FF"])
            self.assertEqual(got["by_browser"], {"firefox": 1})
            rc.assert_not_called()
            rf.reset_mock()
            got2 = browsers.collect_for_service("netflix", browsers=["chrome"])
            self.assertEqual([r[1] for r in got2["rows"]], ["CR"])
            rf.assert_not_called()
            rf.reset_mock()
            got3 = browsers.collect_for_service("netflix",
                                                browsers=["firefox", "chrome"])
            self.assertEqual([r[1] for r in got3["rows"]], ["FF", "CR"])

    def test_collect_never_falls_back_to_browser_launching(self):
        from fta import browsers
        cr_rows = [(".netflix.com", "CR", "2", "/", True, 0)]
        root = Path(self.tmp.name) / "root"
        root.mkdir()
        db = Path(self.tmp.name) / "Cookies"
        db.write_bytes(b"")

        def fake_read(hosts, **kw):
            if kw.get("stats") is not None:
                kw["stats"]["v20"] = 2
            return cr_rows

        for name in ("chrome", "edge", "brave", "vivaldi", "opera", "chromium"):
            with mock.patch.object(browsers, "_firefox_dbs", return_value=[]), \
                 mock.patch.object(browsers, "_CHROMIUM_ROOTS",
                                   [(name, root)]), \
                 mock.patch.object(browsers, "_chromium_dbs",
                                   return_value=[(name, "Default", db, root)]), \
                 mock.patch.object(browsers, "_chromium_master_key",
                                   return_value=None), \
                 mock.patch.object(browsers, "read_chromium_hosts",
                                   side_effect=fake_read):
                got = browsers.collect_for_service("netflix", browsers=[name])
            self.assertEqual([r[1] for r in got["rows"]], ["CR"])
            self.assertEqual(got["locked"], {name: 2})

    def test_browsers_spans_both_families(self):
        from fta import browsers
        self.assertEqual(browsers.BROWSERS,
                         browsers.FIREFOX_FAMILY + browsers.CHROMIUM_FAMILY)
        self.assertIn("chrome", browsers.BROWSERS)
        self.assertIn("firefox", browsers.BROWSERS)


class SessionCheckTests(TempHome):
    def _write(self, service, text):
        from fta import cookies
        d = cookies.cookies_dir()
        d.mkdir(parents=True, exist_ok=True)
        (d / ("%s.txt" % service)).write_text(text, encoding="utf-8")

    def test_missing_file(self):
        from fta import cookies
        res = cookies.check("netflix")
        self.assertFalse(res["ok"])
        self.assertIn("no cookie file", res["message"])

    def test_no_matching_cookies(self):
        from fta import cookies
        self._write("netflix", ".other.com\tTRUE\t/\tTRUE\t0\tx\ty\n")
        res = cookies.check("netflix")
        self.assertFalse(res["ok"])
        self.assertIn("none match", res["message"])

    def test_redirect_to_login_means_expired(self):
        from fta import cookies, net as fnet
        self._write("netflix", ".netflix.com\tTRUE\t/\tTRUE\t0\tNetflixId\tabc\n")
        with mock.patch.object(fnet, "request_bytes",
                               return_value=("https://www.netflix.com/login?next=/browse", 200, b"")):
            res = cookies.check("netflix")
        self.assertFalse(res["ok"])
        self.assertTrue(res["expired"])
        self.assertIn("expired", res["message"])

    def test_live_session_ok(self):
        from fta import cookies, net as fnet
        self._write("netflix", ".netflix.com\tTRUE\t/\tTRUE\t0\tNetflixId\tabc\n")
        with mock.patch.object(fnet, "request_bytes",
                               return_value=("https://www.netflix.com/browse", 200, b"")) as rb:
            res = cookies.check("netflix")
        self.assertTrue(res["ok"])
        self.assertFalse(res["expired"])
        self.assertEqual(res["sent"], 1)
        self.assertIn("NetflixId=abc", rb.call_args.kwargs["headers"]["Cookie"])

    def test_wrong_service_id(self):
        from fta import cookies
        self.assertFalse(cookies.check("nope-nope")["ok"])

    def test_batch_command_downloads_each_url(self):
        import contextlib
        import io as _io
        from fta import cli as fcli
        lst = Path(self.tmp.name) / "urls.txt"
        lst.write_text("# a comment\nhttps://x.test/one\n\nhttps://x.test/two\n", encoding="utf-8")
        plan = MediaPlan(title="T", streams=[StreamVariant("https://x.test/one", kind="mp4")])
        buf = _io.StringIO()
        with mock.patch.object(pipeline, "resolve", return_value=plan), \
                mock.patch.object(pipeline, "download",
                                  return_value={"ok": True, "files": ["/tmp/x.mp4"]}) as dl:
            with contextlib.redirect_stdout(buf):
                rc = fcli.main(["batch", str(lst), "--out", self.tmp.name])
        self.assertEqual(rc, 0)
        self.assertEqual(dl.call_count, 2)
        self.assertIn("batch done: 2 ok, 0 failed", buf.getvalue())

    def test_doctor_command_prints_report(self):
        import contextlib
        import io as _io
        from fta import cli as fcli
        import fta as _fta
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["doctor"])
        out = buf.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn("FTA " + _fta.VERSION, out)
        self.assertIn("tools:", out)
        self.assertIn("key layer:", out)


class SessionHintTests(TempHome):
    def test_signin_service_error_has_hint(self):
        with MockNet({}):
            with self.assertRaises(ResolveError) as cm:
                pipeline.resolve("https://www.tvnz.co.nz/tvseries/shortland-street", log=mock.Mock())
        msg = str(cm.exception)
        self.assertIn("needs your own account session", msg)
        self.assertIn("cookies from-browser tvnz", msg)


class DvrTests(TempHome):
    def test_parse_when_and_duration(self):
        from fta import dvr
        self.assertEqual(dvr.parse_duration("90m"), 5400)
        self.assertEqual(dvr.parse_duration("2h"), 7200)
        self.assertEqual(dvr.parse_duration("45"), 45)
        self.assertEqual(dvr.parse_duration("1d"), 86400)
        now = time.mktime(time.strptime("2026-12-23 10:00:00", "%Y-%m-%d %H:%M:%S"))
        self.assertEqual(dvr.parse_when("now", now=now), int(now))
        self.assertEqual(dvr.parse_when("in 30m", now=now), int(now) + 1800)
        same = time.mktime(time.strptime("2026-12-23 10:05:00", "%Y-%m-%d %H:%M:%S"))
        self.assertEqual(dvr.parse_when("10:05", now=now), int(same))
        tomorrow = time.mktime(time.strptime("2026-12-24 09:00:00", "%Y-%m-%d %H:%M:%S"))
        self.assertEqual(dvr.parse_when("09:00", now=now), int(tomorrow))
        full = time.mktime(time.strptime("2026-12-24 20:30:00", "%Y-%m-%d %H:%M:%S"))
        self.assertEqual(dvr.parse_when("2026-12-24 20:30", now=now), int(full))
        with self.assertRaises(ValueError):
            dvr.parse_when("not a time", now=now)

    def test_add_validation_and_cancel_remove(self):
        from fta import dvr
        now = time.time()
        with self.assertRaises(ValueError):
            dvr.add("https://gem.cbc.ca/live/x", at="in 5s", duration=0, now=now)
        with self.assertRaises(ValueError):
            dvr.add("https://gem.cbc.ca/live/x", at="in -5s", duration=5, now=now)
        job = dvr.add("https://gem.cbc.ca/live/cbc-news-network", at="in 60s",
                      duration="45m", pad_start=5, pad_end=10, recur="daily",
                      title="CBC News", now=now)
        self.assertEqual(job["duration"], 2700)
        self.assertEqual(job["record_start"], job["start_at"] - 5)
        self.assertEqual(job["service"], "cbcgem")
        self.assertTrue(dvr.cancel(job["id"]))
        self.assertEqual(dvr.load()[0]["status"], "canceled")
        self.assertTrue(dvr.remove(job["id"]))
        self.assertEqual(dvr.load(), [])

    def test_legacy_canceled_status_is_normalized(self):
        from fta import dvr
        now = time.time()
        job = dvr.add("https://gem.cbc.ca/live/cbc-news-network", at="in 60s",
                      duration=30, now=now)
        dvr.cancel(job["id"])
        p = dvr.store_path()
        raw = json.loads(p.read_text(encoding="utf-8"))
        raw[0]["status"] = "cancelled"
        p.write_text(json.dumps(raw), encoding="utf-8")
        self.assertEqual(dvr.load()[0]["status"], "canceled")

    def test_tick_queue_recurrence_and_missed(self):
        from fta import dvr
        now = time.time()
        job = dvr.add("https://gem.cbc.ca/live/cbc-news-network", at="in 5s",
                      duration=30, recur="daily", now=now)

        class FakeQueue:
            def __init__(self):
                self.added = []
            def add(self, url, duration=0, job_id=""):
                self.added.append((url, duration, job_id))
        q = FakeQueue()
        self.assertEqual(dvr.tick(now=now + 1, queue=q)["started"], [])
        res = dvr.tick(now=now + 5, queue=q)
        self.assertEqual(len(res["started"]), 1)
        self.assertEqual(q.added[0][0], job["url"])
        self.assertEqual(q.added[0][2], job["id"])
        self.assertGreaterEqual(q.added[0][1], 29)
        self.assertEqual([j for j in dvr.load() if j["id"] == job["id"]][0]["status"],
                         "running")
        dvr.mark_finished(job["id"], ok=True, now=now + 35)
        stored = dvr.load()[0]
        self.assertEqual(stored["status"], "scheduled")
        self.assertGreater(stored["start_at"], now + 35)
        self.assertEqual(stored["last_run"], int(now + 35))
        # a missed recurring window rolls forward instead of wedging
        res = dvr.tick(now=stored["start_at"] + 10000, queue=q)
        self.assertIn(job["id"], res["missed"])
        stored = dvr.load()[0]
        self.assertEqual(stored["status"], "scheduled")
        self.assertGreater(stored["start_at"], now + 10000)

    def test_tick_sync_downloader_and_oneoff_done(self):
        from fta import dvr
        now = time.time()
        job = dvr.add("https://gem.cbc.ca/live/cbc-news-network", at="now",
                      duration=5, now=now)
        seen = {}

        def dl(url, duration=0, job_id=""):
            seen.update({"url": url, "duration": duration, "job_id": job_id})
            return {"ok": True, "files": ["rec.mp4"]}
        res = dvr.tick(now=now + 1, download=dl)
        self.assertEqual(len(res["started"]), 1)
        self.assertTrue(res["started"][0]["ok"])
        self.assertEqual(seen["job_id"], job["id"])
        self.assertLessEqual(seen["duration"], 5)
        stored = dvr.load()[0]
        self.assertEqual(stored["status"], "done")
        self.assertEqual(len(stored["runs"]), 1)
        # missed one-off becomes missed and isn't retried
        now2 = time.time()
        job2 = dvr.add("https://gem.cbc.ca/live/other", at="now", duration=5, now=now2)
        res = dvr.tick(now=now2 + 100, download=dl)
        self.assertIn(job2["id"], res["missed"])
        self.assertEqual([j for j in dvr.load() if j["id"] == job2["id"]][0]["status"],
                         "missed")

    def test_channels_aggregates_live_resolvers(self):
        from fta import dvr
        from fta.resolvers import cbc_live, fast, pluto, au
        with mock.patch.object(cbc_live, "live_channels",
                               return_value=[{"slug": "cbc-news-network",
                                              "title": "CBC News Network",
                                              "id_media": "15718"}]), \
                mock.patch.object(fast, "live_channels",
                                  return_value=[{"id": "123", "title": "Xumo One"}]), \
                mock.patch.object(pluto, "_channels",
                                  return_value=[{"slug": "true-stories-au",
                                                 "name": "True Stories"}]), \
                mock.patch.object(au, "sbs_live_channels",
                                  return_value=[{"title": "SBS HD NSW", "slug": "sbs1",
                                                 "mpx_id": "172", "url":
                                                 "https://www.sbs.com.au/ondemand/live/sbs1"}]):
            rows = dvr.channels()
        self.assertEqual([r["service"] for r in rows],
                         ["cbcgem", "plutotv", "sbs-ondemand", "xumo"])
        self.assertEqual(rows[0]["url"], "https://gem.cbc.ca/live/cbc-news-network")
        self.assertEqual(rows[1]["url"], "https://pluto.tv/en/live-tv/true-stories-au")
        self.assertEqual(rows[2]["url"], "https://www.sbs.com.au/ondemand/live/sbs1")
        self.assertEqual(rows[3]["url"], "https://www.xumo.tv/live/123")
        with mock.patch.object(cbc_live, "live_channels", side_effect=OSError("down")):
            self.assertEqual(dvr.channels("cbcgem"), [])
        self.assertEqual(dvr.channels("sbs")[0]["service"], "sbs-ondemand")

    def test_queue_recording_options_and_cli(self):
        from fta import dvr, cli as fcli
        import contextlib
        import io as _io
        q = DownloadQueue(max_workers=1, outdir=self.tmp.name, log=mock.Mock())
        captured = {}

        def fake_resolve(url, log=None):
            return MediaPlan(title="Live", service="cbcgem", service_name="CBC Gem",
                             page_url=url, streams=[StreamVariant(url, kind="hls")])

        def fake_download(plan, outdir=None, progress=None, log=None, duration=None,
                          **kw):
            captured["duration"] = duration
            return {"ok": True, "files": []}
        with mock.patch.object(pipeline, "resolve", side_effect=fake_resolve), \
                mock.patch.object(pipeline, "download", side_effect=fake_download):
            it = q.add("https://gem.cbc.ca/live/cbc-news-network", duration=7, job_id="j1")
            t0 = time.time()
            while time.time() - t0 < 5 and it.status not in ("done", "error"):
                time.sleep(0.02)
        self.assertEqual(it.status, "done")
        self.assertEqual(captured["duration"], 7)
        self.assertEqual(it.job_id, "j1")
        q.stop()
        with mock.patch.object(dvr, "channels",
                               return_value=[{"service": "xumo", "service_name": "Xumo",
                                              "title": "One", "id": "1",
                                              "url": "https://www.xumo.tv/live/1"}]):
            buf = _io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = fcli.main(["dvr", "channels", "xumo"])
        self.assertEqual(rc, 0)
        self.assertIn("https://www.xumo.tv/live/1", buf.getvalue())
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["dvr", "add", "https://gem.cbc.ca/live/cbc-news-network",
                            "--at", "in 60s", "--duration", "2m", "--title", "News"])
        self.assertEqual(rc, 0)
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["dvr", "list"])
        self.assertEqual(rc, 0)
        self.assertIn("News", buf.getvalue())


class LibraryToolsTests(TempHome):
    def _sidecar(self, media: Path, doc: dict):
        Path(str(media) + ".fta.json").write_text(json.dumps(doc), encoding="utf-8")

    def test_library_target_parts(self):
        from fta import metadata
        parts, base = metadata.library_target_parts("The Rifleman S03E14 - The Guest", "plex")
        self.assertEqual(parts, ["The Rifleman", "Season 03"])
        self.assertEqual(base, "The Rifleman S03E14 - The Guest")
        parts, base = metadata.library_target_parts("Some Film (2020)", "plex")
        self.assertEqual(parts, ["Some Film (2020)"])
        self.assertEqual(base, "Some Film (2020)")
        self.assertEqual(metadata.library_target_parts("Plain Movie", "flat"), ([], ""))
        self.assertEqual(metadata.safe_component('A/B:C*?"<>|'), "A B C")

    def test_pipeline_plex_layout_and_subtitle_langs(self):
        from fta import config as cfg
        cfg.save_settings({"library_layout": "plex", "subtitle_langs": "en,fr"})
        page = ('<meta property="og:title" content="Folder Show S01E02 - Ep" />'
                '<meta property="og:video" content="https://cdn/ep.mp4" />')
        with MockNet({"example.com": page}):
            plan = pipeline.resolve("https://example.com/watch/ep", log=mock.Mock())
        seen = {}

        def fake_dl(url, outdir, **kw):
            seen["outdir"] = Path(outdir)
            seen["name"] = kw.get("name")
            seen["sub_langs"] = kw.get("sub_langs")
            p = Path(outdir) / "Folder Show S01E02 - Ep.mp4"
            p.write_bytes(b"video")
            return [str(p)]
        with mock.patch.object(engines, "ytdlp_download", side_effect=fake_dl), \
                mock.patch("fta.metadata.tvmaze_lookup", return_value={}):
            res = pipeline.download(plan, outdir=self.tmp.name, log=mock.Mock())
        target_dir = Path(self.tmp.name) / "Folder Show" / "Season 01"
        self.assertEqual(seen["outdir"], target_dir)
        self.assertEqual(seen["name"], "Folder Show S01E02 - Ep.%(ext)s")
        self.assertEqual(seen["sub_langs"], "en,fr")
        p = target_dir / "Folder Show S01E02 - Ep.mp4"
        self.assertTrue(p.is_file())
        self.assertEqual(Path(res["dir"]), target_dir)
        self.assertTrue(Path(str(p) + ".fta.json").is_file())

    def test_verify_scan_and_repair(self):
        from fta import library, config as cfg
        dl = cfg.downloads_dir()
        dl.mkdir(parents=True, exist_ok=True)
        gone = dl / "gone.mp4"
        bad = dl / "bad.mp4"
        bad.write_bytes(b"corrupt")
        good_hash = hashlib.sha256(b"good").hexdigest()
        self._sidecar(bad, {"files": [{"file": "bad.mp4", "sha256": good_hash}]})
        cfg.data_dir().mkdir(parents=True, exist_ok=True)
        rows = [
            {"url": "https://x/gone.mp4", "title": "Gone", "files": [str(gone)]},
            {"url": "https://x/bad.mp4", "title": "Bad", "files": [str(bad)]},
        ]
        (cfg.data_dir() / "history.jsonl").write_text(
            "\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        report = library.verify(root=str(dl))
        self.assertEqual((report["checked"], report["missing"], report["corrupt"]), (2, 1, 1))
        res = library.repair(root=str(dl), dry_run=True)
        self.assertEqual(res["planned"], 2)
        self.assertFalse(gone.exists())
        fresh = b"fresh-video"

        def fake(url, outdir):
            name = url.rsplit("/", 1)[-1]
            p = Path(outdir) / name
            p.write_bytes(fresh)
            Path(str(p) + ".fta.json").write_text(json.dumps(
                {"files": [{"file": name,
                            "sha256": hashlib.sha256(fresh).hexdigest()}]}),
                encoding="utf-8")
            return {"ok": True, "files": [str(p)]}
        res = library.repair(root=str(dl), downloader=fake)
        self.assertEqual((res["repaired"], res["failed"], res["skipped"]), (2, 0, 0))
        self.assertEqual(gone.read_bytes(), fresh)
        self.assertEqual(bad.read_bytes(), fresh)
        self.assertTrue((dl / "bad.mp4.corrupt").is_file())
        report = library.verify(root=str(dl))
        self.assertEqual((report["ok"], report["missing"], report["corrupt"]), (2, 0, 0))

    def test_organize_moves_media_sidecars_and_updates_history(self):
        from fta import library, config as cfg
        dl = cfg.downloads_dir()
        dl.mkdir(parents=True, exist_ok=True)
        old = dl / "Show S01E02 - Ep.mp4"
        old.write_bytes(b"video")
        self._sidecar(old, {"title": "Show S01E02 - Ep", "files": []})
        nfo = old.with_suffix(".nfo")
        nfo.write_text("<episodedetails/>", encoding="utf-8")
        info = old.with_suffix(".info.json")
        info.write_text("{}", encoding="utf-8")
        thumb = old.with_suffix(".jpg")
        thumb.write_bytes(b"jpg")
        cfg.data_dir().mkdir(parents=True, exist_ok=True)
        rec = {"title": "Show S01E02 - Ep", "files": [str(old)]}
        (cfg.data_dir() / "history.jsonl").write_text(json.dumps(rec) + "\n",
                                                       encoding="utf-8")
        res = library.organize(layout="plex", dry_run=True)
        self.assertEqual(res["moved"], 0)
        self.assertEqual(len(res["planned"]), 1)
        self.assertTrue(old.is_file())
        res = library.organize(layout="plex")
        self.assertEqual(res["moved"], 1)
        new = dl / "Show" / "Season 01" / "Show S01E02 - Ep.mp4"
        self.assertTrue(new.is_file())
        self.assertFalse(old.exists())
        self.assertTrue(Path(str(new) + ".fta.json").is_file())
        self.assertTrue(new.with_suffix(".nfo").is_file())
        self.assertTrue(new.with_suffix(".info.json").is_file())
        self.assertTrue(new.with_suffix(".jpg").is_file())
        self.assertFalse(info.exists())
        rows = library.load_history_raw()
        self.assertEqual(rows[0]["files"], [str(new)])

    def test_repair_skips_old_live_and_uses_saved_duration(self):
        from fta import library, config as cfg
        dl = cfg.downloads_dir()
        dl.mkdir(parents=True, exist_ok=True)
        cfg.data_dir().mkdir(parents=True, exist_ok=True)
        rows = [
            {"url": "https://www.xumo.tv/live/1", "title": "Old Live",
             "files": [str(dl / "old.mp4")]},
            {"url": "https://www.xumo.tv/live/2", "title": "New Live",
             "duration": 12, "files": [str(dl / "new.mp4")]},
        ]
        (cfg.data_dir() / "history.jsonl").write_text(
            "\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        with mock.patch.object(library, "_default_download",
                               return_value={"files": [str(dl / "new.mp4")]}) as dd:
            res = library.repair(root=str(dl))
        self.assertEqual(res["skipped"], 1)
        self.assertEqual(res["repaired"], 1)
        self.assertEqual(res["rows"][0]["action"], "skipped")
        self.assertIn("no saved duration", res["rows"][0]["error"])
        self.assertEqual(dd.call_args.kwargs.get("duration"), 12)

    def test_pipeline_history_records_live_duration(self):
        page = ('<meta property="og:title" content="Live Test" />'
                '<meta property="og:video" content="https://cdn/live.mp4" />')
        with MockNet({"example.com": page}):
            plan = pipeline.resolve("https://example.com/live", log=mock.Mock())

        def fake_dl(url, outdir, **kw):
            p = Path(outdir) / "Live Test.mp4"
            p.write_bytes(b"x")
            return [str(p)]
        with mock.patch.object(engines, "ytdlp_download", side_effect=fake_dl), \
                mock.patch("fta.metadata.tvmaze_lookup", return_value={}):
            pipeline.download(plan, outdir=self.tmp.name, log=mock.Mock(), duration=9)
        hist = pipeline.read_history()
        self.assertEqual(hist[-1].get("duration"), 9)

    def test_xumo_ep_asset_message(self):
        from fta.resolvers import fast
        pages = {
            fast.XUMO_LIST: json.dumps({"channel": {"item": [
                {"guid": {"value": "999"}, "title": "ABC News Live"}]}}),
            "onnow.json": json.dumps({"id": "EP123", "contentType": "EPISODIC"}),
            "assets/asset/EP123.json": json.dumps({"id": "EP123", "providers": []}),
        }
        with MockNet(pages):
            with self.assertRaises(ResolveError) as cm:
                fast.xumo("https://www.xumo.tv/live/999")
        self.assertIn("no live stream metadata", str(cm.exception))

    def test_duplicates_and_cli_verify(self):
        from fta import library, config as cfg
        import contextlib
        import io as _io
        from fta import cli as fcli
        dl = cfg.downloads_dir()
        dl.mkdir(parents=True, exist_ok=True)
        a = dl / "one.mp4"
        b = dl / "two.mp4"
        a.write_bytes(b"same")
        b.write_bytes(b"same")
        h = hashlib.sha256(b"same").hexdigest()
        self._sidecar(a, {"files": [{"file": "one.mp4", "sha256": h}]})
        self._sidecar(b, {"files": [{"file": "two.mp4", "sha256": h}]})
        groups = library.find_duplicates(root=str(dl))
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]["files"]), 2)
        res = library.remove_duplicates(root=str(dl), dry_run=True)
        self.assertEqual(len(res["planned"]), 1)
        self.assertTrue(a.is_file() and b.is_file())
        res = library.remove_duplicates(root=str(dl))
        self.assertEqual(len(res["removed"]), 1)
        self.assertEqual(sum(1 for x in (a, b) if x.is_file()), 1)
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["verify", "--library", str(dl)])
        self.assertEqual(rc, 0)
        self.assertIn("1 ok", buf.getvalue())

    def test_cli_repair_and_organize_parse(self):
        from fta import cli as fcli, library, config as cfg
        import contextlib
        import io as _io
        dl = cfg.downloads_dir()
        dl.mkdir(parents=True, exist_ok=True)
        with contextlib.redirect_stdout(_io.StringIO()):
            rc = fcli.main(["repair", "--root", str(dl), "--dry-run"])
        self.assertEqual(rc, 0)
        with contextlib.redirect_stdout(_io.StringIO()):
            rc = fcli.main(["organize", "--layout", "plex", "--root", str(dl), "--dry-run"])
        self.assertEqual(rc, 0)
        with contextlib.redirect_stdout(_io.StringIO()):
            rc = fcli.main(["dupes", "--root", str(dl)])
        self.assertEqual(rc, 0)
        self.assertIsNotNone(library)


class DiscoveryTests(TempHome):
    PAYLOAD = json.dumps([{"show": {
        "id": 4242, "name": "Hudson & Rex", "premiered": "2019-03-25",
        "network": {"name": "Netflix"}, "genres": ["Crime"],
        "summary": "<p>A detective and his dog.</p>",
        "url": "https://www.tvmaze.com/shows/4242/hudson-and-rex",
        "image": {"medium": "https://img/x.jpg"}}}])

    def test_search_shows_caches_and_normalizes(self):
        from fta import discovery
        with MockNet({"api.tvmaze.com/search/shows": self.PAYLOAD}):
            rows = discovery.search_shows("hudson and rex")
        self.assertEqual(rows[0]["name"], "Hudson & Rex")
        self.assertEqual(rows[0]["year"], 2019)
        self.assertEqual(rows[0]["network"], "Netflix")
        self.assertEqual(rows[0]["summary"], "A detective and his dog.")
        with mock.patch("fta.net.fetch_text", side_effect=OSError("no network")):
            rows2 = discovery.search_shows("hudson and rex")
        self.assertEqual(rows2, rows)

    def test_discover_services_local_and_links(self):
        from fta import discovery, config as cfg
        show = {"name": "Hudson & Rex", "year": 2019, "network": "Netflix",
                "summary": "s", "url": ""}
        cfg.data_dir().mkdir(parents=True, exist_ok=True)
        (cfg.data_dir() / "history.jsonl").write_text(
            json.dumps({"title": "Hudson & Rex S01E01", "url": "https://x/w",
                        "service": "netflix", "files": ["/tmp/x.mp4"]}) + "\n",
            encoding="utf-8")
        res = discovery.discover("Hudson & Rex", region="US",
                                 fetch_shows=lambda q: [show])
        self.assertEqual(res["shows"][0]["services"][0]["id"], "netflix")
        self.assertIn("netflix.com/search", res["shows"][0]["services"][0]["search_url"])
        ids = [l["id"] for l in res["search_links"]]
        self.assertNotIn("youtube", ids)
        self.assertIn("archive", ids)
        self.assertIn("7plus", [l["id"] for l in discovery.search_links("x", region="AU")])
        self.assertNotIn("youtube", [l["id"] for l in discovery.search_links("x", region="AU")])
        self.assertEqual(res["local"][0]["kind"], "library")
        self.assertEqual(res["local"][0]["title"], "Hudson & Rex S01E01")

    JW_PAYLOAD = json.dumps({"data": {"popularTitles": {"edges": [
        {"node": {
            "objectType": "SHOW", "objectId": 1,
            "content": {"title": "Gogglebox", "originalReleaseYear": 2013,
                        "shortDescription": "People watch TV.",
                        "fullPath": "/au/tv-show/gogglebox",
                        "posterUrl": "/poster/1/{profile}/gogglebox.{format}"},
            "offers": [
                {"monetizationType": "FLATRATE", "presentationType": "HD",
                 "retailPrice": None, "standardWebURL": "https://binge.com.au/x",
                 "package": {"clearName": "BINGE", "technicalName": "binge"}},
                {"monetizationType": "ADS", "presentationType": "SD",
                 "retailPrice": None,
                 "standardWebURL": "https://10.com.au/gogglebox/ep?x=1&amp;y=2",
                 "package": {"clearName": "10", "technicalName": "tenplay"}},
                {"monetizationType": "FREE", "presentationType": "SD",
                 "retailPrice": None,
                 "standardWebURL": "https://www.youtube.com/watch?v=x",
                 "package": {"clearName": "YouTube", "technicalName": "youtube"}},
            ]}},
        {"node": {
            "objectType": "SHOW", "objectId": 2,
            "content": {"title": "The Block", "originalReleaseYear": 2003,
                        "shortDescription": "Renovation show.",
                        "fullPath": "/au/tv-show/the-block",
                        "posterUrl": "/poster/2/{profile}/block.{format}"},
            "offers": [
                {"monetizationType": "ADS", "presentationType": "SD",
                 "retailPrice": None, "standardWebURL": "https://9now.com.au/the-block",
                 "package": {"clearName": "9Now", "technicalName": "ninenow"}}]}},
    ]}}})

    def test_search_availability_groups_providers_and_excludes_youtube(self):
        from fta import discovery
        with mock.patch("fta.net.fetch_bytes", return_value=self.JW_PAYLOAD.encode()) as fb:
            rows = discovery.search_availability("gogglebox", region="AU")
        self.assertEqual(len(rows), 2)
        self.assertEqual(fb.call_args.kwargs["headers"]["User-Agent"][:3], "FTA")
        first = rows[0]
        self.assertEqual(first["title"], "Gogglebox")
        self.assertEqual(first["year"], 2013)
        self.assertEqual(first["object_type"], "Show")
        self.assertEqual(first["justwatch_url"], "https://www.justwatch.com/au/tv-show/gogglebox")
        self.assertEqual(first["poster"],
                         "https://images.justwatch.com/poster/1/s332/gogglebox.jpg")
        names = [p["name"] for p in first["providers"]]
        self.assertNotIn("YouTube", names)
        self.assertEqual(names[0], "10")  # FTA free source sorts first
        ten = first["providers"][0]
        self.assertTrue(ten["queueable"])
        self.assertEqual(ten["id"], "10play")
        self.assertEqual(ten["url"], "https://10.com.au/gogglebox/ep?x=1&y=2")
        binge = next(p for p in first["providers"] if p["name"] == "BINGE")
        self.assertFalse(binge["queueable"])
        self.assertEqual(rows[1]["providers"][0]["id"], "9now")

    def test_discover_with_availability_and_cli_output(self):
        from fta import discovery, cli as fcli
        import contextlib
        import io as _io
        with mock.patch("fta.net.fetch_bytes", return_value=self.JW_PAYLOAD.encode()):
            res = discovery.discover(
                "gogglebox", region="AU",
                fetch_shows=lambda q: [{"name": "Gogglebox", "year": 2013,
                                        "network": "Network 10", "summary": "s",
                                        "services": [], "url": ""}],
                fetch_availability=discovery.search_availability)
        self.assertEqual(len(res["availability"]), 2)
        self.assertEqual(res["shows"][0]["providers"][0]["name"], "10")
        self.assertEqual(res["shows"][0]["justwatch_url"],
                         "https://www.justwatch.com/au/tv-show/gogglebox")
        with mock.patch("fta.net.fetch_bytes", return_value=self.JW_PAYLOAD.encode()):
            buf = _io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = fcli.main(["find", "gogglebox", "--region", "AU"])
        out = buf.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn("Available across services (AU)", out)
        self.assertIn("Gogglebox (2013) [Show]", out)
        self.assertIn("10", out)
        self.assertIn("BINGE", out)

    def test_cli_find_text_json_and_region_filter(self):
        from fta import discovery, cli as fcli
        import contextlib
        import io as _io
        with mock.patch.object(discovery, "search_shows", return_value=[
                {"name": "Hudson & Rex", "year": 2019, "network": "Netflix",
                 "summary": "Detective dog", "services": [], "url": ""}]), \
                mock.patch.object(discovery, "search_availability", return_value=[]):
            buf = _io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = fcli.main(["find", "Hudson", "--region", "US", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["query"], "Hudson")
        self.assertEqual(data["shows"][0]["services"][0]["id"], "netflix")
        self.assertTrue(any(l["id"] == "tubi" for l in data["search_links"]))
        # region filter hides services outside the region
        svcs = discovery.match_services({"network": "Netflix"}, region="NZ")
        self.assertNotIn("netflix", [s["id"] for s in svcs])
        with mock.patch.object(discovery, "search_shows", return_value=[
                {"name": "Hudson & Rex", "year": 2019, "network": "Netflix",
                 "summary": "Detective dog", "url": ""}]), \
                mock.patch.object(discovery, "search_availability", return_value=[]):
            buf = _io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = fcli.main(["find", "Hudson", "--region", "US"])
        self.assertEqual(rc, 0)
        self.assertIn("Hudson & Rex", buf.getvalue())
        self.assertIn("netflix", buf.getvalue())


class PolishTests(TempHome):
    def test_versioning_rule(self):
        from fta import versioning
        self.assertEqual(versioning.next_version("1.0.0"), "1.0.1")
        self.assertEqual(versioning.next_version("1.0.8"), "1.0.9")
        self.assertEqual(versioning.next_version("1.0.9"), "1.1.0")
        self.assertEqual(versioning.next_version("1.9.9"), "2.0.0")
        self.assertEqual(versioning.parse_version("v1.2.3"), (1, 2, 3))
        with self.assertRaises(ValueError):
            versioning.parse_version("nope")
        with self.assertRaises(ValueError):
            versioning.parse_version("1.0.10")
        with self.assertRaises(ValueError):
            versioning.next_version("1.0.10")

    def test_notify_sound_setting_and_winsound(self):
        from fta import notify, config as cfg
        cfg.save_settings({"notify_sound": False})
        self.assertFalse(notify.play_done_sound())
        cfg.save_settings({"notify_sound": True})
        fake = mock.Mock()
        fake.SND_ALIAS = 1
        fake.SND_ASYNC = 2
        with mock.patch.object(notify.os, "name", "nt"), \
                mock.patch.dict(sys.modules, {"winsound": fake}):
            self.assertTrue(notify.play_done_sound())
        fake.PlaySound.assert_called_once()
        self.assertTrue(fake.PlaySound.call_args.args[1] & fake.SND_ALIAS)

    def test_power_keep_awake_refcount(self):
        from fta import power
        with mock.patch.object(power, "_apply") as ap:
            while power.active_count():
                power.release()
            power.acquire()
            power.acquire()
            self.assertEqual(power.active_count(), 2)
            power.release()
            power.release()
            self.assertEqual(power.active_count(), 0)
        self.assertEqual([c.args[0] for c in ap.call_args_list], [True, False])

    def test_pipeline_keep_awake_wrapper(self):
        page = ('<meta property="og:title" content="Awake" />'
                '<meta property="og:video" content="https://cdn/a.mp4" />')
        with MockNet({"example.com": page}):
            plan = pipeline.resolve("https://example.com/a", log=mock.Mock())

        def fake_dl(url, outdir, **kw):
            p = Path(outdir) / "Awake.mp4"
            p.write_bytes(b"x")
            return [str(p)]
        with mock.patch.object(engines, "ytdlp_download", side_effect=fake_dl), \
                mock.patch("fta.metadata.tvmaze_lookup", return_value={}), \
                mock.patch("fta.power.acquire") as acq, \
                mock.patch("fta.power.release") as rel:
            pipeline.download(plan, outdir=self.tmp.name, log=mock.Mock())
        acq.assert_called_once()
        rel.assert_called_once()

    def test_backup_restore_excludes_cookies(self):
        import zipfile
        from fta import backup, config as cfg
        cfg.config_dir().mkdir(parents=True, exist_ok=True)
        (cfg.config_dir() / "settings.json").write_text(
            json.dumps({"download_dir": "D1"}), encoding="utf-8")
        (cfg.config_dir() / "subscriptions.json").write_text("[]", encoding="utf-8")
        ck = cfg.config_dir() / "cookies"
        ck.mkdir(parents=True, exist_ok=True)
        (ck / "netflix.txt").write_text("secret-cookie", encoding="utf-8")
        out = Path(self.tmp.name) / "backup.zip"
        backup.create_backup(out)
        self.assertTrue(out.is_file())
        with zipfile.ZipFile(out) as z:
            names = z.namelist()
        self.assertIn("config/settings.json", names)
        self.assertFalse(any("cookies" in n or "cdm" in n for n in names))
        (cfg.config_dir() / "settings.json").write_text(
            json.dumps({"download_dir": "D2"}), encoding="utf-8")
        r = backup.restore_backup(out, dry_run=True)
        self.assertTrue(r["dry_run"])
        self.assertEqual(json.loads((cfg.config_dir() / "settings.json")
                                    .read_text(encoding="utf-8"))["download_dir"], "D2")
        r = backup.restore_backup(out)
        self.assertIn(str(cfg.config_dir() / "settings.json"), r["restored"])
        self.assertEqual(json.loads((cfg.config_dir() / "settings.json")
                                    .read_text(encoding="utf-8"))["download_dir"], "D1")
        self.assertTrue((cfg.config_dir() / "settings.json.pre-restore").is_file())
        self.assertEqual((ck / "netflix.txt").read_text(encoding="utf-8"),
                         "secret-cookie")

    def test_log_redaction_export(self):
        from fta import diagnostics, config as cfg
        cfg.logs_dir().mkdir(parents=True, exist_ok=True)
        raw = ("2026 INFO download https://x/v.mp4?token=abc123&hdnts=secret\n"
               "Cookie: NetflixId=supersecret\n"
               "Authorization: Bearer abc.def.ghi\n"
               "proxy http://user:pass@192.0.2.10:8080\n"
               "file C:\\Users\\Example\\Downloads\\x.mp4\n")
        (cfg.logs_dir() / "fta.log").write_text(raw, encoding="utf-8")
        out = Path(self.tmp.name) / "clean.log"
        res = diagnostics.export_logs(out)
        self.assertTrue(out.is_file())
        clean = out.read_text(encoding="utf-8")
        for secret in ("abc123", "secret", "supersecret", "abc.def.ghi",
                       "user:pass", "Example"):
            self.assertNotIn(secret, clean)
        self.assertIn("token=***", clean)
        self.assertIn("Cookie: ***", clean)
        self.assertIn("C:\\Users\\***\\Downloads", clean)
        self.assertEqual(res["lines"], 5)

    def test_updater_check(self):
        from fta import updater
        payload = json.dumps({
            "tag_name": "v1.0.1", "name": "FTA 1.0.1",
            "html_url": "https://github.com/cookedagain/FTA-Media-Downloader/releases/tag/v1.0.1",
            "body": "notes",
            "assets": [{"name": "FTA-v1.0.1.zip",
                        "browser_download_url": "https://x/FTA-v1.0.1.zip",
                        "size": 123}]})
        with MockNet({"api.github.com/repos/cookedagain/FTA-Media-Downloader/releases/latest": payload}):
            res = updater.check(current="1.0.0")
        self.assertTrue(res["ok"])
        self.assertEqual(res["latest"], "1.0.1")
        self.assertTrue(res["update_available"])
        self.assertEqual(res["assets"][0]["name"], "FTA-v1.0.1.zip")
        with mock.patch("fta.net.fetch_text", side_effect=OSError("offline")):
            res = updater.check(current="1.0.0")
        self.assertFalse(res["ok"])
        self.assertIn("offline", res["error"])
        self.assertTrue(updater.is_newer("1.0.10", "1.0.9"))
        self.assertFalse(updater.is_newer("1.0.0", "1.0.0"))

    def test_release_manifest_matches_tree_and_version(self):
        import fta as _fta
        root = Path(__file__).resolve().parent.parent
        self.assertEqual(_fta.VERSION, "1.1.6")
        lines = [l.strip() for l in (root / "fta" / "MANIFEST.txt")
                 .read_text(encoding="utf-8").splitlines()
                 if l.strip() and not l.strip().startswith("#")]
        actual = sorted(str(p.relative_to(root / "fta")).replace("\\", "/")
                        for p in (root / "fta").rglob("*")
                        if p.is_file() and "__pycache__" not in p.parts
                        and p.name != "MANIFEST.txt")
        self.assertEqual(sorted(lines), actual)
        bat = (root / "FTA.bat").read_bytes()
        self.assertFalse(bat.startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"rem FTA-bat-version: 1.1.6", bat)
        self.assertNotIn(b"\n", bat.replace(b"\r\n", b""))

    def test_only_two_simple_bats_in_root(self):
        root = Path(__file__).resolve().parent.parent
        bats = sorted(p.name for p in root.glob("*.bat"))
        self.assertEqual(bats, ["FTA.bat", "build-fta-exe.bat"])
        for name in bats:
            raw = (root / name).read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), name)
            self.assertTrue(raw.startswith(b"@echo off"), name)
            self.assertNotIn(b"\n", raw.replace(b"\r\n", b""), name)
            text = raw.decode("ascii").lower()
            self.assertNotIn("powershell", text, name)
            self.assertNotIn("vbs", text, name)
        self.assertIn("tools\\build_exe.py", (root / "build-fta-exe.bat").read_text(encoding="ascii"))
        self.assertTrue((root / "tools" / "build_exe.py").is_file())

    def test_release_zip_is_lean_runtime_only(self):
        import importlib.util
        root = Path(__file__).resolve().parent.parent
        spec = importlib.util.spec_from_file_location(
            "fta_make_release", root / "tools" / "make_release.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        files = mod.release_files()
        for need in ("FTA.bat", "fta_app.py", "requirements.txt",
                     "fta/__init__.py", "fta/cli.py", "fta/data/services.json",
                     "fta/gui/simple.py", "fta/gui/dnd.py"):
            self.assertIn(need, files)
        self.assertFalse(any(f.endswith(".vbs") for f in files))
        for banned in ("README.md", "SECURITY.md", "CHANGELOG.md", ".gitignore",
                       "fta/MANIFEST.txt"):
            self.assertNotIn(banned, files)
        for prefix in ("tests/", "docs/", "tools/"):
            self.assertFalse(any(f.startswith(prefix) for f in files), prefix)

    def test_cli_backup_restore_log_update_check(self):
        from fta import cli as fcli, config as cfg
        import contextlib
        import io as _io
        cfg.config_dir().mkdir(parents=True, exist_ok=True)
        (cfg.config_dir() / "settings.json").write_text("{}", encoding="utf-8")
        bp = Path(self.tmp.name) / "bk.zip"
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["backup", "--out", str(bp)])
        self.assertEqual(rc, 0)
        self.assertIn("backup saved", buf.getvalue())
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["restore", str(bp), "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertIn("would restore", buf.getvalue())
        lp = Path(self.tmp.name) / "log.txt"
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["log", "export", str(lp)])
        self.assertEqual(rc, 0)
        self.assertTrue(lp.is_file())
        with mock.patch("fta.updater.check", return_value={
                "ok": True, "current": "1.0.0", "latest": "1.0.0",
                "update_available": False}):
            buf = _io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = fcli.main(["update", "--check"])
        self.assertEqual(rc, 0)
        self.assertIn("up to date", buf.getvalue())


class RelayToolTests(TempHome):
    def test_benchmark_relay_success_and_failure(self):
        from fta import relay
        with mock.patch.object(relay, "check_relay",
                               return_value={"ip": "192.0.2.10", "country": "UK",
                                             "region": "", "city": ""}):
            res = relay.benchmark_relay("http://u:p@192.0.2.10:8899")
        self.assertTrue(res["ok"])
        self.assertEqual(res["country"], "UK")
        self.assertGreaterEqual(res["latency"], 0)
        with mock.patch.object(relay, "check_relay", side_effect=OSError("down")):
            res = relay.benchmark_relay("http://u:p@192.0.2.10:8899")
        self.assertFalse(res["ok"])
        self.assertIn("down", res["error"])

    def test_benchmark_relays_and_pick_fastest_user(self):
        from fta import relay
        relay.add_relay("uk1", "UK", "http://u:p@198.51.100.10:8080")
        relay.add_relay("uk2", "UK", "http://u:p@198.51.100.20:8080")

        def fake(url, timeout=15):
            if "198.51.100.10" in url:
                return {"ok": True, "latency": 1.5, "country": "UK", "ip": "198.51.100.10"}
            return {"ok": True, "latency": 0.4, "country": "UK", "ip": "198.51.100.20"}
        with mock.patch.object(relay, "benchmark_relay", side_effect=fake):
            res = relay.benchmark_relays(region="UK")
            self.assertEqual([r["id"] for r in res], ["uk2", "uk1"])
            rows = relay.load_relays()
            self.assertTrue(all(r.get("healthy") for r in rows))
            self.assertEqual({r["id"]: r["latency"] for r in rows},
                             {"uk1": 1.5, "uk2": 0.4})
            best = relay.pick_fastest("UK")
        self.assertEqual(best["kind"], "user")
        self.assertEqual(best["id"], "uk2")
        self.assertEqual(best["latency"], 0.4)

    def test_pick_fastest_free_fallback(self):
        from fta import relay, freeproxy
        freeproxy.save_cache({"GB": {"checked": time.time(), "proxies": [
            {"url": "http://a:1", "latency": 2.5},
            {"url": "http://b:2", "latency": 0.8}]}})
        best = relay.pick_fastest("UK")
        self.assertEqual(best["kind"], "free")
        self.assertEqual(best["url"], "http://b:2")
        self.assertEqual(best["latency"], 0.8)

    def test_cli_relay_speed_and_best(self):
        from fta import relay, cli as fcli
        import contextlib
        import io as _io
        relay.add_relay("uk1", "UK", "http://u:p@198.51.100.10:8080")
        with mock.patch.object(relay, "benchmark_relay", return_value={
                "ok": True, "latency": 0.5, "country": "UK", "ip": "198.51.100.10"}):
            buf = _io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = fcli.main(["relay", "speed", "UK"])
        self.assertEqual(rc, 0)
        self.assertIn("uk1", buf.getvalue())
        self.assertIn("0.50s", buf.getvalue())
        with mock.patch.object(relay, "pick_fastest", return_value={
                "kind": "user", "id": "uk1", "region": "UK",
                "url": "http://u:p@198.51.100.10:8080", "latency": 0.5, "country": "UK"}):
            buf = _io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = fcli.main(["relay", "best", "UK", "--service", "bbc-iplayer"])
        self.assertEqual(rc, 0)
        self.assertEqual(relay.load_routes().get("bbc-iplayer"), "uk1")
        self.assertIn("route bbc-iplayer -> uk1", buf.getvalue())


class SubscriptionTests(TempHome):
    RSS = ('<?xml version="1.0"?><rss version="2.0"><channel><title>My Podcast</title>'
           '<item><title>Episode Two</title>'
           '<enclosure url="https://cdn/ep2.mp3" type="audio/mpeg"/></item>'
           '<item><title>Episode One</title>'
           '<enclosure url="https://cdn/ep1.mp3" type="audio/mpeg"/></item>'
           '</channel></rss>')
    ATOM = ('<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">'
            '<title>My Channel</title>'
            '<entry><title>Video Two</title>'
            '<link rel="alternate" href="https://www.youtube.com/watch?v=bbb"/></entry>'
            '<entry><title>Video One</title>'
            '<link rel="alternate" href="https://www.youtube.com/watch?v=aaa"/></entry>'
            '</feed>')

    def test_parse_feed_enclosures_and_atom_links(self):
        from fta import subscriptions
        info = subscriptions.parse_subscription_feed(self.RSS)
        self.assertEqual(info["title"], "My Podcast")
        self.assertEqual(info["items"][0]["url"], "https://cdn/ep2.mp3")
        self.assertEqual(info["items"][1]["title"], "Episode One")
        info = subscriptions.parse_subscription_feed(self.ATOM)
        self.assertEqual(info["title"], "My Channel")
        self.assertEqual([e["url"] for e in info["items"]],
                         ["https://www.youtube.com/watch?v=bbb",
                          "https://www.youtube.com/watch?v=aaa"])

    def test_fetch_entries_feed_and_playlist_fallback(self):
        from fta import subscriptions
        with MockNet({"feed.test/rss": self.RSS}):
            info = subscriptions.fetch_entries("https://feed.test/rss")
        self.assertEqual(len(info["items"]), 2)
        pl = {"title": "My List", "entries": [
            {"title": "One", "url": "https://www.youtube.com/watch?v=one"},
            {"title": "Two", "url": "https://www.youtube.com/watch?v=two"}]}
        with mock.patch("fta.net.fetch_text", side_effect=OSError("no page")), \
                mock.patch.object(engines, "ytdlp_path", return_value="yt-dlp"), \
                mock.patch.object(engines, "ytdlp_playlist_entries", return_value=pl):
            info = subscriptions.fetch_entries("https://www.youtube.com/playlist?list=PL1")
        self.assertEqual(info["title"], "My List")
        self.assertEqual(len(info["items"]), 2)

    def test_add_marks_seen_and_check_downloads_newest(self):
        from fta import subscriptions

        def feed(url, log=None):
            return {"title": "My Podcast", "items": [
                {"title": "Episode Two", "url": "https://cdn/ep2.mp3"},
                {"title": "Episode One", "url": "https://cdn/ep1.mp3"}]}
        item = subscriptions.add("https://feed.test/rss", limit=1, fetch=feed)
        self.assertEqual(len(item["seen"]), 2)
        self.assertEqual(item["title"], "My Podcast")
        downloaded = []

        def feed2(url, log=None):
            return {"title": "My Podcast", "items": [
                {"title": "Episode Three", "url": "https://cdn/ep3.mp3"},
                {"title": "Episode Two", "url": "https://cdn/ep2.mp3"},
                {"title": "Episode One", "url": "https://cdn/ep1.mp3"}]}

        def dl(url, audio_only=False):
            downloaded.append(url)
            p = Path(self.tmp.name) / "ep3.mp3"
            p.write_bytes(b"audio")
            return {"ok": True, "files": [str(p)]}
        res = subscriptions.check(item["id"], download=dl, fetch=feed2)
        self.assertTrue(res["ok"])
        self.assertEqual(res["new"], 1)
        self.assertEqual(res["urls"], ["https://cdn/ep3.mp3"])
        self.assertEqual(downloaded, ["https://cdn/ep3.mp3"])
        self.assertEqual(len(res["files"]), 1)
        res = subscriptions.check(item["id"], download=dl, fetch=feed2)
        self.assertEqual(res["new"], 0)
        self.assertEqual(len(downloaded), 1)

    def test_limit_and_keep_latest_prune_old_files(self):
        from fta import subscriptions
        item = subscriptions.add("https://feed.test/rss", fetch=False, limit=1,
                                 keep_latest=1)
        self.assertEqual(item["seen"], [])
        feeds = [
            [{"title": "E3", "url": "https://cdn/e3.mp3"},
             {"title": "E2", "url": "https://cdn/e2.mp3"},
             {"title": "E1", "url": "https://cdn/e1.mp3"}],
            [{"title": "E4", "url": "https://cdn/e4.mp3"},
             {"title": "E3", "url": "https://cdn/e3.mp3"},
             {"title": "E2", "url": "https://cdn/e2.mp3"},
             {"title": "E1", "url": "https://cdn/e1.mp3"}],
        ]
        made = {}

        def dl(url, audio_only=False):
            name = url.rsplit("/", 1)[-1]
            p = Path(self.tmp.name) / name
            p.write_bytes(b"audio")
            side = Path(str(p) + ".fta.json")
            side.write_text("{}", encoding="utf-8")
            made[name] = (p, side)
            return {"ok": True, "files": [str(p)]}

        res = subscriptions.check(
            item["id"], download=dl,
            fetch=lambda url, log=None: {"title": "F", "items": feeds[0]})
        self.assertEqual(res["urls"], ["https://cdn/e3.mp3"])
        self.assertTrue(made["e3.mp3"][0].is_file())
        res = subscriptions.check(
            item["id"], download=dl,
            fetch=lambda url, log=None: {"title": "F", "items": feeds[1]})
        self.assertEqual(res["urls"], ["https://cdn/e4.mp3"])
        self.assertEqual(res["pruned"], 1)
        self.assertFalse(made["e3.mp3"][0].exists())
        self.assertFalse(made["e3.mp3"][1].exists())
        self.assertTrue(made["e4.mp3"][0].is_file())
        stored = subscriptions.load()[0]
        self.assertEqual(len(stored["downloads"]), 1)

    def test_check_queues_new_entries(self):
        from fta import subscriptions
        item = subscriptions.add("https://feed.test/rss", fetch=False, limit=1)

        class FakeQueue:
            def __init__(self):
                self.urls = []
            def add_many(self, urls):
                self.urls.extend(urls)
        q = FakeQueue()
        res = subscriptions.check(
            item["id"], queue=q,
            fetch=lambda url, log=None: {"title": "F", "items": [
                {"title": "A", "url": "https://cdn/a.mp3"},
                {"title": "B", "url": "https://cdn/b.mp3"}]})
        self.assertEqual(res["new"], 1)
        self.assertEqual(q.urls, ["https://cdn/a.mp3"])

    def test_opml_import(self):
        from fta import subscriptions
        opml = ('<opml version="2.0"><body>'
                '<outline text="Pod One" title="Pod One" type="rss" '
                'xmlUrl="https://example.com/one.rss"/>'
                '<outline text="Pod Two" type="rss" xmlUrl="https://example.com/two.rss"/>'
                '</body></opml>')
        rows = subscriptions.parse_opml(opml)
        self.assertEqual([r["url"] for r in rows],
                         ["https://example.com/one.rss", "https://example.com/two.rss"])
        self.assertEqual(rows[0]["title"], "Pod One")
        res = subscriptions.import_opml(opml, limit=2)
        self.assertEqual(len(res["added"]), 2)
        self.assertEqual(res["skipped"], 0)
        res = subscriptions.import_opml(opml)
        self.assertEqual(len(res["added"]), 0)
        self.assertEqual(res["skipped"], 2)

    def test_cli_sub_import_and_list(self):
        import contextlib
        import io as _io
        from fta import cli as fcli
        opml = ('<opml><body><outline text="Pod" type="rss" '
                'xmlUrl="https://example.com/feed.rss"/></body></opml>')
        p = Path(self.tmp.name) / "feeds.opml"
        p.write_text(opml, encoding="utf-8")
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["sub", "import", str(p)])
        self.assertEqual(rc, 0)
        self.assertIn("imported 1 subscription", buf.getvalue())
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["sub", "list"])
        self.assertEqual(rc, 0)
        self.assertIn("https://example.com/feed.rss", buf.getvalue())

    def test_cli_sub_check_downloads(self):
        import contextlib
        import io as _io
        from fta import cli as fcli, subscriptions
        item = subscriptions.add("https://feed.test/rss", fetch=False, limit=1)
        out_file = Path(self.tmp.name) / "ep.mp3"
        out_file.write_bytes(b"x")
        plan = MediaPlan(title="Ep", streams=[StreamVariant("https://cdn/ep.mp3", kind="mp4")])
        buf = _io.StringIO()
        with mock.patch.object(subscriptions, "fetch_entries",
                               return_value={"title": "Pod", "items": [
                                   {"title": "Ep", "url": "https://cdn/ep.mp3"}]}), \
                mock.patch.object(pipeline, "resolve", return_value=plan), \
                mock.patch.object(pipeline, "download",
                                  return_value={"ok": True, "files": [str(out_file)]}) as dl:
            with contextlib.redirect_stdout(buf):
                rc = fcli.main(["sub", "check", item["id"]])
        self.assertEqual(rc, 0)
        self.assertEqual(dl.call_count, 1)
        self.assertIn("1 new item", buf.getvalue())


class ArchiveModeTests(TempHome):
    def test_archive_mode_writes_snapshot_and_metadata_hash(self):
        page = ('<meta property="og:title" content="Old Tape" />'
                '<meta property="og:video" content="https://cdn/tape.mp4" />')
        with MockNet({"example.com": page}):
            plan = pipeline.resolve("https://example.com/watch/tape", log=mock.Mock())

        def fake_dl(url, outdir, **kw):
            p = Path(outdir) / "Old Tape.mp4"
            p.write_bytes(b"fake-video-bytes")
            return [str(p)]
        snap = b"<html>original page snapshot</html>"
        with mock.patch.object(engines, "ytdlp_download", side_effect=fake_dl), \
                mock.patch("fta.net.request_bytes",
                           return_value=("https://example.com/watch/tape", 200, snap)):
            res = pipeline.download(plan, outdir=self.tmp.name, log=mock.Mock(),
                                    archive_mode=True)
        self.assertTrue(res["ok"])
        cap = res["capture"]
        self.assertTrue(cap["ok"])
        self.assertEqual(cap["status"], 200)
        self.assertEqual(cap["snapshot_bytes"], len(snap))
        snap_file = Path(res["files"][0] + ".source.html")
        self.assertTrue(snap_file.is_file())
        self.assertEqual(snap_file.read_bytes(), snap)
        side = Path(res["sidecars"][0])
        doc = json.loads(side.read_text(encoding="utf-8"))
        self.assertEqual(doc["capture"]["snapshot"], snap_file.name)
        self.assertEqual(doc["capture"]["snapshot_sha256"], cap["snapshot_sha256"])
        self.assertEqual(len(doc["metadata_sha256"]), 64)
        from fta import archiver
        self.assertEqual(doc["metadata_sha256"], archiver.metadata_sha256(doc))

    def test_archive_search_parses_docs(self):
        from fta import archiver
        payload = json.dumps({"response": {"docs": [
            {"identifier": "lost1974", "title": "Lost Broadcast 1974",
             "mediatype": "movies", "year": "1974", "creator": "Fan"}]}})
        with MockNet({"advancedsearch.php": payload}):
            docs = archiver.archive_search("lost broadcast", mediatype="movies")
        self.assertEqual(len(docs), 1)
        self.assertEqual(docs[0]["identifier"], "lost1974")
        self.assertEqual(docs[0]["url"], "https://archive.org/details/lost1974")
        self.assertIn("mediatype%3Amovies", archiver.search_url("lost", mediatype="movies"))

    def test_archive_search_url_resolves_to_episodes(self):
        from fta.resolvers import archive
        payload = json.dumps({"response": {"docs": [
            {"identifier": "a1", "title": "One"},
            {"identifier": "a2", "title": "Two"}]}})
        with MockNet({"advancedsearch.php": payload}):
            plan = archive.archive("https://archive.org/search?query=lost+media")
        self.assertEqual(plan.title, "Internet Archive search: lost media")
        self.assertTrue(plan.extra["expand"])
        self.assertEqual([e["url"] for e in plan.extra["episodes"]],
                         ["https://archive.org/details/a1",
                          "https://archive.org/details/a2"])

    def test_archive_collection_expands(self):
        from fta.resolvers import archive
        meta = json.dumps({"metadata": {"title": "Lost Collection",
                                        "mediatype": "collection"}, "files": []})
        payload = json.dumps({"response": {"docs": [
            {"identifier": "c1", "title": "Tape One"}]}})
        with MockNet({"archive.org/metadata/lostcol": meta,
                      "advancedsearch.php": payload}):
            plan = archive.archive("https://archive.org/details/lostcol")
        self.assertEqual(plan.title, "Lost Collection")
        self.assertTrue(plan.extra["expand"])
        self.assertEqual(plan.extra["episodes"][0]["url"],
                         "https://archive.org/details/c1")

    def test_wayback_direct_media_and_page(self):
        from fta.resolvers import archive
        wm = "https://web.archive.org/web/20240101000000id_/https://cdn.example/v.mp4"
        plan = archive.archive(wm)
        self.assertEqual(plan.streams[0].url, wm)
        self.assertEqual(plan.streams[0].kind, "mp4")
        self.assertIn("Wayback", plan.notes)
        page = ('<meta property="og:title" content="Archived Page" />'
                '<meta property="og:video" content="https://cdn.example/v.mp4" />')
        wpage = "https://web.archive.org/web/20240101000000id_/https://example.com/page"
        with MockNet({"web.archive.org": page}):
            plan = archive.archive(wpage)
        self.assertEqual(plan.title, "Archived Page")
        self.assertEqual(plan.streams[0].url, "https://cdn.example/v.mp4")
        self.assertTrue(plan.extra.get("wayback"))

    def test_wayback_lookup_and_cli(self):
        from fta import archiver
        payload = json.dumps({"archived_snapshots": {"closest": {
            "available": True, "url": "http://web.archive.org/web/20240101000000/https://x.test/a",
            "timestamp": "20240101000000", "status": "200"}}})
        with MockNet({"wayback/available": payload}):
            info = archiver.wayback_lookup("https://x.test/a")
        self.assertTrue(info["url"].startswith("https://web.archive.org/"))
        import contextlib
        import io as _io
        from fta import cli as fcli
        buf = _io.StringIO()
        with MockNet({"wayback/available": payload}):
            with contextlib.redirect_stdout(buf):
                rc = fcli.main(["archive", "wayback", "https://x.test/a"])
        self.assertEqual(rc, 0)
        self.assertIn("web.archive.org", buf.getvalue())

    def test_cli_get_archive_flag(self):
        import contextlib
        import io as _io
        from fta import cli as fcli
        plan = MediaPlan(title="T", page_url="https://x.test/a",
                         streams=[StreamVariant("https://cdn/x.mp4", kind="mp4")])
        buf = _io.StringIO()
        with mock.patch.object(pipeline, "resolve", return_value=plan), \
                mock.patch.object(pipeline, "download",
                                  return_value={"ok": True, "files": ["/tmp/x.mp4"]}) as dl:
            with contextlib.redirect_stdout(buf):
                rc = fcli.main(["get", "https://x.test/a", "--archive"])
        self.assertEqual(rc, 0)
        self.assertTrue(dl.call_args.kwargs["archive_mode"])


class ArchiveTests(TempHome):
    META = {
        "metadata": {"title": "Lost Broadcast 1974", "creator": "Archive Fan", "date": "1974"},
        "files": [
            {"name": "show.mp4", "format": "MPEG4", "size": "900000"},
            {"name": "show.webm", "format": "WebM", "size": "400000"},
            {"name": "show_thumb.jpg", "format": "JPEG Thumb", "size": "5000"},
            {"name": "audio.mp3", "format": "VBR MP3", "size": "200000"},
            {"name": "notes.txt", "format": "Text", "size": "100"},
        ],
    }

    def test_archive_item_resolves_native(self):
        from fta.resolvers import archive
        with MockNet({"archive.org/metadata/lost1974": json.dumps(self.META)}):
            plan = archive.archive("https://archive.org/details/lost1974")
        self.assertEqual(plan.title, "Lost Broadcast 1974")
        self.assertEqual(plan.service, "archive")
        self.assertEqual(plan.streams[0].kind, "mp4")
        self.assertIn("/download/lost1974/show.mp4", plan.streams[0].url)
        self.assertEqual(plan.streams[1].kind, "webm")
        self.assertFalse(any("thumb" in s.url for s in plan.streams))
        self.assertFalse(any("notes.txt" in s.url for s in plan.streams))
        self.assertIn("Archive Fan", plan.notes)

    def test_archive_item_without_media_refuses(self):
        meta = {"metadata": {"title": "Docs only"},
                "files": [{"name": "a.pdf", "format": "Text PDF", "size": "10"}]}
        from fta.resolvers import archive
        with MockNet({"archive.org/metadata/noonly": json.dumps(meta)}):
            with self.assertRaises(ResolveError):
                archive.archive("https://archive.org/details/noonly")

    def test_archive_url_variants_delegate(self):
        from fta.resolvers import archive
        self.assertIsNone(archive.archive("https://archive.org/advancedsearch.php"))


class ArchiveSidecarTests(TempHome):
    def test_sidecar_written_with_hashes(self):
        page = ('<meta property="og:title" content="Old Tape" />'
                '<meta property="og:video" content="https://cdn/tape.mp4" />')
        with MockNet({"example.com": page}):
            plan = pipeline.resolve("https://example.com/watch/tape", log=mock.Mock())
        def fake_dl(url, outdir, **kw):
            p = Path(outdir) / "Old Tape.mp4"
            p.write_bytes(b"fake-video-bytes")
            return [str(p)]
        with mock.patch.object(engines, "ytdlp_download", side_effect=fake_dl):
            res = pipeline.download(plan, outdir=self.tmp.name, log=mock.Mock())
        self.assertEqual(len(res["sidecars"]), 1)
        side = Path(res["sidecars"][0])
        self.assertTrue(side.is_file())
        doc = json.loads(side.read_text(encoding="utf-8"))
        self.assertEqual(doc["tool"], "FTA")
        self.assertEqual(doc["title"], "Old Tape")
        self.assertEqual(doc["page_url"], "https://example.com/watch/tape")
        self.assertEqual(doc["files"][0]["size"], len(b"fake-video-bytes"))
        self.assertEqual(len(doc["files"][0]["sha256"]), 64)

    def test_post_hook_runs_with_substituted_file(self):
        page = ('<meta property="og:title" content="Hook Test" />'
                '<meta property="og:video" content="https://cdn/hook.mp4" />')
        with MockNet({"example.com": page}):
            plan = pipeline.resolve("https://example.com/watch/hook", log=mock.Mock())

        def fake_dl(url, outdir, **kw):
            p = Path(outdir) / "Hook Test.mp4"
            p.write_bytes(b"x")
            return [str(p)]
        with mock.patch.object(engines, "ytdlp_download", side_effect=fake_dl), \
                mock.patch("subprocess.call", return_value=0) as sc:
            res = pipeline.download(plan, outdir=self.tmp.name, log=mock.Mock(),
                                    post_hook="mytool {file} {title} {service}")
        self.assertEqual(len(res["hooks"]), 1)
        cmd = res["hooks"][0]["cmd"]
        self.assertIn("mytool", cmd)
        self.assertIn("Hook Test.mp4", cmd)
        self.assertIn("Hook Test", cmd)
        sc.assert_called_once()
        self.assertTrue(sc.call_args.kwargs.get("shell"))

    def test_ytdlp_archive_flags(self):
        from fta import engines as eng

        class FakeProc:
            returncode = 0
            def __init__(self, cmd):
                self.cmd = cmd
                self.stdout = iter([])
            def wait(self, timeout=None):
                return 0
            def kill(self):
                pass

        captured = {}

        def fake_run(cmd, **kw):
            captured["cmd"] = cmd
            return FakeProc(cmd)

        with mock.patch.object(eng, "ytdlp_path", return_value="yt-dlp"), \
                mock.patch.object(eng, "find_tool", return_value=None), \
                mock.patch.object(eng, "_run", side_effect=fake_run):
            eng.ytdlp_download("https://x/y", Path(self.tmp.name), archive_metadata=True)
        self.assertIn("--write-info-json", captured["cmd"])
        self.assertIn("--write-thumbnail", captured["cmd"])


class PlutoTests(TempHome):
    CHANNELS = ('[{"slug":"true-stories-au","name":"True Stories",'
                '"stitched":{"urls":[{"type":"hls","url":"https://cdn.example/chan/master.m3u8"}]}},' 
                '{"slug":"nope","name":"Other","stitched":{"urls":[]}}]')

    def test_live_channel_resolves(self):
        from fta.resolvers import pluto
        with MockNet({"api.pluto.tv": self.CHANNELS}):
            plan = pluto.pluto("https://pluto.tv/en/live-tv/true-stories-au")
        self.assertEqual(plan.title, "True Stories (live)")
        self.assertEqual(plan.streams[0].kind, "hls")
        self.assertIn("master.m3u8", plan.streams[0].url)
        self.assertEqual(plan.service, "plutotv")

    def test_live_stream_url_fills_stitcher_device_params(self):
        import urllib.parse
        from fta.resolvers import pluto
        chans = ('[{"slug":"true-stories-au","name":"True Stories",'
                 '"stitched":{"urls":[{"type":"hls","url":'
                 '"https://cdn.example/chan/master.m3u8?deviceMake=&deviceModel=&deviceType="}]}}]')
        with MockNet({"api.pluto.tv": chans}):
            plan = pluto.pluto("https://pluto.tv/en/live-tv/true-stories-au")
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(plan.streams[0].url).query)
        self.assertEqual(q["deviceMake"], ["Chrome"])
        self.assertEqual(q["deviceModel"], ["Chrome"])
        self.assertEqual(q["deviceType"], ["web"])
        self.assertEqual(q["appName"], ["web"])

    def test_stitch_url_keeps_existing_values(self):
        import urllib.parse
        from fta.resolvers import pluto
        u = "https://cdn.example/x.m3u8?deviceMake=Firefox&deviceType=tv"
        out = pluto._stitch_url(u)
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(out).query)
        self.assertEqual(q["deviceMake"], ["Firefox"])
        self.assertEqual(q["deviceType"], ["tv"])
        self.assertEqual(q["deviceModel"], ["Chrome"])

    def test_unknown_channel_refused(self):
        from fta.resolvers import pluto
        with MockNet({"api.pluto.tv": self.CHANNELS}):
            with self.assertRaises(ResolveError):
                pluto.pluto("https://pluto.tv/en/live-tv/does-not-exist")

    def test_vod_page_delegates(self):
        from fta.resolvers import pluto
        self.assertIsNone(pluto.pluto("https://pluto.tv/en/on-demand/movies/123"))


class AuditFixTests(TempHome):
    """Regression coverage for the full-sweep audit round."""

    def _fake_engine_proc(self, out_lines=(), rc=0, on_run=None):
        class Proc:
            returncode = rc

            def __init__(self, cmd):
                self.cmd = cmd
                self.stdout = iter(list(out_lines))

            def wait(self, timeout=None):
                return rc

            def kill(self):
                pass

        def fake_run(cmd, **kw):
            if on_run:
                on_run(cmd)
            return Proc(cmd)
        return fake_run

    def test_vod_duration_is_not_a_taping_cap(self):
        plan = MediaPlan(engine="yt-dlp", title="T", page_url="https://youtube.com/watch?v=x",
                         extra={"ytdlp_url": "https://youtube.com/watch?v=x", "duration": 1234})
        with mock.patch.object(engines, "ytdlp_download", return_value=["f.mp4"]) as y:
            pipeline.download(plan, outdir=self.tmp.name, log=mock.Mock())
        self.assertFalse(y.call_args.kwargs.get("duration"))
        with mock.patch.object(engines, "ytdlp_download", return_value=["f.mp4"]) as y:
            pipeline.download(plan, outdir=self.tmp.name, log=mock.Mock(), duration=9)
        self.assertEqual(y.call_args.kwargs.get("duration"), 9)

    def test_failed_download_never_returns_old_file(self):
        from fta import engines as eng
        out = Path(self.tmp.name)
        (out / "old.mp4").write_bytes(b"old")
        fake_run = self._fake_engine_proc(["ERROR: nope"], rc=1)
        with mock.patch.object(eng, "ytdlp_path", return_value="yt-dlp"), \
                mock.patch.object(eng, "find_tool", return_value=None), \
                mock.patch.object(eng, "_run", side_effect=fake_run):
            with self.assertRaises(eng.DownloadError):
                eng.ytdlp_download("https://x/y", out, name="new.%(ext)s")
        self.assertTrue((out / "old.mp4").is_file())

    def test_nm3u8dl_bracket_title_output(self):
        from fta import engines as eng
        out = Path(self.tmp.name)

        def made(cmd):
            (out / "Show [Official] 1080p.mp4").write_bytes(b"x")
        with mock.patch.object(eng, "find_tool", return_value="N.exe"), \
                mock.patch.object(eng, "_run",
                                  side_effect=self._fake_engine_proc(on_run=made)):
            got = eng.nm3u8dl_download("https://x/y.m3u8", out, "Show [Official] 1080p")
        self.assertTrue(got.endswith("Show [Official] 1080p.mp4"))

    def test_episode_naming_applies_to_ytdlp_plan(self):
        plan = MediaPlan(engine="yt-dlp", title="Bluey S01E02 - Magic Xylophone",
                         page_url="https://youtube.com/watch?v=x",
                         extra={"ytdlp_url": "https://youtube.com/watch?v=x"})
        with mock.patch.object(engines, "ytdlp_download", return_value=["f.mp4"]) as y:
            pipeline.download(plan, outdir=self.tmp.name, log=mock.Mock())
        self.assertEqual(y.call_args.kwargs["name"],
                         "Bluey S01E02 - Magic Xylophone.%(ext)s")

    def test_ytdlp_info_json_reused_and_temp_removed(self):
        from fta import engines as eng
        out = Path(self.tmp.name)
        seen = {}

        class P:
            stdout = iter([])
            returncode = 0

            def wait(self, timeout=None):
                return 0

        def fake_run(cmd, **kw):
            i = cmd.index("--load-info-json")
            seen["info"] = Path(cmd[i + 1])
            seen["content"] = seen["info"].read_text(encoding="utf-8")
            seen["cmd"] = list(cmd)
            return P()
        with mock.patch.object(eng, "ytdlp_path", return_value="yt-dlp"), \
                mock.patch.object(eng, "find_tool", return_value=None), \
                mock.patch.object(eng, "_run", side_effect=fake_run):
            eng.ytdlp_download("https://x/page", out, info_json='{"title": "T"}')
        self.assertEqual(seen["content"], '{"title": "T"}')
        self.assertNotIn("https://x/page", seen["cmd"])
        self.assertFalse(seen["info"].exists())

    def test_ytdlp_synthetic_needs_testing_info_is_not_reused(self):
        from fta import engines as eng
        out = Path(self.tmp.name)

        class P:
            stdout = iter([])
            returncode = 0

            def wait(self, timeout=None):
                return 0

        seen = {}
        def fake_run(cmd, **kw):
            seen["cmd"] = list(cmd)
            return P()
        info = json.dumps({"url": "data:application/x-mpegurl;base64,AA",
                           "formats": [{"format_id": "upgrade",
                                        "__needs_testing": True}]})
        with mock.patch.object(eng, "ytdlp_path", return_value="yt-dlp"), \
                mock.patch.object(eng, "find_tool", return_value=None), \
                mock.patch.object(eng, "_run", side_effect=fake_run):
            eng.ytdlp_download("https://x/page", out, info_json=info)
        self.assertNotIn("--load-info-json", seen["cmd"])
        self.assertIn("https://x/page", seen["cmd"])

    def test_subtitle_mode_is_single_source(self):
        from fta import engines as eng

        class FakeProc:
            returncode = 0

            def __init__(self, cmd):
                self.stdout = iter([])

            def wait(self, timeout=None):
                return 0

            def kill(self):
                pass
        captured = {}

        def fake_run(cmd, **kw):
            captured["cmd"] = cmd
            return FakeProc(cmd)
        with mock.patch.object(eng, "ytdlp_path", return_value="yt-dlp"), \
                mock.patch.object(eng, "find_tool", return_value="ffmpeg"), \
                mock.patch.object(eng, "_run", side_effect=fake_run):
            eng.ytdlp_download("https://x/y", Path(self.tmp.name), write_subs=True,
                               embed_subs=False, sub_mode="embed")
            self.assertIn("--embed-subs", captured["cmd"])
            self.assertIn("--convert-subs", captured["cmd"])
            eng.ytdlp_download("https://x/y", Path(self.tmp.name), write_subs=True,
                               embed_subs=True, sub_mode="none")
            self.assertNotIn("--write-subs", captured["cmd"])


    def test_kid_validation_does_not_raise(self):
        from fta import keys as k
        self.assertEqual(k.pssh_from_kid("skd://not-a-kid"), "")
        self.assertEqual(k._kid_bytes("zzzz"), b"")
        self.assertEqual(k.normalize_kid("AABB-CCDD"), "aabbccdd")

    def test_preview_resolver_failure_falls_back(self):
        page = ('<meta property="og:title" content="Preview Title" />'
                '<meta property="og:video" content="https://cdn/x.mp4" />')
        with mock.patch.object(previews, "netflix_preview", side_effect=RuntimeError("boom")), \
                mock.patch.object(engines, "ytdlp_path", return_value=None), \
                MockNet({"netflix.com": page}):
            plan = pipeline.resolve("https://www.netflix.com/title/1", log=mock.Mock())
        self.assertEqual(plan.title, "Preview Title")
        self.assertEqual(plan.service, "netflix")

    def test_hook_values_are_sanitized(self):
        plan = MediaPlan(title='Evil "Title" & more', service="x", page_url="https://x/watch",
                         streams=[StreamVariant("https://cdn/t.mp4", kind="mp4")])

        def fake(url, outdir, **kw):
            p = Path(outdir) / "v.mp4"
            p.write_bytes(b"x")
            return [str(p)]
        with mock.patch.object(engines, "ytdlp_download", side_effect=fake), \
                mock.patch("subprocess.call", return_value=0) as sc:
            res = pipeline.download(plan, outdir=self.tmp.name, log=mock.Mock(),
                                    post_hook="mytool {file} {title} {service}")
        cmd = res["hooks"][0]["cmd"]
        self.assertIn("'Title'", cmd)
        self.assertNotIn("&", cmd)
        self.assertNotIn('"Evil "', cmd)
        self.assertTrue(sc.call_args.kwargs.get("shell"))


    def test_atomic_state_and_key_cache_threads(self):
        from concurrent.futures import ThreadPoolExecutor
        from fta import keys as k
        p = Path(self.tmp.name) / "state.json"
        config.atomic_write_text(p, '{"a": 1}')
        self.assertEqual(p.read_text(encoding="utf-8"), '{"a": 1}')
        self.assertEqual([f for f in p.parent.iterdir() if f.name.endswith(".tmp")], [])

        def put(i):
            kid = "%032x" % (i + 1)
            k.put_cached_keys([{"kid": kid, "key": "ab" * 16, "type": "CONTENT"}],
                              kid=kid, service="manual")
        with ThreadPoolExecutor(max_workers=8) as ex:
            list(ex.map(put, range(20)))
        self.assertEqual(len(k.load_key_cache()), 20)

    def test_log_rotation_and_tail_lines(self):
        logs = config.logs_dir()
        logs.mkdir(parents=True, exist_ok=True)
        (logs / "fta.log").write_bytes(b"x" * (config.LOG_MAX_BYTES + 10))
        config.log("rot").info("hello after rotate")
        self.assertTrue((logs / "fta.log.1").is_file())
        self.assertIn("hello after rotate", (logs / "fta.log").read_text(encoding="utf-8"))
        f = Path(self.tmp.name) / "lines.txt"
        f.write_text("\n".join("L%d" % i for i in range(100)) + "\n", encoding="utf-8")
        self.assertEqual(config.tail_lines(f, 3), ["L97", "L98", "L99"])

    def test_sweep_stop_event_stops_work(self):
        from fta import health
        stop = threading.Event()
        stop.set()
        with mock.patch.object(health, "check_service",
                               side_effect=AssertionError("should not run")):
            res = health.sweep([mock.Mock(id="a", hosts=["x"])], workers=2,
                               store=False, stop_event=stop)
        self.assertEqual(res, [])

    def test_ssl_verification_is_always_on(self):
        import ssl
        from fta import net as fnet
        self.assertFalse(hasattr(fnet, "_insecure_tls"))
        ctx = fnet._ssl_context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)
        ctx2 = fnet._ssl_context()
        self.assertEqual(ctx2.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx2.check_hostname)

    def test_bootstrap_optional_engine_failure_does_not_block(self):
        from fta import bootstrap

        def find(name):
            return "x" if name in ("yt-dlp", "ffmpeg", "ffprobe") else None
        with mock.patch.object(bootstrap, "_find", side_effect=find), \
                mock.patch.object(bootstrap, "install_nm3u8dl",
                                  side_effect=RuntimeError("github down")), \
                mock.patch.object(bootstrap, "ensure_libs", return_value=True):
            self.assertTrue(bootstrap.ensure_all(quiet=True))

    def test_cli_get_expands_show_episodes(self):
        import contextlib
        import io as _io
        from fta import cli as fcli
        show = MediaPlan(title="Show", streams=[], extra={"episodes": [
            {"title": "E1", "url": "https://x/ep1"},
            {"title": "E2", "url": "https://x/ep2"}]})
        ep_plan = MediaPlan(title="Ep", streams=[StreamVariant("https://cdn/e.mp4", kind="mp4")])

        def fake_resolve(url, log=None):
            return show if "show" in url else ep_plan
        buf = _io.StringIO()
        with mock.patch.object(pipeline, "resolve", side_effect=fake_resolve), \
                mock.patch.object(pipeline, "download",
                                  return_value={"ok": True, "files": ["/tmp/e.mp4"]}) as dl:
            with contextlib.redirect_stdout(buf):
                rc = fcli.main(["get", "https://x/show"])
        self.assertEqual(rc, 0)
        self.assertEqual(dl.call_count, 2)
        self.assertIn("E1", buf.getvalue())
        self.assertIn("saved:", buf.getvalue())

    def test_cli_watch_check_downloads_new_episodes(self):
        import contextlib
        import io as _io
        from fta import cli as fcli, watch

        def plan(urls):
            return MediaPlan(title="My Show", streams=[], extra={
                "episodes": [{"title": u[-3:], "url": u} for u in urls]})
        watch.add("https://x/show", resolve=lambda u, log=None: plan(["https://x/ep1"]),
                  log=mock.Mock())
        with mock.patch.object(pipeline, "resolve",
                               return_value=plan(["https://x/ep1", "https://x/ep2"])), \
                mock.patch.object(pipeline, "download",
                                  return_value={"ok": True, "files": ["/tmp/ep2.mp4"]}) as dl:
            buf = _io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = fcli.main(["watch", "check"])
        self.assertEqual(rc, 0)
        self.assertEqual(dl.call_count, 1)
        self.assertIn("downloaded", buf.getvalue())

    def test_subscription_queue_download_records_and_prunes(self):
        from fta import subscriptions
        sub = subscriptions.add("https://feed.test/rss", fetch=False, limit=1,
                                keep_latest=1)
        q = DownloadQueue(max_workers=1, outdir=self.tmp.name, log=mock.Mock())

        def fake_resolve(url, log=None):
            return MediaPlan(title="Ep", page_url=url,
                             streams=[StreamVariant(url, kind="mp4")])

        def fake_download(plan, outdir=None, progress=None, log=None, **kw):
            name = plan.page_url.rsplit("/", 1)[-1]
            p = Path(self.tmp.name) / name
            p.write_bytes(b"x")
            return {"ok": True, "files": [str(p)]}

        def wait_all(timeout=5):
            t0 = time.time()
            while time.time() - t0 < timeout:
                if all(it.status in ("done", "error", "canceled") for it in q.items):
                    return
                time.sleep(0.02)
        try:
            with mock.patch.object(pipeline, "resolve", side_effect=fake_resolve), \
                    mock.patch.object(pipeline, "download", side_effect=fake_download):
                q.add("https://cdn/a.mp4", sub_id=sub["id"],
                      sub_entry={"title": "A", "url": "https://cdn/a.mp4"})
                wait_all()
                self.assertEqual(len(subscriptions.load()[0]["downloads"]), 1)
                q.add("https://cdn/b.mp4", sub_id=sub["id"],
                      sub_entry={"title": "B", "url": "https://cdn/b.mp4"})
                wait_all()
        finally:
            q.stop()
        stored = subscriptions.load()[0]
        self.assertEqual(len(stored["downloads"]), 1)
        self.assertEqual(stored["downloads"][0]["url"], "https://cdn/b.mp4")
        self.assertFalse((Path(self.tmp.name) / "a.mp4").exists())
        self.assertTrue((Path(self.tmp.name) / "b.mp4").is_file())

    def test_cancel_running_download(self):
        from fta.model import DownloadCanceled
        started = threading.Event()

        def fake_resolve(url, log=None):
            return MediaPlan(title="T", streams=[StreamVariant(url, kind="mp4")])

        def fake_download(plan, outdir=None, progress=None, log=None,
                          cancel_event=None, **kw):
            started.set()
            for _ in range(200):
                if cancel_event is not None and cancel_event.is_set():
                    raise DownloadCanceled("download canceled")
                time.sleep(0.02)
            return {"ok": True, "files": []}
        q = DownloadQueue(max_workers=1, outdir=self.tmp.name, log=mock.Mock())
        with mock.patch.object(pipeline, "resolve", side_effect=fake_resolve), \
                mock.patch.object(pipeline, "download", side_effect=fake_download):
            it = q.add("https://x/page")
            self.assertTrue(started.wait(3))
            q.cancel(it.id)
            t0 = time.time()
            while it.status != "canceled" and time.time() - t0 < 3:
                time.sleep(0.02)
        q.stop()
        self.assertEqual(it.status, "canceled")
        self.assertEqual(it.error, "canceled")
        self.assertTrue(it.finished)

    def test_duplicate_active_add_is_deduplicated(self):
        gate = threading.Event()

        def fake_resolve(url, log=None):
            gate.wait(2)
            return MediaPlan(title="T", streams=[StreamVariant(url, kind="mp4")])
        q = DownloadQueue(max_workers=1, outdir=self.tmp.name, log=mock.Mock())
        with mock.patch.object(pipeline, "resolve", side_effect=fake_resolve), \
                mock.patch.object(pipeline, "download",
                                  return_value={"ok": True, "files": []}):
            first = q.add("https://x/page")
            time.sleep(0.05)
            dup = q.add("https://x/page")
            self.assertIs(dup, first)
            self.assertEqual(len(q.items), 1)
            gate.set()
            t0 = time.time()
            while first.status not in ("done", "error") and time.time() - t0 < 3:
                time.sleep(0.02)
        q.stop()
        self.assertEqual(first.status, "done")

    def test_pipeline_cancel_event_raises_canceled(self):
        from fta.model import DownloadCanceled
        ev = threading.Event()
        ev.set()
        plan = MediaPlan(engine="yt-dlp", title="T", page_url="https://x/p",
                         extra={"ytdlp_url": "https://x/p"})
        with mock.patch.object(engines, "ytdlp_download", return_value=["f.mp4"]) as y:
            with self.assertRaises(DownloadCanceled):
                pipeline.download(plan, outdir=self.tmp.name, log=mock.Mock(),
                                  cancel_event=ev)
        self.assertIs(y.call_args.kwargs.get("cancel_event"), ev)

    def test_engine_process_registry_and_terminate(self):
        from fta import engines as eng
        killed = []

        class FakePopen:
            def __init__(self, *a, **kw):
                self.killed = False

            def kill(self):
                self.killed = True
                killed.append(self)
        with mock.patch.object(eng.subprocess, "Popen", FakePopen):
            p = eng._run(["x"])
            self.assertIn(p, eng.active_processes())
            eng.terminate_all()
            self.assertIn(p, killed)
            eng._unregister(p)
            self.assertEqual(eng.active_processes(), [])

    def test_kill_tree_uses_taskkill_on_windows(self):
        from fta import engines as eng
        calls = []

        class FakePopen:
            pid = 4242

            def kill(self):
                calls.append(("kill", self.pid))

        def fake_run(cmd, **kw):
            calls.append(("run", cmd))

        with mock.patch.object(eng.os, "name", "nt"), \
                mock.patch.object(eng.subprocess, "run", fake_run):
            eng._kill_tree(FakePopen())
        self.assertIn(("run", ["taskkill", "/F", "/T", "/PID", "4242"]), calls)
        self.assertIn(("kill", 4242), calls)

    def test_repair_uses_library_root_not_nested(self):
        from fta import library
        config.save_settings({"library_layout": "plex"})
        dl = config.downloads_dir()
        nested = dl / "Show" / "Season 01"
        nested.mkdir(parents=True, exist_ok=True)
        missing = nested / "Show S01E01 - Ep.mp4"
        config.data_dir().mkdir(parents=True, exist_ok=True)
        (config.data_dir() / "history.jsonl").write_text(json.dumps(
            {"url": "https://x/ep", "title": "Show S01E01 - Ep",
             "files": [str(missing)]}) + "\n", encoding="utf-8")
        seen = {}

        def dlr(url, outdir):
            seen["outdir"] = outdir
            nested.mkdir(parents=True, exist_ok=True)
            missing.write_bytes(b"fresh")
            return {"ok": True, "files": [str(missing)]}
        res = library.repair(root=str(dl), downloader=dlr)
        self.assertEqual(res["repaired"], 1)
        self.assertEqual(Path(seen["outdir"]), dl)

    def test_dvr_stale_running_recovers(self):
        from fta import dvr

        class Q:
            def add(self, url, duration=0, job_id=""):
                pass
        now = time.time()
        job = dvr.add("https://gem.cbc.ca/live/x", at="in 5s", duration=30,
                      recur="daily", now=now)
        dvr.tick(now=now + 5, queue=Q())
        res = dvr.tick(now=now + 5 + 30 + 121, queue=Q())
        self.assertIn(job["id"], res["missed"])
        stored = [j for j in dvr.load() if j["id"] == job["id"]][0]
        self.assertEqual(stored["status"], "scheduled")
        self.assertIn("never reported completion", stored["last_error"])
        self.assertTrue(stored["runs"])
        one = dvr.add("https://gem.cbc.ca/live/y", at="in 5s", duration=30, now=now)
        dvr.tick(now=now + 5, queue=Q())
        dvr.tick(now=now + 5 + 30 + 121, queue=Q())
        stored2 = [j for j in dvr.load() if j["id"] == one["id"]][0]
        self.assertEqual(stored2["status"], "failed")

    def test_set_max_workers_live(self):
        q = DownloadQueue(max_workers=1, outdir=self.tmp.name, log=mock.Mock())
        q.set_max_workers(3)
        self.assertEqual(q.max_workers, 3)
        self.assertEqual(len(q._workers), 3)
        q.set_max_workers(1)
        self.assertEqual(len(q._workers), 1)
        q.stop()


class HardeningTests(TempHome):
    def test_bootstrap_sha256_verify(self):
        import hashlib
        from fta import bootstrap
        data = b"payload"
        good = hashlib.sha256(data).hexdigest()
        self.assertEqual(bootstrap.sha256_hex(data), good)
        self.assertEqual(bootstrap.verify_sha256(data, good, "x"), good)
        self.assertEqual(bootstrap.verify_sha256(data, "sha256:" + good, "x"), good)
        with self.assertRaises(RuntimeError):
            bootstrap.verify_sha256(data, "0" * 64, "x")
        with self.assertRaises(RuntimeError):
            bootstrap.verify_sha256(data, "", "x")
        with self.assertRaises(RuntimeError):
            bootstrap.verify_sha256(data, "not-a-digest", "x")

    def test_bootstrap_refuses_plain_http(self):
        from fta import bootstrap
        with self.assertRaises(RuntimeError):
            bootstrap._get("http://example.com/tool.exe")

    def test_bootstrap_download_verifies_before_writing(self):
        import hashlib
        from fta import bootstrap
        data = b"tool-bytes"
        good = hashlib.sha256(data).hexdigest()
        dest = Path(self.tmp.name) / "tool.exe"
        with mock.patch.object(bootstrap, "_open_url", side_effect=lambda url, timeout=60: io.BytesIO(data)):
            self.assertEqual(bootstrap._download("https://x/tool.exe", dest, "tool",
                                                 expected_sha256=good), len(data))
            self.assertEqual(dest.read_bytes(), data)
            bad = Path(self.tmp.name) / "bad.exe"
            with self.assertRaises(RuntimeError):
                bootstrap._download("https://x/tool.exe", bad, "tool",
                                    expected_sha256="0" * 64)
            self.assertFalse(bad.exists())
            self.assertFalse(list(Path(self.tmp.name).glob("*.part")))

    def test_bootstrap_gh_asset_picks_named_asset(self):
        from fta import bootstrap
        assets = [{"name": "other.zip"},
                  {"name": "yt-dlp.exe", "digest": "sha256:" + "a" * 64}]
        with mock.patch.object(bootstrap, "_gh_latest", return_value=assets):
            got = bootstrap._gh_asset("yt-dlp/yt-dlp", name_eq="yt-dlp.exe")
        self.assertEqual(got["name"], "yt-dlp.exe")

    def test_updater_filters_non_https_assets_and_verifies_digest(self):
        import hashlib
        from fta import updater
        payload = json.dumps({
            "tag_name": "v1.2.0", "html_url": "javascript:alert(1)",
            "assets": [
                {"name": "ok.zip", "browser_download_url": "https://x/ok.zip",
                 "digest": "sha256:" + "b" * 64, "size": 3},
                {"name": "bad.zip", "browser_download_url": "http://x/bad.zip"},
            ],
        })
        with mock.patch("fta.net.fetch_text", return_value=payload):
            res = updater.check("1.0.0")
        self.assertTrue(res["ok"])
        self.assertEqual([a["name"] for a in res["assets"]], ["ok.zip"])
        self.assertEqual(res["url"], "")
        f = Path(self.tmp.name) / "ok.zip"
        f.write_bytes(b"abc")
        good = "sha256:" + hashlib.sha256(b"abc").hexdigest()
        self.assertEqual(updater.verify_asset(f, good)["ok"], True)
        with self.assertRaises(ValueError):
            updater.verify_asset(f, "sha256:" + "0" * 64)
        with self.assertRaises(ValueError):
            updater.verify_asset(f, "")

    def test_redaction_scrubs_auth_headers_and_socks_credentials(self):
        from fta import diagnostics
        raw = ("Authorization: Basic dXNlcjpwYXNz\n"
               "Set-Cookie: sid=topsecret; Path=/\n"
               "X-Api-Key: key12345\n"
               "Proxy-Authorization: Basic Zm9vOmJhcg==\n"
               "socks5://bob:hunter2@10.0.0.1:1080\n")
        clean = diagnostics.redact_text(raw)
        for secret in ("dXNlcjpwYXNz", "topsecret", "key12345", "Zm9vOmJhcg==",
                       "bob:hunter2"):
            self.assertNotIn(secret, clean)
        self.assertIn("socks5://***@10.0.0.1:1080", clean)

    def test_safer_defaults(self):
        from fta import config as cfg
        self.assertFalse(cfg.DEFAULTS.get("use_free_relays"))
        self.assertNotIn("embed_subs", cfg.DEFAULTS)
        self.assertNotIn("write_subs", cfg.DEFAULTS)
        self.assertEqual(cfg.DEFAULTS.get("bandwidth_limit_kbps"), 0)
        self.assertEqual(cfg.DEFAULTS.get("auto_retry"), 0)

    def test_ytdlp_rate_limit_flag(self):
        from fta import engines as eng

        class FakeProc:
            returncode = 0
            def __init__(self, cmd):
                self.stdout = iter([])
            def wait(self, timeout=None):
                return 0
            def kill(self):
                pass

        captured = {}
        with mock.patch.object(eng, "ytdlp_path", return_value="yt-dlp"), \
                mock.patch.object(eng, "find_tool", return_value=None), \
                mock.patch.object(eng, "_run",
                                  side_effect=lambda cmd, **kw: captured.setdefault("cmd", cmd) and FakeProc(cmd)):
            eng.ytdlp_download("https://x/y", Path(self.tmp.name),
                               write_subs=False, rate_limit_kbps=750)
        cmd = captured["cmd"]
        self.assertEqual(cmd[cmd.index("--limit-rate") + 1], "750K")

    def test_pipeline_rate_limit_setting_reaches_engine(self):
        page = ('<meta property="og:title" content="Rate" />'
                '<meta property="og:video" content="https://cdn/a.mp4" />')
        with MockNet({"example.com": page}):
            plan = pipeline.resolve("https://example.com/a", log=mock.Mock())
        cfg = __import__("fta.config", fromlist=["config"])
        cfg.save_settings({"bandwidth_limit_kbps": 400})

        def fake_dl(url, outdir, **kw):
            p = Path(outdir) / "Rate.mp4"
            p.write_bytes(b"x")
            fake_dl.kw = kw
            return [str(p)]
        with mock.patch.object(engines, "ytdlp_download", side_effect=fake_dl), \
                mock.patch("fta.metadata.tvmaze_lookup", return_value={}):
            pipeline.download(plan, outdir=self.tmp.name, log=mock.Mock())
        self.assertEqual(fake_dl.kw.get("rate_limit_kbps"), 400)

    def test_queue_pause_and_resume(self):
        q = DownloadQueue(max_workers=1, outdir=self.tmp.name, log=mock.Mock())
        q.pause()
        self.assertTrue(q.is_paused())

        def fake_resolve(url, log=None):
            return MediaPlan(title="Paused", service="netflix",
                             service_name="Netflix", page_url=url,
                             streams=[StreamVariant(url, kind="mp4")])

        with mock.patch.object(pipeline, "resolve", side_effect=fake_resolve), \
                mock.patch.object(pipeline, "download",
                                  return_value={"ok": True, "files": []}):
            item = q.add("https://www.netflix.com/title/paused")
            time.sleep(0.15)
            self.assertEqual(item.status, "queued")
            q.resume()
            self.assertFalse(q.is_paused())
            t0 = time.time()
            while time.time() - t0 < 5 and item.status not in ("done", "error"):
                time.sleep(0.02)
        q.stop()
        self.assertEqual(item.status, "done")

    def test_cli_get_and_batch_download_options(self):
        import contextlib
        import io as _io
        from fta import cli as fcli
        plan = MediaPlan(title="Opts", service="netflix", service_name="Netflix",
                         page_url="https://www.netflix.com/title/1",
                         streams=[StreamVariant("https://cdn/a.mp4", kind="mp4")])
        calls = []

        def fake_dl(plan, **kw):
            calls.append(kw)
            return {"ok": True, "files": [str(Path(self.tmp.name) / "o.mp4")]}

        argv = ["get", "https://www.netflix.com/title/1",
                "--quality", "720p", "--container", "mp4",
                "--audio-format", "m4a", "--audio-codec", "ac-3",
                "--audio-lang", "en", "--subs", "srt", "--sub-langs", "en,fr",
                "--threads", "8", "--rate-limit", "500"]
        buf = _io.StringIO()
        with mock.patch.object(pipeline, "resolve", return_value=plan), \
                mock.patch.object(pipeline, "download", side_effect=fake_dl), \
                contextlib.redirect_stdout(buf):
            rc = fcli.main(argv)
        self.assertEqual(rc, 0)
        kw = calls[0]
        self.assertEqual(kw.get("quality"), "720p")
        self.assertEqual(kw.get("container"), "mp4")
        self.assertEqual(kw.get("audio_format"), "m4a")
        self.assertEqual(kw.get("audio_track"), "ac-3")
        self.assertEqual(kw.get("audio_lang"), "en")
        self.assertEqual(kw.get("subtitle_mode"), "srt")
        self.assertEqual(kw.get("subtitle_langs"), "en,fr")
        self.assertEqual(kw.get("threads"), 8)
        self.assertEqual(kw.get("rate_limit_kbps"), 500)
        # batch accepts the same flags (and maps 'auto' to the settings default)
        lst = Path(self.tmp.name) / "urls.txt"
        lst.write_text("https://www.netflix.com/title/2\n", encoding="utf-8")
        buf = _io.StringIO()
        with mock.patch.object(pipeline, "resolve", return_value=plan), \
                mock.patch.object(pipeline, "download", side_effect=fake_dl), \
                contextlib.redirect_stdout(buf):
            rc = fcli.main(["batch", str(lst), "--container", "auto",
                            "--audio-codec", "auto", "--quality", "1080p",
                            "--duration", "120"])
        self.assertEqual(rc, 0)
        kw = calls[-1]
        self.assertEqual(kw.get("container"), "")
        self.assertEqual(kw.get("audio_track"), "")
        self.assertEqual(kw.get("quality"), "1080p")
        self.assertEqual(kw.get("duration"), 120)

    def test_cli_completion_scripts(self):
        import contextlib
        import io as _io
        from fta import cli as fcli
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["completion", "bash"])
        self.assertEqual(rc, 0)
        text = buf.getvalue()
        self.assertIn("complete -F _fta_complete fta", text)
        self.assertIn("get batch services", text)
        self.assertNotIn("powershell", text.lower())

    def test_library_export_csv(self):
        import csv
        from fta import library
        rows = [
            {"at": "2026-12-24 10:00", "service": "netflix", "service_name": "Netflix",
             "title": "Show, One", "url": "https://x/1", "files": ["C:/dl/a.mp4", "C:/dl/a.srt"]},
            {"at": "2026-12-24 11:00", "service": "abc", "title": "Failed",
             "url": "https://x/2", "files": [], "ok": False, "error": "boom"},
        ]
        cfg = __import__("fta.config", fromlist=["config"])
        cfg.data_dir().mkdir(parents=True, exist_ok=True)
        (cfg.data_dir() / "history.jsonl").write_text(
            "\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        out = Path(self.tmp.name) / "lib.csv"
        n = library.export_history_csv(out)
        self.assertEqual(n, 2)
        with open(out, encoding="utf-8-sig", newline="") as fh:
            got = list(csv.DictReader(fh))
        self.assertEqual(len(got), 2)
        self.assertEqual(got[0]["title"], "Show, One")
        self.assertEqual(got[0]["service"], "Netflix")
        self.assertEqual(got[0]["files"], "C:/dl/a.mp4 | C:/dl/a.srt")
        self.assertEqual(got[1]["ok"], "0")
        self.assertEqual(got[1]["error"], "boom")

    def test_queue_auto_retry_recovers(self):
        from fta import config as cfg
        cfg.save_settings({"auto_retry": 1, "ask_episodes": False})
        q = DownloadQueue(max_workers=1, outdir=self.tmp.name, log=mock.Mock())
        q.retry_delay = 0.0
        calls = {"n": 0}

        def fake_resolve(url, log=None):
            return MediaPlan(title="Retry", service="netflix", service_name="Netflix",
                             page_url=url, streams=[StreamVariant(url, kind="mp4")])

        def fake_download(plan, outdir=None, progress=None, log=None, **kw):
            calls["n"] += 1
            if calls["n"] == 1:
                raise ResolveError("flaky")
            return {"ok": True, "files": [str(Path(self.tmp.name) / "v.mp4")]}

        with mock.patch.object(pipeline, "resolve", side_effect=fake_resolve), \
                mock.patch.object(pipeline, "download", side_effect=fake_download):
            item = q.add("https://www.netflix.com/title/retry")
            t0 = time.time()
            while time.time() - t0 < 5:
                if item.status in ("done", "error", "canceled"):
                    break
                time.sleep(0.02)
        q.stop()
        self.assertEqual(item.status, "done")
        self.assertEqual(calls["n"], 2)


class PreReleaseAuditTests(TempHome):
    """Regression coverage for the pre-public-release audit round."""

    def test_watch_check_keeps_older_seen_episodes(self):
        from fta import watch

        def plan(urls):
            eps = [{"title": u.rsplit("/", 1)[-1], "url": u} for u in urls]
            return MediaPlan(title="My Show", service="svc-x", streams=[],
                             extra={"episodes": eps, "expand": True})
        urls = ["https://x/ep1", "https://x/ep2"]
        fake = mock.Mock(side_effect=[
            plan(urls),
            plan(["https://x/ep2", "https://x/ep3"]),
            plan(urls),
        ])
        item = watch.add("https://x/show", resolve=fake)
        q = mock.Mock()
        rep = watch.check(item["id"], queue=q, resolve=fake)
        self.assertEqual(rep["new"], 1)
        q.add_many.assert_called_once_with(["https://x/ep3"])
        self.assertEqual(watch.load()[0]["episodes"], urls + ["https://x/ep3"])
        rep = watch.check(item["id"], queue=q, resolve=fake)
        self.assertEqual(rep["new"], 0)

    def test_subscription_failed_download_is_retried(self):
        from fta import subscriptions
        item = subscriptions.add("https://feed.test/rss", fetch=False, limit=1)
        feed = {"title": "F", "items": [
            {"title": "A", "url": "https://cdn/a.mp3"}]}

        def bad(url, audio_only=False):
            raise RuntimeError("network down")
        res = subscriptions.check(
            item["id"], download=bad,
            fetch=lambda url, log=None: feed)
        self.assertTrue(res["ok"])
        self.assertEqual(res["error"], "network down")
        self.assertEqual(subscriptions.load()[0]["seen"], [])
        made = Path(self.tmp.name) / "a.mp3"
        made.write_bytes(b"x")
        res = subscriptions.check(
            item["id"],
            download=lambda url, audio_only=False: {"ok": True, "files": [str(made)]},
            fetch=lambda url, log=None: feed)
        self.assertEqual(res["urls"], ["https://cdn/a.mp3"])
        self.assertIn("https://cdn/a.mp3", subscriptions.load()[0]["seen"])

    def test_net_decodes_deflate(self):
        import zlib
        from fta import net
        data = b"hello world " * 20
        headers = {"Content-Encoding": "deflate"}
        self.assertEqual(net._decode_body(zlib.compress(data), headers), data)
        co = zlib.compressobj(wbits=-zlib.MAX_WBITS)
        raw = co.compress(data) + co.flush()
        self.assertEqual(net._decode_body(raw, headers), data)

    def test_sbs_playback_uses_page_referer(self):
        from fta.resolvers import au
        seen = {}
        body = json.dumps({"streamProviders": [
            {"url": "https://cdn/x.m3u8", "type": "hls"}]}).encode()

        def fake_bytes(url, **kw):
            seen["headers"] = kw.get("headers") or {}
            return "u", 200, body
        with mock.patch.object(au, "_sbs_access_token", return_value="tok"), \
                mock.patch.object(au.net, "request_bytes", side_effect=fake_bytes):
            streams = au.sbs_playback("2291168323760")
        self.assertEqual(len(streams), 1)
        self.assertEqual(streams[0].headers["Referer"],
                         "https://www.sbs.com.au/ondemand/video/2291168323760")

    def test_relay_check_reads_region_code(self):
        from fta import relay
        body = json.dumps({"ip": "192.0.2.10", "country_code": "GB",
                           "region_code": "ENG", "city": "London"})
        with mock.patch("fta.net._proxy_fetch_text", return_value=body):
            info = relay.check_relay("http://192.0.2.10:8080")
        self.assertEqual(info["country"], "GB")
        self.assertEqual(info["region"], "ENG")

    def test_wayback_lookup_reports_network_error(self):
        from fta import archiver
        from fta.model import ResolveError
        with mock.patch.object(archiver.net, "fetch_text",
                               side_effect=OSError("offline")):
            with self.assertRaises(ResolveError) as cm:
                archiver.wayback_lookup("https://x.test/a")
        self.assertIn("Wayback", str(cm.exception))

    def test_backup_restore_rejects_bad_zip(self):
        from fta import backup
        from fta.model import ResolveError
        bad = Path(self.tmp.name) / "bad.zip"
        bad.write_text("not a zip", encoding="utf-8")
        with self.assertRaises(ResolveError):
            backup.restore_backup(bad)

    def test_registry_reports_corrupt_service_list(self):
        from fta import registry
        from fta.model import ResolveError
        bad = Path(self.tmp.name) / "services.json"
        bad.write_text("{not json", encoding="utf-8")
        try:
            with mock.patch.object(registry, "DATA_FILE", bad):
                registry._loaded = False
                with self.assertRaises(ResolveError) as cm:
                    registry.all_services()
            self.assertIn("not valid JSON", str(cm.exception))
        finally:
            registry.reload()


class AuditRegressionTests(TempHome):
    """Regression coverage for the final clean-release audit fixes."""

    def test_ssl_context_is_reused(self):
        from fta import net
        self.assertIs(net._ssl_context(), net._ssl_context())

    def test_netscape_cookie_header_filters_domain_and_path(self):
        from fta import net
        cookie = Path(self.tmp.name) / "cookies.txt"
        cookie.write_text(
            "# Netscape HTTP Cookie File\n"
            ".example.com\tTRUE\t/\tFALSE\t0\tsid\tsecret\n"
            "other.test\tFALSE\t/\tFALSE\t0\tother\tno\n"
            "#HttpOnly_.example.com\tTRUE\t/admin\tFALSE\t0\thttp\tonly\n",
            encoding="utf-8")
        self.assertEqual(net.netscape_cookie_header(str(cookie), "https://www.example.com/page"),
                         "sid=secret")
        self.assertEqual(net.netscape_cookie_header(str(cookie), "https://other.test/x"),
                         "other=no")
        self.assertEqual(net.netscape_cookie_header(str(cookie), "https://nomatch.test/x"), "")
        self.assertEqual(net.netscape_cookie_header(str(Path(self.tmp.name) / "missing.txt"),
                                                    "https://example.com/"), "")

    def _fake_requests(self, captured, chunks, content_encoding=""):
        class Resp:
            status_code = 200
            url = "https://www.example.com/x"
            headers = {"Content-Encoding": content_encoding} if content_encoding else {}

            def iter_content(self, chunk_size=65536):
                for c in chunks:
                    yield c

            def close(self):
                pass

        class FakeRequests:
            @staticmethod
            def request(method, url, **kw):
                captured.update(kw)
                captured["headers"] = dict(kw.get("headers") or {})
                captured["url"] = url
                return Resp()
        return FakeRequests

    def test_trusted_relay_carries_cookie_and_respects_max_bytes(self):
        from fta import net, relay
        cookie = Path(self.tmp.name) / "cookies.txt"
        cookie.write_text(
            "# Netscape HTTP Cookie File\n"
            ".example.com\tTRUE\t/\tFALSE\t0\tsid\tsecret\n", encoding="utf-8")
        cap = {}
        route = relay.ProxyRoute("http://u:p@192.0.2.10:8899", "user", trusted=True)
        with mock.patch.object(net, "_proxy_libs",
                               return_value=self._fake_requests(cap, [b"a" * 40, b"b" * 40])):
            raw = net.fetch_bytes("https://www.example.com/x", route=route,
                                  cookie_file=str(cookie), max_bytes=50)
        self.assertEqual(len(raw), 50)
        self.assertEqual(raw, b"a" * 40 + b"b" * 10)
        hs = {k.lower(): v for k, v in cap["headers"].items()}
        self.assertEqual(hs.get("cookie"), "sid=secret")
        self.assertIs(cap.get("verify"), True)

    def test_free_relay_never_carries_cookie_file(self):
        from fta import net, relay
        cookie = Path(self.tmp.name) / "cookies.txt"
        cookie.write_text(
            "# Netscape HTTP Cookie File\n"
            ".example.com\tTRUE\t/\tFALSE\t0\tsid\tsecret\n", encoding="utf-8")
        cap = {}
        route = relay.ProxyRoute("http://203.0.113.10:80", "free", trusted=False)
        with mock.patch.object(net, "_proxy_libs",
                               return_value=self._fake_requests(cap, [b"ok"])):
            raw = net.fetch_bytes("https://www.example.com/x", route=route,
                                  cookie_file=str(cookie))
        self.assertEqual(raw, b"ok")
        hs = {k.lower(): v for k, v in cap["headers"].items()}
        self.assertNotIn("cookie", hs)

    def test_read_body_decompresses_then_limits(self):
        import gzip
        from fta import net
        data = b"abcdefghij" * 20

        class Resp:
            headers = {"Content-Encoding": "gzip"}

            def __init__(self, raw):
                self.raw = raw
                self.pos = 0

            def read(self, n=-1):
                if n is None or n < 0:
                    n = len(self.raw)
                out = self.raw[self.pos:self.pos + n]
                self.pos += len(out)
                return out
        packed = gzip.compress(data)
        self.assertEqual(net._read_body(Resp(packed), 9), data[:9])
        self.assertEqual(net._read_body(Resp(packed)), data)

    def test_key_fetch_and_probe_pass_route(self):
        from fta import keys as keymod, relay
        route = relay.untrusted_route("http://192.0.2.50:8080", "resolver")
        class Sess:
            def open(self, pssh):
                return b"chal"

            def parse_license(self, body):
                return [{"kid": "aabb", "key": "cc", "type": "CONTENT"}]

            def close(self):
                pass
        with mock.patch.object(keymod, "LicenseSession", return_value=Sess()), \
                mock.patch("fta.net.request_bytes",
                           return_value=("https://lic/x", 200, b"license")) as rb:
            got = keymod.fetch_keys("PSSH-ROUTE", "https://lic/x", route=route)
        self.assertEqual(got[0]["key"], "cc")
        self.assertIs(rb.call_args.kwargs.get("route"), route)
        mpd = '<MPD><cenc:pssh>AAAA</cenc:pssh></MPD>'
        with mock.patch("fta.net.request_bytes",
                        return_value=("https://cdn/m.mpd", 200, mpd.encode())) as rb:
            keymod.probe_protection("https://cdn/m.mpd", route=route)
        self.assertIs(rb.call_args.kwargs.get("route"), route)

    def test_keyserver_requires_https_and_passes_route(self):
        from fta import keys as keymod, keyserver, relay
        route = relay.untrusted_route("http://192.0.2.60:8080", "resolver")
        config.save_settings({"key_service_url": "http://insecure.example"})
        with mock.patch("fta.net.request_bytes") as rb:
            with self.assertRaises(keymod.KeyError_) as cm:
                keyserver._call("/v1/generate", {})
        self.assertIn("HTTPS", str(cm.exception))
        rb.assert_not_called()
        config.save_settings({"key_service_url": "https://keys.example"})
        with mock.patch.object(keyserver, "generate", return_value=("sid", b"chal")), \
                mock.patch.object(keyserver, "extract",
                                  return_value=[{"kid": "aa", "key": "bb", "type": "CONTENT"}]), \
                mock.patch("fta.net.request_bytes",
                           return_value=("https://lic/x", 200, b"lic")) as rb:
            got = keyserver.fetch_keys_remote("PSSH-REMOTE-ROUTE", "https://lic/x",
                                              route=route)
        self.assertEqual(got[0]["key"], "bb")
        self.assertIs(rb.call_args.kwargs.get("route"), route)

    def test_key_cache_rejects_non_dict_json(self):
        from fta import keys as keymod
        p = keymod._cache_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("[1, 2, 3]", encoding="utf-8")
        self.assertEqual(keymod.load_key_cache(), {})
        self.assertEqual(keymod.cached_keys("P1"), [])

    def test_mpd_prefers_widevine_pssh_box(self):
        import base64
        import struct
        from fta import keys as keymod
        def box(sys_id):
            sid = bytes.fromhex(sys_id)
            size = 4 + 4 + 4 + 16 + 4
            raw = struct.pack(">I", size) + b"pssh" + b"\x00" * 4 + sid + struct.pack(">I", 0)
            return base64.b64encode(raw).decode("ascii")
        pr = box(keymod._PR_SYSTEM_ID.replace("-", ""))
        wv = box(keymod._WV_SYSTEM_ID.replace("-", ""))
        mpd = ('<MPD><ContentProtection><cenc:pssh>%s</cenc:pssh></ContentProtection>'
               '<ContentProtection><cenc:pssh>%s</cenc:pssh></ContentProtection></MPD>'
               % (pr, wv))
        out = keymod.parse_mpd_protection(mpd)
        self.assertEqual(out["pssh"], wv)
        self.assertEqual(out["system"], "widevine")
        self.assertEqual(keymod._pssh_system_id("not-base64"), "")

    def test_hls_data_uri_pssh(self):
        import base64
        import struct
        from fta import keys as keymod
        sid = bytes.fromhex(keymod._WV_SYSTEM_ID.replace("-", ""))
        raw = struct.pack(">I", 32) + b"pssh" + b"\x00" * 4 + sid + struct.pack(">I", 0)
        b64 = base64.b64encode(raw).decode("ascii")
        m3u8 = '#EXTM3U\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI="data:text/plain;base64,%s"\n' % b64
        out = keymod.parse_hls_protection(m3u8)
        self.assertEqual(out["pssh"], b64)
        self.assertEqual(out["system"], "widevine")

    def test_plan_proxy_route_trust_and_ensure_keys_fallback(self):
        from fta import keys as keymod, keyserver, relay
        trusted = relay.ProxyRoute("http://192.0.2.1:8080", "user", trusted=True)
        p = MediaPlan(streams=[], extra={"proxy_route": trusted})
        self.assertIs(pipeline._plan_proxy_route(p), trusted)
        p = MediaPlan(streams=[], extra={"proxy_route": "http://192.0.2.2:8080"})
        r = pipeline._plan_proxy_route(p)
        self.assertEqual(r.url, "http://192.0.2.2:8080")
        self.assertFalse(r.trusted)
        p = MediaPlan(streams=[], extra={"proxy": "http://192.0.2.3:8080"})
        r = pipeline._plan_proxy_route(p)
        self.assertFalse(r.trusted)
        self.assertEqual(r.kind, "resolver")

        plan = MediaPlan(service="svc-audit-route", title="T", streams=[],
                         extra={"license_url": "https://lic.example/x",
                                "proxy_route": "http://192.0.2.9:8080",
                                "content_id": "C1"})
        v = StreamVariant("https://cdn/m.mpd", kind="dash", drm="widevine")
        with mock.patch.object(keyserver, "enabled", return_value=True), \
                mock.patch.object(keymod, "key_layer_ready", return_value=True), \
                mock.patch.object(keymod, "probe_protection", return_value={}) as probe, \
                mock.patch.object(keymod, "fetch_keys",
                                  side_effect=RuntimeError("device crashed")) as fk, \
                mock.patch.object(keyserver, "fetch_keys_remote",
                                  return_value=[{"kid": "aa", "key": "bb",
                                                 "type": "CONTENT"}]) as fr:
            out = pipeline._ensure_keys(plan, v, mock.Mock())
        self.assertEqual(out, ["aa:bb"])
        self.assertFalse(fk.call_args.kwargs["route"].trusted)
        self.assertEqual(fr.call_args.kwargs["route"].url, "http://192.0.2.9:8080")
        self.assertIs(probe.call_args.kwargs["route"], fk.call_args.kwargs["route"])

    def test_pipeline_download_passes_cookie_file(self):
        cookie = str(Path(self.tmp.name) / "site.txt")
        outdir = Path(self.tmp.name) / "out"
        outdir.mkdir()
        def fake_ytdlp(url, od, **kw):
            f = Path(od) / "v.mp4"
            f.write_bytes(b"v")
            return [str(f)]
        plan = MediaPlan(title="Embed", streams=[StreamVariant("https://cdn/e", kind="embed")],
                         extra={"cookie_file": cookie})
        with mock.patch.object(engines, "ytdlp_download", side_effect=fake_ytdlp) as y:
            pipeline.download(plan, outdir=str(outdir), log=mock.Mock())
        self.assertEqual(y.call_args.kwargs.get("cookie_file"), cookie)
        def fake_nm(url, od, stem, **kw):
            f = Path(od) / (stem + ".mp4")
            f.write_bytes(b"v")
            return str(f)
        drm_plan = MediaPlan(title="DRM", extra={
            "cookie_file": cookie, "license_url": "https://lic.example/x",
            "content_id": "C1"},
            streams=[StreamVariant("https://cdn/m.mpd", kind="dash", drm="widevine")])
        with mock.patch.object(pipeline, "_ensure_keys", return_value=["aa:bb"]), \
                mock.patch.object(engines, "nm3u8dl_download", side_effect=fake_nm) as nm:
            pipeline.download(drm_plan, outdir=str(outdir), log=mock.Mock())
        self.assertEqual(nm.call_args.kwargs.get("cookie_file"), cookie)

    def test_sidecar_sanitizes_and_hashes_all_files(self):
        f1 = Path(self.tmp.name) / "one.mp4"
        f2 = Path(self.tmp.name) / "two.mp4"
        f1.write_bytes(b"one-bytes")
        f2.write_bytes(b"two-bytes")
        # userinfo built at runtime: keeps the source free of email-shaped text
        userinfo = "user:" + "pass@"
        plan = MediaPlan(title="Side", page_url="https://page.example/x",
                         streams=[StreamVariant(
                             "https://" + userinfo + "cdn.example/a.mp4?token=secret#frag",
                             kind="mp4")],
                         extra={"license_url": "https://" + userinfo + "lic.example/wv?k=secret#f",
                                "content_id": "C1"})
        with mock.patch.object(pipeline, "VERSION", "1.1.2"):
            sides = pipeline.write_sidecar(plan, {"files": [str(f1), str(f2)]},
                                           outdir=self.tmp.name)
        self.assertEqual(len(sides), 1)
        doc = json.loads(Path(sides[0]).read_text(encoding="utf-8"))
        self.assertEqual(doc["streams"][0]["url"], "https://cdn.example/a.mp4")
        self.assertEqual(doc["extra"]["license_url"], "https://lic.example/wv")
        by_name = {e["file"]: e for e in doc["files"]}
        self.assertEqual(by_name["one.mp4"]["sha256"], hashlib.sha256(b"one-bytes").hexdigest())
        self.assertEqual(by_name["two.mp4"]["sha256"], hashlib.sha256(b"two-bytes").hexdigest())
        self.assertEqual([p for p in Path(self.tmp.name).glob("*.tmp")], [])

    def test_engine_json_noise_and_partial_files(self):
        from fta import engines as eng
        from fta.model import DownloadError
        obj, raw = eng._json_from_output('WARNING: noise\n{"title": "T"}\n')
        self.assertEqual(obj["title"], "T")
        self.assertEqual(raw, '{"title": "T"}')
        self.assertTrue(eng._is_partial_media("video.mp4.part"))
        self.assertTrue(eng._is_partial_media("video.f137.mp4"))
        self.assertFalse(eng._is_partial_media("video.mp4"))

        outdir = Path(self.tmp.name) / "out"
        outdir.mkdir()
        class P:
            stdout = iter([])
            returncode = 0
            def wait(self, timeout=None):
                return 0
        def fake_run(cmd, timeout=None, env=None):
            (outdir / "video.mp4.part").write_bytes(b"partial")
            return P()
        with mock.patch.object(eng, "ytdlp_path", return_value="y.exe"), \
                mock.patch.object(eng, "find_tool", return_value=None), \
                mock.patch.object(eng, "_run", side_effect=fake_run):
            got = eng.ytdlp_download("https://x/v", outdir, name="video.%(ext)s")
        self.assertEqual(got, [])

        # N_m3u8DL-RE must not report a stale pre-existing file
        stale = outdir / "stale.mp4"
        stale.write_bytes(b"old")
        class Q(P):
            pass
        with mock.patch.object(eng, "find_tool", return_value="N.exe"), \
                mock.patch.object(eng, "_run", side_effect=lambda cmd, timeout=None, env=None: Q()):
            with self.assertRaises(DownloadError):
                eng.nm3u8dl_download("https://x/v.m3u8", outdir, "stale")

    def test_ytdlp_cancel_before_info_file_and_failed_run_cleanup(self):
        from fta import engines as eng
        from fta.model import DownloadCanceled
        outdir = Path(self.tmp.name) / "out"
        outdir.mkdir()
        ev = threading.Event()
        ev.set()
        with mock.patch.object(eng, "ytdlp_path", return_value="y.exe"), \
                mock.patch.object(eng, "find_tool", return_value=None), \
                mock.patch.object(eng, "_run") as run:
            with self.assertRaises(DownloadCanceled):
                eng.ytdlp_download("https://x/page", outdir, info_json='{"title": "T"}',
                                   cancel_event=ev)
        run.assert_not_called()
        self.assertEqual(list(outdir.glob("fta-*.info.json")), [])
        with mock.patch.object(eng, "ytdlp_path", return_value="y.exe"), \
                mock.patch.object(eng, "find_tool", return_value=None), \
                mock.patch.object(eng, "_run", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                eng.ytdlp_download("https://x/page", outdir, info_json='{"title": "T"}')
        self.assertEqual(list(outdir.glob("fta-*.info.json")), [])

    def test_nm3u8dl_sends_cookie_header(self):
        from fta import engines as eng
        outdir = Path(self.tmp.name) / "out2"
        outdir.mkdir()
        cookie = Path(self.tmp.name) / "cookies.txt"
        cookie.write_text(
            "# Netscape HTTP Cookie File\n"
            ".cdn.example\tTRUE\t/\tFALSE\t0\tsid\tsecret\n", encoding="utf-8")
        calls = []
        class P:
            stdout = iter([])
            returncode = 0
            def wait(self, timeout=None):
                return 0
        def fake_run(cmd, timeout=None, env=None):
            calls.append(list(cmd))
            (outdir / "test.mp4").write_bytes(b"new")
            return P()
        with mock.patch.object(eng, "find_tool", return_value="N.exe"), \
                mock.patch.object(eng, "_run", side_effect=fake_run):
            eng.nm3u8dl_download("https://cdn.example/x.m3u8", outdir, "test",
                                 cookie_file=str(cookie))
        self.assertIn("Cookie: sid=secret", calls[0])

    def test_sbs_cookie_canonical_and_legacy_fallback(self):
        from fta.resolvers import au
        cdir = config.config_dir() / "cookies"
        cdir.mkdir(parents=True, exist_ok=True)
        canonical = cdir / "sbs-ondemand.txt"
        legacy = cdir / "sbs.txt"
        line = ".sbs.com.au\tTRUE\t/\tTRUE\t0\tsession\t%s\n"
        canonical.write_text(line % "new", encoding="utf-8")
        legacy.write_text(line % "old", encoding="utf-8")
        self.assertEqual(au._sbs_cookie("session"), "new")
        canonical.unlink()
        self.assertEqual(au._sbs_cookie("session"), "old")

    def test_tvnz_delegates_when_cookie_present(self):
        from fta.resolvers import nz
        cdir = config.config_dir() / "cookies"
        cdir.mkdir(parents=True, exist_ok=True)
        cookie = cdir / "tvnz.txt"
        cookie.write_text("", encoding="utf-8")
        with self.assertRaises(ResolveError):
            nz.tvnz("https://www.tvnz.co.nz/tvseries/foo")
        cookie.write_text("session=abc\n", encoding="utf-8")
        self.assertIsNone(nz.tvnz("https://www.tvnz.co.nz/tvseries/foo"))

    def test_watch_failed_queue_is_retried(self):
        from fta import watch
        urls = ["https://x/ep1", "https://x/ep2"]
        def plan(us):
            return MediaPlan(title="My Show", service="svc-x", streams=[],
                             extra={"episodes": [{"title": u[-3:], "url": u} for u in us],
                                    "expand": True})
        state = {"n": 0}
        def resolve(url, log=None):
            state["n"] += 1
            return plan(urls[:1] if state["n"] == 1 else urls)
        item = watch.add("https://x/show", resolve=resolve)
        class BadQueue:
            def add_many(self, us):
                raise RuntimeError("queue down")
        watch.check(item["id"], queue=BadQueue(), resolve=resolve, log=mock.Mock())
        self.assertEqual(watch.load()[0]["episodes"], ["https://x/ep1"])
        class GoodQueue:
            def __init__(self):
                self.urls = []
            def add_many(self, us):
                self.urls.extend(us)
        q = GoodQueue()
        watch.check(item["id"], queue=q, resolve=resolve)
        self.assertEqual(q.urls, ["https://x/ep2"])
        self.assertEqual(watch.load()[0]["episodes"], urls)

    def test_subscription_limit_leaves_skipped_entries_fresh(self):
        from fta import subscriptions
        item = subscriptions.add("https://feed.test/rss", fetch=False, limit=1)
        feed = {"title": "F", "items": [
            {"title": "A", "url": "https://cdn/a.mp3"},
            {"title": "B", "url": "https://cdn/b.mp3"}]}
        def dl(url, audio_only=False):
            p = Path(self.tmp.name) / url.rsplit("/", 1)[-1]
            p.write_bytes(b"audio")
            return {"ok": True, "files": [str(p)]}
        res = subscriptions.check(item["id"], download=dl,
                                  fetch=lambda url, log=None: feed)
        self.assertEqual(res["urls"], ["https://cdn/a.mp3"])
        self.assertEqual(subscriptions.load()[0]["seen"], ["https://cdn/a.mp3"])
        res = subscriptions.check(item["id"], download=dl,
                                  fetch=lambda url, log=None: feed)
        self.assertEqual(res["urls"], ["https://cdn/b.mp3"])
        self.assertEqual(sorted(subscriptions.load()[0]["seen"]),
                         ["https://cdn/a.mp3", "https://cdn/b.mp3"])

    def test_subscription_prune_removes_history_paths(self):
        from fta import library, subscriptions
        dl = config.downloads_dir()
        dl.mkdir(parents=True, exist_ok=True)
        old = dl / "old.mp3"
        new = dl / "new.mp3"
        old.write_bytes(b"old")
        new.write_bytes(b"new")
        library.save_history_raw([
            {"title": "Old", "files": [str(old)]},
            {"title": "New", "files": [str(new)]},
        ])
        item = subscriptions.add("https://feed.test/rss", fetch=False, limit=0,
                                 keep_latest=1)
        subscriptions.record_download(item["id"], {"title": "Old",
                                                   "url": "https://cdn/old"}, [str(old)])
        subscriptions.record_download(item["id"], {"title": "New",
                                                   "url": "https://cdn/new"}, [str(new)])
        self.assertFalse(old.exists())
        files = [f for r in library.load_history_raw() for f in (r.get("files") or [])]
        self.assertNotIn(str(old), files)
        self.assertIn(str(new), files)

    def test_queue_dedupe_merges_provenance_and_expansion_keeps_it(self):
        q = DownloadQueue(max_workers=1, outdir=self.tmp.name, log=mock.Mock())
        q.stop()
        it = q.add("https://x/v")
        it2 = q.add("https://x/v", duration=12, job_id="j1", sub_id="s1",
                    sub_entry={"title": "E"})
        self.assertIs(it2, it)
        self.assertEqual(it.duration, 12)
        self.assertEqual(it.job_id, "j1")
        self.assertEqual(it.sub_id, "s1")
        self.assertEqual(it.sub_entry, {"title": "E"})

        config.save_settings({"ask_episodes": False})
        show = MediaPlan(title="Show", service="svc-x", streams=[], extra={"episodes": [
            {"title": "E1", "url": "https://x/ep1", "id": "1"},
            {"title": "E2", "url": "https://x/ep2", "id": "2"}]})
        q2 = DownloadQueue(max_workers=1, outdir=self.tmp.name, log=mock.Mock())
        with mock.patch.object(pipeline, "resolve", return_value=show), \
                mock.patch.object(pipeline, "download",
                                  return_value={"ok": True, "files": []}):
            item = q2.add("https://x/show", sub_id="sub1",
                          sub_entry={"title": "Show", "url": "https://x/show"})
            deadline = time.time() + 5
            while time.time() < deadline and item.status not in ("done", "error", "canceled"):
                time.sleep(0.01)
            children = [x for x in q2.items
                        if x.url in ("https://x/ep1", "https://x/ep2")]
            q2.stop()
        self.assertEqual(sorted(c.url for c in children),
                         ["https://x/ep1", "https://x/ep2"])
        for c in children:
            self.assertEqual(c.sub_id, "sub1")
            self.assertEqual(c.sub_entry["url"], c.url)

    def test_library_history_sync_on_duplicates_organize_and_prune(self):
        from fta import library
        dl = config.downloads_dir()
        dl.mkdir(parents=True, exist_ok=True)
        a = dl / "a.mp4"
        b = dl / "b.mp4"
        a.write_bytes(b"same")
        b.write_bytes(b"same")
        library.save_history_raw([{"title": "A", "files": [str(a), str(b)]}])
        res = library.remove_duplicates(root=str(dl))
        self.assertEqual(res["removed"], [str(b)])
        files = [f for r in library.load_history_raw() for f in (r.get("files") or [])]
        self.assertEqual(files, [str(a)])
        self.assertTrue(library.remove_history_paths([str(a)]))
        self.assertFalse(library.remove_history_paths([]))

        old = dl / "Show S01E02 - Ep.mp4"
        old.write_bytes(b"video")
        side = Path(str(old) + ".fta.json")
        side.write_text("{}", encoding="utf-8")
        library.save_history_raw([{"title": "Show S01E02 - Ep", "files": [str(old)]}])
        real_rename = Path.rename
        calls = {"n": 0}
        def flaky_rename(self, target):
            calls["n"] += 1
            if calls["n"] > 1:
                raise OSError("sidecar locked")
            return real_rename(self, target)
        with mock.patch.object(Path, "rename", flaky_rename):
            out = library.organize(layout="plex")
        self.assertEqual(out["moved"], 1)
        self.assertTrue(out["errors"])
        new = dl / "Show" / "Season 01" / "Show S01E02 - Ep.mp4"
        rows = library.load_history_raw()
        self.assertEqual(rows[0]["files"], [str(new)])

    def test_relay_cache_copies_and_invalidates_on_file_change(self):
        from fta import relay
        relay.save_relays([{"id": "r1", "region": "UK", "url": "http://a:1"}])
        rows = relay.load_relays()
        rows[0]["region"] = "XX"
        self.assertEqual(relay.load_relays()[0]["region"], "UK")
        relay.save_routes({"svc": "r1"})
        routes = relay.load_routes()
        routes["svc"] = "zz"
        self.assertEqual(relay.load_routes()["svc"], "r1")
        relay.relays_path().write_text(
            json.dumps([{"id": "r2", "region": "US", "url": "http://b:2"}], indent=2),
            encoding="utf-8")
        self.assertEqual(relay.load_relays()[0]["id"], "r2")
        relay.routes_path().write_text(json.dumps({"other": "r2"}, indent=2),
                                       encoding="utf-8")
        self.assertEqual(relay.load_routes(), {"other": "r2"})

    def test_config_settings_copies(self):
        config.save_settings({"alpha": 1})
        s = config.settings()
        s["alpha"] = 9
        s["new_key"] = "x"
        self.assertEqual(config.settings()["alpha"], 1)
        self.assertNotIn("new_key", config.settings())
        saved = config.save_settings({"beta": 2})
        saved["beta"] = 9
        self.assertEqual(config.settings()["beta"], 2)

    def test_cli_update_handles_timeout_and_os_error(self):
        import contextlib
        from fta import cli as fcli
        import subprocess as sp
        for side, word in ((sp.TimeoutExpired(["y", "-U"], 300), "timed out"),
                           (OSError("denied"), "failed")):
            buf = io.StringIO()
            with mock.patch.object(engines, "ytdlp_path", return_value="y.exe"), \
                    mock.patch.object(sp, "run", side_effect=side):
                with contextlib.redirect_stdout(buf):
                    rc = fcli.main(["update"])
            self.assertEqual(rc, 1)
            self.assertIn(word, buf.getvalue())
        class P:
            returncode = 2
            stdout = ""
            stderr = "bad update"
        buf = io.StringIO()
        with mock.patch.object(engines, "ytdlp_path", return_value="y.exe"), \
                mock.patch.object(engines, "find_tool", return_value="x"), \
                mock.patch.object(sp, "run", return_value=P()):
            with contextlib.redirect_stdout(buf):
                fcli.main(["update"])
        self.assertIn("exited with status 2", buf.getvalue())

    def test_bootstrap_streaming_upgrade_and_ffprobe_requirement(self):
        import hashlib
        from fta import bootstrap
        data = b"abcdef"
        good = hashlib.sha256(data).hexdigest()
        class Reader:
            def __init__(self):
                self.chunks = [b"abc", b"def", b""]
            def read(self, n):
                return self.chunks.pop(0) if self.chunks else b""
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
        dest = Path(self.tmp.name) / "sub" / "tool.bin"
        with mock.patch.object(bootstrap, "_open_url", return_value=Reader()):
            size = bootstrap._download_file("https://x/tool.bin", dest,
                                            "tool", expected_sha256=good)
        self.assertEqual(size, 6)
        self.assertEqual(dest.read_bytes(), data)
        self.assertEqual(list(dest.parent.glob("*.part")), [])
        with mock.patch.object(bootstrap, "_find",
                               side_effect=lambda n: "x" if n == "yt-dlp" or n == "ffmpeg" else None):
            self.assertFalse(bootstrap.core_tools_present())
        with mock.patch.object(bootstrap, "_find",
                               side_effect=lambda n: "x" if n in ("yt-dlp", "ffmpeg", "ffprobe") else None):
            self.assertTrue(bootstrap.core_tools_present())
        libs = Path(self.tmp.name) / "libs"
        root = Path(self.tmp.name)
        (root / "requirements.txt").write_text("requests>=2.32.5\n", encoding="utf-8")
        cap = {}
        def fake_call(args, **kw):
            cap["args"] = args
            return 0
        with mock.patch.object(bootstrap.config, "libs_dir", return_value=libs), \
                mock.patch.object(bootstrap.config, "code_dir", return_value=root), \
                mock.patch.object(bootstrap.subprocess, "call", side_effect=fake_call):
            self.assertTrue(bootstrap.install_libs())
        self.assertIn("--upgrade", cap["args"])

    def test_bootstrap_ffmpeg_archive_needs_ffprobe(self):
        import io as _io
        import zipfile
        import hashlib
        from fta import bootstrap
        buf = _io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("ffmpeg.exe", b"f")
        blob = buf.getvalue()
        digest = hashlib.sha256(blob).hexdigest()
        b = Path(self.tmp.name) / "bin"
        b.mkdir()
        def fake_get(url, timeout=60):
            return digest.encode("ascii")
        def fake_download(url, dest, label, expected_sha256="", timeout=0):
            Path(dest).write_bytes(blob)
            return len(blob)
        with mock.patch.object(bootstrap.config, "bin_dir", return_value=b), \
                mock.patch.object(bootstrap, "_get", side_effect=fake_get), \
                mock.patch.object(bootstrap, "_download_file", side_effect=fake_download), \
                mock.patch.object(bootstrap, "_gh_asset", side_effect=RuntimeError("no fallback")):
            with self.assertRaises(RuntimeError) as cm:
                bootstrap.install_ffmpeg()
        self.assertIn("ffprobe", str(cm.exception))
        self.assertFalse((b / "ffmpeg.exe").exists())
        self.assertEqual(list(b.glob("ffmpeg-*.zip")), [])
        self.assertEqual(list(b.glob("*.part")), [])

    def test_release_verify_and_smoke_sums_gates(self):
        import importlib.util
        import zipfile
        root = Path(__file__).resolve().parent.parent
        def load(name, rel):
            spec = importlib.util.spec_from_file_location(name, root / rel)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
        mr = load("fta_mr_audit", "tools/make_release.py")
        out = Path(self.tmp.name) / "rel"
        zip_path, sums = mr.make_release(outdir=str(out))
        self.assertTrue(mr.verify_release(zip_path))
        first = Path(zip_path).read_bytes()
        mr.make_release(outdir=str(out))
        self.assertEqual(Path(zip_path).read_bytes(), first)
        with zipfile.ZipFile(zip_path, "a") as z:
            z.writestr("FTA/extra.txt", b"x")
        digest = hashlib.sha256(Path(zip_path).read_bytes()).hexdigest()
        Path(sums).write_text("%s  %s\n" % (digest, Path(zip_path).name),
                              encoding="ascii")
        self.assertFalse(mr.verify_release(zip_path))
        sr = load("fta_sr_audit", "tools/smoke_release.py")
        z2 = Path(self.tmp.name) / "FTA-vX.zip"
        z2.write_bytes(b"zip-bytes")
        with self.assertRaises(SystemExit):
            sr._check_sums(z2)
        good = hashlib.sha256(b"zip-bytes").hexdigest()
        (Path(self.tmp.name) / "SHA256SUMS.txt").write_text(
            "%s  %s\n" % (good, z2.name), encoding="ascii")
        sr._check_sums(z2)
        (Path(self.tmp.name) / "SHA256SUMS.txt").write_text(
            "%s  %s\n" % ("0" * 64, z2.name), encoding="ascii")
        with self.assertRaises(SystemExit):
            sr._check_sums(z2)


class HardeningBatchTwoTests(TempHome):
    """Regressions for the second hardening pass (state, pipeline, GUI helpers)."""

    def test_state_lock_reentrant_and_relative_download_dir(self):
        with config.STATE_LOCK:
            with config.STATE_LOCK:
                pass
        config.save_settings({"download_dir": "mydl"})
        self.assertEqual(
            config.downloads_dir().resolve(),
            (config.install_dir() / "mydl").resolve())
        config.reset_cache()

    def test_settings_cache_invalidates_after_external_write(self):
        config.save_settings({"simple_mode": False})
        self.assertFalse(config.settings().get("simple_mode", True))
        p = config.settings_path()
        data = json.loads(p.read_text(encoding="utf-8"))
        data["simple_mode"] = True
        data["_pad"] = "x" * 64
        p.write_text(json.dumps(data), encoding="utf-8")
        self.assertTrue(config.settings().get("simple_mode", False))

    def test_subscription_feed_relative_links_resolve_against_base(self):
        from fta import subscriptions
        feed = ('<rss><channel><title>Pod</title><item><title>Ep</title>'
                '<enclosure url="/media/ep1.mp3" type="audio/mpeg"/></item>'
                '</channel></rss>')
        info = subscriptions.parse_subscription_feed(
            feed, base_url="https://example.com/feeds/pod.xml")
        self.assertEqual(info["items"][0]["url"],
                         "https://example.com/media/ep1.mp3")

    def test_subscription_prune_keeps_shared_files_and_removes_subtitles(self):
        from fta import subscriptions
        d = Path(self.tmp.name) / "dl"
        d.mkdir()
        shared = d / "shared.mp4"
        shared.write_bytes(b"x")
        sub = d / "shared.mp4.srt"
        sub.write_text("s", encoding="utf-8")
        item = {"downloads": [{"files": [str(shared)]},
                              {"files": [str(shared)]}]}
        self.assertEqual(subscriptions._prune_files(item, 1), 0)
        self.assertTrue(shared.exists())
        self.assertTrue(sub.exists())
        old = d / "old.mp4"
        old.write_bytes(b"o")
        old_sub = d / "old.mp4.srt"
        old_sub.write_text("s", encoding="utf-8")
        item = {"downloads": [{"files": [str(old)]},
                              {"files": [str(shared)]}]}
        self.assertEqual(subscriptions._prune_files(item, 1), 1)
        self.assertFalse(old.exists())
        self.assertFalse(old_sub.exists())
        self.assertTrue(shared.exists())

    def test_subscription_removed_during_fetch_not_resurrected(self):
        from fta import subscriptions
        item = subscriptions.add("https://feed.test/x", fetch=False)

        def fetch(url, log=None):
            subscriptions.remove(item["id"])
            return {"title": "F", "items": [
                {"title": "A", "url": "https://cdn/a.mp3"}]}
        res = subscriptions.check(item["id"], fetch=fetch)
        self.assertFalse(res["ok"])
        self.assertEqual(subscriptions.load(), [])

    def test_subscription_check_guard_blocks_double_checks(self):
        from fta import subscriptions
        item = subscriptions.add("https://feed.test/y", fetch=False)
        entered, release = threading.Event(), threading.Event()

        def fetch(url, log=None):
            entered.set()
            release.wait(3)
            return {"items": []}
        t = threading.Thread(
            target=lambda: subscriptions.check(item["id"], fetch=fetch))
        t.start()
        self.assertTrue(entered.wait(2))
        second = subscriptions.check(item["id"], fetch=fetch)
        self.assertFalse(second["ok"])
        self.assertIn("already running", second["error"])
        release.set()
        t.join(3)
        # guard released afterwards
        third = subscriptions.check(item["id"], fetch=lambda url, log=None: {"items": []})
        self.assertTrue(third["ok"])

    def test_dvr_mark_finished_idempotent_and_no_target_fails(self):
        from fta import dvr
        now = time.time()
        job = dvr.add("https://x.test/live", "now", duration=60, now=now)
        dvr.tick(now=now + 1)
        jobs = {j["id"]: j for j in dvr.load()}
        self.assertEqual(jobs[job["id"]]["status"], "failed")
        self.assertFalse(dvr.mark_finished(job["id"], ok=True, now=now + 2))
        job2 = dvr.add("https://x.test/live2", "now", duration=60, now=now)
        res = dvr.tick(now=now + 1, download=lambda url, **kw: {"files": ["a"]})
        self.assertTrue(res["started"])
        self.assertFalse(dvr.mark_finished(job2["id"], ok=True, now=now + 3))
        jobs = {j["id"]: j for j in dvr.load()}
        self.assertEqual(jobs[job2["id"]]["status"], "done")

    def test_library_organize_moves_subtitles_and_rewrites_sidecar(self):
        from fta import library
        root = Path(self.tmp.name) / "lib"
        root.mkdir()
        media = root / "Show S01E01.mp4"
        media.write_bytes(b"data")
        srt = root / "Show S01E01.srt"
        srt.write_text("subs", encoding="utf-8")
        sc = root / "Show S01E01.mp4.fta.json"
        sc.write_text(json.dumps({
            "title": "Show S01E01",
            "files": [{"file": media.name, "sha256": hashlib.sha256(b"data").hexdigest()}],
            "capture": {"snapshot": media.name + ".source.html"},
        }), encoding="utf-8")
        res = library.organize("plex", root=root)
        self.assertEqual(res["moved"], 1)
        moved = list(root.rglob("*.mp4"))
        self.assertEqual(len(moved), 1)
        new_media = moved[0]
        self.assertNotEqual(new_media, media)
        self.assertTrue(new_media.with_suffix(".srt").is_file())
        new_sc = Path(str(new_media) + ".fta.json")
        self.assertTrue(new_sc.is_file())
        doc = json.loads(new_sc.read_text(encoding="utf-8"))
        self.assertEqual(doc["files"][0]["file"], new_media.name)
        self.assertEqual(doc["capture"]["snapshot"], new_media.name + ".source.html")

    def test_library_legacy_sidecar_discovery_and_duplicate_bytes(self):
        from fta import library
        root = Path(self.tmp.name) / "lib2"
        root.mkdir()
        media = root / "film.mp4"
        media.write_bytes(b"aaa")
        digest = hashlib.sha256(b"aaa").hexdigest()
        (root / "film.fta.json").write_text(json.dumps({
            "title": "Film", "files": [{"file": "film.mp4", "sha256": digest}],
        }), encoding="utf-8")
        report = library.verify(root=root)
        self.assertEqual(report["checked"], 1)
        self.assertEqual(report["ok"], 1)
        # two files whose sidecars claim the same hash but bytes differ: keep both
        a = root / "a.mp4"
        b = root / "b.mp4"
        a.write_bytes(b"one")
        b.write_bytes(b"two")
        for p in (a, b):
            Path(str(p) + ".fta.json").write_text(json.dumps({
                "title": "Dup", "files": [{"file": p.name, "sha256": "f" * 64}],
            }), encoding="utf-8")
        groups = library.find_duplicates(root=root)
        self.assertTrue(any(len(g["files"]) >= 2 for g in groups))
        res = library.remove_duplicates(root=root)
        self.assertTrue(a.exists())
        self.assertTrue(b.exists())
        self.assertEqual(res["removed"], [])

    def test_library_repair_updates_history_path(self):
        from fta import library
        root = Path(self.tmp.name) / "lib3"
        root.mkdir()
        old = root / "old.mp4"
        new = root / "new.mp4"
        library.save_history_raw([{
            "title": "T", "url": "https://x.test/v", "files": [str(old)],
            "ok": True,
        }])

        def dl(url, outdir):
            new.write_bytes(b"fresh")
            return {"ok": True, "files": [str(new)]}
        res = library.repair(root=root, downloader=dl)
        self.assertEqual(res["repaired"], 1)
        rows = library.load_history_raw()
        self.assertEqual(rows[0]["files"], [str(new)])

    def test_metadata_safe_component_and_nfo_episode_title(self):
        from fta import metadata
        self.assertEqual(metadata.safe_component("CON"), "CON_")
        self.assertEqual(metadata.safe_component("a\x01b"), "a b")
        plan = MediaPlan(service="tvnz", service_name="TVNZ+",
                         title="Show S01E02 Episode Title",
                         page_url="https://x.test/ep")
        out = Path(self.tmp.name) / "ep.mp4"
        nfo = metadata.write_nfo(out, plan, kind="episode")
        xml = Path(nfo).read_text(encoding="utf-8")
        self.assertIn("<title>Episode Title</title>", xml)
        self.assertIn("<season>1</season>", xml)
        self.assertIn("<episode>2</episode>", xml)

    def test_backup_restore_atomic_and_resets_cache(self):
        from fta import backup
        config.save_settings({"theme": "dark"})
        config.data_dir().mkdir(parents=True, exist_ok=True)
        (config.data_dir() / "history.jsonl").write_text('{"n":1}\n', encoding="utf-8")
        path = Path(self.tmp.name) / "backup.zip"
        backup.create_backup(path)
        config.save_settings({"theme": "light"})
        (config.data_dir() / "history.jsonl").write_text('{"n":2}\n', encoding="utf-8")
        res = backup.restore_backup(path)
        self.assertTrue(res["ok"])
        self.assertEqual(config.settings().get("theme"), "dark")
        self.assertEqual((config.data_dir() / "history.jsonl").read_text(encoding="utf-8"),
                         '{"n":1}\n')
        self.assertEqual(list(Path(self.tmp.name).glob("*.tmp")), [])
        self.assertEqual(list(config.config_dir().glob("*.restore.tmp")), [])

    def test_cookies_set_cookie_domains_and_check_path_segments(self):
        from fta import cookies, net
        res = cookies.import_text(
            "netflix",
            "Set-Cookie: session=abc; Domain=.netflix.com; Path=/\n"
            "Set-Cookie: x=1; Domain=.evil.com; Path=/")
        self.assertTrue(res["ok"])
        self.assertEqual(res["written"], 1)
        self.assertEqual(res["skipped"], 1)
        with mock.patch.object(net, "request_bytes",
                               return_value=("https://www.netflix.com/login-help",
                                             200, b"")):
            chk = cookies.check("netflix")
        self.assertTrue(chk["ok"])
        self.assertFalse(chk["expired"])
        with mock.patch.object(net, "request_bytes",
                               return_value=("https://www.netflix.com/catalog/login",
                                             200, b"")):
            chk = cookies.check("netflix")
        self.assertFalse(chk["ok"])
        self.assertTrue(chk["expired"])

    def test_diagnostics_redacts_query_tokens_and_auth_headers(self):
        from fta import diagnostics
        raw = ("GET https://x.test/v?token=abc&sig=123&foo=bar\n"
               "Authorization: Bearer secret123\n"
               "X-Plex-Token: plexsecret\n")
        clean = diagnostics.redact_text(raw)
        self.assertNotIn("abc", clean)
        self.assertNotIn("123", clean)
        self.assertNotIn("secret123", clean)
        self.assertNotIn("plexsecret", clean)
        self.assertIn("foo=bar", clean)

    def test_previews_meta_attr_order_and_apple_show_title(self):
        with mock.patch.object(previews.net, "fetch_text",
                               return_value="<meta content='Silo &amp; Co | Netflix' "
                                            "property='og:title'>"
                                            "<meta content='https://x.test/v.mp4' "
                                            "property='og:video'>"):
            plan = previews.netflix_preview("https://www.netflix.com/title/1")
        self.assertEqual(plan.title, "Silo & Co")
        self.assertEqual(plan.streams[0].url, "https://x.test/v.mp4")
        episode = ("<meta property=\"og:title\" content=\"Episode 1 - Apple TV+\">"
                   "<link href=\"https://tv.apple.com/us/show/silo/umc.cmc.abc\">")
        show = ("<meta property=\"og:title\" content=\"Silo - Apple TV+\">"
                "<meta property=\"og:video\" content=\"https://x.test/t.m3u8\">")

        def fetch(url, timeout=30):
            return show if "/show/" in url else episode
        with mock.patch.object(previews.net, "fetch_text", side_effect=fetch):
            plan = previews.apple_preview(
                "https://tv.apple.com/us/episode/ep/umc.cmc.zzz")
        self.assertEqual(plan.title, "Silo")

    def test_archiver_capture_page_status_and_outdir(self):
        from fta import archiver, net
        outdir = Path(self.tmp.name) / "arc"
        outdir.mkdir()
        plan = MediaPlan(service="x", service_name="X", title="T",
                         page_url="https://x.test/page")
        with mock.patch.object(net, "request_bytes",
                               return_value=("https://x.test/page", 404, b"no")):
            rec = archiver.capture_page(plan, {"files": ["out.mp4"]}, outdir=outdir)
        self.assertFalse(rec["ok"])
        self.assertEqual(rec["error"], "HTTP 404")
        self.assertFalse((outdir / "out.mp4.source.html").exists())
        with mock.patch.object(net, "request_bytes",
                               return_value=("https://x.test/page", 200, b"<html>")):
            rec = archiver.capture_page(plan, {"files": ["out.mp4"]}, outdir=outdir)
        self.assertTrue(rec["ok"])
        snap = outdir / "out.mp4.source.html"
        self.assertTrue(snap.is_file())
        self.assertEqual(snap.read_bytes(), b"<html>")

    def test_queue_restart_shrink_and_provenance_dedupe(self):
        q = DownloadQueue()
        try:
            q.pause()
            self.assertEqual(len(q._workers), q.max_workers)
            q.set_max_workers(1)
            self.assertEqual(len(q._workers), 1)
            url = "https://x.test/v1"
            a = q.add(url, job_id="j1")
            b = q.add(url, job_id="j1")
            self.assertIs(a, b)
            c = q.add(url, job_id="j2")
            self.assertIsNot(a, c)
            url2 = "https://x.test/v2"
            d = q.add(url2, sub_id="s1")
            e = q.add(url2, sub_id="s2")
            self.assertIsNot(d, e)
            q.stop()
            self.assertEqual(a.status, "canceled")
            q.start()
            self.assertEqual(q.max_workers, 1)
            self.assertEqual(len([t for t in q._workers if t.is_alive()]), 1)
        finally:
            q.stop()

    def test_watch_failure_records_error_and_removed_not_resurrected(self):
        from fta import watch
        plan = MediaPlan(service="x", service_name="X", title="Show",
                         page_url="https://x.test/show")
        item = watch.add("https://x.test/show", resolve=lambda url, log=None: plan)

        def boom(url, log=None):
            raise RuntimeError("nope")
        res = watch.check(item["id"], resolve=boom)
        self.assertFalse(res["ok"])
        self.assertEqual(watch.load()[0]["last_error"], "nope")

        def resolve_and_remove(url, log=None):
            watch.remove(item["id"])
            return plan
        res = watch.check(item["id"], resolve=resolve_and_remove)
        self.assertFalse(res["ok"])
        self.assertEqual(watch.load(), [])

    def test_keys_hls_classification_skips_aes128_plain(self):
        from fta import keys
        plain = keys.parse_hls_protection(
            '#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="https://x/k"\n')
        self.assertEqual(plain["pssh"], "")
        self.assertEqual(plain["system"], "")
        fair = keys.parse_hls_protection(
            '#EXTM3U\n#EXT-X-KEY:METHOD=SAMPLE-AES,'
            'KEYFORMAT="com.apple.streamingkeydelivery",URI="skd://abc"\n')
        self.assertEqual(fair["system"], "fairplay")
        self.assertEqual(fair["kid"], "abc")

    def test_relay_region_ok_country_aliases(self):
        from fta import relay
        self.assertTrue(relay._region_ok("UK", "GB"))
        self.assertTrue(relay._region_ok("GB", "UK"))
        self.assertFalse(relay._region_ok("UK", "US"))
        self.assertFalse(relay._region_ok("AU", ""))


class FeatureBatchTests(TempHome):
    """New library/CLI features: playlists, history search/stats, probe JSON, batch skip."""

    def _media(self, root, name, data=b"media"):
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def test_library_export_playlist_skips_missing_and_non_media(self):
        from fta import library
        root = Path(self.tmp.name) / "lib"
        root.mkdir()
        a = self._media(root, "Show S01E01.mp4", b"a")
        b = self._media(root, "Song.mp3", b"b")
        txt = self._media(root, "notes.txt", b"n")
        orphan = self._media(root, "Orphan Film.mp4", b"o")
        (root / "Orphan Film.mp4.fta.json").write_text(json.dumps({
            "title": "Orphan\nFilm", "service": "sbs",
            "files": [{"file": "Orphan Film.mp4",
                       "sha256": hashlib.sha256(b"o").hexdigest()}],
        }), encoding="utf-8")
        library.save_history_raw([
            {"title": "Show S01E01", "url": "https://x/1", "service": "abc",
             "service_name": "ABC", "files": [str(a)], "ok": True},
            {"title": "Song", "url": "https://x/m", "service": "spotify",
             "files": [str(b)], "ok": True},
            {"title": "Gone", "url": "https://x/2", "files": [str(root / "gone.mp4")],
             "ok": True},
            {"title": "Notes", "url": "https://x/3", "files": [str(txt)], "ok": True},
        ])
        out = root / "playlist.m3u8"
        n = library.export_playlist(out, root=root)
        self.assertEqual(n, 3)
        text = out.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("#EXTM3U\n"))
        self.assertIn("#EXTINF:-1,Show S01E01", text)
        self.assertIn("\nShow S01E01.mp4\n", text)
        self.assertIn("#EXTINF:-1,Song", text)
        self.assertIn("\nSong.mp3\n", text)
        self.assertIn("#EXTINF:-1,Orphan Film", text)
        self.assertIn("\nOrphan Film.mp4\n", text)
        self.assertNotIn("notes.txt", text)
        self.assertNotIn("gone.mp4", text)
        self.assertEqual(orphan.name, "Orphan Film.mp4")
        filtered = root / "only.m3u8"
        self.assertEqual(library.export_playlist(filtered, root=root,
                                                 service="spotify"), 1)
        ftext = filtered.read_text(encoding="utf-8")
        self.assertIn("Song.mp3", ftext)
        self.assertNotIn("Show S01E01.mp4", ftext)
        self.assertNotIn("Orphan Film.mp4", ftext)
        self.assertEqual(library.export_playlist(filtered, root=root,
                                                 query="orphan"), 1)
        self.assertNotIn("Song.mp3", filtered.read_text(encoding="utf-8"))
        self.assertIn("Orphan Film.mp4", filtered.read_text(encoding="utf-8"))
        self.assertEqual(library.export_playlist(filtered, root=root, query="zzz"), 0)
        self.assertEqual(filtered.read_text(encoding="utf-8"), "#EXTM3U\n")

    def test_library_history_search_stats_and_downloaded_urls(self):
        from fta import library
        root = Path(self.tmp.name) / "libh"
        root.mkdir()
        a = self._media(root, "a.mp4")
        missing = root / "missing.mp4"
        library.save_history_raw([
            {"at": "2026-12-24 10:00", "service": "abc", "service_name": "ABC",
             "title": "Blue Show", "url": "https://x/1", "files": [str(a)], "ok": True},
            {"at": "2026-12-24 11:00", "service": "netflix", "service_name": "Netflix",
             "title": "Red Film", "url": "https://x/2", "files": [str(missing)],
             "ok": False, "error": "boom"},
            {"at": "2026-12-24 12:00", "service": "netflix", "title": "Blue Film",
             "url": "https://x/3", "files": [str(missing)], "ok": True},
        ])
        matched = library.search_history("blue")
        self.assertEqual([r["title"] for r in matched], ["Blue Film", "Blue Show"])
        self.assertEqual(len(library.search_history("blue", limit=1)), 1)
        self.assertEqual(library.search_history("netflix red")[0]["title"], "Red Film")
        self.assertEqual(library.search_history("x/3")[0]["title"], "Blue Film")
        st = library.history_stats()
        self.assertEqual((st["total"], st["ok"], st["failed"], st["files"]), (3, 2, 1, 3))
        self.assertEqual(st["services"]["Netflix"]["total"], 2)
        self.assertEqual(st["services"]["Netflix"]["failed"], 1)
        self.assertEqual(st["last"], "2026-12-24 12:00")
        self.assertEqual(library.downloaded_urls(True), {"https://x/1"})
        self.assertEqual(library.downloaded_urls(False), {"https://x/1", "https://x/3"})
        self.assertEqual([r["title"] for r in library.search_history(ok=False)],
                         ["Red Film"])
        self.assertEqual(len(library.search_history(ok=True)), 2)
        self.assertEqual(
            [r["title"] for r in library.search_history(service="netflix")],
            ["Blue Film", "Red Film"])
        self.assertEqual(
            [r["title"] for r in library.search_history(service="Netflix",
                                                       ok=False)],
            ["Red Film"])
        self.assertEqual(library.search_history(service="abc"), [matched[1]])

    def test_cli_history_playlist_and_stats_outputs(self):
        import contextlib
        import io as _io
        from fta import cli as fcli, library
        root = Path(self.tmp.name) / "libc"
        root.mkdir()
        a = self._media(root, "one.mp4")
        library.save_history_raw([
            {"at": "2026-12-24 10:00", "service": "abc", "service_name": "ABC",
             "title": "Blue Show", "url": "https://x/1", "files": [str(a)], "ok": True},
            {"at": "2026-12-24 11:00", "service": "netflix", "service_name": "Netflix",
             "title": "Red Film", "url": "https://x/2", "files": ["C:/missing.mp4"],
             "ok": False, "error": "boom"},
        ])
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["history", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(len(data), 2)
        self.assertEqual(data[0]["title"], "Red Film")  # newest first
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["history", "Blue", "--limit", "1"])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("Blue Show", out)
        self.assertIn("1 history entry", out)
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["history", "--stats"])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("history: 2 download(s), 1 ok, 1 failed, 2 file(s)", out)
        self.assertIn("ABC", out)
        self.assertIn("Netflix", out)
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["history", "--stats", "--json", "--ok"])
        self.assertEqual(rc, 0)
        stj = json.loads(buf.getvalue())
        self.assertEqual((stj["total"], stj["ok"], stj["failed"]), (1, 1, 0))
        self.assertEqual(list(stj["services"]), ["ABC"])
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["history", "--failed"])
        self.assertEqual(rc, 0)
        self.assertIn("Red Film", buf.getvalue())
        self.assertNotIn("Blue Show", buf.getvalue())
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["history", "--ok"])
        self.assertEqual(rc, 0)
        self.assertIn("Blue Show", buf.getvalue())
        self.assertNotIn("Red Film", buf.getvalue())
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["history", "--ok", "--failed"])
        self.assertEqual(rc, 2)
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["history", "--service", "Netflix", "--json"])
        self.assertEqual(rc, 0)
        svc_rows = json.loads(buf.getvalue())
        self.assertEqual([r["title"] for r in svc_rows], ["Red Film"])
        csv_path = Path(self.tmp.name) / "filtered.csv"
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["history", "Blue", "--csv", str(csv_path)])
        self.assertEqual(rc, 0)
        self.assertIn("exported 1 history row(s)", buf.getvalue())
        csv_text = csv_path.read_text(encoding="utf-8-sig")
        self.assertIn("Blue Show", csv_text)
        self.assertNotIn("Red Film", csv_text)
        out_pl = Path(self.tmp.name) / "cli.m3u8"
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["playlist", "--out", str(out_pl), "--root", str(root)])
        self.assertEqual(rc, 0)
        self.assertIn("playlist: 1 file(s)", buf.getvalue())
        self.assertIn("one.mp4", out_pl.read_text(encoding="utf-8"))

    def test_cli_probe_json_success_and_error(self):
        import contextlib
        import io as _io
        from fta import cli as fcli
        url = "https://www.netflix.com/title/1"
        plan = MediaPlan(
            title="Probe Show", engine="yt-dlp", notes="note",
            service="netflix", service_name="Netflix", page_url=url,
            streams=[StreamVariant("https://cdn/a.mp4", kind="mp4",
                                   quality="1080p", source="page")],
            extra={"episodes": [{"title": "Ep 1", "url": "https://x/ep1"},
                                "https://x/ep2"]})
        buf = _io.StringIO()
        with mock.patch.object(pipeline, "resolve", return_value=plan), \
                contextlib.redirect_stdout(buf):
            rc = fcli.main(["probe", url, "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertTrue(data["ok"])
        self.assertEqual(data["title"], "Probe Show")
        self.assertEqual(data["engine"], "yt-dlp")
        self.assertEqual(data["service"]["id"], "netflix")
        self.assertEqual(data["streams"][0]["url"], "https://cdn/a.mp4")
        self.assertEqual(data["episodes"][0], {"title": "Ep 1", "url": "https://x/ep1"})
        self.assertEqual(data["episodes"][1]["url"], "https://x/ep2")
        buf = _io.StringIO()
        with mock.patch.object(pipeline, "resolve",
                               side_effect=ResolveError("not available")), \
                contextlib.redirect_stdout(buf):
            rc = fcli.main(["probe", url, "--json"])
        self.assertEqual(rc, 2)
        data = json.loads(buf.getvalue())
        self.assertFalse(data["ok"])
        self.assertIn("not available", data["error"])

    def test_cli_batch_skip_existing_and_m3u8_playlist(self):
        import contextlib
        import io as _io
        from fta import cli as fcli, library
        root = Path(self.tmp.name) / "libb"
        root.mkdir()
        have = self._media(root, "have.mp4")
        library.save_history_raw([
            {"title": "One", "url": "https://x.test/one", "files": [str(have)],
             "ok": True},
            {"title": "Gone", "url": "https://x.test/gone",
             "files": [str(root / "gone.mp4")], "ok": True},
        ])
        pl = Path(self.tmp.name) / "in.m3u8"
        pl.write_text(
            "#EXTM3U\n#EXTINF:-1,One\nhttps://x.test/one\n"
            "#EXTINF:-1,Two\nhttps://x.test/two\n"
            "#EXTINF:-1,Gone\nhttps://x.test/gone\n", encoding="utf-8")

        def fake_resolve(url, log=None):
            return MediaPlan(title=url, page_url=url,
                             streams=[StreamVariant(url, kind="mp4")])

        def fake_dl(plan, **kw):
            return {"ok": True, "files": [str(Path(self.tmp.name) / "o.mp4")]}

        buf = _io.StringIO()
        with mock.patch.object(pipeline, "resolve", side_effect=fake_resolve), \
                mock.patch.object(pipeline, "download", side_effect=fake_dl) as dl, \
                contextlib.redirect_stdout(buf):
            rc = fcli.main(["batch", str(pl), "--out", self.tmp.name,
                            "--skip-existing"])
        self.assertEqual(rc, 0)
        self.assertEqual(dl.call_count, 2)  # two + gone (missing file re-downloads)
        out = buf.getvalue()
        self.assertIn("batch done: 2 ok, 0 failed, 1 skipped", out)
        pl2 = Path(self.tmp.name) / "one.m3u8"
        pl2.write_text("#EXTM3U\nhttps://x.test/one\n", encoding="utf-8")
        buf = _io.StringIO()
        with mock.patch.object(pipeline, "resolve", side_effect=fake_resolve), \
                mock.patch.object(pipeline, "download", side_effect=fake_dl) as dl2, \
                contextlib.redirect_stdout(buf):
            rc = fcli.main(["batch", str(pl2), "--skip-existing"])
        self.assertEqual(rc, 0)
        self.assertEqual(dl2.call_count, 0)
        self.assertIn("batch done: 0 ok, 0 failed, 1 skipped", buf.getvalue())

    def test_cli_json_reports_and_parallel_batch(self):
        import contextlib
        import io as _io
        from fta import cli as fcli, library
        dl = config.downloads_dir()
        dl.mkdir(parents=True, exist_ok=True)
        a = dl / "one.mp4"
        a.write_bytes(b"same")
        b = dl / "two.mp4"
        b.write_bytes(b"same")
        h = hashlib.sha256(b"same").hexdigest()
        for p in (a, b):
            (Path(str(p) + ".fta.json")).write_text(
                json.dumps({"files": [{"file": p.name, "sha256": h}]}),
                encoding="utf-8")
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["verify", "--library", str(dl), "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["ok"], 2)
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["dupes", "--root", str(dl), "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(len(data["groups"]), 1)
        self.assertIsNone(data["removed"])
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["organize", "--layout", "plex", "--root", str(dl),
                            "--dry-run", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertTrue(data["dry_run"])
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["repair", "--root", str(dl), "--dry-run", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertTrue(data["dry_run"])
        # parallel batch: two URLs finish and report 2 ok
        lst = Path(self.tmp.name) / "two-urls.txt"
        lst.write_text("https://x.test/p1\nhttps://x.test/p2\n", encoding="utf-8")

        def fake_resolve(url, log=None):
            return MediaPlan(title=url, page_url=url,
                             streams=[StreamVariant(url, kind="mp4")])

        def fake_dl(plan, **kw):
            return {"ok": True, "files": [str(Path(self.tmp.name) / "o.mp4")]}

        buf = _io.StringIO()
        with mock.patch.object(pipeline, "resolve", side_effect=fake_resolve), \
                mock.patch.object(pipeline, "download", side_effect=fake_dl) as dd, \
                contextlib.redirect_stdout(buf):
            rc = fcli.main(["batch", str(lst), "--out", self.tmp.name, "--jobs", "2"])
        self.assertEqual(rc, 0)
        self.assertEqual(dd.call_count, 2)
        self.assertIn("batch done: 2 ok, 0 failed", buf.getvalue())
        self.assertTrue(library.downloaded_urls(False) == set())

    def test_cli_get_services_doctor_json_outputs(self):
        import contextlib
        import io as _io
        from fta import cli as fcli
        url = "https://www.netflix.com/title/1"
        plan = MediaPlan(title="Get Show", engine="yt-dlp",
                         service="netflix", page_url=url,
                         streams=[StreamVariant("https://cdn/a.mp4", kind="mp4")])
        out_file = str(Path(self.tmp.name) / "got.mp4")

        def fake_dl(p, **kw):
            return {"ok": True, "files": [out_file]}

        buf = _io.StringIO()
        with mock.patch.object(pipeline, "resolve", return_value=plan), \
                mock.patch.object(pipeline, "download", side_effect=fake_dl), \
                contextlib.redirect_stdout(buf):
            rc = fcli.main(["get", url, "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertTrue(data["ok"])
        self.assertEqual(data["files"], [out_file])
        self.assertEqual(data["title"], "Get Show")
        self.assertEqual(data["service"], "netflix")
        buf = _io.StringIO()
        with mock.patch.object(pipeline, "resolve",
                               side_effect=ResolveError("nope")), \
                contextlib.redirect_stdout(buf):
            rc = fcli.main(["get", url, "--json"])
        self.assertEqual(rc, 2)
        data = json.loads(buf.getvalue())
        self.assertFalse(data["ok"])
        self.assertIn("nope", data["error"])
        # episode list JSON
        show = MediaPlan(title="Show", engine="yt-dlp", page_url=url, streams=[],
                         extra={"episodes": [{"title": "E1", "url": url + "?e=1"},
                                             {"title": "E2", "url": url + "?e=2"}]})

        def fake_dl_ep(p, **kw):
            return {"ok": True, "files": [out_file + str(p.page_url[-1])]}

        buf = _io.StringIO()
        with mock.patch.object(pipeline, "resolve", return_value=show), \
                mock.patch.object(pipeline, "download", side_effect=fake_dl_ep), \
                contextlib.redirect_stdout(buf):
            rc = fcli.main(["get", url, "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertTrue(data["ok"])
        self.assertEqual(len(data["episodes"]), 2)
        self.assertEqual(data["failed"], 0)
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["services", "--json", "--region", "AU"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertTrue(data)
        self.assertTrue(all("AU" in row["regions"] for row in data))
        self.assertIn("id", data[0])
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["doctor", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertIn("tools", data)
        self.assertIn("libraries", data)
        self.assertIn("key_layer", data)
        self.assertIn("cookies", data)

    def test_dropped_playlist_expands_to_urls_and_completion_lists_new_commands(self):
        import contextlib
        import io as _io
        from fta.gui import dnd
        from fta import cli as fcli
        pl = Path(self.tmp.name) / "drop.m3u8"
        pl.write_text("#EXTM3U\n#EXTINF:-1,One\nhttps://x.test/1\n"
                      "https://x.test/2\n\n", encoding="utf-8")
        self.assertEqual(dnd._read_dropped_many(str(pl)),
                         ["https://x.test/1", "https://x.test/2"])
        txt = Path(self.tmp.name) / "one.txt"
        txt.write_text("https://x.test/3\n", encoding="utf-8")
        self.assertEqual(dnd._read_dropped_many(str(txt)), ["https://x.test/3"])
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["completion", "bash"])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("history", out)
        self.assertIn("playlist", out)
        self.assertIn("--skip-existing", out)
        self.assertIn("--json", out)

    def test_cli_settings_commands(self):
        import contextlib
        import io as _io
        from fta import cli as fcli, config as cfg
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["settings", "list", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["max_concurrent"], cfg.DEFAULTS["max_concurrent"])

        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["settings", "set", "max_concurrent", "3"])
        self.assertEqual(rc, 0)
        self.assertEqual(cfg.settings()["max_concurrent"], 3)
        self.assertIsInstance(cfg.settings()["max_concurrent"], int)
        self.assertIn("max_concurrent = 3", buf.getvalue())

        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["settings", "set", "simple_mode", "off"])
        self.assertEqual(rc, 0)
        self.assertIs(cfg.settings()["simple_mode"], False)
        with contextlib.redirect_stdout(_io.StringIO()):
            rc = fcli.main(["settings", "set", "download_dir", "C:/tmp/fta"])
        self.assertEqual(rc, 0)
        self.assertEqual(cfg.settings()["download_dir"], "C:/tmp/fta")

        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["settings", "get", "max_concurrent"])
        self.assertEqual(rc, 0)
        self.assertEqual(buf.getvalue().strip(), "3")
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["settings", "get", "simple_mode"])
        self.assertEqual((rc, buf.getvalue().strip()), (0, "false"))

        with contextlib.redirect_stdout(_io.StringIO()):
            self.assertEqual(fcli.main(["settings", "get", "nope"]), 2)
            self.assertEqual(fcli.main(["settings", "set", "simple_mode", "maybe"]), 2)
        self.assertIs(cfg.settings()["simple_mode"], False)

    def test_cli_history_since_days_and_stats_filters(self):
        import contextlib
        import io as _io
        from datetime import datetime, timedelta
        from fta import cli as fcli, library
        now = datetime.now()
        recent = (now - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
        old = (now - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
        library.save_history_raw([
            {"at": "2026-12-24 10:00", "service": "abc", "title": "Old Blue",
             "url": "https://x/1", "files": ["C:/a.mp4"], "ok": True},
            {"at": "2026-12-24 11:00", "service": "abc", "title": "Mid Red",
             "url": "https://x/2", "files": [], "ok": False, "error": "boom"},
            {"at": "2026-12-24 12:00", "service": "netflix", "title": "New Blue",
             "url": "https://x/3", "files": ["C:/n.mp4"], "ok": True},
            {"at": recent, "service": "abc", "title": "Recent",
             "url": "https://x/4", "files": ["C:/r.mp4"], "ok": True},
            {"at": old, "service": "abc", "title": "Ancient",
             "url": "https://x/5", "files": ["C:/o.mp4"], "ok": True},
        ])
        names = [r["title"] for r in library.search_history(
            since="2026-12-24 11:30")]
        self.assertEqual(names, ["Recent", "New Blue"])
        self.assertEqual(
            [r["title"] for r in library.search_history(since="2026-12-25")],
            ["Recent"])
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["history", "--since", "2026-12-24 12:00", "--json"])
        self.assertEqual(rc, 0)
        got = {r["title"] for r in json.loads(buf.getvalue())}
        self.assertEqual(got, {"Recent", "New Blue"})

        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["history", "--since", "2026-12-24 12:00",
                            "--stats", "--json"])
        self.assertEqual(rc, 0)
        stj = json.loads(buf.getvalue())
        self.assertEqual(stj["total"], 2)

        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["history", "--days", "1", "--json"])
        self.assertEqual(rc, 0)
        recent_titles = [r["title"] for r in json.loads(buf.getvalue())]
        self.assertIn("Recent", recent_titles)
        self.assertNotIn("Ancient", recent_titles)

        with contextlib.redirect_stdout(_io.StringIO()):
            self.assertEqual(fcli.main(["history", "--since", "not-a-date"]), 2)
            self.assertEqual(fcli.main(["history", "--days", "-1"]), 2)

    def test_cli_log_tail_limits_redacts_and_missing(self):
        import contextlib
        import io as _io
        from fta import cli as fcli, config as cfg
        logs = cfg.logs_dir()
        logs.mkdir(parents=True, exist_ok=True)
        logp = logs / "fta.log"
        lines = ["line %d" % i for i in range(1, 7)] + [
            "token=topsecret123", "other token=alsosecret end"]
        logp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["log", "tail", "-n", "3"])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertNotIn("line 5", out)
        self.assertIn("line 6", out)
        self.assertIn("token=topsecret123", out)

        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["log", "tail", "-n", "2", "--redact"])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertNotIn("topsecret123", out)
        self.assertNotIn("alsosecret", out)
        self.assertIn("token=***", out)

        logp.unlink()
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["log", "tail"])
        self.assertEqual(rc, 0)
        self.assertIn("no log entries yet", buf.getvalue())

    def test_cli_services_search_and_watch_check_target(self):
        import contextlib
        import io as _io
        from fta import cli as fcli, watch
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["services", "--search", "netflix", "--json"])
        self.assertEqual(rc, 0)
        rows = json.loads(buf.getvalue())
        self.assertTrue(rows)
        for row in rows:
            self.assertIn("netflix", json.dumps(row).lower())
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["services", "--search", "no-such-service-zzz"])
        self.assertEqual(rc, 0)
        self.assertIn("0 services", buf.getvalue())

        buf = _io.StringIO()
        with mock.patch.object(watch, "check", return_value={
                "ok": True, "item": "Show", "new": 0}) as chk, \
                mock.patch.object(watch, "check_all") as chk_all, \
                contextlib.redirect_stdout(buf):
            rc = fcli.main(["watch", "check", "abc123"])
        self.assertEqual(rc, 0)
        self.assertEqual(chk.call_args[0][0], "abc123")
        chk_all.assert_not_called()
        self.assertIn("checked 1 watch item(s)", buf.getvalue())

        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["watch", "check", "missing-id"])
        self.assertEqual(rc, 1)
        self.assertIn("no watch item missing-id", buf.getvalue())

    def test_cli_batch_dry_run_and_powershell_completion(self):
        import contextlib
        import io as _io
        from fta import cli as fcli, library
        root = Path(self.tmp.name) / "libdry"
        root.mkdir()
        have = self._media(root, "have.mp4")
        library.save_history_raw([
            {"title": "One", "url": "https://x.test/one", "files": [str(have)],
             "ok": True},
        ])
        pl = Path(self.tmp.name) / "dry.m3u8"
        pl.write_text("#EXTM3U\nhttps://x.test/one\nhttps://x.test/two\n",
                      encoding="utf-8")
        buf = _io.StringIO()
        with mock.patch.object(pipeline, "resolve",
                               side_effect=AssertionError("resolved")), \
                mock.patch.object(pipeline, "download",
                                  side_effect=AssertionError("downloaded")), \
                contextlib.redirect_stdout(buf):
            rc = fcli.main(["batch", str(pl), "--dry-run", "--skip-existing"])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("batch dry run: 2 URL(s), 1 would skip", out)
        self.assertIn("already downloaded, would skip", out)

        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["completion", "powershell"])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("Register-ArgumentCompleter -Native -CommandName fta", out)
        self.assertIn("--skip-existing", out)
        self.assertIn("--dry-run", out)
        self.assertIn("settings", out)
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["completion", "bash"])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        for flag in ("--search", "--since", "--days", "--dry-run"):
            self.assertIn(flag, out)

    def test_gui_export_list_uses_only_visible_rows(self):
        import csv
        import contextlib
        import io as _io
        from types import SimpleNamespace
        from fta.gui import app as appmod

        class FakeLabel:
            def __init__(self):
                self.text = ""
            def configure(self, **kw):
                self.text = kw.get("text", self.text)

        class FakeTree:
            def get_children(self):
                return ("r0", "r1")

        recs = {
            "r0": {"at": "2026-12-24 10:00", "service": "abc",
                   "service_name": "ABC", "title": "Shown One",
                   "url": "https://x/1", "files": ["C:/a.mp4"], "ok": True},
            "r1": {"at": "2026-12-24 11:00", "service": "abc",
                   "service_name": "ABC", "title": "Shown Two",
                   "url": "https://x/2", "files": ["C:/b.mp4"], "ok": True},
            "r2": {"at": "2026-12-24 12:00", "service": "abc",
                   "service_name": "ABC", "title": "Hidden Row",
                   "url": "https://x/3", "files": ["C:/c.mp4"], "ok": True},
        }
        fake = SimpleNamespace(
            root=object(), lib=FakeTree(), _lib_rows=recs,
            status_lbl=FakeLabel())
        out = Path(self.tmp.name) / "visible.csv"
        buf = _io.StringIO()
        with mock.patch.object(appmod.filedialog, "asksaveasfilename",
                               return_value=str(out)), \
                mock.patch("tkinter.messagebox.askyesno", return_value=True), \
                contextlib.redirect_stdout(buf):
            appmod.FtaApp.on_lib_export(fake)
        with open(out, encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual([r["title"] for r in rows], ["Shown One", "Shown Two"])
        self.assertNotIn("Hidden Row", out.read_text(encoding="utf-8-sig"))
        self.assertEqual(fake.status_lbl.text,
                         "exported 2 history row(s) to visible.csv")


class AuditFollowupTests(TempHome):
    """Second audit round: CLI parity, malformed state, engine and backup edge cases."""

    def test_cli_get_audio_only_inherits_setting(self):
        import contextlib
        from fta import cli as fcli
        plan = MediaPlan(title="Opts", service="netflix", service_name="Netflix",
                         page_url="https://www.netflix.com/title/1",
                         streams=[StreamVariant("https://cdn/a.mp4", kind="mp4")])
        calls = []

        def fake_dl(plan, **kw):
            calls.append(kw)
            return {"ok": True, "files": ["C:/o.mp4"]}

        with mock.patch.object(pipeline, "resolve", return_value=plan), \
                mock.patch.object(pipeline, "download", side_effect=fake_dl), \
                contextlib.redirect_stdout(io.StringIO()):
            rc = fcli.main(["get", "https://www.netflix.com/title/1"])
        self.assertEqual(rc, 0)
        self.assertIsNone(calls[0]["audio_only"])
        calls.clear()
        with mock.patch.object(pipeline, "resolve", return_value=plan), \
                mock.patch.object(pipeline, "download", side_effect=fake_dl), \
                contextlib.redirect_stdout(io.StringIO()):
            rc = fcli.main(["get", "https://www.netflix.com/title/1", "--audio"])
        self.assertEqual(rc, 0)
        self.assertIs(calls[0]["audio_only"], True)

    def test_history_newest_last_csv_with_json_and_invalid_utf8(self):
        import contextlib
        from fta import cli as fcli, library
        library.save_history_raw([
            {"at": "2026-12-24 10:00", "service": "abc", "title": "Old",
             "url": "https://x/1", "files": ["C:/old.mp4"], "ok": True},
            {"at": "2026-12-24 12:00", "service": "abc", "title": "New",
             "url": "https://x/2", "files": ["C:/new.mp4"], "ok": True},
        ])
        st = library.history_stats([
            {"at": "2026-12-24 12:00", "service": "abc"},
            {"at": "2026-12-24 10:00", "service": "abc"},
        ])
        self.assertEqual(st["last"], "2026-12-24 12:00")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["history", "--stats"])
        self.assertEqual(rc, 0)
        self.assertIn("last download: 2026-12-24 12:00", buf.getvalue())

        csv_out = Path(self.tmp.name) / "hist.csv"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["history", "--json", "--csv", str(csv_out)])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(buf.getvalue())[0]["title"], "New")
        text = csv_out.read_text(encoding="utf-8-sig")
        self.assertIn("Old", text)
        self.assertIn("New", text)

        hp = library.history_path()
        hp.parent.mkdir(parents=True, exist_ok=True)
        hp.write_bytes(
            b'{"title":"bad\xff","files":[],"at":"2026-12-24 13:00"}\n')
        rows = library.load_history_raw()
        self.assertEqual(len(rows), 1)
        self.assertIn("bad", rows[0]["title"])

    def test_license_list_skips_non_dict_and_quotes_content_id(self):
        import contextlib
        from fta import cli as fcli, licenses
        uf = licenses.user_file()
        uf.parent.mkdir(parents=True, exist_ok=True)
        uf.write_text(json.dumps({
            "broken": "not-a-dict",
            "svc-a": {"url": "https://lic.example/{content_id}"},
        }), encoding="utf-8")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["license", "list"])
        self.assertEqual(rc, 0)
        self.assertIn("https://lic.example/{content_id}", buf.getvalue())
        plan = MediaPlan(service="svc-a", title="T",
                         streams=[StreamVariant("https://x", kind="dash",
                                                drm="widevine")],
                         extra={"content_id": "A B/C?D&E"})
        lic = licenses.for_plan(plan)
        self.assertEqual(lic["url"],
                         "https://lic.example/A%20B%2FC%3FD%26E")

    def test_batch_empty_files_and_episode_skip_existing(self):
        import contextlib
        from fta import cli as fcli, library
        root = Path(self.tmp.name) / "libbatch"
        root.mkdir()
        have_ep2 = root / "ep2.mp4"
        have_ep2.write_bytes(b"ep2")
        library.save_history_raw([
            {"title": "Show E2", "url": "https://x.test/ep2",
             "files": [str(have_ep2)], "ok": True},
        ])
        listing = Path(self.tmp.name) / "show.txt"
        listing.write_text("https://x.test/show\n", encoding="utf-8")
        show = MediaPlan(title="Show", page_url="https://x.test/show",
                         streams=[], extra={"episodes": [
                             {"title": "E1", "url": "https://x.test/ep1"},
                             {"title": "E2", "url": "https://x.test/ep2"}]})
        calls = []

        def fake_resolve(url, log=None):
            if url == "https://x.test/show":
                return show
            return MediaPlan(title=url, page_url=url, streams=[
                StreamVariant(url, kind="mp4")])

        def fake_dl(plan, **kw):
            calls.append(plan.page_url)
            return {"ok": True, "files": [str(root / "ep1.mp4")]}

        buf = io.StringIO()
        with mock.patch.object(pipeline, "resolve", side_effect=fake_resolve), \
                mock.patch.object(pipeline, "download", side_effect=fake_dl), \
                contextlib.redirect_stdout(buf):
            rc = fcli.main(["batch", str(listing), "--skip-existing"])
        self.assertEqual(rc, 0)
        self.assertEqual(calls, ["https://x.test/ep1"])
        out = buf.getvalue()
        self.assertIn("ep 2/2 skipped", out)
        self.assertIn("batch done: 1 ok, 0 failed, 1 skipped", out)

        empty_list = Path(self.tmp.name) / "empty.txt"
        empty_list.write_text("https://x.test/empty\n", encoding="utf-8")

        def empty_resolve(url, log=None):
            return MediaPlan(title="Empty", page_url=url, streams=[
                StreamVariant(url, kind="mp4")])

        buf = io.StringIO()
        with mock.patch.object(pipeline, "resolve", side_effect=empty_resolve), \
                mock.patch.object(pipeline, "download",
                                  return_value={"ok": True, "files": []}), \
                contextlib.redirect_stdout(buf):
            rc = fcli.main(["batch", str(empty_list)])
        self.assertEqual(rc, 1)
        self.assertIn("batch done: 0 ok, 1 failed", buf.getvalue())

    def test_cli_relay_bench_action(self):
        import contextlib
        from fta import cli as fcli, relay
        with mock.patch.object(relay, "load_relays", return_value=[]), \
                mock.patch.object(relay, "benchmark_relays", return_value=[{
                    "id": "r1", "region": "GB", "country": "GB",
                    "latency": 1.25, "url": "http://u:p@h:1", "ok": True,
                }]) as bench:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = fcli.main(["relay", "bench"])
        self.assertEqual(rc, 0)
        self.assertEqual(bench.call_count, 1)
        self.assertIn("r1", buf.getvalue())
        self.assertIn("1.25s", buf.getvalue())

    def test_duplicate_locked_media_keeps_sidecar_and_history(self):
        from fta import library
        root = Path(self.tmp.name) / "duplock"
        root.mkdir()
        a = root / "a.mp4"
        b = root / "b.mp4"
        a.write_bytes(b"same")
        b.write_bytes(b"same")
        h = hashlib.sha256(b"same").hexdigest()
        for p in (a, b):
            Path(str(p) + ".fta.json").write_text(json.dumps({
                "files": [{"file": p.name, "sha256": h}]}), encoding="utf-8")
        library.save_history_raw([{"title": "Dup", "files": [str(a), str(b)]}])
        real_unlink = Path.unlink

        def locked_media(self):
            if self.suffix.lower() == ".mp4":
                raise OSError("media locked")
            return real_unlink(self)

        with mock.patch.object(Path, "unlink", locked_media):
            res = library.remove_duplicates(root=str(root))
        self.assertEqual(res["removed"], [])
        self.assertTrue(a.is_file() and b.is_file())
        self.assertTrue(Path(str(a) + ".fta.json").is_file())
        self.assertTrue(Path(str(b) + ".fta.json").is_file())
        files = [f for r in library.load_history_raw()
                 for f in (r.get("files") or [])]
        self.assertEqual(sorted(files), sorted([str(a), str(b)]))

    def test_backup_restores_windows_backslash_entries(self):
        import zipfile
        from fta import backup
        zp = Path(self.tmp.name) / "win.zip"
        with zipfile.ZipFile(zp, "w") as z:
            z.writestr("manifest.json", "{}")
            z.writestr("config/settings.json", '{"max_concurrent": 4}')
            z.writestr("data/history.jsonl", '{"title": "T"}\n')
            z.writestr("other/ignored.txt", "x")
        real_zip = zipfile.ZipFile

        class BackslashZip:
            def __init__(self, path):
                self.z = real_zip(path)
                self.map = {n.replace("/", "\\"): n
                            for n in self.z.namelist()}

            def __enter__(self):
                self.z.__enter__()
                return self

            def __exit__(self, *a):
                return self.z.__exit__(*a)

            def namelist(self):
                return list(self.map)

            def getinfo(self, name):
                return self.z.getinfo(self.map.get(name, name))

            def read(self, name):
                return self.z.read(self.map.get(name, name))

        with mock.patch.object(backup.zipfile, "ZipFile", BackslashZip):
            dry = backup.restore_backup(zp, dry_run=True)
            self.assertEqual(len(dry["restored"]), 2)
            self.assertIn("other\\ignored.txt", dry["skipped"])
            res = backup.restore_backup(zp)
        self.assertEqual(len(res["restored"]), 2)
        self.assertEqual(
            (config.config_dir() / "settings.json").read_text(encoding="utf-8"),
            '{"max_concurrent": 4}')
        self.assertEqual(
            (config.data_dir() / "history.jsonl").read_text(encoding="utf-8"),
            '{"title": "T"}\n')

    def test_library_repair_bad_duration_and_organize_sidecar_collision(self):
        from fta import library
        root = Path(self.tmp.name) / "repairbad"
        root.mkdir()
        missing = root / "old.mp4"
        new = root / "new.mp4"
        library.save_history_raw([{
            "title": "T", "url": "https://x.test/v", "files": [str(missing)],
            "duration": "not-a-number", "ok": True,
        }])

        def dl(url, outdir):
            new.write_bytes(b"fresh")
            return {"ok": True, "files": [str(new)]}

        res = library.repair(root=root, downloader=dl)
        self.assertEqual(res["repaired"], 1)

        org = Path(self.tmp.name) / "orgcollide"
        org.mkdir()
        media = org / "Show S01E02 - Ep.mp4"
        media.write_bytes(b"video")
        src_side = Path(str(media) + ".fta.json")
        src_side.write_text(json.dumps({
            "title": "Show S01E02 - Ep", "page_url": "https://x.test/v",
            "files": [],
        }), encoding="utf-8")
        dst_media = org / "Show" / "Season 01" / "Show S01E02 - Ep.mp4"
        dst_side = Path(str(dst_media) + ".fta.json")
        dst_side.parent.mkdir(parents=True)
        dst_side.write_text("OLD", encoding="utf-8")
        out = library.organize(layout="plex", root=str(org))
        self.assertEqual(out["moved"], 1)
        self.assertTrue(dst_media.is_file())
        self.assertTrue(src_side.is_file())
        self.assertEqual(dst_side.read_text(encoding="utf-8"), "OLD")
        self.assertTrue(any(s.get("reason") == "sidecar target exists"
                            and s.get("file") == str(src_side)
                            for s in out["skipped"]))

    def test_freeproxy_malformed_cache_entries_tolerated(self):
        from fta import freeproxy
        freeproxy.cache_path().parent.mkdir(parents=True, exist_ok=True)
        freeproxy.cache_path().write_text(json.dumps({
            "GB": "not-a-dict",
            "US": {"checked": "bad", "proxies": "nope"},
            "NZ": {"checked": [], "proxies": [
                None, {"url": "http://198.51.100.10:80"}]},
        }), encoding="utf-8")
        self.assertEqual(freeproxy.prune_expired(0), 1)
        entry, rows = freeproxy._get_code_entries("GB")
        self.assertEqual((entry, rows), ({}, []))
        _entry, rows = freeproxy._get_code_entries("US")
        self.assertEqual(rows, [])
        with mock.patch.object(freeproxy, "discover", return_value={}):
            self.assertIsNone(freeproxy.pick(["NZ"]))
            self.assertIsNone(freeproxy.pick(["GB"]))

    def test_discovery_corrupt_cache_and_string_genres(self):
        from fta import discovery
        config.data_dir().mkdir(parents=True, exist_ok=True)
        discovery._save_cache({"q": "not-a-list"})
        payload = json.dumps([{"show": {
            "id": 1, "name": "X", "genres": "Comedy"}}])
        with mock.patch("fta.net.fetch_text", return_value=payload) as fetch:
            rows = discovery.search_shows("q")
        self.assertTrue(fetch.called)
        self.assertEqual(rows[0]["genres"], [])
        discovery._save_cache({"q": ["bad", {"name": "Cached",
                                             "genres": ["Drama"]}]})
        with mock.patch("fta.net.fetch_text",
                        side_effect=AssertionError("should use cache")):
            rows2 = discovery.search_shows("q")
        self.assertEqual(rows2, [{"name": "Cached", "genres": ["Drama"]}])
        res = discovery.discover("q", fetch_shows=lambda q: "bad")
        self.assertEqual(res["shows"], [])

    def test_cli_malformed_watch_dvr_lists_and_probe_episodes(self):
        import contextlib
        from fta import cli as fcli, watch, dvr
        wp = watch.store_path()
        wp.parent.mkdir(parents=True, exist_ok=True)
        wp.write_text(json.dumps([
            {"id": "w1", "title": None, "url": None, "episodes": "bad"},
            {"id": "w2", "title": 1234, "url": ["x"], "episodes": []},
        ]), encoding="utf-8")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["watch", "list"])
        self.assertEqual(rc, 0)
        self.assertIn("w1", buf.getvalue())

        dp = dvr.store_path()
        dp.parent.mkdir(parents=True, exist_ok=True)
        dp.write_text(json.dumps([
            {"id": "d1", "url": "https://x.test/d1", "title": None,
             "start_at": "not-a-number", "duration": "bad",
             "status": "scheduled"},
            {"id": "d2", "url": "https://x.test/d2", "title": 5,
             "start_at": {}, "duration": None, "status": None},
        ]), encoding="utf-8")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["dvr", "list"])
        self.assertEqual(rc, 0)
        self.assertIn("d1", buf.getvalue())

        plan = MediaPlan(title="Ep", streams=[
            StreamVariant("https://x/s.mp4", kind="mp4")],
            extra={"episodes": [{"title": "no url"}, None, 123]})
        buf = io.StringIO()
        with mock.patch.object(pipeline, "resolve", return_value=plan), \
                contextlib.redirect_stdout(buf):
            rc = fcli.main(["probe", "https://x.test/ep"])
        self.assertEqual(rc, 0)
        self.assertIn("episodes: 3", buf.getvalue())

    def test_engine_parse_malformed_timeout_and_prefix_collision(self):
        p = engines.parse_ytdlp_info({
            "title": None,
            "formats": [
                "bad", None,
                {"url": "https://x/a.mp4", "protocol": "https",
                 "ext": "mp4", "height": "1080", "format_id": 7},
            ],
            "subtitles": {"en": [{"url": "https://x/s.vtt"}, "x"],
                          "fr": "bad"},
            "thumbnail": 5,
        }, "")
        self.assertEqual(p.title, "")
        self.assertEqual(len(p.streams), 1)
        self.assertEqual(p.streams[0].quality, "")
        self.assertEqual(p.streams[0].note, "7")
        self.assertEqual(p.subtitles, ["https://x/s.vtt"])
        self.assertEqual(p.poster, "5")

        class SlowLines:
            def __iter__(self):
                return self

            def __next__(self):
                time.sleep(1)
                raise StopIteration

        class HungProc:
            returncode = 0

            def __init__(self):
                self.stdout = SlowLines()

            def wait(self, timeout=None):
                return 0

            def kill(self):
                pass

        out = Path(self.tmp.name) / "hung"
        out.mkdir()
        with mock.patch.object(engines, "ytdlp_path", return_value="y.exe"), \
                mock.patch.object(engines, "_run",
                                  side_effect=lambda cmd, **k: HungProc()), \
                mock.patch.object(engines, "_kill_tree") as kill:
            with self.assertRaises(engines.DownloadError) as cm:
                engines.ytdlp_download("https://x/y", out, timeout=0.1)
        self.assertIn("timed out", str(cm.exception))
        kill.assert_called_once()
        with mock.patch.object(engines, "find_tool", return_value="N.exe"), \
                mock.patch.object(engines, "_run",
                                  side_effect=lambda cmd, **k: HungProc()), \
                mock.patch.object(engines, "_kill_tree") as kill2:
            with self.assertRaises(engines.DownloadError) as cm:
                engines.nm3u8dl_download("https://x/y.m3u8", out, "v",
                                         timeout=0.1)
        self.assertIn("timed out", str(cm.exception))
        kill2.assert_called_once()

        nmdir = Path(self.tmp.name) / "prefix"
        nmdir.mkdir()
        (nmdir / "Ep 10.mp4").write_bytes(b"old")

        class ShortProc:
            returncode = 0

            def __init__(self):
                self.stdout = iter([])

            def wait(self, timeout=None):
                return 0

        def fake_run(cmd, **k):
            (nmdir / "Ep 10.mp4").write_bytes(b"changed new contents")
            return ShortProc()

        with mock.patch.object(engines, "find_tool", return_value="N.exe"), \
                mock.patch.object(engines, "_run", side_effect=fake_run):
            with self.assertRaises(engines.DownloadError):
                engines.nm3u8dl_download("https://x/y.m3u8", nmdir, "Ep 1")

    def test_utf8_out_wrapper_is_idempotent(self):
        from fta import cli as fcli
        orig = sys.stdout
        raw = io.BytesIO()
        outer = io.TextIOWrapper(raw, encoding="ascii")
        try:
            sys.stdout = outer
            fcli._utf8_out()
            first = sys.stdout
            fcli._utf8_out()
            self.assertIs(sys.stdout, first)
            print("snowman \u2603")
            sys.stdout.flush()
            self.assertIn("snowman \u2603".encode("utf-8"), raw.getvalue())
        finally:
            sys.stdout = orig


class RelayPrivacyTests(TempHome):
    """Relay request tracing: no cookies/auth headers to free relays, TLS on."""

    def setUp(self):
        super().setUp()
        os.environ.pop("FTA_PROXY", None)
        config.save_settings({"use_free_relays": False})
        from fta import freeproxy
        freeproxy.save_cache({"GB": {"checked": time.time(), "proxies": [
            {"url": "http://203.0.113.10:80", "country": "GB", "latency": 0.5}]}})

    def tearDown(self):
        os.environ.pop("FTA_PROXY", None)
        super().tearDown()

    def _fake_proxy_requests(self, captured):
        class Resp:
            status_code = 200
            url = "https://www.cbc.ca/x"
            content = b"ok"

            def iter_content(self, chunk_size=65536):
                yield b"ok"

            def close(self):
                pass

        class FakeRequests:
            @staticmethod
            def request(method, url, **kw):
                captured.update(kw)
                captured["url"] = url
                return Resp()

        return FakeRequests

    def test_free_relay_strips_login_cookies_and_auth_headers(self):
        from fta import net
        cookie = Path(self.tmp.name) / "cookies.txt"
        cookie.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        cap = {}
        with mock.patch("fta.relay.resolve_proxy_for_url",
                        return_value=("free", "http://203.0.113.10:80")), \
                mock.patch.object(net, "_proxy_libs",
                                  return_value=self._fake_proxy_requests(cap)):
            raw = net.fetch_bytes(
                "https://www.cbc.ca/x",
                headers={"Cookie": "sid=secret", "Authorization": "Bearer tok",
                         "X-Api-Key": "key", "X-Token": "custom",
                         "X-Plex-Token": "plex", "Referer": "https://www.cbc.ca/"},
                cookie_file=str(cookie))
        self.assertEqual(raw, b"ok")
        hs = {k.lower(): v for k, v in cap["headers"].items()}
        self.assertNotIn("cookie", hs)
        self.assertNotIn("authorization", hs)
        self.assertNotIn("x-api-key", hs)
        self.assertNotIn("x-token", hs)
        self.assertNotIn("x-plex-token", hs)
        self.assertEqual(hs.get("referer"), "https://www.cbc.ca/")
        self.assertIs(cap.get("verify"), True)
        self.assertNotIn("cookies", cap)

    def test_free_route_trust_is_carried_not_read_from_cache(self):
        from fta import net, relay
        self.assertTrue(relay.is_free_proxy_url("http://203.0.113.10:80"))
        # Route says free, but the cache no longer has it: still untrusted.
        from fta import freeproxy
        freeproxy.save_cache({})
        self.assertFalse(relay.is_free_proxy_url("http://203.0.113.10:80"))
        cap = {}
        with mock.patch("fta.relay.resolve_proxy_for_url",
                        return_value=("free", "http://203.0.113.10:80")), \
                mock.patch.object(net, "_proxy_libs",
                                  return_value=self._fake_proxy_requests(cap)):
            raw = net.fetch_bytes("https://www.cbc.ca/x",
                                  headers={"Cookie": "sid=secret",
                                           "Authorization": "Bearer tok"})
        self.assertEqual(raw, b"ok")
        hs = {k.lower(): v for k, v in cap["headers"].items()}
        self.assertNotIn("cookie", hs)
        self.assertNotIn("authorization", hs)

    def test_user_route_from_explicit_relay_is_trusted(self):
        from fta import net
        cap = {}
        with mock.patch("fta.relay.resolve_proxy_for_url",
                        return_value=("user", "http://u:p@192.0.2.10:8899")), \
                mock.patch.object(net, "_proxy_libs",
                                  return_value=self._fake_proxy_requests(cap)):
            net.fetch_bytes("https://www.cbc.ca/x",
                            headers={"Cookie": "sid=secret",
                                     "Authorization": "Bearer tok"})
        hs = {k.lower(): v for k, v in cap["headers"].items()}
        self.assertEqual(hs.get("cookie"), "sid=secret")
        self.assertEqual(hs.get("authorization"), "Bearer tok")

    def test_unknown_proxy_in_plan_extra_stays_untrusted_after_cache_change(self):
        from fta import freeproxy, pipeline, relay
        cookie = Path(self.tmp.name) / "cookies.txt"
        cookie.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        freeproxy.save_cache({"GB": {"checked": time.time(), "proxies": [
            {"url": "http://203.0.113.10:80", "country": "GB", "latency": 0.5}]}})
        config.save_settings({"use_free_relays": True})
        with mock.patch.object(freeproxy, "pick", return_value="http://203.0.113.10:80"):
            route = relay.route_proxy("bbc-iplayer")
        self.assertEqual(route.kind, "free")
        self.assertFalse(route.trusted)
        freeproxy.save_cache({})  # removed from cache before download
        self.assertFalse(relay.is_free_proxy_url("http://203.0.113.10:80"))
        plan = MediaPlan(service="bbc-iplayer", service_name="BBC iPlayer",
                         title="T", page_url="https://www.bbc.co.uk/iplayer/episode/x",
                         streams=[], engine="yt-dlp",
                         extra={"cookie_file": str(cookie), "proxy_route": route,
                                "ytdlp_url": "https://www.bbc.co.uk/iplayer/episode/x"})
        with mock.patch.object(engines, "ytdlp_download",
                               return_value=[str(Path(self.tmp.name) / "x.mp4")]) as dl:
            pipeline.download(plan, outdir=self.tmp.name, log=mock.Mock())
        self.assertIsNone(dl.call_args.kwargs.get("cookie_file"))
        passed = dl.call_args.kwargs.get("proxy")
        self.assertFalse(getattr(passed, "trusted", True))
        # Unknown/resolver-supplied plan.extra proxy is also untrusted.
        plan2 = MediaPlan(service="cbcgem", service_name="CBC Gem",
                          title="T", page_url="https://gem.cbc.ca/live/x",
                          streams=[], engine="yt-dlp",
                          extra={"cookie_file": str(cookie),
                                 "proxy": "http://203.0.113.9:8080",
                                 "ytdlp_url": "https://gem.cbc.ca/live/x"})
        with mock.patch.object(engines, "ytdlp_download",
                               return_value=[str(Path(self.tmp.name) / "y.mp4")]) as dl2:
            pipeline.download(plan2, outdir=self.tmp.name, log=mock.Mock())
        self.assertIsNone(dl2.call_args.kwargs.get("cookie_file"))
        p2 = dl2.call_args.kwargs.get("proxy")
        self.assertEqual(str(p2), "http://203.0.113.9:8080")
        self.assertFalse(getattr(p2, "trusted", True))

    def test_redirect_to_another_host_strips_credentials(self):
        from fta import net
        calls = []

        class Resp:
            def __init__(self, status, url, headers=None, body=b""):
                self.status_code = status
                self.url = url
                self.headers = headers or {}
                self.content = body

            def iter_content(self, chunk_size=65536):
                if self.content:
                    yield self.content

            def close(self):
                pass

        class FakeRequests:
            @staticmethod
            def request(method, url, **kw):
                calls.append((url, {k.lower(): v for k, v in (kw.get("headers") or {}).items()},
                              kw.get("verify")))
                if len(calls) == 1:
                    return Resp(302, url, {"Location": "https://other.example/x"})
                return Resp(200, url, {}, b"OK")

        with mock.patch("fta.relay.resolve_proxy_for_url",
                        return_value=("user", "http://u:p@192.0.2.10:8899")), \
                mock.patch.object(net, "_proxy_libs", return_value=FakeRequests):
            raw = net.fetch_bytes("https://www.cbc.ca/x",
                                  headers={"Cookie": "sid=secret",
                                           "Authorization": "Bearer tok",
                                           "Referer": "https://www.cbc.ca/"})
        self.assertEqual(raw, b"OK")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][1].get("cookie"), "sid=secret")
        self.assertIn("cookie", calls[0][1])
        self.assertNotIn("cookie", calls[1][1])
        self.assertNotIn("authorization", calls[1][1])
        self.assertIs(calls[0][2], True)
        self.assertIs(calls[1][2], True)

    def test_direct_redirect_handler_strips_credentials_on_host_change(self):
        import urllib.request
        from fta import net
        h = net._SafeRedirectHandler()
        req = urllib.request.Request("https://a.example/x",
                                     headers={"Cookie": "sid=secret",
                                              "Authorization": "Bearer tok"})
        new = h.redirect_request(req, None, 302, "Found", {"location": "https://b.example/x"},
                                 "https://b.example/x")
        self.assertIsNotNone(new)
        self.assertNotIn("Cookie", new.headers)
        self.assertNotIn("Authorization", new.headers)

    def test_allow_free_false_goes_direct_for_cookie_requests(self):
        from fta import net
        cm = mock.MagicMock()
        cm.__enter__.return_value.geturl.return_value = "https://www.cbc.ca/x"
        cm.__enter__.return_value.status = 200
        cm.__enter__.return_value.headers = {}
        cm.__enter__.return_value.read.return_value = b"DIRECT"
        opener = mock.MagicMock()
        opener.open.return_value = cm
        with mock.patch("fta.relay.resolve_proxy_for_url",
                        return_value=("free", "http://203.0.113.10:80")), \
                mock.patch.object(net, "_proxy_request",
                                  side_effect=AssertionError("free proxy used")), \
                mock.patch.object(net, "build_opener", return_value=opener):
            raw = net.fetch_bytes("https://www.cbc.ca/x",
                                  headers={"Cookie": "sid=secret"},
                                  allow_free=False)
        self.assertEqual(raw, b"DIRECT")
        req = opener.open.call_args[0][0]
        self.assertEqual(req.get_header("Cookie"), "sid=secret")

    def test_cookie_check_bypasses_free_relay(self):
        from fta import cookies
        cookies.import_text("cbcgem", "sessionid=abc; Path=/", domain="gem.cbc.ca")
        with mock.patch("fta.net.request_bytes",
                        return_value=("https://gem.cbc.ca/", 200, b"ok")) as rb:
            res = cookies.check("cbcgem")
        self.assertTrue(res["ok"])
        self.assertIs(rb.call_args.kwargs.get("allow_free"), False)

    def test_tls_is_always_verified(self):
        from fta import net
        cap = {}
        with mock.patch("fta.relay.resolve_proxy_for_url",
                        return_value=("user", "http://u:p@192.0.2.10:8899")), \
                mock.patch.object(net, "_proxy_libs",
                                  return_value=self._fake_proxy_requests(cap)):
            net.fetch_bytes("https://www.bbc.co.uk/x")
        self.assertIs(cap.get("verify"), True)
        self.assertFalse(hasattr(net, "_insecure_tls"))

    def test_proxy_fetch_text_and_free_probe_verify_tls(self):
        import ssl
        from fta import net, freeproxy
        cap = {}

        class Resp:
            text = "ip=192.0.2.10\nloc=GB\n"

        class FakeRequests:
            @staticmethod
            def get(url, **kw):
                cap.update(kw)
                return Resp()

        with mock.patch.object(net, "_proxy_libs", return_value=FakeRequests):
            self.assertEqual(net._proxy_fetch_text("https://x", "http://198.51.100.10:80"),
                             "ip=192.0.2.10\nloc=GB\n")
            self.assertIs(cap.get("verify"), True)
            cap.clear()
            res = freeproxy._test_proxy("http://198.51.100.10:80")
        self.assertEqual(res["country"], "GB")
        self.assertIs(cap.get("verify"), True)
        ctx = net._ssl_context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)

    def test_pipeline_download_drops_cookies_for_free_relay(self):
        from fta import pipeline, freeproxy
        config.save_settings({"use_free_relays": True})
        cookie = Path(self.tmp.name) / "cookies.txt"
        cookie.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        plan = MediaPlan(service="bbc-iplayer", service_name="BBC iPlayer",
                         title="T", page_url="https://www.bbc.co.uk/iplayer/episode/x",
                         streams=[], engine="yt-dlp",
                         extra={"cookie_file": str(cookie),
                                "ytdlp_url": "https://www.bbc.co.uk/iplayer/episode/x"})
        with mock.patch.object(freeproxy, "pick", return_value="http://203.0.113.10:80"), \
                mock.patch.object(engines, "ytdlp_download",
                                  return_value=[str(Path(self.tmp.name) / "x.mp4")]) as dl:
            pipeline.download(plan, outdir=self.tmp.name, log=mock.Mock())
        self.assertEqual(dl.call_args.kwargs.get("proxy"), "http://203.0.113.10:80")
        self.assertIsNone(dl.call_args.kwargs.get("cookie_file"))



    def test_license_exchange_strips_credentials_on_free_relay(self):
        from fta import keys, keyserver
        cookie = Path(self.tmp.name) / "cookies.txt"
        cookie.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        cap = {}
        with mock.patch("fta.relay.resolve_proxy_for_url",
                        return_value=("free", "http://203.0.113.10:80")), \
                mock.patch.object(keys, "cached_keys", return_value=[]), \
                mock.patch.object(keyserver, "generate", return_value=("sid", b"chal")), \
                mock.patch.object(keyserver, "extract",
                                  return_value=[{"kid": "00", "key": "11", "type": "CONTENT"}]), \
                mock.patch("fta.net._proxy_libs",
                           return_value=self._fake_proxy_requests(cap)):
            keyserver.fetch_keys_remote(
                "pssh", "https://license.cbc.ca/x", service="cbcgem",
                headers={"Cookie": "sid=secret", "X-Token": "license-token",
                         "X-Api-Key": "key", "Referer": "https://www.cbc.ca/"},
                cookie_file=str(cookie))
        self.assertIs(cap.get("verify"), True)
        hs = {k.lower(): v for k, v in cap["headers"].items()}
        self.assertNotIn("cookie", hs)
        self.assertNotIn("x-token", hs)
        self.assertNotIn("x-api-key", hs)
        self.assertNotIn("cookies", cap)
        self.assertEqual(hs.get("referer"), "https://www.cbc.ca/")

    def test_probe_strips_credentials_on_free_relay(self):
        from fta import keys
        cookie = Path(self.tmp.name) / "cookies.txt"
        cookie.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        cap = {}
        with mock.patch("fta.relay.resolve_proxy_for_url",
                        return_value=("free", "http://203.0.113.10:80")), \
                mock.patch("fta.net._proxy_libs",
                           return_value=self._fake_proxy_requests(cap)):
            keys.probe_protection("https://cdn.cbc.ca/x.m3u8",
                                  headers={"Cookie": "sid=secret",
                                           "X-Auth-Token": "auth-token"})
        hs = {k.lower(): v for k, v in cap["headers"].items()}
        self.assertNotIn("cookie", hs)
        self.assertNotIn("x-auth-token", hs)
        self.assertNotIn("cookies", cap)

    def test_ytdlp_download_keeps_credentials_off_free_relay(self):
        from fta import engines
        cookie = Path(self.tmp.name) / "cookies.txt"
        cookie.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        captured = {}

        class FakeProc:
            returncode = 0

            def __init__(self, cmd):
                captured["cmd"] = cmd
                self.stdout = iter([])

            def wait(self, timeout=None):
                return 0

            def kill(self):
                pass

        with mock.patch.object(engines, "ytdlp_path", return_value="yt-dlp"), \
                mock.patch.object(engines, "_run",
                                  side_effect=lambda cmd, **k: FakeProc(cmd)):
            engines.ytdlp_download(
                "https://x/y", Path(self.tmp.name), cookie_file=str(cookie),
                headers={"Cookie": "sid=secret", "Authorization": "Bearer tok",
                         "Referer": "https://x/"},
                proxy="http://203.0.113.10:80")
        cmd = captured["cmd"]
        joined = " ".join(cmd)
        self.assertIn("--proxy", cmd)
        self.assertNotIn("--cookies", cmd)
        self.assertNotIn("sid=secret", joined)
        self.assertNotIn("Bearer tok", joined)
        self.assertIn("Referer: https://x/", joined)
        self.assertNotIn("--no-check-certificates", cmd)

    def test_ytdlp_extract_and_playlist_drop_cookies_for_free_relay(self):
        from fta import engines
        cookie = Path(self.tmp.name) / "cookies.txt"
        cookie.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        captured = []

        class FakeProc:
            returncode = 0
            stdout = ""

            def __init__(self, cmd):
                captured.append(cmd)
                self.stdout = ""

            def communicate(self, timeout=None):
                if "--flat-playlist" in self.cmd:
                    return '{"title":"P","entries":[]}', ""
                return '{"title":"T","formats":[]}', ""

            @property
            def cmd(self):
                return captured[-1]

            def kill(self):
                pass

        with mock.patch.object(engines, "ytdlp_path", return_value="yt-dlp"), \
                mock.patch.object(engines, "_run",
                                  side_effect=lambda cmd, **k: FakeProc(cmd)):
            engines.ytdlp_extract("https://www.cbc.ca/x", cookie_file=str(cookie),
                                  proxy="http://203.0.113.10:80")
            engines.ytdlp_playlist_entries("https://www.cbc.ca/x",
                                           cookie_file=str(cookie),
                                           proxy="http://203.0.113.10:80")
        self.assertEqual(len(captured), 2)
        for cmd in captured:
            self.assertIn("--proxy", cmd)
            self.assertNotIn("--cookies", cmd)

    def test_nm3u8dl_keeps_auth_headers_off_free_relay(self):
        from fta import engines
        from fta.model import DownloadError
        captured = {}

        class FakeProc:
            returncode = 0

            def __init__(self, cmd):
                captured["cmd"] = cmd
                self.stdout = iter([])

            def wait(self, timeout=None):
                return 0

            def kill(self):
                pass

        with mock.patch.object(engines, "find_tool", return_value="N_m3u8DL-RE"), \
                mock.patch.object(engines, "_run",
                                  side_effect=lambda cmd, **k: FakeProc(cmd)):
            with self.assertRaises(DownloadError):
                engines.nm3u8dl_download(
                    "https://x/m.m3u8", Path(self.tmp.name), "v",
                    headers={"Cookie": "sid=secret", "Authorization": "Bearer tok",
                             "Referer": "https://x/"},
                    proxy="http://203.0.113.10:80")
        cmd = captured["cmd"]
        joined = " ".join(cmd)
        self.assertNotIn("sid=secret", joined)
        self.assertNotIn("Bearer tok", joined)
        self.assertIn("Referer: https://x/", joined)


class SimpleModeTests(TempHome):
    def test_defaults_include_simple_ui_keys(self):
        self.assertTrue(config.DEFAULTS.get("simple_mode"))
        self.assertFalse(config.DEFAULTS.get("onboarded"))
        self.assertFalse(config.DEFAULTS.get("start_minimized"))
        self.assertTrue(config.DEFAULTS.get("notify_flash"))
        self.assertEqual(config.DEFAULTS.get("ui_scale"), 1.0)

    def test_popular_tiles_and_signed_in_status(self):
        from fta.gui import simple
        svcs = simple.popular_services()
        self.assertGreaterEqual(len(svcs), 10)
        self.assertTrue(any(s.id == "7plus" for s in svcs))
        from fta import cookies
        seven = registry.get("7plus")
        self.assertEqual(simple.service_status(seven), "Ready")
        cookies.import_text("7plus", "session=abc", domain="7plus.com.au")
        self.assertEqual(simple.service_status(seven), "Signed in")
        self.assertEqual(simple.service_status(registry.get("tvnz")), "Sign in")
        from fta import tenplay_auth
        self.assertEqual(simple.service_status(registry.get("10play")), "Sign in")
        tenplay_auth.save_session({"accessToken": "a", "refreshToken": "r"})
        self.assertEqual(simple.service_status(registry.get("10play")), "Signed in")
        self.assertTrue(cookies.check("10play")["ok"])

    def test_friendly_error_maps_common_failures(self):
        from fta.gui import simple
        r = simple.friendly_error("HTTP 401 login required", "10 Play", "10play")
        self.assertEqual(r["action"], "signin")
        self.assertIn("sign in", r["message"].lower())
        self.assertIn("import session & retry", r["message"].lower())
        self.assertNotIn("import cookies & retry", r["message"].lower())
        self.assertEqual(r["service_id"], "10play")
        r_sbs = simple.friendly_error("HTTP 401 login required", "SBS", "sbs-ondemand")
        self.assertIn("import cookies & retry", r_sbs["message"].lower())
        r = simple.friendly_error("This video is not available in your region", "CBC Gem")
        self.assertEqual(r["action"], "region")
        r = simple.friendly_error("not a valid url", "FTA")
        self.assertIn("valid link", r["message"].lower())
        r = simple.friendly_error("connection timed out", "7plus")
        self.assertEqual(r["action"], "retry")
        self.assertIn("connection", r["message"].lower())
        self.assertEqual(simple.friendly_error("session timed out", "X")["action"],
                         "retry")
        self.assertEqual(simple.friendly_error(
            "Connection reset while loading account page", "X")["action"], "retry")
        self.assertEqual(simple.friendly_error("signed-in session required", 42)["action"],
                         "signin")
        r = simple.friendly_error("Widevine license failed", "Stan")
        self.assertEqual(r["action"], "none")
        self.assertIn("protected", r["message"].lower())
        r = simple.friendly_error("boom", "7plus")
        self.assertEqual(r["action"], "retry")

    def test_tenplay_import_uses_session_not_cookies(self):
        from fta.gui import simple
        with mock.patch("fta.tenplay_auth.import_browser_session",
                        return_value={"ok": True, "session": True}) as imp:
            res = simple.import_service_cookies("10play")
        self.assertTrue(res["ok"])
        imp.assert_called_once_with()

    def test_import_service_cookies_only_runs_when_called(self):
        from fta.gui import simple
        calls = []

        def fake_import(sid):
            calls.append(sid)
            return {"ok": True, "written": 1}

        self.assertEqual(calls, [])
        res = simple.import_service_cookies("10play", import_fn=fake_import)
        self.assertTrue(res["ok"])
        self.assertEqual(calls, ["10play"])

        def boom(sid):
            raise RuntimeError("browser locked")

        res2 = simple.import_service_cookies("10play", import_fn=boom)
        self.assertFalse(res2["ok"])
        self.assertIn("browser locked", res2["error"])

    def test_login_required_error_imports_service_and_retries_once(self):
        from types import SimpleNamespace
        from fta.gui import app as app_mod
        item = SimpleNamespace(service="10play", service_name="10 Play",
                               url="https://10play.com.au/live/x")
        added, statuses, hidden = [], [], []

        class FakeLabel:
            def configure(self, **kw):
                statuses.append(kw.get("text"))

        class FakeQ:
            def add(self, url):
                added.append(url)
                return object()

        fake = SimpleNamespace(root=object(), q=FakeQ(), status_lbl=FakeLabel(),
                               _last_error_item=item,
                               _hide_error=lambda: hidden.append(True))
        calls = []

        def fake_bg(win, work, done, interval=80):
            done(True, work())

        with mock.patch("fta.gui.dialogs._run_bg", side_effect=fake_bg), \
                mock.patch("fta.gui.simple.import_service_cookies",
                           side_effect=lambda sid: calls.append(sid) or
                           {"ok": True, "written": 2}):
            ret = app_mod.FtaApp._error_import_retry(fake)
        self.assertTrue(ret)
        self.assertEqual(calls, ["10play"])
        self.assertEqual(added, [item.url])
        self.assertEqual(len(added), 1)
        self.assertTrue(hidden)
        self.assertTrue(any("retrying once" in str(s) for s in statuses))

    def test_login_required_import_failure_does_not_retry(self):
        from types import SimpleNamespace
        from fta.gui import app as app_mod
        item = SimpleNamespace(service="10play", service_name="10 Play",
                               url="https://10play.com.au/live/x")
        added, statuses = [], []

        class FakeLabel:
            def configure(self, **kw):
                statuses.append(kw.get("text"))

        class FakeQ:
            def add(self, url):
                added.append(url)

        fake = SimpleNamespace(root=object(), q=FakeQ(), status_lbl=FakeLabel(),
                               _last_error_item=item,
                               _hide_error=lambda: None)

        def fake_bg(win, work, done, interval=80):
            done(True, work())

        with mock.patch("fta.gui.dialogs._run_bg", side_effect=fake_bg), \
                mock.patch("fta.gui.simple.import_service_cookies",
                           return_value={"ok": False, "error": "no cookies found"}), \
                mock.patch("tkinter.messagebox.showwarning") as warn:
            ret = app_mod.FtaApp._error_import_retry(fake)
        self.assertTrue(ret)
        self.assertEqual(added, [])
        warn.assert_called_once()
        self.assertTrue(any("failed" in str(s) for s in statuses))

    def test_desktop_shortcut_uses_com_shell_link(self):
        from fta.gui import simple
        desk = Path(self.tmp.name) / "Desktop"
        with mock.patch.object(simple, "_write_shortcut") as wr:
            res = simple.create_desktop_shortcut(desktop_dir=desk)
        self.assertTrue(res["ok"])
        self.assertTrue(res["path"].endswith("FTA - Media Downloader.lnk"))
        target, args, workdir = wr.call_args.args[1:4]
        self.assertIn("python", target.lower())
        self.assertIn("fta_app.py", args)
        self.assertEqual(workdir, str(config.code_dir()))
        self.assertFalse(any("powershell" in str(x).lower() for x in wr.call_args.args))
        with mock.patch.object(simple, "_write_shortcut", side_effect=OSError("Access denied")):
            res = simple.create_desktop_shortcut(desktop_dir=desk)
        self.assertFalse(res["ok"])
        self.assertIn("Access denied", res["error"])

    def test_desktop_shortcut_real_com(self):
        if os.name != "nt":
            self.skipTest("Windows only")
        from fta.gui import simple
        desk = Path(self.tmp.name) / "RealDesktop"
        res = simple.create_desktop_shortcut(desktop_dir=desk)
        self.assertTrue(res["ok"], res)
        p = Path(res["path"])
        self.assertTrue(p.is_file())
        self.assertGreater(p.stat().st_size, 100)
        self.assertEqual(p.read_bytes()[:4], b"L\x00\x00\x00")

    def test_dropped_url_and_text_files_are_read(self):
        from fta.gui import dnd
        d = Path(self.tmp.name)
        u = d / "link.url"
        u.write_text("[InternetShortcut]\nURL=https://example.com/watch/1\n",
                     encoding="utf-8")
        self.assertEqual(dnd._read_dropped(str(u)), "https://example.com/watch/1")
        t = d / "link.txt"
        t.write_text("https://example.com/watch/2\n", encoding="utf-8")
        self.assertEqual(dnd._read_dropped(str(t)), "https://example.com/watch/2")
        u16 = d / "utf16.url"
        u16.write_bytes("[InternetShortcut]\nURL=https://example.com/watch/3\n"
                        .encode("utf-16"))
        self.assertEqual(dnd._read_dropped(str(u16)), "https://example.com/watch/3")
        self.assertEqual(dnd._read_dropped(str(d / "x.mp4")), str(d / "x.mp4"))

    def test_frozen_paths_use_exe_dir_and_meipass(self):
        import sys as _sys
        from fta.gui import simple
        exe = Path(self.tmp.name) / "FTA.exe"
        # install_dir() resolves the executable path, which expands Windows
        # 8.3 short names (e.g. RUNNER~1) on CI runners.
        exe_dir = exe.resolve().parent
        mei = Path(self.tmp.name) / "mei"
        with mock.patch.object(_sys, "frozen", True, create=True), \
                mock.patch.object(_sys, "executable", str(exe)), \
                mock.patch.object(_sys, "_MEIPASS", str(mei), create=True), \
                mock.patch.dict(os.environ, {"FTA_HOME": ""}):
            self.assertEqual(config.install_dir(), exe_dir)
            self.assertEqual(config.code_dir(), mei)
            self.assertEqual(simple.pythonw_path(), str(exe))
            with mock.patch.object(simple, "_write_shortcut") as wr:
                res = simple.create_desktop_shortcut(desktop_dir=Path(self.tmp.name) / "D")
            self.assertTrue(res["ok"])
            target, args, workdir = wr.call_args.args[1:4]
            self.assertEqual(target, str(exe))
            self.assertEqual(args, "")
            self.assertEqual(workdir, str(exe_dir))

    def test_launcher_logs_and_shows_startup_error(self):
        import sys as _sys
        import fta_app
        from unittest import mock
        shown = []
        with mock.patch.dict(_sys.modules, {"fta.gui.app": mock.Mock(main=mock.Mock(side_effect=RuntimeError("forced startup boom")))}), \
                mock.patch.object(fta_app, "_show_startup_error", side_effect=shown.append):
            rc = fta_app.run()
        self.assertEqual(rc, 1)
        self.assertTrue(shown)
        self.assertIn("couldn't start", shown[0].lower())
        self.assertIn("forced startup boom", shown[0])
        log = Path(self.tmp.name) / "logs" / "startup-error.log"
        self.assertTrue(log.is_file())
        text = log.read_text(encoding="utf-8")
        self.assertIn("RuntimeError: forced startup boom", text)

    def test_notify_done_sound_and_flash(self):
        from fta import notify
        with mock.patch.object(notify, "play_done_sound", return_value=True), \
                mock.patch.object(notify, "flash_window", return_value=True):
            res = notify.notify_done(object())
        self.assertEqual(res, {"sound": True, "flash": True})
        self.assertFalse(notify.flash_window(None, force=True))


class HardeningBatchThreeTests(TempHome):
    """Resolver, network, browser, metadata and discovery fixes from the third audit."""

    def test_generic_and_au_meta_titles_and_entities(self):
        from fta.resolvers import au, generic
        self.assertEqual(
            generic._page_title(
                '<meta content="Schitt\'s Creek &amp; Co" property="og:title">'),
            "Schitt's Creek & Co")
        self.assertEqual(
            au._title_of('<meta content="Bob\'s Burgers" property="og:title">'),
            "Bob's Burgers")
        self.assertEqual(au._title_of('<title data-rh="true">Hello</title>',
                                      "fallback"), "Hello")
        page = ('<meta content="Schitt\'s Creek &amp; Co" property="og:title">'
                '<meta property="og:video" content="https://cdn/x.mp4?a=1&amp;b=2">')
        with MockNet({"example.com": page}):
            plan = generic.resolve_generic("https://example.com/watch")
        self.assertEqual(plan.title, "Schitt's Creek & Co")
        self.assertEqual(plan.streams[0].url, "https://cdn/x.mp4?a=1&b=2")
        page2 = '<script>var s="https://cdn/y.m3u8?a=1&amp;b=2";</script>'
        with MockNet({"example.com": page2}):
            plan2 = generic.resolve_generic("https://example.com/watch2")
        self.assertEqual(plan2.streams[0].url, "https://cdn/y.m3u8?a=1&b=2")

    def test_sbs_show_jsonld_array_and_clean_title(self):
        from fta.resolvers import au
        ld = json.dumps([{"@type": "TVSeries", "mainEntity": {
            "@type": "TVSeries", "containsSeason": {"episode": [
                {"@id": "https://www.sbs.com.au/ondemand/tv-series/foo/season-1/ep1/1",
                 "name": "Episode 1"}]}}}])
        page = ('<meta property="og:title" content="Watch Foo\'s Show | '
                'Stream free on SBS On Demand" />'
                '<script type="application/ld+json">%s</script>' % ld)
        with MockNet({"sbs.com.au": page}):
            plan = au.sbs("https://www.sbs.com.au/ondemand/tv-series/foo")
        self.assertEqual(plan.title, "Foo's Show")
        self.assertEqual(len(plan.extra["episodes"]), 1)
        self.assertEqual(plan.extra["episodes"][0]["title"], "Episode 1")

    def test_rnz_relative_feed_href_resolves(self):
        from fta.resolvers import nz
        page = '<a href="/podcasts/the-detail.rss?src=web">RSS</a>'
        feed = ('<rss><channel><item><title>Ep 1</title>'
                '<enclosure url="https://cdn/ep1.mp3"/></item></channel></rss>')
        with MockNet({"programmes/the-detail": page,
                      "podcasts/the-detail.rss": feed}):
            plan = nz.rnz("https://www.rnz.co.nz/programmes/the-detail")
        self.assertEqual(plan.extra["feed"],
                         "https://www.rnz.co.nz/podcasts/the-detail.rss?src=web")
        self.assertEqual(plan.streams[0].url, "https://cdn/ep1.mp3")

    def test_find_feed_url_autodiscovery_and_sitemap(self):
        from fta.resolvers import feeds
        self.assertEqual(feeds.find_feed_url(
            '<link type="application/rss+xml" href="/rss">',
            "https://x.test/page"), "https://x.test/rss")
        self.assertEqual(feeds.find_feed_url(
            '<link rel="alternate" type="application/atom+xml" href="/atom.xml">',
            "https://x.test/page"), "https://x.test/atom.xml")
        self.assertEqual(feeds.find_feed_url(
            '<a href="/sitemap.xml">map</a>', "https://x.test/page"), "")

    def test_pluto_exact_match_and_stitch_query_pairs(self):
        import urllib.parse
        from fta.resolvers import pluto
        chans = json.dumps([
            {"slug": "live", "name": "Live Channel", "stitched": {"urls": [
                {"type": "hls", "url": "https://cdn/live.m3u8"}]}},
            {"slug": "news-au", "name": "News AU", "stitched": {"urls": [
                {"type": "hls", "url": "https://cdn/news-au.m3u8"}]}},
            {"slug": "news", "name": "News", "stitched": {"urls": [
                {"type": "hls", "url": "https://cdn/news.m3u8"}]}},
        ])
        with MockNet({"api.pluto.tv": chans}):
            plan = pluto.pluto("https://pluto.tv/en/live-tv/news")
        self.assertEqual(plan.title, "News (live)")
        with MockNet({"api.pluto.tv": chans}):
            with self.assertRaises(ResolveError):
                pluto.pluto("https://pluto.tv/en/live-tv/does-not-exist")
        stitched = pluto._stitch_url(
            "https://cdn/x.m3u8?foo=1&foo=2&deviceType=")
        pairs = urllib.parse.parse_qsl(
            urllib.parse.urlsplit(stitched).query, keep_blank_values=True)
        self.assertEqual([v for k, v in pairs if k == "foo"], ["1", "2"])
        self.assertEqual(dict(pairs)["deviceType"], "web")

    def test_archive_percent_encoded_identifier_not_double_encoded(self):
        from fta.resolvers import archive
        meta = {"metadata": {"title": "My Item"}, "files": [
            {"name": "a.mp4", "format": "MPEG4", "size": "100"}]}
        with MockNet({"archive.org/metadata/My%20Item": json.dumps(meta)}):
            plan = archive.archive("https://archive.org/details/My%20Item")
        self.assertEqual(plan.streams[0].url,
                         "https://archive.org/download/My%20Item/a.mp4")

    def test_xumo_lineup_failure_is_best_effort(self):
        from fta import net as fnet
        from fta.resolvers import fast
        onnow = json.dumps({"id": "XM0ABC123XYZ", "channelId": 123})
        detail = json.dumps({"providers": [{"title": "FilmRise", "sources": [
            {"uri": "https://live-content.xumo.com/260/content/"
                    "XM0ABC123XYZ/22126011/master.m3u8", "width": 576}]}]})

        def fake_fetch(url, timeout=25, **kw):
            if "onnow.json" in url:
                return onnow
            if "/asset/XM0ABC123XYZ.json" in url:
                return detail
            raise OSError("no fixture " + url)

        with mock.patch.object(fast, "live_channels",
                               side_effect=OSError("lineup down")), \
                mock.patch.object(fnet, "fetch_text", side_effect=fake_fetch):
            plan = fast.xumo("https://www.xumo.tv/live/123")
        self.assertEqual(plan.title, "Xumo channel 123 (live)")
        self.assertIn("master.m3u8", plan.streams[0].url)

    def test_cbc_live_event_channel_url_roundtrip(self):
        from fta.resolvers import cbc_live
        data = {"props": {"pageProps": {"data": {"lineups": {"results": [
            {"items": [{"key": "41318", "url": "live-event/41318",
                        "title": "Information Morning",
                        "formattedIdMedia": "15625", "type": "Live"}]}]}}}}}
        with mock.patch.object(cbc_live, "_next_data", return_value=data), \
                mock.patch.object(cbc_live, "_media_url",
                                  return_value="https://cdn/x.m3u8"), \
                mock.patch.object(cbc_live, "_check_stream"):
            chans = cbc_live.live_channels()
            self.assertEqual(chans[0]["slug"], "live-event/41318")
            plan = cbc_live.cbc_live(
                "https://gem.cbc.ca/live/" + chans[0]["slug"])
        self.assertEqual(plan.title, "Information Morning (live)")

    def test_stan_bare_single_quoted_trailer_embed(self):
        page = ('<meta property="og:title" content="Watch Bump TV Show | Every '
                'Episode | Stan Originals" />'
                "<a href='https://www.youtube.com/embed/AbC123'>Season 5 - Trailer</a>")
        with MockNet({"stan.com.au": page}):
            plan = previews.stan_preview("https://www.stan.com.au/watch/bump")
        self.assertEqual(plan.title, "Bump - Season 5 - Trailer")
        self.assertEqual(plan.streams[0].url,
                         "https://www.youtube.com/watch?v=AbC123")

    def test_direct_redirect_strips_all_credential_headers(self):
        import urllib.request
        from fta import net
        h = net._SafeRedirectHandler()
        req = urllib.request.Request(
            "https://a.example/x",
            headers={"Cookie": "sid=secret", "X-Api-Key": "secret",
                     "X-Session": "s", "X-Keep": "1"})
        new = h.redirect_request(req, None, 302, "Found",
                                 {"location": "https://b.example/x"},
                                 "https://b.example/x")
        keys = ({k.lower() for k in new.headers}
                | {k.lower() for k in new.unredirected_hdrs})
        self.assertNotIn("cookie", keys)
        self.assertNotIn("x-api-key", keys)
        self.assertNotIn("x-session", keys)
        self.assertIn("x-keep", keys)

    def test_freeproxy_stale_entries_cleared_and_socks_failure_normalized(self):
        from fta import freeproxy
        freeproxy.save_cache({"GB": {
            "checked": time.time() - 9999,
            "proxies": [{"url": "http://dead:80", "country": "GB"}]}})
        with mock.patch.object(freeproxy, "collect_candidates",
                               return_value=["http://dead:80"]), \
                mock.patch.object(freeproxy, "_test_proxy", return_value=None):
            found = freeproxy.discover(["GB"])
        self.assertEqual(found, {"GB": []})
        self.assertEqual(freeproxy.pool("GB"), [])
        freeproxy.save_cache({"GB": {
            "checked": time.time(),
            "proxies": [{"url": "socks5://198.51.100.10:1080"}]}})
        freeproxy.report_failure("socks5h://198.51.100.10:1080")
        self.assertEqual(freeproxy.pool("GB"), [])

    def test_relay_aliases_dead_relays_and_stale_free_fallback(self):
        from fta import freeproxy, relay
        config.save_settings({"use_free_relays": False})
        relay.save_relays([{"id": "gb1", "region": "GB",
                            "url": "http://gb.example:8080"}])
        self.assertEqual(relay.route_proxy("bbc-iplayer").url,
                         "http://gb.example:8080")
        with mock.patch.object(relay, "benchmark_relay", return_value={
                "ok": True, "latency": 0.2, "country": "GB", "ip": ""}):
            rows = relay.benchmark_relays(region="UK")
            best = relay.pick_fastest("UK")
        self.assertEqual(rows[0]["id"], "gb1")
        self.assertEqual(best["id"], "gb1")
        relay.save_relays([{"id": "uk1", "region": "UK",
                            "url": "http://dead.example:8080", "healthy": False}])
        self.assertEqual(relay.healthy_relays(), [])
        self.assertEqual(relay.route_proxy("bbc-iplayer").url, "")
        freeproxy.save_cache({"GB": {
            "checked": time.time() - freeproxy.TTL - 100,
            "proxies": [{"url": "http://stale.example:1", "latency": 1.0}]}})
        self.assertIsNone(relay.pick_fastest("UK"))

    def test_read_body_malformed_and_incomplete_compressed(self):
        import gzip
        import http.client
        from fta import net

        class Resp:
            def __init__(self, chunks, headers):
                self.chunks = list(chunks)
                self.headers = headers

            def read(self, n=-1):
                if not self.chunks:
                    return b""
                item = self.chunks.pop(0)
                if isinstance(item, Exception):
                    raise item
                return item

        self.assertEqual(
            net._read_body(
                Resp([b"not gzip data"], {"Content-Encoding": "gzip"}), 100),
            b"not gzip data")
        prefix = b"prefix-" * 10
        first = gzip.compress(prefix)
        raw = net._read_body(Resp(
            [first, http.client.IncompleteRead(b"")],
            {"Content-Encoding": "gzip"}), 500)
        self.assertEqual(raw, prefix)

    def test_trusted_relay_rebuilds_path_cookie_on_same_origin_redirect(self):
        from fta import net, relay
        cookie = Path(self.tmp.name) / "cookies.txt"
        cookie.write_text(
            "# Netscape HTTP Cookie File\n"
            ".example.com\tTRUE\t/admin\tFALSE\t0\tsid\tsecret\n",
            encoding="utf-8")
        calls = []

        class Resp:
            def __init__(self, status, url, headers=None, body=b""):
                self.status_code = status
                self.url = url
                self.headers = headers or {}
                self.content = body

            def iter_content(self, chunk_size=65536):
                if self.content:
                    yield self.content

            def close(self):
                pass

        class FakeRequests:
            @staticmethod
            def request(method, url, **kw):
                calls.append((url, {k.lower(): v
                                    for k, v in (kw.get("headers") or {}).items()}))
                if len(calls) == 1:
                    return Resp(302, url, {"Location": "/public"})
                return Resp(200, url, {}, b"OK")

        route = relay.ProxyRoute("http://u:p@192.0.2.10:8899", "user",
                                 trusted=True)
        with mock.patch.object(net, "_proxy_libs", return_value=FakeRequests):
            raw = net.fetch_bytes("https://www.example.com/admin/x",
                                  route=route, cookie_file=str(cookie))
        self.assertEqual(raw, b"OK")
        self.assertEqual(calls[0][1].get("cookie"), "sid=secret")
        self.assertNotIn("cookie", calls[1][1])

    def test_browser_cookie_expiry_path_and_opera_locked_accumulate(self):
        import sqlite3
        from fta import browsers
        db = Path(self.tmp.name) / "cookies.sqlite"
        con = sqlite3.connect(str(db))
        con.execute("CREATE TABLE moz_cookies (host TEXT, name TEXT, value TEXT, "
                    "path TEXT, expiry INTEGER, isSecure INTEGER, isHttpOnly INTEGER)")
        now = int(time.time())
        for row in [
            (".netflix.com", "sid", "old", "/", now - 100, 0, 0),
            (".netflix.com", "sid", "root", "/", now + 1000, 1, 0),
            (".netflix.com", "sid", "portal", "/portal", now + 1000, 1, 0),
        ]:
            con.execute("INSERT INTO moz_cookies VALUES (?,?,?,?,?,?,?)", row)
        con.commit()
        con.close()
        rows = browsers.read_firefox_hosts(["netflix.com"], db_path=db)
        self.assertEqual([(r[2], r[3]) for r in rows],
                         [("root", "/"), ("portal", "/portal")])
        ff_rows = [(".netflix.com", "sid", "old", "/", True, now - 10),
                   (".netflix.com", "sid", "root", "/", True, 0),
                   (".netflix.com", "sid", "portal", "/portal", True, 0)]
        with mock.patch.object(browsers, "_firefox_dbs",
                               return_value=[("firefox", Path("x"))]), \
                mock.patch.object(browsers, "read_firefox_hosts",
                                  return_value=ff_rows):
            got = browsers.collect_for_service("netflix",
                                               browsers=["firefox"])
        self.assertEqual([(r[2], r[3]) for r in got["rows"]],
                         [("root", "/"), ("portal", "/portal")])
        root1 = Path(self.tmp.name) / "Opera Stable"
        root2 = Path(self.tmp.name) / "Opera GX Stable"
        root1.mkdir()
        root2.mkdir()
        seq = iter([2, 3])

        def fake_read(hosts, **kw):
            stats = kw.get("stats")
            if stats is not None:
                stats["v20"] = next(seq)
            return []

        with mock.patch.object(browsers, "_firefox_dbs", return_value=[]), \
                mock.patch.object(browsers, "_CHROMIUM_ROOTS",
                                  [("opera", root1), ("opera", root2)]), \
                mock.patch.object(browsers, "_chromium_dbs", return_value=[
                    ("opera", "Opera Stable", Path("db1"), root1),
                    ("opera", "Opera GX Stable", Path("db2"), root2)]), \
                mock.patch.object(browsers, "_chromium_master_key",
                                  return_value=None), \
                mock.patch.object(browsers, "read_chromium_hosts",
                                  side_effect=fake_read):
            got = browsers.collect_for_service("netflix",
                                               browsers=["opera"])
        self.assertEqual(got["locked"], {"opera": 5})

    def test_keyserver_empty_cache_entry_still_fetches(self):
        from fta import keys as keymod, keyserver
        keymod.put_cached_keys([], pssh="P1")
        with mock.patch.object(keyserver, "generate",
                               return_value=("S1", b"chal")) as gen, \
                mock.patch("fta.net.request_bytes",
                           return_value=("https://lic/x", 200, b"LIC")), \
                mock.patch.object(keyserver, "extract", return_value=[
                    {"kid": "aa", "key": "bb", "type": "CONTENT"}]) as ext:
            got = keyserver.fetch_keys_remote("P1", "https://lic/x")
        self.assertTrue(gen.called)
        self.assertTrue(ext.called)
        self.assertEqual(got, [{"kid": "aa", "key": "bb", "type": "CONTENT"}])

    def test_metadata_separators_years_and_episode_nfo_from_filename(self):
        from fta import metadata
        s = metadata.split_series_title("Show_S01E02_Title")
        self.assertEqual((s["show"], s["season"], s["episode"], s["after"]),
                         ("Show", 1, 2, "Title"))
        for title in ("Show.S01E02.Title", "Show (S01E02) Title"):
            s = metadata.split_series_title(title)
            self.assertEqual((s["show"], s["season"], s["episode"], s["after"]),
                             ("Show", 1, 2, "Title"))
        self.assertEqual(
            metadata.library_target_parts("Show (S01E02) Title", "plex"),
            (["Show", "Season 01"], "Show S01E02 - Title"))
        for title, expected in (("2001: A Space Odyssey", "2001 A Space Odyssey"),
                                ("Blade Runner 2049", "Blade Runner 2049")):
            s = metadata.split_series_title(title)
            self.assertEqual(s["show"], expected)
            self.assertIsNone(s["year"])
        s = metadata.split_series_title("Some Film (2020)")
        self.assertEqual((s["show"], s["year"]), ("Some Film", 2020))
        plan = MediaPlan(service="svc", service_name="Service",
                         title="My Show", page_url="https://x/w")
        f = Path(self.tmp.name) / "My Show S01E02 - Pilot.mp4"
        f.write_bytes(b"x")
        nfo = metadata.write_library_nfos([str(f)], plan)
        xml = Path(nfo[0]).read_text(encoding="utf-8")
        self.assertIn("<showtitle>My Show</showtitle>", xml)
        self.assertIn("<title>Pilot</title>", xml)
        self.assertIn("<season>1</season>", xml)
        self.assertIn("<episode>2</episode>", xml)

    def test_discovery_networks_search_encoding_and_duplicate_files(self):
        from fta import discovery, library
        self.assertEqual(discovery.search_url_for("tubi", "AC/DC"),
                         "https://tubitv.com/search/AC%2FDC")
        cases = [("Seven Network", "AU", "7plus"),
                 ("Nine Network", "AU", "9now"),
                 ("Network Ten", "AU", "10play"),
                 ("Channel 5", "UK", "my5")]
        for network, region, want in cases:
            ids = [s["id"] for s in discovery.match_services(
                {"network": network}, region=region)]
            self.assertIn(want, ids)
            self.assertEqual(len(ids), 1, (network, ids))
        library.save_history_raw([
            {"title": "Show A", "url": "u1", "files": ["a-old.mp4"]},
            {"title": "Show B", "url": "u2"},
            {"title": "Show A", "url": "u1", "files": ["a-new.mp4"]},
        ])
        by_title = {m["title"]: m for m in discovery.local_matches("show")}
        self.assertEqual(by_title["Show A"].get("files"), ["a-new.mp4"])
        self.assertNotIn("files", by_title["Show B"])

    def test_engines_playlist_route_safe_stem_and_archiver_http_error(self):
        from fta import archiver, engines, net
        captured = []

        class FakeProc:
            returncode = 0

            def __init__(self, cmd):
                captured.append(cmd)

            def communicate(self, timeout=None):
                return '{"title":"P","entries":[]}', ""

            def kill(self):
                pass

        with mock.patch.object(engines, "ytdlp_path", return_value="yt-dlp"), \
                mock.patch.object(engines, "_relay_proxy",
                                  return_value="http://127.0.0.1:8080"), \
                mock.patch.object(engines, "_run",
                                  side_effect=lambda cmd, **k: FakeProc(cmd)):
            engines.ytdlp_playlist_entries(
                "https://www.bbc.co.uk/iplayer/episodes/x")
        self.assertIn("--proxy", captured[0])
        self.assertIn("http://127.0.0.1:8080", captured[0])
        self.assertEqual(engines.safe_stem("CON"), "CON_")
        self.assertEqual(engines.safe_stem("a" * 119 + ".x"), "a" * 119)
        self.assertEqual(engines.safe_stem("clip.mp4"), "clip")
        outdir = Path(self.tmp.name) / "arc2"
        outdir.mkdir()
        plan = MediaPlan(service="x", service_name="X", title="T",
                         page_url="https://x.test/page")
        with mock.patch.object(
                net, "request_bytes",
                side_effect=net.HttpError(404, "https://x.test/page", b"no")):
            rec = archiver.capture_page(plan, {"files": ["out.mp4"]},
                                        outdir=outdir)
        self.assertFalse(rec["ok"])
        self.assertEqual(rec["status"], 404)
        self.assertEqual(rec["error"], "HTTP 404")

    def test_health_probe_and_license_edges(self):
        from types import SimpleNamespace
        from fta import health, licenses
        svc = SimpleNamespace(id="x", hosts=["api.example.com"],
                              home="https:/example.com")
        self.assertEqual(health.probe_url_for(svc),
                         "https://api.example.com/")
        svc2 = SimpleNamespace(id="x", hosts=["api.example.com"],
                               home="https://www.example.com/path")
        self.assertEqual(health.probe_url_for(svc2),
                         "https://www.example.com/")
        user = licenses.user_file()
        user.parent.mkdir(parents=True, exist_ok=True)
        user.write_text(json.dumps({"svc": "oops"}), encoding="utf-8")
        self.assertTrue(licenses.learn("svc", "https://lic.example/w"))
        self.assertEqual(licenses.load_map()["svc"]["url"],
                         "https://lic.example/w")
        licenses.set_entry("svc-a", "https://map.example/{content_id}")
        plan = MediaPlan(service="svc-a", extra={
            "license_url": "https://explicit.example/lic",
            "content_id": "C1"})
        self.assertIsNone(licenses.for_plan(plan))

    def test_pipeline_branches_cookies_audio_stem_and_hook_quote(self):
        from fta import engines, pipeline
        outdir = Path(self.tmp.name) / "out"
        outdir.mkdir()
        cookie = str(Path(self.tmp.name) / "site.txt")

        def fake_ytdlp(url, od, **kw):
            p = Path(od) / "v.mp4"
            p.write_bytes(b"v")
            return [str(p)]

        plan = MediaPlan(title="Direct", streams=[
            StreamVariant("https://cdn/x.mp4", kind="mp4")],
            extra={"cookie_file": cookie, "proxy": ""})
        with mock.patch.object(engines, "ytdlp_download",
                               side_effect=fake_ytdlp) as dl:
            pipeline.download(plan, outdir=str(outdir), log=mock.Mock())
        self.assertEqual(dl.call_args.kwargs.get("cookie_file"), cookie)
        hls = MediaPlan(title="HLS", streams=[
            StreamVariant("https://cdn/x.m3u8", kind="hls")],
            extra={"cookie_file": cookie, "proxy": ""})
        with mock.patch.object(engines, "find_tool", return_value=None), \
                mock.patch.object(engines, "ytdlp_download",
                                  side_effect=fake_ytdlp) as dl2:
            pipeline.download(hls, outdir=str(outdir), log=mock.Mock())
        self.assertEqual(dl2.call_args.kwargs.get("cookie_file"), cookie)
        audio = MediaPlan(title="../../outside %(title)s",
                          page_url="https://x/w",
                          streams=[StreamVariant("https://cdn/a.mp4", kind="mp4")],
                          extra={"proxy": ""})
        with mock.patch.object(engines, "ytdlp_download",
                               side_effect=fake_ytdlp) as dl3:
            pipeline.download(audio, outdir=str(outdir), log=mock.Mock(),
                              audio_only=True)
        name = dl3.call_args.kwargs.get("name")
        self.assertNotIn("/", name)
        self.assertNotIn("..", name)
        self.assertIn("%%(title)s", name)
        self.assertTrue(name.endswith(" [audio].%(ext)s"))
        self.assertEqual(
            pipeline._hook_quote("$(touch /tmp/pwned)", windows=False),
            "'$(touch /tmp/pwned)'")
        self.assertIn("'Title'",
                      pipeline._hook_quote('Evil "Title" & more', windows=True))

    def test_cookie_import_filtered_headers_and_safe_path(self):
        from fta import cookies
        first = cookies.import_text(
            "netflix", "Set-Cookie: session=abc; Domain=.netflix.com")
        self.assertTrue(first["ok"])
        path = Path(first["path"])
        before = path.read_text(encoding="utf-8")
        bad = cookies.import_text(
            "netflix", "Set-Cookie: other=1; Domain=.evil.com")
        self.assertFalse(bad["ok"])
        self.assertEqual(path.read_text(encoding="utf-8"), before)
        parsed = cookies.parse_set_cookie_lines(
            "Cookie: session=abc\n"
            "Set-Cookie: token=1; Domain=.netflix.com")
        self.assertEqual([p[0] for p in parsed], ["token"])
        settings = config.config_dir() / "settings.txt"
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text("keep", encoding="utf-8")
        self.assertFalse(cookies.remove("../settings"))
        self.assertEqual(settings.read_text(encoding="utf-8"), "keep")
        self.assertEqual(cookies.cookie_path("../settings").parent,
                         cookies.cookies_dir())

    def test_queue_preserves_audio_only_from_subscription(self):
        from fta import subscriptions
        q = DownloadQueue(max_workers=1, outdir=self.tmp.name,
                          log=mock.Mock())
        captured = {}

        def fake_resolve(url, log=None):
            return MediaPlan(title="Song", page_url=url,
                             streams=[StreamVariant(url, kind="mp4")])

        def fake_dl(plan, **kw):
            captured.update(kw)
            p = Path(self.tmp.name) / "song.mp3"
            p.write_bytes(b"a")
            return {"ok": True, "files": [str(p)]}

        try:
            with mock.patch.object(pipeline, "resolve",
                                   side_effect=fake_resolve), \
                    mock.patch.object(pipeline, "download",
                                      side_effect=fake_dl):
                it = q.add("https://cdn/song", audio_only=True)
                t0 = time.time()
                while (time.time() - t0 < 5
                       and it.status not in ("done", "error")):
                    time.sleep(0.02)
        finally:
            q.stop()
        self.assertEqual(it.status, "done")
        self.assertTrue(captured.get("audio_only"))
        sub = subscriptions.add("https://feed.test/music", fetch=False,
                                limit=1, audio_only=True)

        class FakeQ:
            def __init__(self):
                self.seen = None

            def add_many_for_sub(self, sub_id, entries, audio_only=False):
                self.seen = (sub_id, [e["url"] for e in entries], audio_only)

        fq = FakeQ()
        subscriptions.check(
            sub["id"], queue=fq,
            fetch=lambda url, log=None: {"items": [
                {"title": "A", "url": "https://cdn/a.mp3"}]})
        self.assertEqual(fq.seen,
                         (sub["id"], ["https://cdn/a.mp3"], True))

    def test_subscription_prune_protects_refs_and_removes_sidecars(self):
        from fta import library, subscriptions
        d = Path(self.tmp.name) / "dl"
        d.mkdir()

        def mk(name):
            p = d / name
            p.write_bytes(b"x")
            return p

        shared, new1 = mk("shared.mp4"), mk("new1.mp4")
        item1 = {"id": "s1", "downloads": [
            {"url": "https://cdn/shared", "files": [str(shared)]},
            {"url": "https://cdn/new1", "files": [str(new1)]}]}
        item2 = {"id": "s2", "downloads": [
            {"url": "https://cdn/shared", "files": [str(shared)]}]}
        self.assertEqual(
            subscriptions._prune_files(item1, 1, siblings=[item1, item2]), 0)
        self.assertTrue(shared.exists())
        old, recent = mk("old.mp4"), mk("recent.mp4")
        side = [d / "old.srt", d / "old.en.srt", d / "old.vtt",
                d / "old.jpg", d / "old.webp", d / "old.png"]
        for i, p in enumerate(side):
            p.write_text("s%d" % i, encoding="utf-8")
        item3 = {"id": "s3", "downloads": [
            {"url": "https://cdn/old", "files": [str(old)]},
            {"url": "https://cdn/recent", "files": [str(recent)]}]}
        self.assertEqual(
            subscriptions._prune_files(item3, 1, siblings=[item3]), 1)
        self.assertFalse(old.exists())
        for p in side:
            self.assertFalse(p.exists(), p)
        keep = mk("keep.mp4")
        recent2 = mk("recent2.mp4")
        library.save_history_raw([{
            "title": "Manual", "url": "https://manual/x",
            "files": [str(keep)]}])
        item4 = {"id": "s4", "downloads": [
            {"url": "https://cdn/keep", "files": [str(keep)]},
            {"url": "https://cdn/recent2", "files": [str(recent2)]}]}
        self.assertEqual(
            subscriptions._prune_files(item4, 1, siblings=[item4]), 0)
        self.assertTrue(keep.exists())

    def test_tail_lines_unicode_separator_and_settings_lock(self):
        from fta import pipeline
        hist = config.data_dir() / "history.jsonl"
        hist.parent.mkdir(parents=True, exist_ok=True)
        title = "A\u2028B"
        hist.write_text(json.dumps({"title": title}, ensure_ascii=False) + "\n",
                        encoding="utf-8")
        self.assertEqual(config.tail_lines(hist),
                         [json.dumps({"title": title}, ensure_ascii=False)])
        rows = pipeline.read_history()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], title)
        from fta import library
        self.assertEqual(library.load_history_raw()[0]["title"], title)

        class Tracker:
            def __init__(self):
                self.entered = 0

            def __enter__(self):
                self.entered += 1
                return self

            def __exit__(self, *args):
                return False

        tr = Tracker()
        with mock.patch.object(config, "STATE_LOCK", tr):
            config.save_settings({"theme": "light"})
        self.assertEqual(tr.entered, 1)
        self.assertEqual(config.settings().get("theme"), "light")

    def test_backup_restore_duplicate_entries_last_wins(self):
        import zipfile
        from fta import backup
        zpath = Path(self.tmp.name) / "dup.zip"
        with zipfile.ZipFile(zpath, "w") as z:
            z.writestr("config/settings.json", '{"theme": "dark"}')
            z.writestr("config/settings.json", '{"theme": "light"}')
            z.writestr("manifest.json", "{}")
        res = backup.restore_backup(zpath)
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["restored"]), 1)
        self.assertEqual(
            (config.config_dir() / "settings.json").read_text(encoding="utf-8"),
            '{"theme": "light"}')

    def test_updater_tolerates_malformed_asset_size(self):
        from fta import updater
        from fta import net as fnet
        raw = json.dumps({
            "tag_name": "v122.0.0",
            "html_url": "https://github.com/cookedagain/FTA-Media-Downloader/releases/tag/v122.0.0",
            "assets": [
                {"name": "a.zip", "browser_download_url": "https://x/a.zip", "size": "bad"},
                {"name": "b.zip", "browser_download_url": "http://x/b.zip", "size": 5},
            ],
        })
        with mock.patch.object(fnet, "fetch_text", return_value=raw):
            res = updater.check("1.1.2")
        self.assertTrue(res["ok"])
        self.assertTrue(res["update_available"])
        self.assertEqual(len(res["assets"]), 1)
        self.assertEqual(res["assets"][0]["size"], 0)
        raw = json.dumps({
            "tag_name": "v1.2.0",
            "assets": [None, {"name": "missing-url"},
                       {"name": "ok.zip", "browser_download_url": "https://x/ok.zip"}],
        })
        with mock.patch.object(fnet, "fetch_text", return_value=raw):
            res = updater.check("1.1.2")
        self.assertTrue(res["ok"])
        self.assertEqual([a["name"] for a in res["assets"]], ["ok.zip"])
        raw = json.dumps({"tag_name": "v1.2.0", "assets": {"bad": True}})
        with mock.patch.object(fnet, "fetch_text", return_value=raw):
            res = updater.check("1.1.2")
        self.assertTrue(res["ok"])
        self.assertEqual(res["assets"], [])

    def test_diagnostics_redacts_user_paths_with_either_separator(self):
        from fta import diagnostics
        raw = (r"log C:\Users\John Doe\AppData\Local\FTA" + "\n"
               "alt C:/Users/Jane Doe/AppData/FTA\n"
               "mac /Users/Carol Smith/Library/Logs\n"
               "linux /home/Dave Jones/.config\n"
               "#access_token=fragsecret\n"
               "bare token=baresecret&x=1\n")
        clean = diagnostics.redact_text(raw)
        for name in ("John", "Doe", "Jane", "Carol", "Smith", "Dave", "Jones",
                     "fragsecret", "baresecret"):
            self.assertNotIn(name, clean)
        self.assertIn(r"C:\Users\***\AppData", clean)
        self.assertIn("C:/Users/***/AppData", clean)
        self.assertIn("/Users/***/Library", clean)
        self.assertIn("/home/***/.config", clean)
        self.assertIn("#access_token=***", clean)
        self.assertIn("token=***&x=1", clean)

    def test_dvr_malformed_state_weekday_start_and_paused_queue(self):
        import types
        from fta import dvr
        store = dvr.store_path()
        store.parent.mkdir(parents=True, exist_ok=True)
        now = time.time()
        store.write_text(json.dumps([
            1, None,
            {"id": "bad-recur", "url": "https://x.test/live", "recur": "yearly",
             "start_at": int(now) - 100, "duration": 10, "status": "scheduled",
             "enabled": True},
            {"id": "bad-nums", "url": "https://x.test/live", "recur": "",
             "start_at": "not-a-number", "duration": "bad", "status": "running",
             "runs": "bad"},
        ]), encoding="utf-8")
        rows = dvr.load()
        self.assertEqual([r["id"] for r in rows], ["bad-recur", "bad-nums"])
        self.assertEqual(rows[0]["recur"], "")
        res = dvr.tick(now=now, queue=type(
            "Q", (), {"add": lambda self, *a, **k: None})())
        self.assertIn("bad-recur", res["missed"])
        self.assertIn("bad-nums", res["missed"])
        self.assertEqual(
            [j for j in dvr.load() if j["id"] == "bad-nums"][0]["status"],
            "failed")

        friday = time.mktime(time.strptime("2026-12-25 10:00:00",
                                           "%Y-%m-%d %H:%M:%S"))
        job = dvr.add("https://x.test/weekday", "2026-12-26 09:00",
                      duration=60, recur="weekdays", now=friday)
        self.assertEqual(time.localtime(job["start_at"]).tm_wday, 0)
        self.assertEqual(time.localtime(job["start_at"]).tm_hour, 9)

        job2 = dvr.add("https://x.test/paused", "now", duration=30, now=now)

        class Q:
            items = []
            def add(self, *a, **k):
                pass
        dvr.tick(now=now + 1, queue=Q())
        q = Q()
        q.items = [types.SimpleNamespace(job_id=job2["id"], status="queued")]
        res = dvr.tick(now=now + 1 + 30 + 121, queue=q)
        self.assertNotIn(job2["id"], res["missed"])
        stored = [j for j in dvr.load() if j["id"] == job2["id"]][0]
        self.assertEqual(stored["status"], "running")
        res = dvr.tick(now=now + 1 + 30 + 121, queue=Q())
        self.assertIn(job2["id"], res["missed"])

    def test_watch_malformed_state_failed_download_and_active_guard(self):
        from fta import watch

        def plan(urls):
            return MediaPlan(title="Show", streams=[], extra={
                "episodes": [{"title": u[-2:], "url": u} for u in urls]})
        item = watch.add("https://x.test/show", backlog=True,
                         resolve=lambda u, log=None: plan([]))
        watch.store_path().write_text(json.dumps([
            1, None, {"id": item["id"], "url": "https://x.test/show"},
        ]), encoding="utf-8")
        self.assertEqual(len(watch.load()), 1)
        res = watch.check(item["id"], download=lambda u: {},
                          resolve=lambda u, log=None: plan(["https://x.test/e2"]))
        self.assertEqual(res["new"], 1)
        self.assertIn("no file", res["error"])
        self.assertEqual(watch.load()[0]["episodes"], [])
        res = watch.check(
            item["id"],
            download=lambda u: {"ok": True, "files": ["/tmp/e2.mp4"]},
            resolve=lambda u, log=None: plan(["https://x.test/e2"]))
        self.assertEqual(res["files"], ["/tmp/e2.mp4"])
        self.assertEqual(watch.load()[0]["episodes"], ["https://x.test/e2"])

        active = watch.add("https://x.test/other",
                           resolve=lambda u, log=None: plan([]))
        started, release = threading.Event(), threading.Event()

        def slow(u, log=None):
            started.set()
            release.wait(2)
            return plan([])
        t = threading.Thread(target=lambda: watch.check(active["id"], resolve=slow))
        t.start()
        self.assertTrue(started.wait(1))
        dup = watch.check(active["id"], resolve=slow)
        release.set()
        t.join(2)
        self.assertFalse(dup["ok"])
        self.assertIn("already", dup["error"])

    def test_relay_and_archive_malformed_json_tolerated(self):
        from fta import relay, archiver, net
        p = relay.relays_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("5", encoding="utf-8")
        self.assertEqual(relay.load_relays(), [])
        p.write_text(json.dumps({"not": "a list"}), encoding="utf-8")
        self.assertEqual(relay.load_relays(), [])
        with mock.patch.object(net, "fetch_text", return_value="[]"):
            self.assertEqual(archiver.archive_search("q"), [])
            self.assertEqual(archiver.wayback_lookup("https://x.test"), {})
        with mock.patch.object(net, "fetch_text",
                               return_value=json.dumps({"archived_snapshots": "bad"})):
            self.assertEqual(archiver.wayback_lookup("https://x.test"), {})

    def test_metadata_and_keyserver_malformed_responses(self):
        from fta import metadata, keyserver, keys, net
        body = json.dumps([{"show": {"name": "X", "premiered": "notayear",
                                     "network": "bad", "genres": "bad"}}]).encode()
        with mock.patch.object(net, "request_bytes", return_value=(None, 200, body)):
            got = metadata.tvmaze_lookup("zz malformed show xyz")
        self.assertEqual(got["name"], "X")
        self.assertIsNone(got["year"])
        self.assertEqual(got["network"], "")
        self.assertEqual(got["genres"], [])
        with mock.patch.object(net, "request_bytes", return_value=(None, 200, b"[1]")):
            self.assertEqual(metadata.tvmaze_lookup("zz another malformed show"), {})
        with mock.patch.object(net, "request_bytes", return_value=(None, 200, b"[]")):
            with self.assertRaises(keys.KeyError_):
                keyserver.generate("P")
        good = json.dumps({"keys": [
            1, {"type": "CONTENT", "kid": "AA", "key": "BB"}]}).encode()
        with mock.patch.object(net, "request_bytes", return_value=(None, 200, good)):
            self.assertEqual(keyserver.extract("s", b"lic"), [
                {"kid": "aa", "key": "BB", "type": "CONTENT"}])

    def test_bootstrap_gh_latest_tolerates_malformed_assets(self):
        from fta import bootstrap
        raw = json.dumps({"assets": [1, None, {"name": "FTA.zip"}]}).encode()
        with mock.patch.object(bootstrap, "_get", return_value=raw):
            self.assertEqual(bootstrap._gh_latest("x/y"),
                             [{"name": "FTA.zip"}])
            self.assertEqual(bootstrap._gh_asset("x/y", name_eq="fta.zip"),
                             {"name": "FTA.zip"})
        with mock.patch.object(bootstrap, "_get",
                               return_value=b'{"assets": "bad"}'):
            self.assertEqual(bootstrap._gh_latest("x/y"), [])
        with mock.patch.object(bootstrap, "_get", return_value=b"[]"):
            self.assertEqual(bootstrap._gh_latest("x/y"), [])

    def test_cookies_import_file_handles_utf8_bom(self):
        from fta import cookies
        f = Path(self.tmp.name) / "bom-cookies.txt"
        f.write_bytes(b"\xef\xbb\xbf.netflix.com\tTRUE\t/\tTRUE\t0\tNetflixId\tq\n")
        res = cookies.import_file("netflix", f)
        self.assertTrue(res["ok"])
        self.assertEqual(res["written"], 1)
        rows = cookies.parse_netscape_rows(
            Path(res["path"]).read_text(encoding="utf-8"))
        self.assertEqual({r[5]: r[6] for r in rows}, {"NetflixId": "q"})

    def test_subscriptions_malformed_state_skips_bad_entries(self):
        from fta import subscriptions
        item = subscriptions.add("https://x.test/feed", fetch=lambda u, log=None: {
            "title": "Feed", "items": []})
        subscriptions.store_path().write_text(json.dumps([
            1, None,
            {"url": "https://x.test/no-id"},
            {"id": item["id"], "url": "https://x.test/feed", "title": "Feed"},
        ]), encoding="utf-8")
        self.assertEqual([r.get("id") for r in subscriptions.load()],
                         [None, item["id"]])
        res = subscriptions.check_all(fetch=lambda u, log=None: {
            "title": "Feed", "items": []})
        self.assertEqual(len(res), 1)
        self.assertTrue(res[0]["ok"])

    def test_keys_multi_drm_scope_and_unescaped_license_url(self):
        from fta import keys
        pr_pssh = PlayReadyTests._pr_pssh_b64()
        wv_pssh = keys.pssh_from_kid("b" * 32)
        mpd = ("<MPD><Period><AdaptationSet>"
               '<ContentProtection schemeIdUri="urn:uuid:%s" '
               'cenc:default_KID="11111111-1111-1111-1111-111111111111">'
               "<cenc:pssh>%s</cenc:pssh>"
               "<LaURL>https://pr.example/lic</LaURL></ContentProtection>"
               '<ContentProtection schemeIdUri="urn:uuid:%s" '
               'cenc:default_KID="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb">'
               "<cenc:pssh>%s</cenc:pssh>"
               "<LaURL>https://wv.example/lic?a=1&amp;b=2</LaURL></ContentProtection>"
               "</AdaptationSet></Period></MPD>") % (
                   keys._PR_SYSTEM_ID, pr_pssh, keys._WV_SYSTEM_ID, wv_pssh)
        out = keys.parse_mpd_protection(mpd)
        self.assertEqual(out["pssh"], wv_pssh)
        self.assertEqual(out["kid"], "b" * 32)
        self.assertEqual(out["system"], "widevine")
        self.assertEqual(out["license_url"], "https://wv.example/lic?a=1&b=2")

    def test_keys_base64_device_replaces_stale_wvd(self):
        import base64
        from fta import keys
        d = keys.cdm_dir()
        d.mkdir(parents=True, exist_ok=True)
        (d / "device.wvd").write_bytes(b"WVDold-device")
        new = b"WVDnew-device-bytes"
        (d / "device.b64").write_text(base64.b64encode(new).decode("ascii"),
                                      encoding="utf-8")
        dev = keys.find_device()
        self.assertEqual(dev, d / "device.wvd")
        self.assertEqual(dev.read_bytes(), new)
        with mock.patch.object(keys, "_validate_device", return_value=(True, "ok")), \
                mock.patch.object(keys.os, "replace", side_effect=OSError("busy")):
            ok, msg = keys.install_device_base64(base64.b64encode(new).decode("ascii"))
        self.assertFalse(ok)
        self.assertFalse((d / "device.candidate.wvd").exists())

    def test_power_per_thread_and_notify_flash_result(self):
        from fta import power, notify
        while power.active_count():
            power.release()
        calls = []
        def fake_apply(active):
            calls.append((threading.get_ident(), active))
            return True
        barrier = threading.Barrier(2)
        def worker():
            power.acquire()
            barrier.wait(2)
            power.release()
        with mock.patch.object(power, "_apply", side_effect=fake_apply):
            threads = [threading.Thread(target=worker) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(3)
        self.assertEqual(power.active_count(), 0)
        self.assertEqual(len([c for c in calls if c[1]]), 2)
        self.assertEqual(len([c for c in calls if not c[1]]), 2)

        user32 = mock.Mock()
        user32.GetParent.return_value = 0
        user32.FlashWindow.return_value = 0
        root = mock.Mock()
        root.winfo_id.return_value = 123
        with mock.patch.object(notify.os, "name", "nt"), \
                mock.patch("ctypes.windll", mock.Mock(user32=user32), create=True):
            self.assertTrue(notify.flash_window(root, force=True))
        user32.FlashWindow.assert_called_once_with(123, True)

    def test_pipeline_read_history_skips_non_objects_and_theme_copies(self):
        from fta import pipeline, discovery
        from fta.gui import theme
        hist = config.data_dir() / "history.jsonl"
        hist.parent.mkdir(parents=True, exist_ok=True)
        hist.write_text('null\n[]\n5\n"x"\n'
                        '{"title":"Keep","url":"https://x/keep","files":true}\n',
                        encoding="utf-8")
        rows = pipeline.read_history()
        self.assertEqual([r["title"] for r in rows], ["Keep"])
        found = discovery.local_matches("keep")
        self.assertEqual(found[0]["kind"], "library")
        self.assertNotIn("files", found[0])
        theme.set_theme("dark")
        pal = theme.current()
        pal["bg"] = "#123456"
        self.assertNotEqual(theme.color("bg"), "#123456")
        pal2 = theme.set_theme("light")
        pal2["bg"] = "#654321"
        self.assertNotEqual(theme.color("bg"), "#654321")
        self.assertNotEqual(theme.current()["bg"], "#654321")
        theme.set_theme("dark")

    def test_registry_status_malformed_state_is_tolerated(self):
        from fta import registry
        svc = registry.all_services()[0]
        path = config.data_dir() / "service_status.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps([1, 2, 3]), encoding="utf-8")
        registry.reload()
        self.assertTrue(registry.all_services())
        path.write_text(json.dumps({
            svc.id: {"verdict": "dead", "detail": "", "at": "bad"}}),
            encoding="utf-8")
        registry.reload()
        got = registry.get(svc.id)
        self.assertEqual(got.status, "dead")
        self.assertEqual(got.checked_at, 0)
        path.write_text(json.dumps([1, 2, 3]), encoding="utf-8")
        registry.set_statuses([{"id": svc.id, "verdict": "ok", "at": "bad"}])
        self.assertEqual(registry.get(svc.id).status, "ok")
        rows = json.loads(path.read_text(encoding="utf-8"))
        self.assertIsInstance(rows, dict)
        self.assertEqual(rows[svc.id]["verdict"], "ok")
        self.assertGreater(rows[svc.id]["at"], 0)


class UpdateInstallTests(TempHome):
    """One-click in-app release install: digest, validation, swap, rollback."""

    @staticmethod
    def _zip_bytes(version="1.2.3", marker="new", extra=None):
        import zipfile
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("FTA/", b"")
            z.writestr("FTA/FTA.bat",
                       "@echo off\r\nrem FTA-bat-version: %s\r\n" % version)
            z.writestr("FTA/fta_app.py", "# %s\n" % marker)
            z.writestr("FTA/requirements.txt", "# req\n%s\n" % marker)
            z.writestr("FTA/LICENSE", "GPL\n")
            z.writestr("FTA/fta/__init__.py", 'VERSION = "%s"\n' % version)
            z.writestr("FTA/fta/updater.py", "# %s\n" % marker)
            z.writestr("FTA/fta/data/services.json", "[]\n")
            for name, data in (extra or {}).items():
                z.writestr(name, data)
        return buf.getvalue()

    def _release(self, version="1.2.3", blob=None, digest=None,
                 extra_assets=None):
        blob = blob if blob is not None else self._zip_bytes(version)
        if digest is None:
            digest = "sha256:" + hashlib.sha256(blob).hexdigest()
        asset = {"name": "FTA-v%s.zip" % version,
                 "url": "https://example.test/FTA-v%s.zip" % version,
                 "size": len(blob), "digest": digest}
        return {"ok": True, "current": "1.1.3", "latest": version,
                "update_available": True,
                "url": "https://example.test/release",
                "assets": [asset] + list(extra_assets or [])}, blob

    def _stage(self, res=None, blob=None, root=None):
        from fta import updater
        if res is None:
            res, blob = self._release()
        root = Path(root or (Path(self.tmp.name) / "app"))
        root.mkdir(parents=True, exist_ok=True)
        with mock.patch("fta.net.fetch_bytes", return_value=blob):
            return updater.stage_update(res, root=root,
                                        logs_dir=root / "logs")

    def test_pick_asset_and_can_self_update(self):
        from fta import updater
        res, _blob = self._release()
        self.assertEqual(updater.pick_update_asset(res)["name"], "FTA-v1.2.3.zip")
        self.assertIsNone(updater.pick_update_asset({"latest": "1.2.3",
                                                     "assets": []}))
        self.assertIsNone(updater.pick_update_asset({
            "latest": "1.2.3",
            "assets": [{"name": "FTA-v1.2.3.zip", "url": "http://x/a.zip"}]}))
        root = Path(self.tmp.name) / "self"
        (root / "fta" / "data").mkdir(parents=True)
        for rel in ("FTA.bat", "fta_app.py", "fta/updater.py",
                    "fta/data/services.json"):
            (root / rel).write_text("x", encoding="utf-8")
        self.assertTrue(updater.can_self_update(root))
        self.assertFalse(updater.can_self_update(root / "missing"))

    def test_stage_update_verifies_digest_and_validates_zip(self):
        root = Path(self.tmp.name) / "app"
        staged = self._stage(root=root)
        self.assertEqual(staged["version"], "1.2.3")
        new_root = Path(staged["new_dir"])
        self.assertIn('VERSION = "1.2.3"',
                      (new_root / "fta" / "__init__.py").read_text(encoding="utf-8"))
        self.assertTrue(Path(staged["apply_script"]).is_file())
        self.assertTrue((root / "logs").is_dir())
        import shutil
        shutil.rmtree(staged["stage_dir"], ignore_errors=True)
        # bad digest -> rejected and staging folder cleaned up
        res, blob = self._release(digest="sha256:" + "0" * 64)
        with self.assertRaises(ValueError):
            self._stage(res, blob, root=root)
        self.assertEqual(list((root / "logs").glob("fta-update-*")), [])
        # path traversal / wrong version / missing digest -> rejected
        bad = self._zip_bytes(extra={"FTA/../evil.py": "x"})
        res, _ = self._release(blob=bad)
        with self.assertRaises(ValueError):
            self._stage(res, bad, root=root)
        blob2 = self._zip_bytes(version="1.2.3")
        res_bad, _ = self._release(version="1.2.4", blob=blob2)
        with self.assertRaises(ValueError):
            self._stage(res_bad, blob2, root=root)
        res_nod = {"ok": True, "latest": "1.2.3", "update_available": True,
                   "assets": [{"name": "FTA-v1.2.3.zip",
                               "url": "https://example.test/x.zip"}]}
        with self.assertRaises(ValueError):
            self._stage(res_nod, self._zip_bytes(), root=root)
        self.assertEqual(list((root / "logs").glob("fta-update-*")), [])

    def test_apply_staged_update_preserves_user_files_and_rolls_back(self):
        import subprocess as sp
        from fta import updater
        root = Path(self.tmp.name) / "app"
        (root / "fta" / "data").mkdir(parents=True)
        (root / "fta" / "__init__.py").write_text('VERSION = "1.1.3"\n',
                                                    encoding="utf-8")
        (root / "fta" / "updater.py").write_text("# old\n", encoding="utf-8")
        (root / "fta" / "data" / "services.json").write_text("[]\n",
                                                              encoding="utf-8")
        (root / "FTA.bat").write_text("old bat", encoding="ascii")
        (root / "fta_app.py").write_text("# old app\n", encoding="utf-8")
        # same requirements text so the helper does not run pip during the test
        (root / "requirements.txt").write_text("# req\nnew\n", encoding="utf-8")
        (root / "LICENSE").write_text("old license", encoding="utf-8")
        for rel, data in (("config/settings.json", '{"theme": "dark"}'),
                          ("data/history.jsonl", '{"title": "Saved"}\n'),
                          ("downloads/film.mp4", "video"),
                          ("bin/yt-dlp.exe", "tool")):
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(data, encoding="utf-8")
        staged = self._stage(root=root)
        p = sp.run([sys.executable, staged["apply_script"],
                    "--root", str(root), "--stage", staged["stage_dir"],
                    "--pid", "0", "--no-launch",
                    "--log", str(root / "logs" / "update.log"),
                    "--version", "1.2.3"],
                   capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('VERSION = "1.2.3"',
                      (root / "fta" / "__init__.py").read_text(encoding="utf-8"))
        self.assertIn("1.2.3", (root / "FTA.bat").read_text(encoding="ascii"))
        self.assertIn("# new", (root / "fta_app.py").read_text(encoding="utf-8"))
        self.assertEqual((root / "config" / "settings.json").read_text(encoding="utf-8"),
                         '{"theme": "dark"}')
        self.assertEqual((root / "downloads" / "film.mp4").read_text(encoding="utf-8"),
                         "video")
        self.assertEqual((root / "bin" / "yt-dlp.exe").read_text(encoding="utf-8"),
                         "tool")
        self.assertTrue((root / "data" / "history.jsonl").is_file())
        self.assertFalse(Path(staged["stage_dir"]).exists())
        self.assertIn("installed FTA 1.2.3",
                      (root / "logs" / "update.log").read_text(encoding="utf-8"))

        # rollback: fail while moving the first new item, old tree must return
        root2 = Path(self.tmp.name) / "app2"
        (root2 / "fta").mkdir(parents=True)
        (root2 / "fta" / "__init__.py").write_text('VERSION = "1.1.3"\n',
                                                     encoding="utf-8")
        (root2 / "fta" / "updater.py").write_text("# old\n", encoding="utf-8")
        (root2 / "fta" / "data").mkdir()
        (root2 / "fta" / "data" / "services.json").write_text("[]\n",
                                                               encoding="utf-8")
        for name in ("FTA.bat", "fta_app.py", "requirements.txt", "LICENSE"):
            (root2 / name).write_text("old " + name, encoding="utf-8")
        staged2 = self._stage(root=root2)
        ns = {"__name__": "apply_update_test", "__file__": staged2["apply_script"]}
        exec(updater.APPLY_SCRIPT, ns)
        orig_move = ns["_move"]
        calls = {"n": 0}

        def flaky_move(src, dst):
            calls["n"] += 1
            if calls["n"] == 7:  # old 5 files moved, then new fta moved
                raise OSError("disk full")
            return orig_move(src, dst)
        ns["_move"] = flaky_move
        with self.assertRaises(OSError):
            ns["apply_update"](root2, staged2["stage_dir"],
                               root2 / "logs" / "update.log", "1.2.3",
                               restart=False)
        self.assertIn('VERSION = "1.1.3"',
                      (root2 / "fta" / "__init__.py").read_text(encoding="utf-8"))
        self.assertEqual((root2 / "FTA.bat").read_text(encoding="utf-8"),
                         "old FTA.bat")

    def test_cli_update_install_and_gui_offer_fallback(self):
        from fta import updater, cli as fcli
        from fta.gui import dialogs
        import contextlib
        res, _blob = self._release()
        buf = io.StringIO()
        with mock.patch.object(updater, "check", return_value=res), \
                mock.patch.object(updater, "stage_update",
                                  return_value={"staged": True}) as st, \
                mock.patch.object(updater, "start_installer") as si:
            with contextlib.redirect_stdout(buf):
                rc = fcli.main(["update", "--install"])
        self.assertEqual(rc, 0)
        self.assertIn("update staged", buf.getvalue())
        st.assert_called_once_with(res)
        si.assert_called_once()
        with mock.patch.object(updater, "can_self_update", return_value=False), \
                mock.patch.object(dialogs.messagebox, "showinfo") as info:
            dialogs._offer_update(None, res)
        info.assert_called_once()
        self.assertIn("portable zip", info.call_args.args[1])


class TrayTests(TempHome):
    """Optional Windows notification-area icon and app tray-mode wiring."""

    def test_ico_from_png_and_defaults(self):
        import base64
        import struct
        from fta import tray
        from fta.gui import app as app_mod
        self.assertFalse(config.DEFAULTS.get("tray_mode"))
        png = base64.b64decode(app_mod._ICON_B64)
        ico = tray.ico_from_png(png)
        self.assertEqual(ico[:6], struct.pack("<HHH", 0, 1, 1))
        self.assertEqual(ico[6], 64)
        self.assertEqual(ico[7], 64)
        self.assertEqual(ico[22:], png)
        with self.assertRaises(ValueError):
            tray.ico_from_png(b"not a png")
        with self.assertRaises(ValueError):
            tray.ico_from_png(b"\x89PNG\r\n\x1a\n" + b"\x00" * 10)

    @unittest.skipUnless(os.name == "nt", "Windows tray icon")
    def test_tray_icon_lifecycle_and_click(self):
        from fta import tray
        from fta.gui import app as app_mod
        seen = []
        t = tray.TrayIcon(
            callbacks={"show": lambda: seen.append("show")},
            tooltip="x" * 300, png_base64=app_mod._ICON_B64)
        self.assertTrue(t.start())
        try:
            self.assertTrue(t.active)
            self.assertLessEqual(len(t._tooltip), 127)
            t.set_tooltip("FTA test")
            t.notify("FTA", "still running")
            u = tray._user32()
            self.assertTrue(u.PostMessageW(t._hwnd, t._cb_msg, 0, 0x0202))
            deadline = time.time() + 2
            while not seen and time.time() < deadline:
                time.sleep(0.02)
            self.assertEqual(seen, ["show"])
        finally:
            t.stop()
        self.assertFalse(t.active)
        # a bad/missing PNG falls back to the stock application icon
        t2 = tray.TrayIcon(png_base64="not base64!!")
        self.assertTrue(t2.start())
        t2.stop()
        self.assertFalse(t2.active)

    def test_app_tray_close_show_quit_and_tooltip(self):
        from fta.gui import app as app_mod

        class FakeRoot:
            def __init__(self):
                self.calls = []

            def withdraw(self):
                self.calls.append("withdraw")

            def deiconify(self):
                self.calls.append("deiconify")

            def state(self, s):
                self.calls.append(("state", s))

            def lift(self):
                self.calls.append("lift")

            def focus_force(self):
                self.calls.append("focus_force")

        class FakeTray:
            def __init__(self):
                self.tips = []
                self.notes = []
                self.stopped = 0

            def set_tooltip(self, t):
                self.tips.append(t)

            def notify(self, title, msg):
                self.notes.append((title, msg))

            def stop(self):
                self.stopped += 1

        class FakeQ:
            def __init__(self, n=0):
                self.n = n

            def active_count(self):
                return self.n

        fake = type("FakeApp", (), {})()
        fake.root = FakeRoot()
        fake._tray = FakeTray()
        fake._tray_hint_shown = False
        fake.smoke = False
        fake.q = FakeQ(0)
        fake._hide_to_tray = lambda: app_mod.FtaApp._hide_to_tray(fake)
        app_mod.FtaApp._close(fake)
        self.assertIn("withdraw", fake.root.calls)
        self.assertEqual(len(fake._tray.notes), 1)
        self.assertIn("notification area", fake._tray.notes[0][1])
        app_mod.FtaApp._close(fake)
        self.assertEqual(len(fake._tray.notes), 1)
        app_mod.FtaApp._show_from_tray(fake)
        self.assertIn("deiconify", fake.root.calls)
        self.assertIn("lift", fake.root.calls)
        self.assertIn("focus_force", fake.root.calls)
        fake.q = FakeQ(2)
        self.assertIn("2 active", app_mod.FtaApp._tray_tip(fake))
        fake.q = FakeQ(0)
        self.assertNotIn("active", app_mod.FtaApp._tray_tip(fake))
        fake.shut = False
        fake._shutdown = lambda: setattr(fake, "shut", True)
        app_mod.FtaApp._quit(fake)
        self.assertTrue(fake.shut)

        fake2 = type("FakeApp2", (), {})()
        fake2.root = mock.MagicMock()
        fake2.root.geometry.return_value = "100x100+0+0"
        tray2 = FakeTray()
        fake2._tray = tray2
        fake2._quitting = False
        fake2.q = mock.MagicMock()
        with mock.patch.object(app_mod.config, "save_settings"), \
                mock.patch("fta.engines.terminate_all"):
            app_mod.FtaApp._shutdown(fake2)
        self.assertEqual(tray2.stopped, 1)
        self.assertIsNone(fake2._tray)
        self.assertTrue(fake2._quitting)
        fake2.q.stop.assert_called_once()
        fake2.root.destroy.assert_called_once()

    def test_tray_balloon_on_hidden_completion(self):
        from fta.gui import app as app_mod

        class FakeQ:
            def active_count(self):
                return 0

        fake = type("FakeApp", (), {})()
        fake._sound_last = 0.0
        fake.q = FakeQ()
        fake.root = mock.MagicMock()
        fake.root.state.return_value = "withdrawn"
        notes = []
        fake._tray = type("Tray", (), {
            "notify": lambda self, title, msg: notes.append((title, msg))})()
        with mock.patch("fta.notify.notify_done"):
            app_mod.FtaApp._notify_done(fake)
        self.assertEqual(notes[0][0], "Download finished")
        self.assertIn("Double-click", notes[0][1])
        notes.clear()
        fake.root.state.return_value = "normal"
        fake._sound_last = 0.0
        with mock.patch("fta.notify.notify_done"):
            app_mod.FtaApp._notify_done(fake)
        self.assertEqual(notes, [])

    def test_tray_update_notice_and_check_updates_restore(self):
        from fta.gui import app as app_mod
        fake = type("FakeApp", (), {})()
        fake._update_available = ""
        fake.root = mock.MagicMock()
        fake.root.state.return_value = "withdrawn"
        fake.root.title = mock.MagicMock()
        fake.status_lbl = mock.MagicMock()
        fake._tray_hint_shown = False
        fake._refresh_title = lambda: app_mod.FtaApp._refresh_title(fake)
        fake._tray_tip = lambda: app_mod.FtaApp._tray_tip(fake)
        fake.q = mock.MagicMock()
        fake.q.active_count.return_value = 1
        notes = []
        tips = []
        fake._tray = type("Tray", (), {
            "notify": lambda self, title, msg: notes.append((title, msg)),
            "set_tooltip": lambda self, tip: tips.append(tip)})()
        app_mod.FtaApp._note_update_available(fake, "9.9.9")
        self.assertIn("update available: v9.9.9",
                      fake.status_lbl.configure.call_args.kwargs["text"])
        self.assertTrue(tips and "update v9.9.9" in tips[-1])
        self.assertIn("1 active", tips[-1])
        self.assertEqual(notes[0][0], "FTA update available")
        self.assertIn("9.9.9", notes[0][1])
        notes.clear()
        fake.root.state.return_value = "normal"
        app_mod.FtaApp._note_update_available(fake, "9.9.9")
        self.assertEqual(notes, [])
        fake._show_from_tray = mock.Mock()
        fake.on_check_updates = mock.Mock()
        app_mod.FtaApp._tray_check_updates(fake)
        fake._show_from_tray.assert_called_once()
        fake.on_check_updates.assert_called_once()

    def test_apply_tray_mode_toggles_icon(self):
        from fta.gui import app as app_mod

        class FakeTrayIcon:
            instances = []

            def __init__(self, callbacks=None, tooltip="", png_base64="",
                         menu=None, log=None):
                self.callbacks = callbacks or {}
                self.tooltip = tooltip
                self.stopped = 0
                FakeTrayIcon.instances.append(self)

            def start(self):
                return True

            def stop(self):
                self.stopped += 1

        fake = type("FakeApp", (), {})()
        fake._tray = None
        fake.log = lambda msg: None
        fake._tray_tip = lambda: "FTA tip"
        fake._ui_call = lambda fn: None
        fake._start_tray = lambda: app_mod.FtaApp._start_tray(fake)
        with mock.patch("fta.tray.TrayIcon", FakeTrayIcon):
            app_mod.FtaApp._apply_tray_mode(fake, {"tray_mode": True})
            self.assertIsNotNone(fake._tray)
            self.assertIs(FakeTrayIcon.instances[0], fake._tray)
            self.assertIn("show", fake._tray.callbacks)
            self.assertIn("downloads", fake._tray.callbacks)
            self.assertIn("quit", fake._tray.callbacks)
            app_mod.FtaApp._apply_tray_mode(fake, {"tray_mode": False})
            self.assertIsNone(fake._tray)
            self.assertEqual(FakeTrayIcon.instances[0].stopped, 1)


class UpdateAndQolTests(TempHome):
    """Update channels, rollback, self-check, presets, start-later, when-done,
    single-instance lock, layout memory, tool updates and size estimates."""

    def _zip_bytes(self, version="1.2.0", extra=None, bat_marker=None):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("FTA/", b"")
            z.writestr("FTA/FTA.bat", "@echo off\r\nrem FTA-bat-version: %s\r\n"
                       % (bat_marker or version))
            z.writestr("FTA/fta_app.py", "# app %s\n" % version)
            z.writestr("FTA/requirements.txt", "# req %s\n" % version)
            z.writestr("FTA/LICENSE", "GPL %s\n" % version)
            z.writestr("FTA/fta/__init__.py", 'VERSION = "%s"\n' % version)
            z.writestr("FTA/fta/updater.py", "# updater %s\n" % version)
            z.writestr("FTA/fta/data/services.json", "[]\n")
            for name, data in (extra or {}).items():
                z.writestr(name, data)
        return buf.getvalue()

    def _write_shipped(self, base, version="1.1.6", bat_version=None):
        (base / "fta" / "data").mkdir(parents=True, exist_ok=True)
        (base / "FTA.bat").write_text(
            "@echo off\r\nrem FTA-bat-version: %s\r\n" % (bat_version or version),
            encoding="ascii")
        for rel in ("fta_app.py", "requirements.txt", "LICENSE",
                    "fta/updater.py", "fta/data/services.json"):
            p = base.joinpath(*rel.split("/"))
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("x\n", encoding="utf-8")

    def test_config_new_defaults_validation_and_cli_settings(self):
        import contextlib
        from fta import cli as fcli
        cfg = config.DEFAULTS
        self.assertIs(cfg["beta_updates"], False)
        self.assertEqual(cfg["skipped_version"], "")
        self.assertIs(cfg["running_beta"], False)
        self.assertEqual(cfg["layout"], "{}")
        self.assertEqual(cfg["when_done"], "Nothing")
        self.assertIs(cfg["size_estimates"], True)
        self.assertIs(cfg["tools_autoupdate"], True)
        self.assertTrue(config.valid_presets(cfg["presets"]))
        names = list(config.presets_from_settings())
        self.assertIn("Best quality (MKV)", names)
        self.assertIn("Audio only", names)
        self.assertFalse(config.valid_presets({"": {}}))
        self.assertFalse(config.valid_presets({"A": {"quality_preference": 3}}))
        self.assertTrue(config.valid_presets(
            {"A": {"audio_only": True, "audio_format": "m4a"}}))
        config.config_dir().mkdir(parents=True, exist_ok=True)
        (config.config_dir() / "settings.json").write_text(json.dumps({
            "presets": "bad", "layout": "nope", "when_done": "Explode",
            "beta_updates": "yes", "skipped_version": 5}), encoding="utf-8")
        config.reset_cache()
        s = config.settings()
        self.assertEqual(s["presets"], cfg["presets"])
        self.assertEqual(s["layout"], "{}")
        self.assertEqual(s["when_done"], "Nothing")
        self.assertIs(s["beta_updates"], False)
        self.assertEqual(s["skipped_version"], "")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(fcli.main(["settings", "set", "when_done", "Nope"]), 2)
            self.assertEqual(fcli.main(["settings", "set", "when_done", "Sleep"]), 0)
            self.assertEqual(fcli.main(["settings", "set", "presets", json.dumps(
                {"Mine": {"audio_only": True}})]), 0)
            self.assertEqual(fcli.main(["settings", "set", "presets", "nope"]), 2)
            self.assertEqual(fcli.main(["settings", "set", "layout", "[]"]), 2)
            self.assertEqual(fcli.main(["settings", "set", "layout",
                                       json.dumps({"tab": 1})]), 0)
        s = config.settings()
        self.assertEqual(s["when_done"], "Sleep")
        self.assertIn("Mine", config.presets_from_settings())
        self.assertEqual(config.layout_from_settings(), {"tab": 1})

    def test_beta_channel_selection_rules(self):
        from fta import net, updater
        calls = []

        def fake_fetch(url, **kw):
            calls.append(url)
            if "per_page=20" in url:
                return json.dumps([
                    {"tag_name": "v9.0.0", "draft": True, "prerelease": False,
                     "assets": []},
                    {"tag_name": "nightly", "draft": False, "prerelease": False,
                     "assets": []},
                    {"tag_name": "v2.0.0", "draft": False, "prerelease": True,
                     "html_url": "https://example.test/r",
                     "body": "beta notes",
                     "assets": [{"name": "FTA-v2.0.0.zip",
                                 "browser_download_url": "https://example.test/FTA-v2.0.0.zip",
                                 "size": "12", "digest": "sha256:" + "a" * 64}]},
                    {"tag_name": "v2.0.0", "draft": False, "prerelease": False,
                     "html_url": "https://example.test/r2", "body": "stable notes",
                     "assets": [{"name": "FTA-v2.0.0.zip",
                                 "browser_download_url": "https://example.test/FTA-v2.0.0.zip",
                                 "size": 12, "digest": "sha256:" + "b" * 64}]},
                    {"tag_name": "v1.5.0", "draft": False, "prerelease": False,
                     "assets": []},
                ])
            return json.dumps({"tag_name": "v1.1.5", "html_url": "https://example.test/latest",
                               "assets": []})

        with mock.patch.object(net, "fetch_text", side_effect=fake_fetch):
            stable = updater.check("1.1.0", beta=False)
            beta = updater.check("1.1.0", beta=True)
        self.assertEqual(stable["latest"], "1.1.5")
        self.assertIs(stable["prerelease"], False)
        self.assertTrue(stable["update_available"])
        self.assertIn("/releases/latest", calls[0])
        self.assertIn("per_page=20", calls[1])
        self.assertEqual(beta["latest"], "2.0.0")
        self.assertIs(beta["prerelease"], False)  # equal version: stable wins
        self.assertEqual(beta["url"], "https://example.test/r2")
        self.assertEqual(len(beta["assets"]), 1)
        self.assertEqual(beta["assets"][0]["digest"], "sha256:" + "b" * 64)

        def only_beta(url, **kw):
            return json.dumps([
                {"tag_name": "v2.1.0", "draft": False, "prerelease": True,
                 "html_url": "https://example.test/b", "body": "b", "assets": []},
                {"tag_name": "v2.0.0", "draft": False, "prerelease": False,
                 "html_url": "https://example.test/s", "assets": []},
            ])
        with mock.patch.object(net, "fetch_text", side_effect=only_beta):
            res = updater.check("1.1.0", beta=True)
        self.assertEqual(res["latest"], "2.1.0")
        self.assertIs(res["prerelease"], True)
        config.save_settings({"beta_updates": True})
        seen = []
        with mock.patch.object(net, "fetch_text",
                               side_effect=lambda url, **kw: (seen.append(url),
                                                              only_beta(url))[1]):
            res = updater.check("1.1.0")
        self.assertTrue(any("per_page=20" in u for u in seen))
        self.assertEqual(res["latest"], "2.1.0")

    def test_rollback_releases_stage_restore_and_finish(self):
        from fta import net, updater
        rels = [
            {"tag_name": "v1.0.0", "draft": False, "prerelease": False,
             "html_url": "https://example.test/r100", "body": "old",
             "assets": [{"name": "FTA-v1.0.0.zip",
                         "browser_download_url": "https://example.test/FTA-v1.0.0.zip",
                         "size": 10, "digest": "sha256:" + "1" * 64}]},
            {"tag_name": "v1.1.4", "draft": False, "prerelease": False,
             "html_url": "https://example.test/r114",
             "assets": [{"name": "FTA-v1.1.4.zip",
                         "browser_download_url": "https://example.test/FTA-v1.1.4.zip"}]},
            {"tag_name": "v1.2.0", "draft": False, "prerelease": False,
             "html_url": "https://example.test/r120", "body": "new",
             "assets": [{"name": "FTA-v1.2.0.zip",
                         "browser_download_url": "https://example.test/FTA-v1.2.0.zip",
                         "size": 10, "digest": "sha256:" + "2" * 64}]},
            {"tag_name": "v1.3.0-beta", "draft": False, "prerelease": True,
             "assets": []},
            {"tag_name": "v9.0.0", "draft": True, "prerelease": False,
             "assets": []},
            {"tag_name": "v1.2.1", "draft": False, "prerelease": False,
             "assets": []},
        ]
        rows = updater.rollback_releases(rels, current="1.1.4")
        self.assertEqual([r["version"] for r in rows],
                         ["1.2.1", "1.2.0", "1.1.4", "1.0.0"])
        by = {r["version"]: r for r in rows}
        self.assertTrue(by["1.2.0"]["selectable"])
        self.assertEqual(by["1.2.0"]["why"], "")
        self.assertEqual(by["1.2.0"]["zip"], "https://example.test/FTA-v1.2.0.zip")
        self.assertEqual(by["1.2.0"]["page"], "https://example.test/r120")
        self.assertTrue(by["1.1.4"]["current"])
        self.assertEqual(by["1.1.4"]["why"], "this one")
        self.assertFalse(by["1.1.4"]["selectable"])
        self.assertFalse(by["1.2.1"]["selectable"])
        self.assertIn("no download", by["1.2.1"]["why"])
        self.assertTrue(by["1.0.0"]["too_old"])
        self.assertEqual(by["1.0.0"]["why"], "too old to roll back to")

        root = Path(self.tmp.name) / "approll"
        (root / "config").mkdir(parents=True)
        (root / "config" / "settings.json").write_text(
            '{"theme": "dark"}', encoding="utf-8")
        blob = self._zip_bytes("1.2.0")
        digest = hashlib.sha256(blob).hexdigest()
        row = {"version": "1.2.0", "latest": "1.2.0",
               "page": "https://example.test/r120",
               "assets": [
                   {"name": "FTA-v1.2.0.zip",
                    "url": "https://example.test/FTA-v1.2.0.zip",
                    "size": len(blob), "digest": ""},
                   {"name": "SHA256SUMS.txt",
                    "url": "https://example.test/SHA256SUMS.txt",
                    "size": 1, "digest": ""}]}
        sums = "%s  FTA-v1.2.0.zip\n" % digest
        with mock.patch.object(net, "fetch_text", return_value=sums) as ft, \
                mock.patch.object(net, "fetch_bytes", return_value=blob):
            staged = updater.stage_update(row, root=root, logs_dir=root / "logs",
                                          rollback=True)
        ft.assert_called()
        self.assertTrue(staged.get("rollback"))
        self.assertEqual(staged["version"], "1.2.0")
        backup = root / "config" / "settings.json.pre-rollback"
        self.assertEqual(backup.read_text(encoding="utf-8"), '{"theme": "dark"}')
        self.assertEqual((root / "config" / "settings.json.pre-rollback.version")
                         .read_text(encoding="utf-8"), "1.1.6")
        pending = root / "bin" / ".update-pending.json"
        self.assertEqual(json.loads(pending.read_text(encoding="utf-8")),
                         {"version": "1.2.0", "rollback": True})
        self.assertTrue((Path(staged["stage_dir"]) / "rollback.json").is_file())
        # rejects the running version and anything below the floor
        with self.assertRaises(ValueError):
            updater.stage_update(
                {"version": "1.1.5", "latest": "1.1.5",
                 "assets": [{"name": "FTA-v1.1.5.zip", "url": "https://x/a.zip",
                             "digest": ""}]},
                root=root, logs_dir=root / "logs", rollback=True)
        with self.assertRaises(ValueError):
            updater.stage_update(
                {"version": "1.1.3", "latest": "1.1.3",
                 "assets": [{"name": "FTA-v1.1.3.zip", "url": "https://x/a.zip",
                             "digest": ""}]},
                root=root, logs_dir=root / "logs", rollback=True)
        # rejects a zip whose version doesn't match the picked release
        badrow = dict(row, version="1.2.1", latest="1.2.1",
                      assets=[{"name": "FTA-v1.2.1.zip",
                               "url": "https://example.test/FTA-v1.2.1.zip",
                               "size": len(blob),
                               "digest": "sha256:" + digest}])
        with mock.patch.object(net, "fetch_bytes", return_value=blob), \
                self.assertRaises(ValueError):
            updater.stage_update(badrow, root=root, logs_dir=root / "logs",
                                 rollback=True)
        # forward rejects a zip that isn't newer than this version
        same_blob = self._zip_bytes("1.1.6")
        samerel = {"ok": True, "current": "1.1.6", "latest": "1.1.6",
                   "update_available": True,
                   "assets": [{"name": "FTA-v1.1.6.zip",
                               "url": "https://x/FTA-v1.1.6.zip",
                               "size": len(same_blob),
                               "digest": "sha256:" + hashlib.sha256(same_blob).hexdigest()}]}
        with mock.patch.object(net, "fetch_bytes", return_value=same_blob), \
                self.assertRaises(ValueError):
            updater.stage_update(samerel, root=root, logs_dir=root / "logs")

        # restore_rollback_settings: put back reset/dropped keys, keep hand changes
        settings_file = root / "config" / "settings.json"
        settings_file.write_text(json.dumps({
            "theme": "dark", "beta_updates": False, "auto_retry": 2,
            "extra_unknown": 1}), encoding="utf-8")
        backup.write_text(json.dumps({
            "theme": "light", "beta_updates": True, "skipped_version": "9.9",
            "auto_retry": 5, "custom_only": 1}), encoding="utf-8")
        (root / "config" / "settings.json.pre-rollback.version").write_text(
            "1.2.0", encoding="utf-8")
        logs = []
        self.assertTrue(updater.restore_rollback_settings(log=logs.append,
                                                          base=root))
        saved = json.loads(settings_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["theme"], "light")
        self.assertIs(saved["beta_updates"], True)
        self.assertEqual(saved["skipped_version"], "9.9")
        self.assertEqual(saved["auto_retry"], 2)  # changed by hand: kept
        self.assertTrue((root / "config" /
                         "settings.json.pre-rollback.restored").is_file())
        self.assertTrue((root / "config" /
                         "settings.json.pre-rollback.restored.version").is_file())
        self.assertTrue(any("Your settings from v1.2.0 are back" in line
                            for line in logs))
        # backup from an older version is left alone
        backup.write_text(json.dumps({"theme": "light"}), encoding="utf-8")
        (root / "config" / "settings.json.pre-rollback.version").write_text(
            "1.1.0", encoding="utf-8")
        self.assertFalse(updater.restore_rollback_settings(log=logs.append,
                                                           base=root))

        # finish_pending_update resolves/keeps the marker
        pending.write_text(json.dumps({"version": "1.1.6", "rollback": True}),
                           encoding="utf-8")
        stage_dir = root / "logs" / "fta-update-1.1.6-x"
        stage_dir.mkdir(parents=True, exist_ok=True)
        (stage_dir / "apply_update.py").write_text("x", encoding="utf-8")
        logs = []
        updater.finish_pending_update(log=logs.append, base=root)
        self.assertFalse(pending.exists())
        self.assertFalse(stage_dir.exists())
        self.assertTrue(any("roll-back to v1.1.6 finished" in line
                            for line in logs))
        pending.write_text(json.dumps({"version": "1.2.0"}), encoding="utf-8")
        logs = []
        updater.finish_pending_update(log=logs.append, base=root)
        self.assertTrue(pending.exists())
        self.assertTrue(any("didn't finish installing" in line for line in logs))
        pending.write_text(json.dumps({"version": "1.0.0"}), encoding="utf-8")
        logs = []
        updater.finish_pending_update(log=logs.append, base=root)
        self.assertFalse(pending.exists())
        self.assertEqual(logs, [])

    def test_install_selfcheck_cleans_repairs_and_restores(self):
        from fta import net, updater
        base = Path(self.tmp.name) / "inst"
        base.mkdir()
        self._write_shipped(base, "1.1.6")
        (base / "config").mkdir()
        (base / "config" / "settings.json").write_text("{bad", encoding="utf-8")
        (base / "bin").mkdir()
        (base / "bin" / "yt-dlp.exe").write_bytes(b"")
        (base / "bin" / "N_m3u8DL-RE.exe").write_bytes(b"")
        self.assertTrue(updater._install_check_due(base=base))
        logs = []
        found = updater.install_selfcheck(log=logs.append, base=base)
        self.assertTrue((base / "config" / "settings.json.broken").is_file())
        self.assertFalse((base / "bin" / "yt-dlp.exe").exists())
        self.assertFalse((base / "bin" / "N_m3u8DL-RE.exe").exists())
        self.assertTrue(any("Settings didn't parse" in x for x in found))
        self.assertTrue(any("0-byte stub" in x for x in found))
        self.assertEqual(json.loads((base / "bin" / ".install-check.json")
                                    .read_text(encoding="utf-8")),
                         {"last": "1.1.6"})
        self.assertFalse(updater._install_check_due(base=base))
        # stale launcher is replaced from the raw release tag
        (base / "FTA.bat").write_text(
            "@echo off\r\nrem FTA-bat-version: 1.1.2\r\n", encoding="ascii")
        good_bat = b"@echo off\r\nrem FTA-bat-version: 1.1.6\r\n"
        logs = []
        with mock.patch.object(net, "fetch_bytes", return_value=good_bat) as fb:
            updater.install_selfcheck(log=logs.append, base=base)
        fb.assert_called_once()
        self.assertIn("FTA-bat-version: 1.1.6",
                      (base / "FTA.bat").read_text(encoding="ascii"))
        self.assertIn("1.1.2", (base / "FTA.bat.bak").read_text(encoding="ascii"))
        self.assertTrue(any("was from an older version" in x for x in logs))
        # a missing shipped file is restored from this version's release zip
        (base / "LICENSE").unlink()
        blob = self._zip_bytes("1.1.6")
        tag_data = {"assets": [
            {"name": "FTA-v1.1.6.zip",
             "browser_download_url": "https://example.test/FTA-v1.1.6.zip",
             "digest": "sha256:" + hashlib.sha256(blob).hexdigest()},
            {"name": "SHA256SUMS.txt",
             "browser_download_url": "https://example.test/SHA256SUMS.txt"}]}
        logs = []
        with mock.patch.object(net, "fetch_text",
                               return_value=json.dumps(tag_data)) as ft, \
                mock.patch.object(net, "fetch_bytes", return_value=blob) as fb:
            updater.install_selfcheck(log=logs.append, base=base)
        self.assertTrue(ft.called and fb.called)
        self.assertTrue((base / "LICENSE").is_file())
        self.assertIn("GPL 1.1.6", (base / "LICENSE").read_text(encoding="utf-8"))
        self.assertTrue(any("restored LICENSE from the release zip" in x
                            for x in logs))
        self.assertFalse((base / "logs" / "fta-selfcheck").exists())

    def test_tool_update_backup_restore_and_force_install(self):
        from fta import bootstrap
        b = config.bin_dir()
        b.mkdir(parents=True, exist_ok=True)
        (b / "ffmpeg.exe").write_text("old-ffmpeg", encoding="utf-8")
        (b / "ffprobe.exe").write_text("old-ffprobe", encoding="utf-8")
        old_mtime = time.time() - 40 * 86400
        os.utime(b / "ffmpeg.exe", (old_mtime, old_mtime))
        os.utime(b / "ffprobe.exe", (old_mtime, old_mtime))
        calls = []

        def fake_install(force=False):
            calls.append(force)
            (b / "ffmpeg.exe").write_text("new-ffmpeg", encoding="utf-8")
            (b / "ffprobe.exe").write_text("new-ffprobe", encoding="utf-8")
        with mock.patch.object(bootstrap, "latest_tool_ref", return_value="ref1"), \
                mock.patch.object(bootstrap, "install_ffmpeg", side_effect=fake_install), \
                mock.patch.object(bootstrap, "tool_version", return_value="ffmpeg version 7"):
            self.assertEqual(bootstrap.update_tool("ffmpeg", log=lambda t: None), "updated")
        self.assertEqual(calls, [True])
        self.assertEqual((b / "ffmpeg.exe").read_text(encoding="utf-8"), "new-ffmpeg")
        self.assertFalse((b / ".old" / "ffmpeg").exists())
        versions = json.loads((b / ".tool-versions.json").read_text(encoding="utf-8"))
        self.assertEqual(versions.get("ffmpeg"), "ref1")
        with mock.patch.object(bootstrap, "latest_tool_ref", return_value="ref1"):
            self.assertEqual(bootstrap.update_tool("ffmpeg", log=lambda t: None), "same")

        def broken_install(force=False):
            raise RuntimeError("download broke")
        with mock.patch.object(bootstrap, "latest_tool_ref", return_value="ref2"), \
                mock.patch.object(bootstrap, "install_ffmpeg", side_effect=broken_install):
            res = bootstrap.update_tool("ffmpeg", log=lambda t: None)
        self.assertTrue(res.startswith("kept the old version"), res)
        self.assertEqual((b / "ffmpeg.exe").read_text(encoding="utf-8"), "new-ffmpeg")
        self.assertEqual((b / "ffprobe.exe").read_text(encoding="utf-8"), "new-ffprobe")

        (b / "N_m3u8DL-RE.exe").write_text("old", encoding="utf-8")
        os.utime(b / "N_m3u8DL-RE.exe", (old_mtime, old_mtime))

        def fake_nm(force=False):
            calls.append(("nm", force))
            (b / "N_m3u8DL-RE.exe").write_text("new-nm", encoding="utf-8")
        old_tf = bootstrap.TOOL_FILES
        try:
            bootstrap.TOOL_FILES = {
                "N_m3u8DL-RE": (("N_m3u8DL-RE.exe",), "install_nm3u8dl", 7)}
            with mock.patch.object(bootstrap, "latest_tool_ref", return_value="nmref1"), \
                    mock.patch.object(bootstrap, "install_nm3u8dl", side_effect=fake_nm), \
                    mock.patch.object(bootstrap, "tool_version", return_value="N_m3u8DL-RE v1"):
                res = bootstrap.update_all_tools(log=lambda t: None, force=True)
                self.assertEqual(res, {"N_m3u8DL-RE": "updated"})
                self.assertTrue((b / ".last-tool-update").is_file())
                with mock.patch.object(bootstrap, "update_tool") as ut:
                    self.assertEqual(bootstrap.update_all_tools(log=lambda t: None), {})
                    ut.assert_not_called()
        finally:
            bootstrap.TOOL_FILES = old_tf

        with mock.patch.object(bootstrap, "_find", return_value="C:/bin/yt-dlp.exe"), \
                mock.patch.object(bootstrap, "_download") as dl:
            bootstrap.install_ytdlp()
        dl.assert_not_called()
        asset = {"name": "yt-dlp.exe",
                 "browser_download_url": "https://example.test/yt-dlp.exe",
                 "digest": "sha256:" + "a" * 64}
        with mock.patch.object(bootstrap, "_find", return_value="C:/bin/yt-dlp.exe"), \
                mock.patch.object(bootstrap, "_gh_asset", return_value=asset) as ga, \
                mock.patch.object(bootstrap, "_download") as dl:
            bootstrap.install_ytdlp(force=True)
        ga.assert_called_once()
        dl.assert_called_once()
        self.assertEqual(dl.call_args.args[1], config.bin_dir() / "yt-dlp.exe")
        self.assertEqual(dl.call_args.kwargs["expected_sha256"], "sha256:" + "a" * 64)

    def test_power_sleep_labels_and_commands(self):
        from fta import power

        def run_out(text, rc=0):
            return mock.Mock(returncode=rc, stdout=text, stderr="")
        avail = ("The following sleep states are available on this system:\n"
                 "    Standby (S3)\n    Hibernate\n\n"
                 "The following sleep states are not available on this system:\n"
                 "    Fast Startup\n")
        with mock.patch("subprocess.run", return_value=run_out(avail)):
            self.assertIs(power.hibernation_available(), True)
            self.assertEqual(power.sleep_label(), "Hibernate")
        notavail = ("The following sleep states are available on this system:\n"
                    "    Standby (S3)\n\n"
                    "The following sleep states are not available on this system:\n"
                    "    Hibernate\n")
        with mock.patch("subprocess.run", return_value=run_out(notavail)):
            self.assertIs(power.hibernation_available(), False)
            self.assertEqual(power.sleep_label(), "Sleep")
        with mock.patch("subprocess.run", return_value=run_out("garbage")):
            self.assertIsNone(power.hibernation_available())
            self.assertEqual(power.sleep_label(), power.UNCERTAIN_SLEEP_LABEL)
        with mock.patch("subprocess.run", side_effect=OSError("no powercfg")):
            self.assertIsNone(power.hibernation_available())
        with mock.patch.object(power.os, "name", "nt"), \
                mock.patch("subprocess.Popen") as pop:
            self.assertTrue(power.power_now("Shut down"))
            self.assertEqual(pop.call_args.args[0], ["shutdown", "/s", "/t", "0"])
            self.assertTrue(power.power_now("Sleep"))
            self.assertIn("SetSuspendState", pop.call_args.args[0][1])
            self.assertFalse(power.power_now("Nothing"))
            self.assertEqual(pop.call_count, 2)

    def test_single_instance_lock(self):
        import subprocess as sp
        from fta import lock
        base = Path(self.tmp.name) / "lockbase"
        base.mkdir()
        lock.release()
        logs = []
        self.assertTrue(lock.acquire(base, log=logs.append))
        try:
            self.assertTrue((base / ".running").is_file())
            self.assertEqual(lock._HELD.get("path"), str(base / ".running"))
        finally:
            lock.release()
        self.assertFalse((base / ".running").exists())
        lock.release()  # idempotent
        with mock.patch.object(lock.os, "open", side_effect=OSError("read-only")):
            self.assertTrue(lock.acquire(base, log=logs.append))
        self.assertTrue(any("single-copy lock" in x for x in logs))
        self.assertTrue(lock._held_elsewhere(str(base / ".running"),
                                             OSError("busy")))
        with mock.patch.object(lock, "_read_lock_byte", return_value=b"1\n"):
            self.assertFalse(lock._held_elsewhere(str(base / ".running"),
                                                  OSError("busy")))
        # another live process holding the range refuses the second copy
        code = ("import sys, time; sys.path.insert(0, %r); from fta import lock; "
                "print('READY' if lock.acquire(%r) else 'NO', flush=True); "
                "time.sleep(30)" % (str(ROOT), str(base)))
        child = sp.Popen([sys.executable, "-c", code], stdout=sp.PIPE, text=True)
        try:
            line = child.stdout.readline().strip()
            self.assertEqual(line, "READY")
            self.assertFalse(lock.acquire(base, log=logs.append))
        finally:
            try:
                child.stdout.close()
            except Exception:
                pass
            child.terminate()
            try:
                child.wait(timeout=10)
            except Exception:
                child.kill()

    def test_app_presets_apply_save_rename_delete(self):
        from fta.gui import app as app_mod

        class V:
            def __init__(self, v=""):
                self.v = v

            def get(self):
                return self.v

            def set(self, v):
                self.v = v

        class CB:
            def __init__(self):
                self.values = []

            def configure(self, **kw):
                self.values = kw.get("values", self.values)
        app = object.__new__(app_mod.FtaApp)
        app.smoke = True
        app.root = None
        app._preset_sel = V("")
        app._preset_current = ""
        app.cb_presets = CB()
        app.log = mock.Mock()
        after = []
        app._after_settings = lambda: after.append("reloaded")
        config.save_settings({"download_dir": "D:/keep"})
        app._preset_apply("Audio only")
        cfg = config.settings()
        self.assertTrue(cfg["audio_only"])
        self.assertEqual(cfg["audio_format"], "m4a")
        self.assertEqual(cfg["subtitle_mode"], "none")
        self.assertEqual(cfg["download_dir"], "D:/keep")
        self.assertEqual(app._preset_sel.get(), "Audio only")
        self.assertEqual(after, ["reloaded"])
        config.save_settings({"quality_preference": "720p",
                              "container_preference": "mp4",
                              "audio_only": False, "max_concurrent": 3})
        with mock.patch.object(app_mod.simpledialog, "askstring",
                               return_value="My preset"):
            app._preset_save_as()
        presets = config.presets_from_settings()
        self.assertIn("My preset", presets)
        self.assertNotIn("download_dir", presets["My preset"])
        self.assertEqual(presets["My preset"]["quality_preference"], "720p")
        self.assertEqual(presets["My preset"]["max_concurrent"], "3")
        self.assertIs(presets["My preset"]["audio_only"], False)
        with mock.patch.object(app_mod.simpledialog, "askstring",
                               return_value="Renamed"):
            app._preset_rename()
        presets = config.presets_from_settings()
        self.assertIn("Renamed", presets)
        self.assertNotIn("My preset", presets)
        self.assertEqual(app._preset_sel.get(), "Renamed")
        with mock.patch.object(app_mod.messagebox, "askyesno", return_value=True):
            app._preset_delete()
        self.assertNotIn("Renamed", config.presets_from_settings())
        self.assertEqual(app._preset_sel.get(), "")

    def test_size_estimates_and_start_later_and_when_done(self):
        from fta import sizes
        from fta.gui import app as app_mod
        self.assertEqual(sizes.sizes_from_output("12345\n"), 12345)
        self.assertEqual(sizes.sizes_from_output(
            '[{"filesize": 1000}, {"filesize_approx": 24}]'), 1024)
        self.assertIsNone(sizes.sizes_from_output("NA\n"))
        self.assertEqual(sizes.size_text(None), "?")
        self.assertEqual(sizes.size_text(0), "?")
        self.assertEqual(sizes.size_text(500 * 1024), "< 1 MB")
        self.assertEqual(sizes.size_text(500 * 1024 ** 2), "500 MB")
        self.assertEqual(sizes.size_text(int(1.5 * 1024 ** 3)), "1.5 GB")
        fake_run = mock.Mock(return_value=mock.Mock(returncode=0, stdout="2048\n"))
        with mock.patch.object(sizes.subprocess, "run", fake_run):
            n = sizes.probe_size("https://example.test/v",
                                 {"quality_preference": "720p",
                                  "audio_only": False}, exe="C:/bin/yt-dlp.exe")
        self.assertEqual(n, 2048)
        args = fake_run.call_args.args[0]
        self.assertIn("--print", args)
        self.assertIn(sizes.SIZE_PRINT, args)
        self.assertIn("best[height<=720]/best", args)
        fake_run2 = mock.Mock(return_value=mock.Mock(returncode=0, stdout="2048\n"))
        with mock.patch.object(sizes.subprocess, "run", fake_run2):
            sizes.probe_size("https://example.test/a", {"audio_only": True},
                             exe="C:/bin/yt-dlp.exe")
        self.assertIn("bestaudio/best", fake_run2.call_args.args[0])

        class FakeItem:
            def __init__(self, iid, status="queued",
                         url="https://example.test/v"):
                self.id = iid
                self.status = status
                self.url = url
                self.size = ""
                self.size_bytes = None
                self.audio_only = False

        class FakeTree:
            def __init__(self):
                self.set_calls = []

            def exists(self, iid):
                return True

            def set(self, iid, col, val):
                self.set_calls.append((iid, col, val))

        class FakeLabel:
            def __init__(self):
                self.text = ""

            def configure(self, text=""):
                self.text = text

        class FakeQ:
            def __init__(self, items):
                self.paused = False
                self.items = items

            def active_count(self):
                return sum(1 for i in self.items
                           if i.status in ("queued", "resolving", "downloading"))

            def is_paused(self):
                return self.paused

            def pause(self):
                self.paused = True

            def resume(self):
                self.paused = False

        class FakeRoot:
            def __init__(self):
                self.after_calls = []
                self.cancelled = []

            def after(self, ms, fn):
                self.after_calls.append((ms, fn))
                return "aid1"

            def after_cancel(self, aid):
                self.cancelled.append(aid)

        class Btn:
            def __init__(self):
                self.text = ""

            def configure(self, text=""):
                self.text = text

        app = object.__new__(app_mod.FtaApp)
        app.smoke = True
        app._items = {"a": FakeItem("a")}
        app.tree = FakeTree()
        app.count_lbl = FakeLabel()
        app.q = FakeQ(list(app._items.values()))
        app._apply_size("a", "500 MB", 500 * 1024 ** 2)
        self.assertEqual(app.tree.set_calls, [("a", "size", "500 MB")])
        self.assertEqual(app._items["a"].size_bytes, 500 * 1024 ** 2)
        self.assertIn("500 MB", app.count_lbl.text)
        app._items["b"] = FakeItem("b", status="done")
        app._items["b"].size_bytes = 999
        self.assertEqual(app._queued_bytes(), 500 * 1024 ** 2)
        app.root = FakeRoot()
        app.btn_pause = Btn()
        app.b_later = Btn()
        app.log = mock.Mock()
        app.status_lbl = FakeLabel()
        app._timed_start_paused = False
        ok = app._timed_start_set("09", "30", "tomorrow")
        self.assertTrue(ok)
        self.assertEqual(app._timed_start_when, "09:30 tomorrow")
        self.assertTrue(app.q.paused)
        self.assertEqual(app.b_later.text, "Cancel start")
        self.assertEqual(app.btn_pause.text, "Resume queue")
        self.assertEqual(len(app.root.after_calls), 1)
        self.assertGreaterEqual(app.root.after_calls[0][0], 1000)
        self.assertEqual(app.root.after_calls[0][1], app._timed_start_go)
        app._timed_start_cancel()
        self.assertFalse(app.q.paused)
        self.assertEqual(app.b_later.text, "Start later")
        self.assertEqual(app.btn_pause.text, "Pause queue")
        self.assertEqual(app.root.cancelled, ["aid1"])
        app.log.info.assert_any_call("Cancelled the timed start.")
        fixed = time.mktime((2026, 1, 2, 12, 0, 0, 0, 0, -1))
        with mock.patch.object(app_mod.time, "time", return_value=fixed), \
                mock.patch.object(app_mod.time, "localtime",
                                  return_value=time.localtime(fixed)), \
                mock.patch.object(app_mod.messagebox, "showinfo") as info:
            self.assertFalse(app._timed_start_set("11", "00", "today"))
            info.assert_called_once()
            self.assertIn("already gone", info.call_args.args[1])
            self.assertTrue(app._timed_start_set("13", "00", "today"))
        app._timed_start_cancel()
        app._items["a"].status = "queued"
        app._items["a"].size_bytes = None
        app.q.items = [app._items["a"]]
        app._timed_start_paused = True
        app._timed_start_when = "09:30 tomorrow"
        app.q.paused = True
        app._timed_start_go()
        self.assertFalse(app.q.paused)
        self.assertEqual(app.b_later.text, "Start later")
        app.log.info.assert_any_call(
            "It's 09:30 tomorrow - starting the queue as planned.")
        app._items["a"].status = "done"
        app.q.items = [app._items["a"]]
        app._timed_start_paused = True
        app._timed_start_when = "09:30 tomorrow"
        app.q.paused = True
        app._timed_start_go()
        self.assertFalse(app.q.paused)
        self.assertTrue(any("nothing is queued" in str(c)
                            for c in app.log.info.call_args_list))

        app = object.__new__(app_mod.FtaApp)
        app.smoke = True
        app.log = mock.Mock()
        app._items = {"a": FakeItem("a", status="done")}
        app.q = FakeQ(list(app._items.values()))
        app._when_done_window = lambda: None
        app.root = FakeRoot()
        powered = []
        app._power_now = lambda mode: powered.append(mode)
        with mock.patch("fta.power.sleep_label", return_value="Hibernate"):
            app._when_done_begin("Sleep")
            self.assertEqual(app._when_done_mode, "Sleep")
            self.assertEqual(app._when_done_word, "Hibernate")
            self.assertEqual(app._when_done_doing(capital=True), "Hibernating")
            app.log.info.assert_any_call(
                "The queue is done: hibernating in 60 seconds - press Cancel to stay up.")
            app._when_done_left = 1
            app._when_done_tick()
        self.assertEqual(powered, ["Sleep"])
        self.assertFalse(hasattr(app, "_when_done_mode"))
        app.log.info.assert_any_call("The queue is done - hibernating now.")
        app.log = mock.Mock()
        app.root = FakeRoot()
        app._when_done_window = lambda: None
        app._when_done_left = 60
        with mock.patch("fta.power.sleep_label", return_value="Sleep"):
            app._when_done_begin("Shut down")
        app._when_done_cancel()
        app.log.info.assert_any_call("Cancelled - the PC stays on.")
        self.assertFalse(hasattr(app, "_when_done_mode"))
        app.log = mock.Mock()
        app.q.items = [FakeItem("b", status="error")]
        app._when_done_begin("Sleep")
        app.log.info.assert_any_call(
            "The queue is done, but something failed, so the PC stays on.")
        self.assertFalse(hasattr(app, "_when_done_mode"))
        app_pw = object.__new__(app_mod.FtaApp)
        app_pw.log = mock.Mock()
        with mock.patch("fta.power.power_now", return_value=True) as pp, \
                mock.patch("fta.power.sleep_label", return_value="Hibernate"):
            app_pw._power_now("Shut down")
            app_pw._power_now("Sleep")
        app_pw.log.info.assert_any_call("Shutting down the PC now.")
        app_pw.log.info.assert_any_call("Hibernating the PC now.")
        self.assertEqual(pp.call_args_list[0].args[0], "Shut down")

    def test_app_layout_remember_and_restore(self):
        from fta.gui import app as app_mod

        class FakeTree:
            def __init__(self, cols, widths):
                self.cols = list(cols)
                self.widths = dict(widths)

            def __getitem__(self, key):
                if key == "columns":
                    return tuple(self.cols)
                raise KeyError(key)

            def column(self, cid, option=None, **kw):
                if "width" in kw:
                    self.widths[cid] = int(kw["width"])
                    return None
                if option == "width":
                    return self.widths.get(cid, 0)
                return None

        class FakeNb:
            def __init__(self, selected=0):
                self._tabs = ["home", "queue", "lib", "services", "log"]
                self._sel = selected

            def tabs(self):
                return tuple(self._tabs)

            def index(self, x):
                if isinstance(x, int):
                    return x
                return self._tabs.index(x)

            def select(self, x=None):
                if x is None:
                    return self._sel
                self._sel = self.index(x)
                return self._sel

        class FakeRoot:
            def __init__(self):
                self.w = 0
                self.h = 0
                self.x = 0
                self.y = 0
                self.geom = ""

            def winfo_width(self):
                return self.w

            def winfo_height(self):
                return self.h

            def winfo_x(self):
                return self.x

            def winfo_y(self):
                return self.y

            def winfo_screenwidth(self):
                return 1920

            def winfo_screenheight(self):
                return 1080

            def geometry(self, val):
                self.geom = val
        app = object.__new__(app_mod.FtaApp)
        app.smoke = True
        app.root = FakeRoot()
        app.root.w, app.root.h, app.root.x, app.root.y = 1100, 700, 30, 40
        app.tree = FakeTree(("title", "service", "size", "status",
                             "progress", "error"),
                            {"title": 300, "size": 70})
        app.lib = FakeTree(("at", "service", "title", "files"),
                           {"title": 410})
        app._lib_sort = ("title", True)
        app.nb = FakeNb(selected=1)
        app.services_frame = "services"
        app._log_frame = "log"
        saved = app._remember_layout()
        self.assertEqual(saved["win"], "1100x700+30+40")
        self.assertEqual(saved["cols"]["queue"]["title"], 300)
        self.assertEqual(saved["cols"]["library"]["title"], 410)
        self.assertEqual(saved["sort"]["library"], ["title", True])
        self.assertEqual(saved["tab"], 1)
        cfg = config.settings()
        self.assertEqual(cfg["window_geometry"], "1100x700+30+40")
        self.assertEqual(config.layout_from_settings()["tab"], 1)

        app2 = object.__new__(app_mod.FtaApp)
        app2.smoke = True
        app2.root = FakeRoot()
        app2.tree = FakeTree(app.tree.cols, {})
        app2.lib = FakeTree(app.lib.cols, {})
        app2._lib_sort = ("at", True)
        app2.nb = FakeNb(0)
        app2.simple_mode = False
        app2.services_frame = "services"
        app2._log_frame = "log"
        calls = []
        app2._fill_library = lambda: calls.append(1)
        app2._restore_layout()
        self.assertEqual(app2.root.geom, "1100x700+30+40")
        self.assertEqual(app2.tree.widths["title"], 300)
        self.assertEqual(app2.lib.widths["title"], 410)
        self.assertEqual(app2._lib_sort, ("title", True))
        self.assertEqual(calls, [1])
        self.assertEqual(app2.nb.select(), 1)

        config.save_settings({"layout": json.dumps(
            {"win": "5000x5000+9000+9000", "tab": 99})})
        app3 = object.__new__(app_mod.FtaApp)
        app3.smoke = True
        app3.root = FakeRoot()
        app3.tree = FakeTree(app.tree.cols, {})
        app3.lib = FakeTree(app.lib.cols, {})
        app3._lib_sort = ("at", True)
        app3.nb = FakeNb(0)
        app3.simple_mode = True
        app3.services_frame = "services"
        app3._log_frame = "log"
        app3._fill_library = lambda: None
        app3._restore_layout()
        self.assertEqual(app3.root.geom, "1920x1080+1820+980")
        self.assertEqual(app3.nb.select(), 0)

    def test_cli_rollback_beta_and_update_helpers(self):
        import contextlib
        from fta import updater, cli as fcli, bootstrap
        from fta.gui import dialogs
        row = {"version": "1.2.0", "latest": "1.2.0", "selectable": True,
               "why": "", "assets": [], "page": "https://example.test/r"}
        buf = io.StringIO()
        with mock.patch.object(updater, "rollback_releases", return_value=[row]), \
                mock.patch.object(updater, "stage_update",
                                  return_value={"staged": True}) as st, \
                mock.patch.object(updater, "start_installer") as si, \
                contextlib.redirect_stdout(buf):
            rc = fcli.main(["update", "--rollback", "1.2.0"])
        self.assertEqual(rc, 0)
        self.assertIn("update staged", buf.getvalue())
        st.assert_called_once_with(row, rollback=True)
        si.assert_called_once()
        buf = io.StringIO()
        with mock.patch.object(updater, "rollback_releases",
                               return_value=[dict(row, selectable=False,
                                                  why="this one", current=True)]), \
                contextlib.redirect_stdout(buf):
            self.assertEqual(fcli.main(["update", "--rollback", "1.2.0"]), 1)
        self.assertIn("can't install v1.2.0", buf.getvalue())
        res = {"ok": True, "current": "1.1.4", "latest": "1.1.5",
               "update_available": True, "prerelease": True, "url": "",
               "notes": "", "assets": []}
        with mock.patch.object(updater, "check", return_value=res) as chk, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fcli.main(["update", "--check", "--beta"]), 0)
        chk.assert_called_once_with(beta=True)
        with mock.patch.object(updater, "install_selfcheck",
                               return_value=[]) as sc, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fcli.main(["update", "--self-check"]), 0)
        sc.assert_called_once()
        with mock.patch.object(bootstrap, "update_all_tools",
                               return_value={"ffmpeg": "same"}) as ua, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(fcli.main(["update", "--tools"]), 0)
        self.assertTrue(ua.call_args.kwargs.get("force"))
        dialogs._skip_update_version("2.0.0")
        self.assertEqual(config.settings()["skipped_version"], "2.0.0")

    def test_when_done_label_helpers(self):
        from fta.gui import dialogs
        with mock.patch("fta.power.sleep_label", return_value="Hibernate"):
            vals, word = dialogs._when_done_choices()
        self.assertEqual(vals, ["Nothing", "Hibernate", "Shut down"])
        self.assertEqual(word, "Hibernate")
        self.assertEqual(dialogs._when_done_shown("Sleep", "Hibernate"), "Hibernate")
        self.assertEqual(dialogs._when_done_shown("Nothing", "Hibernate"), "Nothing")
        self.assertEqual(dialogs._when_done_shown("Shut down", "Hibernate"), "Shut down")
        self.assertEqual(dialogs._when_done_stored("Hibernate", "Hibernate"), "Sleep")
        self.assertEqual(dialogs._when_done_stored("Shut down", "Hibernate"), "Shut down")
        self.assertEqual(dialogs._when_done_stored("junk", "Hibernate"), "Nothing")
        self.assertEqual(dialogs._when_done_stored("Sleep", "Hibernate"), "Sleep")
        with mock.patch("fta.power.sleep_label", return_value="Sleep"):
            vals2, word2 = dialogs._when_done_choices()
        self.assertEqual(vals2, ["Nothing", "Sleep", "Shut down"])
        self.assertEqual(word2, "Sleep")
        self.assertEqual(dialogs._when_done_shown("Sleep", "Sleep"), "Sleep")
        self.assertEqual(dialogs._when_done_stored("Sleep", "Sleep"), "Sleep")

    def test_rollback_stage_accepts_zip_only_row_and_derives_sums_url(self):
        from fta import net, updater
        root = Path(self.tmp.name) / "ziponly"
        (root / "config").mkdir(parents=True)
        (root / "config" / "settings.json").write_text(
            '{"theme": "dark"}', encoding="utf-8")
        blob = self._zip_bytes("1.2.0")
        digest = hashlib.sha256(blob).hexdigest()
        zurl = "https://example.test/releases/v1.2.0/FTA-v1.2.0.zip"
        row = {"version": "1.2.0", "zip": zurl,
               "page": "https://example.test/r"}
        seen = []

        def fake_text(url, **kw):
            seen.append(url)
            return "%s  FTA-v1.2.0.zip\n" % digest
        with mock.patch.object(net, "fetch_text", side_effect=fake_text), \
                mock.patch.object(net, "fetch_bytes", return_value=blob):
            staged = updater.stage_update(row, root=root,
                                          logs_dir=root / "logs", rollback=True)
        self.assertEqual(staged["version"], "1.2.0")
        self.assertTrue(staged.get("rollback"))
        self.assertIn("https://example.test/releases/v1.2.0/SHA256SUMS.txt",
                      seen)
        self.assertTrue((root / "config" / "settings.json.pre-rollback").is_file())

    def test_selfcheck_restores_missing_bat(self):
        from fta import net, updater
        base = Path(self.tmp.name) / "inst2"
        base.mkdir()
        self._write_shipped(base, "1.1.6")
        (base / "FTA.bat").unlink()
        good = b"@echo off\r\nrem FTA-bat-version: 1.1.6\r\n"
        logs = []
        with mock.patch.object(net, "fetch_bytes", return_value=good) as fb:
            updater.install_selfcheck(log=logs.append, base=base)
        fb.assert_called_once()
        self.assertTrue((base / "FTA.bat").is_file())
        self.assertIn("FTA-bat-version: 1.1.6",
                      (base / "FTA.bat").read_text(encoding="ascii"))
        self.assertTrue(any("was missing - restored it from the release" in x
                            for x in logs))

    def test_app_startup_maintenance_hooks(self):
        from fta.gui import app as app_mod
        from fta import updater

        class SyncThread:
            def __init__(self, target=None, **kw):
                self.target = target

            def start(self):
                if self.target:
                    self.target()
        app = object.__new__(app_mod.FtaApp)
        app.log = mock.Mock()
        with mock.patch.object(updater, "restore_rollback_settings") as rr, \
                mock.patch.object(updater, "finish_pending_update") as fp, \
                mock.patch.object(updater, "_install_check_due", return_value=False):
            app._startup_maintenance()
        rr.assert_called_once_with(log=app.log.info)
        fp.assert_called_once_with(log=app.log.info)
        with mock.patch.object(updater, "restore_rollback_settings"), \
                mock.patch.object(updater, "finish_pending_update"), \
                mock.patch.object(updater, "_install_check_due", return_value=True), \
                mock.patch.object(updater, "install_selfcheck") as sc, \
                mock.patch.object(app_mod.threading, "Thread", SyncThread):
            app._startup_maintenance()
        sc.assert_called_once_with(log=app.log.info)

    def test_app_minute_tick_respects_skipped_version(self):
        from fta.gui import app as app_mod
        from fta import updater

        class SyncThread:
            def __init__(self, target=None, **kw):
                self.target = target

            def start(self):
                if self.target:
                    self.target()

        class Label:
            def configure(self, text=""):
                pass

        class Q:
            items = []
        app = object.__new__(app_mod.FtaApp)
        app.smoke = True
        app._tick = 0
        app._last_relay_check = time.time()
        app._last_watch_check = time.time()
        app._last_update_check = 0
        app._scheduled_day = None
        app.log = mock.Mock()
        app.status_lbl = Label()
        app.q = Q()
        app._ui_call = lambda fn: fn()
        app._note_update_available = mock.Mock()
        res = {"ok": True, "current": "1.1.4", "latest": "2.0.0",
               "update_available": True}
        config.save_settings({"check_updates": True,
                              "skipped_version": "2.0.0"})
        with mock.patch.object(updater, "check", return_value=res) as chk, \
                mock.patch.object(app_mod.threading, "Thread", SyncThread), \
                mock.patch("fta.dvr.tick", return_value={}):
            app._on_minute_tick()
        chk.assert_called_once()
        app._note_update_available.assert_not_called()
        config.save_settings({"skipped_version": ""})
        app._last_update_check = 0
        app._tick = 0
        with mock.patch.object(updater, "check", return_value=res), \
                mock.patch.object(app_mod.threading, "Thread", SyncThread), \
                mock.patch("fta.dvr.tick", return_value={}):
            app._on_minute_tick()
        app._note_update_available.assert_called_once_with("2.0.0")

    def test_app_size_soon_cache_and_setting(self):
        from fta.gui import app as app_mod
        from fta import sizes

        class Item:
            def __init__(self, iid, url):
                self.id = iid
                self.url = url
                self.status = "queued"
                self.audio_only = False
                self.size = ""
                self.size_bytes = None
        app = object.__new__(app_mod.FtaApp)
        app.smoke = False
        app._items = {"a": Item("a", "https://example.test/a"),
                      "b": Item("b", "https://example.test/b")}
        app._apply_size = mock.Mock()
        key = app._size_key("https://example.test/a", False)
        app._size_cache = {key: 123456}
        config.save_settings({"size_estimates": True, "audio_only": False})
        app._size_soon("a")
        app._apply_size.assert_called_once_with("a", sizes.size_text(123456),
                                                123456)
        self.assertFalse(getattr(app, "_size_started", False))
        app._items["a"].status = "downloading"
        app._size_soon("a")
        self.assertEqual(app._apply_size.call_count, 1)
        config.save_settings({"size_estimates": False})
        app._size_soon("b")
        self.assertFalse(getattr(app, "_size_started", False))
        self.assertEqual(app._apply_size.call_count, 1)

    def test_app_presets_menu_lists_names_and_actions(self):
        from fta.gui import app as app_mod

        class Menu:
            def __init__(self):
                self.items = []

            def add_command(self, **kw):
                self.items.append(("cmd", kw.get("label"), kw.get("state"),
                                   kw.get("command")))

            def add_separator(self):
                self.items.append(("sep",))
        app = object.__new__(app_mod.FtaApp)
        menu = Menu()
        app._fill_presets_menu(menu)
        labels = [i[1] for i in menu.items
                  if i[0] == "cmd" and i[1] != "(no saved presets)"]
        self.assertIn("Best quality (MKV)", labels)
        self.assertIn("Audio only", labels)
        for act in app_mod.PRESET_ACTIONS:
            self.assertIn(act, labels)

    def test_when_done_refuses_canceled(self):
        from fta.gui import app as app_mod

        class Item:
            status = "canceled"

        class Q:
            items = [Item()]

            def active_count(self):
                return 0
        app = object.__new__(app_mod.FtaApp)
        app.smoke = True
        app.log = mock.Mock()
        app.q = Q()
        app._when_done_begin("Sleep")
        app.log.info.assert_any_call(
            "The queue is done, but a download was canceled, so the PC stays on.")
        self.assertFalse(hasattr(app, "_when_done_mode"))


class ThemeTests(unittest.TestCase):
    def test_palettes_complete_and_resolution(self):
        from fta.gui import theme
        keys = ("bg", "panel", "panel2", "fg", "muted", "accent",
                "accent_active", "on_accent", "good", "bad", "warn",
                "border", "active_bg", "select", "row_alt")
        for name in ("dark", "light"):
            for k in keys:
                self.assertIn(k, theme.PALETTES[name], (name, k))
        self.assertEqual(theme.resolve("dark"), "dark")
        self.assertEqual(theme.resolve("light"), "light")
        self.assertEqual(theme.resolve("nonsense"), "dark")
        self.assertIn(theme.resolve("system"), ("dark", "light"))
        self.assertEqual(config.DEFAULTS.get("theme"), "dark")
        old = dict(theme.current())
        try:
            pal = theme.set_theme("light")
            self.assertEqual(theme.color("bg"), pal["bg"])
            kw = theme.text_kw()
            self.assertEqual(kw["bg"], pal["panel"])
            self.assertEqual(kw["fg"], pal["fg"])
        finally:
            theme.set_theme("dark")
            theme._CURRENT.update(old)


class CatalogueAndExtrasTests(TempHome):
    def test_ytdlp_catalogue_merged_after_curated(self):
        cat = registry.catalogue_services()
        cur = registry.curated_services()
        self.assertGreaterEqual(len(cat), 1700)
        self.assertGreaterEqual(len(cur), 1028)
        self.assertEqual(len(registry.all_services()), len(cat) + len(cur))
        ids = [s.id for s in registry.all_services()]
        self.assertEqual(len(ids), len(set(ids)))
        for s in cat:
            self.assertEqual(s.origin, "yt-dlp")
            self.assertEqual(s.engine, "yt-dlp")
            self.assertEqual(s.resolver, "")
        self.assertEqual(registry.match("https://7plus.com.au/show/x").id, "7plus")
        self.assertEqual(registry.match("https://www.netflix.com/title/1").id, "netflix")
        self.assertIsNone(registry.match("https://example.invalid/x"))

    def test_learn_host_persists_and_reloads(self):
        path = config.data_dir() / "ytdlp_hosts.json"
        try:
            path.unlink()
        except OSError:
            pass
        try:
            host = registry.learn_host("TenPlay", "https://learned-ten.example/v/1")
            self.assertEqual(host, "learned-ten.example")
            got = registry.match("https://www.learned-ten.example/v/1")
            self.assertEqual(got.id, "ytdlp-tenplay")
            self.assertEqual(got.origin, "yt-dlp")
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertIn("learned-ten.example", data["ytdlp-tenplay"])
            registry.reload()
            self.assertEqual(registry.match("https://learned-ten.example/v/1").id,
                             "ytdlp-tenplay")
            # curated services still win on their own hosts
            self.assertEqual(registry.match("https://10.com.au/x").id, "10play")
            self.assertEqual(registry.learn_host("TenPlay", "https://learned-ten.example/x"),
                             "")
            self.assertEqual(registry.learn_host("Generic", "https://x.example/y"), "")
        finally:
            try:
                path.unlink()
            except OSError:
                pass
            registry.reload()

    def test_ytdlp_settings_normalized_and_persisted(self):
        config.save_settings({"ytdlp_impersonate": "chrome", "ytdlp_xff": "US",
                              "ytdlp_extractor_args": "a:b", "ytdlp_downloader": "aria2c",
                              "ytdlp_cookies_from_browser": "firefox",
                              "use_extras": False})
        config.reset_cache()
        s = config.settings()
        self.assertEqual(s["ytdlp_impersonate"], "chrome")
        self.assertEqual(s["ytdlp_xff"], "US")
        self.assertEqual(s["ytdlp_extractor_args"], "a:b")
        self.assertEqual(s["ytdlp_downloader"], "aria2c")
        self.assertEqual(s["ytdlp_cookies_from_browser"], "firefox")
        self.assertIs(s["use_extras"], False)
        config.save_settings({"ytdlp_downloader": "wget", "ytdlp_xff": 5,
                              "use_extras": "no"})
        config.reset_cache()
        s = config.settings()
        self.assertEqual(s["ytdlp_downloader"], "")
        self.assertEqual(s["ytdlp_xff"], "")
        self.assertIs(s["use_extras"], True)

    def test_ytdlp_extract_and_download_use_new_flags(self):
        from fta import engines as eng
        config.save_settings({
            "ytdlp_extractor_args": "youtube:player_client=web; generic:impersonate",
            "ytdlp_impersonate": "chrome", "ytdlp_xff": "US",
            "ytdlp_cookies_from_browser": "firefox", "ytdlp_downloader": "aria2c",
            "use_extras": True})
        config.reset_cache()
        captured = []

        class ExtractProc:
            returncode = 0
            def __init__(self, cmd):
                self.cmd = cmd
                self.stdout = iter([])
            def communicate(self, timeout=None):
                return json.dumps({"title": "T", "extractor_key": "Generic",
                                   "formats": [{"url": "https://cdn/x.mp4",
                                                "protocol": "https", "ext": "mp4",
                                                "height": 720}]}), ""
            def kill(self):
                pass
            def wait(self, timeout=None):
                return 0

        with mock.patch.object(eng, "ytdlp_path", return_value="yt-dlp"), \
                mock.patch.object(eng, "find_tool", return_value=None), \
                mock.patch.object(eng, "optional_tool",
                                  side_effect=lambda n: "C:/bin/%s.exe" % n), \
                mock.patch.object(eng, "_run",
                                  side_effect=lambda cmd, **k: (captured.append(cmd)
                                                                or ExtractProc(cmd))):
            plan = eng.ytdlp_extract("https://x.test/v", proxy="")
            self.assertEqual(len(plan.streams), 1)
            cmd = captured[-1]
            for flag in ("--allow-unplayable-formats", "--impersonate",
                         "--xff", "--cookies-from-browser",
                         "--js-runtimes", "--extractor-args"):
                self.assertIn(flag, cmd)
            self.assertEqual(cmd[cmd.index("--impersonate") + 1], "chrome")
            self.assertEqual(cmd[cmd.index("--xff") + 1], "US")
            self.assertEqual(cmd[cmd.index("--cookies-from-browser") + 1], "firefox")
            self.assertEqual(cmd[cmd.index("--js-runtimes") + 1],
                             "deno:C:/bin/deno.exe")
            args = [cmd[i + 1] for i, x in enumerate(cmd) if x == "--extractor-args"]
            self.assertEqual(args, ["youtube:player_client=web", "generic:impersonate"])
            eng.ytdlp_download("https://x.test/v", Path(self.tmp.name))
            cmd = captured[-1]
            self.assertIn("--downloader", cmd)
            self.assertEqual(cmd[cmd.index("--downloader") + 1], "C:/bin/aria2c.exe")
            self.assertNotIn("--no-check-certificates", cmd)
            # duration-capped live recordings use the native downloader
            eng.ytdlp_download("https://x.test/v", Path(self.tmp.name), duration=30)
            self.assertNotIn("C:/bin/aria2c.exe", captured[-1])
            # extras off disables Deno and aria2c
            config.save_settings({"use_extras": False})
            config.reset_cache()
            eng.ytdlp_extract("https://x.test/v", proxy="")
            cmd = captured[-1]
            self.assertNotIn("--js-runtimes", cmd)
            self.assertNotIn("--downloader", cmd)

    def test_ytdlp_extract_defaults_do_not_scan_browsers(self):
        from fta import engines as eng

        class P:
            returncode = 0
            def __init__(self, cmd):
                self.stdout = iter([])
            def communicate(self, timeout=None):
                return '{"title":"T","formats":[]}', ""
            def kill(self):
                pass

        captured = []
        with mock.patch.object(eng, "ytdlp_path", return_value="yt-dlp"), \
                mock.patch.object(eng, "find_tool", return_value=None), \
                mock.patch.object(eng, "_run",
                                  side_effect=lambda cmd, **k: (captured.append(cmd)
                                                                or P(cmd))):
            eng.ytdlp_extract("https://x.test/v", proxy="")
        cmd = captured[-1]
        self.assertIn("--allow-unplayable-formats", cmd)
        self.assertNotIn("--cookies-from-browser", cmd)
        self.assertNotIn("--impersonate", cmd)
        self.assertNotIn("--js-runtimes", cmd)

    def test_streamlink_and_lux_parsers_and_extractors(self):
        from fta import engines as eng
        sl = {"streams": {"1080p": {
            "type": "hls", "url": "https://cdn.example/x.m3u8",
            "headers": {"User-Agent": "UA", "Referer": "https://site/x"},
            "quality": "1080p"}}, "metadata": {"title": "SL Show"}}
        plan = eng.parse_streamlink_info(sl, "https://site/x")
        self.assertEqual(plan.engine, "streamlink")
        self.assertEqual(plan.title, "SL Show")
        self.assertEqual(len(plan.streams), 1)
        self.assertEqual(plan.streams[0].kind, "hls")
        self.assertEqual(plan.streams[0].headers.get("User-Agent"), "UA")
        direct = eng.parse_streamlink_info(
            {"type": "dash", "url": "https://cdn.example/m.mpd"}, "https://site/y")
        self.assertEqual(direct.streams[0].kind, "dash")

        lux = [{"site": "example", "title": "Lux Show",
                "streams": {
                    "video1": {"quality": "1080p", "ext": "mp4",
                               "parts": [{"url": "https://cdn.example/a.mp4"},
                                         {"url": "https://cdn.example/b.mp4"}]},
                    "video2": {"quality": "720p", "ext": "m3u8",
                               "parts": [{"url": "https://cdn.example/a.m3u8"}]}}}]
        lp = eng.parse_lux_info(lux, "https://site/z")
        self.assertEqual(lp.engine, "lux")
        self.assertEqual(lp.title, "Lux Show")
        self.assertEqual(len(lp.streams), 2)
        notes = [s.note for s in lp.streams if s.url.endswith("a.mp4")][0]
        self.assertIn("2 parts", notes)
        self.assertEqual([s.kind for s in lp.streams if s.url.endswith("a.m3u8")], ["hls"])
        with self.assertRaises(ResolveError):
            eng.parse_lux_info({"err": "unsupported site"}, "https://site/e")
        # Lux's universal extractor can report the HTML page itself as a
        # downloadable part; that must never become a fake MP4 stream.
        html_lux = [{"type": "text/html", "url": "https://site/page",
                     "streams": {"default": {"parts": [
                         {"url": "https://site/page", "ext": "html"}]}}}]
        lp_html = eng.parse_lux_info(html_lux, "https://site/page")
        self.assertEqual(lp_html.streams, [])

        cookie = Path(self.tmp.name) / "cookies.txt"
        cookie.write_text("# Netscape HTTP Cookie File\n"
                          ".example.com\tTRUE\t/\tFALSE\t4102444800\tsid\tsecret123\n",
                          encoding="utf-8")

        class FakeProc:
            def __init__(self, out, rc=0):
                self.returncode = rc
                self.out = out
                self.pid = 4242
            def communicate(self, timeout=None):
                return self.out, ""
            def kill(self):
                pass

        captured = []
        with mock.patch.object(eng, "optional_tool",
                               side_effect=lambda n: "C:/bin/%s.exe" % n), \
                mock.patch.object(eng, "_run",
                                  side_effect=lambda cmd, **kw: (captured.append(
                                      (cmd, kw.get("env"))) or FakeProc(json.dumps(sl)))):
            p = eng.streamlink_extract("https://site/x", cookie_file=str(cookie),
                                       proxy="")
        self.assertEqual(p.title, "SL Show")
        cmd = captured[-1][0]
        self.assertIn("--json", cmd)
        self.assertIn("--http-cookies-file", cmd)
        self.assertEqual(cmd[-1], "best")
        self.assertEqual(cmd[-2], "https://site/x")

        with mock.patch.object(eng, "optional_tool", return_value="C:/bin/lux.exe"), \
                mock.patch.object(eng, "_run",
                                  side_effect=lambda cmd, **kw: (captured.append(
                                      (cmd, kw.get("env"))) or FakeProc(json.dumps(lux)))):
            lp2 = eng.lux_extract("https://www.example.com/v/1", cookie_file=str(cookie),
                                  proxy="")
        self.assertEqual(lp2.title, "Lux Show")
        cmd = captured[-1][0]
        self.assertIn("-i", cmd)
        self.assertIn("-j", cmd)
        self.assertEqual(cmd[cmd.index("-c") + 1], "sid=secret123")
        self.assertEqual(cmd[-1], "https://www.example.com/v/1")

        with mock.patch.object(eng, "optional_tool", return_value="C:/bin/lux.exe"), \
                mock.patch.object(eng, "_run",
                                  side_effect=lambda cmd, **kw: (captured.append(
                                      (cmd, kw.get("env"))) or FakeProc("bad", 1))):
            with self.assertRaises(ResolveError):
                eng.lux_extract("https://www.example.com/v/2", proxy="")
        with mock.patch.object(eng, "optional_tool", return_value="C:/bin/lux.exe"), \
                mock.patch.object(eng, "_run",
                                  side_effect=lambda cmd, **kw: (captured.append(
                                      (cmd, kw.get("env"))) or FakeProc("boom", 1))):
            with self.assertRaises(ResolveError):
                eng.streamlink_extract("https://site/x", proxy="")

    def test_pipeline_falls_back_to_extras_and_learns_host(self):
        from fta import engines as eng
        lux_plan = MediaPlan(
            title="Lux Show", engine="lux",
            streams=[StreamVariant("https://cdn.example/x.m3u8", kind="hls")])
        with mock.patch.object(eng, "ytdlp_path", return_value="yt-dlp"), \
                mock.patch.object(eng, "ytdlp_extract",
                                  side_effect=ResolveError("yt-dlp failed")), \
                mock.patch.object(eng, "optional_tool",
                                  side_effect=lambda n: "C:/bin/%s.exe" % n), \
                mock.patch.object(eng, "streamlink_extract",
                                  side_effect=ResolveError("no streams")), \
                mock.patch.object(eng, "lux_extract",
                                  return_value=lux_plan) as lx:
            plan = pipeline.resolve("https://unknown.invalid/v/1", log=mock.Mock(),
                                    allow_generic=False)
        self.assertEqual(plan.engine, "lux")
        lx.assert_called_once()
        config.save_settings({"use_extras": False})
        config.reset_cache()
        with mock.patch.object(eng, "ytdlp_path", return_value="yt-dlp"), \
                mock.patch.object(eng, "ytdlp_extract",
                                  side_effect=ResolveError("yt-dlp failed")), \
                mock.patch.object(eng, "optional_tool", return_value="x") as ot, \
                mock.patch.object(eng, "lux_extract") as lx:
            with self.assertRaises(ResolveError):
                pipeline.resolve("https://unknown.invalid/v/1", log=mock.Mock(),
                                 allow_generic=False)
            ot.assert_not_called()
            lx.assert_not_called()

        ytdlp_plan = MediaPlan(
            title="Y", engine="yt-dlp", page_url="https://tv.example.invalid/live/1",
            streams=[StreamVariant("https://cdn.example/x.mp4", kind="mp4")],
            extra={"extractor": "ExampleTV"})
        with mock.patch.object(eng, "ytdlp_path", return_value="yt-dlp"), \
                mock.patch.object(eng, "ytdlp_extract", return_value=ytdlp_plan), \
                mock.patch.object(eng, "optional_tool", return_value=None), \
                mock.patch.object(registry, "learn_host") as lh:
            got = pipeline.resolve("https://tv.example.invalid/live/1",
                                   log=mock.Mock(), allow_generic=False)
        lh.assert_called_once_with("ExampleTV", "https://tv.example.invalid/live/1")
        self.assertEqual(got.engine, "yt-dlp")

    def test_bootstrap_optional_installers_and_checksum_helpers(self):
        from fta import bootstrap

        def zbytes(entries):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                for name, data in entries.items():
                    z.writestr(name, data)
            return buf.getvalue()

        sums = ("%s  lux_9.0_Windows_x86_64.zip\n"
                "SHA256 (deno.zip) = %s\n" % ("a" * 64, "b" * 64))
        self.assertEqual(
            bootstrap._checksum_for(sums, "lux_9.0_Windows_x86_64.zip"), "a" * 64)
        self.assertEqual(bootstrap._checksum_for(sums, "deno.zip"), "b" * 64)
        self.assertEqual(bootstrap._checksum_for(sums, "other.zip"), "")

        root = Path(self.tmp.name)
        zp = root / "one.zip"
        zp.write_bytes(zbytes({"pkg/bin/lux.exe": b"luxbin"}))
        dest = root / "out" / "lux.exe"
        bootstrap._extract_zip_exe(zp, "lux.exe", dest)
        self.assertEqual(dest.read_bytes(), b"luxbin")
        zp2 = root / "tree.zip"
        zp2.write_bytes(zbytes({"top/bin/streamlink.exe": b"s",
                                "top/Python/python.exe": b"p",
                                "top/../../evil.txt": b"e"}))
        out = root / "tree"
        bootstrap._extract_zip_tree(zp2, out)
        self.assertEqual((out / "bin" / "streamlink.exe").read_bytes(), b"s")
        self.assertEqual((out / "Python" / "python.exe").read_bytes(), b"p")
        self.assertFalse((root / "evil.txt").exists())

        b = config.bin_dir()
        # Streamlink: nested portable zip with digest in the release asset
        sl_blob = zbytes({"streamlink-9.0/bin/streamlink.exe": b"new-sl"})
        sl_digest = hashlib.sha256(sl_blob).hexdigest()

        def fake_sl_dl(url, dest, label, expected_sha256="", timeout=0):
            self.assertEqual(expected_sha256, "sha256:" + sl_digest)
            Path(dest).write_bytes(sl_blob)
            return len(sl_blob)
        old_dir = b / "streamlink"
        old_dir.mkdir(parents=True, exist_ok=True)
        (old_dir / "old.txt").write_text("old", encoding="utf-8")
        with mock.patch.object(bootstrap, "_find", return_value=None), \
                mock.patch.object(bootstrap, "_gh_latest", return_value=[{
                    "name": "streamlink-9.0-py315-x86_64.zip",
                    "browser_download_url": "https://example.test/sl.zip",
                    "digest": "sha256:" + sl_digest}]), \
                mock.patch.object(bootstrap, "_download_file", side_effect=fake_sl_dl):
            bootstrap.install_streamlink()
        self.assertTrue((b / "streamlink" / "bin" / "streamlink.exe").is_file())
        self.assertFalse((old_dir / "old.txt").exists())
        self.assertFalse((b / ".old" / "streamlink").exists())

        # Lux: checksum comes from a separate checksums file
        lux_blob = zbytes({"lux.exe": b"lux-new"})
        lux_digest = hashlib.sha256(lux_blob).hexdigest()
        lux_assets = [
            {"name": "lux_9.0_Windows_x86_64.zip",
             "browser_download_url": "https://example.test/lux.zip"},
            {"name": "lux_9.0_checksums.txt",
             "browser_download_url": "https://example.test/lux-sums.txt"}]

        def fake_lux_get(url, timeout=60):
            self.assertIn("lux-sums.txt", url)
            return ("%s  lux_9.0_Windows_x86_64.zip\n" % lux_digest).encode()

        def fake_lux_dl(url, dest, label, expected_sha256="", timeout=0):
            self.assertEqual(expected_sha256, lux_digest)
            Path(dest).write_bytes(lux_blob)
            return len(lux_blob)
        with mock.patch.object(bootstrap, "_find", return_value=None), \
                mock.patch.object(bootstrap, "_gh_latest", return_value=lux_assets), \
                mock.patch.object(bootstrap, "_get", side_effect=fake_lux_get), \
                mock.patch.object(bootstrap, "_download_file", side_effect=fake_lux_dl):
            bootstrap.install_lux()
        self.assertEqual((b / "lux.exe").read_bytes(), b"lux-new")

        # ytarchive: SHA2-256SUMS file
        yt_blob = zbytes({"ytarchive.exe": b"yt-new"})
        yt_digest = hashlib.sha256(yt_blob).hexdigest()
        yt_assets = [
            {"name": "ytarchive_windows_amd64.zip",
             "browser_download_url": "https://example.test/yt.zip"},
            {"name": "SHA2-256SUMS",
             "browser_download_url": "https://example.test/yt-sums.txt"}]

        def fake_yt_dl(url, dest, label, expected_sha256="", timeout=0):
            self.assertEqual(expected_sha256, yt_digest)
            Path(dest).write_bytes(yt_blob)
            return len(yt_blob)
        with mock.patch.object(bootstrap, "_find", return_value=None), \
                mock.patch.object(bootstrap, "_gh_latest", return_value=yt_assets), \
                mock.patch.object(bootstrap, "_get", return_value=(
                    "%s  ytarchive_windows_amd64.zip\n" % yt_digest).encode()), \
                mock.patch.object(bootstrap, "_download_file", side_effect=fake_yt_dl):
            bootstrap.install_ytarchive()
        self.assertEqual((b / "ytarchive.exe").read_bytes(), b"yt-new")

        # aria2c: no upstream digest is required
        aria_blob = zbytes({"aria2-9.0-win-64bit-build1/aria2c.exe": b"aria-new"})
        aria_cap = []

        def fake_aria_dl(url, dest, label, expected_sha256="", timeout=0):
            aria_cap.append(expected_sha256)
            Path(dest).write_bytes(aria_blob)
            return len(aria_blob)
        with mock.patch.object(bootstrap, "_find", return_value=None), \
                mock.patch.object(bootstrap, "_gh_latest", return_value=[{
                    "name": "aria2-9.0-win-64bit-build1.zip",
                    "browser_download_url": "https://example.test/aria.zip"}]), \
                mock.patch.object(bootstrap, "_download_file", side_effect=fake_aria_dl):
            bootstrap.install_aria2()
        self.assertEqual(aria_cap, [""])
        self.assertEqual((b / "aria2c.exe").read_bytes(), b"aria-new")

        # Deno: single-exe zip, digest from the GitHub asset
        deno_blob = zbytes({"deno.exe": b"deno-new"})
        deno_digest = hashlib.sha256(deno_blob).hexdigest()

        def fake_deno_dl(url, dest, label, expected_sha256="", timeout=0):
            self.assertEqual(expected_sha256, "sha256:" + deno_digest)
            Path(dest).write_bytes(deno_blob)
            return len(deno_blob)
        with mock.patch.object(bootstrap, "_find", return_value=None), \
                mock.patch.object(bootstrap, "_gh_asset", return_value={
                    "name": "deno-x86_64-pc-windows-msvc.zip",
                    "browser_download_url": "https://example.test/deno.zip",
                    "digest": "sha256:" + deno_digest}), \
                mock.patch.object(bootstrap, "_download_file", side_effect=fake_deno_dl):
            bootstrap.install_deno()
        self.assertEqual((b / "deno.exe").read_bytes(), b"deno-new")

        st = bootstrap.check_optional_tools()
        self.assertEqual(set(st), {"streamlink", "lux", "ytarchive", "aria2c", "deno"})
        self.assertTrue(all(st.values()), st)
        self.assertEqual(Path(engines.find_tool("streamlink")).resolve(),
                         (b / "streamlink" / "bin" / "streamlink.exe").resolve())
        self.assertTrue(engines.optional_tool("streamlink"))
        self.assertIsNone(engines.optional_tool("aria2c-lookalike"))

    def test_ensure_extras_and_optional_tool_check(self):
        from fta import bootstrap
        installed = {"streamlink": True}
        calls = []

        def fake_find(name):
            return "C:/bin/%s.exe" % name if installed.get(name) else None

        def mk(name, fail=False):
            def fn(force=False):
                calls.append((name, force))
                if fail:
                    raise RuntimeError("boom")
                installed[name] = True
            return fn
        with mock.patch.object(bootstrap, "_find", side_effect=fake_find), \
                mock.patch.object(bootstrap, "install_streamlink",
                                  side_effect=mk("streamlink")), \
                mock.patch.object(bootstrap, "install_lux", side_effect=mk("lux")), \
                mock.patch.object(bootstrap, "install_ytarchive",
                                  side_effect=mk("ytarchive", True)), \
                mock.patch.object(bootstrap, "install_aria2", side_effect=mk("aria2c")), \
                mock.patch.object(bootstrap, "install_deno", side_effect=mk("deno")):
            res = bootstrap.ensure_extras(quiet=True)
            self.assertEqual(res["streamlink"], "ok")
            self.assertEqual(res["lux"], "ok")
            self.assertTrue(res["ytarchive"].startswith("failed ("), res)
            self.assertEqual(res["aria2c"], "ok")
            self.assertEqual(res["deno"], "ok")
            self.assertNotIn(("streamlink", False), calls)
            self.assertEqual(len(calls), 4)
            calls.clear()
            res = bootstrap.ensure_extras(quiet=True, force=True, only="lux")
            self.assertEqual(res, {"lux": "ok"})
            self.assertEqual(calls, [("lux", True)])

    def test_cli_services_origin_doctor_and_update_extras(self):
        import contextlib
        import io as _io
        from fta import bootstrap, cli as fcli
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["services", "--origin", "yt-dlp", "--json"])
        self.assertEqual(rc, 0)
        rows = json.loads(buf.getvalue())
        self.assertTrue(rows)
        self.assertTrue(all(r["origin"] == "yt-dlp" for r in rows))
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["services", "--origin", "curated", "--json"])
        self.assertEqual(rc, 0)
        rows = json.loads(buf.getvalue())
        self.assertGreaterEqual(len(rows), 1028)
        self.assertTrue(all(r["origin"] == "curated" for r in rows))
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fcli.main(["doctor", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(set(data["optional_tools"]),
                         {"streamlink", "lux", "ytarchive", "aria2c", "deno"})
        self.assertEqual(data["services"]["yt_dlp_catalogue"],
                         len(registry.catalogue_services()))
        self.assertGreaterEqual(data["services"]["curated"], 1028)

        class P:
            returncode = 0
            stdout = ""
            stderr = ""
        with mock.patch.object(bootstrap, "ensure_extras",
                               return_value={"deno": "ok"}) as ee, \
                mock.patch.object(engines, "ytdlp_path", return_value="yt-dlp"), \
                mock.patch.object(engines, "find_tool", return_value=None), \
                mock.patch.object(engines, "optional_tool", return_value=None), \
                mock.patch("subprocess.run", return_value=P()), \
                contextlib.redirect_stdout(_io.StringIO()):
            rc = fcli.main(["update", "--extras"])
        self.assertEqual(rc, 0)
        ee.assert_called_once()
        self.assertFalse(ee.call_args.kwargs.get("force"))
        with mock.patch.object(bootstrap, "ensure_extras",
                               return_value={"lux": "failed (x)"}), \
                mock.patch.object(engines, "ytdlp_path", return_value="yt-dlp"), \
                mock.patch.object(engines, "find_tool", return_value=None), \
                mock.patch.object(engines, "optional_tool", return_value=None), \
                mock.patch("subprocess.run", return_value=P()), \
                contextlib.redirect_stdout(_io.StringIO()):
            rc = fcli.main(["update", "--extras"])
        self.assertEqual(rc, 1)


class TorrentTests(TempHome):
    @staticmethod
    def _bdecode(data):
        def dec(i):
            c = data[i:i + 1]
            if c == b"i":
                j = data.index(b"e", i)
                return int(data[i + 1:j]), j + 1
            if c == b"l":
                i += 1
                out = []
                while data[i:i + 1] != b"e":
                    v, i = dec(i)
                    out.append(v)
                return out, i + 1
            if c == b"d":
                i += 1
                out = {}
                while data[i:i + 1] != b"e":
                    k, i = dec(i)
                    v, i = dec(i)
                    out[k] = v
                return out, i + 1
            j = data.index(b":", i)
            n = int(data[i:j])
            return data[j + 1:j + 1 + n], j + 1 + n
        value, pos = dec(0)
        if pos != len(data):
            raise ValueError("trailing bytes")
        return value

    def test_bencode_and_tracker_parsing(self):
        from fta import torrent
        self.assertEqual(torrent.bencode({"b": 2, "a": "x"}),
                         b"d1:a1:x1:bi2ee")
        self.assertEqual(torrent.bencode(["ab", 3]),
                         b"l2:abi3ee")
        self.assertEqual(torrent.parse_trackers(
            "udp://a.example:80/announce, https://b.example/x\nudp://a.example:80/announce"),
            ["udp://a.example:80/announce", "https://b.example/x"])
        with self.assertRaises(ValueError):
            torrent.parse_trackers("ftp://bad.example/x")

    def test_create_single_file_torrent(self):
        import hashlib as _hashlib
        from fta import torrent
        src = Path(self.tmp.name) / "sample.bin"
        data = bytes(range(256)) * 160
        src.write_bytes(data)
        out = Path(self.tmp.name) / "sample.torrent"
        res = torrent.create_torrent(
            src, output=out,
            trackers="udp://tracker.example:80/announce\nhttps://tracker.example/announce",
            comment="my copy", private=True)
        self.assertTrue(out.is_file())
        self.assertEqual(res["size"], len(data))
        self.assertEqual(res["files"], 1)
        decoded = self._bdecode(out.read_bytes())
        self.assertEqual(decoded[b"announce"], b"udp://tracker.example:80/announce")
        self.assertEqual(decoded[b"announce-list"],
                         [[b"udp://tracker.example:80/announce"],
                          [b"https://tracker.example/announce"]])
        self.assertEqual(decoded[b"comment"], b"my copy")
        self.assertTrue(decoded[b"created by"].startswith(b"FTA "))
        info = decoded[b"info"]
        self.assertEqual(info[b"name"], b"sample.bin")
        self.assertEqual(info[b"length"], len(data))
        self.assertEqual(info[b"private"], 1)
        pl = info[b"piece length"]
        expected = b"".join(
            _hashlib.sha1(data[i:i + pl]).digest()
            for i in range(0, len(data), pl))
        self.assertEqual(info[b"pieces"], expected)
        self.assertEqual(res["info_hash"],
                         _hashlib.sha1(torrent.bencode(info)).hexdigest())

    def test_create_folder_torrent_without_trackers(self):
        from fta import torrent
        folder = Path(self.tmp.name) / "album"
        folder.mkdir()
        (folder / "b.txt").write_bytes(b"BBBB")
        (folder / "a.txt").write_bytes(b"AAAA")
        out = Path(self.tmp.name) / "album.torrent"
        res = torrent.create_torrent(folder, output=out)
        decoded = self._bdecode(out.read_bytes())
        self.assertNotIn(b"announce", decoded)
        info = decoded[b"info"]
        self.assertEqual(info[b"name"], b"album")
        self.assertEqual([f[b"path"] for f in info[b"files"]],
                         [[b"a.txt"], [b"b.txt"]])
        self.assertEqual([f[b"length"] for f in info[b"files"]], [4, 4])
        self.assertEqual(info[b"pieces"], __import__("hashlib").sha1(b"AAAABBBB").digest())
        self.assertEqual(res["files"], 2)
        self.assertFalse(res["single_file"])

    def test_torrent_prompt_setting_and_post_download_hook(self):
        from types import SimpleNamespace
        from fta.gui import app as app_mod, dialogs
        self.assertIs(config.DEFAULTS["torrent_prompt"], True)
        config.save_settings({"torrent_prompt": "yes"})
        self.assertIs(config.settings()["torrent_prompt"], True)
        media = Path(self.tmp.name) / "video.mp4"
        media.write_bytes(b"x")
        fake = object.__new__(app_mod.FtaApp)
        fake.smoke = False
        fake._quitting = False
        fake.root = mock.Mock()
        fake.log = mock.Mock()
        captured = {}

        def fake_dialog(root, path, on_closed=None):
            captured["path"] = path
            captured["closed"] = on_closed

        config.save_settings({"torrent_prompt": True})
        item = SimpleNamespace(files=[str(media)])
        with mock.patch.object(dialogs, "torrent_dialog", side_effect=fake_dialog):
            fake._offer_torrent_prompt(item)
        self.assertEqual(captured["path"], str(media))
        self.assertTrue(fake._torrent_dialog_open)
        captured["closed"]()
        self.assertFalse(fake._torrent_dialog_open)
        fake.root.after.assert_called_once()
        config.save_settings({"torrent_prompt": False})
        with mock.patch.object(dialogs, "torrent_dialog",
                               side_effect=AssertionError("disabled")):
            fake._offer_torrent_prompt(item)


if __name__ == "__main__":
    unittest.main()


