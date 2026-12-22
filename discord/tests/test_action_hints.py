import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord


DISCORD_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DISCORD_DIR))

import Moderate
import globalenv

_original_modules = list(globalenv.modules)
globalenv.modules[:] = ["Website"]
try:
    import GuildPanel
finally:
    globalenv.modules[:] = _original_modules

from AutoModerate import action_value_autocomplete


class ActionTimeParsingTests(unittest.TestCase):
    def test_time_parser_supports_compound_and_chinese_units(self):
        self.assertEqual(Moderate.timestr_to_seconds("1d12h"), 129600)
        self.assertEqual(Moderate.timestr_to_seconds("10分鐘"), 600)
        self.assertEqual(Moderate.timestr_to_seconds("2小時"), 7200)
        self.assertEqual(Moderate.timestr_to_seconds("300"), 300)
        self.assertEqual(Moderate.timestr_to_seconds("not-a-time"), 0)


class ActionAnalysisTests(unittest.TestCase):
    def test_bare_number_suggests_mute_minutes(self):
        analysis = Moderate.analyze_action_string("300")
        self.assertTrue(analysis["valid"])
        self.assertTrue(analysis["requires_confirmation"])
        self.assertEqual(analysis["normalized"], "mute 300m")
        self.assertIn("禁言 300 分鐘", analysis["confirmation"])
        self.assertIn("禁言 5 小時", analysis["preview"][0])

    def test_mute_without_unit_requires_confirmation(self):
        analysis = Moderate.analyze_action_string("mute 90 刷頻")
        self.assertTrue(analysis["requires_confirmation"])
        self.assertEqual(analysis["normalized"], "mute 90m 刷頻")

    def test_to_is_a_timeout_alias(self):
        analysis = Moderate.analyze_action_string("to 15m 刷頻")
        self.assertTrue(analysis["valid"])
        self.assertFalse(analysis["requires_confirmation"])
        self.assertIn("禁言 15 分鐘", analysis["preview"][0])
        self.assertIn("to", Moderate.BUILTIN_ACTIONS)

    def test_to_without_unit_uses_the_same_confirmation(self):
        analysis = Moderate.analyze_action_string("to 90 刷頻")
        self.assertTrue(analysis["requires_confirmation"])
        self.assertEqual(analysis["normalized"], "to 90m 刷頻")

    def test_explicit_multi_action_returns_preview(self):
        analysis = Moderate.analyze_action_string(
            "mute 30m 刷頻, delete {user} 請勿刷頻, smm"
        )
        self.assertTrue(analysis["valid"])
        self.assertFalse(analysis["requires_confirmation"])
        self.assertEqual(len(analysis["preview"]), 3)
        self.assertIn("禁言 30 分鐘", analysis["preview"][0])

    def test_unknown_action_is_rejected(self):
        analysis = Moderate.analyze_action_string("explode 10m")
        self.assertFalse(analysis["valid"])
        self.assertIn("不支援的動作", analysis["error"])

    def test_ban_with_reason_but_missing_delete_window_is_rejected(self):
        analysis = Moderate.analyze_action_string("ban 7d 違規")
        self.assertFalse(analysis["valid"])
        self.assertIn("刪除訊息時長", analysis["error"])
        self.assertIn("ban 7d 0 違規", analysis["error"])

    def test_timeout_over_discord_limit_is_rejected(self):
        analysis = Moderate.analyze_action_string("mute 29d")
        self.assertFalse(analysis["valid"])
        self.assertIn("28 天", analysis["error"])

    def test_custom_action_alias_is_expanded_for_preview(self):
        with patch.object(
            Moderate,
            "_load_custom_action_strings",
            return_value={"spam": "to 10m 刷頻, delete"},
        ):
            analysis = Moderate.analyze_action_string("spam", guild_id=1)
        self.assertTrue(analysis["valid"])
        self.assertEqual(len(analysis["preview"]), 2)
        self.assertEqual(analysis["normalized"], "spam")

    def test_custom_action_alias_supports_required_and_fallback_arguments(self):
        custom_actions = {"spam": "mute {1:10m} {2:洗版}, smm"}
        analysis = Moderate.analyze_action_string(
            'spam 30m "重複洗版"',
            custom_actions_override=custom_actions,
        )
        self.assertTrue(analysis["valid"])
        self.assertEqual(len(analysis["preview"]), 2)
        self.assertIn("禁言 30 分鐘", analysis["preview"][0])
        self.assertIn("重複洗版", analysis["preview"][0])

    def test_custom_action_alias_uses_fallbacks_when_arguments_are_omitted(self):
        expanded = Moderate._expand_custom_action_aliases(
            "spam",
            {"spam": "mute {1:10m} {2:洗版}, smm"},
        )
        self.assertEqual(expanded, ["mute 10m 洗版", "smm"])

    def test_custom_action_alias_rejects_missing_and_extra_arguments(self):
        with self.assertRaisesRegex(ValueError, "缺少第 1 個必要參數"):
            Moderate._expand_custom_action_aliases("spam", {"spam": "mute {1}"})
        with self.assertRaisesRegex(ValueError, "最多接受 1 個參數"):
            Moderate._expand_custom_action_aliases("spam 10m extra", {"spam": "mute {1}"})

    def test_custom_action_alias_rejects_non_contiguous_parameters(self):
        with self.assertRaisesRegex(ValueError, "連續編號"):
            Moderate._custom_action_argument_count("mute {2:10m}")

    def test_custom_action_alias_keeps_apostrophes_as_plain_text(self):
        expanded = Moderate._expand_custom_action_aliases(
            "spam 10m don't",
            {"spam": "mute {1} {2}"},
        )
        self.assertEqual(expanded, ["mute 10m don't"])

    def test_custom_action_alias_rejects_malformed_or_out_of_range_placeholders(self):
        with self.assertRaisesRegex(ValueError, "只支援"):
            Moderate._custom_action_argument_count("mute {1:")
        with self.assertRaisesRegex(ValueError, "只支援"):
            Moderate._custom_action_argument_count("mute {10}")

    def test_parameterized_alias_can_call_another_alias(self):
        expanded = Moderate._expand_custom_action_aliases(
            'outer "重複 洗版"',
            {
                "outer": "inner 30m {1}",
                "inner": "mute {1} {2}",
            },
        )
        self.assertEqual(expanded, ["mute 30m 重複 洗版"])

    def test_custom_action_alias_rejects_cycles_and_more_than_five_actions(self):
        with self.assertRaisesRegex(ValueError, "循環引用"):
            Moderate._expand_custom_action_aliases(
                "first",
                {"first": "second", "second": "first"},
            )
        analysis = Moderate.analyze_action_string(
            "bulk",
            custom_actions_override={
                "bulk": "warn 1, warn 2, warn 3, warn 4, warn 5, warn 6",
            },
        )
        self.assertFalse(analysis["valid"])
        self.assertIn("5 個動作", analysis["error"])

    def test_saved_preview_no_longer_repeats_confirmation_question(self):
        analysis = Moderate.analyze_action_string("300")
        embed = Moderate.build_action_preview_embed(analysis, saved=True)
        self.assertEqual(embed.description, "設定已儲存。")


