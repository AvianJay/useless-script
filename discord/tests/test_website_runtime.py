"""Offline regressions for web lifecycle, status reporting and navigation."""
import asyncio
import shutil
import subprocess
import sys
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import globalenv

with patch.object(globalenv, "modules", ["Website"]):
    import Website as web


class WebServerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(sys.modules, {"Explore": NS(asgi_app=object())}))
        self.enterContext(patch.object(web, "config", return_value=None))
        self.enterContext(patch.object(web, "_server_task", None))
        self.enterContext(patch.object(web, "_shutdown_event", None))
        self.log = self.enterContext(patch.object(web, "log"))
        self.addAsyncCleanup(web.stop_webserver)

    async def test_reconnect_reuses_listener_and_shutdown_waits_for_cleanup(self):
        stopped = []

        async def serve(*args, shutdown_trigger):
            await shutdown_trigger()
            await asyncio.sleep(0)
            stopped.append(True)

        with patch.object(web, "serve", side_effect=serve) as listener:
            await asyncio.gather(web.start_webserver(), web.start_webserver())
            original = web._server_task
            await web.start_webserver()
            self.assertIs(web._server_task, original)
            await web.stop_webserver()
            await web.stop_webserver()
            self.assertTrue(original.done())
            self.assertEqual(stopped, [True])
            listener.assert_awaited_once()
            self.assertIsNone(web._server_task)
            self.assertIsNone(web._shutdown_event)

    async def test_failed_bind_can_retry_on_next_ready(self):
        with patch.object(web, "serve", side_effect=[OSError("busy"), None]) as listener:
            await web.start_webserver()
            await asyncio.sleep(0)
            self.assertIsNone(web._server_task)
            self.assertTrue(any("OSError" in str(call) for call in self.log.call_args_list))
            await web.start_webserver()
            await web.stop_webserver()
            self.assertEqual(listener.await_count, 2)


class WebsiteStatusTests(unittest.TestCase):
    def setUp(self):
        self.bot = NS(user=NS(id=1, name="Bot", avatar=None), guilds=[], application=None,
                      is_ready=lambda: False, latency=float("nan"),
                      get_all_members=Mock(return_value=[NS(id=1), NS(id=2), NS(id=1)]))
        self.enterContext(patch.object(web, "bot", self.bot))
        self.enterContext(patch.object(web, "UtilCommands", None))
        self.enterContext(patch.object(web, "_status_cache", None))
        self.config = self.enterContext(patch.object(web, "get_global_config", return_value={"test": 1}))
        self.client = web.app.test_client()

    def test_status_only_caches_counts_and_accepts_missing_metrics(self):
        with patch.object(web, "time", NS(monotonic=lambda: 100)):
            first = web.api_status()
            self.assertEqual(first["user_count"], 2)
            self.assertEqual(first["command_stats"], 3)
            for key in ("latency_ms", "uptime", "user_install_count"):
                self.assertIsNone(first[key])
            self.bot.latency = 0.0
            self.assertEqual(web.api_status()["latency_ms"], 0)
            self.bot.get_all_members.assert_called_once()
            self.assertEqual(self.config.call_count, 3)
        with patch.object(web, "time", NS(monotonic=lambda: 100 + web._STATUS_TTL)):
            self.bot.get_all_members.return_value = []
            self.assertEqual(web.api_status()["user_count"], 0)
            self.assertEqual(self.config.call_count, 6)

    def test_language_switch_drops_old_overrides_not_other_parameters(self):
        response = self.client.post("/api/language", data={
            "lang": "en", "next": "/docs?lang=ja&tab=a%2Bb&tab=2&%6cang=zh-TW#music",
        })
        self.assertEqual(response.location, "/docs?tab=a%2Bb&tab=2#music")
        with patch.object(web, "config", return_value=""):
            page = self.client.get(response.location).get_data(as_text=True)
        self.assertIn('<html lang="en">', page)
        self.assertNotIn('/api/status', page)
        with self.client.session_transaction() as state:
            self.assertEqual(state["lang"], "en")

    def test_favicon_recovers_from_timeout_and_tracks_changed_avatar(self):
        for name, value in (("AVATAR_PNG", None), ("_avatar_png_url", None), ("_avatar_png_retry_at", 0)):
            self.enterContext(patch.object(web, name, value))
        self.bot.user.avatar = NS(url="first")
        download = self.enterContext(patch.object(web, "_download_og_avatar", new_callable=AsyncMock))
        download.side_effect = TimeoutError()
        fallback = self.client.get("/favicon.ico")
        self.assertEqual(fallback.status_code, 200)
        self.assertEqual(self.client.get("/favicon.ico").data, fallback.data)
        self.assertEqual(download.await_count, 1)
        download.side_effect = None
        source = BytesIO()
        Image.new("RGB", (64, 64), "red").save(source, "PNG")
        download.return_value = source.getvalue()
        web._avatar_png_retry_at = 0
        icon = self.client.get("/favicon.ico")
        self.assertNotEqual(icon.data, fallback.data)
        with Image.open(BytesIO(icon.data)) as image:
            self.assertEqual(image.format, "ICO")
            self.assertEqual(image.size, (32, 32))
        self.bot.user.avatar.url = "second"
        self.client.get("/favicon.ico")
        download.assert_awaited_with("second")
        self.assertEqual(download.await_count, 3)

    @unittest.skipUnless(shutil.which("node"), "Node required for home page test")
    def test_nulls_are_unavailable_in_browser_and_zero_is_valid(self):
        script = """
            const assert = require('node:assert/strict');
            const elements = {'stat-install': {}, 'stat-ping': {}, 'stat-users': {}, 'stat-uptime': {}};
            const window = {I18N_LOCALE: 'en'}, t = key => key;
            const document = {getElementById: k => elements[k], addEventListener: (event, fn) => fn()};
            let timers = 0;
            const setInterval = () => ++timers;
            const fetch = async () => ({ok:true, json:async () => ({
                user_install_count:null, latency_ms:null, user_count:0, uptime:null,
            })});
        """ + (ROOT / "static/js/main.js").read_text(encoding="utf-8-sig") + """
            setImmediate(() => {
                for (const id of ['stat-ping','stat-uptime','stat-install'])
                    assert.equal(elements[id].textContent, 'web.index.js.unavailable');
                assert.equal(elements['stat-users'].textContent, '0');
                assert.equal(timers, 0);
            });
        """
        subprocess.run([shutil.which("node"), "-"], input=script, text=True, encoding="utf-8",
                       timeout=15, check=True, capture_output=True)
