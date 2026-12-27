"""Discord game delivery and durable credits, using a temporary SQLite ledger."""
import asyncio
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import MiniGames as games
import economy_integrity as ledger
from casino_service import CasinoService, init_casino_tables
from database import Database


class LotteryLocaleTests(unittest.IsolatedAsyncioTestCase):
    async def test_background_winner_dm_uses_recipient_locale_for_all_fields(self):
        user = NS(send=AsyncMock())
        cog = games.MiniGamesCog(NS(get_user=lambda uid: user))
        with (
            games.i18n.use_locale("zh-TW"),
            patch.object(games.i18n, "resolve_locale", return_value="en") as resolve,
            patch.object(games, "get_balance", return_value=150),
            patch.object(games, "get_currency_name", side_effect=lambda gid: games.t("economy.currency.global")),
        ):
            await cog._notify_lottery_winner(0, 5, "12", 100, "test")
            resolve.assert_called_once_with(guild_id=0, user_id=5)
            self.assertEqual(games.i18n.current_locale(), "zh-TW")
        embed = user.send.await_args.kwargs["embed"]
        self.assertEqual(embed.title, games.t("minigames.lottery.win_title", locale="en"))
        self.assertIn(games.t("economy.currency.global", locale="en"), embed.description)
        self.assertEqual(embed.footer.text, "Round: test")


class DiscordSettlementTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Database(str(Path(root) / "casino.db"))
        with closing(self.db.get_connection()) as conn:
            init_casino_tables(conn)
        self.service = CasinoService(db_path=self.db.db_path)
        self.enterContext(patch.object(games, "default_casino_service", self.service))
        self.enterContext(patch.object(games, "mutate_balance_atomic",
                                      side_effect=lambda *args: ledger.mutate_balance_atomic(self.db.db_path, *args)))
        self.enterContext(patch.object(games, "mutate_balances_atomic",
                                      side_effect=lambda *args: ledger.mutate_many_atomic(self.db.db_path, *args)))
        self.enterContext(patch.object(games, "get_balance", side_effect=lambda gid, uid: self.balance(uid, gid)))
        self.enterContext(patch.object(games, "_raw_currency_name", return_value="coin"))
        self.enterContext(patch.object(games, "get_currency_name", return_value="coin"))
        self.enterContext(patch.object(games, "game_emoji", new=AsyncMock(return_value="?")))
        self.enterContext(patch.object(games, "log_transaction"))
        self.enterContext(patch.object(games, "log"))
        self.enterContext(patch.object(games, "queue_economy_audit_log"))
        self.enterContext(patch.object(self.service, "_log_events"))
        self.cog = games.MiniGamesCog(MagicMock())
        self.cog._notify_lottery_winner = AsyncMock()
        self.interaction = NS(user=NS(id=1), channel_id=20, channel=NS(), message=None,
                              response=NS(send_message=AsyncMock(), edit_message=AsyncMock()),
                              followup=NS(send=AsyncMock()),
                              original_response=AsyncMock(return_value=NS(id=42, edit=AsyncMock())))
        for uid in (1, 2):
            self.db.set_user_data(uid, 0, "economy_balance", 1000)

    def balance(self, uid, gid=0):
        return self.db.get_user_data(uid, gid, "economy_balance", 0)

    def table(self):
        game = games.Game(20, 1, stake=100, players=[games.PlayerState(i) for i in (1, 2)])
        game.lobby_message = NS(id=42, edit=AsyncMock())
        game.active_view = MagicMock()
        self.cog.games[20] = game
        return game

    def test_opener_is_dealt_even_with_an_unfavorable_shuffle(self):
        def bad_shuffle(deck):
            deck[1], deck[-1] = deck[-1], deck[1]

        with patch.object(games.random, "shuffle", side_effect=bad_shuffle):
            for count in (2, 3, 4):
                game = games.Game(20, 1, players=[games.PlayerState(i) for i in range(1, count + 1)])
                games.deal_big2(game)
                self.assertTrue(games._has_3d(game.current_player().hand))
                self.assertTrue(all(len(player.hand) == 13 for player in game.players))
                self.assertEqual(len({card for player in game.players for card in player.hand}), count * 13)
            game = self.table()
            game.rules.must_start_with_3d = False
            games.deal_big2(game)
            self.assertFalse(any(games._has_3d(p.hand) for p in game.players))

    async def test_undelivered_opening_refunds_and_releases_slot(self):
        self.interaction.response.send_message.side_effect = RuntimeError("undelivered")
        self.interaction.response.edit_message.side_effect = RuntimeError("undelivered")
        self.enterContext(patch.object(games, "bj_new_deck", side_effect=[
            [("8", "S"), ("10", "H"), ("7", "C"), ("A", "D")],
            [("8", "S"), ("10", "H"), ("K", "C"), ("A", "D")],
        ]))
        for command, games_by_key in (
            (self.cog.highlow, self.cog.highlow_games),
            (self.cog.scratchcard, self.cog.scratchcard_games),
            (self.cog.blackjack, self.cog.blackjack_games),
            (self.cog.blackjack, self.cog.blackjack_games),  # Immediate settlement hand.
        ):
            with self.subTest(command=command.name), self.assertRaisesRegex(RuntimeError, "undelivered"):
                await command.callback(self.cog, self.interaction, 100, True)
            self.assertFalse(games_by_key)
            self.assertEqual(self.balance(1), 1000)
        with self.assertRaisesRegex(RuntimeError, "undelivered"):
            await self.cog.start_tower(self.interaction, 100, guild_id=0)
        self.assertFalse(self.cog.tower_games)
        self.assertEqual(self.balance(1), 1000)

    async def test_successful_send_followed_by_fetch_failure_preserves_view(self):
        self.interaction.original_response.side_effect = RuntimeError("no fetch")
        await self.cog.highlow.callback(self.cog, self.interaction, 100, True)
        game = self.cog.highlow_games[(20, 1)]
        self.assertIs(game.active_view, self.interaction.response.send_message.await_args.kwargs["view"])
        self.assertEqual(self.balance(1), 900)
        await game.active_view.on_timeout()
        self.assertEqual(self.balance(1), 1000)

    async def test_failed_bet_audit_and_cancelled_send_are_still_refunded(self):
        games.log_transaction.side_effect = RuntimeError("audit")
        self.interaction.response.edit_message.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.cog.start_tower(self.interaction, 100, guild_id=0)
        self.assertFalse(self.cog.tower_games)
        self.assertEqual(self.balance(1), 1000)

    async def test_refund_retries_if_database_was_unavailable(self):
        self.interaction.response.send_message.side_effect = RuntimeError("undelivered")
        with patch.object(self.service, "queue_credit", side_effect=RuntimeError("outage")):
            with self.assertRaisesRegex(RuntimeError, "undelivered"):
                await self.cog.highlow.callback(self.cog, self.interaction, 100, True)
        self.assertEqual(self.balance(1), 900)
        with patch.object(games, "get_all_server_config_key", return_value={}):
            await self.cog.lottery_draw_task()
            await self.cog.lottery_draw_task()
        self.assertEqual(self.balance(1), 1000)
        self.assertFalse(self.cog._unstored_credits)

    async def test_immediate_blackjack_edits_original_without_fetch(self):
        self.interaction.original_response.side_effect = RuntimeError("no fetch")
        self.interaction.edit_original_response = AsyncMock()
        deck = [("8", "S"), ("10", "H"), ("K", "C"), ("A", "D")]
        with patch.object(games, "bj_new_deck", return_value=deck):
            await self.cog.blackjack.callback(self.cog, self.interaction, 100, True)
        self.interaction.edit_original_response.assert_awaited_once()
        self.interaction.original_response.assert_not_awaited()
        self.assertFalse(self.cog.blackjack_games)
        self.assertEqual(self.balance(1), 1150)

    async def test_mid_game_table_edit_failure_closes_and_refunds(self):
        game = self.table()
        await self.cog.start(self.interaction, game)
        game.lobby_message.edit.side_effect = RuntimeError("lost table")
        await self.cog.update_table_message(None, game)
        self.assertTrue(game.closing)
        self.assertFalse(self.cog.games)
        await game.active_view.on_timeout()
        self.assertEqual([self.balance(i) for i in (1, 2)], [1000, 1000])

    async def test_failed_lobby_refresh_releases_channel_without_refunding_unpaid_stakes(self):
        await self.cog.startbig2.callback(self.cog, self.interaction, True)
        game = self.cog.games[20]
        game.stake = 100
        old = game.active_view
        game.lobby_message.edit.side_effect = RuntimeError("lost lobby")
        self.interaction.user.id = 2
        await self.cog.join(self.interaction, game)
        self.assertTrue(old.is_finished())
        self.assertTrue(game.closing)
        self.assertFalse(self.cog.games)
        self.interaction.followup.send.assert_awaited_once()
        self.assertEqual([self.balance(i) for i in (1, 2)], [1000, 1000])
        await self.cog.startbig2.callback(self.cog, self.interaction, True)
        await old.on_timeout()
        self.assertIsNot(self.cog.games[20], game)

    async def test_failed_lobby_refresh_does_not_drop_a_concurrent_paid_start(self):
        game = self.table()
        editing = asyncio.Event()
        finish = asyncio.Event()

        async def edit(**kwargs):
            if isinstance(kwargs["view"], games.LobbyView):
                editing.set()
                await finish.wait()
                raise RuntimeError("lost lobby")

        game.lobby_message.edit.side_effect = edit
        refresh = asyncio.create_task(self.cog.edit_lobby_message(self.interaction, game))
        await asyncio.wait_for(editing.wait(), timeout=2)
        start = asyncio.create_task(self.cog.start(self.interaction, game))
        await asyncio.sleep(0)
        finish.set()
        await asyncio.gather(refresh, start)
        self.assertIs(self.cog.games[20], game)
        self.assertIsInstance(game.active_view, games.TableView)
        self.assertEqual([self.balance(i) for i in (1, 2)], [900, 900])

    async def test_failed_table_edit_refunds_both_players_once(self):
        game = self.table()
        game.lobby_message.edit.side_effect = RuntimeError("fixture")
        await self.cog.start(self.interaction, game)
        self.assertFalse(self.cog.games)
        self.assertFalse(await self.cog.refund_big2_stakes(game, reason_detail="duplicate"))
        self.assertEqual([self.balance(i) for i in (1, 2)], [1000, 1000])

    async def test_private_ack_failure_does_not_refund_an_open_table(self):
        game = self.table()
        self.interaction.response.send_message.side_effect = RuntimeError("ack")
        with self.assertRaisesRegex(RuntimeError, "ack"):
            await self.cog.start(self.interaction, game)
        self.assertIs(self.cog.games[20], game)
        self.assertIsInstance(game.active_view, games.TableView)
        self.assertEqual([self.balance(i) for i in (1, 2)], [900, 900])

    async def test_payout_and_history_are_atomic_and_recover_after_restart(self):
        game = self.table()
        await self.cog.start(self.interaction, game)
        game.players[0].finished = True
        game.finish_order = [1, 2]
        with closing(self.db.get_connection()) as conn:
            conn.execute("""CREATE TRIGGER fail BEFORE INSERT ON user_data
                WHEN NEW.data_key='economy_history' BEGIN SELECT RAISE(ABORT,'fixture'); END""")
        await self.cog.update_table_message(None, game)
        self.assertFalse(game.stake_paid)
        self.assertFalse(self.cog.games)
        self.assertEqual([self.balance(i) for i in (1, 2)], [900, 900])
        self.assertFalse(await self.cog.refund_big2_stakes(game, reason_detail="too late"))
        self.assertEqual(self.service.pending_credit_ids(), [game.settlement_id])
        with closing(self.db.get_connection()) as conn:
            conn.execute("DROP TRIGGER fail")
        restarted = CasinoService(db_path=self.db.db_path)
        results = await asyncio.gather(*(
            asyncio.to_thread(restarted.pay_credit, game.settlement_id) for _ in range(2)
        ))
        self.assertEqual(sum(receipt is not None for receipt in results), 1)
        self.assertFalse(restarted.pending_credit_ids())
        self.assertEqual([self.balance(i) for i in (1, 2)], [1100, 900])
        self.assertEqual(len(self.db.get_user_data(1, 0, "economy_history")), 1)
        await self.cog.update_table_message(None, game)
        self.assertTrue(game.stake_paid)
        self.assertEqual(self.balance(1), 1100)

    async def test_failed_refund_of_second_player_rolls_back_first_then_retries(self):
        game = self.table()
        await self.cog.start(self.interaction, game)
        self.db.set_user_data(2, 0, "economy_balance", ledger.MAX_GLOBAL_BALANCE)
        await game.active_view.on_timeout()
        self.assertFalse(game.stake_paid)
        self.assertEqual(self.balance(1), 900)
        self.db.set_user_data(2, 0, "economy_balance", 900)
        await self.cog._pay_pending(self.service.pending_credit_ids())
        self.assertEqual([self.balance(i) for i in (1, 2)], [1000, 1000])

    async def test_full_wallet_does_not_block_other_winners_or_the_next_round(self):
        for uid in (1, 2):
            self.service.buy_lottery(uid, {"request_id": f"ticket-{uid}", "number": 7, "bet": 100})
        state = self.service.get_lottery_state()
        state["draw_at"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        self.service.save_lottery_state(0, state)
        self.service.prepare_lottery_settlement(0, 7)
        self.db.set_user_data(1, 0, "economy_balance", ledger.MAX_GLOBAL_BALANCE - 50)
        await self.cog._settle_lottery_scope(0)
        self.assertEqual(self.balance(2), 995)
        self.assertIsNone(self.service.get_lottery_state()["pending_settlement"])
        self.assertEqual(len(self.service.pending_credit_ids()), 1)
        result = self.service.buy_lottery(2, {"request_id": "next", "number": 7, "bet": 50})
        self.assertTrue(result["success"])
        self.db.set_user_data(1, 0, "economy_balance", 100)
        with patch.object(games, "get_all_server_config_key", return_value={}):
            await self.cog.lottery_draw_task()
        self.assertEqual(self.balance(1), 195)
        self.assertEqual(self.balance(2), 945)
        self.assertEqual(self.service.get_lottery_state()["jackpot"], 50)
        self.assertFalse(self.service.pending_credit_ids())

    async def test_migrating_existing_round_does_not_replay_paid_users(self):
        state = {"pending_settlement": {
            "round_id": "old", "number": "07", "payouts": {"1": 100, "2": 100}, "paid_user_ids": ["1"],
        }}
        self.service.save_lottery_state(0, state)
        self.db.set_user_data(2, 0, "economy_history", [{"type": "彩票派彩", "detail": "彩票輪次 old，中獎號碼 07"}])
        await self.cog._settle_lottery_scope(0)
        self.assertFalse(self.service.pending_credit_ids())
        self.assertEqual([self.balance(i) for i in (1, 2)], [1000, 1000])
