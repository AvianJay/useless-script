"""Regression tests for exact sticky-message exemptions in the scam trap."""
import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

DISCORD_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DISCORD_DIR))

import AutoModerate as automod
import StickyMessage as sticky


class StickyScamtrapTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = MagicMock()
        self.bot.user = SimpleNamespace(id=5, bot=True)
        self.guild = SimpleNamespace(id=1, me=self.bot.user)
        self.channel = SimpleNamespace(id=10, send=AsyncMock())
        self.sticky = object.__new__(sticky.StickyMessage)
        sticky.StickyMessage.__init__(self.sticky, self.bot)
        self.sticky.get_state = MagicMock(return_value={})
        self.sticky._wait_for_api_slot = AsyncMock()

        self.automod = object.__new__(automod.AutoModerate)
        self.automod.bot = self.bot
        self.bot.get_cog.return_value = self.sticky

        self.moderate = MagicMock()
        self.moderate.ignore_message_ids = set()
        self.moderate.check_member_hierarchy.return_value = (True, "")
        self.action = AsyncMock(return_value=["done"])
        settings = {"scamtrap": {"enabled": True, "channel_id": 10, "action": "delete"}}
        for patcher in (
            patch.object(automod, "Moderate", self.moderate, create=True),
            patch.object(automod, "get_server_config", return_value=settings),
            patch.object(automod, "do_action_str", self.action),
            patch.object(automod, "log"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def message(self, message_id, author=None, interaction=None, channel=None):
        return SimpleNamespace(
            id=message_id,
            guild=self.guild,
            channel=channel or self.channel,
            author=author or self.bot.user,
            interaction_metadata=interaction,
            content="same content",
            delete=AsyncMock(),
        )

    async def test_published_sticky_survives_but_prefix_reply_is_deleted(self):
        self.sticky.get_state.return_value = {"10": {"message_id": 99}}
        published = self.message(99)
        prefix_reply = self.message(100)
        await asyncio.gather(
            self.automod._on_message_impl(published),
            self.automod._on_message_impl(prefix_reply),
        )
        published.delete.assert_not_awaited()
        prefix_reply.delete.assert_awaited_once()
        self.action.assert_not_awaited()

    async def test_other_bot_and_existing_moderation_warning(self):
        foreign = self.message(99, author=SimpleNamespace(id=88, bot=True))
        self.sticky.get_state.return_value = {"10": {"message_id": 99}}
        warning = self.message(100)
        self.moderate.ignore_message_ids.add(warning.id)
        await asyncio.gather(
            self.automod._on_message_impl(foreign),
            self.automod._on_message_impl(warning),
        )
        foreign.delete.assert_awaited_once()
        warning.delete.assert_not_awaited()

    async def test_gateway_event_before_send_result_checks_exact_id(self):
        sending = asyncio.Event()
        release = asyncio.Event()
        checked = asyncio.Event()
        count = 0

        async def send(*args, **kwargs):
            sending.set()
            await release.wait()
            return SimpleNamespace(id=99)

        original = self.sticky.is_published_message

        async def observe(message):
            nonlocal count
            count += 1
            if count == 2:
                checked.set()
            return await original(message)

        self.channel.send.side_effect = send
        self.sticky.is_published_message = observe
        publish = asyncio.create_task(
            self.sticky._send_with_retry(self.channel, "same content", sticky.NO_MENTIONS)
        )
        await sending.wait()
        published = self.message(99)
        reply = self.message(100)
        checks = [
            asyncio.create_task(self.automod._on_message_impl(message))
            for message in (published, reply)
        ]
        try:
            await asyncio.wait_for(checked.wait(), timeout=2)
            self.assertTrue(all(not task.done() for task in checks))
        finally:
            release.set()
            await asyncio.gather(publish, *checks)
        published.delete.assert_not_awaited()
        reply.delete.assert_awaited_once()
        self.assertEqual(self.sticky._pending_sends, {})

    async def test_send_failure_releases_pending_check_without_exemption(self):
        sending = asyncio.Event()
        release = asyncio.Event()

        async def fail(*args, **kwargs):
            sending.set()
            await release.wait()
            raise RuntimeError("send failed")

        self.channel.send.side_effect = fail
        publish = asyncio.create_task(
            self.sticky._send_with_retry(self.channel, "same content", sticky.NO_MENTIONS)
        )
        await sending.wait()
        check = asyncio.create_task(self.sticky.is_published_message(self.message(99)))
        await asyncio.sleep(0)
        release.set()
        with self.assertRaisesRegex(RuntimeError, "send failed"):
            await publish
        self.assertFalse(await check)
        self.assertEqual(self.sticky._pending_sends, {})

    async def test_timeout_does_not_cancel_the_publisher_future(self):
        pending = asyncio.get_running_loop().create_future()
        self.sticky._pending_sends[self.channel.id] = pending
        with patch.object(sticky, "STICKY_SEND_CHECK_TIMEOUT_SECONDS", 0.01):
            self.assertFalse(await self.sticky.is_published_message(self.message(99)))
        self.assertFalse(pending.done())
        pending.set_result(99)

    async def test_slash_command_response_still_targets_invoking_user(self):
        user = SimpleNamespace(id=8, bot=False)
        interaction = SimpleNamespace(
            user=user,
            is_user_integration=lambda: False,
            is_guild_integration=lambda: True,
        )
        message = self.message(99, interaction=interaction)
        self.sticky.get_state.return_value = {"10": {"message_id": 99}}
        await self.automod._on_message_impl(message)
        self.action.assert_awaited_once_with("delete", guild=self.guild, user=user, message=message)

    async def test_without_sticky_cog_reply_is_still_deleted(self):
        self.bot.get_cog.return_value = None
        reply = self.message(100)
        await self.automod._on_message_impl(reply)
        reply.delete.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
