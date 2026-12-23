"""Report buttons, modals and delayed verdicts with synthetic members and messages."""
import asyncio
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import globalenv

with patch.object(globalenv, "modules", [*globalenv.modules, "Moderate"]):
    import ReportSystem as reports


class ReportActionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(reports.i18n.use_locale("en"))
        self.enterContext(patch.object(reports.i18n, "resolve_locale", return_value="en"))
        self.enterContext(patch.object(reports, "log"))
        self.settings = {"MODERATION_MESSAGE_CHANNEL_ID": 77}
        self.enterContext(patch.object(reports, "get_server_config",
                                       side_effect=lambda gid, key, default=None: self.settings.get(key, default)))
        self.enterContext(patch.object(reports.bot, "get_channel", return_value=NS(id=77)))
        self.ban = self.enterContext(patch.object(reports.Moderate, "ban_user", return_value=True))
        self.timeout = self.enterContext(patch.object(reports, "tracked_timeout", new_callable=AsyncMock))
        self.announce = self.enterContext(patch.object(reports.Moderate, "send_moderation_announcement",
                                                       new_callable=AsyncMock))
        self.user = NS(id=12, mention="<@12>")
        self.reporter = NS(id=13, mention="<@13>", send=AsyncMock(), roles=[], add_roles=AsyncMock())
        self.guild = NS(id=2, name="Fixture", icon=None, kick=AsyncMock(), get_role=Mock(return_value=None),
                        get_member={12: self.user, 13: self.reporter}.get)
        self.mod = NS(id=14, guild=self.guild, guild_permissions=NS(
            ban_members=True, kick_members=True, moderate_members=True, manage_roles=True, manage_messages=True,
        ))
        self.message = NS(id=15, author=self.user, content="x" * 4000, jump_url="fixture", attachments=[])
        self.view = reports.doModerationActions(self.user, self.interaction(), [],
                                                message=self.message, reporter=self.reporter)
        self.view.card = NS(edit=AsyncMock())

    def interaction(self):
        return NS(guild=self.guild, user=self.mod, response=AsyncMock(), edit_original_response=AsyncMock())

    async def modal(self, name, **values):
        click = self.interaction()
        await getattr(self.view, name).callback(click)
        modal = click.response.send_modal.await_args.args[0]
        for key, value in {"reason": "fixture", **values}.items():
            getattr(modal, key)._value = value
        return modal

    async def test_wrong_duration_never_becomes_a_permanent_ban(self):
        for duration, delete in (("1x", "0"), ("0d", "0"), ("1h", "8d"), ("1h", "zz")):
            modal = await self.modal("ban_button", duration=duration, delete_messages=delete)
            submit = self.interaction()
            await modal.on_submit(submit)
            submit.response.send_message.assert_awaited_once()
        self.ban.assert_not_awaited()
        self.announce.assert_not_awaited()
        self.assertFalse(self.view.resolved)
        self.assertEqual(reports._duration("", allow_zero=True), 0)
        self.assertEqual(reports._duration("0", allow_zero=True), 0)

    async def test_open_modal_rechecks_permissions_and_null_blacklist_is_empty(self):
        modal = await self.modal("ban_button", duration="1d")
        self.mod.guild_permissions.ban_members = False
        await modal.on_submit(self.interaction())
        self.ban.assert_not_awaited()
        self.assertEqual(reports._blacklist_ids(None), [])
        self.assertEqual(reports._blacklist_ids([7, "7", None, "10"]), [7, 10])

    async def test_manual_ban_duration_and_shortened_announcement(self):
        modal = await self.modal("ban_button", duration="1h", delete_messages="2d")
        await modal.on_submit(self.interaction())
        self.assertEqual(self.ban.await_args.kwargs["duration"], 3600)
        self.assertEqual(self.ban.await_args.kwargs["delete_message_seconds"], 172800)
        announcement = self.announce.await_args.kwargs
        self.assertIn("1 hour", announcement["action_text"])
        self.assertTrue(announcement["reported_message"].endswith("…||"))
        self.assertLess(len(announcement["report_context"]), 1024)
        self.assertTrue(self.view.resolved)

    async def test_ai_failure_no_notice_and_success_uses_real_duration(self):
        self.view.set_verdict([{"action": "ban", "duration": 3600}], "reason")
        self.ban.side_effect = [False, True]
        await self.view.ai_suggestion_button.callback(self.interaction())
        self.assertFalse(self.view.resolved)
        self.announce.assert_not_awaited()
        await self.view.ai_suggestion_button.callback(self.interaction())
        self.assertTrue(self.view.resolved)
        self.assertEqual(self.ban.await_args.kwargs["duration"], 3600)
        self.assertIn("1 hour", self.announce.await_args.kwargs["action_text"])
        self.assertTrue(self.announce.await_args.kwargs["ai_note"])

    def test_invalid_and_conflicting_ai_actions_fail_closed(self):
        for action in ({"action": "ban"}, {"action": "ban", "duration": False},
                       {"action": "mute", "duration": "15m"}, {"action": "mute", "duration": 0},
                       {"action": "mute", "duration": 29 * 86400}, {"action": "unknown"},
                       {"action": "kick", "duration": 3}):
            result = reports._validate_ai_response({"level": 3, "suggestion_actions": [action]})
            self.assertFalse(result["suggestion_actions"])
        for level in (True, 0, 99, -1, "abc"):
            result = reports._validate_ai_response({"level": level, "suggestion_actions": [{"action": "kick"}]})
            self.assertFalse(result["suggestion_actions"])
        self.assertIsNone(reports._suggestion([{"action": "kick"}, {"action": "ban", "duration": 0}]))

    async def test_old_modal_and_new_ai_button_cannot_apply_twice(self):
        modal = await self.modal("kick_button")
        self.view.set_verdict([{"action": "mute", "duration": 90}], "fixture")
        started, release = asyncio.Event(), asyncio.Event()

        async def slow_timeout(*args, **kwargs):
            started.set()
            await release.wait()

        self.timeout.side_effect = slow_timeout
        task = asyncio.create_task(self.view.ai_suggestion_button.callback(self.interaction()))
        try:
            await asyncio.wait_for(started.wait(), timeout=2)
            await modal.on_submit(self.interaction())
            await self.view.ai_suggestion_button.callback(self.interaction())
        finally:
            release.set()
            await task
        await modal.on_submit(self.interaction())
        self.timeout.assert_awaited_once()
        self.guild.kick.assert_not_awaited()
        self.announce.assert_awaited_once()
        self.assertTrue(self.view.kick_button.disabled)
        self.assertFalse(self.view.view_messages_button.disabled)

    async def test_kick_and_notice_retry_only_repeat_delivery(self):
        self.announce.side_effect = [OSError("fixture"), object()]
        modal = await self.modal("kick_button")
        submit = self.interaction()
        await modal.on_submit(submit)
        submit.response.defer.assert_awaited_once()
        submit.edit_original_response.assert_awaited_once()
        retry = submit.edit_original_response.await_args.kwargs["view"]
        self.assertIsInstance(retry, reports.RetryAnnouncement)
        self.view.set_verdict([{"action": "kick"}], "late")
        self.assertNotIn(self.view.ai_suggestion_button, self.view.children)
        await retry.retry.callback(self.interaction())
        await retry.retry.callback(self.interaction())
        self.assertEqual(self.announce.await_count, 2)
        self.guild.kick.assert_awaited_once()

    async def test_no_roles_deleted_roles_already_restricted_and_failed_roles(self):
        modal = await self.modal("remove_reporter_rights_button")
        await modal.on_submit(self.interaction())
        self.settings["REPORT_BLACKLIST"] = [1]
        await modal.on_submit(self.interaction())
        role = self.guild.get_role.return_value = NS(id=1)
        self.reporter.roles = [role]
        await modal.on_submit(self.interaction())
        self.reporter.add_roles.assert_not_awaited()
        self.reporter.roles = []
        self.reporter.add_roles.side_effect = [OSError("fixture"), None]
        await modal.on_submit(self.interaction())
        self.announce.assert_not_awaited()
        await modal.on_submit(self.interaction())
        self.announce.assert_awaited_once()
        self.assertTrue(self.view.rights_removed)
        self.assertFalse(self.view.resolved)

    async def test_rejection_failure_has_one_response_and_long_message_keeps_reason(self):
        modal = await self.modal("reject_report_button", reason="R" * 200)
        self.reporter.send.side_effect = [OSError("fixture"), None]
        failed = self.interaction()
        await modal.on_submit(failed)
        failed.response.defer.assert_awaited_once()
        failed.edit_original_response.assert_awaited_once()
        failed.response.send_message.assert_not_awaited()
        self.assertFalse(self.view.resolved)
        await modal.on_submit(self.interaction())
        dm = self.reporter.send.await_args.kwargs
        self.assertLessEqual(len(dm["embed"].description), 4096)
        self.assertIn("R" * 200, dm["embed"].description)
        self.assertEqual(dm["file"].fp.read().decode(), self.message.content)
        self.announce.assert_not_awaited()

    async def test_long_history_and_roles_are_delivered_in_full(self):
        async def history(**kwargs):
            for i in range(10):
                yield NS(author=self.user, content=str(i) * 300, created_at=datetime.now(timezone.utc))

        self.view.interaction.channel = NS(history=history)
        it = self.interaction()
        await self.view.view_messages_button.callback(it)
        payload = it.edit_original_response.await_args.kwargs
        self.assertLessEqual(len(payload["content"]), 2000)
        self.assertIn("9" * 300, payload["attachments"][0].fp.read().decode())
        roles = [f"<@&{10**17 + index}>" for index in range(46)]
        await reports._send_settings(it, discord.Embed(), roles)
        payload = it.response.send_message.await_args.kwargs
        self.assertLessEqual(len(payload["embed"].fields[0].value), 1024)
        self.assertEqual(roles, payload["file"].fp.read().decode().splitlines())