class ActionAutocompleteTests(unittest.IsolatedAsyncioTestCase):
    async def test_numeric_action_autocomplete_suggests_mute_minutes(self):
        interaction = SimpleNamespace(namespace=SimpleNamespace(setting="anti_spam-action"))
        choices = await action_value_autocomplete(interaction, "300")
        self.assertGreater(len(choices), 0)
        self.assertEqual(choices[0].value, "mute 300m")
        self.assertIn("300 分鐘", choices[0].name)

    async def test_non_action_setting_has_no_action_suggestions(self):
        interaction = SimpleNamespace(namespace=SimpleNamespace(setting="anti_spam-time_window"))
        self.assertEqual(await action_value_autocomplete(interaction, "300"), [])

    async def test_shared_autocomplete_suggests_normalized_timeout(self):
        choices = await Moderate.action_input_autocomplete(None, "300")
        self.assertEqual(choices[0].value, "mute 300m")

    async def test_to_alias_is_discoverable(self):
        choices = await Moderate.action_input_autocomplete(None, "to")
        self.assertIn("to 10m 違規", {choice.value for choice in choices})


class ActionExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_to_alias_executes_as_timeout(self):
        logs = await Moderate.do_action_str("to 15m 刷頻")
        self.assertIn("持續秒數: 900秒", logs[0])

    async def test_custom_action_can_expand_to_timeout_alias(self):
        with patch.object(
            Moderate,
            "_load_custom_action_strings",
            return_value={"spam": "to 10m 刷頻, delete"},
        ):
            logs = await Moderate.do_action_str("spam")
        self.assertIn("持續秒數: 600秒", logs[0])
        self.assertEqual(logs[1], "刪除訊息")

    async def test_all_actions_are_validated_before_any_side_effect(self):
        message = SimpleNamespace(reply=AsyncMock(), channel=SimpleNamespace(send=AsyncMock()))
        logs = await Moderate.do_action_str("warn hi, explode", message=message)
        self.assertIn("錯誤", logs[0])
        message.reply.assert_not_awaited()
        message.channel.send.assert_not_awaited()

    async def test_return_status_is_opt_in_and_reports_success(self):
        legacy = await Moderate.do_action_str("kick test")
        logs, status = await Moderate.do_action_str("kick test", return_status=True)
        self.assertIsInstance(legacy, list)
        self.assertEqual(logs, legacy)
        self.assertEqual(status, "success")

    async def test_return_status_marks_permission_skip_unsuccessful(self):
        guild = SimpleNamespace(id=1)
        user = SimpleNamespace(id=2)
        with patch.object(Moderate, "_bot_action_check", return_value=(False, "missing permission")):
            logs, status = await Moderate.do_action_str(
                "kick test",
                guild=guild,
                user=user,
                return_status=True,
            )
        self.assertEqual(status, "skipped")
        self.assertIn("missing permission", logs[0])

    async def test_return_status_marks_unsent_moderation_announcement_unsuccessful(self):
        guild = SimpleNamespace(id=1, get_channel=lambda _channel_id: None)
        user = SimpleNamespace(id=2)
        moderator = SimpleNamespace(id=3)
        with patch.object(Moderate, "get_server_config", return_value=None):
            logs, status = await Moderate.do_action_str(
                "smm",
                guild=guild,
                user=user,
                moderator=moderator,
                return_status=True,
            )
        self.assertEqual(status, "failed")
        self.assertIn("未成功", logs[0])


