"""安全相關修正的回歸測試。

1. 詐騙陷阱預設動作 `ban {user} 5s 12h`：{user} 落在時長位置，實際變成永久封禁且不刪訊息。
2. 日文 AntiBeast 預設處置把 DSL 的 `kick` 翻掉，處置永遠不會執行。
3. /timeout、/untimeout 預設權限誤用語音的 mute_members。
4. 子指令上的 default_permissions 會被 Discord 忽略：/language server 任何人都能用，
   WebVerify 會動到成員或讀隱私資料的指令只檢查到群組的管理伺服器。
5. /earthquake status 把內部 API 位址顯示給所有人。
6. 申訴頻道按鈕沒有權限檢查；被列入申訴黑名單後舊的申訴按鈕仍可使用。
"""
import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

DISCORD_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DISCORD_DIR))

import discord  # noqa: E402

import globalenv  # noqa: E402

_required_modules = list(globalenv.modules)
for _module_name in ("Website", "Moderate", "UtilCommands"):
    if _module_name not in _required_modules:
        _required_modules.append(_module_name)
with patch.object(globalenv, "modules", _required_modules):
    import ServerWebVerify  # noqa: E402

import AntiBeast  # noqa: E402
import AutoModerate  # noqa: E402
import Language  # noqa: E402
import Moderate  # noqa: E402
import ModerationNotify  # noqa: E402
import OXWU  # noqa: E402
import i18n  # noqa: E402

LOCALES = ("zh-TW", "en", "ja")
LEGACY_SCAMTRAP_ACTION = "delete {user} 是最後一個被封禁的帳號，不要在這裡講話！, ban {user} 5s 12h [自動封禁] 疑似被盜帳號"


def _has_permissions_check(command, **expected) -> bool:
    """執行 command 上的 checks，確認權限不足時會被擋下、足夠時會放行。"""
    if not command.checks:
        return False

    def run(permissions: discord.Permissions) -> bool:
        interaction = SimpleNamespace(permissions=permissions)
        try:
            return all(check(interaction) for check in command.checks)
        except discord.app_commands.MissingPermissions:
            return False

    return not run(discord.Permissions.none()) and run(discord.Permissions(**expected))


class ScamTrapDefaultActionTests(unittest.TestCase):
    def test_default_action_bans_briefly_and_deletes_recent_messages(self):
        for locale in LOCALES:
            for key in ("automoderate.default_action.scamtrap", "gettingstarted.automod.feature.scamtrap.field.action.default"):
                with self.subTest(locale=locale, key=key):
                    action = i18n.t(key, locale=locale)
                    self.assertNotIn("ban {user}", action)
                    with patch.object(Moderate, "t", side_effect=lambda k, **kw: f"{k}|{kw}"):
                        lines = asyncio.run(Moderate.do_action_str(action))
                    ban_line = next(line for line in lines if line.startswith("moderate.log.ban_done"))
                    self.assertIn("'duration': 5", ban_line)
                    self.assertIn("'delete_seconds': 43200", ban_line)

    def test_legacy_saved_action_is_repaired_before_running(self):
        repaired = AutoModerate.repair_legacy_scamtrap_action(LEGACY_SCAMTRAP_ACTION)
        self.assertIn(", ban 5s 12h ", repaired)
        # 警告訊息裡的 {user} 是正常語法，不能被動到
        self.assertTrue(repaired.startswith("delete {user} "))
        self.assertEqual(AutoModerate.repair_legacy_scamtrap_action("ban {user} 1d 12h x"), "ban 1d 12h x")
        custom = "mute 10m 不要洗版, warn {user} 冷靜一點"
        self.assertEqual(AutoModerate.repair_legacy_scamtrap_action(custom), custom)


class AntiBeastDefaultActionTests(unittest.TestCase):
    def test_every_locale_default_starts_with_kick(self):
        for locale in LOCALES:
            with self.subTest(locale=locale):
                self.assertTrue(AntiBeast.default_trigger_action(locale=locale).startswith("kick "))

    def test_legacy_broken_japanese_default_is_repaired(self):
        legacy = next(iter(AntiBeast._LEGACY_BROKEN_TRIGGER_ACTIONS))
        normalized = AntiBeast.AntiBeast._normalize_kick_config({"action": legacy})
        self.assertTrue(normalized["action"].startswith("kick "))
        custom = AntiBeast.AntiBeast._normalize_kick_config({"action": "mute 1h spam"})
        self.assertEqual(custom["action"], "mute 1h spam")


