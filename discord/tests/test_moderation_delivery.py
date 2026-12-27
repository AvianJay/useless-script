import asyncio
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import Moderate as mod
import ModerationNotify as notify


class NotificationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.settings = {}
        self.user_data = {}
        self.guild = NS(
            id=1, name="Fixture", icon=None, me=NS(id=99, guild_permissions=NS(view_audit_log=True)),
            get_member=Mock(return_value=None), fetch_ban=AsyncMock(),
        )
        self.user = NS(id=5, bot=False, guild=self.guild, send=AsyncMock())
        self.entries = []

        async def audit(**kwargs):
            for entry in self.entries:
                yield entry

        self.guild.audit_logs = audit
        for name, value in (
            ("ignore", {}),
            ("log", Mock()),
            ("get_server_config", lambda guild, k, d=None: self.settings.get(k, d)),
            ("get_user_data", lambda guild, user, key: self.user_data.get((guild, user, key))),
            ("set_user_data", lambda guild, user, key, v: self.user_data.__setitem__((guild, user, key), v)),
        ):
            self.enterContext(patch.object(notify, name, value))
        self.enterContext(patch.object(notify.i18n, "resolve_locale", return_value="en"))
        self.enterContext(patch.object(notify.bot, "get_guild", return_value=self.guild))
        self.enterContext(patch.object(mod, "log"))

    def entry(self, action, uid=5, until=None):
        return NS(action=action, target=NS(id=uid), user_id=12, user=None, reason="fixture",
                  after=NS(timed_out_until=until))

    async def test_kicks_and_bans_match_recent_entries_after_member_has_left(self):
        for action in (discord.AuditLogAction.kick, discord.AuditLogAction.ban):
            self.user.send.reset_mock()
            self.entries = [self.entry(action, uid=8), self.entry(action)]
            await notify.on_member_remove(self.user)
            self.user.send.assert_awaited_once()
            self.guild.fetch_ban.assert_not_awaited()
        self.entries.clear()
        self.user.send.reset_mock()
        with patch.object(notify.asyncio, "sleep", AsyncMock()):
            await notify.on_member_remove(self.user)
        self.user.send.assert_not_awaited()

    async def test_unrelated_or_missing_audit_uses_generic_reason_and_only_dedupes_after_delivery(self):
        deadline = datetime.now(timezone.utc) + timedelta(hours=1)
        self.user.timed_out_until = deadline
        before = NS(timed_out_until=None)
        self.entries = [
            self.entry(discord.AuditLogAction.member_update, uid=7, until=deadline),
            self.entry(discord.AuditLogAction.member_update, until=deadline + timedelta(hours=1)),
        ]
        with patch.object(notify, "notify_user", side_effect=[None, object()]) as send:
            await notify.on_member_update(before, self.user)
            self.assertFalse(self.user_data)
            await asyncio.gather(*(notify.on_member_update(before, self.user) for _ in range(2)))
            self.assertEqual(send.await_count, 2)
            self.assertIsNone(send.await_args.args[3])
            self.assertEqual(self.user_data[1, 5, "muted_until"], deadline.isoformat())

    async def test_duplicate_scope_and_failed_action_cleanup(self):
        until = datetime.now(timezone.utc)
        notify.ignore_user(5, 1, "mute", until=until)
        self.assertFalse(notify.is_ignored(5, 2, "mute", until=until))
        self.assertFalse(notify.is_ignored(5, 1, "ban"))
        self.assertFalse(notify.is_ignored(5, 1, "mute", until=until + timedelta(minutes=5)))
        self.assertTrue(notify.is_ignored(5, 1, "mute", until=until))
        self.assertFalse(notify.is_ignored(5, 1, "mute", until=until))
        self.user.kick = AsyncMock(side_effect=RuntimeError("fixture"))
        with self.assertRaises(RuntimeError):
            await mod._kick_with_notice(self.guild, self.user, "test")
        self.assertFalse(notify.is_ignored(5, 1, "kick"))
        self.guild.ban = AsyncMock(side_effect=RuntimeError("fixture"))
        self.assertFalse(await mod.ban_user(self.guild, self.user, "test"))
        self.assertFalse(notify.is_ignored(5, 1, "ban"))

    async def test_recovery_notice_only_reserves_the_timeout_actually_issued(self):
        with (
            patch.object(mod, "_load_custom_action_strings", return_value={}),
            patch.object(mod, "_bot_action_check", return_value=(True, "")),
            patch.object(mod, "tracked_timeout", new_callable=AsyncMock) as timeout,
        ):
            await mod.do_action_str("mute 1h", self.guild, self.user, suppress_timeout_notice=True)
            until = timeout.await_args.args[1]
            self.assertFalse(notify.is_ignored(5, 1, "mute", until=until + timedelta(minutes=1)))
            gateway = until.replace(microsecond=until.microsecond // 1000 * 1000)
            self.assertTrue(notify.is_ignored(5, 1, "mute", until=gateway))
            timeout.side_effect = RuntimeError("fixture")
            with self.assertRaises(RuntimeError):
                await mod.do_action_str("mute 1h", self.guild, self.user, suppress_timeout_notice=True)
            self.assertFalse(notify.ignore)

    async def test_appeal_awaits_ban_and_rechecks_when_submitted(self):
        view = notify.AppealView()
        action = NS(user=self.user, response=AsyncMock(),
                    message=NS(embeds=[NS(fields=[NS(value="1")])]))
        missing = discord.NotFound(NS(status=404, reason="missing"), "fixture")
        self.guild.fetch_ban.side_effect = [missing, NS(user=self.user), missing]
        await view.appeal_button.callback(action)
        self.guild.fetch_ban.assert_awaited_once_with(self.user)
        action.response.send_modal.assert_not_awaited()
        await view.appeal_button.callback(action)
        modal = action.response.send_modal.await_args.args[0]
        submit = NS(user=self.user, response=AsyncMock(), edit_original_response=AsyncMock())
        await modal.on_submit(submit)
        self.assertEqual(self.guild.fetch_ban.await_count, 3)
        submit.edit_original_response.assert_awaited_once_with(content=notify.t("moderationnotify.msg.not_banned"))

    async def test_japanese_appeal_form_accepts_its_displayed_answers(self):
        for answer, allowed in (("はい", True), ("いいえ", False)):
            with self.subTest(answer=answer), notify.i18n.use_locale("ja"), \
                    patch.object(notify.bot, "fetch_user", return_value=self.user):
                source = discord.Embed(title="Appeal").add_field(name="ID", value="5")
                action = NS(message=NS(embeds=[source]), response=AsyncMock(), edit_original_response=AsyncMock())
                view = notify.ResponseAppealView()
                await view.response_appeal_button.callback(action)
                modal = action.response.send_modal.await_args.args[0]
                self.assertIn(answer, modal.to_dict()["components"][1]["components"][0]["label"])
                modal.can_appeal._value = answer
                modal.response._value = "Reply"
                await modal.on_submit(NS(guild=self.guild, user=NS(name="Mod", display_avatar=None),
                                         response=AsyncMock()))
                self.assertEqual(isinstance(self.user.send.await_args.kwargs["view"], notify.AppealView), allowed)


class RequestCleanupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for name, value in (("active_requests", set()), ("active_request_initiators", set()),
                            ("active_votes", {}), ("active_vote_initiators", set())):
            self.enterContext(patch.object(mod, name, value))
        self.enterContext(patch.object(mod.i18n, "resolve_locale", return_value="en"))
        self.execute = self.enterContext(patch.object(mod, "_execute_moderation", new_callable=AsyncMock))
        self.action = NS(user=NS(id=3, mention="user"), response=AsyncMock(), message=AsyncMock())
        self.args = dict(guild=NS(id=1), target_id=2, action="kick", reason="fixture",
                         duration_seconds=0, embed=discord.Embed().add_field(name="count", value="0"))

    async def test_delivered_request_survives_failed_message_lookup_until_timeout(self):
        target = NS(id=2, bot=False, mention="target", name="target")
        self.action.guild = NS(id=1, me=NS(guild_permissions=NS(kick_members=True)))
        self.action.user.name = "requester"
        self.action.original_response = AsyncMock(side_effect=OSError("fixture"))
        with (
            patch.object(mod, "mod_creation_cooldowns", {}),
            patch.object(mod, "_get_request_settings", return_value={"enabled": True, "max_duration": 0}),
            patch.object(mod, "_has_mod_bypass", return_value=True),
            patch.object(mod, "_bot_side_target_check", return_value=(True, "")),
        ):
            await mod.ModerationRequest._create_request(None, self.action, "kick", target, target, "test", 0)
        view = self.action.response.send_message.await_args.kwargs["view"]
        self.assertFalse(view.is_finished())
        self.assertIn((1, 2, "kick"), mod.active_requests)
        await view.on_timeout()
        self.assertFalse(mod.active_requests or mod.active_request_initiators)

    async def test_failed_confirm_or_cancel_frees_both_slots(self):
        for callback in ("confirm", "cancel"):
            view = mod.RequestView(**self.args, approver_id=3, requester_id=4)
            mod.active_requests.add((1, 2, "kick"))
            mod.active_request_initiators.add((1, 4))
            self.action.response.defer.side_effect = RuntimeError("fixture")
            self.action.response.edit_message.side_effect = RuntimeError("fixture")
            with self.assertRaises(RuntimeError):
                await getattr(view, callback).callback(self.action)
            await view.on_timeout()
            self.assertFalse(mod.active_requests or mod.active_request_initiators)
            self.assertTrue(view.is_finished())
        self.execute.assert_not_awaited()

    async def test_cancelled_vote_ack_cannot_leak_or_execute_twice(self):
        view = mod.VoteView(**self.args, initiator_id=4, threshold=1, timeout=60)
        mod.active_votes[1, 2] = view
        mod.active_vote_initiators.add((1, 4))
        self.action.response.defer.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await view.vote_agree.callback(self.action)
        await view.on_timeout()
        self.assertFalse(mod.active_votes or mod.active_vote_initiators)
        self.assertTrue(view.is_finished())
        self.execute.assert_not_awaited()
