"""python -m unittest discover tests"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import aiohttp
from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import update_channels as u

MASTER = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\n{}\n"
MEDIA = "#EXTM3U\n#EXTINF:4,\na.ts\n"
PAGES = {
    "/ok/list.m3u8": MASTER.format("low.m3u8"), "/ok/low.m3u8": MEDIA, "/broken/list.m3u8": MASTER.format("none.m3u8"),
    "/html.m3u8": "<html></html>", "/empty.m3u8": "#EXTM3U\n",
    "/direct/live": "<!DOCTYPE html><html></html>", "/dash": '<?xml version="1.0"?><MPD></MPD>',
    "/spa": '<script src="/app.js"></script>', "/app.js": 'play("https://64b1.streamlock.net/autre/a.m3u8")',
    "/": '<a href="/en-direct">Direct</a>', "/en-direct": '<iframe width="1" src="/player/1"></iframe>',
}


class Network(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        async def page(request):
            if request.path == "/refus.m3u8":
                return web.Response(status=403)
            if request.path == "/player/1":
                return web.Response(text=f'{{"file":"{self.url}/ok/list.m3u8"}}'.replace("/", "\\/"), content_type="text/html")
            if request.path not in PAGES:
                return web.Response(status=404)
            return web.Response(text=PAGES[request.path], content_type="text/html")

        app = web.Application()
        app.router.add_get("/{path:.*}", page)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        self.session = aiohttp.ClientSession()

    async def asyncTearDown(self):
        await self.session.close()
        await self.runner.cleanup()

    async def test_health(self):
        expected = {
            "/ok/list.m3u8": "ok", "/ok/low.m3u8": "ok", "/broken/list.m3u8": "mort", "/html.m3u8": "mort",
            "/empty.m3u8": "mort", "/absent.m3u8": "mort", "/refus.m3u8": "refus",
            "/direct/live": "mort", "/dash": "ok",
        }
        found = await u.check(self.session, [self.url + path for path in expected])
        self.assertEqual(expected, {url.removeprefix(self.url): verdict for url, verdict in found.items()})
        self.assertEqual("muet", await u.health(self.session, "http://127.0.0.1:9/x.m3u8"))

    async def test_official_page(self):
        with patch.object(u, "usable", lambda url: True):
            self.assertEqual(self.url + "/player/1", await u.official_page(self.session, self.url + "/ok/list.m3u8?x=1", self.url + "/"))
            self.assertEqual("", await u.official_page(self.session, "http://ailleurs.tv/a/b.m3u8", self.url + "/"))
            self.assertEqual("", await u.official_page(self.session, self.url + "/ok/autre.m3u8", self.url + "/", shared_folder=True))
            stream = "https://64b1.streamlock.net/mali/b.m3u8"
            self.assertEqual("", await u.official_page(self.session, stream, self.url + "/spa"))
            self.assertEqual(self.url + "/app.js", await u.official_page(self.session, stream, self.url + "/spa", own_host=True))


def channel(id, name, country="ML", website="", categories="general"):
    return {"id": id, "name": name, "alt_names": "", "country": country, "website": website, "categories": categories, "is_nsfw": "FALSE", "closed": ""}


class Rules(unittest.TestCase):
    def test_evidence(self):
        site = channel("A.ml", "A", website="https://www.a-tv.ml/direct")
        self.assertEqual("domaine", u.evidence(site, "live.a-tv.ml"))
        self.assertEqual("", u.evidence(site, "copie.example.com"))
        self.assertEqual("site", u.evidence(site, "cdn.example.com", "https://www.a-tv.ml/direct"))
        self.assertEqual("", u.evidence(site, "live.rttv.com", "https://www.a-tv.ml/direct"))
        self.assertFalse(u.allowed(site | {"is_nsfw": "TRUE"}))

    def test_own_domain(self):
        self.assertEqual("revue", u.evidence(channel("T.cr", "Tele Uno"), "tv.teleunotv.cr"))
        self.assertEqual("", u.evidence(channel("X.cr", "Canal X"), "tv.teleunotv.cr"))
        self.assertEqual("revue", u.evidence(channel("L.us", "City of Loveland TV"), "reflect-cityofloveland-co.cablecast.tv"))

    def test_shared_host(self):
        for host in ("1.2.3.4:8080", "live.exemple.com", "cdn3.exemple.net", "a.wowza.com", "x.s3.amazonaws.com"):
            self.assertTrue(u.SHARED_HOST.search(host), host)
        for host in ("64b16f23efbee.streamlock.net:1943", "ortmmali.5centscdn.com"):
            self.assertFalse(u.SHARED_HOST.search(host), host)

    def test_bad_links(self):
        text = '<iframe src="http://[live"></iframe><script src="//[x/a.js"></script><iframe src="https://a.tv/live"></iframe>'
        self.assertEqual((["https://a.tv/live"], [], []), u.links("https://b.tv/", text))

    def test_usable(self):
        self.assertTrue(u.usable("https://a.tv/live.m3u8"))
        for url in ("rtmp://a.tv/x", "http://192.168.1.4/x.m3u8", "http://localhost/x.m3u8", "https://a.tv/x.m3u8?token=1", "https://a.tv/x?u=moi&p=secret"):
            self.assertFalse(u.usable(url), url)

    def test_failures(self):
        state = u.State()
        self.assertFalse(u.survives("x", "muet", False, state))
        self.assertTrue(u.survives("x", "refus", True, state))
        self.assertEqual([True, False], [u.survives("x", "mort", True, state) for _ in range(2)])
        self.assertTrue(u.survives("x", "ok", True, state))
        self.assertEqual([True, True, True, False], [u.survives("x", "muet", True, state) for _ in range(4)])

    def test_dead_folders(self):
        mali = {"https://a/x/hd.m3u8": {"repond": "non"}, "https://b/y/1.m3u8": {"repond": "non"}, "https://b/y/2.m3u8?k=1": {"repond": "oui"}}
        self.assertEqual({"https://a/x"}, u.dead_folders(mali))

    def test_build(self):
        channels = [channel("S.fr", "Sport Un", "FR", categories="sports"), channel("M.ml", "Télé Mali"), channel("M2.ml", "Tele Mali"), channel("N.sn", "Dakar", "SN")]
        tables = {"channels": channels, "feeds": [], "languages": [], "logos": [], "blocklist": []}
        streams = [
            u.Stream("S.fr", "SD", "https://s/1.m3u8", 720, proof="site"), u.Stream("M.ml", "SD", "https://m/480.m3u8", 480, proof="site"),
            u.Stream("M.ml", "", "https://m/1080.m3u8", 1080, proof="site"), u.Stream("M2.ml", "SD", "https://m2/1.m3u8", proof="site"),
            u.Stream("N.sn", "SD", "https://n/1.m3u8", proof="site"),
        ]
        state = u.State()
        items = u.build(streams, tables, state)
        self.assertEqual([("Télé Mali", 1), ("Dakar", 2), ("Sport Un", 500)], [(i["name"], i["number"]) for i in items])
        self.assertEqual(("https://m/1080.m3u8", ["https://m/480.m3u8"]), (items[0]["url"], items[0]["backups"]))
        self.assertEqual([("Dakar", 2), ("Sport Un", 500)], [(i["name"], i["number"]) for i in u.build([streams[0], streams[4]], tables, state)])


if __name__ == "__main__":
    unittest.main()
