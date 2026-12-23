"""Exercise the moderation listeners without sending real messages or actions."""
import asyncio
import copy
import sys
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import AutoModerate as am
import Moderate as mod
import gettingstarted as setup
import globalenv
with patch.object(globalenv, "modules", ["Website"]):
    import GuildPanel as panel


class AutomaticActionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.settings = {}
        self.storage = {}
        self.guild = NS(id=33, me=NS(id=7, guild_permissions=NS(administrator=True, view_audit_log=True)),
                        afk_channel=None, get_member=lambda uid: None)
        self.member = NS(id=13, guild=self.guild, bot=False, mention="<@13>",
                         guild_permissions=NS(administrator=False),
                         joined_at=datetime.now(timezone.utc) - timedelta(days=10), timed_out_until=None)
        self.interaction = NS(guild=self.guild, user=self.member, response=AsyncMock(), followup=AsyncMock())
        self.cog = am.AutoModerate(NS())
        for name, value in (("Moderate", mod), ("modules", ["Moderate"]),
                            ("_raid_tracker", {}), ("_spam_tracker", {}), ("_uispam_tracker", {}),
                            ("_voice_spam_tracker", {})):
            self.enterContext(patch.object(am, name, value))
        self.enterContext(patch.object(am, "get_server_config", side_effect=lambda *a: copy.deepcopy(self.settings)))
        self.enterContext(patch.object(am, "get_user_data", side_effect=lambda **kw: self.storage.get(kw["key"])))
        self.enterContext(patch.object(am, "set_user_data", side_effect=lambda **kw: self.storage.update({kw["key"]: kw["value"]}) or True))
        self.enterContext(patch.object(am, "log"))
        self.enterContext(patch.object(mod, "log"))
        self.enterContext(patch.object(mod, "_load_custom_action_strings", return_value={}))
        self.enterContext(patch.object(mod, "_bot_action_check", return_value=(True, "")))
        self.ban = self.enterContext(patch.object(mod, "ban_user", new=AsyncMock(return_value=True)))
        self.save = self.enterContext(patch.object(am, "set_server_config", return_value=True))
        self.enterContext(patch.object(am, "_normalize_flagged_user_config", return_value={"enabled": False}))

    async def mark_timeout(self):
        self.settings["escape_punish"] = {"enabled": True, "duration": "7d"}
        muted = copy.copy(self.member)
        muted.timed_out_until = datetime.now(timezone.utc) + timedelta(hours=1)
        await self.cog.on_member_update(self.member, muted)
        return muted

    async def test_revoke_and_rejoin_cannot_reuse_an_old_timeout(self):
        muted = await self.mark_timeout()
        old = copy.deepcopy(self.storage)
        await self.cog.on_member_update(muted, self.member)
        self.assertIsNone(self.storage["communication_disabled_until"])
        await self.cog._on_member_remove_impl(self.member)
        await self.cog._on_member_remove_impl(muted)
        self.storage.update(old)
        muted.joined_at += timedelta(days=1)
        await self.cog._on_member_remove_impl(muted)
        self.ban.assert_not_awaited()

    async def test_removals_and_unknown_audits_do_not_trigger_ban(self):
        muted = await self.mark_timeout()
        async def audit(**kwargs):
            if action is None:
                raise OSError("offline")
            if action:
                yield NS(action=action, target=muted)
        self.guild.audit_logs = audit
        with patch.object(am.asyncio, "sleep", new=AsyncMock()):
            for action in (discord.AuditLogAction.kick, discord.AuditLogAction.ban,
                           discord.AuditLogAction.member_prune, None):
                await self.cog._on_member_remove_impl(muted)
            action = False
            self.guild.me.guild_permissions.view_audit_log = False
            await self.cog._on_member_remove_impl(muted)
            self.ban.assert_not_awaited()
            self.guild.me.guild_permissions.view_audit_log = True
            await self.cog._on_member_remove_impl(muted)
            await self.cog._on_member_remove_impl(muted)
            self.ban.assert_awaited_once()
            self.assertEqual(self.ban.await_args.kwargs["duration"], 604800)

    async def test_rejoin_during_audit_aborts_evasion_ban(self):
        muted = await self.mark_timeout()
        async def audit(**kwargs):
            self.guild.get_member = lambda uid: self.member
            yield NS(action=discord.AuditLogAction.member_update, target=muted)
        self.guild.audit_logs = audit
        with patch.object(am.asyncio, "sleep", new=AsyncMock()):
            await self.cog._on_member_remove_impl(muted)
        self.ban.assert_not_awaited()

    async def test_duration_needs_explicit_zero_across_all_editors_and_runtime(self):
        muted = await self.mark_timeout()
        self.assertEqual(mod.escape_ban_seconds("0"), 0)
        for invalid in ("", None, False, "0s", "7-day", "7", "99999999999y"):
            with self.subTest(value=invalid):
                with self.assertRaises(ValueError):
                    mod.escape_ban_seconds(invalid)
                self.settings["escape_punish"]["duration"] = invalid
                with self.assertRaises(ValueError):
                    panel._coerce(self.settings, "automod_config")
                await self.cog._on_member_remove_impl(muted)
        self.ban.assert_not_awaited()
        await self.cog.set_automod_setting.callback(self.cog, self.interaction, "escape_punish-duration", "7-day")
        self.save.assert_not_called()
        session = NS(guild=self.guild, save=AsyncMock())
        self.assertFalse(await setup.save_automod_feature(
            session, self.interaction, "AutoModerate", "escape_punish", {"enabled": True, "duration": "7-day"},
        ))
        session.save.assert_not_awaited()

    async def test_raid_and_spam_detach_each_batch_before_discord_io(self):
        self.guild.get_member = lambda _: self.member
        for feature in ("anti_raid", "anti_spam", "anti_uispam"):
            self.settings = {feature: {"enabled": True, "max_joins": 2, "max_messages": 2, "max_count": 1}}
            metadata = NS(is_user_integration=lambda: True, is_guild_integration=lambda: False, user=self.member)
            msg = NS(author=self.member, content="same", guild=self.guild, channel=NS(id=11),
                     interaction_metadata=metadata if feature == "anti_uispam" else None)
            started, resume = asyncio.Event(), asyncio.Event()
            calls = []
            async def action(*args, user, **kwargs):
                calls.append(user.id)
                if len(calls) == 1:
                    started.set()
                    await resume.wait()
                return ["done"]
            async def fire(index):
                if feature == "anti_raid":
                    await self.cog._on_member_join_impl(NS(id=index, guild=self.guild))
                else:
                    await self.cog._on_message_impl(msg)
            with patch.object(am, "do_action_str", side_effect=action):
                await fire(1)
                task = asyncio.create_task(fire(2))
                await asyncio.wait_for(started.wait(), 2)
                await fire(3)
                resume.set()
                await task
            if feature == "anti_raid":
                self.assertEqual(calls, [1, 2])
                self.assertEqual([m.id for m, _ in am._raid_tracker[33]], [3])
            else:
                self.assertEqual(calls, [13])
                tracker = am._spam_tracker if feature == "anti_spam" else am._uispam_tracker
                self.assertEqual(len(tracker[33][13]), 1)

    async def test_no_message_features_reject_message_only_actions(self):
        for feature in ("anti_raid", "automod_detect"):
            self.assertFalse(panel._analyze_automod_action(feature, "warn", 33)["valid"])
            fields = setup.automod_feature_map()[feature]["fields"]
            self.assertEqual(next(item for item in fields if item["key"] == "action")["action_context"], "member_join")
            await self.cog.set_automod_setting.callback(self.cog, self.interaction, feature + "-action", "warn")
        self.save.assert_not_called()
        with patch.object(mod, "do_action_str", new=AsyncMock()) as run, self.assertRaises(ValueError):
            await am.do_action_str("delete", self.guild, self.member)
        run.assert_not_awaited()

    async def test_invalid_numeric_writes_rejected_and_old_invalid_values_safe(self):
        for feature, key in am.AUTOMOD_LIMITS:
            for invalid in ("abc", 0, "1.25", -2, "NaN", float("inf"), True, None):
                with self.subTest(feature=feature, key=key, invalid=invalid):
                    with self.assertRaises(ValueError):
                        panel._coerce({feature: {key: invalid}}, "automod_config")
                    self.assertEqual(am.automod_number(feature, key, invalid), am.AUTOMOD_LIMITS[feature, key][2])
            await self.cog.set_automod_setting.callback(self.cog, self.interaction, f"{feature}-{key}", "abc")
        self.save.assert_not_called()
        self.settings["anti_spam"] = {"enabled": True, "max_messages": "abc"}
        await self.cog._on_message_impl(NS(guild=self.guild, channel=NS(id=1), author=self.member,
                                           interaction_metadata=None, content="hello"))
        self.assertEqual(len(am._spam_tracker[33][13]), 1)

    async def test_failed_automod_writes_keep_the_editors_open(self):
        self.save.return_value = False
        view = am.QuickSetupView(33)
        view.feature, view.config = "anti_spam", {"action": "warn"}
        confirmation = am.SaveActionConfirmationView(33, "anti_spam", {"normalized": "mute 10m"}, 13)
        await view._on_finish(self.interaction)
        await confirmation.confirm.callback(self.interaction)
        await self.cog.toggle_automod_setting.callback(self.cog, self.interaction, "anti_spam", "False")
        await self.cog.set_automod_setting.callback(self.cog, self.interaction, "anti_spam-max_messages", "5")
        channel = NS(id=4, permissions_for=lambda _: NS(view_channel=True, send_messages=True))
        await self.cog.set_flagged_user_onjoin_channel.callback(self.cog, self.interaction, channel)
        self.assertEqual(self.save.call_count, 5)
        self.interaction.response.edit_message.assert_not_awaited()
        self.assertFalse(confirmation.is_finished())
        self.assertFalse(view.is_finished())
        replies = self.interaction.response.send_message.await_args_list
        self.assertEqual([call.args[0] for call in replies], [am.t("gettingstarted.err.save_failed")] * 5)

    async def test_join_query_runs_off_loop(self):
        thread = threading.get_ident()
        with (patch.object(am, "_normalize_flagged_user_config", return_value={"enabled": True, "local_match_mode": "active"}),
              patch.object(am, "_load_local_flagged_records", side_effect=lambda *a, **kw: self.assertNotEqual(threading.get_ident(), thread) or {}) as query):
            await self.cog._on_member_join_impl(self.member)
        query.assert_called_once_with({13}, match_mode="active")

    async def test_preview_and_execution_preserve_multiword_reasons_and_whitespace(self):
        reason = "repeated advertising links"
        with patch.object(mod, "tracked_timeout", new=AsyncMock()) as timeout:
            for command in ("ban", "mute", "mute  2m", "to\t2m"):
                text = f"{command} {reason}"
                self.assertIn(reason, mod.analyze_action_string(text)["preview"][0])
                _, status = await mod.do_action_str(text, self.guild, self.member, return_status=True)
                self.assertEqual(status, "success")
                actual = self.ban if command == "ban" else timeout
                self.assertEqual(actual.await_args.kwargs["reason"], reason)

    async def test_verification_preserves_the_original_message(self):
        msg = NS(reply=AsyncMock(return_value=NS(id=42)))
        verify = NS(force_verify_user=AsyncMock(return_value=(True, "ok")))
        with (patch.dict(sys.modules, {"ServerWebVerify": verify}), patch.object(mod, "modules", ["ServerWebVerify"]),
              patch.object(mod, "ignore_message_ids", set())):
            _, status = await mod.do_action_str("force_verify, warn verify", self.guild, self.member, msg, return_status=True)
        self.assertEqual(status, "success")
        msg.reply.assert_awaited_once_with("verify")

    async def test_skipped_actions_are_not_announced(self):
        with (patch.object(mod, "_bot_action_check", return_value=(False, "permission")),
              patch.object(mod, "moderation_message_settings", new=AsyncMock()) as announce,
              patch.object(self.cog, "_send_voice_spam_notice", new=AsyncMock()) as notice,
              patch.object(am, "_dynamic_voice_channel_ids", return_value=set())):
            for command in ("mute 10m rate, smm", "unmute", "unban", "kick", "warn", "delete"):
                _, status = await mod.do_action_str(command, self.guild, self.member, moderator=self.guild.me, return_status=True)
                self.assertEqual(status, "skipped")
            announce.assert_not_awaited()
            self.settings["anti_voice_spam"] = {"enabled": True, "max_joins": 1, "action": "mute 10m"}
            await self.cog._on_voice_state_update_impl(self.member, NS(channel=None), NS(channel=NS(id=8)))
            notice.assert_not_awaited()

    async def test_batch_deduplicates_and_continues_after_skips_and_errors(self):
        self.guild.get_member = lambda uid: NS(id=uid, mention=f"<@{uid}>")
        outcomes = [(["ok"], "success"), RuntimeError("fixture"), (["skip"], "skipped"), (["ok"], "success")]
        with (patch.object(mod, "do_action_str", side_effect=outcomes) as execute,
              patch.object(mod.asyncio, "sleep", new=AsyncMock()),
              patch.object(mod, "check_member_hierarchy", return_value=(True, ""))):
            await mod.Moderate.multi_moderate.callback(None, self.interaction, "1 <@1> <@!2> 3 4", "mute 10m")
        self.assertEqual([call.kwargs["user"].id for call in execute.await_args_list], [1, 2, 3, 4])
        text = self.interaction.followup.send.await_args.args[0]
        self.assertIn(mod.t("moderate.multi.summary", done=2, total=4), text)
        self.assertIn("<@4>", text)
