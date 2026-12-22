import importlib.util
import sys
import unittest
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord


def load_module():
    env = MagicMock()
    env.bot.add_cog = AsyncMock()
    i18n = SimpleNamespace(
        I18nView=discord.ui.View, I18nModal=discord.ui.Modal,
        K=lambda key: key, t=lambda key, **kwargs: key, resolve_locale=lambda **kwargs: "en",
    )
    spec = importlib.util.spec_from_file_location(
        "mentionlimit_test", Path(__file__).resolve().parents[1] / "MentionLimit.py",
    )
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"globalenv": env, "logger": MagicMock(), "i18n": i18n, spec.name: module}):
        spec.loader.exec_module(module)
    return module


ml = load_module()


def temporary_failure():
    return discord.HTTPException(SimpleNamespace(status=503, reason="Unavailable"), "retry")


class MentionLimitRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.clock = 0
        self.rule = SimpleNamespace(
            id=811, name=ml.RULE_NAME, enabled=True, edit=AsyncMock(),
            event_type=discord.AutoModRuleEventType.message_send,
            trigger_type=discord.AutoModRuleTriggerType.keyword,
        )
        self.guild = SimpleNamespace(
            id=11, unavailable=False, me=None, fetch_automod_rule=AsyncMock(return_value=self.rule),
            fetch_automod_rules=AsyncMock(return_value=[self.rule]),
        )
        self.role = SimpleNamespace(
            id=42, guild=self.guild, name="example", mentionable=False, edit=AsyncMock(),
            is_default=lambda: False, managed=False,
        )
        self.guild.get_role = lambda role_id: self.role if role_id == self.role.id else None
        self.bot = MagicMock()
        self.bot.get_guild.return_value = self.guild
        self.cog = ml.MentionLimit(self.bot)
        self.interaction = SimpleNamespace(
            guild=self.guild, user=SimpleNamespace(id=33), response=AsyncMock(), followup=AsyncMock(),
            edit_original_response=AsyncMock(),
        )
        self.saved = self.cog._default_config()
        self.saved.update(enabled=True, roles={"42": self.cog._default_role_entry()})
        self.antibeast = {}

        def read(guild_id, key, default):
            return deepcopy(self.saved if key == ml.CONFIG_KEY else self.antibeast)

        def write(guild_id, key, config):
            self.assertEqual(key, ml.CONFIG_KEY)
            self.saved = deepcopy(config)

        mocks = patch.multiple(
            ml, get_server_config=read, set_server_config=write,
            get_all_server_config_key=lambda key: {str(self.guild.id): deepcopy(self.saved)},
            time=SimpleNamespace(monotonic=lambda: self.clock),
        )
        mocks.start()
        self.addCleanup(mocks.stop)
        self.cog._required_bot_permissions = MagicMock(return_value=[])

    def cooldown(self, *, expired=False, before=True):
        until = discord.utils.utcnow() + timedelta(seconds=-60 if expired else 60)
        self.saved["roles"]["42"].update(cooldown_until=until.isoformat(), mentionable_before=before)

    async def test_last_expiry_retries_failed_disable_then_stops_polling(self):
        self.saved.update(automod_mode=True, rule_id=self.rule.id)
        self.cooldown(expired=True, before=None)
        self.rule.edit.side_effect = [temporary_failure(), self.rule]
        await self.cog.cooldown_expiry_task()
        self.assertTrue(self.saved["rule_sync_pending"])
        self.assertFalse(self.cog._entry_has_state(self.saved["roles"]["42"]))
        await self.cog.cooldown_expiry_task()
        self.assertEqual(self.rule.edit.await_count, 1)
        self.clock += ml.RETRY_MIN_SECONDS
        await self.cog.cooldown_expiry_task()
        await self.cog.cooldown_expiry_task()
        self.assertEqual(self.rule.edit.await_count, 2)
        self.assertFalse(self.rule.edit.await_args.kwargs["enabled"])
        self.assertFalse(self.cog._raw_config_has_state(self.saved))

    async def test_disable_survives_restart_and_lost_rule_id(self):
        self.saved.update(automod_mode=True, rule_id=self.rule.id)
        self.cooldown(before=None)
        self.guild.fetch_automod_rule.side_effect = discord.NotFound(
            SimpleNamespace(status=404, reason="Missing"), "gone",
        )
        self.guild.fetch_automod_rules.side_effect = [temporary_failure(), [self.rule]]
        await self.cog.toggle.callback(self.cog, self.interaction, False)
        self.assertFalse(self.saved["enabled"])
        self.assertIsNone(self.saved["rule_id"])
        self.assertTrue(self.saved["rule_sync_pending"])
        await ml.MentionLimit(self.bot)._startup_reconcile()
        self.assertFalse(self.rule.edit.await_args.kwargs["enabled"])
        self.assertFalse(self.cog._raw_config_has_state(self.saved))

    async def test_retry_recomputes_rule_instead_of_disabling_new_cooldown(self):
        self.saved.update(automod_mode=True, rule_id=self.rule.id)
        self.cooldown(expired=True, before=None)
        self.rule.edit.side_effect = [temporary_failure(), self.rule]
        await self.cog.cooldown_expiry_task()
        message = SimpleNamespace(guild=self.guild, role_mentions=[self.role], author=self.interaction.user)
        await self.cog._on_message_impl(message)
        self.assertTrue(self.saved["rule_sync_pending"])
        self.assertEqual(self.rule.edit.await_count, 1)
        self.clock += ml.RETRY_MIN_SECONDS
        await self.cog.cooldown_expiry_task()
        self.assertFalse(self.saved["rule_sync_pending"])
        self.assertTrue(self.rule.edit.await_args.kwargs["enabled"])
        self.assertEqual(self.rule.edit.await_args.kwargs["trigger"].keyword_filter, ["<@&42>"])

    async def test_removal_is_persistent_retried_even_when_disabled(self):
        self.cooldown()
        self.role.edit.side_effect = [temporary_failure(), None]
        await self.cog.remove.callback(self.cog, self.interaction, self.role)
        self.assertFalse(self.saved["roles"])
        self.assertEqual(self.saved["pending_restores"], {"42": True})
        self.assertIn("role_removed_restore_failed", self.interaction.followup.send.await_args.args[0])
        await self.cog.toggle.callback(self.cog, self.interaction, False)
        await self.cog.cooldown_expiry_task()
        self.assertEqual(self.role.edit.await_count, 1)
        await ml.MentionLimit(self.bot)._startup_reconcile()
        self.assertEqual(self.role.edit.await_count, 2)
        self.assertTrue(self.role.edit.await_args.kwargs["mentionable"])
        self.assertFalse(self.cog._raw_config_has_state(self.saved))
        self.assertFalse(self.saved["roles"])

    async def test_backoff_keeps_failed_restore_and_honors_manual_repair(self):
        self.cooldown()
        self.role.edit.side_effect = temporary_failure()
        await self.cog.toggle.callback(self.cog, self.interaction, False)
        for n in range(8):
            delay = min(ml.RETRY_MAX_SECONDS, ml.RETRY_MIN_SECONDS * 2**n)
            self.clock += delay - 1
            await self.cog.cooldown_expiry_task()
            self.assertEqual(self.role.edit.await_count, n + 1)
            self.clock += 1
            await self.cog.cooldown_expiry_task()
        self.assertEqual(self.saved["pending_restores"], {"42": True})
        self.role.mentionable = True
        await self.cog.cooldown_expiry_task()
        self.assertEqual(self.role.edit.await_count, 9)
        self.assertFalse(self.cog._raw_config_has_state(self.saved))

    async def test_setup_replaces_list_without_losing_either_retry(self):
        self.saved.update(rule_id=self.rule.id)
        self.cooldown()
        self.role.edit.side_effect = [temporary_failure(), None]
        self.rule.edit.side_effect = [temporary_failure(), self.rule]
        view = SimpleNamespace(
            guild=self.guild, cog=self.cog, config=self.cog._default_config(), clear_items=MagicMock(),
        )
        await ml.MentionLimitSetupView.finish_enable(view, self.interaction)
        self.assertFalse(self.saved["roles"])
        self.assertTrue(self.saved["rule_sync_pending"])
        self.assertEqual(self.saved["pending_restores"], {"42": True})
        self.clock += ml.RETRY_MIN_SECONDS
        await self.cog.cooldown_expiry_task()
        self.assertFalse(self.cog._raw_config_has_state(self.saved))

    async def test_readded_role_inherits_original_value_without_early_restore(self):
        self.cooldown()
        self.role.edit.side_effect = [temporary_failure(), None]
        await self.cog.remove.callback(self.cog, self.interaction, self.role)
        await self.cog.add_role.callback(self.cog, self.interaction, self.role)
        message = SimpleNamespace(guild=self.guild, role_mentions=[self.role], author=self.interaction.user)
        await self.cog._on_message_impl(message)
        self.clock += ml.RETRY_MAX_SECONDS
        await self.cog.cooldown_expiry_task()
        self.assertEqual(self.role.edit.await_count, 1)
        self.assertFalse(self.saved["pending_restores"])
        before = self.saved["roles"]["42"]["mentionable_before"]
        self.assertIs(before, True)
        self.cooldown(expired=True, before=before)
        await self.cog.cooldown_expiry_task()
        self.assertTrue(self.role.edit.await_args.kwargs["mentionable"])
        self.assertFalse(self.cog._raw_config_has_state(self.saved))

    async def test_deleted_pending_role_and_unavailable_guild(self):
        self.saved.update(roles={}, pending_restores={"42": False})
        self.guild.unavailable = True
        await self.cog.cooldown_expiry_task()
        self.assertEqual(self.cog._get_config(11)["pending_restores"], {"42": False})
        await self.cog.on_guild_role_delete(self.role)
        self.assertFalse(self.cog._raw_config_has_state(self.saved))
        self.role.edit.assert_not_awaited()

    async def test_antibeast_owns_bypass_updates(self):
        self.antibeast["enabled"] = True
        bypass = AsyncMock(side_effect=[True, False, temporary_failure()])
        self.bot.get_cog.return_value = SimpleNamespace(ensure_bypass=bypass)
        for added, note in ((True, "mentionlimit.antibeast.bypass_added_synced"), (False, None),
                            (False, "mentionlimit.antibeast.bypass_failed")):
            result = await self.cog._ensure_antibeast_bypass(self.guild, self.role)
            self.assertEqual(result, (added, note))
        bypass.assert_awaited_with(self.guild, self.role)
