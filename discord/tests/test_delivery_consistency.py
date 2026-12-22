import asyncio
import sqlite3
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

import discord

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import globalenv
import JoinNotify
import Language
from database import Database
from frogbot import github

with patch.object(globalenv, "modules", [*globalenv.modules, "Website", "Moderate"]):
    import Contribute
    import ReportSystem as reports


class RewardTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Database(str(Path(root) / "rewards.db"))
        self.enterContext(patch.object(Contribute, "db", self.db))

    def grant(self):
        return Contribute.grant_approval_global_reward_once(1, 7, "feedgrass")

    def test_balance_receipt_and_history_commit_together(self):
        for key in ("economy_balance", "contribution_approval_rewards", "economy_history"):
            with self.subTest(key=key):
                with closing(self.db.get_connection()) as conn:
                    conn.executescript(f"""
                        DROP TRIGGER IF EXISTS fail;
                        CREATE TRIGGER fail BEFORE INSERT ON user_data WHEN NEW.data_key='{key}'
                        BEGIN SELECT RAISE(ABORT,'fixture'); END;
                    """)
                with self.assertRaises(sqlite3.IntegrityError):
                    self.grant()
                self.assertEqual(self.db.get_all_user_data(0), {})
        with closing(self.db.get_connection()) as conn:
            conn.execute("DROP TRIGGER fail")
        self.assertTrue(self.grant()[0])
        self.assertFalse(self.grant()[0])

    def test_concurrent_approval_pays_once(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(self.grant) for _ in range(2)]
        self.assertCountEqual([r.result()[0] for r in results], [True, False])
        user = self.db.get_all_user_data(0)[1]
        self.assertEqual(user["economy_balance"], Contribute.APPROVAL_REWARD_GLOBAL)
        self.assertEqual(list(user["contribution_approval_rewards"]), ["7"])
        self.assertEqual(len(user["economy_history"]), 1)


class ReportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.channel = NS(send=AsyncMock(return_value=NS(edit=AsyncMock())))
        self.message = NS(id=7, author=NS(mention="subject"), content="test", attachments=[],
                          jump_url="fixture")
        self.interaction = NS(
            guild=NS(id=2), user=NS(id=3, roles=[], mention="reporter", guild_permissions=NS(administrator=False)),
            response=NS(defer=AsyncMock()), edit_original_response=AsyncMock(), channel=MagicMock(),
        )
        for name, value in (("last_report_times", {}), ("reported_messages", []),
                            ("_pending_reporters", set()), ("_pending_reports", set())):
            self.enterContext(patch.object(reports, name, value))
        self.enterContext(patch.object(reports, "get_server_config",
                                      side_effect=lambda g, k, d=None: 4 if k == "REPORT_CHANNEL_ID" else d))
        self.enterContext(patch.object(reports, "get_server_config_i18n", return_value="delivered"))
        self.enterContext(patch.object(reports.bot, "get_channel", side_effect=lambda _: self.channel))
        self.enterContext(patch.object(reports.i18n, "resolve_locale", return_value="en"))
        self.enterContext(patch.object(reports, "t", side_effect=lambda k, **kw: kw.get("time", k)))
        self.enterContext(patch.object(reports, "doModerationActions"))
        self.enterContext(patch.object(reports, "check_message_with_ai", return_value={}))
        self.enterContext(patch.object(reports, "log"))

    async def test_missing_destination_and_failed_send_allow_retry(self):
        channel, self.channel = self.channel, None
        await reports._submit_report(self.interaction, self.message, "test")
        self.interaction.edit_original_response.assert_awaited_with(content="reportsystem.msg.channel_not_configured")
        self.channel = channel
        self.channel.send.side_effect = RuntimeError("fixture")
        await reports._submit_report(self.interaction, self.message, "test")
        self.interaction.edit_original_response.assert_awaited_with(content="reportsystem.msg.delivery_failed")
        self.assertFalse(reports.reported_messages or reports.last_report_times)
        self.channel.send.side_effect = None
        await reports._submit_report(self.interaction, self.message, "test")
        self.interaction.edit_original_response.assert_awaited_with(content="delivered")
        self.assertEqual(reports.reported_messages, [7])
        self.assertIs(reports.last_report_times[2, 3].tzinfo, timezone.utc)

    async def test_pending_and_completed_reports_block_duplicate_submits(self):
        started, finish = asyncio.Event(), asyncio.Event()

        async def deliver(*args, **kwargs):
            started.set()
            await finish.wait()
            return NS(edit=AsyncMock())

        self.channel.send.side_effect = deliver
        task = asyncio.create_task(reports._submit_report(self.interaction, self.message, "test"))
        await asyncio.wait_for(started.wait(), 2)
        try:
            self.assertIsNotNone(reports._report_blocker(self.interaction, 8))
            self.assertFalse(reports.last_report_times)
            other = NS(guild=NS(id=2), user=NS(id=99, roles=[]))
            self.assertIsNotNone(reports._report_blocker(other, 7))
        finally:
            finish.set()
            await task
        self.assertFalse(reports._pending_reports or reports._pending_reporters)
        await reports._submit_report(self.interaction, self.message, "test")
        self.channel.send.assert_awaited_once()
        self.interaction.edit_original_response.assert_awaited_with(content="reportsystem.msg.already_reported")

    async def test_cooldown_is_guild_specific_utc_and_rechecked_at_submit(self):
        now = datetime.now(timezone.utc)
        reports.last_report_times[2, 3] = now
        await reports._submit_report(self.interaction, self.message, "test")
        self.channel.send.assert_not_awaited()
        expected = int((now + timedelta(seconds=300)).timestamp())
        self.interaction.edit_original_response.assert_awaited_once_with(content=f"<t:{expected}:F>")
        self.interaction.guild.id = 5
        self.assertIsNone(reports._report_blocker(self.interaction, 7))

    async def test_legacy_invalid_cooldown_defaults_but_zero_is_valid(self):
        now = datetime.now(timezone.utc)
        reports.last_report_times[2, 3] = now
        for raw in (None, "", -1, 10**30, "bad", 0):
            with self.subTest(raw=raw), patch.object(
                reports, "get_server_config", side_effect=lambda g, k, d: raw if k == "REPORT_RATE_LIMIT" else d
            ):
                expected = None if raw == 0 else f"<t:{int(now.timestamp()) + 300}:F>"
                self.assertEqual(reports._report_blocker(self.interaction, 7), expected)


class OtherDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_join_recipient_skips_notifications(self):
        cog = NS(bot=NS(user=NS(id=1)), send_update_subscription_prompt=AsyncMock())
        with patch.object(JoinNotify, "find_bot_inviter", return_value=None):
            await JoinNotify.JoinNotify.on_guild_join(cog, NS(owner=None))
        cog.send_update_subscription_prompt.assert_not_awaited()

    async def test_failed_language_changes_never_report_success(self):
        for method, setter in ((Language.Language.set_user, "set_user_locale"),
                               (Language.Language.set_server, "set_guild_locale")):
            interaction = NS(guild_id=2, user=NS(id=1), response=NS(send_message=AsyncMock()))
            with patch.object(Language.i18n, setter, return_value=False), \
                    patch.object(Language, "t", side_effect=lambda key, **kw: key):
                await method.callback(None, interaction, "auto")
            interaction.response.send_message.assert_awaited_once_with("common.err.generic", ephemeral=True)

    async def test_release_without_author_links_is_still_delivered(self):
        message = NS(webhook_id=1, embeds=[NS(url="https://github.com/example/demo/releases/tag/v1")],
                     channel=NS(send=AsyncMock()))
        with patch.object(github.aiohttp, "ClientSession") as factory:
            session = factory.return_value.__aenter__.return_value
            session.get = MagicMock()
            session.get.return_value.__aenter__.return_value = NS(
                status=200, json=AsyncMock(return_value={"name": "release", "author": None}),
            )
            await github.GitHub(None).on_message(message)
        embed = message.channel.send.await_args.kwargs["embed"]
        self.assertIsInstance(embed, discord.Embed)
        self.assertEqual(embed.to_dict()["author"], {"name": "GitHub"})
