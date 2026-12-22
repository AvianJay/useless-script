"""邀請連結例外以每個邀請碼的 Discord 目標為準，不因同一則訊息有例外就全部放行。"""
import sys
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call, patch

import discord

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import AutoModerate as automod
import gettingstarted as gs
from automod_invites import (
    AllowedServerIdsModal,
    parse_allowed_server_ids,
)


def invite(guild_id, target=discord.InviteTarget.unknown, app=None):
    return SimpleNamespace(
        guild=SimpleNamespace(id=guild_id) if guild_id else None,
        target_type=target,
        target_application=app,
    )


class InviteDetectionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(automod._invite_cache, clear=True))
        self.fetch = self.enterContext(patch.object(automod.bot, "fetch_invite", new_callable=AsyncMock))

    async def check(self, content, own=False, servers=None, activities=False):
        return await automod._get_external_invite_codes(
            SimpleNamespace(content=content), 1, own, servers, activities,
        )

    async def test_no_lookup_without_exceptions_or_links(self):
        self.assertEqual(await self.check("discord.gg/AbC discord.gg/abc discord.gg/AbC"), ["AbC", "abc"])
        self.assertEqual(await self.check("no invites", True, [2], True), [])
        self.fetch.assert_not_awaited()

    async def test_each_code_keeps_case_and_is_checked_once(self):
        self.fetch.side_effect = [invite(2), invite(3), invite(1)]
        text = "DISCORD.GG/Ab_C https://discord.com/invite/Ab_C discord.gg/ab_c discordapp.com/invite/Home"
        self.assertEqual(await self.check(text, servers=["2"]), ["ab_c", "Home"])
        # 快取重用查詢結果，不重用上一次的放行判斷。
        self.assertEqual(await self.check(text, own=True, servers=[3]), ["Ab_C"])
        self.assertEqual(self.fetch.await_args_list, [call("Ab_C"), call("ab_c"), call("Home")])

    async def test_activity_exception_only_accepts_embedded_apps(self):
        self.fetch.side_effect = [
            invite(2, discord.InviteTarget.embedded_application),
            invite(None, app=object()),
            invite(2, discord.InviteTarget.stream),
            invite(2),
            invite(None),
        ]
        text = (
            "discord.gg/Play discord.gg/App discord.gg/Live "
            "discord.gg/Event?event=123&target_type=2 discord.gg/Group"
        )
        self.assertEqual(await self.check(text, activities=True), ["Live", "Event", "Group"])
        self.assertEqual(await self.check(text, own=True), ["Play", "App", "Live", "Event", "Group"])
        self.assertEqual(self.fetch.await_count, 5)

    async def test_failed_lookup_never_exempts_and_transient_error_can_recover(self):
        self.fetch.side_effect = [
            discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "expired"),
            TimeoutError(),
            invite(2),
        ]
        text = "discord.gg/expired discord.gg/retry"
        self.assertEqual(await self.check(text, True, [2], True), ["expired", "retry"])
        self.assertEqual(await self.check(text, True, [2], True), ["expired"])
        self.assertEqual(self.fetch.await_count, 3)

    async def test_expired_invite_is_resolved_again_and_cache_stays_bounded(self):
        self.fetch.side_effect = [invite(1), invite(3), invite(1), invite(1)]
        with patch.object(automod, "_INVITE_CACHE_TTL", timedelta(0)):
            self.assertEqual(await self.check("discord.gg/vanity", own=True), [])
        with patch.object(automod, "_INVITE_CACHE_LIMIT", 2):
            self.assertEqual(await self.check("discord.gg/vanity", own=True), ["vanity"])
            self.assertEqual(await self.check("discord.gg/new1 discord.gg/new2", own=True), [])
            self.assertEqual(len(automod._invite_cache), 2)

    async def test_mixed_message_triggers_one_action_only_for_unapproved_codes(self):
        cog = automod.AutoModerate(MagicMock())
        settings = {"anti_invite_link": {
            "enabled": True, "action": "delete", "ignore_channels": [10],
            "allow_current_server": "false", "allowed_server_ids": ["2"], "allow_activity_invites": "yes",
        }}
        message = SimpleNamespace(
            guild=SimpleNamespace(id=1), channel=SimpleNamespace(id=10), interaction_metadata=None,
            author=SimpleNamespace(bot=False, guild_permissions=SimpleNamespace(administrator=False)),
            content="discord.gg/Partner discord.gg/Play",
        )
        self.fetch.side_effect = [invite(2), invite(3, discord.InviteTarget.embedded_application), invite(1), invite(4)]
        with (
            patch.object(automod, "get_server_config", return_value=settings),
            patch.object(automod, "do_action_str", new_callable=AsyncMock) as action,
            patch.object(automod, "log") as log,
        ):
            await cog._on_message_impl(message)
            self.fetch.assert_not_awaited()
            message.channel.id = 11
            await cog._on_message_impl(message)
            action.assert_not_awaited()
            message.content += " discord.gg/Home discord.gg/Other"
            await cog._on_message_impl(message)
            action.assert_awaited_once_with("delete", guild=message.guild, user=message.author, message=message)
            self.assertIn("codes: Home, Other)", log.call_args.args[0])


class InviteSettingsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.interaction = SimpleNamespace(guild=SimpleNamespace(id=1), response=AsyncMock())
        self.settings = {"anti_invite_link": {"enabled": True, "allowed_server_ids": [2]}}
        self.enterContext(patch.object(automod, "get_server_config", return_value=self.settings))
        self.save = self.enterContext(patch.object(automod, "set_server_config"))

    async def configure(self, key, value):
        await automod.AutoModerate.set_automod_setting.callback(
            automod.AutoModerate(MagicMock()), self.interaction, f"anti_invite_link-{key}", value,
        )

    async def test_slash_command_replaces_deduplicates_and_clears(self):
        await self.configure("allowed_server_ids", "123，456 123\n789")
        self.save.assert_called_once_with(1, "automod", self.settings)
        self.assertEqual(self.settings["anti_invite_link"]["allowed_server_ids"], [123, 456, 789])
        await self.configure("allow_activity_invites", "on")
        self.assertIs(self.settings["anti_invite_link"]["allow_activity_invites"], True)
        await self.configure("allowed_server_ids", "clear")
        self.assertEqual(self.settings["anti_invite_link"]["allowed_server_ids"], [])

    async def test_invalid_input_does_not_replace_the_list(self):
        too_many_ids = ",".join(str(10**17 + index) for index in range(220))
        for invalid in ("3,discord.gg/456", "<#123>", "-2", "0", str(2**64), "9" * 5000, too_many_ids):
            await self.configure("allowed_server_ids", invalid)
        await self.configure("allow_activity_invites", "maybe")
        self.save.assert_not_called()
        self.assertEqual(self.settings["anti_invite_link"]["allowed_server_ids"], [2])
        self.assertEqual(parse_allowed_server_ids(["x3", 4, None], strict=False), [4])

    async def test_quick_setup_modal_loads_and_saves_server_ids(self):
        field = next(f for f in gs.automod_feature_map()["anti_invite_link"]["fields"] if f["key"] == "allowed_server_ids")
        session = gs.GettingStartedSession(self.interaction.guild, owner_id=100)
        view = gs.AutoModerateFieldView(session, "AutoModerate", "anti_invite_link", field)
        view.save_value = AsyncMock()
        with patch.object(gs, "get_server_config", return_value=self.settings):
            await view.edit(self.interaction)
        modal = self.interaction.response.send_modal.await_args.args[0]
        self.assertIsInstance(modal, AllowedServerIdsModal)
        self.assertEqual(modal.server_ids.default, "2")
        modal.server_ids._value = "invalid"
        await modal.on_submit(self.interaction)
        view.save_value.assert_not_awaited()
        modal.server_ids._value = "4,5"
        await modal.on_submit(self.interaction)
        view.save_value.assert_awaited_once_with(self.interaction, [4, 5])

    async def test_fallback_wizard_saves_typed_values(self):
        view = automod.QuickSetupView(guild_id=1)
        self.interaction.data = {"values": ["anti_invite_link"]}
        await view._on_feature_select(self.interaction)
        self.assertEqual(view.config["allowed_server_ids"], [2])
        self.interaction.data = {"values": ["allow_activity_invites"]}
        await view._on_invite_flags_select(self.interaction)
        await view._set_allowed_servers(self.interaction, [3, 4])
        view.config["action"] = "delete"
        await view._on_finish(self.interaction)
        saved = self.save.call_args.args[2]["anti_invite_link"]
        self.assertEqual(saved["allowed_server_ids"], [3, 4])
        self.assertIs(saved["allow_activity_invites"], True)
        self.assertIs(saved["allow_current_server"], False)


if __name__ == "__main__":
    unittest.main()
