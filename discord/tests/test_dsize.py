import sys
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch


DISCORD_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DISCORD_DIR))

import globalenv


owner_tools_added = "OwnerTools" not in globalenv.modules
previous_owner_tools = sys.modules.get("OwnerTools")
if owner_tools_added:
    globalenv.modules.append("OwnerTools")
sys.modules["OwnerTools"] = types.SimpleNamespace(
    is_owner=lambda: (lambda function: function),
)
try:
    import dsize
finally:
    if owner_tools_added:
        globalenv.modules.remove("OwnerTools")
    if previous_owner_tools is None:
        sys.modules.pop("OwnerTools", None)
    else:
        sys.modules["OwnerTools"] = previous_owner_tools


class FakeResponse:
    def __init__(self):
        self.modal = None
        self.messages = []

    async def send_modal(self, modal):
        self.modal = modal

    async def send_message(self, **kwargs):
        self.messages.append(kwargs)


class FakeInteraction:
    def __init__(self):
        self.user = types.SimpleNamespace(id=7, display_name="Operator")
        self.guild = types.SimpleNamespace(id=123, name="Guild")
        self.guild_id = self.guild.id
        self.response = FakeResponse()
        self.edits = []

    async def edit_original_response(self, **kwargs):
        payload = dict(kwargs)
        if payload.get("embed") is not None:
            payload["embed"] = payload["embed"].to_dict()
        self.edits.append(payload)


class DSizeBoundaryTests(unittest.IsolatedAsyncioTestCase):
    def test_legacy_invalid_settings_are_safe_and_zero_drop_is_valid(self):
        for key, invalid, default in (
            ("dsize_max", None, 30),
            ("dsize_max", -10, 30),
            ("dsize_surgery_percent", 120, 10),
            ("dsize_surgery_max", 0, 10),
            ("dsize_drop_item_chance", "invalid", 5),
            ("dsize_drop_item_chance", 0, 0),
        ):
            with self.subTest(key=key, value=invalid), patch.object(dsize, "get_server_config", return_value=invalid):
                self.assertEqual(dsize._numeric_setting(123, key), default)

    async def test_minimum_size_side_effect_completes_before_daily_use_is_consumed(self):
        today = datetime.now(timezone(timedelta(hours=8))).date()
        interaction = FakeInteraction()
        data = {(123, 7, "dsize_anti_surgery"): today}

        def read(gid, uid, key, default=None):
            return data.get((gid, uid, key), default)

        def write(gid, uid, key, value):
            data[gid, uid, key] = value

        with (
            patch.object(dsize, "get_server_config", return_value=1),
            patch.object(dsize, "get_user_data", side_effect=read),
            patch.object(dsize, "set_user_data", side_effect=write),
            patch.object(dsize, "interaction_uses_guild_scope", return_value=True),
            patch.object(dsize, "process_checkin", return_value=(False, 1, False, None, 0)),
            patch.object(dsize, "percent_random", return_value=False),
            patch.object(dsize, "log"),
        ):
            with patch.object(dsize.random, "randint", side_effect=ValueError("fixture")), self.assertRaises(ValueError):
                await dsize.dsize.callback(interaction)
            self.assertNotIn((123, 7, "last_dsize"), data)
            await dsize.dsize.callback(interaction)
        self.assertEqual(data[123, 7, "last_dsize"], today)
        self.assertEqual(data[123, 7, "last_dsize_size"], -1)
        self.assertEqual(data[0, 7, "dsize_statistics"]["total_uses"], 1)
        self.assertEqual(interaction.response.messages[0]["embed"].fields[0].name, "-1 cm")

    async def test_minimum_size_battle_with_both_side_effects_finishes_once(self):
        today = datetime.now(timezone(timedelta(hours=8))).date()
        challenger = FakeInteraction()
        challenger.user.name = "challenger"
        challenger.response = AsyncMock()
        opponent = types.SimpleNamespace(id=9, bot=False, display_name="Other", mention="<@9>")
        challenger.guild.get_member = lambda _: opponent
        message = types.SimpleNamespace(edit=AsyncMock())
        accept = types.SimpleNamespace(
            guild=challenger.guild, user=opponent, response=AsyncMock(), followup=AsyncMock(),
            edit_original_response=AsyncMock(), original_response=AsyncMock(return_value=message),
        )
        accept.response.is_done = lambda: True
        data = {(123, uid, "dsize_anti_surgery"): today for uid in (7, 9)}
        with (
            patch.object(dsize, "user_using_dsize_battle", set()) as busy,
            patch.object(dsize, "get_server_config", return_value=1),
            patch.object(dsize, "get_user_data", side_effect=lambda g, u, k, d=None: data.get((g, u, k), d)),
            patch.object(dsize, "set_user_data", side_effect=lambda g, u, k, v: data.__setitem__((g, u, k), v)),
            patch.object(dsize, "interaction_uses_guild_scope", return_value=True),
            patch.object(dsize, "process_checkin", return_value=(False, 1, False, None, 0)),
            patch.object(dsize, "log"),
        ):
            await dsize.dsize_battle(challenger, opponent)
            view = challenger.response.send_message.await_args.kwargs["view"]
            await view.confirm.callback(accept)
            await view.confirm.callback(accept)
            self.assertFalse(busy)
        accept.followup.send.assert_not_awaited()
        message.edit.assert_awaited_once()
        for uid in (7, 9):
            self.assertEqual(data[123, uid, "last_dsize_size"], -1)
            self.assertEqual(data[123, uid, "dsize_history"][-1]["size"], -1)
            self.assertEqual(data[0, uid, "dsize_statistics"]["total_uses"], 1)


