"""Regression tests: economy audit logs must never block the event loop."""
import asyncio
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

DISCORD_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DISCORD_DIR))

import Economy as economy


GUILD_ID = 1


def webhook_url(webhook_id: int) -> str:
    return f"https://discord.com/api/webhooks/{webhook_id}/{'t' * 68}"


OLD_ID = 100000000000000001
NEW_ID = 100000000000000002
OLD_URL = webhook_url(OLD_ID)
NEW_URL = webhook_url(NEW_ID)


class FakeResponse:
    def __init__(self, status: int, code: int = 0):
        self.status = status
        self.reason = "fake"
        self.headers = {"content-type": "application/json"}
        self._body = json.dumps({"code": code, "message": "fake"}) if status >= 400 else ""

    async def text(self, encoding=None):
        return self._body or "null"


class FakeSession:
    """Stands in for discord.py's aiohttp session; the real discord.Webhook runs on top of it."""

    def __init__(self):
        self.requests = []
        self.responses = {}
        self.gate = None

    def request(self, method, url, **kwargs):
        session = self

        class Context:
            async def __aenter__(self):
                webhook_id = int(url.split("/webhooks/")[1].split("/")[0])
                session.requests.append((method, webhook_id))
                if session.gate is not None:
                    await session.gate.wait()
                else:
                    await asyncio.sleep(0)
                return session.responses.get(webhook_id) or FakeResponse(204)

            async def __aexit__(self, *exc):
                return False

        return Context()


class EconomyAuditWebhookTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.session = FakeSession()
        self.bot = MagicMock()
        self.bot.is_closed.return_value = False
        self.bot.wait_until_ready = AsyncMock()
        self.bot.user.name = "Bot"
        self.bot.user.default_avatar.url = "https://cdn.discordapp.com/embed/avatars/0.png"
        self.bot.user.default_avatar.read = AsyncMock(return_value=b"")
        self.bot._connection = SimpleNamespace(allowed_mentions=None)
        self.bot.http = SimpleNamespace(_HTTPClient__session=self.session)

        self.channel = MagicMock(spec=discord.TextChannel)
        self.channel.guild = SimpleNamespace(id=GUILD_ID)
        self.channel.create_webhook = AsyncMock(side_effect=self.create_webhook)
        self.channel.webhooks = AsyncMock(return_value=[])
        self.bot.get_channel.return_value = self.channel

        self.stored = {economy.ECONOMY_WEBHOOK_CONFIG_KEY: OLD_URL}
        self.log = MagicMock()
        for patcher in (
            patch.object(economy, "bot", self.bot),
            patch.object(economy, "config", return_value=10),
            patch.object(economy, "get_server_config", side_effect=lambda gid, key, default=None: self.stored.get(key, default)),
            patch.object(economy, "set_server_config", side_effect=lambda gid, key, value: self.stored.__setitem__(key, value)),
            patch.object(economy, "log", self.log),
            patch.object(economy, "_economy_webhook_lock", asyncio.Lock(), create=True),
            patch.object(discord.SyncWebhook, "from_url", side_effect=AssertionError("blocking webhook used")),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def create_webhook(self, **kwargs):
        await asyncio.sleep(0)
        return discord.Webhook.from_url(NEW_URL, client=self.bot)

    def stored_url(self):
        return self.stored[economy.ECONOMY_WEBHOOK_CONFIG_KEY]

    async def send(self):
        await economy.send_economy_audit_log("Test", guild_id=economy.GLOBAL_GUILD_ID)

    async def test_queued_log_leaves_the_event_loop_free_while_discord_is_slow(self):
        self.session.gate = asyncio.Event()
        before = asyncio.all_tasks()
        economy.queue_economy_audit_log("Test", guild_id=economy.GLOBAL_GUILD_ID)
        (task,) = asyncio.all_tasks() - before
        for _ in range(20):
            await asyncio.sleep(0)
        self.assertEqual(self.session.requests, [("POST", OLD_ID)])
        self.assertFalse(task.done())
        self.session.gate.set()
        await asyncio.wait_for(task, 1)
        self.log.assert_not_called()

    async def test_stored_webhook_is_used_without_validating_it_first(self):
        await self.send()
        await self.send()
        self.assertEqual(self.session.requests, [("POST", OLD_ID)] * 2)
        self.channel.create_webhook.assert_not_awaited()

    async def test_first_log_creates_and_stores_a_webhook(self):
        for missing in (None, "not a webhook url"):
            with self.subTest(stored=missing):
                self.stored[economy.ECONOMY_WEBHOOK_CONFIG_KEY] = missing
                self.session.requests.clear()
                await self.send()
                self.assertEqual(self.session.requests, [("POST", NEW_ID)])
                self.assertEqual(self.stored_url(), NEW_URL)

    async def test_dead_webhook_is_replaced_and_the_log_is_resent(self):
        for status, code in ((404, 10015), (401, 50027)):
            with self.subTest(status=status):
                self.stored[economy.ECONOMY_WEBHOOK_CONFIG_KEY] = OLD_URL
                self.session.requests.clear()
                self.session.responses[OLD_ID] = FakeResponse(status, code)
                await self.send()
                self.assertEqual(self.session.requests, [("POST", OLD_ID), ("POST", NEW_ID)])
                self.assertEqual(self.stored_url(), NEW_URL)
        self.log.assert_not_called()

    async def test_concurrent_logs_replace_a_dead_webhook_only_once(self):
        self.session.responses[OLD_ID] = FakeResponse(404, 10015)
        await asyncio.gather(*(self.send() for _ in range(5)))
        self.channel.create_webhook.assert_awaited_once()
        self.assertEqual(self.session.requests.count(("POST", NEW_ID)), 5)
        self.log.assert_not_called()

    async def test_other_errors_are_logged_without_replacing_the_webhook(self):
        self.session.responses[OLD_ID] = FakeResponse(400, 50035)
        await self.send()
        self.channel.create_webhook.assert_not_awaited()
        self.assertEqual(self.stored_url(), OLD_URL)
        self.log.assert_called_once()

    async def test_full_channel_reuses_an_existing_webhook_with_a_token(self):
        self.stored.clear()
        self.channel.create_webhook.side_effect = discord.HTTPException(FakeResponse(400), {"code": 30007, "message": "full"})
        followed = SimpleNamespace(token=None, url=webhook_url(OLD_ID))
        self.channel.webhooks.return_value = [followed, discord.Webhook.from_url(NEW_URL, client=self.bot)]
        await self.send()
        self.assertEqual(self.session.requests, [("POST", NEW_ID)])
        self.assertEqual(self.stored_url(), NEW_URL)


if __name__ == "__main__":
    unittest.main()
