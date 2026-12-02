import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch


DISCORD_DIR = Path(__file__).resolve().parents[1]


def _load_music_module():
    fake_globalenv = types.ModuleType("globalenv")
    fake_globalenv.bot = MagicMock()
    fake_globalenv.bot.add_cog = AsyncMock()
    fake_globalenv.config = MagicMock(return_value=[])
    fake_globalenv.on_close_tasks = set()
    fake_globalenv.get_server_config = MagicMock()
    fake_globalenv.set_server_config = MagicMock(return_value=True)
    fake_globalenv.get_all_server_config_key = MagicMock(return_value={})

    fake_logger = types.ModuleType("logger")
    fake_logger.log = MagicMock()

    spec = importlib.util.spec_from_file_location("music_restore_test_module", DISCORD_DIR / "Music.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    with patch.dict(sys.modules, {"globalenv": fake_globalenv, "logger": fake_logger}):
        spec.loader.exec_module(module)
    return module


music = _load_music_module()


class FakePermissions:
    def __init__(
        self,
        *,
        view_channel=True,
        connect=True,
        speak=True,
        move_members=False,
        mute_members=True,
        send_messages=True,
        send_messages_in_threads=True,
    ):
        self.view_channel = view_channel
        self.connect = connect
        self.speak = speak
        self.move_members = move_members
        self.mute_members = mute_members
        self.send_messages = send_messages
        self.send_messages_in_threads = send_messages_in_threads


class FakeTextChannel:
    def __init__(self, channel_id, guild, permissions=None):
        self.id = channel_id
        self.guild = guild
        self._permissions = permissions or FakePermissions()
        self.send = AsyncMock()

    def permissions_for(self, member):
        return self._permissions


class FakeVoiceChannel:
    def __init__(self, channel_id, guild, player=None, permissions=None, members=None, user_limit=0):
        self.id = channel_id
        self.guild = guild
        self._permissions = permissions or FakePermissions()
        self.members = list(members or [])
        self.user_limit = user_limit
        self.connect = AsyncMock(return_value=player)

    def permissions_for(self, member):
        return self._permissions


class FakeStageChannel(FakeVoiceChannel):
    pass


def make_track(name, *, length=120_000, seekable=True):
    return SimpleNamespace(
        track_id=f"encoded-{name}",
        uri=f"https://example.com/{name}",
        title=name,
        length=length,
        is_seekable=seekable,
    )


def make_player(channel, *, current=None, position=0, volume=80, paused=False):
    return SimpleNamespace(
        channel=channel,
        current=current,
        position=position,
        volume=volume,
        is_paused=paused,
        is_playing=bool(current),
        play=AsyncMock(),
        stop=AsyncMock(),
        destroy=AsyncMock(),
        set_volume=AsyncMock(),
        set_pause=AsyncMock(),
    )


class MusicNodeConfigTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = MagicMock()
        self.cog = music.Music(self.bot)
        self.cog._schedule_saved_sessions_restore = MagicMock()

    async def test_nodelink_only_uses_shared_pool_and_per_node_options(self):
        settings = {
            "lavalink_nodes": [],
            "nodelink_nodes": [{
                "id": "NL_MAIN",
                "name": "NodeLink Main",
                "host": "music.example.com",
                "port": 443,
                "password": "test-password",
                "secure": True,
                "lyrics": True,
                "search": False,
                "fallback": False,
            }],
        }
        with (
            patch.object(music, "config", side_effect=lambda key, default: settings.get(key, default)),
            patch.object(music.lava_lyra.NodePool, "create_node", autospec=True) as create_node,
            patch.object(music, "on_close_tasks", set()) as close_tasks,
        ):
            await self.cog.on_ready()
            await self.cog.on_ready()

        create_node.assert_awaited_once_with(
            bot=self.bot,
            host="music.example.com",
            port=443,
            password="test-password",
            identifier="NL_MAIN",
            lyrics=True,
            search=False,
            fallback=False,
            secure=True,
        )
        self.assertEqual(self.cog.node_names, {"NL_MAIN": "NodeLink Main"})
        self.cog._schedule_saved_sessions_restore.assert_called_once_with()
        self.assertIn(self.cog.music_quit_task, close_tasks)
        self.assertIn(self.cog._shutdown_radio_tasks, close_tasks)

    async def test_mixed_nodes_have_unique_default_ids_and_keep_legacy_defaults(self):
        settings = {"lavalink_nodes": [{}], "nodelink_nodes": [{}]}
        with (
            patch.object(music, "config", side_effect=lambda key, default: settings.get(key, default)),
            patch.object(music.lava_lyra.NodePool, "create_node", autospec=True) as create_node,
            patch.object(music, "on_close_tasks", set()),
        ):
            await self.cog.on_ready()

        self.assertEqual(
            [call.kwargs["identifier"] for call in create_node.await_args_list],
            ["NODE_0", "NODELINK_0"],
        )
        for call in create_node.await_args_list:
            self.assertEqual(call.kwargs["host"], "localhost")
            self.assertEqual(call.kwargs["port"], 2333)
            self.assertFalse(call.kwargs["lyrics"])
            self.assertTrue(call.kwargs["search"])
            self.assertTrue(call.kwargs["fallback"])
            self.assertFalse(call.kwargs["secure"])
        self.cog._schedule_saved_sessions_restore.assert_called_once_with()

    async def test_failed_lavalink_still_connects_nodelink_and_restores(self):
        settings = {"lavalink_nodes": [{"id": "LL"}], "nodelink_nodes": [{"id": "NL"}]}
        with (
            patch.object(music, "config", side_effect=lambda key, default: settings.get(key, default)),
            patch.object(
                music.lava_lyra.NodePool,
                "create_node",
                autospec=True,
                side_effect=[RuntimeError("offline"), SimpleNamespace()],
            ) as create_node,
            patch.object(music, "on_close_tasks", set()),
        ):
            await self.cog.on_ready()

        self.assertEqual(create_node.await_count, 2)
        self.assertEqual(self.cog.node_names, {"NL": "NL"})
        self.cog._schedule_saved_sessions_restore.assert_called_once_with()


class MusicRestoreTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        music.sessions.clear()
        music.leave_timers.clear()
        self.bot = MagicMock()
        self.bot.get_channel.return_value = None
        self.bot.fetch_channel = AsyncMock(side_effect=music.discord.NotFound(MagicMock(), "missing"))
        self.cog = music.Music(self.bot)

    async def asyncTearDown(self):
        pending_tasks = []
        for guild_id in list(self.cog._pending_restores):
            pending = self.cog._cancel_pending_restore(guild_id)
            if pending and pending.timeout_task:
                pending_tasks.append(pending.timeout_task)
        if pending_tasks:
            await asyncio.gather(*pending_tasks, return_exceptions=True)
        for task in list(music.leave_timers.values()):
            task.cancel()
        if music.leave_timers:
            await asyncio.gather(*music.leave_timers.values(), return_exceptions=True)
        music.leave_timers.clear()

    def test_build_track_snapshot_records_full_state_without_text_channel(self):
        guild = SimpleNamespace(id=100)
        voice = SimpleNamespace(id=200)
        current = make_track("current")
        queued = make_track("queued")
        player = make_player(voice, current=current, position=12_345, volume=37, paused=True)
        session = music.ensure_session(guild.id)
        session.queue.add(queued)
        session.loop_mode = music.LoopMode.QUEUE

        snapshot = self.cog._build_music_snapshot(guild, player)

        self.assertEqual(snapshot["version"], 2)
        self.assertEqual(snapshot["mode"], "track")
        self.assertEqual(snapshot["voice_channel_id"], 200)
        self.assertIsNone(snapshot["text_channel_id"])
        self.assertEqual(snapshot["current"]["encoded"], "encoded-current")
        self.assertEqual(snapshot["current"]["position_ms"], 12_345)
        self.assertEqual(snapshot["queue"][0]["encoded"], "encoded-queued")
        self.assertEqual(snapshot["volume"], 37)
        self.assertTrue(snapshot["paused"])
        self.assertEqual(snapshot["loop_mode"], music.LoopMode.QUEUE.value)
        self.assertIn("saved_at", snapshot)

    def test_build_radio_snapshot_records_station_and_channels(self):
        guild = SimpleNamespace(id=101)
        voice = SimpleNamespace(id=201)
        text = SimpleNamespace(id=301)
        player = make_player(voice, current=make_track("stream"), volume=55)
        session = music.ensure_session(guild.id)
        session.text_channel = text
        session.radio_station = "listenmoe"

        snapshot = self.cog._build_music_snapshot(guild, player)

        self.assertEqual(snapshot["mode"], "radio")
        self.assertEqual(snapshot["radio_station"], "listenmoe")
        self.assertEqual(snapshot["text_channel_id"], 301)
        self.assertIsNone(snapshot["current"])
        self.assertEqual(snapshot["queue"], [])

    async def test_encoded_track_falls_back_to_uri(self):
        fallback_track = make_track("fallback")
        node = SimpleNamespace(
            build_track=AsyncMock(side_effect=RuntimeError("decode failed")),
            get_tracks=AsyncMock(return_value=[fallback_track]),
        )

        loaded = await self.cog._load_saved_track(
            node,
            {"encoded": "bad-encoded", "uri": "https://example.com/fallback"},
        )

        self.assertIs(loaded, fallback_track)
        node.build_track.assert_awaited_once_with("bad-encoded")
        node.get_tracks.assert_awaited_once_with("https://example.com/fallback")

    async def test_saved_track_prefers_fresh_uri_resolution(self):
        fresh_track = make_track("fresh")
        node = SimpleNamespace(
            build_track=AsyncMock(),
            get_tracks=AsyncMock(return_value=[fresh_track]),
        )

        loaded = await self.cog._load_saved_track(
            node,
            {"encoded": "stale-encoded", "uri": "https://example.com/fresh"},
            prefer_uri=True,
        )

        self.assertIs(loaded, fresh_track)
        node.get_tracks.assert_awaited_once_with("https://example.com/fresh")
        node.build_track.assert_not_awaited()

    def test_voice_permission_checks_missing_permission_capacity_and_stage(self):
        bot_member = SimpleNamespace()
        guild = SimpleNamespace(me=bot_member)
        missing_speak = FakeVoiceChannel(1, guild, permissions=FakePermissions(speak=False))
        full = FakeVoiceChannel(2, guild, members=[object()], user_limit=1)
        stage = FakeStageChannel(3, guild, permissions=FakePermissions(mute_members=False))

        with patch.object(music.discord, "VoiceChannel", FakeVoiceChannel), patch.object(music.discord, "StageChannel", FakeStageChannel):
            self.assertIn("speak", self.cog._voice_restore_error(guild, missing_speak))
            self.assertIn("已滿", self.cog._voice_restore_error(guild, full))
            self.assertIn("mute_members", self.cog._voice_restore_error(guild, stage))

    async def test_auto_restore_applies_seek_queue_volume_pause_and_loop(self):
        bot_member = SimpleNamespace(edit=AsyncMock())
        guild = SimpleNamespace(id=500, me=bot_member, voice_client=None)
        human = SimpleNamespace(bot=False)
        player = make_player(None, current=None, paused=False)
        player.guild = guild
        voice = FakeVoiceChannel(600, guild, player=player, members=[human])
        player.channel = voice
        text = FakeTextChannel(700, guild)
        guild.get_channel = MagicMock(side_effect=lambda channel_id: voice if channel_id == 600 else None)
        self.bot.get_channel.return_value = text

        current = make_track("current")
        queued = make_track("queued")
        node = SimpleNamespace(
            build_track=AsyncMock(),
            get_tracks=AsyncMock(side_effect=[[current], [queued]]),
        )
        player.node = node
        saved = {
            "version": 2,
            "mode": "track",
            "voice_channel_id": 600,
            "text_channel_id": 700,
            "current": {"encoded": "one", "uri": current.uri, "position_ms": 4321},
            "queue": [{"encoded": "two", "uri": queued.uri}],
            "volume": 42,
            "paused": True,
            "loop_mode": music.LoopMode.QUEUE.value,
            "radio_station": None,
        }

        with (
            patch.object(music.discord, "VoiceChannel", FakeVoiceChannel),
            patch.object(music.discord, "StageChannel", FakeStageChannel),
            patch.object(music.lava_lyra.NodePool, "get_node", return_value=node),
            patch.object(music, "set_server_config", return_value=True) as save_config,
            patch.object(self.cog, "_start_empty_channel_timer") as start_timer,
        ):
            restored = await self.cog._restore_saved_session(guild, saved)

        self.assertTrue(restored)
        player_cls = voice.connect.await_args.kwargs["cls"]
        self.assertIs(player_cls.keywords["node"], node)
        player.set_volume.assert_awaited_once_with(42)
        player.play.assert_awaited_once_with(current, start=4321)
        player.set_pause.assert_awaited_once_with(True)
        session = music.get_session(guild.id)
        self.assertEqual(list(session.queue), [queued])
        self.assertEqual(session.loop_mode, music.LoopMode.QUEUE)
        self.assertIs(session.text_channel, text)
        save_config.assert_not_called()

        pending = self.cog._pending_restores[guild.id]
        with (
            patch.object(music, "RESTORE_STABILITY_SECONDS", 0),
            patch.object(music, "set_server_config", return_value=True) as confirm_save,
        ):
            await self.cog._confirm_restore_started(player, current)
            await pending.timeout_task

        confirm_save.assert_called_once_with(guild.id, music.MUSIC_SAVED_STATE_KEY, None)
        start_timer.assert_called_once_with(guild, player)

    async def test_auto_restore_load_failure_keeps_snapshot_and_does_not_connect(self):
        bot_member = SimpleNamespace(edit=AsyncMock())
        guild = SimpleNamespace(id=501, me=bot_member, voice_client=None)
        voice = FakeVoiceChannel(601, guild, permissions=FakePermissions())
        text = FakeTextChannel(701, guild)
        guild.get_channel = MagicMock(return_value=voice)
        self.bot.get_channel.return_value = text
        node = SimpleNamespace(
            build_track=AsyncMock(side_effect=RuntimeError("decode failed")),
            get_tracks=AsyncMock(side_effect=RuntimeError("load failed")),
        )
        saved = {
            "version": 2,
            "mode": "track",
            "voice_channel_id": 601,
            "text_channel_id": 701,
            "current": {"encoded": "broken", "uri": "https://example.com/broken", "position_ms": 0},
            "queue": [],
        }

        with (
            patch.object(music.discord, "VoiceChannel", FakeVoiceChannel),
            patch.object(music.discord, "StageChannel", FakeStageChannel),
            patch.object(music.lava_lyra.NodePool, "get_node", return_value=node),
            patch.object(music, "set_server_config", return_value=True) as save_config,
        ):
            restored = await self.cog._restore_saved_session(guild, saved)

        self.assertFalse(restored)
        voice.connect.assert_not_awaited()
        save_config.assert_not_called()
        self.assertTrue(any("已保留" in call.args[0] for call in text.send.await_args_list))

    async def test_auto_restore_play_failure_disconnects_and_keeps_snapshot(self):
        bot_member = SimpleNamespace(edit=AsyncMock())
        guild = SimpleNamespace(id=506, me=bot_member, voice_client=None)
        player = make_player(None, current=None)
        player.guild = guild
        player.play.side_effect = RuntimeError("play failed")
        voice = FakeVoiceChannel(606, guild, player=player, members=[SimpleNamespace(bot=False)])
        player.channel = voice
        guild.get_channel = MagicMock(return_value=voice)
        track = make_track("play-failure")
        node = SimpleNamespace(build_track=AsyncMock(), get_tracks=AsyncMock(return_value=[track]))
        player.node = node
        saved = {
            "version": 2,
            "mode": "track",
            "voice_channel_id": 606,
            "text_channel_id": None,
            "current": {"encoded": "play-failure", "uri": track.uri, "position_ms": 10},
            "queue": [],
            "volume": 100,
        }

        with (
            patch.object(music.discord, "VoiceChannel", FakeVoiceChannel),
            patch.object(music.discord, "StageChannel", FakeStageChannel),
            patch.object(music.lava_lyra.NodePool, "get_node", return_value=node),
            patch.object(music, "set_server_config", return_value=True) as save_config,
        ):
            restored = await self.cog._restore_saved_session(guild, saved)

        self.assertFalse(restored)
        save_config.assert_not_called()
        player.stop.assert_awaited_once()
        player.destroy.assert_awaited_once()
        self.assertNotIn(guild.id, music.sessions)

    async def test_auto_restore_missing_permission_keeps_snapshot(self):
        guild = SimpleNamespace(id=502, me=SimpleNamespace(), voice_client=None)
        voice = FakeVoiceChannel(602, guild, permissions=FakePermissions(connect=False))
        guild.get_channel = MagicMock(return_value=voice)
        saved = {
            "version": 2,
            "mode": "radio",
            "voice_channel_id": 602,
            "text_channel_id": None,
            "radio_station": "listenmoe",
        }

        with (
            patch.object(music.discord, "VoiceChannel", FakeVoiceChannel),
            patch.object(music.discord, "StageChannel", FakeStageChannel),
            patch.object(music, "set_server_config", return_value=True) as save_config,
        ):
            restored = await self.cog._restore_saved_session(guild, saved)

        self.assertFalse(restored)
        voice.connect.assert_not_awaited()
        save_config.assert_not_called()

    async def test_auto_restore_radio_uses_existing_activation_path(self):
        bot_member = SimpleNamespace(edit=AsyncMock())
        guild = SimpleNamespace(id=503, me=bot_member, voice_client=None)
        player = make_player(None, current=None)
        player.guild = guild
        voice = FakeVoiceChannel(603, guild, player=player, members=[SimpleNamespace(bot=False)])
        player.channel = voice
        text = FakeTextChannel(703, guild)
        node = SimpleNamespace(_available=True)
        player.node = node
        guild.get_channel = MagicMock(return_value=voice)
        self.bot.get_channel.return_value = text
        saved = {
            "version": 2,
            "mode": "radio",
            "voice_channel_id": 603,
            "text_channel_id": 703,
            "volume": 65,
            "paused": True,
            "radio_station": "r-a-dio",
        }

        with (
            patch.object(music.discord, "VoiceChannel", FakeVoiceChannel),
            patch.object(music.discord, "StageChannel", FakeStageChannel),
            patch.object(music.lava_lyra.NodePool, "get_node", return_value=node),
            patch.object(self.cog, "_activate_radio_mode", AsyncMock()) as activate,
            patch.object(self.cog, "_start_empty_channel_timer"),
            patch.object(music, "set_server_config", return_value=True) as save_config,
        ):
            restored = await self.cog._restore_saved_session(guild, saved)

        self.assertTrue(restored)
        player.set_volume.assert_awaited_once_with(65)
        activate.assert_awaited_once_with(guild, text, player, music.RADIO_STATIONS["r-a-dio"])
        player.set_pause.assert_awaited_once_with(True)
        save_config.assert_not_called()
        player_cls = voice.connect.await_args.kwargs["cls"]
        self.assertIs(player_cls.keywords["node"], node)

        pending = self.cog._pending_restores[guild.id]
        with (
            patch.object(music, "RESTORE_STABILITY_SECONDS", 0),
            patch.object(music, "set_server_config", return_value=True) as confirm_save,
        ):
            await self.cog._confirm_restore_started(player, None)
            await pending.timeout_task

        confirm_save.assert_called_once_with(guild.id, music.MUSIC_SAVED_STATE_KEY, None)

    async def test_load_failed_during_pending_restore_does_not_advance_queue(self):
        guild = SimpleNamespace(id=508)
        player = make_player(SimpleNamespace(members=[]), current=None)
        player.guild = guild
        queued = make_track("queued")

        for reason in ("LOAD_FAILED", "loadFailed", "TrackEndReason.LOAD_FAILED"):
            with self.subTest(reason=reason):
                session = music.ensure_session(guild.id)
                session.queue.clear()
                session.queue.add(queued)
                player.play.reset_mock()
                text = SimpleNamespace(send=AsyncMock())
                self.cog._arm_restore_confirmation(guild, player, make_track("restored"), text)

                with patch.object(self.cog, "_discard_restore_player", AsyncMock()) as discard:
                    await self.cog._on_lyra_track_end_impl(player, None, reason)

                # 還原流程優先處理（回報失敗並保留快照），不能被一般的換歌邏輯搶走
                discard.assert_awaited_once_with(guild.id, player)
                self.assertEqual(list(session.queue), [queued])
                player.play.assert_not_awaited()
                self.assertNotIn(guild.id, self.cog._pending_restores)

    async def test_load_failed_variants_advance_queue_during_normal_playback(self):
        guild = SimpleNamespace(id=512)
        player = make_player(SimpleNamespace(members=[]), current=None)
        player.guild = guild
        failed = make_track("failed")
        queued = make_track("queued")
        self.cog._schedule_panel = MagicMock()

        for reason in ("LOAD_FAILED", "loadFailed", "TrackEndReason.LOAD_FAILED"):
            with self.subTest(reason=reason):
                music.sessions.clear()
                session = music.ensure_session(guild.id)
                session.queue.add(queued)
                player.current = None
                player.play.reset_mock()
                player.destroy.reset_mock()

                await self.cog._on_lyra_track_end_impl(player, failed, reason)

                # 以前 loadFailed 會讓播放卡死；現在會通知並接著播下一首
                player.play.assert_awaited_once_with(queued)
                player.destroy.assert_not_awaited()
                self.assertEqual(list(session.queue), [])
                self.assertEqual(session.consecutive_failures, 1)
                self.assertEqual(session.active_notice()[0], "music.notice.track_failed")

    async def test_track_exception_during_stability_keeps_snapshot(self):
        guild = SimpleNamespace(id=509)
        player = make_player(SimpleNamespace(members=[]), current=None)
        player.guild = guild
        track = make_track("restore-failure")
        text = SimpleNamespace(send=AsyncMock())
        pending = self.cog._arm_restore_confirmation(
            guild,
            player,
            track,
            text,
            saved_state={"version": 2, "mode": "track"},
        )
        self.cog._start_restore_confirmation_timeout(guild, pending)
        await self.cog._confirm_restore_started(player, track)
        stability_task = pending.timeout_task

        with (
            patch.object(self.cog, "_select_restore_node", return_value=None),
            patch.object(self.cog, "_discard_restore_player", AsyncMock()) as discard,
            patch.object(music, "set_server_config", return_value=True) as save_config,
        ):
            await self.cog.on_lyra_track_exception(player, track, {"message": "HTTP 403"})
            await self.cog._on_lyra_track_end_impl(player, None, "loadFailed")

        await asyncio.gather(stability_task, return_exceptions=True)
        discard.assert_awaited_once_with(guild.id, player)
        save_config.assert_not_called()
        self.assertNotIn(guild.id, self.cog._pending_restores)
        self.assertIn("HTTP 403", text.send.await_args.args[0])

    async def test_failed_restore_retries_on_an_untried_node(self):
        guild = SimpleNamespace(id=510)
        failed_node = SimpleNamespace(_available=True)
        next_node = SimpleNamespace(_available=True)
        player = make_player(SimpleNamespace(members=[]), current=None)
        player.guild = guild
        player.node = failed_node
        text = SimpleNamespace(send=AsyncMock())
        saved = {"version": 2, "mode": "track"}
        self.cog._arm_restore_confirmation(guild, player, make_track("failed"), text, saved_state=saved)

        with (
            patch.object(music.lava_lyra.NodePool, "_nodes", {"failed": failed_node, "next": next_node}),
            patch.object(self.cog, "_discard_restore_player", AsyncMock()) as discard,
            patch.object(self.cog, "_restore_saved_session_impl", AsyncMock(return_value=True)) as retry,
        ):
            handled = await self.cog._fail_pending_restore(player)

        self.assertTrue(handled)
        discard.assert_awaited_once_with(guild.id, player)
        retry.assert_awaited_once_with(
            guild,
            saved,
            restore_node=next_node,
            failed_nodes={id(failed_node)},
        )
        self.assertIn("其他 Lavalink 節點", text.send.await_args.args[0])

    async def test_failed_restore_reports_final_error_when_all_nodes_exhausted(self):
        guild = SimpleNamespace(id=511)
        first_node = SimpleNamespace(_available=True)
        second_node = SimpleNamespace(_available=True)
        player = make_player(SimpleNamespace(members=[]), current=None)
        player.guild = guild
        player.node = first_node
        text = SimpleNamespace(send=AsyncMock())
        pending = self.cog._arm_restore_confirmation(
            guild,
            player,
            make_track("failed"),
            text,
            saved_state={"version": 2, "mode": "track"},
            failed_nodes={id(second_node)},
        )
        pending.error = "HTTP 403"

        with (
            patch.object(music.lava_lyra.NodePool, "_nodes", {"first": first_node, "second": second_node}),
            patch.object(self.cog, "_discard_restore_player", AsyncMock()) as discard,
            patch.object(self.cog, "_restore_saved_session_impl", AsyncMock()) as retry,
        ):
            handled = await self.cog._fail_pending_restore(player)

        self.assertTrue(handled)
        discard.assert_awaited_once_with(guild.id, player)
        retry.assert_not_awaited()
        self.assertNotIn(guild.id, self.cog._pending_restores)
        self.assertIn("HTTP 403", text.send.await_args.args[0])
        self.assertIn("已保留", text.send.await_args.args[0])

    async def test_shutdown_saves_guild_without_text_mapping_before_destroy(self):
        guild = SimpleNamespace(id=504)
        voice = SimpleNamespace(id=604)
        player = make_player(voice, current=make_track("shutdown"), position=999)
        guild.voice_client = player
        self.bot.guilds = [guild]

        with patch.object(music, "set_server_config", return_value=True) as save_config:
            await self.cog.music_quit_task()
            await self.cog.music_quit_task()

        snapshot = save_config.call_args.args[2]
        self.assertEqual(snapshot["voice_channel_id"], 604)
        self.assertEqual(snapshot["current"]["position_ms"], 999)
        player.stop.assert_awaited_once()
        player.destroy.assert_awaited_once()

    async def test_empty_restored_channel_starts_leave_timer(self):
        guild = SimpleNamespace(id=507)
        voice = SimpleNamespace(members=[])
        player = SimpleNamespace(channel=voice)
        wait_forever = asyncio.Event()

        async def fake_timeout(guild_id, active_player):
            await wait_forever.wait()

        with patch.object(self.cog, "_auto_leave_after_timeout", side_effect=fake_timeout):
            self.cog._start_empty_channel_timer(guild, player)
            task = music.leave_timers[guild.id]
            await asyncio.sleep(0)

        self.assertFalse(task.done())
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def test_restore_scheduler_runs_only_once(self):
        self.cog._restore_saved_sessions = AsyncMock()

        self.cog._schedule_saved_sessions_restore()
        task = self.cog._restore_task
        self.cog._schedule_saved_sessions_restore()
        await task

        self.cog._restore_saved_sessions.assert_awaited_once()

    async def test_manual_restore_accepts_legacy_uri_snapshot(self):
        bot_member = SimpleNamespace(edit=AsyncMock())
        guild = SimpleNamespace(id=505, me=bot_member, voice_client=None)
        player = make_player(None, current=None)
        player.guild = guild
        voice = FakeVoiceChannel(605, guild, player=player, members=[SimpleNamespace(bot=False)])
        player.channel = voice
        guild.get_channel = MagicMock(return_value=voice)
        interaction = SimpleNamespace(
            guild=guild,
            user=SimpleNamespace(voice=SimpleNamespace(channel=voice)),
            channel=SimpleNamespace(id=705),
            response=SimpleNamespace(defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        first = make_track("legacy-one")
        second = make_track("legacy-two")
        node = SimpleNamespace(
            build_track=AsyncMock(),
            get_tracks=AsyncMock(side_effect=[[first], [second]]),
        )

        with (
            patch.object(music.discord, "VoiceChannel", FakeVoiceChannel),
            patch.object(music.discord, "StageChannel", FakeStageChannel),
            patch.object(self.cog, "_ensure_not_radio_mode", AsyncMock(return_value=True)),
            patch.object(self.cog, "_start_empty_channel_timer"),
            patch.object(music.lava_lyra.NodePool, "get_node", return_value=node),
            patch.object(music, "get_server_config", return_value={"uris": [first.uri, second.uri]}),
            patch.object(music, "set_server_config", return_value=True) as save_config,
        ):
            await music.Music.restore_queue.callback(self.cog, interaction)

        player.play.assert_awaited_once_with(first, start=0)
        self.assertEqual(list(music.get_queue(guild.id)), [second])
        player_cls = voice.connect.await_args.kwargs["cls"]
        self.assertIs(player_cls.keywords["node"], node)
        save_config.assert_not_called()

        pending = self.cog._pending_restores[guild.id]
        with (
            patch.object(music, "RESTORE_STABILITY_SECONDS", 0),
            patch.object(music, "set_server_config", return_value=True) as confirm_save,
        ):
            await self.cog._confirm_restore_started(player, first)
            await pending.timeout_task

        confirm_save.assert_called_once_with(guild.id, music.MUSIC_SAVED_STATE_KEY, None)
        self.assertIn("已回復 2 首", interaction.followup.send.await_args.args[0])

    async def test_auto_restore_backs_off_when_someone_connects_during_preload(self):
        bot_member = SimpleNamespace(edit=AsyncMock())
        guild = SimpleNamespace(id=520, me=bot_member, voice_client=None)
        voice = FakeVoiceChannel(620, guild, members=[SimpleNamespace(bot=False)])
        guild.get_channel = MagicMock(return_value=voice)
        other_player = make_player(voice, current=make_track("someone-else"))
        other_player.guild = guild
        saved_track = make_track("saved")
        existing = {}

        async def get_tracks(*args, **kwargs):
            # 預載期間有人用 /play 連上語音並建立了自己的工作階段
            guild.voice_client = other_player
            session = music.ensure_session(guild.id)
            session.queue.add(make_track("their-queue"))
            existing["session"] = session
            return [saved_track]

        node = SimpleNamespace(build_track=AsyncMock(), get_tracks=AsyncMock(side_effect=get_tracks))
        saved = {
            "version": 2,
            "mode": "track",
            "voice_channel_id": 620,
            "text_channel_id": None,
            "current": {"encoded": "one", "uri": saved_track.uri, "position_ms": 0},
            "queue": [],
            "volume": 100,
            "paused": False,
            "loop_mode": music.LoopMode.OFF.value,
            "radio_station": None,
        }

        with (
            patch.object(music.discord, "VoiceChannel", FakeVoiceChannel),
            patch.object(music.discord, "StageChannel", FakeStageChannel),
            patch.object(music.lava_lyra.NodePool, "get_node", return_value=node),
            patch.object(music, "set_server_config", return_value=True) as save_config,
        ):
            restored = await self.cog._restore_saved_session(guild, saved)

        self.assertFalse(restored)
        voice.connect.assert_not_awaited()
        session = music.get_session(guild.id)
        self.assertIs(session, existing["session"])
        self.assertFalse(session.closing)
        self.assertEqual(len(session.queue), 1)
        other_player.stop.assert_not_awaited()
        other_player.destroy.assert_not_awaited()
        save_config.assert_not_called()

    async def test_stopping_a_restored_session_before_confirmation_consumes_the_snapshot(self):
        guild = SimpleNamespace(id=521, voice_client=None)
        player = make_player(SimpleNamespace(members=[]), current=make_track("restored"))
        player.guild = guild
        music.ensure_session(guild.id)
        self.cog._arm_restore_confirmation(guild, player, player.current, None, saved_state={"version": 2})

        with patch.object(music, "set_server_config", return_value=True) as save_config:
            await self.cog._teardown(guild.id, announce=False)

        save_config.assert_called_once_with(guild.id, music.MUSIC_SAVED_STATE_KEY, None)
        self.assertNotIn(guild.id, self.cog._pending_restores)

    async def test_shutdown_during_restore_confirmation_keeps_the_new_snapshot(self):
        guild = SimpleNamespace(id=522)
        voice = SimpleNamespace(id=622, members=[])
        player = make_player(voice, current=make_track("restoring"), position=10)
        player.guild = guild
        guild.voice_client = player
        self.bot.guilds = [guild]
        music.ensure_session(guild.id)
        self.cog._arm_restore_confirmation(guild, player, player.current, None, saved_state={"version": 2})

        with patch.object(music, "set_server_config", return_value=True) as save_config:
            await self.cog.music_quit_task()

        self.assertEqual(save_config.call_count, 1, "only the fresh shutdown snapshot is written")
        self.assertIsNotNone(save_config.call_args.args[2])

    async def test_track_exception_and_load_failed_do_not_advance_the_restoring_player(self):
        guild = SimpleNamespace(id=523)
        player = make_player(SimpleNamespace(members=[]), current=None)
        player.guild = guild
        guild.voice_client = player
        failed = make_track("restore-fail")
        session = music.ensure_session(guild.id)
        session.queue.add(make_track("next"))
        release_stop = asyncio.Event()

        async def slow_stop():
            await release_stop.wait()

        player.stop = AsyncMock(side_effect=slow_stop)
        self.cog._arm_restore_confirmation(guild, player, failed, None)

        # lava_lyra 會把 TrackException 和 TrackEnd(loadFailed) 分成兩個 task 依序處理
        exception_task = asyncio.create_task(self.cog.on_lyra_track_exception(player, failed, "HTTP 403"))
        for _ in range(50):
            if player.stop.called:
                break
            await asyncio.sleep(0)
        self.assertTrue(player.stop.called, "the exception handler is tearing the player down")

        await self.cog._on_lyra_track_end_impl(player, failed, "loadFailed")
        release_stop.set()
        await exception_task

        player.play.assert_not_awaited()
        self.assertNotIn(guild.id, music.sessions)

    async def test_manual_restore_into_existing_session_only_adds_tracks(self):
        guild = SimpleNamespace(id=524, me=SimpleNamespace(edit=AsyncMock()))
        player = make_player(None, current=None, volume=30)
        player.guild = guild
        owner = SimpleNamespace(
            id=1,
            bot=False,
            guild=guild,
            guild_permissions=SimpleNamespace(administrator=False, manage_guild=False, manage_channels=False, move_members=False),
        )
        voice = FakeVoiceChannel(624, guild, player=player, members=[owner])
        owner.voice = SimpleNamespace(channel=voice, self_deaf=False, deaf=False)
        player.channel = voice
        guild.voice_client = player
        guild.get_channel = MagicMock(return_value=voice)
        self.cog._schedule_panel = MagicMock()
        session = self.cog._create_session(guild, owner=owner)
        first, second = make_track("saved-one"), make_track("saved-two")
        player.get_tracks = AsyncMock(side_effect=[[first], [second]])
        interaction = SimpleNamespace(
            guild=guild,
            user=owner,
            channel=SimpleNamespace(id=724),
            response=SimpleNamespace(defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        saved = {
            "version": 2,
            "mode": "track",
            "voice_channel_id": 624,
            "current": {"uri": first.uri, "position_ms": 5000},
            "queue": [{"uri": second.uri}],
            "volume": 90,
            "paused": True,
            "loop_mode": music.LoopMode.QUEUE.value,
            "filter": "nightcore",
            "radio_station": None,
        }

        with (
            patch.object(music.discord, "VoiceChannel", FakeVoiceChannel),
            patch.object(music.discord, "StageChannel", FakeStageChannel),
            patch.object(self.cog, "_ensure_not_radio_mode", AsyncMock(return_value=True)),
            patch.object(music, "get_server_config", return_value=saved),
            patch.object(music, "set_server_config", return_value=True) as save_config,
        ):
            await music.Music.restore_queue.callback(self.cog, interaction)

        # 設定屬於目前的擁有者；還原只把歌加進來，交給一般的播放流程
        self.assertIs(music.get_session(guild.id), session)
        player.set_volume.assert_not_awaited()
        player.set_pause.assert_not_awaited()
        self.assertEqual(session.loop_mode, music.LoopMode.OFF)
        self.assertEqual(session.filter_preset, "off")
        voice.connect.assert_not_awaited()
        player.play.assert_awaited_once_with(first)
        self.assertEqual(list(session.queue), [second])
        self.assertNotIn(guild.id, self.cog._pending_restores)
        save_config.assert_called_once_with(guild.id, music.MUSIC_SAVED_STATE_KEY, None)

    async def test_manual_restore_plural_messages_receive_a_count(self):
        guild = SimpleNamespace(id=525, me=SimpleNamespace(edit=AsyncMock()), voice_client=None)
        member = SimpleNamespace(id=1, bot=False)
        voice = FakeVoiceChannel(625, guild, members=[member])
        member.voice = SimpleNamespace(channel=voice)
        node = SimpleNamespace(build_track=AsyncMock(side_effect=RuntimeError("gone")), get_tracks=AsyncMock(return_value=[]))
        interaction = SimpleNamespace(
            guild=guild,
            user=member,
            channel=SimpleNamespace(id=725),
            response=SimpleNamespace(defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        saved = {"version": 2, "mode": "track", "voice_channel_id": 625, "current": {"encoded": "x", "uri": "https://example.com/x"}, "queue": []}

        with (
            patch.object(music.discord, "VoiceChannel", FakeVoiceChannel),
            patch.object(music.discord, "StageChannel", FakeStageChannel),
            patch.object(self.cog, "_ensure_not_radio_mode", AsyncMock(return_value=True)),
            patch.object(music.lava_lyra.NodePool, "get_node", return_value=node),
            patch.object(music, "get_server_config", return_value=saved),
            patch.object(music.i18n, "STRICT", True),
        ):
            await music.Music.restore_queue.callback(self.cog, interaction)

        message = interaction.followup.send.await_args.args[0]
        self.assertNotIn("needs-count", message)
        self.assertIn("1", message)
        voice.connect.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
