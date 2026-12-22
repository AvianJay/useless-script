import json
import sqlite3
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock


DISCORD_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DISCORD_DIR))

import economy_integrity as economy


class EconomyIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tempdir.name) / "economy.db")
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.executescript(
                """
                CREATE TABLE user_data (
                    user_id INTEGER NOT NULL,
                    guild_id INTEGER NOT NULL,
                    data_key TEXT NOT NULL,
                    data_value TEXT NOT NULL,
                    UNIQUE(user_id, guild_id, data_key)
                );
                CREATE TABLE server_configs (
                    guild_id INTEGER NOT NULL,
                    config_key TEXT NOT NULL,
                    config_value TEXT NOT NULL,
                    UNIQUE(guild_id, config_key)
                );
                """
            )
        self.guild_id = 123
        self.set_config("economy_exchange_rate", 1.0)
        self.set_config("economy_total_supply", 1000.0)
        self.set_balance(self.guild_id, 1, 1000.0)

    def tearDown(self):
        self.tempdir.cleanup()

    def set_config(self, key, value):
        raw = json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO server_configs VALUES (?, ?, ?)",
                (self.guild_id, key, raw),
            )
            conn.commit()

    def get_config(self, key):
        with closing(sqlite3.connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT config_value FROM server_configs WHERE guild_id = ? AND config_key = ?",
                (self.guild_id, key),
            ).fetchone()
        if row is None:
            return None
        try:
            return json.loads(row[0])
        except json.JSONDecodeError:
            return row[0]

    def set_balance(self, guild_id, user_id, value):
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO user_data VALUES (?, ?, 'economy_balance', ?)",
                (user_id, guild_id, str(value)),
            )
            conn.commit()

    def balance(self, guild_id, user_id):
        with closing(sqlite3.connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT data_value FROM user_data WHERE user_id = ? AND guild_id = ? AND data_key = 'economy_balance'",
                (user_id, guild_id),
            ).fetchone()
        return float(row[0]) if row else 0.0

    def inventory(self, guild_id, user_id, key="items"):
        with closing(sqlite3.connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT data_value FROM user_data WHERE user_id = ? AND guild_id = ? AND data_key = ?",
                (user_id, guild_id, key),
            ).fetchone()
        return json.loads(row[0]) if row else {}

    def set_inventory(self, guild_id, user_id, value, key="items"):
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO user_data VALUES (?, ?, ?, ?)",
                (user_id, guild_id, key, json.dumps(value)),
            )
            conn.commit()

    def test_money_validation_rejects_nan_infinity_and_subcent(self):
        for value in (float("nan"), float("inf"), float("-inf"), 0.001, -1):
            with self.subTest(value=value), self.assertRaises(economy.EconomyIntegrityError):
                economy.money(value)
        self.assertEqual(economy.money(0.009), 0.01)
        with self.assertRaises(economy.EconomyIntegrityError):
            economy.positive_item_quantity(1.5)

    def test_exchange_rejects_unknown_direction_without_changes(self):
        with self.assertRaises(economy.EconomyIntegrityError):
            economy.settle_exchange(self.db_path, self.guild_id, 1, 10, "sideways", 5)
        self.assertEqual(self.balance(self.guild_id, 1), 1000.0)
        self.assertEqual(self.balance(0, 1), 0.0)

    def test_exchange_updates_both_balances_and_supply_once(self):
        result = economy.settle_exchange(
            self.db_path, self.guild_id, 1, 100, "to_global", 5, market_weight=0.003,
        )
        self.assertEqual(result.received, 95.0)
        self.assertEqual(self.balance(self.guild_id, 1), 900.0)
        self.assertEqual(self.balance(0, 1), 95.0)
        self.assertEqual(float(self.get_config("economy_total_supply")), 900.0)
        self.assertGreater(float(self.get_config("economy_exchange_rate")), 1.0)
        self.assertEqual(int(self.get_config("economy_transaction_count")), 1)

    def test_parallel_exchange_cannot_double_spend(self):
        self.set_balance(self.guild_id, 1, 100.0)
        self.set_config("economy_total_supply", 100.0)

        def exchange(_):
            try:
                economy.settle_exchange(
                    self.db_path, self.guild_id, 1, 100, "to_global", 5,
                )
                return True
            except economy.EconomyInsufficientFunds:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(exchange, range(2)))
        self.assertEqual(results.count(True), 1)
        self.assertEqual(self.balance(self.guild_id, 1), 0.0)
        self.assertEqual(self.balance(0, 1), 95.0)

    def test_parallel_transfer_cannot_double_spend(self):
        self.set_balance(self.guild_id, 1, 100.0)
        self.set_balance(self.guild_id, 2, 0.0)
        self.set_config("economy_total_supply", 100.0)

        def pay(_):
            try:
                economy.settle_transfer(self.db_path, self.guild_id, 1, 2, 100, 0)
                return True
            except economy.EconomyInsufficientFunds:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(pay, range(2)))
        self.assertEqual(results.count(True), 1)
        self.assertEqual(self.balance(self.guild_id, 1), 0.0)
        self.assertEqual(self.balance(self.guild_id, 2), 100.0)
        self.assertEqual(float(self.get_config("economy_total_supply")), 100.0)

    def test_risky_rate_blacklists_before_credit(self):
        self.set_config("economy_exchange_rate", 10.0)
        with self.assertRaises(economy.EconomyRiskError) as raised:
            economy.settle_exchange(
                self.db_path, self.guild_id, 1, 100, "to_global", 5,
            )
        self.assertTrue(raised.exception.blacklist_created)
        self.assertEqual(self.balance(self.guild_id, 1), 1000.0)
        self.assertEqual(self.balance(0, 1), 0.0)
        info = self.get_config(economy.FLOW_BLACKLIST_KEY)
        self.assertEqual(info["source"], "automatic")
        self.assertEqual(info["trigger"], "exchange_rate_at_or_above_risk_threshold")

    def test_automatic_risk_never_overwrites_manual_blacklist(self):
        manual = {
            "reason": "manual review",
            "source": "manual",
            "set_by": 9,
            "set_at": "now",
        }
        self.set_config(economy.FLOW_BLACKLIST_KEY, manual)
        self.set_config("economy_exchange_rate", "NaN")
        with self.assertRaises(economy.EconomyIntegrityError):
            economy.guard_cross_domain(self.db_path, self.guild_id)
        self.assertEqual(self.get_config(economy.FLOW_BLACKLIST_KEY), manual)

    def test_automatic_risk_never_overwrites_existing_automatic_blacklist(self):
        automatic = {
            "reason": "first automatic event",
            "source": "automatic",
            "trigger": "first_trigger",
            "observed": {"value": 10},
            "set_at": "now",
        }
        self.set_config(economy.FLOW_BLACKLIST_KEY, automatic)
        with self.assertRaises(economy.EconomyIntegrityError):
            economy.guard_cross_domain(self.db_path, self.guild_id)
        self.assertEqual(self.get_config(economy.FLOW_BLACKLIST_KEY), automatic)

    def test_manual_unblacklist_restores_cross_domain_guard(self):
        self.set_config("economy_exchange_rate", 10.0)
        with self.assertRaises(economy.EconomyRiskError):
            economy.guard_cross_domain(self.db_path, self.guild_id)
        self.set_config(economy.FLOW_BLACKLIST_KEY, None)
        self.set_config("economy_exchange_rate", 0.5)
        self.assertEqual(economy.guard_cross_domain(self.db_path, self.guild_id), 0.5)

    def test_non_finite_exchange_input_auto_blacklists_before_changes(self):
        with self.assertRaises(economy.EconomyRiskError) as raised:
            economy.settle_exchange(
                self.db_path, self.guild_id, 1, float("nan"), "to_global", 5,
            )
        self.assertEqual(raised.exception.trigger, "non_finite_cross_domain_value")
        self.assertEqual(self.balance(self.guild_id, 1), 1000.0)
        self.assertEqual(self.balance(0, 1), 0.0)
        self.assertEqual(self.get_config(economy.FLOW_BLACKLIST_KEY)["source"], "automatic")

    def test_transfer_is_atomic_and_only_burns_fee(self):
        self.set_balance(self.guild_id, 2, 0.0)
        result = economy.settle_transfer(
            self.db_path, self.guild_id, 1, 2, 100, 3, market_weight=0.003,
        )
        self.assertEqual((result.sender_after, result.receiver_after), (897.0, 100.0))
        self.assertEqual(float(self.get_config("economy_total_supply")), 997.0)
        self.assertGreater(float(self.get_config("economy_exchange_rate")), 1.0)

    def test_direct_gift_rolls_back_on_either_inventory_or_tag_write_failure(self):
        guild = self.guild_id
        economy.grant_item(self.db_path, guild, 1, "apple", 2, admin=True)
        for user in (1, 2):
            for key in ("items", "admin_items"):
                with self.subTest(user=user, key=key):
                    with closing(sqlite3.connect(self.db_path)) as conn:
                        conn.executescript(f"""
                            DROP TRIGGER IF EXISTS fail_write;
                            CREATE TRIGGER fail_write BEFORE INSERT ON user_data
                            WHEN NEW.user_id={user} AND NEW.data_key='{key}'
                            BEGIN SELECT RAISE(ABORT, 'write failed'); END;
                        """)
                    with self.assertRaises(sqlite3.IntegrityError):
                        economy.transfer_item(self.db_path, guild, 1, 2, "apple", 1)
                    for field in ("items", "admin_items"):
                        self.assertEqual(self.inventory(guild, 1, field), {"apple": 2})
                        self.assertEqual(self.inventory(guild, 2, field), {})

    def test_parallel_direct_gifts_move_only_owned_quantity_and_tags(self):
        guild = self.guild_id
        economy.grant_item(self.db_path, guild, 1, "apple", 2, admin=True)
        economy.grant_item(self.db_path, guild, 1, "apple", 1)

        def give(receiver):
            return economy.transfer_item(self.db_path, guild, 1, receiver, "apple", 10)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(give, (2, 3)))
        self.assertCountEqual(results, [3, 0])
        for uid, amount in enumerate([0, *results], 1):
            self.assertEqual(self.inventory(guild, uid), {"apple": 3} if amount else {})
            self.assertEqual(self.inventory(guild, uid, "admin_items"), {"apple": 2} if amount else {})

    def test_mixed_inventory_consumes_admin_items_first_and_allows_resale(self):
        guild = self.guild_id
        economy.grant_item(self.db_path, guild, 1, "apple", 1)
        economy.grant_item(self.db_path, guild, 1, "apple", 2, admin=True)
        self.assertEqual(economy.remove_item(self.db_path, guild, 1, "apple", 1), (1, 1))
        self.assertEqual(self.inventory(guild, 1, "admin_items"), {"apple": 1})
        self.assertEqual(economy.remove_item(self.db_path, guild, 1, "apple", 5), (2, 1))
        self.assertEqual(self.inventory(guild, 1, "admin_items"), {})
        # Existing databases can already contain more tags than owned units.
        self.set_inventory(guild, 1, {"apple": 1}, key="admin_items")
        economy.buy_item(self.db_path, guild, 1, "apple", 1, 10)
        economy.sell_item(self.db_path, guild, 1, "apple", 1, 5, exclude_admin_items=True)
        self.assertEqual(self.inventory(guild, 1), {})
        self.assertEqual(self.inventory(guild, 1, "admin_items"), {})

    def test_item_trade_rejects_zero_quantity_and_settles_once(self):
        self.set_inventory(self.guild_id, 1, {"apple": 1})
        with self.assertRaises(economy.EconomyIntegrityError):
            economy.settle_trade(
                self.db_path,
                self.guild_id,
                1,
                2,
                offer_item="apple",
                offer_item_amount=0,
                offer_money=0,
                request_item=None,
                request_item_amount=1,
                request_money=0,
            )
        economy.settle_trade(
            self.db_path,
            self.guild_id,
            1,
            2,
            offer_item="apple",
            offer_item_amount=1,
            offer_money=0,
            request_item=None,
            request_item_amount=1,
            request_money=0,
        )
        self.assertEqual(self.inventory(self.guild_id, 1), {})
        self.assertEqual(self.inventory(self.guild_id, 2), {"apple": 1})
        with self.assertRaises(economy.EconomyInsufficientFunds):
            economy.settle_trade(
                self.db_path,
                self.guild_id,
                1,
                2,
                offer_item="apple",
                offer_item_amount=1,
                offer_money=0,
                request_item=None,
                request_item_amount=1,
                request_money=0,
            )

    def test_parallel_trade_moves_item_at_most_once(self):
        self.set_inventory(self.guild_id, 1, {"apple": 1})

        def trade(_):
            try:
                economy.settle_trade(
                    self.db_path,
                    self.guild_id,
                    1,
                    2,
                    offer_item="apple",
                    offer_item_amount=1,
                    offer_money=0,
                    request_item=None,
                    request_item_amount=1,
                    request_money=0,
                )
                return True
            except economy.EconomyInsufficientFunds:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(trade, range(2)))
        self.assertEqual(results.count(True), 1)
        self.assertEqual(self.inventory(self.guild_id, 1), {})
        self.assertEqual(self.inventory(self.guild_id, 2), {"apple": 1})
        self.assertEqual(int(self.get_config("economy_transaction_count")), 1)

    def test_global_store_only_uses_global_inventory(self):
        self.set_balance(0, 1, 100.0)
        self.set_inventory(self.guild_id, 1, {"apple": 2})
        economy.buy_item(self.db_path, 0, 1, "apple", 1, 10)
        self.assertEqual(self.inventory(self.guild_id, 1), {"apple": 2})
        self.assertEqual(self.inventory(0, 1), {"apple": 1})
        self.assertEqual(self.balance(0, 1), 90.0)

    def test_global_store_rechecks_source_guild_risk_before_credit(self):
        self.set_balance(0, 1, 100.0)
        rate = economy.guard_cross_domain(self.db_path, self.guild_id)
        self.set_config("economy_exchange_rate", 10.0)
        with self.assertRaises(economy.EconomyRiskError):
            economy.buy_item(
                self.db_path,
                0,
                1,
                "apple",
                1,
                10,
                expected_rate=rate,
                risk_guild_id=self.guild_id,
            )
        self.assertEqual(self.balance(0, 1), 100.0)
        self.assertEqual(self.inventory(0, 1), {})
        self.assertEqual(self.get_config(economy.FLOW_BLACKLIST_KEY)["source"], "automatic")

    def test_server_shop_records_one_amount_relative_rate_change(self):
        before_rate = float(self.get_config("economy_exchange_rate"))
        economy.buy_item(
            self.db_path,
            self.guild_id,
            1,
            "apple",
            1,
            100,
            market_weight=0.005,
        )
        after_buy = float(self.get_config("economy_exchange_rate"))
        self.assertGreater(after_buy, before_rate)
        self.assertEqual(int(self.get_config("economy_transaction_count")), 1)
        economy.sell_item(
            self.db_path,
            self.guild_id,
            1,
            "apple",
            1,
            70,
            exclude_admin_items=True,
            market_weight=0.003,
        )
        after_sell = float(self.get_config("economy_exchange_rate"))
        self.assertLess(after_sell, after_buy)
        self.assertEqual(int(self.get_config("economy_transaction_count")), 2)

    def test_parallel_shop_purchase_and_sale_settle_at_most_once(self):
        self.set_balance(self.guild_id, 1, 10.0)
        self.set_config("economy_total_supply", 10.0)

        def buy(_):
            try:
                economy.buy_item(self.db_path, self.guild_id, 1, "apple", 1, 10)
                return True
            except economy.EconomyInsufficientFunds:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            buy_results = list(pool.map(buy, range(2)))
        self.assertEqual(buy_results.count(True), 1)
        self.assertEqual(self.balance(self.guild_id, 1), 0.0)
        self.assertEqual(self.inventory(self.guild_id, 1), {"apple": 1})

        def sell(_):
            try:
                economy.sell_item(
                    self.db_path,
                    self.guild_id,
                    1,
                    "apple",
                    1,
                    7,
                    exclude_admin_items=True,
                )
                return True
            except economy.EconomyInsufficientFunds:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            sell_results = list(pool.map(sell, range(2)))
        self.assertEqual(sell_results.count(True), 1)
        self.assertEqual(self.balance(self.guild_id, 1), 7.0)
        self.assertEqual(self.inventory(self.guild_id, 1), {})

    def test_cheque_risk_blocks_before_item_removal_or_payout(self):
        self.set_inventory(self.guild_id, 1, {"cheque": 1})
        self.set_config("economy_exchange_rate", 10.0)
        with self.assertRaises(economy.EconomyRiskError):
            economy.cash_cheque(
                self.db_path,
                self.guild_id,
                1,
                "cheque",
                100,
                enforce_rate_guard=True,
                observed_values={"cheque_worth": 100},
            )
        self.assertEqual(self.inventory(self.guild_id, 1), {"cheque": 1})
        self.assertEqual(self.balance(self.guild_id, 1), 1000.0)

    def test_parallel_cheque_redemption_settles_at_most_once(self):
        self.set_inventory(self.guild_id, 1, {"cheque": 1})

        def redeem(_):
            try:
                economy.cash_cheque(self.db_path, self.guild_id, 1, "cheque", 100)
                return True
            except economy.EconomyInsufficientFunds:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(redeem, range(2)))
        self.assertEqual(results.count(True), 1)
        self.assertEqual(self.balance(self.guild_id, 1), 1100.0)
        self.assertEqual(self.inventory(self.guild_id, 1), {})
        self.assertEqual(float(self.get_config("economy_total_supply")), 1100.0)

    def test_invariant_failure_rolls_back_and_auto_blacklists(self):
        original_write = economy.write_user_value

        def drop_receiver_write(conn, guild_id, user_id, key, value):
            if int(user_id) == 2 and key == "economy_balance":
                return
            original_write(conn, guild_id, user_id, key, value)

        with mock.patch.object(economy, "write_user_value", side_effect=drop_receiver_write):
            with self.assertRaises(economy.EconomyRiskError) as raised:
                economy.settle_transfer(self.db_path, self.guild_id, 1, 2, 100, 0)
        self.assertEqual(raised.exception.trigger, "settlement_balance_invariant_failed")
        self.assertEqual(self.balance(self.guild_id, 1), 1000.0)
        self.assertEqual(self.balance(self.guild_id, 2), 0.0)
        self.assertEqual(self.get_config(economy.FLOW_BLACKLIST_KEY)["source"], "automatic")

    def test_record_transaction_does_not_change_exchange_rate(self):
        before = float(self.get_config("economy_exchange_rate"))
        economy.increment_transaction_atomic(self.db_path, self.guild_id)
        self.assertEqual(float(self.get_config("economy_exchange_rate")), before)
        self.assertEqual(int(self.get_config("economy_transaction_count")), 1)

    def test_risky_global_migration_blacklists_without_clearing_assets(self):
        self.set_inventory(self.guild_id, 1, {"apple": 2})
        self.set_config("economy_exchange_rate", 10.0)
        state = {
            1: {"balance": 1000.0, "items": {"apple": 2}, "admin_items": {}},
        }
        with self.assertRaises(economy.EconomyRiskError):
            economy.settle_global_migration(
                self.db_path,
                self.guild_id,
                {1: 1000.0},
                expected_rate=10.0,
                expected_server_state=state,
                global_mode_key="economy_global_mode",
            )
        self.assertEqual(self.balance(self.guild_id, 1), 1000.0)
        self.assertEqual(self.balance(0, 1), 0.0)
        self.assertEqual(self.inventory(self.guild_id, 1), {"apple": 2})
        self.assertIsNone(self.get_config("economy_global_mode"))

    def test_server_shop_risk_blocks_before_purchase(self):
        self.set_config("economy_exchange_rate", 10.0)
        with self.assertRaises(economy.EconomyRiskError):
            economy.buy_item(
                self.db_path,
                self.guild_id,
                1,
                "apple",
                1,
                10,
                market_weight=0.005,
                expected_rate=10.0,
            )
        self.assertEqual(self.balance(self.guild_id, 1), 1000.0)
        self.assertEqual(self.inventory(self.guild_id, 1), {})

    def test_daily_and_hourly_claims_are_idempotent(self):
        today = date(2026, 8, 13)

        def daily(_):
            return economy.claim_daily(self.db_path, self.guild_id, 1, today, 100, 0)

        with ThreadPoolExecutor(max_workers=2) as pool:
            daily_results = list(pool.map(daily, range(2)))
        self.assertEqual(sum(not result.already_claimed for result in daily_results), 1)
        self.assertEqual(self.balance(self.guild_id, 1), 1100.0)

        hour = datetime(2026, 8, 13, 10, tzinfo=timezone.utc)
        first = economy.claim_hourly(self.db_path, self.guild_id, 1, hour, 10, 0)
        second = economy.claim_hourly(self.db_path, self.guild_id, 1, hour, 10, 0)
        self.assertFalse(first.already_claimed)
        self.assertTrue(second.already_claimed)
        self.assertEqual(self.balance(self.guild_id, 1), 1110.0)

    def test_reward_invariant_failure_rolls_back_claim_and_blacklists(self):
        today = date(2026, 8, 13)
        original_write = economy.write_user_value

        def drop_balance_write(conn, guild_id, user_id, key, value):
            if key == "economy_balance":
                return
            original_write(conn, guild_id, user_id, key, value)

        with mock.patch.object(economy, "write_user_value", side_effect=drop_balance_write):
            with self.assertRaises(economy.EconomyRiskError):
                economy.claim_daily(
                    self.db_path,
                    self.guild_id,
                    1,
                    today,
                    100,
                    0,
                    inflation_weight=0.0005,
                )
        self.assertEqual(self.balance(self.guild_id, 1), 1000.0)
        with closing(sqlite3.connect(self.db_path)) as conn:
            last_daily = economy.read_user_value(
                conn, self.guild_id, 1, "economy_last_daily",
            )
        self.assertIsNone(last_daily)
        self.assertEqual(self.get_config(economy.FLOW_BLACKLIST_KEY)["source"], "automatic")