class ActionConfirmationViewTests(unittest.IsolatedAsyncioTestCase):
    async def test_confirmation_is_bound_to_original_user(self):
        analysis = Moderate.analyze_action_string("300")
        callback = AsyncMock()
        view = Moderate.ActionConfirmationView(10, analysis, callback)
        interaction = SimpleNamespace(
            user=SimpleNamespace(id=11),
            response=SimpleNamespace(send_message=AsyncMock()),
        )

        self.assertFalse(await view.interaction_check(interaction))
        interaction.response.send_message.assert_awaited_once()
        callback.assert_not_awaited()


class GuildPanelActionValidationTests(unittest.TestCase):
    def _post_settings(self, action, feature="anti_spam"):
        schema = {
            "AutoModerate": {
                "settings": [
                    {"database_key": "automod", "type": "automod_config"},
                ],
            },
        }
        route = GuildPanel.api_set_settings
        while hasattr(route, "__wrapped__"):
            route = route.__wrapped__

        payload = {
            "module": "AutoModerate",
            "key": "automod",
            "value": {feature: {"enabled": True, "action": action}},
        }
        with GuildPanel.app.test_request_context(json=payload):
            with patch.dict(GuildPanel.settings, schema, clear=True):
                with patch.object(GuildPanel, "set_server_config") as save:
                    result = route("1")
        return result, save

    def test_numeric_shorthand_is_rejected_until_confirmed(self):
        (response, status), save = self._post_settings("300")
        self.assertEqual(status, 400)
        self.assertIn("禁言 300 分鐘", response.get_json()["error"])
        save.assert_not_called()

    def test_invalid_action_is_not_saved(self):
        (response, status), save = self._post_settings("explode 10m")
        self.assertEqual(status, 400)
        self.assertIn("動作指令無效", response.get_json()["error"])
        save.assert_not_called()

    def test_explicit_action_is_saved(self):
        response, save = self._post_settings("mute 10m 違規")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["success"])
        save.assert_called_once()

    def test_flagged_user_rejects_message_dependent_action(self):
        (response, status), save = self._post_settings("warn hi", feature="flagged_user")
        self.assertEqual(status, 400)
        self.assertIn("`warn`", response.get_json()["error"])
        save.assert_not_called()

    def _post_member_join_setting(self, action):
        schema = {
            "HackedDetector": {
                "settings": [
                    {
                        "database_key": "hacked_join_detection_action",
                        "type": "string",
                        "default": "mute 28d default",
                        "action_context": "member_join",
                    },
                ],
            },
        }
        route = GuildPanel.api_set_settings
        while hasattr(route, "__wrapped__"):
            route = route.__wrapped__
        payload = {
            "module": "HackedDetector",
            "key": "hacked_join_detection_action",
            "value": action,
        }
        with GuildPanel.app.test_request_context(json=payload):
            with (
                patch.dict(GuildPanel.settings, schema, clear=True),
                patch.object(GuildPanel, "set_server_config", return_value=True) as save,
            ):
                result = route("1")
        return result, save

    def test_member_join_setting_rejects_message_dependent_action(self):
        (response, status), save = self._post_member_join_setting("delete")
        self.assertEqual(status, 400)
        self.assertIn("`delete`", response.get_json()["error"])
        save.assert_not_called()

    def test_member_join_setting_requires_shorthand_confirmation(self):
        (response, status), save = self._post_member_join_setting("300")
        self.assertEqual(status, 400)
        self.assertIn("300", response.get_json()["error"])
        save.assert_not_called()

    def test_member_join_setting_blank_restores_default(self):
        response, save = self._post_member_join_setting("  ")
        self.assertEqual(response.status_code, 200)
        save.assert_called_once_with(1, "hacked_join_detection_action", None)

    def test_member_join_setting_saves_normalized_action(self):
        response, save = self._post_member_join_setting("to 2h reason")
        self.assertEqual(response.status_code, 200)
        save.assert_called_once_with(1, "hacked_join_detection_action", "to 2h reason")

    def test_member_join_preview_context_rejects_message_action(self):
        route = GuildPanel.api_action_preview
        while hasattr(route, "__wrapped__"):
            route = route.__wrapped__
        with GuildPanel.app.test_request_context(json={"action": "warn hi", "context": "member_join"}):
            response = route("1")
        self.assertFalse(response.get_json()["valid"])
        self.assertIn("`warn`", response.get_json()["error"])


