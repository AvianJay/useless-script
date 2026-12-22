import asyncio
import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch


def load_module():
    path = Path(__file__).resolve().parents[1] / "DynamicVoice.py"
    spec = importlib.util.spec_from_file_location("dynamic_voice_for_tests", path)
    module = importlib.util.module_from_spec(spec)
    env = MagicMock(bot=SimpleNamespace(add_cog=AsyncMock()))
    with patch.dict(sys.modules, {"globalenv": env, "logger": MagicMock(), spec.name: module}):
        spec.loader.exec_module(module)
    return module


voice = load_module()


def room(channel_id):
    return SimpleNamespace(
        id=channel_id, name=f"room {channel_id}", members=[],
        delete=AsyncMock(), set_permissions=AsyncMock(), connect=AsyncMock(),
    )


class DynamicVoiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.lobby = room(10)
        self.new = room(100)
        self.rooms = {10: self.lobby}
        self.settings = {"dynamic_voice_channel": 10, "created_dynamic_channels": []}
        self.guild = SimpleNamespace(
            id=123, me=SimpleNamespace(id=42), bitrate_limit=64000, default_role=object(),
            voice_client=None, get_channel=self.rooms.get, fetch_channel=AsyncMock(),
            create_voice_channel=AsyncMock(return_value=self.new), unavailable=False,
        )
        self.member = SimpleNamespace(
            id=1, name="user", roles=[], guild=self.guild,
            voice=SimpleNamespace(channel=self.lobby), move_to=AsyncMock(),
        )
        self.cog = voice.DynamicVoice(SimpleNamespace(guilds=[self.guild]))
        self.enterContext(patch.object(voice, "get_server_config", side_effect=lambda gid, key, default=None:
                                       self.settings.get(key, default)))
        self.enterContext(patch.object(voice, "set_server_config", side_effect=lambda gid, key, value:
                                       self.settings.__setitem__(key, value)))
        self.enterContext(patch.object(voice, "get_server_config_i18n", return_value="{user}"))
        self.enterContext(patch.object(voice.i18n, "resolve_locale", return_value="en"))
        self.sleep = self.enterContext(patch.object(voice, "asyncio", wraps=asyncio, Lock=asyncio.Lock,
                                                   sleep=AsyncMock())).sleep

    async def update(self, before=None, after=None):
        await self.cog.on_voice_state_update(
            self.member, SimpleNamespace(channel=before), SimpleNamespace(channel=after),
        )

    async def test_switch_during_creation_does_not_move_user_or_strand_room(self):
        async def create(**kwargs):
            self.member.voice.channel = room(999)
            return self.new

        self.guild.create_voice_channel.side_effect = create
        await self.update(after=self.lobby)
        self.member.move_to.assert_not_awaited()
        self.new.delete.assert_awaited_once()
        self.assertEqual(self.settings["created_dynamic_channels"], [])

    async def test_leave_during_sound_stops_playback_without_moving_member(self):
        self.settings["dynamic_voice_play_audio"] = True
        client = MagicMock(disconnect=AsyncMock())
        client.is_playing.side_effect = [False, True, True, False]
        self.lobby.connect.return_value = client

        async def leave(delay):
            if delay == 0.1:
                self.member.voice = None

        self.sleep.side_effect = leave
        with patch.object(self.cog, "_join_sound_path", return_value="fixture"), \
                patch.object(voice.discord, "FFmpegPCMAudio"):
            await self.update(after=self.lobby)
        self.member.move_to.assert_not_awaited()
        client.stop.assert_called_once()
        client.disconnect.assert_awaited_once()
        self.new.delete.assert_awaited_once()

    async def test_failed_delete_keeps_tracking_and_does_not_skip_next_room(self):
        first, second = room(1), room(2)
        self.rooms.update({1: first, 2: second})
        self.settings["created_dynamic_channels"] = [1, 2]
        first.delete.side_effect = [RuntimeError("temporary failure"), None]
        await self.update(before=first)
        self.assertEqual(self.settings["created_dynamic_channels"], [1])
        second.delete.assert_awaited_once()
        await self.cog.on_ready()
        self.assertEqual(first.delete.await_count, 2)
        self.assertEqual(self.settings["created_dynamic_channels"], [])

    async def test_failed_permission_setup_and_delete_leave_retryable_room(self):
        self.new.set_permissions.side_effect = RuntimeError("setup failed")
        self.new.delete.side_effect = RuntimeError("delete failed")
        await self.update(after=self.lobby)
        self.member.move_to.assert_not_awaited()
        self.new.delete.assert_awaited_once()
        self.assertEqual(self.settings["created_dynamic_channels"], [100])

    async def test_successful_move_does_not_delete_room_before_voice_cache_updates(self):
        await self.update(after=self.lobby)
        self.member.move_to.assert_awaited_once_with(self.new)
        self.new.delete.assert_not_awaited()
        self.assertEqual(self.settings["created_dynamic_channels"], [100])

    async def test_missing_cache_entry_is_not_assumed_deleted(self):
        self.settings["created_dynamic_channels"] = [1]
        self.guild.fetch_channel.side_effect = RuntimeError("fetch failed")
        await self.update(before=room(1))
        self.assertEqual(self.settings["created_dynamic_channels"], [1])
        self.guild.fetch_channel.side_effect = voice.discord.NotFound(
            SimpleNamespace(status=404, reason="Not Found"), "missing")
        await self.update(before=room(1))
        self.assertEqual(self.settings["created_dynamic_channels"], [])

    async def test_sweep_waits_for_setup_and_preserves_occupied_new_room(self):
        ready, resume = asyncio.Event(), asyncio.Event()
        self.rooms[100] = self.new

        async def move(channel):
            ready.set()
            await resume.wait()
            self.member.voice.channel = channel
            channel.members.append(self.member)

        self.member.move_to.side_effect = move
        create = asyncio.create_task(self.update(after=self.lobby))
        await asyncio.wait_for(ready.wait(), timeout=2)
        sweep = asyncio.create_task(self.update(before=room(20)))
        await asyncio.sleep(0)
        self.assertFalse(sweep.done())
        resume.set()
        await asyncio.gather(create, sweep)
        self.new.delete.assert_not_awaited()
        self.assertEqual(self.settings["created_dynamic_channels"], [100])