class RedPacketTests(unittest.TestCase):
    """紅包（red packet）結算測試。"""

    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tempdir.name) / "economy.db")
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.executescript(
                """
                CREATE TABLE user_data (
                    user_id INTEGER NOT NULL,
                    guild_id INTEGER NOT NULL,
                    data_key TEXT NOT NULL,
                    data_value TEXT NOT NULL,
                    UNIQUE(user_id, guild_id, data_key)
                );
                CREATE TABLE server_configs (
                    guild_id INTEGER NOT NULL,
                    config_key TEXT NOT NULL,
                    config_value TEXT NOT NULL,
                    UNIQUE(guild_id, config_key)
                );
                """
            )
        self.guild_id = 123
        self.set_config("economy_exchange_rate", 1.0)
        self.set_config("economy_total_supply", 1000.0)
        self.set_balance(self.guild_id, 1, 1000.0)

    def tearDown(self):
        self.tempdir.cleanup()

    def set_config(self, key, value):
        raw = json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO server_configs VALUES (?, ?, ?)",
                (self.guild_id, key, raw),
            )
            conn.commit()

    def get_config(self, key):
        with closing(sqlite3.connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT config_value FROM server_configs WHERE guild_id = ? AND config_key = ?",
                (self.guild_id, key),
            ).fetchone()
        if row is None:
            return None
        try:
            return json.loads(row[0])
        except json.JSONDecodeError:
            return row[0]

    def set_balance(self, guild_id, user_id, value):
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO user_data VALUES (?, ?, 'economy_balance', ?)",
                (user_id, guild_id, str(value)),
            )
            conn.commit()

    def balance(self, guild_id, user_id):
        with closing(sqlite3.connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT data_value FROM user_data WHERE user_id = ? AND guild_id = ? AND data_key = 'economy_balance'",
                (user_id, guild_id),
            ).fetchone()
        return float(row[0]) if row else 0.0

    def _create(self, total, count, mode="equal", *, guild_id=None, creator=1, minutes=60):
        from datetime import timedelta
        gid = self.guild_id if guild_id is None else guild_id
        now = datetime.now(timezone.utc)
        return economy.create_redpacket(
            self.db_path, gid, creator, total, count, "幣", mode,
            now, now + timedelta(minutes=minutes),
        )

    def supply(self, guild_id=None):
        gid = self.guild_id if guild_id is None else guild_id
        return float(self.get_config("economy_total_supply")) if gid == self.guild_id else None

    def test_equal_split_conserves_total_and_supply(self):
        res = self._create(100, 4, "equal")
        self.assertEqual(res.balance_after, 900.0)
        self.assertEqual(res.packet.remaining, 100.0)
        now = datetime.now(timezone.utc)
        claimed = 0.0
        for uid in (2, 3, 4, 5):
            c = economy.claim_redpacket(self.db_path, res.packet.packet_id, uid, now)
            self.assertEqual(c.amount, 25.0)
            claimed += c.amount
        self.assertAlmostEqual(claimed, 100.0, places=2)
        final = economy.get_redpacket(self.db_path, res.packet.packet_id)
        self.assertEqual(final.status, "finished")
        self.assertEqual(final.remaining, 0.0)
        self.assertEqual(final.shares_left, 0)
        # 供給不變（錢只是在託管與使用者之間移動）
        self.assertEqual(self.supply(), 1000.0)

    def test_equal_split_distributes_whole_cents_without_shorting_late_claimants(self):
        for cents, count in ((100, 60), (10, 6), (35, 35), (100, 7)):
            with self.subTest(cents=cents, count=count):
                packet = self._create(cents / 100, count).packet
                now = datetime.now(timezone.utc)
                amounts = []
                for i in range(count):
                    result = economy.claim_redpacket(self.db_path, packet.packet_id, i + 2, now)
                    amounts.append(round(result.amount * 100))
                    self.assertEqual(result.packet.shares_left, count - i - 1)
                    self.assertEqual(round(result.packet.remaining * 100), cents - sum(amounts))
                    self.assertEqual(result.last_claim, i == count - 1)
                self.assertGreaterEqual(min(amounts), 1)
                self.assertLessEqual(max(amounts) - min(amounts), 1)
                self.assertEqual(sum(amounts), cents)
                self.assertEqual(result.packet.status, "finished")

    def test_lucky_all_claimed_conserves_total(self):
        res = self._create(100, 3, "lucky")
        now = datetime.now(timezone.utc)
        claimed = 0.0
        for uid in (10, 11, 12):
            c = economy.claim_redpacket(self.db_path, res.packet.packet_id, uid, now)
            self.assertGreaterEqual(c.amount, 0.01)
            claimed += c.amount
        self.assertAlmostEqual(claimed, 100.0, places=2)
        final = economy.get_redpacket(self.db_path, res.packet.packet_id)
        self.assertEqual(final.status, "finished")
        self.assertEqual(final.remaining, 0.0)
        self.assertEqual(self.supply(), 1000.0)

    def test_duplicate_and_creator_claims_blocked(self):
        res = self._create(50, 2, "equal")
        now = datetime.now(timezone.utc)
        economy.claim_redpacket(self.db_path, res.packet.packet_id, 7, now)
        with self.assertRaises(economy.EconomyIntegrityError):
            economy.claim_redpacket(self.db_path, res.packet.packet_id, 7, now)
        with self.assertRaises(economy.EconomyIntegrityError):
            economy.claim_redpacket(self.db_path, res.packet.packet_id, 1, now)
        # 失敗的領取不應扣款或改動狀態
        self.assertEqual(economy.get_redpacket(self.db_path, res.packet.packet_id).shares_left, 1)

    def test_expired_refund_returns_remaining(self):
        from datetime import timedelta
        now = datetime.now(timezone.utc)
        res = self._create(60, 6, "equal", minutes=1)
        economy.claim_redpacket(self.db_path, res.packet.packet_id, 2, now)
        # 未過期不可退款（仍為 active，且仍有剩餘份數）
        still_fresh = now + timedelta(seconds=30)
        self.assertIsNone(economy.refund_redpacket(self.db_path, res.packet.packet_id, still_fresh))
        later = now + timedelta(minutes=2)
        expired = economy.list_expired_redpackets(self.db_path, later)
        self.assertIn(res.packet.packet_id, [p.packet_id for p in expired])
        refund = economy.refund_redpacket(self.db_path, res.packet.packet_id, later)
        self.assertIsNotNone(refund)
        self.assertEqual(refund.refunded, 50.0)  # 60 - 10
        self.assertEqual(refund.packet.status, "refunded")
        # 發起人：1000 - 60 + 50 = 990
        self.assertEqual(self.balance(self.guild_id, 1), 990.0)
        self.assertEqual(self.supply(), 1000.0)

    def test_too_small_share_rejected(self):
        with self.assertRaises(economy.EconomyIntegrityError):
            self._create(0.05, 10, "equal")

    def test_insufficient_balance_rejected(self):
        with self.assertRaises(economy.EconomyInsufficientFunds):
            self._create(2000, 2, "equal")

    def test_global_scope_conserves_balance(self):
        from datetime import timedelta
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO user_data VALUES (1, 0, 'economy_balance', '500.0')"
            )
            conn.commit()
        now = datetime.now(timezone.utc)
        res = economy.create_redpacket(
            self.db_path, 0, 1, 100, 2, "全域幣", "equal", now, now + timedelta(hours=1),
        )
        self.assertEqual(res.balance_after, 400.0)
        for uid in (20, 21):
            economy.claim_redpacket(self.db_path, res.packet.packet_id, uid, now)
        self.assertEqual(self.balance(0, 20), 50.0)
        self.assertEqual(self.balance(0, 21), 50.0)
        # 全域幣沒有 supply 概念；總量守恆
        self.assertEqual(self.balance(0, 1), 400.0)


if __name__ == "__main__":
    unittest.main()
