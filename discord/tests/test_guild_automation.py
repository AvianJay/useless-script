import asyncio
import sys
import threading
import unittest
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import AutoPublish
import StickyRole
import dgpa


class AutoPublishTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cog = AutoPublish.AutoPublish(None)
        self.settings = {"enabled": True}
        self.enterContext(patch.object(AutoPublish, "log"))
        self.enterContext(patch.object(AutoPublish, "get_server_config",
                                      side_effect=lambda *args: deepcopy(self.settings)))
        self.enterContext(patch.object(AutoPublish, "set_server_config",
                                      side_effect=lambda g, k, v: self.settings.update(v) or True))

    @staticmethod
    def message(channel_id=1):
        channel = NS(id=channel_id, type=discord.ChannelType.news,
                     permissions_for=lambda _: NS(manage_messages=True, send_messages=True))
        return NS(channel=channel, id=10, guild=NS(id=1, me=object()),
                  reference=None, interaction_metadata=None, activity=None, poll=None, publish=AsyncMock())

    async def test_failed_publishes_do_not_consume_quota(self):
        msg = self.message()
        msg.publish.side_effect = RuntimeError("fixture")
        for _ in range(10):
            await self.cog.on_message(msg)
        msg.publish.side_effect = None
        await self.cog.on_message(msg)
        self.assertEqual(msg.publish.await_count, 11)
        self.assertEqual(self.settings["channels"]["1"]["hour_published"], 1)

    async def test_same_channel_serializes_last_slot_without_clobbering_other_channels(self):
        hour = datetime.now(timezone.utc).strftime("%Y-%m-%d %H")
        self.settings["channels"] = {"1": {"last_publish": hour, "hour_published": 9}}
        msg = self.message()
        started, release = asyncio.Event(), asyncio.Event()

        async def publish():
            started.set()
            await release.wait()

        msg.publish.side_effect = publish
        pending = asyncio.gather(self.cog.on_message(msg), self.cog.on_message(msg))
        await asyncio.wait_for(started.wait(), 1)
        await self.cog.on_message(self.message(2))
        release.set()
        await pending
        msg.publish.assert_awaited_once()
        self.assertEqual(self.settings["channels"]["1"]["hour_published"], 10)
        self.assertEqual(self.settings["channels"]["2"]["hour_published"], 1)


class StickyRoleTests(unittest.IsolatedAsyncioTestCase):
    async def test_rejoin_uses_current_allow_list_and_keeps_only_retryable_failures(self):
        cog = StickyRole.StickyRole(None)
        cog._send_log = AsyncMock()

        class Role:
            managed = False

            def __init__(self, rid):
                self.id = rid
                self.name = str(rid)

            def __ge__(self, other):
                return False

            def is_default(self):
                return False

        settings = {"stickyrole_enabled": True, "stickyrole_allowed_roles": [2, 3]}
        guild = NS(id=1, get_role=Role, me=NS(top_role=object()))
        error = discord.HTTPException(NS(status=503, reason="busy"), "fixture")
        member = NS(id=4, bot=False, guild=guild, add_roles=AsyncMock(side_effect=[None, error]))
        with (
            patch.object(StickyRole, "get_server_config", side_effect=lambda g, k, d: settings.get(k, d)),
            patch.object(StickyRole, "get_user_data", return_value=[1, 2, 3]),
            patch.object(StickyRole, "set_user_data") as save,
            patch.object(StickyRole.i18n, "resolve_locale", return_value="en"),
            patch.object(StickyRole, "log"),
        ):
            await cog.on_member_join(member)
            self.assertEqual([call.args[0].id for call in member.add_roles.await_args_list], [2, 3])
            save.assert_called_once_with(1, 4, "stickyrole_roles", [3])


class SuspensionNoticeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = NS(wait_until_ready=AsyncMock(), is_closed=lambda: False)
        self.cog = dgpa.nds(self.bot)
        self.subscriptions = {1: 11, 2: 22, 3: 33}
        self.enterContext(patch.object(dgpa, "get_all_server_config_key", return_value=self.subscriptions))
        self.enterContext(patch.object(dgpa, "get_server_config",
                                      side_effect=lambda g, k: self.subscriptions.get(g)))
        self.enterContext(patch.object(dgpa, "log"))

    async def test_retry_only_failed_channel_and_drop_stale_data(self):
        def snapshot(status):
            return {"data": [{"city": "A", "status": status}], "fetched_at": "2026-01-01T12:00:00"}

        attempts = []

        async def notify(guild, channel, fields, fetched_at):
            attempts.append((guild, fields[0][1]))
            if guild == 2 and attempts.count((2, "new")) == 1:
                raise RuntimeError("fixture")
            return True

        self.cog._notify_channel = notify
        responses = [snapshot(value) for value in ("initial", "new", "new", "new")]
        with patch.object(dgpa, "fetch_and_parse_nds", side_effect=responses):
            for _ in range(4):
                await self.cog._poll_once()
        self.assertCountEqual(attempts, [(1, "new"), (2, "new"), (3, "new"), (2, "new")])

    async def test_reconnect_is_singleton_and_initial_fetch_failure_retries_off_loop(self):
        main_thread = threading.get_ident()
        threads = []
        complete = asyncio.Event()

        def fetch():
            threads.append(threading.get_ident())
            if len(threads) == 1:
                raise RuntimeError("offline")
            return {"data": [], "fetched_at": "2026-01-01T12:00:00"}

        async def pause(_seconds):
            if len(threads) == 2:
                complete.set()
                await asyncio.Event().wait()

        with patch.object(dgpa, "fetch_and_parse_nds", side_effect=fetch), \
                patch.object(dgpa.asyncio, "sleep", side_effect=pause):
            await self.cog.on_ready()
            task = self.cog._nds_task
            try:
                await self.cog.on_ready()
                self.assertIs(self.cog._nds_task, task)
                await asyncio.wait_for(complete.wait(), 3)
            finally:
                await self.cog.cog_unload()
            self.assertTrue(task.done())
            self.assertEqual(len(threads), 2)
            self.assertNotIn(main_thread, threads)
