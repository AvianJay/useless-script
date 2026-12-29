"""Offline regression cases for earthquake reports, directory lists and bus views."""

import asyncio
import importlib.util
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

from bs4 import BeautifulSoup


def load_module(name):
    path = Path(__file__).resolve().parents[1] / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"{name}_delivery_test", path)
    module = importlib.util.module_from_spec(spec)
    env = MagicMock(bot=NS(add_cog=AsyncMock()), on_close_tasks=set(), on_ready_tasks=[])
    env.config.side_effect = lambda key, default=None: default
    i18n = MagicMock(t=lambda key, **kw: key)
    with patch.dict(sys.modules, {
        "globalenv": env, "logger": MagicMock(), "i18n": i18n,
        "uooxwu": MagicMock(), "taiwanbus": MagicMock(), "youbike": MagicMock(),
        spec.name: module,
    }), patch.object(sys, "path", sys.path.copy()):
        spec.loader.exec_module(module)
    return module


quake = load_module("OXWU")
directory = load_module("dctw")
bus = load_module("twbus")


class ReportDeliveryTests(unittest.IsolatedAsyncioTestCase):
    FIRST = "2026-03-14 12:34:56"
    SECOND = "2026-03-14 12:35:01"

    def setUp(self):
        channels = {1: NS(send=AsyncMock()), 2: NS(send=AsyncMock())}
        self.channels = channels
        bot = NS(guilds=[NS(id=k, name=str(k)) for k in channels], get_channel=channels.get)
        self.cog = quake.OXWU(bot)
        self.cog._upload_screenshot_to_temp = AsyncMock(return_value=None)
        self.cog._fetch_report_info = AsyncMock(return_value={"time": self.FIRST})
        self.cog._lookup_cwa_media = AsyncMock(return_value=None)
        self.enterContext(patch.object(quake, "asyncio", wraps=asyncio, sleep=AsyncMock()))
        self.enterContext(patch.object(quake, "get_server_config",
                                      side_effect=lambda gid, k, d=None: gid if k == "oxwu_report_channel" else d))

    async def test_missed_report_retries_and_rejects_another_occurrence(self):
        self.cog._fetch_report_info.side_effect = [None, {"time": self.SECOND}, {"time": self.FIRST}]
        await self.cog._handle_report_changed(NS(time=self.FIRST))
        self.assertEqual(self.cog._fetch_report_info.await_count, 3)
        self.assertEqual(self.cog.last_report_time, self.FIRST)
        for channel in self.channels.values():
            channel.send.assert_awaited_once()
            self.assertEqual(channel.send.await_args.kwargs["embed"].fields[0].value, self.FIRST)

    async def test_exhausted_lookup_does_not_consume_event(self):
        self.cog._fetch_report_info.return_value = None
        await self.cog._handle_report_changed({"time": self.FIRST})
        self.assertIsNone(self.cog.last_report_time)
        self.channels[1].send.assert_not_awaited()
        self.cog._fetch_report_info.return_value = {"time": self.FIRST}
        await self.cog._handle_report_changed({"time": self.FIRST})
        self.channels[1].send.assert_awaited_once()

    async def test_overlapping_events_use_own_payload_only_once(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def media(occurred):
            if occurred.second == 56:
                started.set()
                await release.wait()
            return f"https://example.org/{occurred.second}", f"https://example.org/{occurred.second}.png"

        self.cog._lookup_cwa_media.side_effect = media

        def event(when):
            return NS(time=when, raw={"data": {"ok": True, "report": {"time": when}}})

        first = asyncio.create_task(self.cog._handle_report_changed(event(self.FIRST)))
        await asyncio.wait_for(started.wait(), 2)
        await self.cog._handle_report_changed(event(self.FIRST))
        await self.cog._handle_report_changed(event(self.SECOND))
        release.set()
        await first
        await self.cog._handle_report_changed(event(self.FIRST))
        self.cog._fetch_report_info.assert_not_awaited()
        self.assertEqual(self.cog.last_report_time, self.SECOND)
        for channel in self.channels.values():
            self.assertEqual(channel.send.await_count, 2)
            for call, second in zip(channel.send.await_args_list, (1, 56)):
                self.assertEqual(call.kwargs["view"].children[0].url, f"https://example.org/{second}")
                self.assertEqual(call.kwargs["embed"].image.url, f"https://example.org/{second}.png")

    async def test_partial_failure_retries_only_unsent_destinations(self):
        self.channels[2].send.side_effect = [RuntimeError("offline"), None]
        await self.cog._handle_report_changed({"time": self.FIRST})
        await self.cog._handle_report_changed({"time": self.FIRST})
        self.channels[1].send.assert_awaited_once()
        self.assertEqual(self.channels[2].send.await_count, 2)

    async def test_manual_query_ignores_previous_pair_and_checks_screenshot(self):
        self.cog._report_media[self.FIRST] = ("old", "old-image")
        self.cog._fetch_report_info.return_value = {"time": self.SECOND}
        self.cog._upload_screenshot_to_temp.return_value = "https://example.org/current.png"
        interaction = NS(response=NS(defer=AsyncMock()), followup=NS(send=AsyncMock()))
        await quake.OXWU.query_report.callback(self.cog, interaction)
        kwargs = interaction.followup.send.await_args.kwargs
        self.assertIsNone(kwargs["view"])
        self.assertEqual(kwargs["embed"].image.url, "https://example.org/current.png")
        self.assertIsNone(await self.cog._report_screenshot(self.FIRST))

    def _report_fields(self, area_count, stations=3, station="station"):
        levels = ("1級", "2級", "3級", "4級", "5弱", "5強", "6弱")
        report = {
            "number": "1", "time": self.FIRST, "latitude": "23.8", "longitude": "121.6",
            "depth": "20", "magnitude": "7.2", "maxIntensity": "6弱",
            "intensities": [{
                "area": f"area{i}", "maxIntensity": levels[i % len(levels)],
                "stations": [{"level": "4", "names": [f"area{i}-{station}{k}" for k in range(stations)]}],
            } for i in range(area_count)],
        }

        def text(key, **kwargs):
            return " ".join([key.rsplit(".", 1)[-1], *map(str, kwargs.values())])

        with patch.object(quake, "t", side_effect=text):
            embed = self.cog._create_report_embed(report)
        self.assertLessEqual(len(embed.fields), 25)
        self.assertLessEqual(len(embed), 6000)
        # Discord also refuses messages above roughly 10 KB, and a Chinese character takes three bytes.
        self.assertLess(len(json.dumps(embed.to_dict(), ensure_ascii=False).encode()), 9500)
        self.assertTrue(all(0 < len(field.value) <= 1024 for field in embed.fields))
        return embed.fields[6:]

    def test_report_lists_every_area_in_order_while_it_fits(self):
        fields = self._report_fields(19)
        self.assertEqual([field.name.split()[1] for field in fields], [f"area{i}" for i in range(19)])

    def test_large_report_folds_weakest_areas_into_one_field(self):
        *shown, rest = self._report_fields(22)
        self.assertEqual(len(shown), 18)
        self.assertEqual(rest.name, "more_regions 4")
        # 22 areas cycle through 7 levels, so only the four "1級" areas are left over.
        self.assertEqual([line.split()[1] for line in rest.value.splitlines()], ["area0", "area7", "area14", "area21"])
        self.assertEqual(shown[0].name.split()[1:], ["area6", "6弱"])
        self.assertEqual(shown[3].name.split()[1:], ["area5", "5強"])

    def test_report_with_many_stations_stays_within_total_length(self):
        for station in ("station", "測站名稱" * 3):
            with self.subTest(station=station):
                *shown, rest = self._report_fields(12, stations=60, station=station)
                self.assertTrue(shown)
                self.assertEqual(len(shown) + len(rest.value.splitlines()), 12)

    async def test_same_link_is_retried_until_image_arrives(self):
        del self.cog._lookup_cwa_media
        rows = BeautifulSoup(
            '<tr class="eq-row"><td><a href="/second">2026/03/14 12:35:01</a></td></tr>'
            '<tr class="eq-row"><td><a href="/first">2026/03/14 12:34:56</a></td></tr>', "html.parser")
        waiting = BeautifulSoup("<html></html>", "html.parser")
        ready = BeautifulSoup('<meta property="og:image" content="/one.png">', "html.parser")
        self.cog._cwa_page = AsyncMock(side_effect=[rows, waiting, rows, ready])
        expected = (quake.CWA_ORIGIN + "/first", quake.CWA_ORIGIN + "/one.png")
        self.assertEqual(await self.cog._fetch_cwa_media(self.FIRST, attempts=2), expected)
        self.assertEqual(await self.cog._fetch_cwa_media(self.FIRST), expected)
        self.assertEqual(self.cog._cwa_page.await_count, 4)
        self.assertEqual([c.args[0] for c in self.cog._cwa_page.await_args_list[1::2]], [expected[0]] * 2)

    async def test_unknown_listing_date_does_not_attach_unrelated_latest_report(self):
        del self.cog._lookup_cwa_media
        rows = BeautifulSoup('<tr class="eq-row"><a href="/latest">latest</a></tr>', "html.parser")
        detail = BeautifulSoup(
            '<meta property="og:image" content="/latest.png"><p>2026/03/14 12:35:01</p>', "html.parser")
        self.cog._cwa_page = AsyncMock(side_effect=[rows, detail])
        self.assertEqual(await self.cog._fetch_cwa_media(self.FIRST, attempts=1), (None, None))
        self.assertFalse(self.cog._report_media)


class DirectoryCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_failure_does_not_cache_empty_results_for_the_next_request(self):
        cog = directory.DCTW(None)
        cog._request_json = AsyncMock(side_effect=[TimeoutError(), {}, [None], [{"vote_count": 1}]])
        for error in (TimeoutError, ValueError, ValueError):
            with self.assertRaises(error):
                await cog._fetch_and_sort_resource("bots", "votes", api_key="")
            self.assertFalse(cog._list_cache)
        rows, hit, _ = await cog._fetch_and_sort_resource("bots", "votes", api_key="")
        self.assertEqual(rows, [{"vote_count": 1}])
        self.assertFalse(hit)

    async def test_real_empty_results_are_still_cached(self):
        cog = directory.DCTW(None)
        cog._request_json = AsyncMock(return_value=[])
        for hit in (False, True):
            self.assertEqual(await cog._fetch_and_sort_resource("servers", "votes", api_key=""), ([], hit, False))
        cog._request_json.assert_awaited_once()


class BusNavigationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        stops = [{"stop_id": 11, "stop_name": "A"}, {"stop_id": 22, "stop_name": "B"}]

        def fetch(_route, station):
            i = 0 if station == 11 else 1
            return {"stops": stops, "index": i, "stop": stops[i]}

        self.enterContext(patch.object(bus, "fetch_stop_context", side_effect=fetch))
        self.enterContext(patch.object(bus, "make_bus_embed", side_effect=lambda stop, *_: (stop["stop_name"], None)))
        self.interaction = NS(user=NS(id=7), guild=NS(id=1), message=NS(),
                              response=NS(defer=AsyncMock(), send_message=AsyncMock()),
                              followup=NS(send=AsyncMock()), edit_original_response=AsyncMock())
        self.view = bus.BusStopView(7, 1, 11)
        await self.view.fetch()
        self.view.rebuild_items()

    async def test_edit_failure_preserves_station_buttons_and_favorite_target(self):
        items = self.view.children
        self.interaction.edit_original_response.side_effect = RuntimeError("fixture")
        await self.view.on_next_stop(self.interaction)
        self.assertEqual((self.view.stop_id, self.view.ctx["index"], self.view.embed), (11, 0, "A"))
        self.assertEqual(self.view.children, items)
        self.assertFalse(self.view.is_finished())
        with patch.object(bus, "get_user_data", side_effect=lambda g, u, k, d: d), \
                patch.object(bus, "set_user_data") as save, patch.object(bus, "t", side_effect=lambda k, **kw: kw.get("name", k)):
            await self.view.on_favorite(self.interaction)
            save.assert_called_once_with(0, "7", "favorite_stops", ["1:11"])
            self.interaction.response.send_message.assert_awaited_once_with("A", ephemeral=True)

    async def test_success_hands_off_to_new_view_only_after_edit(self):
        await self.view.on_next_stop(self.interaction)
        new_view = self.interaction.edit_original_response.await_args.kwargs["view"]
        self.assertTrue(self.view.is_finished())
        self.assertIs(new_view.message, self.interaction.edit_original_response.return_value)
        self.assertEqual((new_view.stop_id, new_view.ctx["index"], new_view.embed), (22, 1, "B"))
        self.assertFalse(new_view.children[-3].disabled)
        self.assertTrue(new_view.children[-2].disabled)
