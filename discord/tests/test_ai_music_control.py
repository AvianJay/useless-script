import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ai import AICommands
from tests.test_music_session import MusicSessionTestCase, make_track, music


class AIMusicControlTests(MusicSessionTestCase):
    """Exercise the AI dispatcher and real Music operations; only Discord/audio I/O is fake."""

    def setUp(self):
        super().setUp()
        self.ai = AICommands(self.bot)
        self.bot.get_cog.return_value = self.cog
        self.perms = SimpleNamespace(view_channel=True, send_messages=True)
        self.channel = SimpleNamespace(id=23, guild=self.guild, permissions_for=lambda _: self.perms)
        self.voice.permissions_for = lambda _: self.perms
        self.listener = self.join(2)
        self.context = {"user": self.listener, "guild": self.guild, "channel": self.channel}
        self.player.current = make_track("current", requester=self.owner)

    async def control(self, action, **kwargs):
        return await self.ai._execute_ai_tool("music_control", {"action": action, **kwargs}, self.context)

    async def test_registered_schema_and_read_only_status(self):
        tools = {t["function"]["name"]: t["function"] for t in self.ai._build_request_ai_tools(self.context)}
        schema = tools["music_control"]["parameters"]
        self.assertFalse(schema["additionalProperties"])
        self.assertIn("play", schema["properties"]["action"]["enum"])
        self.assertNotIn("user_id", schema["properties"])
        status = await self.ai._execute_ai_tool("get_music_status", {}, self.context)
        self.assertEqual(status["data"]["current_track"]["title"], "current")
        self.assertEqual(self.session.owner_id, self.owner.id)

    async def test_authority_is_live_requester_not_bot_or_another_member(self):
        self.context["user"] = SimpleNamespace(id=self.listener.id, guild_permissions=self.owner.guild_permissions)
        self.context["payer_user"] = self.owner
        self.assertEqual((await self.control("pause"))["code"], "not_dj")
        self.assertFalse((await self.control("pause", user_id=self.owner.id))["ok"])
        self.player.set_pause.assert_not_awaited()
        self.context["user"] = self.owner
        self.assertTrue((await self.control("pause"))["ok"])
        self.player.set_pause.assert_awaited_once_with(True)
        self.assertTrue((await self.control("resume"))["ok"])
        self.assertFalse(self.player.is_paused)

    async def test_listener_skip_votes_and_only_own_tracks_removable(self):
        result = await self.control("skip")
        self.assertTrue(result["ok"])
        self.assertEqual((result["data"]["code"], result["data"]["votes"]), ("vote", 1))
        self.assertIsNotNone(self.player.current)
        self.session.queue.extend([make_track("owner", requester=self.owner), make_track("mine", requester=self.listener)])
        self.assertEqual((await self.control("remove", position=1))["code"], "not_dj")
        self.assertTrue((await self.control("remove", position=2))["ok"])
        self.assertEqual([track.title for track in self.session.queue], ["owner"])

    async def test_locked_play_and_wrong_voice_do_not_start_search(self):
        self.cog._load_tracks = AsyncMock(return_value=([make_track("new")], None))
        self.session.locked = True
        self.assertEqual((await self.control("play", query="a song"))["code"], "locked")
        self.session.locked = False
        self.listener.voice.channel = SimpleNamespace(id=42)
        self.assertEqual((await self.control("play", query="a song"))["code"], "wrong_channel")
        self.cog._load_tracks.assert_not_awaited()
        self.listener.voice.channel = self.voice
        candidate = (await self.control("play", query="a song"))["data"]["candidates"][0]
        self.assertTrue(self.session.queue.is_empty)
        self.assertTrue((await self.control("play_candidate", candidate_id=candidate["candidate_id"]))["ok"])
        self.assertIs(self.session.queue[0].requester, self.listener)
        self.cog._load_tracks.assert_awaited_once_with("ytsearch:a song", preferred=None)

    async def test_context_fails_closed_for_missing_identity_or_access(self):
        for overrides in ({"guild": None}, {"music_guild_install": False}, {"channel": None}, {"channel": SimpleNamespace(guild=object())},
                          {"user": None}, {"user": SimpleNamespace(id=98989)}, {"user": self.join(10, bot=True)}):
            with self.subTest(keys=list(overrides)):
                ctx = {**self.context, **overrides}
                result = await self.ai._execute_ai_tool("music_control", {"action": "pause"}, ctx)
                self.assertFalse(result["ok"])
        self.context["user"] = self.owner
        self.channel.permissions_for = lambda actor: SimpleNamespace(view_channel=actor is not self.guild.me, send_messages=True)
        self.assertFalse((await self.control("pause"))["ok"])
        self.channel.permissions_for = Mock(side_effect=RuntimeError("permissions unavailable"))
        self.assertFalse((await self.control("pause"))["ok"])
        self.player.set_pause.assert_not_awaited()

    async def test_private_voice_data_is_not_returned_to_nonviewer(self):
        self.voice.permissions_for = lambda actor: SimpleNamespace(view_channel=actor is self.guild.me)
        for name, args in (("get_music_status", {}), ("music_control", {"action": "skip"})):
            result = await self.ai._execute_ai_tool(name, args, self.context)
            self.assertFalse(result["ok"])
            self.assertNotIn("current_track", str(result))
        self.assertFalse(self.session.skip_votes)

    async def test_first_request_requires_bot_voice_permissions_and_creates_requesters_session(self):
        self.guild.voice_client = None
        music.sessions.pop(self.guild.id)
        voice = Mock(spec=discord.VoiceChannel, id=self.voice.id, user_limit=0)
        voice.members = [self.listener]
        self.listener.voice.channel = voice
        permissions = SimpleNamespace(view_channel=True, connect=True, speak=False)
        voice.permissions_for.return_value = permissions
        track = make_track("song")
        self.cog._load_tracks = AsyncMock(return_value=([track], None))

        async def connect(_guild, channel, **kw):
            self.guild.voice_client = self.player
            self.player.channel = channel
            self.player.current = None
            return self.player, None

        self.cog._connect = AsyncMock(side_effect=connect)
        self.assertEqual((await self.control("play", query="song"))["code"], "cannot_join")
        self.cog._load_tracks.assert_not_awaited()
        self.cog._connect.assert_not_awaited()
        permissions.speak = True
        result = await self.control("play", query="song")
        self.assertIsNone(self.cog.get_session(self.guild.id))
        self.cog._connect.assert_not_awaited()
        candidate_id = result["data"]["candidates"][0]["candidate_id"]
        self.assertTrue((await self.control("play_candidate", candidate_id=candidate_id))["ok"])
        self.assertEqual(self.cog.get_session(self.guild.id).owner_id, self.listener.id)
        self.assertIs(track.requester, self.listener)

    async def test_ai_can_pick_nonfirst_result_without_another_lookup(self):
        results = [make_track(name) for name in ("Cover", "Original", "Live", "Remix", "Instrumental", "Extra")]
        self.cog._load_tracks = AsyncMock(return_value=(results, None))
        self.session.owner_id = None
        search = (await self.control("play", query="song original"))["data"]
        self.assertFalse(search["queued"])
        self.assertIsNone(self.session.owner_id)
        self.assertTrue(self.session.queue.is_empty)
        self.assertEqual([c["title"] for c in search["candidates"]], [t.title for t in results[:5]])
        pick = search["candidates"][1]
        self.assertEqual((pick["artist"], pick["duration_ms"]), (results[1].author, results[1].length))
        self.assertTrue((await self.control("play_candidate", candidate_id=pick["candidate_id"]))["ok"])
        self.assertFalse((await self.control("play_candidate", candidate_id=pick["candidate_id"]))["ok"])
        self.assertEqual(list(self.session.queue), [results[1]])
        self.cog._load_tracks.assert_awaited_once()

    async def test_stale_foreign_and_locked_picks_do_not_enqueue(self):
        self.cog._load_tracks = AsyncMock(return_value=([make_track("pick")], None))
        first = (await self.control("play", query="song"))["data"]["candidates"][0]["candidate_id"]
        other_request = {k: self.context[k] for k in ("guild", "user", "channel")}
        self.assertFalse((await self.ai._execute_ai_tool(
            "music_control", {"action": "play_candidate", "candidate_id": first}, other_request))["ok"])
        second = (await self.control("play", query="song again"))["data"]["candidates"][0]["candidate_id"]
        self.assertFalse((await self.control("play_candidate", candidate_id=first))["ok"])
        self.context["user"] = self.owner
        self.assertFalse((await self.control("play_candidate", candidate_id=second))["ok"])
        self.context["user"] = self.listener
        self.session.locked = True
        self.assertEqual((await self.control("play_candidate", candidate_id=second))["code"], "locked")
        self.assertTrue(self.session.queue.is_empty)

    async def test_empty_search_invalidates_previous_candidates(self):
        self.cog._load_tracks = AsyncMock(side_effect=[([make_track("first")], None), ([], None)])
        first = (await self.control("play", query="first"))["data"]["candidates"][0]["candidate_id"]
        self.assertEqual((await self.control("play", query="nothing"))["code"], "no_results")
        self.assertFalse((await self.control("play_candidate", candidate_id=first))["ok"])
        self.assertTrue(self.session.queue.is_empty)

    async def test_only_requester_supplied_direct_link_skips_selection(self):
        url = "https://youtu.be/userChosen"
        self.context["_music_request_urls"] = [url]
        track = make_track("from link")
        self.cog._load_tracks = AsyncMock(return_value=([track], None))
        self.assertFalse((await self.control("play", query="https://youtu.be/guessed"))["ok"])
        self.cog._load_tracks.assert_not_awaited()
        self.assertTrue((await self.control("play", query=url))["ok"])
        self.cog._load_tracks.assert_awaited_once_with(url, preferred=None)
        self.assertEqual(list(self.session.queue), [track])

    async def test_unanswered_music_question_cannot_fall_back_to_first_result(self):
        self.cog._load_tracks = AsyncMock(return_value=([make_track("live"), make_track("studio")], None))
        pending = (await self.control("play", query="song"))["data"]["candidates"]

        async def timeout(view):
            view.finish("timed_out")
            return SimpleNamespace(delete=AsyncMock())

        self.context["_ask_user_presenter"] = timeout
        reply = await self.ai._execute_ai_tool("ask_user", {"question": "Live or studio?"}, self.context)
        self.assertEqual(reply["data"]["status"], "timed_out")
        self.assertFalse((await self.control("play_candidate", candidate_id=pending[0]["candidate_id"]))["ok"])
        self.assertFalse((await self.control("play", query="song"))["ok"])
        self.cog._load_tracks.assert_awaited_once()
        self.assertTrue(self.session.queue.is_empty)

    async def test_tool_loop_can_clarify_then_enqueue_exact_answer(self):
        tracks = [make_track("Song (live)"), make_track("Song (studio)")]
        self.cog._load_tracks = AsyncMock(return_value=(tracks, None))

        async def answer(view):
            self.assertTrue(self.session.queue.is_empty)
            view.finish("answered", "Studio")
            return SimpleNamespace(delete=AsyncMock())

        self.context["_ask_user_presenter"] = answer
        rounds = 0
        studio_id = None

        async def model(messages, **kw):
            nonlocal rounds, studio_id
            rounds += 1
            name, args = "music_control", {}
            if rounds == 1:
                args = {"action": "play", "query": "Song"}
            elif rounds == 2:
                candidates = json.loads(messages[-1]["content"])["data"]["candidates"]
                studio_id = next(c["candidate_id"] for c in candidates if "studio" in c["title"])
                name, args = "ask_user", {"question": "Which version?", "choices": ["Live", "Studio"]}
            elif rounds == 3:
                self.assertEqual(json.loads(messages[-1]["content"])["data"]["answer"], "Studio")
                args = {"action": "play_candidate", "candidate_id": studio_id}
            else:
                self.assertEqual(json.loads(messages[-1]["content"])["data"]["added"], 1)
            calls = [{"id": str(rounds), "function": {"name": name, "arguments": json.dumps(args)}}] if rounds < 4 else []
            message = SimpleNamespace(content="Queued studio." if not calls else "", tool_calls=calls, images=None)
            return SimpleNamespace(model="test", choices=[SimpleNamespace(message=message)]), "native"

        self.ai._request_ai_completion = model
        text, *_ = await self.ai.generate_response([{"role": "user", "content": "Play Song"}], tool_context=self.context)
        self.assertEqual(text, "Queued studio.")
        self.assertEqual(list(self.session.queue), [tracks[1]])
        self.cog._load_tracks.assert_awaited_once()

    async def test_remote_stop_is_for_music_admin_only(self):
        self.leave(self.listener)
        self.assertEqual((await self.control("stop"))["code"], "not_in_voice")
        self.listener.guild_permissions.manage_channels = True
        self.assertEqual((await self.control("pause"))["code"], "not_in_voice")
        self.assertTrue((await self.control("stop"))["ok"])
        self.player.destroy.assert_awaited_once()

    async def test_recommend_rechecks_request_lock_after_fetch(self):
        async def fetch(**kw):
            self.session.locked = True
            return [make_track("similar")]
        self.player.get_recommendations.side_effect = fetch
        self.assertEqual((await self.control("recommend"))["code"], "locked")
        self.assertTrue(self.session.queue.is_empty)

    async def test_radio_rechecks_owner_after_wait(self):
        async def change_owner():
            self.session.owner_id = self.listener.id
        self.cog._activate_radio_mode = AsyncMock()
        reply = await self.cog.op_radio(self.guild, self.owner, self.channel, "listenmoe", ack=change_owner)
        self.assertFalse(reply.ok)
        self.assertEqual(reply.code, "not_dj")
        self.cog._activate_radio_mode.assert_not_awaited()

    async def test_unavailable_control_is_not_advertised(self):
        for context in ({**self.context, "music_guild_install": False}, {**self.context, "guild": None}):
            names = {tool["function"]["name"] for tool in self.ai._build_request_ai_tools(context)}
            self.assertNotIn("music_control", names)
        self.bot.get_cog.return_value = None
        self.assertNotIn("music_control", {t["function"]["name"] for t in self.ai._build_request_ai_tools(self.context)})

    async def test_unloaded_cog_and_invalid_calls_have_no_effect(self):
        self.context["user"] = self.owner
        for action, kwargs in (("unknown", {}), ("play", {}), ("lock", {"enabled": "false"}),
                               ("volume", {"level": 101}), ("volume", {"level": False}),
                               ("move", {"position": 1}), ("remove", {"position": 0}),
                               ("transfer", {"target_user_id": str(98765)}), ("loop", {"mode": "oops"})):
            with self.subTest(action=action, kwargs=kwargs):
                self.assertFalse((await self.control(action, **kwargs))["ok"])
        self.bot.get_cog.return_value = None
        self.assertFalse((await self.control("pause"))["ok"])
        self.player.set_volume.assert_not_awaited()
        self.player.set_pause.assert_not_awaited()
        self.assertFalse(self.session.locked)

    async def test_owner_controls_and_transfer_keep_types_and_identity(self):
        self.context["user"] = self.owner
        self.assertTrue((await self.control("loop", mode="track"))["ok"])
        self.assertIs(self.session.loop_mode, music.LoopMode.TRACK)
        self.assertTrue((await self.control("volume", level=0))["ok"])
        self.player.set_volume.assert_awaited_once_with(0)
        self.assertTrue((await self.control("lock", enabled=True))["ok"])
        self.assertTrue(self.session.locked)
        self.assertTrue((await self.control("transfer", target_user_id=str(self.listener.id)))["ok"])
        self.assertEqual(self.session.owner_id, self.listener.id)
        self.assertEqual((await self.control("clear"))["code"], "not_dj")


if __name__ == "__main__":
    import unittest
    unittest.main()
