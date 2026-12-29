"""Exercise the command layer against temporary inventory and escrow tables."""

import asyncio
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch


DISCORD_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DISCORD_DIR))

import Economy as economy
import ItemSystem as items
import economy_integrity as ledger
from database import Database


class ItemLocaleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ruler = {
            "id": "cloud_ruler", "name": "雲端尺", "worth": 200,
            "name_key": "dsize.item.cloud_ruler.name", "desc_key": "dsize.item.cloud_ruler.desc",
        }
        self.enterContext(patch.object(items, "items", [self.ruler]))
        self.enterContext(patch.object(items, "log"))
        self.enterContext(patch.object(items, "get_interaction_scope_guild_id", return_value=123))
        self.enterContext(patch.object(items, "interaction_uses_guild_scope", return_value=True))
        self.interaction = InventoryCommandTests.make_interaction(1)
        self.other = InventoryCommandTests.make_interaction(2)

    async def test_global_shop_and_autocomplete_use_translated_names_but_keep_ids(self):
        with (
            patch.object(economy, "interaction_uses_server_scope", return_value=False),
            patch.object(economy, "get_user_data", return_value={"cloud_ruler": 1}),
            patch.object(items, "get_user_data", return_value={"cloud_ruler": 1}),
            patch.object(items, "get_custom_items", side_effect=AssertionError("server items in global shop")),
        ):
            for locale in items.i18n.available_locales():
                with self.subTest(locale=locale), items.i18n.use_locale(locale):
                    name = items.t("dsize.item.cloud_ruler.name")
                    for autocomplete in (items.get_user_global_items_autocomplete,
                                         economy.purchasable_items_autocomplete, economy.sellable_items_autocomplete):
                        choices = await autocomplete(self.interaction, name)
                        self.assertEqual([choice.value for choice in choices], ["cloud_ruler"])
                        self.assertIn(name, choices[0].name)
                    await economy.Economy.shop.callback(None, self.interaction)
                    result = self.interaction.response.send_message.await_args.kwargs
                    self.assertEqual(result["embed"].fields[0].name, name)
                    self.assertIn(items.t("dsize.item.cloud_ruler.desc"), result["embed"].fields[0].value)
                    option = result["view"].item_select.options[0]
                    self.assertEqual((option.label, option.value), (name, "cloud_ruler"))
                    self.assertIn(items.t("economy.currency.global"), option.description)
        self.assertEqual(self.ruler["name"], "雲端尺")

    async def test_gift_and_pickup_localize_item_for_each_recipient(self):
        with (
            items.i18n.use_locale("zh-TW"),
            patch.object(items.i18n, "resolve_locale", return_value="en"),
            patch.object(ledger, "transfer_item", return_value=1),
            patch.object(ledger, "remove_item", return_value=(1, 0)),
            patch.object(items, "get_user_items", return_value=1),
            patch.object(items, "give_item_to_user"),
        ):
            await items.ItemSystem.give_item.callback(None, self.interaction, self.other.user, "cloud_ruler")
            self.assertIn("雲端尺", self.interaction.followup.send.await_args.args[0])
            self.assertIn("Cloud ruler", self.other.user.send.await_args.args[0])
            self.assertEqual(items.i18n.current_locale(), "zh-TW")
            await items.ItemSystem.drop_item.callback(None, self.interaction, "cloud_ruler")
            view = self.interaction.response.send_message.await_args.kwargs["view"]
        with items.i18n.use_locale("en"), patch.object(items, "give_item_to_user") as give:
            await view.pick_up.callback(self.other)
            give.assert_awaited_once_with(123, 2, "cloud_ruler", 1, admin=False)
            self.assertIn("Cloud ruler", self.other.response.send_message.await_args.args[0])
        self.assertEqual(self.interaction.edit_original_response.await_args.kwargs["content"], items.t(
            "itemsystem.msg.drop_all_picked", locale="zh-TW", user="test", item="雲端尺", amount=1))

    async def test_long_custom_names_fit_choice_and_purchase_title_without_changing_id(self):
        custom = {"id": "custom_test", "name": "龍" * 100, "worth": 50}
        self.interaction.namespace = SimpleNamespace(scope="server")
        with (
            patch.object(items, "get_user_data", return_value={"custom_test": 12}),
            patch.object(items, "get_all_items_for_guild", return_value=[custom]),
        ):
            choice, = await items.get_user_items_scoped_autocomplete(self.interaction, "")
        self.assertEqual(choice.value, custom["id"])
        self.assertLessEqual(len(choice.name), 100)
        self.assertTrue(choice.name.endswith(" x12"))
        for locale in items.i18n.available_locales():
            with self.subTest(locale=locale), items.i18n.use_locale(locale):
                modal = economy.PurchaseModal(custom, "server")
                self.assertLessEqual(len(modal.title), 45)
                self.assertEqual(modal.title.replace("龍", ""), items.t(
                    "economy.shop.buy_modal_title", item="…"))
                self.assertEqual(modal.item["name"], "龍" * 100)


class InventoryCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Database(str(Path(temp) / "items.db"))
        for module in (economy, items):
            self.enterContext(patch.object(module, "db", self.db))
            self.enterContext(patch.object(module, "log"))
            self.enterContext(patch.object(module, "get_item_by_id", return_value={
                "id": "apple", "name": "apple", "worth": 10,
            }))
        self.enterContext(patch.object(items, "get_user_data", side_effect=lambda g, u, *args:
                                       self.db.get_user_data(u, g, *args)))
        self.enterContext(patch.object(items, "interaction_uses_guild_scope", return_value=True))
        self.enterContext(patch.object(items, "get_interaction_scope_guild_id", return_value=123))
        self.enterContext(patch.object(items.i18n, "resolve_locale", return_value="en"))
        self.enterContext(patch.object(economy, "queue_economy_audit_log"))
        self.interaction = self.make_interaction(1)
        self.recipient = self.make_interaction(2).user

    @staticmethod
    def make_interaction(uid):
        return SimpleNamespace(
            guild=SimpleNamespace(id=123, name="test"),
            user=SimpleNamespace(id=uid, display_name="test", name="test", bot=False, send=AsyncMock()),
            response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
            edit_original_response=AsyncMock(),
        )

    def counts(self, uid):
        return tuple(self.db.get_user_data(uid, 123, key, {}).get("apple", 0)
                     for key in ("items", "admin_items"))

    async def test_gift_write_failure_does_not_claim_success_or_dm(self):
        with patch.object(ledger, "transfer_item", side_effect=sqlite3.OperationalError):
            await items.ItemSystem.give_item.callback(None, self.interaction, self.recipient, "apple", 1)
        self.interaction.followup.send.assert_awaited_once_with(items.t("common.err.generic"), ephemeral=True)
        self.recipient.send.assert_not_awaited()

    async def test_gift_reports_actual_quantity_to_both_users(self):
        ledger.grant_item(self.db.db_path, 123, 1, "apple", 2, admin=True)
        with patch.object(items, "t", side_effect=lambda key, **kw: (key, kw["count"])):
            await items.ItemSystem.give_item.callback(None, self.interaction, self.recipient, "apple", 5)
        self.assertEqual(self.interaction.followup.send.await_args.args[0], ("itemsystem.msg.gave", 2))
        self.assertEqual(self.recipient.send.await_args.args[0], ("itemsystem.msg.received", 2))
        self.assertEqual(self.counts(1), (0, 0))
        self.assertEqual(self.counts(2), (2, 2))

    async def test_admin_remove_and_custom_use_only_remove_consumed_tags(self):
        with patch.object(economy, "record_admin_injection") as injection:
            await items.ItemModerate.admin_give_item.callback(None, self.interaction, self.recipient, "apple", 2)
            injection.assert_called_once_with(123, 20)
        self.assertEqual(self.counts(2), (2, 2))
        await items.ItemModerate.admin_remove_item.callback(None, self.interaction, self.recipient, "apple", 1)
        self.assertEqual(self.counts(2), (1, 1))
        with patch.object(items, "_send_custom_item_content", new_callable=AsyncMock):
            await items._make_custom_text_callback("apple", "ok", remove_after_use=False)(self.make_interaction(2))
            self.assertEqual(self.counts(2), (1, 1))
            await items._make_custom_text_callback("apple", "ok", remove_after_use=True)(self.make_interaction(2))
        self.assertEqual(self.counts(2), (0, 0))

    async def test_pickup_retries_failed_write_and_only_awards_last_gift_once(self):
        ledger.grant_item(self.db.db_path, 123, 1, "apple", 2, admin=True)
        await items.ItemSystem.drop_item.callback(None, self.interaction, "apple", 1, pickup_only_once="True")
        view = self.interaction.response.send_message.await_args.kwargs["view"]
        self.assertEqual(self.counts(1), (1, 1))
        with patch.object(ledger, "grant_item", side_effect=sqlite3.OperationalError):
            await view.pick_up.callback(self.make_interaction(2))
        await asyncio.gather(*(view.pick_up.callback(self.make_interaction(2)) for _ in range(2)))
        self.assertEqual(self.counts(2), (1, 1))
        self.interaction.edit_original_response.assert_awaited_once()

    async def test_redpacket_command_accepts_minimum_share_at_float_boundary(self):
        ledger.mutate_balance_atomic(self.db.db_path, 123, 1, 1)
        self.interaction.followup.send.return_value = SimpleNamespace(id=4, channel=SimpleNamespace(id=5))
        with patch.object(economy, "_redpacket_scope", return_value=(123, "coin")):
            await economy.Economy.redpacket.callback(None, self.interaction, 0.35, 35)
        self.interaction.response.defer.assert_awaited_once()
        self.assertEqual(self.db.get_user_data(1, 123, "economy_balance"), 0.65)

    async def test_expiry_message_displays_actual_refund_not_zero_escrow(self):
        ledger.mutate_balance_atomic(self.db.db_path, 123, 1, 100)
        now = datetime.now(timezone.utc) - timedelta(hours=2)
        packet = ledger.create_redpacket(
            self.db.db_path, 123, 1, 60, 6, "coin", "equal", now, now + timedelta(hours=1),
        ).packet
        ledger.claim_redpacket(self.db.db_path, packet.packet_id, 2, now)
        ledger.set_redpacket_message(self.db.db_path, packet.packet_id, 4, 5)
        message = SimpleNamespace(edit=AsyncMock())
        channel = SimpleNamespace(fetch_message=AsyncMock(return_value=message))
        with patch.object(economy.bot, "get_channel", return_value=channel):
            await economy.Economy().redpacket_expiry_task()
        embed = message.edit.await_args.kwargs["embed"]
        self.assertIn(economy.i18n.fmt_num(50, decimals=2), embed.description)
        self.assertEqual(ledger.get_redpacket(self.db.db_path, packet.packet_id).remaining, 0)
        self.assertEqual(self.db.get_user_data(1, 123, "economy_balance"), 90)
