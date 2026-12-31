import asyncio
import importlib.util
import json
import sys
import threading
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord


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

    spec = importlib.util.spec_from_file_location("music_session_test_module", DISCORD_DIR / "Music.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    with patch.dict(sys.modules, {"globalenv": fake_globalenv, "logger": fake_logger}):
        spec.loader.exec_module(module)
    return module


music = _load_music_module()

BOT_ID = 999


def make_member(member_id, *, channel=None, bot=False, admin=False, deaf=False):
    voice = SimpleNamespace(channel=channel, self_deaf=deaf, deaf=False) if channel is not None else None
    permissions = SimpleNamespace(administrator=admin, manage_guild=False, manage_channels=False, move_members=False)
    return SimpleNamespace(id=member_id, bot=bot, voice=voice, guild_permissions=permissions)


def make_track(name, *, length=180_000, requester=None, seekable=True, stream=False, uri=None):
    return SimpleNamespace(
        title=name,
        author=f"{name} artist",
        uri=uri or f"https://example.com/{name}",
        identifier=f"id-{name}",
        track_id=f"encoded-{name}",
        length=length,
        is_seekable=seekable,
        is_stream=stream,
        thumbnail=f"https://img.example.com/{name}.jpg",
        track_type=SimpleNamespace(value="youtube"),
        requester=requester,
    )


class FakePlayer:
    def __init__(self, channel, guild, *, current=None):
        self.channel = channel
        self.guild = guild
        self.current = current
        self.position = 0
        self.volume = 100
        self.is_paused = False
        self.rate = 1.0
        self.node = None
        self.filters = None
        self.fail_play = False
        self.play = AsyncMock(side_effect=self._play)
        self.stop = AsyncMock(side_effect=self._stop)
        self.destroy = AsyncMock()
        self.set_pause = AsyncMock(side_effect=self._set_pause)
        self.set_volume = AsyncMock(side_effect=self._set_volume)
        self.seek = AsyncMock()
        self.get_recommendations = AsyncMock(return_value=[])

    @property
    def is_playing(self):
        return self.current is not None

    async def _play(self, track, start=0):
        if self.fail_play:
            raise RuntimeError("load failed")
        self.current = track

    async def _stop(self):
        self.current = None

    async def _set_pause(self, value):
        self.is_paused = value

    async def _set_volume(self, value):
        self.volume = value


def walk_payload(components):
    """回傳 (元件數, TextDisplay 總字數)。"""
    count = 0
    text = 0
    stack = list(components)
    while stack:
        item = stack.pop()
        if not isinstance(item, dict):
            continue
        if "type" in item:
            count += 1
        if item.get("type") == 10:
            text += len(item.get("content") or "")
        # 收合區塊的 items 和「⋯」選單的 groups 本身不算元件，裡面的才算
        for key in ("components", "items", "groups"):
            stack.extend(item.get(key) or [])
        accessory = item.get("accessory")
        if accessory:
            stack.append(accessory)
    return count, text


class MusicSessionTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        music.sessions.clear()
        music.leave_timers.clear()
        self.voice = SimpleNamespace(id=200, members=[])
        self.guild = SimpleNamespace(id=100, voice_client=None, me=SimpleNamespace(id=BOT_ID))
        self.members = {}
        self.guild.get_member = lambda member_id: self.members.get(member_id)
        self.bot = MagicMock()
        self.bot.user = SimpleNamespace(id=BOT_ID)
        self.bot.get_guild = MagicMock(return_value=self.guild)
        self.cog = music.Music(self.bot)
        self.cog._schedule_panel = MagicMock()
        self.cog._refresh_panel_now = AsyncMock()
        self.player = FakePlayer(self.voice, self.guild)
        self.guild.voice_client = self.player
        self.owner = self.join(1)
        self.session = self.cog._create_session(self.guild, owner=self.owner)

    async def asyncTearDown(self):
        tasks = [task for task in list(self.cog._notification_tasks) if not task.done()]
        tasks += [task for task in music.leave_timers.values() if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        music.leave_timers.clear()

    def join(self, member_id, **kwargs):
        member = make_member(member_id, channel=self.voice, **kwargs)
        member.guild = self.guild
        self.voice.members.append(member)
        self.members[member_id] = member
        return member

    def leave(self, member):
        self.voice.members.remove(member)
        member.voice = None


class OwnershipTests(MusicSessionTestCase):
    async def test_only_dj_can_pause_but_lone_listener_and_admin_can(self):
        listener = self.join(2)
        reply = await self.cog.op_pause(self.guild, listener, True)
        self.assertFalse(reply.ok)
        self.assertEqual(reply.code, "not_dj")

        self.player.current = make_track("song", requester=self.owner)
        reply = await self.cog.op_pause(self.guild, self.owner, True)
        self.assertTrue(reply.ok)
        self.player.set_pause.assert_awaited_once_with(True)

        admin = self.join(3, admin=True)
        reply = await self.cog.op_pause(self.guild, admin, False)
        self.assertTrue(reply.ok)

        self.leave(self.owner)
        self.leave(admin)
        reply = await self.cog.op_pause(self.guild, listener, True)
        self.assertTrue(reply.ok, "a listener alone in the channel controls playback")

    async def test_first_member_to_act_claims_an_ownerless_session(self):
        self.session.owner_id = None
        listener = self.join(2)
        actor = self.cog._resolve_actor(self.guild, listener, self.session, self.player)
        self.assertTrue(actor.is_owner)
        self.assertEqual(self.session.owner_id, 2)
        self.assertEqual(self.session.active_notice()[0], "music.notice.owner_claimed_auto")

    async def test_claim_rejected_while_owner_present_then_allowed(self):
        listener = self.join(2)
        reply = await self.cog.op_claim(self.guild, listener)
        self.assertEqual(reply.code, "owner_present")

        self.leave(self.owner)
        reply = await self.cog.op_claim(self.guild, listener)
        self.assertTrue(reply.ok)
        self.assertEqual(self.session.owner_id, 2)

    async def test_transfer_requires_target_in_voice_channel(self):
        listener = self.join(2)
        outsider = make_member(5)
        self.members[5] = outsider

        reply = await self.cog.op_transfer(self.guild, self.owner, outsider)
        self.assertEqual(reply.code, "invalid")
        reply = await self.cog.op_transfer(self.guild, self.owner, make_member(6, channel=self.voice, bot=True))
        self.assertEqual(reply.code, "invalid")

        reply = await self.cog.op_transfer(self.guild, self.owner, listener)
        self.assertTrue(reply.ok)
        self.assertEqual(self.session.owner_id, 2)
        notice_key, params = self.session.active_notice()
        self.assertEqual(notice_key, "music.notice.owner_transferred")
        self.assertEqual(params["previous"], "<@1>")

        reply = await self.cog.op_transfer(self.guild, self.owner, self.owner)
        self.assertEqual(reply.code, "not_dj", "the old owner lost their rights")

    async def test_owner_grace_hands_session_to_top_requester(self):
        light = self.join(2)
        heavy = self.join(3)
        self.session.queue.extend([
            make_track("a", requester=heavy),
            make_track("b", requester=heavy),
            make_track("c", requester=light),
        ])
        self.leave(self.owner)

        with patch.object(music, "OWNER_GRACE_SECONDS", 0):
            await self.cog._owner_grace_timeout(self.guild.id, 1)

        self.assertEqual(self.session.owner_id, 3)
        notice_key, params = self.session.active_notice()
        self.assertEqual(notice_key, "music.notice.owner_transferred_auto")
        self.assertEqual(params, {"user": "<@3>", "previous": "<@1>"})

    async def test_owner_grace_without_listeners_clears_owner(self):
        self.leave(self.owner)
        with patch.object(music, "OWNER_GRACE_SECONDS", 0):
            await self.cog._owner_grace_timeout(self.guild.id, 1)
        self.assertIsNone(self.session.owner_id)
        self.assertEqual(self.session.active_notice()[0], "music.notice.owner_left_none")

    async def test_owner_rejoining_cancels_grace(self):
        before = SimpleNamespace(channel=self.voice)
        after = SimpleNamespace(channel=None)
        self.join(2)
        self.leave(self.owner)
        await self.cog._on_voice_state_update_impl(self.owner, before, after)
        grace = self.session.owner_task
        self.assertIsNotNone(grace)

        self.owner.voice = SimpleNamespace(channel=self.voice, self_deaf=False, deaf=False)
        self.voice.members.append(self.owner)
        await self.cog._on_voice_state_update_impl(self.owner, after, before)
        await asyncio.sleep(0)
        self.assertTrue(grace.cancelled() or grace.done())
        self.assertEqual(self.session.owner_id, 1)

    async def test_lock_blocks_non_dj_requests(self):
        listener = self.join(2)
        self.session.locked = True
        self.assertEqual(self.cog._precheck_add(self.guild, listener).code, "locked")
        self.assertIsNone(self.cog._precheck_add(self.guild, self.owner))

        outsider = make_member(7, channel=SimpleNamespace(id=999, members=[]))
        self.assertEqual(self.cog._precheck_add(self.guild, outsider).code, "wrong_channel")


class VoteSkipTests(MusicSessionTestCase):
    def setUp(self):
        super().setUp()
        self.listeners = [self.join(member_id) for member_id in (2, 3, 4)]
        self.current = make_track("current", requester=self.owner)
        self.upcoming = make_track("upcoming", requester=self.owner)
        self.player.current = self.current
        self.session.queue.add(self.upcoming)

    async def test_majority_vote_skips(self):
        # 4 個聽眾需要 3 票
        reply = await self.cog.op_skip(self.guild, self.listeners[0])
        self.assertEqual((reply.code, reply.data), ("vote", {"votes": 1, "required": 3}))
        reply = await self.cog.op_skip(self.guild, self.listeners[0])
        self.assertEqual(reply.data["votes"], 1, "voting twice does not count twice")
        reply = await self.cog.op_skip(self.guild, self.listeners[1])
        self.assertEqual(reply.data["votes"], 2)
        self.player.play.assert_not_awaited()

        reply = await self.cog.op_skip(self.guild, self.listeners[2])
        self.assertTrue(reply.ok)
        self.assertIsNone(reply.code)
        self.player.play.assert_awaited_once_with(self.upcoming)
        self.assertEqual(self.session.skip_votes, set())
        self.assertIs(self.session.history[-1], self.current)

    async def test_requester_skips_own_track_immediately(self):
        self.player.current = make_track("mine", requester=self.listeners[0])
        reply = await self.cog.op_skip(self.guild, self.listeners[0])
        self.assertTrue(reply.ok)
        self.player.play.assert_awaited_once_with(self.upcoming)

    async def test_deafened_member_cannot_vote(self):
        deafened = self.join(8, deaf=True)
        reply = await self.cog.op_skip(self.guild, deafened)
        self.assertEqual(reply.code, "cannot_vote")

    async def test_leaving_voters_lower_threshold(self):
        await self.cog.op_skip(self.guild, self.listeners[0])
        await self.cog.op_skip(self.guild, self.listeners[1])
        # 有人離開後只剩 3 人 → 需要 2 票，已達標
        self.leave(self.listeners[2])
        await self.cog._check_vote_threshold(self.guild, self.session, self.player)
        self.player.play.assert_awaited_once_with(self.upcoming)


class PlaybackFlowTests(MusicSessionTestCase):
    async def test_finished_track_advances_and_counts(self):
        first, second = make_track("first"), make_track("second")
        self.session.queue.add(second)
        await self.cog._on_lyra_track_end_impl(self.player, first, "finished")
        self.player.play.assert_awaited_once_with(second)
        self.assertEqual(self.session.tracks_played, 1)
        self.assertIs(self.session.history[-1], first)

    async def test_finished_track_with_queue_loop_requeues(self):
        first, second = make_track("first"), make_track("second")
        self.session.loop_mode = music.LoopMode.QUEUE
        self.session.queue.add(second)
        await self.cog._on_lyra_track_end_impl(self.player, first, "finished")
        self.assertEqual(list(self.session.queue), [first])

    async def test_finished_track_with_track_loop_replays(self):
        first = make_track("first")
        self.session.loop_mode = music.LoopMode.TRACK
        await self.cog._on_lyra_track_end_impl(self.player, first, "finished")
        self.player.play.assert_awaited_once_with(first)

    async def test_empty_queue_enters_idle_instead_of_leaving(self):
        await self.cog._on_lyra_track_end_impl(self.player, make_track("last"), "finished")
        self.player.destroy.assert_not_awaited()
        self.assertIsNotNone(self.session.idle_deadline)
        self.assertIsNotNone(self.session.idle_task)

    async def test_repeated_failures_halt_without_draining_queue(self):
        tracks = [make_track(name) for name in "bcde"]
        self.session.queue.extend(tracks)
        self.player.fail_play = True

        await self.cog._on_lyra_track_end_impl(self.player, make_track("a"), "loadFailed")

        self.assertTrue(self.session.halted)
        self.assertEqual(self.session.consecutive_failures, music.MAX_CONSECUTIVE_FAILURES)
        self.assertEqual(list(self.session.queue), tracks[2:], "remaining tracks are kept for a retry")
        self.assertEqual(self.session.active_notice()[0], "music.notice.halted")

        # 按跳過可以重新嘗試剩下的隊列
        self.player.fail_play = False
        reply = await self.cog.op_skip(self.guild, self.owner)
        self.assertTrue(reply.ok)
        self.assertFalse(self.session.halted)
        self.assertIs(self.player.current, tracks[2])

    async def test_stuck_track_moves_on(self):
        stuck, upcoming = make_track("stuck"), make_track("upcoming")
        self.player.current = stuck
        self.session.queue.add(upcoming)
        await self.cog._on_lyra_track_stuck_impl(self.player, stuck, 10_000)
        self.player.play.assert_awaited_once_with(upcoming)
        self.assertEqual(self.session.active_notice()[0], "music.notice.track_stuck")

    async def test_previous_replays_history_and_requeues_current(self):
        older, current, upcoming = make_track("older"), make_track("current"), make_track("upcoming")
        self.session.history.append(older)
        self.player.current = current
        self.session.queue.add(upcoming)

        reply = await self.cog.op_previous(self.guild, self.owner)

        self.assertTrue(reply.ok)
        self.player.play.assert_awaited_once_with(older)
        self.assertEqual(list(self.session.queue), [current, upcoming])

    async def test_jump_skips_ahead(self):
        current = make_track("current")
        b, c, d = make_track("b"), make_track("c"), make_track("d")
        self.player.current = current
        self.session.queue.extend([b, c, d])

        reply = await self.cog.op_jump(self.guild, self.owner, position=3)

        self.assertTrue(reply.ok)
        self.assertIs(self.player.current, d)
        self.assertEqual(list(self.session.queue), [])
        self.assertIs(self.session.history[-1], current)

    async def test_jump_with_queue_loop_keeps_skipped_tracks(self):
        current = make_track("current")
        b, c, d = make_track("b"), make_track("c"), make_track("d")
        self.player.current = current
        self.session.loop_mode = music.LoopMode.QUEUE
        self.session.queue.extend([b, c, d])

        await self.cog.op_jump(self.guild, self.owner, position=3)

        self.assertEqual(list(self.session.queue), [current, b, c])

    async def test_seek_supports_relative_and_absolute_times(self):
        self.assertEqual(music._parse_timestamp("1:30"), (90_000, 0))
        self.assertEqual(music._parse_timestamp("+15"), (15_000, 1))
        self.assertEqual(music._parse_timestamp("-10"), (10_000, -1))
        self.assertEqual(music._parse_timestamp("1：02：03"), (3_723_000, 0))
        self.assertIsNone(music._parse_timestamp("abc"))

        self.player.current = make_track("song", length=200_000)
        self.player.position = 50_000
        await self.cog.op_seek(self.guild, self.owner, "+15")
        self.player.seek.assert_awaited_with(65_000)
        await self.cog.op_seek(self.guild, self.owner, "-60")
        self.player.seek.assert_awaited_with(0)
        reply = await self.cog.op_seek(self.guild, self.owner, "3:30")
        self.assertEqual(reply.code, "invalid")

        self.player.current = make_track("live", stream=True, seekable=False)
        reply = await self.cog.op_seek(self.guild, self.owner, "10")
        self.assertEqual(reply.code, "not_seekable")

    async def test_volume_view_is_open_but_changes_need_dj(self):
        listener = self.join(2)
        reply = await self.cog.op_volume(self.guild, listener)
        self.assertTrue(reply.ok)
        reply = await self.cog.op_volume(self.guild, listener, 50)
        self.assertEqual(reply.code, "not_dj")
        reply = await self.cog.op_volume(self.guild, self.owner, delta=-30)
        self.assertTrue(reply.ok)
        self.assertEqual(self.player.volume, 70)
        reply = await self.cog.op_volume(self.guild, self.owner, delta=500)
        self.assertEqual(self.player.volume, 100)


class QueueManagementTests(MusicSessionTestCase):
    async def test_remove_respects_requester(self):
        listener = self.join(2)
        own = make_track("own", requester=listener)
        other = make_track("other", requester=self.owner)
        self.session.queue.extend([other, own])

        reply = await self.cog.op_remove(self.guild, listener, position=1)
        self.assertEqual(reply.code, "not_dj")
        reply = await self.cog.op_remove(self.guild, listener, position=2)
        self.assertTrue(reply.ok)
        self.assertEqual(list(self.session.queue), [other])

        reply = await self.cog.op_remove(self.guild, self.owner, position=5)
        self.assertEqual(reply.code, "invalid")
        reply = await self.cog.op_remove(self.guild, self.owner, track=own)
        self.assertEqual(reply.code, "not_found")

    async def test_move_clear_and_shuffle(self):
        tracks = [make_track(name) for name in "abc"]
        self.session.queue.extend(tracks)

        reply = await self.cog.op_move(self.guild, self.owner, position=3, target=1)
        self.assertTrue(reply.ok)
        self.assertEqual([track.title for track in self.session.queue], ["c", "a", "b"])

        reply = await self.cog.op_shuffle(self.guild, self.owner)
        self.assertTrue(reply.ok)
        self.assertEqual(sorted(track.title for track in self.session.queue), ["a", "b", "c"])

        reply = await self.cog.op_clear(self.guild, self.owner)
        self.assertTrue(reply.ok)
        self.assertTrue(self.session.queue.is_empty)
        reply = await self.cog.op_clear(self.guild, self.owner)
        self.assertEqual(reply.code, "queue_empty")

    async def test_enqueue_respects_queue_limit_and_starts_playback(self):
        tracks = [make_track(f"t{index}") for index in range(5)]
        with patch.object(music, "MAX_QUEUE_SIZE", 3):
            reply = await self.cog._enqueue_tracks(self.guild, self.owner, None, tracks)
        self.assertTrue(reply.ok)
        self.assertEqual(reply.data["added"], 3)
        self.assertIs(self.player.current, tracks[0])
        self.assertEqual(list(self.session.queue), tracks[1:3])
        self.assertTrue(all(track.requester is self.owner for track in tracks[:3]))

    async def test_radio_mode_blocks_queue_changes(self):
        self.session.radio_station = "listenmoe"
        self.assertEqual(self.cog._precheck_add(self.guild, self.owner).code, "radio")
        self.assertEqual((await self.cog.op_skip(self.guild, self.owner)).code, "radio")
        self.assertEqual((await self.cog.op_shuffle(self.guild, self.owner)).code, "radio")


class RenderingTests(MusicSessionTestCase):
    def assert_within_limits(self, view):
        count, text = walk_payload(view.to_components())
        self.assertLessEqual(count, 40, "Components V2 allows at most 40 components")
        self.assertLessEqual(text, 4000, "Components V2 allows at most 4000 characters of text")
        return count, text

    async def test_playing_panel_with_long_titles_stays_within_limits(self):
        long_uri = "https://example.com/" + "x" * 480
        self.player.current = make_track("Current " + "*_[]" * 40, uri=long_uri, requester=self.owner)
        self.session.queue.extend(make_track(f"Track {index} " + "~" * 120, uri=long_uri) for index in range(60))
        self.session.history.append(make_track("old"))
        self.session.skip_votes.add(1)
        self.session.autoplay = True
        self.session.locked = True
        self.session.filter_preset = "nightcore"
        self.session.set_notice("music.notice.track_failed", title="x" * 60, error="y" * 150)

        view = self.cog._build_panel_view(self.guild, self.session, self.player)
        self.assert_within_limits(view)

        snapshot = self.cog._build_panel_view(self.guild, self.session, self.player, controls=False)
        self.assertFalse(any(component.get("type") == 1 for component in snapshot.to_components()[0]["components"]))

    async def test_panel_menu_items_run_their_own_action(self):
        self.player.current = make_track("now", requester=self.owner)
        interaction = SimpleNamespace(
            guild=self.guild, user=self.owner, channel=None, response=SimpleNamespace(defer=AsyncMock()),
        )
        operations = {
            "music.btn.lyrics": "op_lyrics", "music.menu.autoplay_on": "op_autoplay",
            "music.menu.lock": "op_lock", "music.menu.claim": "op_claim",
        }
        dialogs = {
            "music.menu.filter": music.FilterPickerView, "music.menu.transfer": music.OwnerTransferView,
            "music.menu.info": discord.ui.LayoutView,
        }
        view = self.cog._build_panel_view(self.guild, self.session, self.player)
        menu = next(item for item in view.walk_children() if isinstance(item, discord.ui.OverflowMenu))
        items = {item.label: item for item in menu.walk_children()}
        self.assertEqual(set(items), {music.t(key) for key in (*operations, *dialogs)})

        with patch.object(self.cog, "_send_interaction", AsyncMock()) as send:
            for key, name in operations.items():
                with self.subTest(key), patch.object(self.cog, name, AsyncMock(return_value=music.Reply())) as run:
                    await items[music.t(key)].callback(interaction)
                    run.assert_awaited_once_with(self.guild, self.owner)
            for key, kind in dialogs.items():
                with self.subTest(key):
                    await items[music.t(key)].callback(interaction)
                    self.assertIsInstance(send.await_args.args[1].view, kind)

    async def test_panel_menu_follows_the_session_state(self):
        def labels():
            view = self.cog._build_panel_view(self.guild, self.session, self.player)
            menu = next(item for item in view.walk_children() if isinstance(item, discord.ui.OverflowMenu))
            return {item.label: item.disabled for item in menu.walk_children()}

        self.assertTrue(labels()[music.t("music.btn.lyrics")])  # 沒在播歌就沒有歌詞
        self.player.current = make_track("now")
        self.session.autoplay = self.session.locked = True
        self.assertLessEqual({music.t("music.menu.autoplay_off"), music.t("music.menu.unlock")}, set(labels()))
        self.assertFalse(labels()[music.t("music.btn.lyrics")])

    async def test_idle_halted_and_radio_panels_render(self):
        self.session.halted = True
        self.session.idle_deadline = 1_900_000_000
        self.assert_within_limits(self.cog._build_panel_view(self.guild, self.session, self.player))

        self.session.halted = False
        self.session.radio_station = "r-a-dio"
        self.player.current = make_track("stream", stream=True)
        self.cog._latest_radio_info["r-a-dio"] = {"title": "Song", "artist": "Artist", "listeners": 12, "url": "https://r-a-d.io/"}
        self.assert_within_limits(self.cog._build_panel_view(self.guild, self.session, self.player))

    async def test_queue_view_pages_and_limits(self):
        long_uri = "https://example.com/" + "y" * 480
        self.player.current = make_track("now", uri=long_uri)
        self.session.queue.extend(make_track(f"Song {index} " + "_" * 90, uri=long_uri) for index in range(25))

        view = music.MusicQueueView(self.cog, self.guild.id, user_id=1)
        self.assert_within_limits(view)
        view.page = 2
        view.render()
        _, text = self.assert_within_limits(view)
        self.assertIn("3/3", str(view.to_components()))

    async def test_final_and_added_cards_render(self):
        self.session.tracks_played = 12
        final = self.cog._build_final_view(self.session, "stopped", actor_id=1)
        self.assert_within_limits(final)
        added = self.cog._build_added_view(self.owner, [make_track("single")], position=3, eta_ms=60_000)
        self.assert_within_limits(added)
        playlist = SimpleNamespace(name="Mix", uri="https://example.com/list", thumbnail=None)
        added = self.cog._build_added_view(self.owner, [make_track(f"p{index}") for index in range(30)], playlist=playlist, dropped=2)
        self.assert_within_limits(added)

    async def test_escape_neutralises_markdown(self):
        escaped = music._escape("# **bold** [link](x) <@1> `code`")
        self.assertTrue(escaped.startswith("\\#"))
        for raw in ("**", "[", "]", "`", "<@"):
            self.assertNotIn(raw, escaped.replace("\\" + raw[0], ""))


class AutocompleteAndApiTests(MusicSessionTestCase):
    async def test_search_autocomplete_caches_and_filters(self):
        short = make_track("short")
        too_long = make_track("long", uri="https://example.com/" + "z" * 120)
        self.cog._load_tracks = AsyncMock(return_value=([too_long, short], None))
        interaction = SimpleNamespace(guild=self.guild)

        self.assertEqual(await self.cog.search_autocomplete(interaction, "a"), [])
        self.assertEqual(await self.cog.search_autocomplete(interaction, "https://youtu.be/x"), [])

        choices = await self.cog.search_autocomplete(interaction, "hello")
        self.assertEqual([choice.value for choice in choices], [short.uri])
        await self.cog.search_autocomplete(interaction, "HELLO")
        self.cog._load_tracks.assert_awaited_once()

    async def test_search_autocomplete_times_out_quietly(self):
        async def slow(*args, **kwargs):
            await asyncio.sleep(10)

        self.cog._load_tracks = slow
        with patch.object(music, "AUTOCOMPLETE_TIMEOUT", 0.01):
            self.assertEqual(await self.cog.search_autocomplete(SimpleNamespace(guild=self.guild), "slow song"), [])

    async def test_queue_position_autocomplete(self):
        self.session.queue.extend([make_track("alpha"), make_track("beta"), make_track("gamma")])
        interaction = SimpleNamespace(guild=self.guild)
        choices = await self.cog.queue_position_autocomplete(interaction, "")
        self.assertEqual([choice.value for choice in choices], [1, 2, 3])
        choices = await self.cog.queue_position_autocomplete(interaction, "bet")
        self.assertEqual([(choice.name, choice.value) for choice in choices], [("2. beta", 2)])

    async def test_api_actions(self):
        listener = self.join(2)
        self.player.current = make_track("song", requester=self.owner)
        self.session.queue.add(make_track("next"))

        reply = await self.cog.api_action(self.guild, listener, "next")
        self.assertEqual(reply.code, "vote")
        reply = await self.cog.api_action(self.guild, self.owner, "pause")
        self.assertTrue(reply.ok)
        reply = await self.cog.api_action(self.guild, self.owner, "seek", "abc")
        self.assertEqual(reply.code, "invalid")
        reply = await self.cog.api_action(self.guild, self.owner, "dance")
        self.assertEqual(reply.code, "invalid_action")

    async def test_snapshot_keeps_session_settings(self):
        self.session.autoplay = True
        self.session.locked = True
        self.session.filter_preset = "bassboost"
        self.player.current = make_track("song", requester=self.owner)
        snapshot = self.cog._build_music_snapshot(self.guild, self.player)
        self.assertEqual(
            (snapshot["owner_id"], snapshot["autoplay"], snapshot["locked"], snapshot["filter"]),
            (1, True, True, "bassboost"),
        )
        self.assertEqual(snapshot["current"]["requester_id"], 1)

        restored = music.MusicSession(guild_id=5)
        music.Music._apply_saved_settings(restored, snapshot, SimpleNamespace(members=[make_member(1)]))
        self.assertEqual(restored.owner_id, 1)
        music.Music._apply_saved_settings(restored, snapshot, SimpleNamespace(members=[]))
        self.assertIsNone(restored.owner_id, "an absent owner is not restored")
        self.assertEqual(restored.filter_preset, "bassboost")

    def test_lyrics_terms_strip_noise(self):
        track = SimpleNamespace(title="Artist - Song (Official Music Video)", author="Artist - Topic")
        self.assertEqual(music.Music._lyrics_terms(track), ("Song", "Artist"))


class LyraLikePlayer(FakePlayer):
    """跟 lava_lyra 一樣：送出播放請求前就先把 current 設成新歌。"""

    @property
    def current(self):
        return self._current

    @current.setter
    def current(self, value):
        self._current = value

    async def _play(self, track, start=0):
        self._current = track
        if self.fail_play:
            raise RuntimeError("REST 500")


class ReviewRegressionTests(MusicSessionTestCase):
    async def test_stop_aborts_if_playback_was_replaced_during_ack(self):
        replacement = FakePlayer(self.voice, self.guild, current=make_track("new"))

        async def replace():
            self.guild.voice_client = replacement
            music.sessions[self.guild.id] = music.MusicSession(self.guild.id)

        reply = await self.cog.op_stop(self.guild, self.owner, ack=replace)
        self.assertFalse(reply.ok)
        self.assertFalse(music.get_session(self.guild.id).closing)
        self.player.stop.assert_not_awaited()
        replacement.stop.assert_not_awaited()
        replacement.destroy.assert_not_awaited()

    async def test_stop_rechecks_owner_inside_lock(self):
        listener = self.join(2)
        async with self.cog._lock_for(self.guild.id):
            task = asyncio.create_task(self.cog.op_stop(self.guild, self.owner))
            await asyncio.sleep(0)
            self.assertFalse(task.done())
            self.session.owner_id = listener.id
        self.assertEqual((await task).code, "not_dj")
        self.player.stop.assert_not_awaited()
        self.assertTrue((await self.cog.op_stop(self.guild, listener)).ok)
        self.player.destroy.assert_awaited_once()

    async def test_late_events_cannot_affect_a_replacement_player(self):
        old = FakePlayer(self.voice, self.guild, current=make_track("old"))
        self.player.current = make_track("current")
        self.session.skip_votes.add(5)
        next_track = make_track("next")
        self.session.queue.add(next_track)
        await self.cog._on_lyra_track_start_impl(old, old.current)
        await self.cog.on_lyra_track_exception(old, old.current, "stale")
        await self.cog._on_lyra_track_stuck_impl(old, old.current, 10000)
        old.current = None
        await self.cog._on_lyra_track_end_impl(old, None, "finished")
        self.assertEqual(self.session.skip_votes, {5})
        self.assertIsNone(self.session.last_error)
        self.assertEqual(list(self.session.queue), [next_track])
        old.play.assert_not_awaited()
        self.cog._schedule_panel.assert_not_called()

    async def test_stuck_event_rechecks_session_after_waiting_for_lock(self):
        self.player.current = make_track("track")
        self.session.queue.add(make_track("next"))
        async with self.cog._lock_for(self.guild.id):
            task = asyncio.create_task(self.cog._on_lyra_track_stuck_impl(self.player, self.player.current, 10000))
            await asyncio.sleep(0)
            music.sessions[self.guild.id] = music.MusicSession(self.guild.id)
        await task
        self.assertEqual(len(self.session.queue), 1)
        self.player.play.assert_not_awaited()

    async def test_failed_radio_reconnects_restore_normal_playback_and_clear_presence(self):
        self.session.radio_station = "listenmoe"
        self.player.get_tracks = AsyncMock(return_value=[])
        self.cog._radio_last_announced[self.guild.id] = "old"
        self.assertFalse(self.cog._presence_snapshot(self.guild.id).active)
        with patch.object(music, "RADIO_RETRY_DELAYS", (0, 0, 0)):
            await self.cog._on_lyra_track_end_impl(self.player, None, "loadFailed")
        self.assertEqual(self.player.get_tracks.await_count, 3)
        self.assertIsNone(self.session.radio_station)
        self.assertNotIn(self.guild.id, self.cog._radio_last_announced)
        self.assertIsNotNone(self.session.idle_deadline)
        self.assertEqual(self.session.active_notice()[0], "music.notice.radio_interrupted")
        self.assertIsNone(self.cog._precheck_add(self.guild, self.owner))
        self.assertFalse(self.cog._presence_snapshot(self.guild.id).active)

    async def test_radio_retries_are_single_flight_and_resume_on_success(self):
        self.session.radio_station = "listenmoe"
        stream = make_track("live", stream=True)
        self.player.get_tracks = AsyncMock(side_effect=[[], [stream]])
        with patch.object(music, "RADIO_RETRY_DELAYS", (0, 0, 0)), \
                patch.object(self.cog, "_ensure_radio_listener") as listen:
            await asyncio.gather(*(self.cog._on_lyra_track_end_impl(self.player, None, "finished") for _ in range(2)))
        self.assertEqual(self.player.get_tracks.await_count, 2)
        self.player.play.assert_awaited_once_with(stream)
        self.assertIs(self.player.current, stream)
        self.assertEqual(self.session.radio_station, "listenmoe")
        self.assertTrue(self.cog._presence_snapshot(self.guild.id).active)
        listen.assert_called_once_with("listenmoe")

    async def test_late_radio_recovery_cannot_play_after_replacement(self):
        self.session.radio_station = "listenmoe"
        self.player.get_tracks = AsyncMock()
        with patch.object(music, "RADIO_RETRY_DELAYS", (0,)):
            async with self.cog._lock_for(self.guild.id):
                task = asyncio.create_task(self.cog._on_lyra_track_end_impl(self.player, None, "finished"))
                await asyncio.sleep(0)
                self.assertTrue(self.session.radio_recovering)
                self.guild.voice_client = FakePlayer(self.voice, self.guild, current=make_track("new"))
            await task
        self.player.get_tracks.assert_not_awaited()
        self.assertFalse(self.session.radio_recovering)

    async def test_failed_jump_preserves_current_queue_votes_and_history(self):
        current, old = make_track("playing"), make_track("old")
        player = LyraLikePlayer(self.voice, self.guild, current=current)
        self.guild.voice_client = player
        player.fail_play = True
        tracks = [make_track(name) for name in ("skip", "broken", "later")]
        self.session.queue.extend(tracks)
        self.session.history.append(old)
        self.session.skip_votes.add(7)
        self.session.consecutive_failures = 1
        for mode in (music.LoopMode.OFF, music.LoopMode.QUEUE):
            with self.subTest(mode=mode):
                self.session.loop_mode = mode
                reply = await self.cog.op_jump(self.guild, self.owner, position=2)
                self.assertFalse(reply.ok)
                self.assertEqual(reply.content, music.t("music.err.jump_failed"))
                self.assertIs(player.current, current)
                self.assertEqual(list(self.session.queue), tracks)
                self.assertEqual(list(self.session.history), [old])
                self.assertEqual(self.session.skip_votes, {7})
                self.assertEqual(self.session.consecutive_failures, 1)
                player.play.assert_awaited_once_with(tracks[1])
                player.play.reset_mock()

    async def test_jump_preserves_concurrent_queue_edits(self):
        current, b, c, d = (make_track(name) for name in "abcd")
        self.player.current = current
        self.session.queue.extend([b, c, d])

        async def play(track):
            await self.cog.op_move(self.guild, self.owner, position=3, target=1)
            self.player.current = track

        self.player.play.side_effect = play
        reply = await self.cog.op_jump(self.guild, self.owner, track=c)
        self.assertTrue(reply.ok)
        self.assertIs(self.player.current, c)
        self.assertEqual(list(self.session.queue), [d, b])
        self.assertEqual(list(self.session.history), [current])

    async def test_previous_with_queue_loop_does_not_duplicate_tracks(self):
        a, c = make_track("a"), make_track("c")
        self.session.loop_mode = music.LoopMode.QUEUE
        self.session.queue.add(c)
        # a 播完：進歷史、也被放回隊列尾，接著播 c
        await self.cog._on_lyra_track_end_impl(self.player, a, "finished")
        self.assertIs(self.player.current, c)
        self.assertEqual(list(self.session.queue), [a])

        reply = await self.cog.op_previous(self.guild, self.owner)
        self.assertTrue(reply.ok)
        self.assertIs(self.player.current, a)
        self.assertEqual(list(self.session.queue), [c])

        self.player.current = None
        await self.cog._on_lyra_track_end_impl(self.player, a, "finished")
        self.assertIs(self.player.current, c)
        self.assertEqual(list(self.session.queue), [a], "a is queued exactly once")

    async def test_previous_failure_restores_the_looped_copy(self):
        a, c = make_track("a"), make_track("c")
        self.session.loop_mode = music.LoopMode.QUEUE
        self.session.history.append(a)
        self.session.queue.extend([make_track("b"), a])
        self.player.current = c
        self.player.fail_play = True

        reply = await self.cog.op_previous(self.guild, self.owner)

        self.assertFalse(reply.ok)
        self.assertEqual([track.title for track in self.session.queue], ["b", "a"])
        self.assertIs(self.session.history[-1], a)

    async def test_failed_radio_switch_keeps_queue_and_loop_mode(self):
        tracks = [make_track(name) for name in "abc"]
        playing = make_track("playing")
        self.session.queue.extend(tracks)
        self.session.loop_mode = music.LoopMode.QUEUE
        self.player.current = playing
        self.player.get_tracks = AsyncMock(return_value=[])

        reply = await self.cog.op_radio(self.guild, self.owner, None, "listenmoe")

        self.assertFalse(reply.ok)
        self.assertEqual(list(self.session.queue), tracks)
        self.assertEqual(self.session.loop_mode, music.LoopMode.QUEUE)
        self.assertIsNone(self.session.radio_station)
        self.assertNotIn(playing, self.session.history, "the track was not left, so it is not history")
        self.player.destroy.assert_not_awaited()

    async def test_queue_edits_do_not_wait_for_the_guild_lock(self):
        self.session.queue.extend(make_track(name, requester=self.owner) for name in "abcd")
        operations = (
            lambda: self.cog.op_shuffle(self.guild, self.owner),
            lambda: self.cog.op_move(self.guild, self.owner, position=1, target=2),
            lambda: self.cog.op_remove(self.guild, self.owner, position=1),
            lambda: self.cog.op_clear(self.guild, self.owner),
        )
        # 例如自動播放正在等推薦結果、佔著鎖
        async with self.cog._lock_for(self.guild.id):
            for operation in operations:
                reply = await asyncio.wait_for(operation(), timeout=1)
                self.assertTrue(reply.ok, reply.content)
        self.assertTrue(self.session.queue.is_empty)

    async def test_failed_play_rolls_back_the_players_current_track(self):
        playing, broken = make_track("playing"), make_track("broken")
        player = LyraLikePlayer(self.voice, self.guild, current=playing)
        self.guild.voice_client = player
        player.fail_play = True

        started = await self.cog._play_track(self.guild, player, self.session, broken)

        self.assertFalse(started)
        self.assertIs(player.current, playing, "Lavalink is still playing the old track")
        self.assertEqual(self.session.active_notice()[0], "music.notice.track_failed")

    async def test_unavailable_node_counts_as_a_failed_start(self):
        track = make_track("song")
        self.player.node = SimpleNamespace(_available=False, _session_id=None)

        started = await self.cog._play_track(self.guild, self.player, self.session, track)

        self.assertFalse(started)
        self.player.play.assert_not_awaited()
        self.assertIsNone(self.player.current)
        self.assertEqual(self.session.consecutive_failures, 1)

    async def test_nodes_are_measured_once_off_the_event_loop(self):
        main_thread = threading.get_ident()
        calls = []

        class Node:
            is_connected = True
            players = {}
            player_count = 0
            health_monitor = SimpleNamespace(get_health_score=lambda latency, count: 87.0)

            @property
            def latency(self):
                calls.append(threading.get_ident())
                return 12.34

        nodes = {"main": Node(), "backup": SimpleNamespace(is_connected=False, players={})}
        with patch.object(music.lava_lyra.NodePool, "_nodes", nodes):
            reply = await self.cog.op_nodes(self.guild)

        self.assertEqual(len(calls), 1, "one blocking ping per connected node")
        self.assertNotEqual(calls[0], main_thread)
        rendered = json.dumps(reply.view.to_components(), ensure_ascii=False)
        self.assertIn("12.3 ms", rendered)
        self.assertIn("87%", rendered)

    async def test_cancelling_the_panel_worker_mid_send_keeps_the_message(self):
        sent = asyncio.Event()
        release = asyncio.Event()
        partial_message = SimpleNamespace(edit=AsyncMock(), delete=AsyncMock())

        async def send(**kwargs):
            sent.set()
            await release.wait()
            return SimpleNamespace(id=4242)

        channel = SimpleNamespace(
            id=300,
            send=AsyncMock(side_effect=send),
            last_message_id=None,
            get_partial_message=MagicMock(return_value=partial_message),
        )
        self.session.text_channel = channel
        self.session.panel_dirty = True

        worker = asyncio.create_task(self.cog._panel_worker(self.guild.id, 0))
        self.session.panel_task = worker
        await asyncio.wait_for(sent.wait(), timeout=1)

        # 按鈕觸發立即刷新：會取消正在送出面板的 worker
        refresh = asyncio.create_task(music.Music._refresh_panel_now(self.cog, self.guild.id))
        await asyncio.sleep(0)
        release.set()
        await asyncio.wait_for(refresh, timeout=1)
        await asyncio.gather(worker, return_exceptions=True)

        self.assertEqual(channel.send.await_count, 1, "no second, orphaned panel is posted")
        self.assertEqual(self.session.panel_message_id, 4242)
        partial_message.edit.assert_awaited()


if __name__ == "__main__":
    unittest.main()