class DSizeScalpelTests(unittest.IsolatedAsyncioTestCase):
    async def test_item_target_pickers_send_localized_titles_labels_and_placeholders(self):
        for locale in dsize.i18n.available_locales():
            for use, title in (
                (dsize.use_cloud_ruler, "measure_title"),
                (dsize.use_scalpel, "surgery_title"),
                (dsize.use_rusty_scalpel, "surgery_title"),
            ):
                with self.subTest(locale=locale, item=use.__name__), dsize.i18n.use_locale(locale):
                    interaction = FakeInteraction()
                    await use(interaction)
                    payload = interaction.response.modal.to_dict()
                    field = payload["components"][0]
                    self.assertEqual(payload["title"], dsize.t(f"dsize.modal.{title}"))
                    self.assertEqual(field["label"], dsize.t("dsize.modal.pick_user_label"))
                    self.assertEqual(field["component"]["placeholder"], dsize.t("dsize.modal.pick_user_ph"))

    async def test_scalpel_uses_same_final_size_for_record_display_and_history(self):
        today = datetime.now(timezone(timedelta(hours=8))).date()
        target = types.SimpleNamespace(
            id=42,
            display_name="Target",
            mention="<@42>",
        )
        data = {
            (123, 42, "last_dsize"): today,
            (123, 42, "last_dsize_size"): 10,
        }

        def get_user_data(guild_id, user_id, key, default=None):
            return data.get((guild_id, user_id, key), default)

        def set_user_data(guild_id, user_id, key, value):
            data[(guild_id, user_id, key)] = value

        item_system = types.SimpleNamespace(
            remove_item_from_user=AsyncMock(return_value=True),
        )
        interaction = FakeInteraction()

        with (
            patch.object(dsize, "get_user_data", side_effect=get_user_data),
            patch.object(dsize, "set_user_data", side_effect=set_user_data),
            patch.object(dsize, "get_server_config", return_value=10),
            patch.object(dsize, "ItemSystem", item_system, create=True),
            patch.object(dsize.random, "randint", return_value=3),
            patch.object(dsize.asyncio, "sleep", new=AsyncMock()),
            patch.object(dsize, "log"),
        ):
            await dsize.use_scalpel(interaction)
            modal = interaction.response.modal
            modal.target_user.component._values = [target]
            await modal.on_submit(interaction)

        self.assertEqual(data[(123, 42, "last_dsize_size")], 13)
        self.assertEqual(data[(123, 42, "dsize_history")][-1]["size"], 13)
        self.assertEqual(interaction.edits[-1]["embed"]["fields"][0]["name"], "13 cm")


class DSizeRandomAttackTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.interaction = FakeInteraction()
        self.interaction.response.defer = AsyncMock()
        self.interaction.followup = types.SimpleNamespace(send=AsyncMock())
        self.items = types.SimpleNamespace(
            get_user_items=AsyncMock(return_value=1),
            remove_item_from_user=AsyncMock(return_value=1),
            give_item_to_user=AsyncMock(),
        )
        self.enterContext(patch.object(dsize, "ItemSystem", self.items, create=True))
        self.candidates = self.enterContext(patch.object(dsize, "get_all_user_data", return_value={42: {}}))
        self.size = 10
        self.enterContext(patch.object(dsize, "get_user_data", side_effect=self.read))
        self.write = self.enterContext(patch.object(dsize, "set_user_data"))
        self.enterContext(patch.object(dsize.random, "randint", return_value=1))

    def read(self, guild_id, user_id, key, default=None):
        return self.size if key == "last_dsize_size" else default

    async def test_invalid_targets_never_consume_or_reissue_a_gift(self):
        self.candidates.return_value = {}
        await dsize.use_random_attack(self.interaction)
        self.candidates.return_value = {42: {}}
        self.size = 1
        await dsize.use_random_attack(self.interaction)
        self.items.remove_item_from_user.assert_not_awaited()
        self.items.give_item_to_user.assert_not_awaited()
        self.write.assert_not_called()

    async def test_valid_target_requires_successful_consumption(self):
        self.items.remove_item_from_user.return_value = 0
        await dsize.use_random_attack(self.interaction)
        self.items.remove_item_from_user.assert_awaited_once_with(123, 7, "random_attack", 1)
        self.write.assert_not_called()

    async def test_attack_dm_uses_recipient_locale_including_scope(self):
        self.interaction.user.name = "operator"
        target = types.SimpleNamespace(id=42, name="user", display_name="Target", send=AsyncMock())
        with (
            patch.object(dsize.bot, "get_user", return_value=target),
            patch.object(dsize.i18n, "resolve_locale", return_value="en"),
            patch.object(dsize, "log"),
            dsize.i18n.use_locale("zh-TW"),
        ):
            await dsize.use_random_attack(self.interaction)
            self.assertEqual(dsize.i18n.current_locale(), "zh-TW")
        self.assertEqual(target.send.await_args.args[0], dsize.t(
            "dsize.attack.dm", locale="en", attacker="Operator(operator)", damage=1,
            before=10, after=9, scope="Server: Guild"))


if __name__ == "__main__":
    unittest.main()