class GuildPanelCompoundSettingsTests(unittest.TestCase):
    def test_moderation_announcement_schema_round_trip(self):
        value = {
            "template": "通知 {user}{embedtitle:裁判字號 {case_id}}",
            "case_id_format": "CASE-{year}-{sequence:04d}",
        }
        coerced = GuildPanel._coerce(
            value,
            "moderation_announcement_config",
            guild_id=1,
        )
        serialized = GuildPanel._serialize(
            coerced,
            "moderation_announcement_config",
            guild_id=1,
        )
        self.assertEqual(serialized, value)

    def test_moderation_announcement_preview_api_returns_rendered_payload(self):
        route = GuildPanel.api_moderation_announcement_preview
        while hasattr(route, "__wrapped__"):
            route = route.__wrapped__

        guild = SimpleNamespace(id=1)
        embed = discord.Embed(title="預覽")
        preview = AsyncMock(return_value=("通知", embed, "CASE-2026-0001"))
        payload = {
            "template": "通知{embedtitle:預覽}",
            "case_id_format": "CASE-{year}-{sequence:04d}",
        }
        with GuildPanel.app.test_request_context(json=payload):
            with (
                patch.object(GuildPanel.bot, "get_guild", return_value=guild),
                patch.object(Moderate, "preview_moderation_announcement", new=preview),
            ):
                response = route("1")

        body = response.get_json()
        self.assertTrue(body["success"])
        self.assertEqual(body["content"], "通知")
        self.assertEqual(body["embed"]["title"], "預覽")
        self.assertEqual(body["case_id"], "CASE-2026-0001")
        preview.assert_awaited_once()

    def test_panel_coroutine_falls_back_when_bot_loop_is_a_sentinel(self):
        async def sample():
            return "ok"

        with patch.object(GuildPanel, "bot", SimpleNamespace(loop=SimpleNamespace())):
            self.assertEqual(GuildPanel._run_panel_coroutine(sample()), "ok")

    def test_automod_panel_reads_legacy_flagged_channel_as_new_config(self):
        schema = {
            "AutoModerate": {
                "settings": [
                    {"database_key": "automod", "type": "automod_config", "default": {}},
                ],
            },
        }
        route = GuildPanel.api_get_settings
        while hasattr(route, "__wrapped__"):
            route = route.__wrapped__

        def get_config(_guild_id, key, default=None):
            if key == "automod":
                return {}
            if key == "flagged_user_onjoin_channel":
                return 555
            return default

        with GuildPanel.app.test_request_context():
            with (
                patch.dict(GuildPanel.settings, schema, clear=True),
                patch.object(GuildPanel, "get_server_config", side_effect=get_config),
            ):
                response = route("1")
        flagged = response.get_json()["AutoModerate"]["automod"]["flagged_user"]
        self.assertTrue(flagged["enabled"])
        self.assertEqual(flagged["log_channel"], "555")
        self.assertEqual(flagged["action"], "")

    def test_automod_flagged_user_coercion_validates_selects(self):
        value = {"flagged_user": {"enabled": True, "action_source": "both", "local_match_mode": "active"}}
        result = GuildPanel._coerce(value, "automod_config", guild_id=1)
        self.assertEqual(result["flagged_user"]["action_source"], "both")
        with self.assertRaisesRegex(ValueError, "action_source"):
            GuildPanel._coerce(
                {"flagged_user": {"enabled": True, "action_source": "invalid"}},
                "automod_config",
                guild_id=1,
            )

    def test_automod_flagged_user_schema_round_trip_keeps_empty_action(self):
        value = {
            "flagged_user": {
                "enabled": True,
                "log_channel": "123",
                "action": "",
                "action_source": "api",
                "local_match_mode": "history",
            },
        }
        coerced = GuildPanel._coerce(value, "automod_config", guild_id=1)
        serialized = GuildPanel._serialize(coerced, "automod_config", guild_id=1)
        self.assertEqual(serialized["flagged_user"], value["flagged_user"])

    def test_webverify_schema_serializes_country_aliases_and_relation_blacklist(self):
        relation_id = "12345678-1234-5678-1234-567812345678"
        value = {
            "webverify_country_alert": {
                "enabled": False,
                "mode": "allowlist",
                "countries": ["tw", "TW"],
                "channel_id": "123",
            },
            "relation_blacklist": {
                "enabled": False,
                "relation_ids": [relation_id, relation_id.upper()],
                "action": "kick test",
                "channel_id": "456",
            },
        }
        serialized = GuildPanel._serialize(value, "webverify_config", guild_id=1)
        self.assertEqual(serialized["webverify_country_alert"]["mode"], "whitelist")
        self.assertEqual(serialized["webverify_country_alert"]["countries"], ["TW"])
        self.assertEqual(serialized["relation_blacklist"]["relation_ids"], [relation_id])
        self.assertEqual(serialized["relation_blacklist"]["channel_id"], "456")

    def test_webverify_relation_blacklist_uses_member_join_action_and_channel_validation(self):
        relation_id = "12345678-1234-5678-1234-567812345678"
        permissions = SimpleNamespace(view_channel=True, send_messages=True, embed_links=True)
        channel = SimpleNamespace(permissions_for=lambda _member: permissions)
        guild = SimpleNamespace(me=object(), get_channel=lambda channel_id: channel if channel_id == 456 else None)
        value = {
            "relation_blacklist": {
                "enabled": True,
                "relation_ids": [relation_id],
                "action": "kick test",
                "channel_id": "456",
            },
        }
        analysis = {"valid": True, "requires_confirmation": False, "normalized": "kick test"}
        with (
            patch.object(GuildPanel, "_normalize_webverify_relation_ids", return_value=[relation_id]),
            patch.object(GuildPanel.bot, "get_guild", return_value=guild),
            patch.object(Moderate, "analyze_member_join_action", return_value=analysis) as analyzer,
        ):
            coerced = GuildPanel._coerce(value, "webverify_config", guild_id=1)
        self.assertTrue(coerced["relation_blacklist"]["enabled"])
        self.assertEqual(coerced["relation_blacklist"]["action"], "kick test")
        analyzer.assert_called_once_with("kick test", 1)

        permissions.embed_links = False
        with (
            patch.object(GuildPanel, "_normalize_webverify_relation_ids", return_value=[relation_id]),
            patch.object(GuildPanel.bot, "get_guild", return_value=guild),
            patch.object(Moderate, "analyze_member_join_action", return_value=analysis),
        ):
            with self.assertRaisesRegex(ValueError, "權限"):
                GuildPanel._coerce(value, "webverify_config", guild_id=1)

    def test_webverify_config_trigger_clears_history_for_removed_ids_only(self):
        kept = "12345678-1234-5678-1234-567812345678"
        removed = "87654321-4321-8765-4321-876543218765"
        previous = {"relation_blacklist": {"relation_ids": [kept, removed]}}
        current = {"relation_blacklist": {"relation_ids": [kept]}}
        connection = MagicMock()
        context = MagicMock()
        context.__enter__.return_value = connection
        context.__exit__.return_value = False
        with patch.object(GuildPanel, "get_db_connection", return_value=context):
            GuildPanel._webverify_config_trigger(10, current, previous)
        connection.executemany.assert_called_once_with(
            "DELETE FROM webverify_relation_action_history WHERE guild_id = ? AND relation_id = ?",
            [(10, removed)],
        )
        connection.commit.assert_called_once()

    def test_registry_includes_fixlink_and_antibeast(self):
        with (
            patch.object(GuildPanel, "modules", ["FixLink", "AntiBeast"]),
            patch.dict(GuildPanel.settings, {}, clear=True),
        ):
            GuildPanel._register_all()
            self.assertEqual(
                GuildPanel.settings["FixLink"]["settings"][0]["type"],
                "fixlink_config",
            )
            self.assertEqual(
                GuildPanel.settings["AntiBeast"]["settings"][0]["type"],
                "antibeast_config",
            )
            self.assertTrue(
                callable(GuildPanel.settings["AntiBeast"]["settings"][0]["trigger"])
            )

    def test_registry_marks_webverify_trigger_as_previous_value_aware(self):
        with (
            patch.object(GuildPanel, "modules", ["ServerWebVerify"]),
            patch.dict(GuildPanel.settings, {}, clear=True),
        ):
            GuildPanel._register_all()
            setting = GuildPanel.settings["ServerWebVerify"]["settings"][0]
            self.assertIs(setting["trigger"], GuildPanel._webverify_config_trigger)
            self.assertTrue(setting["trigger_with_previous"])

    def test_stickymessage_schema_round_trip_and_channel_validation(self):
        value = {
            "quiet_seconds": 15,
            "min_interval_seconds": 60,
            "entries": [{
                "channel_id": "123",
                "content": "hello",
                "allow_mentions": True,
            }],
        }
        channel = MagicMock(spec=discord.TextChannel)
        channel.type = discord.ChannelType.text
        guild = SimpleNamespace(get_channel=lambda channel_id: channel if channel_id == 123 else None)
        with patch.object(GuildPanel.bot, "get_guild", return_value=guild):
            coerced = GuildPanel._coerce(value, "stickymessage_config", guild_id=1)
        serialized = GuildPanel._serialize(coerced, "stickymessage_config", guild_id=1)
        self.assertEqual(serialized, value)

        with patch.object(GuildPanel.bot, "get_guild", return_value=SimpleNamespace(get_channel=lambda channel_id: None)):
            with self.assertRaisesRegex(ValueError, "不是這個伺服器"):
                GuildPanel._coerce(value, "stickymessage_config", guild_id=1)

    def test_fixlink_coercion_uses_canonical_custom_platform_validation(self):
        value = {
            "enabled": True,
            "remove_tracker": True,
            "webhook_mode": False,
            "webhook_only_with_tracker": False,
            "disabled_platforms": ["Twitter"],
            "preferred_fixers": {"Threads": "FixEmbed"},
            "custom_platforms": [{
                "name": "Example",
                "origins": ["example.com"],
                "path_prefixes": ["/post/"],
                "keep_query_keys": ["id"],
                "fixer": {
                    "name": "ExampleFix",
                    "endpoint": "https://fix.example.com/embed",
                    "source_param": "url",
                    "static_query": {"v": "1"},
                },
            }],
        }
        result = GuildPanel._coerce_fixlink_config(value)
        self.assertTrue(result["enabled"])
        self.assertEqual(result["preferred_fixers"]["Threads"], "FixEmbed")
        self.assertEqual(result["custom_platforms"][0]["origins"], ["example.com"])

    def test_fixlink_rejects_builtin_origin_in_custom_platform(self):
        value = {
            "custom_platforms": [{
                "name": "Fake Threads",
                "origins": ["threads.com"],
                "path_prefixes": ["/post/"],
                "fixer": {
                    "name": "ExampleFix",
                    "endpoint": "https://fix.example.com/embed",
                    "source_param": "url",
                },
            }],
        }
        with self.assertRaisesRegex(ValueError, "內建平台"):
            GuildPanel._coerce_fixlink_config(value)

    def test_fixlink_rejects_more_than_ten_custom_platforms(self):
        value = {"custom_platforms": [{} for _ in range(11)]}
        with self.assertRaisesRegex(ValueError, "最多 10"):
            GuildPanel._coerce_fixlink_config(value)

    def test_antibeast_coercion_preserves_internal_state_and_normalizes_action(self):
        current = {"rule_id": 123, "everyone_mention_before": True}
        value = {
            "enabled": True,
            "bypass_roles": ["10", 10, "20"],
            "kick": {
                "enabled": True,
                "threshold": 3,
                "time_window": 30,
                "action": "to 10m 刷頻",
                "only_everyone_here": True,
            },
        }
        with patch.object(GuildPanel, "get_server_config", return_value=current):
            result = GuildPanel._coerce_antibeast_config(value, guild_id=1)
        self.assertEqual(result["bypass_roles"], [10, 20])
        self.assertEqual(result["rule_id"], 123)
        self.assertTrue(result["everyone_mention_before"])
        self.assertEqual(result["kick"]["action"], "to 10m 刷頻")

    def test_antibeast_numeric_shorthand_requires_confirmation(self):
        value = {
            "enabled": False,
            "bypass_roles": [],
            "kick": {
                "enabled": True,
                "threshold": 2,
                "time_window": 10,
                "action": "300",
            },
        }
        with patch.object(GuildPanel, "get_server_config", return_value={}):
            with self.assertRaisesRegex(ValueError, "禁言 300 分鐘"):
                GuildPanel._coerce_antibeast_config(value, guild_id=1)


