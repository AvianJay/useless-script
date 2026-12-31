import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

import ai_music
from tests.test_music_session import MusicSessionTestCase, make_track, music


DISCORD_DIR = Path(__file__).resolve().parents[1]
LOCALES = ("en", "zh-TW", "ja")


def _iso_ms(text):
    return int(datetime.fromisoformat(text).timestamp() * 1000)


class RadioStationRegistryTests(MusicSessionTestCase):
    def test_every_station_has_a_metadata_listener(self):
        for key in music.RADIO_STATIONS:
            with self.subTest(station=key):
                self.assertIsNotNone(self.cog._radio_loop_factory(key))

    def test_slash_choices_and_ai_enum_cover_every_station(self):
        choices = [choice.value for choice in music.Music.radio._params["station"].choices]
        self.assertEqual(choices, list(music.RADIO_STATIONS))
        self.assertLessEqual(len(choices), 25, "Discord allows at most 25 choices")
        schema = ai_music.MUSIC_CONTROL_SCHEMA["function"]["parameters"]["properties"]["station_key"]
        self.assertEqual(schema["enum"], list(music.RADIO_STATIONS))

    def test_station_strings_exist_in_every_locale(self):
        for locale in LOCALES:
            catalog = json.loads((DISCORD_DIR / "locales" / locale / "music.json").read_text(encoding="utf-8"))
            commands = json.loads((DISCORD_DIR / "locales" / locale / "_commands.json").read_text(encoding="utf-8"))
            choices = commands["music"]["music"]["radio"]["choice"]  # _commands.json 省略 cmd. 前綴
            for station in music.RADIO_STATIONS.values():
                with self.subTest(locale=locale, station=station.key):
                    node = catalog
                    for part in station.genre_key.split(".")[1:]:
                        node = node[part]
                    self.assertTrue(isinstance(node, str) and node.strip())
                    self.assertEqual(choices[station.key.replace("-", "_")], station.display_name)

    def test_resolve_station_key_accepts_keys_and_aliases(self):
        cases = {
            "listen.moe": "listenmoe",
            "  LISTEN-MOE ": "listenmoe",
            "r-a-d.io": "r-a-dio",
            "r_a_dio": "r-a-dio",
            "radio": "r-a-dio",
            "kpop": "listenmoe-kpop",
            "listenmoe_kpop": "listenmoe-kpop",
            "touhou": "gensokyo",
            "plaza": "nightwave-plaza",
            "lofi": "lautfm-lofi",
            "rp": "radioparadise",
            "mellow": "radioparadise-mellow",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(music.resolve_station_key(text), expected)
        self.assertIsNone(music.resolve_station_key("somafm"))
        self.assertIsNone(music.resolve_station_key(""))

    def test_station_names_are_unambiguous(self):
        seen = {}
        for station in music.RADIO_STATIONS.values():
            for name in (station.key, station.key.replace("-", "_"), *station.aliases):
                self.assertEqual(name, name.lower())
                self.assertIn(seen.setdefault(name, station.key), (station.key,), f"{name} is used by two stations")

    def _radio_panel(self):
        self.session.radio_station = "gensokyo"
        self.player.current = make_track("stream", stream=True)
        self.cog._latest_radio_info["gensokyo"] = {"title": "AIR", "artist": "GASEN", "listeners": 45}
        view = self.cog._build_panel_view(self.guild, self.session, self.player)
        select, = (item for item in view.walk_children() if isinstance(item, discord.ui.Select))
        menu, = (item for item in view.walk_children() if isinstance(item, discord.ui.OverflowMenu))
        return select, menu

    async def test_radio_panel_lists_stations_and_marks_the_current_one(self):
        select, menu = self._radio_panel()
        self.assertLessEqual(len(select.options), 25)
        self.assertEqual([option.value for option in select.options], list(music.RADIO_STATIONS))
        self.assertEqual([option.value for option in select.options if option.default], ["gensokyo"])
        self.assertTrue(all(option.description for option in select.options))
        # 電台沒有歌詞和自動播放
        labels = {item.label for item in menu.walk_children()}
        self.assertFalse(labels & {music.t("music.btn.lyrics"), music.t("music.menu.autoplay_on")})
        self.assertIn(music.t("music.menu.filter"), labels)

    async def test_failed_station_switch_resets_the_menu(self):
        select, _ = self._radio_panel()
        select._values = ["listenmoe"]
        interaction = SimpleNamespace(
            guild=self.guild, user=self.owner, channel=None, response=SimpleNamespace(defer=AsyncMock()))
        with (
            patch.object(self.cog, "op_radio", AsyncMock(return_value=music._fail("failed", "x"))) as switch,
            patch.object(self.cog, "_send_interaction", AsyncMock()),
        ):
            await select.callback(interaction)
        switch.assert_awaited_once_with(self.guild, self.owner, None, "listenmoe")
        self.cog._schedule_panel.assert_called_once_with(self.guild.id)


class RadioMetadataParserTests(MusicSessionTestCase):
    def test_nightwave_plaza(self):
        info = music._parse_plaza_status({
            "song": {
                "artist": "Ocean Shores", "album": "CONTENT FEELINGS", "title": "WORKING IT OUT", "length": 261,
                "artwork_src": "https://i.plaza.one/artwork_491fb26f974cb1ebe4ec865b-1794639385.jpg", "position": 126,
            },
            "listeners": 185,
            "updated_at": 1796628163,
        })
        self.assertEqual(info["title"], "WORKING IT OUT")
        self.assertEqual(info["artist"], "Ocean Shores")
        self.assertEqual(info["album"], "CONTENT FEELINGS")
        self.assertEqual(info["display"], "Ocean Shores - WORKING IT OUT")
        self.assertEqual(info["thumbnail"], "https://i.plaza.one/artwork_491fb26f974cb1ebe4ec865b-1794639385.jpg")
        self.assertEqual(info["duration"], 261_000)
        self.assertEqual(_iso_ms(info["start_time"]), (1796628163 - 126) * 1000)
        self.assertEqual(info["listeners"], 185)

    def test_gensokyo_radio(self):
        info = music._parse_gensokyo_status({
            "SERVERINFO": {"LISTENERS": 45, "STATUS": "OK"},
            "SONGINFO": {"TITLE": "AIR", "ARTIST": "GASEN", "ALBUM": "MAZY LIGHTS", "CIRCLE": "Pearls Before Swine"},
            "SONGTIMES": {"DURATION": 230, "PLAYED": 137, "SONGSTART": 1796628027, "SONGEND": 1796628257},
            "SONGDATA": {"SONGID": 108690, "ALBUMID": 10908},
            "MISC": {"ALBUMART": "1279_Z40zgxeWT6.jpg"},
        })
        self.assertEqual(info["display"], "GASEN - AIR")
        self.assertEqual(info["album"], "MAZY LIGHTS")
        self.assertEqual(info["thumbnail"], "https://cdn.gensokyoradio.net/images/albums/500/1279_Z40zgxeWT6.jpg")
        self.assertEqual(info["url"], "https://gensokyoradio.net/music/album/10908/")
        self.assertEqual(info["duration"], 230_000)
        self.assertEqual(_iso_ms(info["start_time"]), 1796628027_000)
        self.assertEqual(info["listeners"], 45)

        bare = music._parse_gensokyo_status({"SONGINFO": {"TITLE": "Song", "ARTIST": ""}, "MISC": {"ALBUMART": ""}})
        self.assertEqual(bare, {"title": "Song", "display": "Song"})

    def test_radio_paradise(self):
        info = music._parse_radio_paradise_status({
            "song": [{
                "play_time": 1796638513910, "cover": "covers/l/11361.jpg", "album": "Relish",
                "artist": "Joan Osborne", "duration": "315089", "title": "One of Us",
            }],
            "chan": 0,
            "cover_base_url": "https://img.radioparadise.com/",
        })
        self.assertEqual(info["display"], "Joan Osborne - One of Us")
        self.assertEqual(info["album"], "Relish")
        self.assertEqual(info["thumbnail"], "https://img.radioparadise.com/covers/l/11361.jpg")
        self.assertEqual(info["duration"], 315_089)
        self.assertAlmostEqual(_iso_ms(info["start_time"]), 1796638513910, delta=1)

    def test_laut_fm(self):
        info = music._parse_laut_fm_song({
            "type": "song", "title": "Fly", "album": "", "length": 123, "artist": {"name": "Mojo"},
            "started_at": "2026-12-07 08:22:11 +0100", "ends_at": "2026-12-07 08:24:14 +0100",
        })
        self.assertEqual(info["display"], "Mojo - Fly")
        self.assertNotIn("album", info)
        self.assertNotIn("thumbnail", info)
        self.assertEqual(info["duration"], 123_000)
        self.assertEqual(_iso_ms(info["start_time"]), _iso_ms("2026-12-07T07:22:11+00:00"))

    def test_parsers_reject_unexpected_payloads(self):
        for parser in (music._parse_plaza_status, music._parse_gensokyo_status, music._parse_radio_paradise_status, music._parse_laut_fm_song):
            for payload in (None, [], {}, {"song": None}, {"song": []}, {"SONGINFO": "x"}):
                with self.subTest(parser=parser.__name__, payload=payload):
                    self.assertIsNone(parser(payload))

    def test_parsed_info_feeds_presence_timestamps(self):
        info = music._parse_plaza_status({
            "song": {"artist": "A", "title": "B", "length": 200, "position": 50},
            "updated_at": 1_800_000_000,
        })
        self.assertEqual(music.music_presence.parse_iso_ms(info["start_time"]), 1_799_999_950_000)


class RadioPollTests(MusicSessionTestCase):
    def test_poll_delay_follows_song_end(self):
        start = datetime.fromtimestamp(1000, timezone.utc).isoformat()
        info = {"start_time": start, "duration": 100_000}
        self.assertEqual(music._radio_poll_delay(info, now=1090), 12)          # 10 秒後換曲，多等 2 秒
        self.assertEqual(music._radio_poll_delay(info, now=1000), music.RADIO_POLL_MAX_SECONDS)
        self.assertEqual(music._radio_poll_delay(info, now=1099.5), music.RADIO_POLL_MIN_SECONDS)
        self.assertEqual(music._radio_poll_delay(info, now=1200), music.RADIO_POLL_MIN_SECONDS)  # API 還沒更新
        self.assertEqual(music._radio_poll_delay({"title": "x"}), music.RADIO_POLL_DEFAULT_SECONDS)
        self.assertEqual(music._radio_poll_delay(None), music.RADIO_POLL_DEFAULT_SECONDS)

    def _fake_http(self, payload=None, error=None):
        response = MagicMock()
        response.raise_for_status = MagicMock(side_effect=error)
        response.json = AsyncMock(return_value=payload)

        class _Request:
            async def __aenter__(self):
                return response

            async def __aexit__(self, *exc):
                return False

        http = MagicMock()
        http.get = MagicMock(return_value=_Request())
        self.cog._get_http_session = AsyncMock(return_value=http)
        return http

    async def test_poll_loop_publishes_info_until_station_is_unused(self):
        http = self._fake_http({"SONGINFO": {"TITLE": "AIR", "ARTIST": "GASEN"}})
        self.cog._has_active_radio_station = MagicMock(side_effect=[True, True, False])
        self.cog._set_radio_info = MagicMock()
        with patch.object(music.asyncio, "sleep", new=AsyncMock()) as sleep:
            await self.cog._poll_radio_loop("gensokyo")

        self.assertEqual(http.get.call_count, 2)
        self.assertEqual(http.get.call_args.args[0], music.RADIO_POLLERS["gensokyo"][0])
        self.cog._set_radio_info.assert_called_with("gensokyo", {"title": "AIR", "artist": "GASEN", "display": "GASEN - AIR"})
        sleep.assert_awaited_with(music.RADIO_POLL_DEFAULT_SECONDS)

    async def test_poll_loop_backs_off_on_errors(self):
        self._fake_http(error=RuntimeError("503"))
        self.cog._has_active_radio_station = MagicMock(side_effect=[True, True, True, False])
        self.cog._set_radio_info = MagicMock()
        with patch.object(music.asyncio, "sleep", new=AsyncMock()) as sleep:
            await self.cog._poll_radio_loop("nightwave-plaza")

        self.assertEqual([call.args[0] for call in sleep.await_args_list], [5, 10, 15])
        self.cog._set_radio_info.assert_not_called()

    async def test_listen_moe_kpop_uses_its_own_gateway(self):
        connected = []

        class _Socket:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            def __aiter__(self):
                return self

            async def __anext__(self):
                raise StopAsyncIteration

        http = MagicMock()
        http.ws_connect = MagicMock(side_effect=lambda url: connected.append(url) or _Socket())
        self.cog._get_http_session = AsyncMock(return_value=http)
        self.cog._has_active_radio_station = MagicMock(side_effect=[True, False])
        await self.cog._listen_moe_loop("listenmoe-kpop")
        self.assertEqual(connected, ["wss://listen.moe/kpop/gateway_v2"])


if __name__ == "__main__":
    import unittest
    unittest.main()