class CommandPermissionTests(unittest.TestCase):
    def test_timeout_commands_default_to_timeout_members(self):
        for command in (Moderate.Moderate.timeout_user, Moderate.Moderate.untimeout_user):
            with self.subTest(command=command.name):
                permissions = command.default_permissions
                self.assertTrue(permissions.moderate_members)
                self.assertFalse(permissions.mute_members)

    def test_language_server_requires_manage_guild_at_runtime(self):
        self.assertTrue(_has_permissions_check(Language.Language.set_server, manage_guild=True))

    def test_sensitive_webverify_commands_require_administrator_at_runtime(self):
        cog = ServerWebVerify.ServerWebVerify
        for name in ("check_relation", "relation_action", "manual_check_country", "force_verify", "start_force_verify", "relation_blacklist_scan"):
            with self.subTest(command=name):
                self.assertTrue(_has_permissions_check(getattr(cog, name), administrator=True))


class EarthquakeStatusTests(unittest.IsolatedAsyncioTestCase):
    async def _status_embed(self, user_id: int) -> discord.Embed:
        cog = OXWU.OXWU.__new__(OXWU.OXWU)
        cog.api_url = "http://10.0.0.5:5000"
        cog.api_key = "secret"
        cog.proxy_client = SimpleNamespace(_socket=None)
        cog.last_warning_time = None
        cog.last_report_time = None
        interaction = SimpleNamespace(
            user=SimpleNamespace(id=user_id),
            guild_id=None,
            response=SimpleNamespace(send_message=AsyncMock()),
        )
        with patch.object(OXWU, "config", side_effect=lambda key, default=None: [42] if key == "owners" else default):
            await OXWU.OXWU.check_status.callback(cog, interaction)
        return interaction.response.send_message.await_args.kwargs["embed"]

    async def test_internal_api_url_is_hidden_from_regular_users(self):
        embed = await self._status_embed(user_id=7)
        values = " ".join(field.value for field in embed.fields)
        self.assertNotIn("10.0.0.5", values)
        self.assertIn("configured", values)

    async def test_bot_owner_still_sees_internal_api_url(self):
        embed = await self._status_embed(user_id=42)
        self.assertIn("http://10.0.0.5:5000", " ".join(field.value for field in embed.fields))


class AppealButtonTests(unittest.IsolatedAsyncioTestCase):
    async def test_staff_buttons_reject_members_without_moderation_permissions(self):
        view = ModerationNotify.ResponseAppealView()
        send_message = AsyncMock()
        member = SimpleNamespace(
            permissions=discord.Permissions(send_messages=True, read_message_history=True),
            response=SimpleNamespace(send_message=send_message),
        )
        self.assertFalse(await view.interaction_check(member))
        send_message.assert_awaited_once()

        moderator = SimpleNamespace(permissions=discord.Permissions(moderate_members=True))
        self.assertTrue(await view.interaction_check(moderator))

    async def test_blacklisted_user_cannot_reopen_old_appeal_button(self):
        view = ModerationNotify.AppealView()
        send_message = AsyncMock()
        send_modal = AsyncMock()
        interaction = SimpleNamespace(
            user=SimpleNamespace(id=99),
            message=SimpleNamespace(embeds=[SimpleNamespace(fields=[SimpleNamespace(value="123")])]),
            response=SimpleNamespace(send_message=send_message, send_modal=send_modal),
        )
        guild = SimpleNamespace(get_member=lambda _uid: None)
        with (
            patch.object(ModerationNotify.bot, "get_guild", return_value=guild),
            patch.object(ModerationNotify, "get_server_config", side_effect=lambda gid, key, default=None: [99] if key == "appeal_blacklist" else default),
        ):
            await ModerationNotify.AppealView.appeal_button(view, interaction, None)
        send_modal.assert_not_awaited()
        send_message.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