class GuildPanelAntiBeastTriggerTests(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_uninitialized_config_does_not_change_guild_state(self):
        cog = SimpleNamespace(
            _guild_lock=lambda _: asyncio.Lock(),
            _save_sync_fields=MagicMock(),
            _get_config=lambda guild_id: {
                "enabled": False,
                "rule_id": None,
                "everyone_mention_before": None,
            },
            _apply_state=AsyncMock(),
        )
        guild = SimpleNamespace(id=1)
        with (
            patch.object(GuildPanel.bot, "get_cog", return_value=cog),
            patch.object(GuildPanel.bot, "get_guild", return_value=guild),
        ):
            await GuildPanel._apply_antibeast_panel_config(1, {})
        cog._apply_state.assert_not_awaited()
        cog._save_sync_fields.assert_called_once()

    async def test_enabled_config_applies_runtime_state(self):
        config = {
            "enabled": True,
            "rule_id": None,
            "everyone_mention_before": None,
        }
        lock = asyncio.Lock()
        cog = SimpleNamespace(
            _guild_lock=lambda _: lock,
            _save_sync_fields=MagicMock(side_effect=lambda *_: self.assertTrue(lock.locked())),
            _get_config=lambda guild_id: config,
            _apply_state=AsyncMock(),
        )
        guild = SimpleNamespace(id=1)
        with (
            patch.object(GuildPanel.bot, "get_cog", return_value=cog),
            patch.object(GuildPanel.bot, "get_guild", return_value=guild),
        ):
            await GuildPanel._apply_antibeast_panel_config(1, config)
        cog._save_sync_fields.assert_called_once_with(1, config)
        self.assertFalse(lock.locked())
        cog._apply_state.assert_awaited_once_with(
            guild,
            config,
            enabled=True,
            reason="AntiBeast updated from server settings panel",
        )


if __name__ == "__main__":
    unittest.main()
