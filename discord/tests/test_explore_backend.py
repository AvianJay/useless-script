import asyncio
import io
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch


DISCORD_DIR = Path(__file__).resolve().parents[1]
if str(DISCORD_DIR) not in sys.path:
    sys.path.insert(0, str(DISCORD_DIR))

import globalenv

_original_modules = list(globalenv.modules)
globalenv.modules[:] = ["Website"]
try:
    import Explore
finally:
    globalenv.modules[:] = _original_modules

import database
import discord
import economy_integrity
import explore_metrics
from PIL import Image as PILImage

_real_ensure_background_tasks = Explore._ensure_background_tasks
_real_fetch_activity_instance = Explore._fetch_activity_instance


class FakeEconomy:
    GLOBAL_GUILD_ID = 0
    GLOBAL_CURRENCY_NAME = "coin"

    def __init__(self):
        self.balances = {}
        self.fail = False
        self.transactions = []

    def mutate_balance_atomic(self, guild_id, user_id, delta, *, connection=None):
        if self.fail:
            raise RuntimeError("database is locked")
        if connection is not None:
            # Exercise the shared SQLite transaction, including rollback of the payout.
            return economy_integrity.mutate_balance_atomic(
                database.db.db_path, guild_id, user_id, delta, connection=connection,
            )
        before = self.balances.get(user_id, 0.0)
        after = before + delta
        if after < 0:
            return False, before, before
        self.balances[user_id] = after
        return True, before, after

    def get_global_balance(self, user_id):
        return self.balances.get(user_id, 0.0)

    def log_transaction(self, *args):
        self.transactions.append(args)


def fake_bridge_channel(guild_id, rights=None, channel_id=555, **extra):
    """橋接頻道的替身。rights 是 {user_id: (看得到, 能發言, 能看歷史)}；不在裡面的人不是伺服器成員。"""
    rights = {str(uid): value for uid, value in (rights or {}).items()}
    members = {int(uid): SimpleNamespace(id=int(uid)) for uid in rights}
    guild = SimpleNamespace(id=int(guild_id), get_member=lambda uid: members.get(int(uid)))

    def permissions_for(member):
        view, send, history = rights[str(member.id)]
        return SimpleNamespace(view_channel=view, send_messages=send, read_message_history=history)

    return SimpleNamespace(id=channel_id, guild=guild, permissions_for=permissions_for, **extra)


class _FakeRaw:
    def __init__(self, data: bytes):
        self.data = data
        self.closed = False

    def read(self, amt=None, decode_content=None):
        return self.data if amt is None else self.data[:amt]

    def close(self):
        self.closed = True


def fake_icon_response(body: bytes, status: int = 200, content_type: str = "image/png"):
    """真的 requests.Response（關閉行為和 requests 一樣），內文來自假的 raw。"""
    response = Explore.requests.Response()
    response.status_code = status
    response.headers["Content-Type"] = content_type
    response.raw = _FakeRaw(body)
    return response


class ExploreBackendTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # database.py leaves SQLite handles to the garbage collector, which keeps the file
        # locked on Windows; a leftover temp file must not fail the test.
        self.tempdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tempdir.cleanup)
        self._old_db_path = database.db.db_path
        database.db.db_path = str(Path(self.tempdir.name) / "explore.db")
        self.addCleanup(setattr, database.db, "db_path", self._old_db_path)
        database.db.init_database()
        Explore.init_db()

        for store in (
            Explore.socket_sessions,
            Explore.space_players,
            Explore.space_presence,
            Explore.auth_tokens,
            Explore._chat_last_sent,
            Explore._icon_cache,
        ):
            store.clear()
        # 登入流量上限是整個程序共用的；每個測試從滿額開始
        login_bucket = getattr(Explore, "_login_bucket", None)
        if login_bucket is not None:
            login_bucket.reset()

        self.economy = FakeEconomy()
        self.metrics = explore_metrics.MetricsBuffer(lambda: database.db.db_path, "testbuild", flush_interval=3600)
        self.emit = AsyncMock()
        for target, name, value in (
            (Explore, "_economy_mod", self.economy),
            (Explore, "_economy_available", True),
            (Explore, "_metrics", self.metrics),
            (Explore.sio, "emit", self.emit),
            (Explore.sio, "enter_room", AsyncMock()),
            (Explore.sio, "leave_room", AsyncMock()),
            (Explore.sio, "disconnect", AsyncMock()),
            # 計時迴圈（共同成長、自動風琴）要在真的伺服器裡才跑；測試直接呼叫 _growth_tick／_sync_space_music
            (Explore, "_ensure_background_tasks", lambda: None),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def add_session(self, sid="sid-1", user_id="42", room=None, token="tok"):
        # 連線的登入 token 要有效：token 過期或不存在時，所有事件都當作未登入
        Explore.auth_tokens.setdefault(token, {"user_id": int(user_id), "guild_ids": set(), "expires_at": time.time() + 3600})
        Explore.socket_sessions[sid] = {
            "user_id": user_id,
            "username": "tester",
            "guild_id": room,
            "music_guild_id": None,
            "auth_token": token,
            "guild_ids": [],
            "platform": "desktop",
            "connected_at": 1.0,
        }
        return sid

    def emitted(self, event):
        return [call for call in self.emit.await_args_list if call.args and call.args[0] == event]

    def metric_rows(self):
        self.metrics.flush()
        with closing(sqlite3.connect(database.db.db_path)) as conn:
            return {
                (metric, dim, bucket): count
                for metric, dim, bucket, count in conn.execute(
                    "SELECT metric, dim, bucket, count FROM explore_metrics_daily"
                )
            }


class RoomScopeTests(ExploreBackendTestCase):
    async def test_chat_send_ignores_client_supplied_guild_id(self):
        sid = self.add_session(room="111")
        forward = AsyncMock()
        with patch.object(Explore, "_forward_chat_to_discord", forward):
            await Explore.on_chat_send(sid, {"guild_id": "999", "text": "hello"})

        messages = self.emitted("chat_message")
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0].kwargs["room"], "111")
        self.assertEqual(messages[0].args[1]["guild_id"], "111")
        forward.assert_awaited_once()
        self.assertEqual(forward.await_args.args[0], "111")

    async def test_chat_send_before_joining_a_room_is_dropped(self):
        sid = self.add_session(room=None)
        forward = AsyncMock()
        with patch.object(Explore, "_forward_chat_to_discord", forward):
            await Explore.on_chat_send(sid, {"guild_id": "999", "text": "hello"})

        self.assertEqual(self.emitted("chat_message"), [])
        forward.assert_not_awaited()

    async def test_move_ignores_client_supplied_guild_id(self):
        sid = self.add_session(room="111")
        await Explore.on_move(sid, {"guild_id": "999", "map_id": 2, "x": 3, "y": 4, "direction": 2})

        self.assertNotIn("999", Explore.space_players)
        self.assertEqual(Explore.space_players["111"]["42"]["x"], 3)
        moved = self.emitted("user_moved")
        self.assertEqual(len(moved), 1)
        self.assertEqual(moved[0].kwargs["room"], "111")

    async def test_move_before_joining_a_room_is_dropped(self):
        sid = self.add_session(room=None)
        await Explore.on_move(sid, {"guild_id": "999", "map_id": 2, "x": 3, "y": 4})

        self.assertEqual(Explore.space_players, {})
        self.assertEqual(self.emitted("user_moved"), [])

    async def test_move_rejects_out_of_range_coordinates(self):
        sid = self.add_session(room="111")
        await Explore.on_move(sid, {"map_id": 2, "x": 10 ** 9, "y": 4})

        self.assertEqual(Explore.space_players, {})
        self.assertEqual(self.emitted("user_moved"), [])

    async def test_edit_map_checks_permission_for_the_joined_room(self):
        sid = self.add_session(room="111")
        is_admin = MagicMock(side_effect=lambda guild_id, user_id: guild_id == "999")
        set_tile = MagicMock()
        with patch.object(Explore, "_is_explore_guild_admin", is_admin), patch.object(Explore, "set_space_tile", set_tile):
            await Explore.on_edit_map(sid, {"guild_id": "999", "x": 1, "y": 1, "z": 0, "tile_id": "5"})

        is_admin.assert_called_once_with("111", "42")
        set_tile.assert_not_called()
        self.assertEqual(self.emitted("map_edited"), [])

    async def test_emote_before_joining_a_room_is_dropped(self):
        sid = self.add_session(room=None)
        await Explore.on_emote(sid, {"guild_id": "999", "balloon_id": 1})
        self.assertEqual(self.emitted("user_emote"), [])


class JoinTests(ExploreBackendTestCase):
    SERVER = {"enabled": True, "require_join": False, "is_public": True, "invite_link": None}

    async def test_leave_or_newer_join_supersedes_slow_membership_lookup(self):
        for next_room in (None, "world"):
            with self.subTest(next_room=next_room):
                sid = self.add_session(room=None)
                self.emit.reset_mock()
                started, resume = threading.Event(), threading.Event()

                def refresh(_sid):
                    started.set()
                    resume.wait(5)
                    return {"111"}, True

                with patch.object(Explore, "get_explore_server", return_value=self.SERVER), \
                        patch.object(Explore, "_refresh_socket_membership", side_effect=refresh):
                    pending = asyncio.create_task(Explore.on_join(sid, {"guild_id": "111", "map_id": 2}))
                    try:
                        self.assertTrue(await asyncio.to_thread(started.wait, 2))
                        if next_room:
                            await Explore.on_join(sid, {"guild_id": next_room, "map_id": 1})
                        else:
                            await Explore.on_leave(sid, {"guild_id": "111"})
                    finally:
                        resume.set()
                        await pending
                self.assertEqual(Explore.socket_sessions[sid]["guild_id"], next_room)
                self.assertNotIn("111", Explore.space_presence)
                self.assertEqual([c.args[1]["guild_id"] for c in self.emitted("joined")],
                                 [next_room] if next_room else [])

    async def test_leave_during_room_entry_cleans_subscription(self):
        sid = self.add_session(room=None)
        started, resume = asyncio.Event(), asyncio.Event()

        async def enter(_sid, _room):
            started.set()
            await resume.wait()

        Explore.sio.enter_room.side_effect = enter
        pending = asyncio.create_task(Explore.on_join(sid, {"guild_id": "world"}))
        await asyncio.wait_for(started.wait(), 2)
        leave = asyncio.create_task(Explore.on_leave(sid, {"guild_id": "world"}))
        await asyncio.sleep(0)
        resume.set()
        await asyncio.gather(pending, leave)
        self.assertIsNone(Explore.socket_sessions[sid]["guild_id"])
        self.assertFalse(self.emitted("joined"))
        Explore.sio.leave_room.assert_awaited_once_with(sid, "world")

    async def test_late_leave_for_previous_room_cannot_cancel_new_join(self):
        sid = self.add_session(room="world")
        started, resume = threading.Event(), threading.Event()

        def refresh(_sid):
            started.set()
            resume.wait(5)
            return {"111"}, True

        with patch.object(Explore, "get_explore_server", return_value=self.SERVER), \
                patch.object(Explore, "_refresh_socket_membership", side_effect=refresh):
            task = asyncio.create_task(Explore.on_join(sid, {"guild_id": "111", "map_id": 2}))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                await Explore.on_leave(sid, {"guild_id": "world"})
            finally:
                resume.set()
                await task
        self.assertEqual(Explore.socket_sessions[sid]["guild_id"], "111")
        self.assertEqual(len(self.emitted("joined")), 1)

    async def test_visit_nonce_survives_transport_reconnect_but_not_new_navigation(self):
        with patch.object(Explore, "get_explore_server", return_value=self.SERVER), \
                patch.object(Explore, "_refresh_socket_membership", return_value=(set(), True)), \
                patch.object(Explore, "_award_souvenir", new_callable=AsyncMock):
            for sid, visit, expected in (("first", "launch-1", 1), ("reconnect", "launch-1", 1),
                                         ("return", "launch-2", 2)):
                self.add_session(sid, "42", room=None)
                await Explore.on_join(sid, {"guild_id": "111", "map_id": 2, "visit_id": visit})
                await Explore.disconnect(sid)
                rows = self.metric_rows()
                self.assertEqual(rows["street", "visit_other", "all"], expected)
                self.assertNotIn(visit, str(rows))

    async def test_membership_refresh_runs_off_the_event_loop(self):
        sid = self.add_session(room=None)
        loop_thread = threading.get_ident()
        seen = {}

        def fake_refresh(_sid):
            seen["thread"] = threading.get_ident()
            return {"111"}, True

        with patch.object(Explore, "get_explore_server", return_value=self.SERVER), \
                patch.object(Explore, "_refresh_socket_membership", fake_refresh):
            await Explore.on_join(sid, {"guild_id": "111", "map_id": 2, "x": 5, "y": 6})

        self.assertIn("thread", seen)
        self.assertNotEqual(seen["thread"], loop_thread)
        self.assertEqual(Explore.socket_sessions[sid]["guild_id"], "111")
        self.assertEqual(len(self.emitted("joined")), 1)
        joined_others = self.emitted("user_joined")
        self.assertEqual(joined_others[0].args[1]["x"], 5)

    async def test_disconnect_during_membership_refresh_does_not_join(self):
        sid = self.add_session(room=None)

        def fake_refresh(_sid):
            Explore.socket_sessions.pop(sid, None)
            return {"111"}, True

        with patch.object(Explore, "get_explore_server", return_value=self.SERVER), \
                patch.object(Explore, "_refresh_socket_membership", fake_refresh):
            await Explore.on_join(sid, {"guild_id": "111", "map_id": 2})

        self.assertEqual(Explore.space_players, {})
        self.assertEqual(self.emitted("joined"), [])

    async def test_disconnect_during_room_entry_cannot_restore_a_ghost_player(self):
        sid = self.add_session(room=None)

        async def disconnect_before_entry_finishes(sid, room):
            await Explore.disconnect(sid)

        Explore.sio.enter_room.side_effect = disconnect_before_entry_finishes
        await Explore.on_join(sid, {"guild_id": "world"})
        self.assertFalse(Explore.space_presence)
        self.assertFalse(Explore.space_players)
        self.assertFalse(self.emitted("joined"))

    async def test_only_last_socket_departure_removes_player(self):
        for departure in ("disconnect", "leave", "switch", "evict"):
            with self.subTest(departure=departure):
                old = self.add_session("old", "42", room=None)
                current = self.add_session("current", "42", room=None)
                with patch.object(Explore, "get_explore_server", return_value=self.SERVER), \
                        patch.object(Explore, "_refresh_socket_membership", return_value=({"111"}, True)), \
                        patch.object(Explore, "_get_chat_bridge_channel", return_value=None):
                    for sid in (old, current):
                        await Explore.on_join(sid, {"guild_id": "111", "map_id": 2})
                player = Explore.space_players["111"]["42"]
                self.emit.reset_mock()
                if departure == "disconnect":
                    await Explore.disconnect(old)
                elif departure == "leave":
                    await Explore.on_leave(old)
                elif departure == "switch":
                    await Explore.on_join(old, {"guild_id": "world"})
                else:
                    await Explore._evict_from_space(old, "111", {"message": "Forbidden"})
                self.assertFalse(self.emitted("user_left"))
                self.assertEqual(Explore.space_presence["111"], {"42"})
                await Explore.on_move(current, {"map_id": 2, "x": 4, "y": 5})
                self.assertIs(Explore.space_players["111"]["42"], player)
                self.assertTrue(player["member"])
                self.assertEqual(player["x"], 4)
                await Explore.disconnect(current)
                self.assertNotIn("111", Explore.space_presence)
                self.assertNotIn("111", Explore.space_players)
                self.assertEqual(len(self.emitted("user_left")), 1)
                if departure == "switch":
                    self.assertEqual(Explore.space_presence["world"], {"42"})
                await Explore.disconnect(old)

    async def test_non_member_cannot_join_private_space(self):
        sid = self.add_session(room=None)
        server = dict(self.SERVER, is_public=False)
        with patch.object(Explore, "get_explore_server", return_value=server), \
                patch.object(Explore, "_refresh_socket_membership", return_value=(set(), True)):
            await Explore.on_join(sid, {"guild_id": "111", "map_id": 2})

        self.assertIsNone(Explore.socket_sessions[sid]["guild_id"])
        self.assertEqual(self.emitted("error")[0].args[1]["message"], "Forbidden")


class QuestRewardTests(ExploreBackendTestCase):
    QUEST = "vill_rat"

    def reward(self):
        return int(Explore.QUEST_CATALOG[self.QUEST]["reward_coins"])

    def balance(self):
        return database.db.get_user_data(42, 0, "economy_balance", 0)

    async def test_failed_payout_leaves_the_quest_claimable(self):
        self.economy.fail = True
        ok, _error = Explore.complete_user_quest(42, self.QUEST)
        self.assertFalse(ok)
        self.assertNotIn(self.QUEST, Explore.get_user_completed_quests(42))

        self.economy.fail = False
        ok, result = Explore.complete_user_quest(42, self.QUEST)
        self.assertTrue(ok)
        self.assertEqual(result["coins"], self.reward())
        self.assertEqual(self.balance(), self.reward())
        self.assertIn(self.QUEST, Explore.get_user_completed_quests(42))

    async def test_quest_pays_exactly_once(self):
        self.assertTrue(Explore.complete_user_quest(42, self.QUEST)[0])
        ok, _error = Explore.complete_user_quest(42, self.QUEST)
        self.assertFalse(ok)
        self.assertEqual(self.balance(), self.reward())
        self.assertEqual(len(self.economy.transactions), 1)

    def block_write(self, key):
        with closing(database.db.get_connection()) as conn, conn:
            conn.executescript(f"""
                DROP TRIGGER IF EXISTS fail_write;
                CREATE TRIGGER fail_write BEFORE INSERT ON user_data
                WHEN NEW.data_key = '{key}' BEGIN SELECT RAISE(ABORT, 'fixture'); END;
            """)

    async def test_unpersisted_completion_or_xp_rolls_the_payout_back(self):
        for key in (Explore.EXPLORE_QUESTS_KEY, Explore.EXPLORE_XP_KEY):
            with self.subTest(key=key):
                self.block_write(key)
                ok, _error = Explore.complete_user_quest(42, self.QUEST)
                self.assertFalse(ok)
                self.assertEqual(self.balance(), 0)
                self.assertEqual(Explore.get_user_xp(42), 0)
                self.assertNotIn(self.QUEST, Explore.get_user_completed_quests(42))
                self.assertEqual(self.economy.transactions, [])
        with closing(database.db.get_connection()) as conn, conn:
            conn.execute("DROP TRIGGER fail_write")
        self.assertTrue(Explore.complete_user_quest(42, self.QUEST)[0])
        self.assertFalse(Explore.complete_user_quest(42, self.QUEST)[0])
        self.assertEqual(self.balance(), self.reward())
        self.assertEqual(Explore.get_user_xp(42), Explore.QUEST_CATALOG[self.QUEST]["reward_xp"])

    async def test_failed_chat_xp_does_not_consume_cooldown_or_announce_level(self):
        self.block_write(Explore.EXPLORE_XP_KEY)
        with patch.object(Explore, "_xp_cooldowns", {}):
            self.assertEqual(Explore.add_user_xp(42, 25, source="chat", cooldown=60), (0, 1, False))
            with closing(database.db.get_connection()) as conn, conn:
                conn.execute("DROP TRIGGER fail_write")
            self.assertEqual(Explore.add_user_xp(42, 25, source="chat", cooldown=60), (25, 2, True))
            self.assertEqual(Explore.add_user_xp(42, 25, source="chat", cooldown=60), (25, 2, False))

    async def test_simultaneous_quest_claims_and_chat_preserve_xp(self):
        Explore.add_user_xp(42, 10)
        first, second, *_ = await asyncio.gather(
            asyncio.to_thread(Explore.complete_user_quest, 42, self.QUEST),
            asyncio.to_thread(Explore.complete_user_quest, 42, self.QUEST),
            *(asyncio.to_thread(Explore.add_user_xp, 42, 2) for _ in range(5)),
        )
        self.assertCountEqual([first[0], second[0]], [True, False])
        self.assertEqual(self.balance(), self.reward())
        self.assertEqual(Explore.get_user_xp(42), 20 + Explore.QUEST_CATALOG[self.QUEST]["reward_xp"])

    async def test_quest_completes_without_coins_when_economy_is_absent(self):
        with patch.object(Explore, "_economy_available", False):
            ok, result = Explore.complete_user_quest(42, self.QUEST)
        self.assertTrue(ok)
        self.assertEqual(result["coins"], 0)
        self.assertIn(self.QUEST, Explore.get_user_completed_quests(42))


class HttpRouteTests(ExploreBackendTestCase):
    def setUp(self):
        super().setUp()
        self.client = Explore.app.test_client()
        token = Explore._issue_explore_auth_token(42, "tester", set())
        self.headers = {"Authorization": f"Bearer {token}"}
        self.paid_skin = next(skin for skin in Explore.SKIN_CATALOG if int(skin.get("price") or 0) > 0)

    async def test_save_write_failure_is_not_reported_as_success(self):
        url = "/api/explore/me/save-data"
        saved = self.client.post(url, json={"map_id": 7, "x": 4, "y": 3}, headers=self.headers)
        self.assertTrue(saved.get_json()["success"])
        with patch.object(Explore, "set_user_data", return_value=False):
            failed = self.client.post(url, json={"map_id": 11, "x": 5, "y": 9}, headers=self.headers)
        self.assertEqual(failed.status_code, 503)
        self.assertFalse(failed.get_json()["success"])
        self.assertTrue(failed.get_json()["error"])
        self.assertEqual(self.client.get(url, headers=self.headers).get_json()["map_id"], 7)

    async def test_stale_tab_cannot_replace_progress_and_duplicate_retry_is_safe(self):
        url = "/api/explore/me/save-data"
        self.assertEqual(self.client.get(url, headers=self.headers).get_json()["revision"], 0)
        payload = {"map_id": 11, "variables": {"13": 2}, "expected_revision": 0}
        saved = self.client.post(url, json=payload, headers=self.headers).get_json()
        self.assertEqual(saved["revision"], 1)
        retried = self.client.post(url, json=payload, headers=self.headers).get_json()
        self.assertEqual(retried, saved)
        stale = self.client.post(url, json={**payload, "variables": {"13": 1}}, headers=self.headers)
        self.assertEqual(stale.status_code, 409)
        self.assertFalse(stale.get_json()["success"])
        self.assertEqual(self.client.get(url, headers=self.headers).get_json()["variables"], {"13": 2})

    async def test_only_one_concurrent_save_can_advance_a_revision(self):
        def save(value):
            try:
                return Explore.set_explore_save_data(42, {"x": value, "expected_revision": 0})["x"]
            except Explore.SaveConflict:
                return None

        results = await asyncio.gather(asyncio.to_thread(save, 1), asyncio.to_thread(save, 2))
        self.assertEqual(results.count(None), 1)
        _, data = Explore.get_explore_save_data(42)
        self.assertIn(data["x"], results)
        self.assertEqual(data["revision"], 1)

    async def test_skin_purchase_charges_and_grants(self):
        price = int(self.paid_skin["price"])
        self.economy.balances[42] = price + 10
        response = self.client.post("/api/explore/skins/buy", json={"skin_id": self.paid_skin["id"]}, headers=self.headers)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.economy.balances[42], 10)
        self.assertTrue(Explore.user_owns_skin(42, self.paid_skin["id"]))

    async def test_skin_purchase_refunds_when_the_grant_fails(self):
        price = int(self.paid_skin["price"])
        self.economy.balances[42] = price
        with patch.object(Explore, "add_user_owned_skin", side_effect=RuntimeError("disk full")):
            response = self.client.post("/api/explore/skins/buy", json={"skin_id": self.paid_skin["id"]}, headers=self.headers)

        self.assertEqual(response.status_code, 500)
        self.assertEqual(self.economy.balances[42], price)
        self.assertFalse(Explore.user_owns_skin(42, self.paid_skin["id"]))

    async def test_guild_icon_rejects_non_numeric_id(self):
        response = self.client.get("/api/explore/icon/guild/not-a-number")
        self.assertEqual(response.status_code, 404)

    async def test_guild_icon_uses_timeout_and_caches(self):
        guild = SimpleNamespace(id=111, icon=SimpleNamespace(key="abc", url="https://cdn.example/icon.png"))
        upstream = fake_icon_response(b"PNGDATA")
        with patch.object(Explore.bot, "get_guild", return_value=guild), \
                patch.object(Explore.requests, "get", return_value=upstream) as fake_get:
            first = self.client.get("/api/explore/icon/guild/111")
            second = self.client.get("/api/explore/icon/guild/111")

        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.data, b"PNGDATA")
        self.assertEqual(second.data, b"PNGDATA")
        fake_get.assert_called_once()
        self.assertEqual(fake_get.call_args.kwargs["timeout"], Explore.ICON_FETCH_TIMEOUT_SECONDS)

    async def test_guild_icon_rejects_oversized_body(self):
        guild = SimpleNamespace(id=111, icon=SimpleNamespace(key="big", url="https://cdn.example/icon.png"))
        upstream = fake_icon_response(b"x" * (Explore.ICON_MAX_BYTES + 1))
        with patch.object(Explore.bot, "get_guild", return_value=guild), \
                patch.object(Explore.requests, "get", return_value=upstream):
            response = self.client.get("/api/explore/icon/guild/111")
        self.assertEqual(response.status_code, 502)

    async def test_guild_icon_closes_the_upstream_response(self):
        # stream=True 的回應要關掉，連線才會釋放：成功、上游錯誤、過大三條路都一樣
        cases = (
            ("ok", fake_icon_response(b"PNGDATA"), 200),
            ("upstream-error", fake_icon_response(b"", status=500), 502),
            ("too-big", fake_icon_response(b"x" * (Explore.ICON_MAX_BYTES + 1)), 502),
        )
        for key, upstream, expected in cases:
            with self.subTest(key):
                guild = SimpleNamespace(id=111, icon=SimpleNamespace(key=key, url="https://cdn.example/icon.png"))
                with patch.object(Explore.bot, "get_guild", return_value=guild), \
                        patch.object(Explore.requests, "get", return_value=upstream):
                    response = self.client.get("/api/explore/icon/guild/111")
                self.assertEqual(response.status_code, expected)
                self.assertTrue(upstream.raw.closed)


class LoginSessionTests(ExploreBackendTestCase):
    def setUp(self):
        super().setUp()
        self.client = Explore.app.test_client()
        self.exchange = MagicMock(return_value=SimpleNamespace(status_code=200, json=lambda: {"access_token": "discord-abc"}))
        self.verify = MagicMock(return_value={"id": "42", "username": "tester"})
        self.guilds = MagicMock(return_value={"111", "222"})
        for name, value in (
            ("_verify_discord_user_token", self.verify),
            ("_fetch_discord_user_guild_ids", self.guilds),
        ):
            patcher = patch.object(Explore, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(Explore.requests, "post", self.exchange)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_code_login_returns_everything_in_one_response(self):
        Explore.set_user_skin(42, "People1:0")
        Explore.set_explore_save_data(42, {"map_id": 11, "x": 23, "y": 23, "switches": {"4": True}})
        Explore.set_user_data(0, 42, Explore.EXPLORE_QUESTS_KEY, ["vill_rat"])

        response = self.client.post("/api/explore/auth/session", json={"code": "abc"})
        body = response.get_json()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(body["discord_token"], "discord-abc")
        self.assertEqual(body["user"], {"id": "42", "name": "tester", "skin_id": "People1:0", "locale": "zh-TW"})
        self.assertTrue(body["save"]["has_save"])
        self.assertEqual(body["save"]["switches"], {"4": True})
        self.assertEqual(body["quests"]["completed"], ["vill_rat"])
        entry = Explore.auth_tokens[body["auth_token"]]
        self.assertEqual(entry["user_id"], 42)
        self.assertEqual(entry["guild_ids"], {"111", "222"})
        self.assertEqual(entry["discord_token"], "discord-abc")
        self.exchange.assert_called_once()
        self.verify.assert_called_once_with("discord-abc")
        self.guilds.assert_called_once_with("discord-abc")

    async def test_new_player_gets_an_empty_save(self):
        body = self.client.post("/api/explore/auth/session", json={"code": "abc"}).get_json()
        self.assertFalse(body["save"]["has_save"])
        self.assertEqual(body["quests"]["completed"], [])

    async def test_discord_token_login_skips_the_exchange_and_is_not_echoed(self):
        response = self.client.post("/api/explore/auth/session", json={"discord_token": "discord-abc"})
        body = response.get_json()

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("discord_token", body)
        self.assertIn(body["auth_token"], Explore.auth_tokens)
        self.exchange.assert_not_called()

    async def test_rejected_code_is_unauthorized(self):
        self.exchange.return_value = SimpleNamespace(status_code=400, json=lambda: {"error": "invalid_grant"})
        response = self.client.post("/api/explore/auth/session", json={"code": "stale"})

        self.assertEqual(response.status_code, 401)
        self.verify.assert_not_called()
        self.assertEqual(Explore.auth_tokens, {})

    async def test_unreachable_discord_is_a_gateway_error(self):
        self.exchange.side_effect = Explore.requests.ConnectionError("down")
        response = self.client.post("/api/explore/auth/session", json={"code": "abc"})
        self.assertEqual(response.status_code, 502)

    async def test_expired_discord_token_is_unauthorized(self):
        self.verify.return_value = None
        response = self.client.post("/api/explore/auth/session", json={"discord_token": "expired"})

        self.assertEqual(response.status_code, 401)
        self.assertEqual(Explore.auth_tokens, {})

    async def test_missing_credentials_is_a_bad_request(self):
        response = self.client.post("/api/explore/auth/session", json={})
        self.assertEqual(response.status_code, 400)

    async def test_guild_lookup_failure_still_logs_in(self):
        self.guilds.side_effect = RuntimeError("boom")
        response = self.client.post("/api/explore/auth/session", json={"code": "abc"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Explore.auth_tokens[response.get_json()["auth_token"]]["guild_ids"], set())

    async def test_legacy_authenticate_keeps_its_response_shape(self):
        response = self.client.post("/api/explore/authenticate", json={"code": "abc"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"token": "discord-abc"})

        self.exchange.return_value = SimpleNamespace(status_code=400, json=lambda: {})
        self.assertEqual(self.client.post("/api/explore/authenticate", json={"code": "abc"}).status_code, 500)


class LocaleTests(ExploreBackendTestCase):
    """The game follows the player's Yee Bot language, on the client and in API answers."""

    def setUp(self):
        super().setUp()
        self.client = Explore.app.test_client()
        # i18n caches language settings per process; every test starts from a fresh database.
        for cache in (Explore.i18n._user_locale_cache, Explore.i18n._last_locale_cache):
            cache.clear()
            self.addCleanup(cache.clear)
        for name, value in (
            ("_verify_discord_user_token", MagicMock(return_value={"id": "42", "username": "tester"})),
            ("_fetch_discord_user_guild_ids", MagicMock(return_value=set())),
        ):
            patcher = patch.object(Explore, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def login(self):
        return self.client.post("/api/explore/auth/session", json={"discord_token": "discord-abc"}).get_json()

    def quest_names(self, body):
        return {quest["id"]: quest["name"] for quest in body["quests"]}

    async def test_login_reports_the_bot_language_and_localizes_the_payload(self):
        zh = self.login()
        Explore.i18n.set_user_locale(42, "en")
        en = self.login()

        self.assertEqual(zh["user"]["locale"], "zh-TW")
        self.assertEqual(en["user"]["locale"], "en")
        self.assertNotEqual(self.quest_names(zh["quests"]), self.quest_names(en["quests"]))

    async def test_api_answers_in_the_player_language_not_the_browser_language(self):
        Explore.i18n.set_user_locale(42, "en")
        session = self.login()
        headers = {"Authorization": f"Bearer {session['auth_token']}", "Accept-Language": "ja"}

        quests = self.client.get("/api/explore/quests", headers=headers).get_json()
        me = self.client.get("/api/explore/me", headers=headers).get_json()

        self.assertEqual(self.quest_names(quests), self.quest_names(session["quests"]))
        self.assertEqual(me["locale"], "en")

    async def test_language_is_fixed_for_the_session(self):
        session = self.login()
        Explore.i18n.set_user_locale(42, "ja")
        headers = {"Authorization": f"Bearer {session['auth_token']}"}

        self.assertEqual(self.client.get("/api/explore/me", headers=headers).get_json()["locale"], "zh-TW")
        self.assertEqual(self.login()["user"]["locale"], "ja")


class SpaceObjectTests(ExploreBackendTestCase):
    GUILD = "111"
    ADMIN = "1"
    CATALOG = {
        "chair": {"id": "chair", "fw": 1, "fh": 1},
        "table": {"id": "table", "fw": 2, "fh": 1},
        "bed": {"id": "bed", "fw": 1, "fh": 2},
    }

    def setUp(self):
        super().setUp()
        for name, value in (
            ("_furniture_catalog", dict(self.CATALOG)),
            ("_space_map_size", (23, 13)),
            ("_is_explore_guild_admin", lambda guild_id, user_id: str(user_id) == self.ADMIN),
        ):
            patcher = patch.object(Explore, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def join(self, user_id, *, member=True):
        sid = self.add_session(sid=f"sid-{user_id}", user_id=user_id, room=self.GUILD)
        Explore.socket_sessions[sid]["guild_ids"] = [self.GUILD] if member else []
        return sid

    def decor_errors(self):
        return [call.args[1]["code"] for call in self.emitted("decor_error")]

    async def place(self, sid, item_id, x, y):
        await Explore.on_object_place(sid, {"item_id": item_id, "x": x, "y": y})

    async def test_admin_places_object_and_room_is_told(self):
        await self.place(self.join(self.ADMIN), "table", 3, 4)

        stored = Explore.get_space_objects(self.GUILD)
        self.assertEqual([(o["item_id"], o["x"], o["y"], o["placed_by"]) for o in stored], [("table", 3, 4, "1")])
        placed = self.emitted("object_placed")
        self.assertEqual(len(placed), 1)
        self.assertEqual(placed[0].kwargs["room"], self.GUILD)
        self.assertNotIn("skip_sid", placed[0].kwargs)  # 放的人也要收到，才知道新物件的 id
        self.assertEqual(placed[0].args[1]["object"]["id"], stored[0]["id"])

    async def test_members_need_the_server_to_allow_decorating(self):
        member = self.join("2")
        await self.place(member, "chair", 3, 4)
        self.assertEqual(self.decor_errors(), ["forbidden"])
        self.assertEqual(Explore.get_space_objects(self.GUILD), [])

        Explore._update_explore_server_config(int(self.GUILD), member_decor=True)
        await self.place(member, "chair", 3, 4)
        self.assertEqual(len(Explore.get_space_objects(self.GUILD)), 1)

    async def test_visitors_cannot_decorate_even_when_members_can(self):
        Explore._update_explore_server_config(int(self.GUILD), member_decor=True)
        await self.place(self.join("3", member=False), "chair", 3, 4)
        self.assertEqual(self.decor_errors(), ["forbidden"])

    async def test_member_limit_and_admin_exemption(self):
        Explore._update_explore_server_config(int(self.GUILD), member_decor=True)
        member, admin = self.join("2"), self.join(self.ADMIN)
        for x in range(Explore.SPACE_MEMBER_OBJECT_LIMIT + 1):
            await self.place(member, "chair", x, 5)
        self.assertEqual(self.decor_errors(), ["member_limit"])
        for x in range(3):
            await self.place(admin, "chair", x, 7)
        self.assertEqual(len(Explore.get_space_objects(self.GUILD)), Explore.SPACE_MEMBER_OBJECT_LIMIT + 3)

    async def test_space_limit(self):
        admin = self.join(self.ADMIN)
        with patch.object(Explore, "SPACE_OBJECT_LIMIT", 2):
            for x in range(3):
                await self.place(admin, "chair", x, 5)
        self.assertEqual(self.decor_errors(), ["space_full"])

    async def test_rejects_overlap_bounds_reserved_cells_and_unknown_items(self):
        admin = self.join(self.ADMIN)
        await self.place(admin, "bed", 5, 5)          # 佔 (5,5) 與 (5,6)
        await self.place(admin, "table", 4, 6)        # 和床的下半部重疊
        await self.place(admin, "table", 22, 0)       # 右邊超出地圖
        await self.place(admin, "bed", 11, 10)        # 蓋到出生點
        await self.place(admin, "rocket", 1, 1)
        await self.place(admin, "table", 3, 6)        # 剛好貼在床的左邊，可以放
        self.assertEqual(self.decor_errors(), ["occupied", "out_of_bounds", "reserved", "unknown_item"])
        self.assertEqual(len(Explore.get_space_objects(self.GUILD)), 2)

    async def test_bad_payloads_are_ignored(self):
        admin = self.join(self.ADMIN)
        await Explore.on_object_place(admin, {"item_id": "chair", "x": "a", "y": 1})
        await Explore.on_object_place(admin, None)
        await Explore.on_object_remove(admin, {"id": "x"})
        self.assertEqual(self.emitted("object_placed"), [])
        self.assertEqual(self.emitted("object_removed"), [])

    async def test_world_and_lobbyless_sessions_cannot_place(self):
        sid = self.add_session(sid="sid-w", user_id=self.ADMIN, room="world")
        await self.place(sid, "chair", 1, 1)
        sid = self.add_session(sid="sid-n", user_id=self.ADMIN, room=None)
        await self.place(sid, "chair", 1, 1)
        self.assertEqual(self.emitted("object_placed"), [])
        self.assertEqual(Explore.get_space_objects(self.GUILD), [])

    async def test_remove_rules(self):
        Explore._update_explore_server_config(int(self.GUILD), member_decor=True)
        member, other, admin = self.join("2"), self.join("4"), self.join(self.ADMIN)
        await self.place(member, "chair", 1, 1)
        await self.place(member, "chair", 2, 1)
        first, second = (o["id"] for o in Explore.get_space_objects(self.GUILD))

        await Explore.on_object_remove(other, {"id": first})
        self.assertEqual(self.decor_errors(), ["not_owner"])
        # 成員佈置被關掉之後，自己放的東西還是可以收回
        Explore._update_explore_server_config(int(self.GUILD), member_decor=False)
        await Explore.on_object_remove(member, {"id": first})
        await Explore.on_object_remove(admin, {"id": second})
        await Explore.on_object_remove(admin, {"id": second})
        self.assertEqual(self.decor_errors(), ["not_owner", "not_found"])
        self.assertEqual(Explore.get_space_objects(self.GUILD), [])
        removed = self.emitted("object_removed")
        self.assertEqual([call.args[1]["id"] for call in removed], [first, second])
        self.assertEqual(removed[0].kwargs["room"], self.GUILD)

    async def test_objects_are_scoped_to_their_space(self):
        await self.place(self.join(self.ADMIN), "chair", 1, 1)
        sid = self.add_session(sid="sid-other", user_id=self.ADMIN, room="222")
        object_id = Explore.get_space_objects(self.GUILD)[0]["id"]
        await Explore.on_object_remove(sid, {"id": object_id})
        self.assertEqual(self.decor_errors(), ["not_found"])
        self.assertEqual(Explore.get_space_objects("222"), [])

    async def test_decor_settings_are_admin_only_and_persist(self):
        await Explore.on_decor_settings(self.join("2"), {"member_decor": True})
        self.assertEqual(self.decor_errors(), ["forbidden"])
        self.assertFalse(Explore.get_explore_server(int(self.GUILD))["member_decor"])

        await Explore.on_decor_settings(self.join(self.ADMIN), {"member_decor": True})
        self.assertTrue(Explore.get_explore_server(int(self.GUILD))["member_decor"])
        settings = self.emitted("space_settings")
        self.assertEqual(settings[0].args[1], {"guild_id": self.GUILD, "member_decor": True, "voice_board": True})
        self.assertEqual(settings[0].kwargs["room"], self.GUILD)

    async def test_space_endpoint_returns_objects_and_rights(self):
        await self.place(self.join(self.ADMIN), "table", 3, 4)
        client = Explore.app.test_client()

        def fetch(user_id, guild_ids):
            token = Explore._issue_explore_auth_token(int(user_id), "tester", set(guild_ids))
            with patch.object(Explore, "_refresh_explore_auth_guild_ids", return_value=None):
                return client.get(f"/api/explore/space/{self.GUILD}", headers={"Authorization": f"Bearer {token}"})

        admin = fetch(self.ADMIN, [self.GUILD]).get_json()
        self.assertEqual([o["item_id"] for o in admin["objects"]], ["table"])
        self.assertEqual(admin["decor"]["can_decorate"], True)
        self.assertEqual(admin["decor"]["can_manage"], True)

        member = fetch("2", [self.GUILD]).get_json()["decor"]
        self.assertEqual((member["can_decorate"], member["can_manage"], member["is_member"]), (False, False, True))
        Explore._update_explore_server_config(int(self.GUILD), member_decor=True)
        member = fetch("2", [self.GUILD]).get_json()["decor"]
        self.assertEqual((member["can_decorate"], member["member_decor"]), (True, True))

    async def test_objects_of_items_dropped_from_the_catalog_are_hidden(self):
        await self.place(self.join(self.ADMIN), "chair", 1, 1)
        with patch.object(Explore, "_furniture_catalog", {"table": self.CATALOG["table"]}):
            self.assertEqual(Explore.get_space_objects(self.GUILD), [])


class FurnitureCatalogFileTests(unittest.TestCase):
    def test_game_catalog_loads(self):
        if not Path(Explore.EXPLORE_FURNITURE_PATH).is_file():
            self.skipTest("Explore 子模組沒有 checkout")
        catalog = Explore._load_furniture_catalog()
        self.assertGreaterEqual(len(catalog), 30)
        plain = {"wall": False, "emoji": False, "sticker": False, "voice": False, "music": False, "souvenir": False}
        self.assertEqual(catalog["sofa"], {"id": "sofa", "fw": 4, "fh": 1, "seat": True, "board": False, "unlock": 0, **plain})
        self.assertEqual(catalog["bed_double"], {"id": "bed_double", "fw": 2, "fh": 2, "seat": True, "board": False, "unlock": 0, **plain})
        self.assertFalse(catalog["bookshelf"]["seat"])
        self.assertEqual(catalog["guestbook"], {"id": "guestbook", "fw": 2, "fh": 1, "seat": False, "board": True, "unlock": 0, **plain})
        # 掛畫：掛在牆上、要選表情符號，一開始就能擺
        self.assertEqual(
            catalog["emoji_frame"],
            {"id": "emoji_frame", "fw": 1, "fh": 1, "seat": False, "board": False, "unlock": 0, "wall": True, "emoji": True, "sticker": False, "voice": False, "music": False, "souvenir": False},
        )
        # 貼圖海報：一樣掛在牆上，要選貼圖
        self.assertEqual(
            catalog["sticker_poster"],
            {"id": "sticker_poster", "fw": 1, "fh": 1, "seat": False, "board": False, "unlock": 0, "wall": True, "emoji": False, "sticker": True, "voice": False, "music": False, "souvenir": False},
        )
        # 語音看板：掛在牆上、兩格寬
        self.assertEqual(
            catalog["voice_board"],
            {"id": "voice_board", "fw": 2, "fh": 1, "seat": False, "board": False, "unlock": 0, "wall": True, "emoji": False, "sticker": False, "voice": True, "music": False, "souvenir": False},
        )
        # 自動風琴：顯示 Yee 在這個伺服器播的歌（個人房間不能擺）
        self.assertEqual([item_id for item_id, item in catalog.items() if item["music"]], ["orchestrion"])
        self.assertEqual(
            [item_id for item_id, item in catalog.items() if item["wall"] or item["emoji"] or item["sticker"] or item["voice"]],
            ["emoji_frame", "sticker_poster", "voice_board", "souvenir_new_year_banner"],
        )
        # 紀念品：後端給的三件都在目錄裡，不看解鎖；農曆新年的新春掛飾掛在牆上，其他放在地上
        souvenirs = [item_id for item_id, item in catalog.items() if item["souvenir"]]
        self.assertEqual(
            souvenirs[:3], [Explore.SOUVENIR_TRAVELER, Explore.SOUVENIR_MASCOT_FRIEND, Explore.SOUVENIR_PARTY],
        )
        # 季節活動的紀念品也在目錄裡
        for season in Explore._load_seasons():
            if season["souvenir"]:
                self.assertIn(season["souvenir"], souvenirs)
        # 打完章節給的紀念品也在目錄裡
        for item_id in Explore.QUEST_SOUVENIRS.values():
            self.assertIn(item_id, souvenirs)
        for item_id in souvenirs:
            self.assertEqual(
                {key: catalog[item_id][key] for key in ("unlock", "wall", "seat", "board", "fw", "fh")},
                {"unlock": 0, "wall": item_id == "souvenir_new_year_banner", "seat": False, "board": False, "fw": 1, "fh": 1},
            )

    def test_game_catalog_unlocks(self):
        if not Path(Explore.EXPLORE_FURNITURE_PATH).is_file():
            self.skipTest("Explore 子模組沒有 checkout")
        catalog = Explore._load_furniture_catalog()
        locked = sorted((item["unlock"], item_id) for item_id, item in catalog.items() if item["unlock"])
        self.assertGreaterEqual(len(locked), 8)
        self.assertEqual(locked[0][0], 1)
        self.assertEqual(len({hours for hours, _ in locked}), len(locked))  # 每個門檻解鎖一件
        # 原本就有的家具不上鎖，已經擺好的也不受影響
        for item_id in ("sofa", "bookshelf", "guestbook", "throne", "piano", "statue_gold"):
            self.assertEqual(catalog[item_id]["unlock"], 0)

    def test_bad_catalog_files_load_as_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "catalog.json"
            self.assertEqual(Explore._load_furniture_catalog(str(path)), {})
            path.write_text('{"items": [{"id": "big", "fw": 40}, {"fw": 1}, "x", {"id": "ok"}]}', encoding="utf-8")
            self.assertEqual(
                Explore._load_furniture_catalog(str(path)),
                {"ok": {"id": "ok", "fw": 1, "fh": 1, "seat": False, "board": False, "unlock": 0, "wall": False, "emoji": False, "sticker": False, "voice": False, "music": False, "souvenir": False}},
            )
            # 同時寫 emoji 和 sticker 的算掛畫，不會兩種都要
            path.write_text('{"items": [{"id": "both", "emoji": true, "sticker": true}]}', encoding="utf-8")
            both = Explore._load_furniture_catalog(str(path))["both"]
            self.assertEqual((both["emoji"], both["sticker"]), (True, False))
            path.write_text('{"items": [{"id": "typo", "unlock": "soon"}, {"id": "neg", "unlock": -3}]}', encoding="utf-8")
            self.assertEqual(list(Explore._load_furniture_catalog(str(path))), ["neg"])
            self.assertEqual(Explore._load_furniture_catalog(str(path))["neg"]["unlock"], 0)
            # 紀念品看的是有沒有拿到；寫了 unlock 也不上鎖
            path.write_text('{"items": [{"id": "souvenir_x", "souvenir": true, "unlock": 5}]}', encoding="utf-8")
            souvenir = Explore._load_furniture_catalog(str(path))["souvenir_x"]
            self.assertEqual((souvenir["souvenir"], souvenir["unlock"]), (True, 0))


def fake_emoji(emoji_id, name, *, managed=False, roles=(), available=True, animated=False):
    return SimpleNamespace(id=int(emoji_id), name=name, managed=managed, roles=list(roles), available=available, animated=animated)


class PaintingTests(ExploreBackendTestCase):
    """表情符號掛畫：伺服器自己的表情符號掛在牆上。"""

    GUILD = "111"
    ADMIN = "1"
    CATALOG = {
        "chair": {"id": "chair", "fw": 1, "fh": 1},
        "emoji_frame": {"id": "emoji_frame", "fw": 1, "fh": 1, "wall": True, "emoji": True},
    }

    def setUp(self):
        super().setUp()
        self.guild = SimpleNamespace(
            id=int(self.GUILD),
            emojis=(
                fake_emoji(30, "Zebra"),
                fake_emoji(10, "apple", animated=True),
                fake_emoji(20, "twitch_sub", managed=True),       # 整合服務管理的
                fake_emoji(40, "mods_only", roles=["role"]),      # 限定身分組
                fake_emoji(50, "lost_boost", available=False),    # 加成等級掉了暫時不能用
                fake_emoji(60, "banana"),
            ),
        )
        for target, name, value in (
            (Explore, "_furniture_catalog", dict(self.CATALOG)),
            (Explore, "_space_map_size", (23, 13)),
            (Explore, "_is_explore_guild_admin", lambda guild_id, user_id: str(user_id) == self.ADMIN),
            (Explore.bot, "get_guild", lambda guild_id: self.guild if int(guild_id) == int(self.GUILD) else None),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = Explore.app.test_client()

    def join(self, user_id, *, member=True):
        sid = self.add_session(sid=f"sid-{user_id}", user_id=user_id, room=self.GUILD)
        Explore.socket_sessions[sid]["guild_ids"] = [self.GUILD] if member else []
        return sid

    def decor_errors(self):
        return [call.args[1]["code"] for call in self.emitted("decor_error")]

    def get(self, path, user_id=None, guild_ids=()):
        headers = {}
        if user_id is not None:
            token = Explore._issue_explore_auth_token(int(user_id), "tester", set(guild_ids))
            headers["Authorization"] = f"Bearer {token}"
        with patch.object(Explore, "_refresh_explore_auth_guild_ids", return_value=None):
            return self.client.get(path, headers=headers)

    def test_only_emojis_everyone_can_use_are_offered(self):
        self.assertEqual(
            Explore.painting_emojis(self.guild),
            [
                {"id": "10", "name": "apple", "animated": True},
                {"id": "60", "name": "banana", "animated": False},
                {"id": "30", "name": "Zebra", "animated": False},
            ],
        )
        self.assertEqual(Explore.painting_emojis(None), [])
        with patch.object(Explore, "PAINTING_EMOJI_LIMIT", 2):
            self.assertEqual(len(Explore.painting_emojis(self.guild)), 2)
        self.assertEqual(Explore.find_painting_emoji(self.GUILD, "60"), {"id": "60", "name": "banana"})
        for emoji_id in ("20", "40", "50", "999", "abc", None):
            with self.subTest(emoji_id=emoji_id):
                self.assertIsNone(Explore.find_painting_emoji(self.GUILD, emoji_id))
        self.assertIsNone(Explore.find_painting_emoji("222", "60"))  # 別的伺服器的表情符號不行

    async def test_hanging_a_painting_stores_the_emoji(self):
        admin = self.join(self.ADMIN)
        # 名字用伺服器上的，不用客戶端送來的
        await Explore.on_object_place(admin, {"item_id": "emoji_frame", "x": 3, "y": 1, "emoji_id": "60", "emoji_name": "fake"})

        placed = self.emitted("object_placed")
        self.assertEqual(len(placed), 1)
        self.assertEqual(placed[0].args[1]["object"]["emoji"], {"id": "60", "name": "banana"})
        stored = Explore.get_space_objects(self.GUILD)
        self.assertEqual([(o["item_id"], o["x"], o["y"], o["emoji"]) for o in stored], [("emoji_frame", 3, 1, {"id": "60", "name": "banana"})])

    async def test_painting_needs_an_emoji_everyone_can_use(self):
        admin = self.join(self.ADMIN)
        for emoji_id in (None, "", "20", "40", "50", "999", "not-a-number"):
            payload = {"item_id": "emoji_frame", "x": 3, "y": 1}
            if emoji_id is not None:
                payload["emoji_id"] = emoji_id
            await Explore.on_object_place(admin, payload)
        self.assertEqual(self.decor_errors(), ["unknown_emoji"] * 7)
        self.assertEqual(Explore.get_space_objects(self.GUILD), [])

    async def test_permission_is_checked_before_the_emoji(self):
        await Explore.on_object_place(self.join("2"), {"item_id": "emoji_frame", "x": 3, "y": 1, "emoji_id": "999"})
        self.assertEqual(self.decor_errors(), ["forbidden"])

    async def test_paintings_follow_the_normal_placement_rules(self):
        admin = self.join(self.ADMIN)
        hang = {"item_id": "emoji_frame", "emoji_id": "30"}
        await Explore.on_object_place(admin, {**hang, "x": 3, "y": 1})
        await Explore.on_object_place(admin, {**hang, "x": 3, "y": 1})   # 同一格
        await Explore.on_object_place(admin, {**hang, "x": 23, "y": 1})  # 超出地圖
        await Explore.on_object_place(admin, {**hang, "x": 11, "y": 11})  # 出生點
        self.assertEqual(self.decor_errors(), ["occupied", "out_of_bounds", "reserved"])

    async def test_other_items_ignore_an_emoji(self):
        await Explore.on_object_place(self.join(self.ADMIN), {"item_id": "chair", "x": 3, "y": 4, "emoji_id": "60"})
        stored = Explore.get_space_objects(self.GUILD)
        self.assertEqual(len(stored), 1)
        self.assertNotIn("emoji", stored[0])

    def test_place_space_object_rejects_a_painting_without_an_emoji(self):
        for emoji in (None, {}, {"id": "abc"}, {"id": None}):
            with self.subTest(emoji=emoji):
                with self.assertRaises(Explore.SpaceObjectError) as caught:
                    Explore.place_space_object(self.GUILD, self.ADMIN, "emoji_frame", 3, 1, is_admin=True, emoji=emoji)
                self.assertEqual(caught.exception.code, "unknown_emoji")
        long_name = Explore.place_space_object(self.GUILD, self.ADMIN, "emoji_frame", 4, 1, is_admin=True, emoji={"id": "7", "name": "x" * 80})
        self.assertEqual(long_name["emoji"], {"id": "7", "name": "x" * Explore.EMOJI_NAME_MAX})

    def test_painting_keeps_its_emoji_after_the_emoji_is_deleted(self):
        Explore.place_space_object(self.GUILD, self.ADMIN, "emoji_frame", 3, 1, is_admin=True, emoji={"id": "60", "name": "banana"})
        self.guild.emojis = tuple(e for e in self.guild.emojis if e.id != 60)
        # 畫框還在（圖載不到時遊戲畫問號），只有圖片網址找不到
        self.assertEqual(Explore.get_space_objects(self.GUILD)[0]["emoji"], {"id": "60", "name": "banana"})
        self.assertEqual(self.client.get(f"/api/explore/icon/emoji/{self.GUILD}/60").status_code, 404)

    def test_broken_object_data_is_ignored(self):
        for data in (None, "", "not json", "[]", '{"emoji_id": "x"}', '{"name": "a"}', '{"emoji_id": "5"}'):
            with self.subTest(data=data):
                emoji = Explore._object_emoji(data)
                self.assertEqual(emoji, {"id": "5", "name": ""} if data == '{"emoji_id": "5"}' else None)

    def test_old_databases_get_the_data_column_and_keep_their_objects(self):
        with closing(sqlite3.connect(database.db.db_path)) as conn:
            conn.execute("DROP TABLE explore_space_objects")
            conn.execute(
                "CREATE TABLE explore_space_objects (id INTEGER PRIMARY KEY AUTOINCREMENT, space_key TEXT NOT NULL, "
                "item_id TEXT NOT NULL, x INTEGER NOT NULL, y INTEGER NOT NULL, variant INTEGER NOT NULL DEFAULT 0, "
                "placed_by INTEGER NOT NULL, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
            )
            conn.execute(
                "INSERT INTO explore_space_objects (space_key, item_id, x, y, placed_by) VALUES (?, 'chair', 2, 3, 1)",
                (Explore._space_key(self.GUILD),),
            )
            conn.commit()
        Explore.init_db()
        Explore.init_db()  # 第二次不會再加一次欄位

        with closing(sqlite3.connect(database.db.db_path)) as conn:
            columns = [row[1] for row in conn.execute("PRAGMA table_info(explore_space_objects)")]
        self.assertEqual(columns.count("data"), 1)
        self.assertEqual([(o["item_id"], o["x"], o["y"]) for o in Explore.get_space_objects(self.GUILD)], [("chair", 2, 3)])
        Explore.place_space_object(self.GUILD, self.ADMIN, "emoji_frame", 3, 1, is_admin=True, emoji={"id": "60", "name": "banana"})
        self.assertEqual(Explore.get_space_objects(self.GUILD)[1]["emoji"], {"id": "60", "name": "banana"})

    def test_emoji_list_is_for_people_who_can_decorate(self):
        path = f"/api/explore/space/{self.GUILD}/emojis"
        self.assertEqual(self.get(path).status_code, 401)
        self.assertEqual(self.get(path, "2", [self.GUILD]).status_code, 403)

        admin = self.get(path, self.ADMIN, [self.GUILD])
        self.assertEqual(admin.status_code, 200)
        body = admin.get_json()
        self.assertEqual([e["name"] for e in body["emojis"]], ["apple", "banana", "Zebra"])
        self.assertEqual(body["image_size"], Explore.EMOJI_IMAGE_SIZE)

        Explore._update_explore_server_config(int(self.GUILD), member_decor=True)
        self.assertEqual(self.get(path, "2", [self.GUILD]).status_code, 200)
        self.assertEqual(self.get(path, "3", []).status_code, 403)  # 訪客不能佈置

        self.assertEqual(self.get("/api/explore/space/abc/emojis", self.ADMIN, [self.GUILD]).status_code, 404)
        Explore.toggle_explore_server(int(self.GUILD), False)
        self.assertEqual(self.get(path, self.ADMIN, [self.GUILD]).status_code, 404)

    def test_emoji_image_is_proxied_from_the_cdn_and_cached(self):
        upstream = fake_icon_response(b"EMOJIPNG")
        with patch.object(Explore.requests, "get", return_value=upstream) as fake_get:
            first = self.client.get(f"/api/explore/icon/emoji/{self.GUILD}/60")
            second = self.client.get(f"/api/explore/icon/emoji/{self.GUILD}/60")
        self.assertEqual((first.status_code, first.data, second.data), (200, b"EMOJIPNG", b"EMOJIPNG"))
        fake_get.assert_called_once()
        self.assertEqual(fake_get.call_args.args[0], f"https://cdn.discordapp.com/emojis/60.png?size={Explore.EMOJI_IMAGE_SIZE}")
        self.assertEqual(fake_get.call_args.kwargs["timeout"], Explore.ICON_FETCH_TIMEOUT_SECONDS)
        self.assertTrue(upstream.raw.closed)

    def test_emoji_image_only_serves_emojis_a_painting_could_use(self):
        with patch.object(Explore.requests, "get") as fake_get:
            for path in (
                f"/api/explore/icon/emoji/{self.GUILD}/20",    # 整合服務管理的
                f"/api/explore/icon/emoji/{self.GUILD}/40",    # 限定身分組
                f"/api/explore/icon/emoji/{self.GUILD}/999",   # 不是這個伺服器的
                "/api/explore/icon/emoji/222/60",              # 沒有這個伺服器
                "/api/explore/icon/emoji/abc/60",
                f"/api/explore/icon/emoji/{self.GUILD}/abc",
            ):
                with self.subTest(path=path):
                    self.assertEqual(self.client.get(path).status_code, 404)
            Explore.toggle_explore_server(int(self.GUILD), False)
            self.assertEqual(self.client.get(f"/api/explore/icon/emoji/{self.GUILD}/60").status_code, 404)
        fake_get.assert_not_called()


def fake_sticker(sticker_id, name, fmt="png", *, available=True):
    return SimpleNamespace(id=int(sticker_id), name=name, format=getattr(discord.StickerFormatType, fmt), available=available)


def sticker_image(fmt="PNG", size=(320, 320), colors=((200, 30, 30), (30, 30, 200))):
    """假的貼圖原圖：第一格是 colors[0]，動畫格式再多一格 colors[1]。"""
    frames = [PILImage.new("RGBA", size, color + (255,)) for color in colors]
    out = io.BytesIO()
    if fmt == "PNG":
        frames[0].save(out, format="PNG")
    else:  # APNG（Pillow 用 PNG 加 save_all 存）或 GIF：兩格動畫
        frames[0].save(out, format="PNG" if fmt == "APNG" else fmt, save_all=True, append_images=frames[1:], duration=100, loop=0)
    return out.getvalue()


class StickerTests(ExploreBackendTestCase):
    """貼圖海報：伺服器自己的貼圖貼在牆上。"""

    GUILD = "111"
    ADMIN = "1"
    CATALOG = {
        "chair": {"id": "chair", "fw": 1, "fh": 1},
        "emoji_frame": {"id": "emoji_frame", "fw": 1, "fh": 1, "wall": True, "emoji": True},
        "sticker_poster": {"id": "sticker_poster", "fw": 1, "fh": 1, "wall": True, "sticker": True},
    }

    def setUp(self):
        super().setUp()
        self.guild = SimpleNamespace(
            id=int(self.GUILD),
            emojis=(fake_emoji(60, "banana"),),
            stickers=(
                fake_sticker(300, "zebra", "png"),
                fake_sticker(100, "Apple", "apng"),
                fake_sticker(200, "dancing", "gif"),
                fake_sticker(400, "vector_cat", "lottie"),             # 遊戲畫不出來
                fake_sticker(500, "lost_boost", available=False),      # 加成等級掉了暫時不能用
            ),
        )
        for target, name, value in (
            (Explore, "_furniture_catalog", dict(self.CATALOG)),
            (Explore, "_space_map_size", (23, 13)),
            (Explore, "_is_explore_guild_admin", lambda guild_id, user_id: str(user_id) == self.ADMIN),
            (Explore.bot, "get_guild", lambda guild_id: self.guild if int(guild_id) == int(self.GUILD) else None),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = Explore.app.test_client()

    def join(self, user_id, *, member=True):
        sid = self.add_session(sid=f"sid-{user_id}", user_id=user_id, room=self.GUILD)
        Explore.socket_sessions[sid]["guild_ids"] = [self.GUILD] if member else []
        return sid

    def decor_errors(self):
        return [call.args[1]["code"] for call in self.emitted("decor_error")]

    def get(self, path, user_id=None, guild_ids=()):
        headers = {}
        if user_id is not None:
            token = Explore._issue_explore_auth_token(int(user_id), "tester", set(guild_ids))
            headers["Authorization"] = f"Bearer {token}"
        with patch.object(Explore, "_refresh_explore_auth_guild_ids", return_value=None):
            return self.client.get(path, headers=headers)

    def test_only_stickers_the_game_can_draw_are_offered(self):
        self.assertEqual(
            Explore.painting_stickers(self.guild),
            [{"id": "100", "name": "Apple"}, {"id": "200", "name": "dancing"}, {"id": "300", "name": "zebra"}],
        )
        self.assertEqual(Explore.painting_stickers(None), [])
        self.assertEqual(Explore.painting_stickers(SimpleNamespace(stickers=())), [])
        with patch.object(Explore, "PAINTING_STICKER_LIMIT", 2):
            self.assertEqual(len(Explore.painting_stickers(self.guild)), 2)
        self.assertEqual(Explore.find_painting_sticker(self.GUILD, "200"), {"id": "200", "name": "dancing", "format": "gif"})
        self.assertEqual(Explore.find_painting_sticker(self.GUILD, 100)["format"], "apng")
        for sticker_id in ("400", "500", "60", "999", "abc", None):
            with self.subTest(sticker_id=sticker_id):
                self.assertIsNone(Explore.find_painting_sticker(self.GUILD, sticker_id))
        self.assertIsNone(Explore.find_painting_sticker("222", "300"))  # 別的伺服器的貼圖不行

    async def test_hanging_a_poster_stores_the_sticker(self):
        admin = self.join(self.ADMIN)
        # 名字用伺服器上的，不用客戶端送來的
        await Explore.on_object_place(admin, {"item_id": "sticker_poster", "x": 3, "y": 1, "sticker_id": "300", "sticker_name": "fake"})

        placed = self.emitted("object_placed")
        self.assertEqual(len(placed), 1)
        self.assertEqual(placed[0].args[1]["object"]["sticker"], {"id": "300", "name": "zebra"})
        self.assertNotIn("emoji", placed[0].args[1]["object"])
        stored = Explore.get_space_objects(self.GUILD)
        self.assertEqual([(o["item_id"], o["x"], o["y"], o["sticker"]) for o in stored], [("sticker_poster", 3, 1, {"id": "300", "name": "zebra"})])

    async def test_poster_needs_a_sticker_the_game_can_draw(self):
        admin = self.join(self.ADMIN)
        for sticker_id in (None, "", "400", "500", "60", "999", "not-a-number"):
            payload = {"item_id": "sticker_poster", "x": 3, "y": 1}
            if sticker_id is not None:
                payload["sticker_id"] = sticker_id
            await Explore.on_object_place(admin, payload)
        self.assertEqual(self.decor_errors(), ["unknown_sticker"] * 7)
        self.assertEqual(Explore.get_space_objects(self.GUILD), [])

    async def test_paintings_and_posters_do_not_mix(self):
        admin = self.join(self.ADMIN)
        await Explore.on_object_place(admin, {"item_id": "emoji_frame", "x": 3, "y": 1, "sticker_id": "300"})
        await Explore.on_object_place(admin, {"item_id": "sticker_poster", "x": 4, "y": 1, "emoji_id": "60"})
        self.assertEqual(self.decor_errors(), ["unknown_emoji", "unknown_sticker"])
        await Explore.on_object_place(admin, {"item_id": "chair", "x": 3, "y": 4, "sticker_id": "300"})
        self.assertNotIn("sticker", Explore.get_space_objects(self.GUILD)[0])

    async def test_permission_is_checked_before_the_sticker(self):
        await Explore.on_object_place(self.join("2"), {"item_id": "sticker_poster", "x": 3, "y": 1, "sticker_id": "999"})
        self.assertEqual(self.decor_errors(), ["forbidden"])

    def test_place_space_object_rejects_a_poster_without_a_sticker(self):
        for sticker in (None, {}, {"id": "abc"}, {"id": None}):
            with self.subTest(sticker=sticker):
                with self.assertRaises(Explore.SpaceObjectError) as caught:
                    Explore.place_space_object(self.GUILD, self.ADMIN, "sticker_poster", 3, 1, is_admin=True, sticker=sticker)
                self.assertEqual(caught.exception.code, "unknown_sticker")
        with self.assertRaises(Explore.SpaceObjectError) as caught:
            Explore.place_space_object(self.GUILD, self.ADMIN, "sticker_poster", 3, 1, is_admin=True, emoji={"id": "60", "name": "banana"})
        self.assertEqual(caught.exception.code, "unknown_sticker")
        long_name = Explore.place_space_object(self.GUILD, self.ADMIN, "sticker_poster", 4, 1, is_admin=True, sticker={"id": "7", "name": "x" * 80})
        self.assertEqual(long_name["sticker"], {"id": "7", "name": "x" * Explore.STICKER_NAME_MAX})

    def test_poster_keeps_its_sticker_when_moved_and_after_deletion(self):
        poster = Explore.place_space_object(self.GUILD, self.ADMIN, "sticker_poster", 3, 1, is_admin=True, sticker={"id": "300", "name": "zebra"})
        _before, after = Explore.move_space_object(self.GUILD, self.ADMIN, poster["id"], 5, 1, is_admin=True)
        self.assertEqual((after["x"], after["sticker"]), (5, {"id": "300", "name": "zebra"}))
        self.guild.stickers = tuple(s for s in self.guild.stickers if s.id != 300)
        # 海報還在（圖載不到時遊戲畫問號），只有圖片網址找不到
        self.assertEqual(Explore.get_space_objects(self.GUILD)[0]["sticker"], {"id": "300", "name": "zebra"})
        self.assertEqual(self.client.get(f"/api/explore/icon/sticker/{self.GUILD}/300").status_code, 404)

    def test_broken_sticker_data_is_ignored(self):
        for data in (None, "", "not json", "[]", '{"sticker_id": "x"}', '{"emoji_id": "5"}', '{"sticker_id": "5"}'):
            with self.subTest(data=data):
                self.assertEqual(
                    Explore._object_art(data, "sticker"),
                    {"id": "5", "name": ""} if data == '{"sticker_id": "5"}' else None,
                )

    def test_sticker_list_comes_with_the_emoji_list(self):
        path = f"/api/explore/space/{self.GUILD}/emojis"
        self.assertEqual(self.get(path, "2", [self.GUILD]).status_code, 403)
        body = self.get(path, self.ADMIN, [self.GUILD]).get_json()
        self.assertEqual([s["name"] for s in body["stickers"]], ["Apple", "dancing", "zebra"])
        self.assertEqual([e["name"] for e in body["emojis"]], ["banana"])

    def fetch_image(self, path, upstream_body):
        upstream = fake_icon_response(upstream_body, content_type="image/apng")
        with patch.object(Explore.requests, "get", return_value=upstream) as fake_get:
            response = self.client.get(path)
        return response, fake_get, upstream

    def test_sticker_image_is_shrunk_to_its_first_frame_and_cached(self):
        path = f"/api/explore/icon/sticker/{self.GUILD}/100"
        first, fake_get, upstream = self.fetch_image(path, sticker_image("PNG"))
        self.assertEqual(first.status_code, 200)
        fake_get.assert_called_once()
        self.assertEqual(fake_get.call_args.args[0], "https://cdn.discordapp.com/stickers/100.png")
        self.assertEqual(fake_get.call_args.kwargs["timeout"], Explore.ICON_FETCH_TIMEOUT_SECONDS)
        self.assertTrue(upstream.raw.closed)
        self.assertEqual(first.headers["Content-Type"], "image/png")
        with PILImage.open(io.BytesIO(first.data)) as image:
            self.assertEqual((image.format, image.size), ("PNG", (Explore.STICKER_IMAGE_SIZE,) * 2))

        # 第二次直接用快取
        with patch.object(Explore.requests, "get") as fake_get:
            second = self.client.get(path)
        fake_get.assert_not_called()
        self.assertEqual(second.data, first.data)

    def test_animated_stickers_show_their_first_frame(self):
        for sticker_id, fmt, url in (
            ("100", "APNG", "https://cdn.discordapp.com/stickers/100.png"),   # APNG 也從 .png 拿
            ("200", "GIF", "https://media.discordapp.net/stickers/200.gif"),  # GIF 貼圖在另一個網域
        ):
            with self.subTest(fmt=fmt):
                Explore._icon_cache.clear()
                body = sticker_image(fmt)
                with PILImage.open(io.BytesIO(body)) as check:
                    self.assertTrue(check.is_animated)  # 假原圖真的是兩格動畫
                response, fake_get, _upstream = self.fetch_image(f"/api/explore/icon/sticker/{self.GUILD}/{sticker_id}", body)
                self.assertEqual(fake_get.call_args.args[0], url)
                with PILImage.open(io.BytesIO(response.data)) as image:
                    self.assertFalse(getattr(image, "is_animated", False))
                    red, green, blue, _alpha = image.convert("RGBA").getpixel((48, 48))
                    self.assertGreater(red, 150)
                    self.assertLess(blue, 80)

    def test_small_stickers_are_not_enlarged(self):
        response, _fake_get, _upstream = self.fetch_image(f"/api/explore/icon/sticker/{self.GUILD}/300", sticker_image("PNG", size=(40, 20)))
        with PILImage.open(io.BytesIO(response.data)) as image:
            self.assertEqual(image.size, (40, 20))

    def test_bad_sticker_images_are_refused_and_not_cached(self):
        path = f"/api/explore/icon/sticker/{self.GUILD}/300"
        for body in (b"not an image", sticker_image("PNG", size=(2048, 1024))):  # 讀不了；像素太多
            with self.subTest(size=len(body)):
                response, _fake_get, _upstream = self.fetch_image(path, body)
                self.assertEqual(response.status_code, 502)
        good, fake_get, _upstream = self.fetch_image(path, sticker_image("PNG"))
        self.assertEqual(good.status_code, 200)
        fake_get.assert_called_once()

    def test_sticker_image_only_serves_stickers_a_poster_could_use(self):
        with patch.object(Explore.requests, "get") as fake_get:
            for path in (
                f"/api/explore/icon/sticker/{self.GUILD}/400",   # Lottie
                f"/api/explore/icon/sticker/{self.GUILD}/500",   # 暫時不能用
                f"/api/explore/icon/sticker/{self.GUILD}/60",    # 那是表情符號
                f"/api/explore/icon/sticker/{self.GUILD}/999",   # 不是這個伺服器的
                "/api/explore/icon/sticker/222/300",             # 沒有這個伺服器
                "/api/explore/icon/sticker/abc/300",
                f"/api/explore/icon/sticker/{self.GUILD}/abc",
            ):
                with self.subTest(path=path):
                    self.assertEqual(self.client.get(path).status_code, 404)
            Explore.toggle_explore_server(int(self.GUILD), False)
            self.assertEqual(self.client.get(f"/api/explore/icon/sticker/{self.GUILD}/300").status_code, 404)
        fake_get.assert_not_called()


class MoveTests(ExploreBackendTestCase):
    """移動已經擺好的物件。"""

    GUILD = "111"
    ADMIN = "1"
    CATALOG = {
        "chair": {"id": "chair", "fw": 1, "fh": 1},
        "table": {"id": "table", "fw": 2, "fh": 1},
        "bed": {"id": "bed", "fw": 1, "fh": 2},
        "sofa": {"id": "sofa", "fw": 2, "fh": 1, "seat": True},
        "emoji_frame": {"id": "emoji_frame", "fw": 1, "fh": 1, "wall": True, "emoji": True},
    }

    def setUp(self):
        super().setUp()
        for name, value in (
            ("_furniture_catalog", dict(self.CATALOG)),
            ("_space_map_size", (23, 13)),
            ("_is_explore_guild_admin", lambda guild_id, user_id: str(user_id) == self.ADMIN),
        ):
            patcher = patch.object(Explore, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def join(self, user_id):
        sid = self.add_session(sid=f"sid-{user_id}", user_id=user_id, room=self.GUILD)
        Explore.socket_sessions[sid]["guild_ids"] = [self.GUILD]
        return sid

    def place(self, item_id, x, y, user_id=None, **extra):
        user_id = user_id or self.ADMIN
        return Explore.place_space_object(self.GUILD, user_id, item_id, x, y, is_admin=user_id == self.ADMIN, **extra)

    async def move(self, sid, object_id, x, y):
        await Explore.on_object_move(sid, {"id": object_id, "x": x, "y": y})

    def decor_errors(self):
        return [call.args[1]["code"] for call in self.emitted("decor_error")]

    def where(self):
        return {o["id"]: (o["x"], o["y"]) for o in Explore.get_space_objects(self.GUILD)}

    async def test_moving_is_stored_and_told_to_the_room(self):
        table = self.place("table", 3, 4)
        await self.move(self.join(self.ADMIN), table["id"], 6, 6)

        self.assertEqual(self.where(), {table["id"]: (6, 6)})
        moved = self.emitted("object_moved")
        self.assertEqual(len(moved), 1)
        self.assertEqual(moved[0].args[1], {"guild_id": self.GUILD, "object": {**table, "x": 6, "y": 6}})
        self.assertEqual(moved[0].kwargs["room"], self.GUILD)
        self.assertNotIn("skip_sid", moved[0].kwargs)

    async def test_members_move_only_their_own(self):
        Explore._update_explore_server_config(int(self.GUILD), member_decor=True)
        mine = self.place("chair", 1, 5, user_id="2")
        theirs = self.place("chair", 2, 5, user_id="4")
        member = self.join("2")
        await self.move(member, mine["id"], 1, 7)
        await self.move(member, theirs["id"], 2, 7)
        self.assertEqual(self.decor_errors(), ["not_owner"])
        await self.move(self.join(self.ADMIN), theirs["id"], 3, 7)  # 管理員可以搬任何人的
        self.assertEqual(self.where(), {mine["id"]: (1, 7), theirs["id"]: (3, 7)})

    async def test_moving_needs_the_right_to_decorate(self):
        # 收回自己的東西不用（見 SpaceObjectTests），移動算是佈置
        Explore._update_explore_server_config(int(self.GUILD), member_decor=True)
        mine = self.place("chair", 1, 5, user_id="2")
        Explore._update_explore_server_config(int(self.GUILD), member_decor=False)
        await self.move(self.join("2"), mine["id"], 1, 7)
        visitor = self.add_session(sid="sid-v", user_id="9", room=self.GUILD)
        await self.move(visitor, mine["id"], 1, 8)
        self.assertEqual(self.decor_errors(), ["forbidden", "forbidden"])
        self.assertEqual(self.where(), {mine["id"]: (1, 5)})

    async def test_placement_rules_apply_but_not_against_itself(self):
        admin = self.join(self.ADMIN)
        table = self.place("table", 3, 4)      # (3,4) (4,4)
        bed = self.place("bed", 8, 4)          # (8,4) (8,5)
        await self.move(admin, table["id"], 4, 4)   # 和自己原本的位置重疊：可以
        await self.move(admin, table["id"], 7, 5)   # 蓋到床的下半部
        await self.move(admin, table["id"], 22, 0)  # 右邊超出地圖
        await self.move(admin, table["id"], 10, 11)  # 蓋到門口
        await self.move(admin, 9999, 1, 1)
        self.assertEqual(self.decor_errors(), ["occupied", "out_of_bounds", "reserved", "not_found"])
        self.assertEqual(self.where(), {table["id"]: (4, 4), bed["id"]: (8, 4)})

    async def test_objects_of_other_spaces_cannot_be_moved(self):
        chair = self.place("chair", 1, 1)
        other = self.add_session(sid="sid-other", user_id=self.ADMIN, room="222")
        await self.move(other, chair["id"], 2, 2)
        self.assertEqual(self.decor_errors(), ["not_found"])
        self.assertEqual(self.where(), {chair["id"]: (1, 1)})

    async def test_moving_a_seat_stands_up_whoever_sat_on_it(self):
        sofa = self.place("sofa", 3, 4)
        admin = self.join(self.ADMIN)
        Explore.space_players.setdefault(self.GUILD, {})["2"] = {"user_id": "2", "x": 4, "y": 4, "direction": 2, "seat": {"x": 4, "y": 4}}
        Explore.space_players[self.GUILD]["3"] = {"user_id": "3", "x": 9, "y": 9, "direction": 4, "seat": None}

        await self.move(admin, sofa["id"], 3, 4)  # 原地：沒有人要起來
        self.assertEqual(self.emitted("user_stood"), [])
        await self.move(admin, sofa["id"], 3, 7)
        stood = self.emitted("user_stood")
        self.assertEqual([call.args[1] for call in stood], [{"guild_id": self.GUILD, "user_id": "2", "x": 4, "y": 4, "direction": 2}])
        self.assertIsNone(Explore.space_players[self.GUILD]["2"]["seat"])

    async def test_a_moved_painting_keeps_its_emoji(self):
        painting = self.place("emoji_frame", 3, 1, emoji={"id": "60", "name": "banana"})
        await self.move(self.join(self.ADMIN), painting["id"], 5, 1)
        self.assertEqual(self.emitted("object_moved")[0].args[1]["object"]["emoji"], {"id": "60", "name": "banana"})
        self.assertEqual(Explore.get_space_objects(self.GUILD)[0]["emoji"], {"id": "60", "name": "banana"})

    async def test_bad_payloads_are_ignored(self):
        chair = self.place("chair", 1, 1)
        admin = self.join(self.ADMIN)
        for payload in (None, {}, {"id": chair["id"], "x": "a", "y": 1}, {"id": "x", "x": 1, "y": 1}, {"id": chair["id"], "x": 2}):
            await Explore.on_object_move(admin, payload)
        world = self.add_session(sid="sid-w", user_id=self.ADMIN, room="world")
        await self.move(world, chair["id"], 2, 2)
        self.assertEqual(self.emitted("object_moved"), [])
        self.assertEqual(self.where(), {chair["id"]: (1, 1)})


class EntryPageTests(ExploreBackendTestCase):
    INDEX = b'<!DOCTYPE html>\n<html>\n<head>\n<link rel="stylesheet" href="css/game.css">\n</head>\n<body></body>\n</html>\n'

    def setUp(self):
        super().setUp()
        game_dir = tempfile.TemporaryDirectory()
        self.addCleanup(game_dir.cleanup)
        self.index_path = Path(game_dir.name) / "index.html"
        self.index_path.write_bytes(self.INDEX)
        dir_patch = patch.object(Explore, "EXPLORE_GAME_DIR", game_dir.name)
        dir_patch.start()
        self.addCleanup(dir_patch.stop)
        self.client = Explore.app.test_client()
        self.base = f'<base href="build/{Explore.EXPLORE_BUILD_ID}/">'.encode()

    async def test_entry_page_is_served_in_place_with_a_versioned_base(self):
        # Discord's proxy follows redirects itself, so the entry page must not rely on one.
        response = self.client.get("/explore/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "text/html")
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(response.data, self.INDEX.replace(b"<head>", b"<head>" + self.base, 1))

    async def test_versioned_index_has_no_base(self):
        response = self.client.get(f"/explore/build/{Explore.EXPLORE_BUILD_ID}/")

        self.assertEqual(response.status_code, 200)
        self.assertIn("immutable", response.headers["Cache-Control"])
        self.assertEqual(response.data, self.INDEX)
        response.close()

    async def test_index_without_head_falls_back_to_the_build_redirect(self):
        self.index_path.write_bytes(b"<!DOCTYPE html><title>x</title>")
        response = self.client.get("/explore/")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], f"build/{Explore.EXPLORE_BUILD_ID}/")
        self.assertIn("no-store", response.headers["Cache-Control"])

    async def test_missing_index_is_not_found(self):
        self.index_path.unlink()
        response = self.client.get("/explore/")

        self.assertEqual(response.status_code, 404)
        self.assertIn("no-store", response.headers["Cache-Control"])

    async def test_entry_page_loads_are_counted_as_launches(self):
        self.client.get("/explore/?instance_id=i-1&platform=mobile")
        self.client.get("/explore/?instance_id=i-2&platform=desktop")
        self.client.get("/explore/?instance_id=i-3&platform=desktop")
        self.client.get("/explore/")
        self.client.head("/explore/?instance_id=i-4&platform=desktop")
        self.client.get(f"/explore/build/{Explore.EXPLORE_BUILD_ID}/?instance_id=i-5").close()

        launches = {key: count for key, count in self.metric_rows().items() if key[0] == "launch"}
        self.assertEqual(launches, {
            ("launch", "mobile", "discord"): 1,
            ("launch", "desktop", "discord"): 2,
            ("launch", "unknown", "other"): 1,
        })


class MetricsTests(ExploreBackendTestCase):
    async def test_buckets(self):
        self.assertEqual(explore_metrics.bucket_duration_seconds(5), "lt30s")
        self.assertEqual(explore_metrics.bucket_duration_seconds(30), "30s_2m")
        self.assertEqual(explore_metrics.bucket_duration_seconds(7200), "60m_plus")
        self.assertEqual(explore_metrics.bucket_boot_ms(999), "lt1s")
        self.assertEqual(explore_metrics.bucket_boot_ms(11000), "8s_12s")
        self.assertEqual(explore_metrics.bucket_boot_ms(10 ** 6), "30s_plus")
        self.assertEqual(explore_metrics.bucket_return_gap(None, "2026-12-10"), "new")
        self.assertEqual(explore_metrics.bucket_return_gap("2026-12-10", "2026-12-10"), "same_day")
        self.assertEqual(explore_metrics.bucket_return_gap("2026-12-09", "2026-12-10"), "d1")
        self.assertEqual(explore_metrics.bucket_return_gap("2026-12-03", "2026-12-10"), "d2_7")
        self.assertEqual(explore_metrics.bucket_return_gap("2026-11-20", "2026-12-10"), "d8_30")
        self.assertEqual(explore_metrics.bucket_return_gap("2026-01-01", "2026-12-10"), "d31_plus")
        self.assertEqual(explore_metrics.bucket_return_gap("garbage", "2026-12-10"), "new")
        self.assertEqual(explore_metrics.normalize_platform("Mobile"), "mobile")
        self.assertEqual(explore_metrics.normalize_platform("<script>"), "unknown")

    async def test_boot_phases_are_validated(self):
        parsed = explore_metrics.parse_boot_phases(
            {"scripts": 800, "ready": 15000, "gate": -1, "auth": "12", "engine": float("nan"), "evil": 1}
        )
        self.assertEqual(parsed, {"scripts": "lt1s", "ready": "12s_20s"})
        self.assertEqual(explore_metrics.parse_boot_phases("nope"), {})

    async def test_table_holds_no_identifiers(self):
        with closing(sqlite3.connect(database.db.db_path)) as conn:
            columns = [row[1] for row in conn.execute("PRAGMA table_info(explore_metrics_daily)")]
        self.assertEqual(columns, ["day", "build", "metric", "dim", "bucket", "count"])

    async def test_buffer_accumulates_across_flushes(self):
        self.metrics.incr("session_start", "desktop", "all")
        self.metrics.incr("session_start", "desktop", "all", 2)
        self.assertEqual(self.metric_rows()[("session_start", "desktop", "all")], 3)
        self.metrics.incr("session_start", "desktop", "all")
        self.assertEqual(self.metric_rows()[("session_start", "desktop", "all")], 4)

    async def test_session_start_tracks_return_gap_with_only_a_date(self):
        Explore._metrics_session_start(42, "mobile")
        Explore._metrics_session_start(42, "mobile")
        rows = self.metric_rows()
        self.assertEqual(rows[("session_start", "mobile", "all")], 2)
        self.assertEqual(rows[("return_gap", "mobile", "new")], 1)
        self.assertEqual(rows[("return_gap", "mobile", "same_day")], 1)
        self.assertEqual(
            Explore.get_user_data(0, 42, explore_metrics.LAST_SEEN_DAY_KEY, None),
            explore_metrics.today_key(),
        )

    async def test_concurrent_arrivals_count_one_first_visit_on_connection_day(self):
        at = datetime(2026, 12, 18, 15, 59, 59, tzinfo=timezone.utc).timestamp()
        start = threading.Barrier(2)

        def connect():
            start.wait(timeout=3)
            Explore._metrics_session_start(42, "mobile", at)

        await asyncio.gather(asyncio.to_thread(connect), asyncio.to_thread(connect))
        self.assertEqual(Explore.get_user_data(0, 42, explore_metrics.LAST_SEEN_DAY_KEY), "2026-12-18")
        self.assertEqual({key[0] for key in self.metrics._pending}, {"2026-12-18"})
        rows = self.metric_rows()
        self.assertEqual(rows["session_start", "mobile", "all"], 2)
        self.assertEqual(rows["return_gap", "mobile", "new"], 1)
        self.assertEqual(rows["return_gap", "mobile", "same_day"], 1)
        Explore._metrics_session_start(42, "mobile", at - 86400)
        self.assertEqual(Explore.get_user_data(0, 42, explore_metrics.LAST_SEEN_DAY_KEY), "2026-12-18")

    async def test_session_counter_does_not_commit_an_unsaved_first_visit(self):
        with patch.object(Explore, "write_user_value", side_effect=sqlite3.OperationalError("busy")), \
                patch.object(Explore, "log"):
            Explore._metrics_session_start(42, "desktop")
        self.assertFalse(self.metric_rows())
        Explore._metrics_session_start(42, "desktop")
        self.assertEqual(self.metric_rows()["return_gap", "desktop", "new"], 1)

    async def test_dwell_ends_on_leave_and_eviction_and_summary_keeps_units_separate(self):
        sid = self.add_session(room="111")
        sess = Explore.socket_sessions[sid]
        with patch.object(Explore.time, "time", return_value=1000) as now:
            Explore._metrics_switch_map(sess, 2)
            now.return_value = 1010
            await Explore.on_leave(sid)
            now.return_value = 1200
            sess["guild_id"] = "111"
            Explore._metrics_switch_map(sess, 2)
            now.return_value = 1220
            await Explore._evict_from_space(sid, "111", {"message": "Forbidden"})
            now.return_value = 1500
            Explore._metrics_session_end(sess)
        rows = self.metric_rows()
        self.assertEqual(rows["map_dwell", "2", "seconds"], 30)
        self.assertEqual(rows["map_dwell", "2", "visits"], 2)
        text = explore_metrics.format_summary([
            ("2026-12-18", "build", *key, n) for key, n in rows.items() if key[0] == "map_dwell"
        ])
        self.assertIn("visits=2", text)
        self.assertIn("seconds=30", text)
        self.assertNotIn("total=", text)

    async def test_map_dwell_and_session_length(self):
        sess = {"platform": "desktop", "connected_at": 1000.0}
        with patch.object(Explore.time, "time", return_value=1000.0):
            Explore._metrics_switch_map(sess, 2)
        with patch.object(Explore.time, "time", return_value=1040.0):
            Explore._metrics_switch_map(sess, 1)
        with patch.object(Explore.time, "time", return_value=1100.0):
            Explore._metrics_session_end(sess)

        rows = self.metric_rows()
        self.assertEqual(rows[("map_dwell", "2", "seconds")], 40)
        self.assertEqual(rows[("map_dwell", "2", "visits")], 1)
        self.assertEqual(rows[("map_dwell", "1", "seconds")], 60)
        self.assertEqual(rows[("session_len", "desktop", "30s_2m")], 1)

    async def test_boot_report_is_accepted_once_per_connection(self):
        sid = self.add_session(room="111")
        await Explore.on_telemetry_boot(sid, {"phases": {"scripts": 500, "ready": 14000}})
        await Explore.on_telemetry_boot(sid, {"phases": {"scripts": 500, "ready": 14000}})

        rows = self.metric_rows()
        self.assertEqual(rows[("boot_ms", "desktop:scripts", "lt1s")], 1)
        self.assertEqual(rows[("boot_ms", "desktop:ready", "12s_20s")], 1)

    async def test_boot_report_records_time_between_phases(self):
        sid = self.add_session(room="111")
        await Explore.on_telemetry_boot(
            sid,
            {"phases": {"scripts": 300, "engine": 1500, "auth": 1700, "gate": 9000, "ready": 20500}},
        )

        rows = self.metric_rows()
        self.assertEqual(rows[("boot_step_ms", "desktop:scripts_to_engine", "1s_2s")], 1)
        self.assertEqual(rows[("boot_step_ms", "desktop:engine_to_auth", "lt1s")], 1)
        # 使用者等了 7.3 秒才按開始：只會出現在 auth_to_gate，不會污染過場時間
        self.assertEqual(rows[("boot_step_ms", "desktop:auth_to_gate", "5s_8s")], 1)
        self.assertEqual(rows[("boot_step_ms", "desktop:gate_to_ready", "8s_12s")], 1)

    async def test_boot_steps_skip_missing_and_out_of_order_phases(self):
        self.assertEqual(
            explore_metrics.boot_step_buckets({"scripts": 500, "ready": 14000}),
            {},
        )
        self.assertEqual(
            explore_metrics.boot_step_buckets({"gate": 9000, "ready": 8000}),
            {},
        )

    async def test_login_steps_follow_the_order_the_marks_happened(self):
        # 現行的登入：status → SDK → 授權 → 換 token → 用戶端驗證 → Explore token → /me
        current = {
            "login_start": 1700, "login_status": 2100, "login_sdk": 2600, "login_code": 3900,
            "login_exchange": 4500, "login_rpc": 5200, "login_token": 6000, "auth": 6300,
        }
        self.assertEqual(explore_metrics.login_step_buckets(current), {
            "start_to_status": "lt1s",
            "status_to_sdk": "lt1s",
            "sdk_to_code": "1s_2s",
            "code_to_exchange": "lt1s",
            "exchange_to_rpc": "lt1s",
            "rpc_to_token": "lt1s",
            "token_to_auth": "lt1s",
            "total": "3s_5s",
        })
        # 合併後的登入：沒有 status、exchange，用戶端驗證排在拿到 token 之後
        merged = {"login_start": 100, "login_sdk": 900, "login_code": 2000, "login_token": 2600, "login_rpc": 3100, "auth": 9000}
        self.assertEqual(explore_metrics.login_step_buckets(merged), {
            "start_to_sdk": "lt1s",
            "sdk_to_code": "1s_2s",
            "code_to_token": "lt1s",
            "token_to_rpc": "lt1s",
            "rpc_to_auth": "5s_8s",
            "total": "8s_12s",
        })

    async def test_login_marks_are_validated(self):
        values = explore_metrics.parse_login_values({
            "login_start": 1000, "login_sdk": -5, "login_code": float("nan"), "login_token": True,
            "auth": "9000", "scripts": 10, "login_evil": 1, "login_rpc": 10 ** 9,
        })
        self.assertEqual(values, {"login_start": 1000})
        self.assertEqual(explore_metrics.login_step_buckets(values), {})
        self.assertEqual(explore_metrics.parse_login_values(["login_start"]), {})

    async def test_login_report_is_accepted_once_per_connection(self):
        sid = self.add_session(room="111")
        marks = {"scripts": 400, "login_start": 1700, "login_sdk": 2600, "auth": 15000}
        await Explore.on_telemetry_login(sid, {"marks": marks})
        await Explore.on_telemetry_login(sid, {"marks": marks})
        await Explore.on_telemetry_login("unknown-sid", {"marks": marks})
        await Explore.on_telemetry_login(self.add_session(sid="sid-2"), "nope")

        login = {key: count for key, count in self.metric_rows().items() if key[0] == "login_step_ms"}
        self.assertEqual(login, {
            ("login_step_ms", "desktop:start_to_sdk", "lt1s"): 1,
            ("login_step_ms", "desktop:sdk_to_auth", "12s_20s"): 1,
            ("login_step_ms", "desktop:total", "12s_20s"): 1,
        })

    async def test_login_and_boot_reports_are_independent(self):
        sid = self.add_session(room="111")
        await Explore.on_telemetry_login(sid, {"marks": {"login_start": 1700, "auth": 2500}})
        await Explore.on_telemetry_boot(sid, {"phases": {"engine": 1600, "auth": 2500, "gate": 4000, "ready": 6000}})

        rows = self.metric_rows()
        self.assertEqual(rows[("login_step_ms", "desktop:total", "lt1s")], 1)
        self.assertEqual(rows[("boot_step_ms", "desktop:engine_to_auth", "lt1s")], 1)
        self.assertEqual(rows[("boot_ms", "desktop:ready", "5s_8s")], 1)

    async def test_connect_records_platform_and_rejects_unknown_token(self):
        token = Explore._issue_explore_auth_token(42, "tester", set())
        started = MagicMock()
        with patch.object(Explore, "_metrics_session_start", started):
            self.assertIs(await Explore.connect("sid-x", {}, {"token": "bogus"}), False)
            await Explore.connect("sid-y", {}, {"token": token, "platform": "mobile"})
            await asyncio.sleep(0.05)

        self.assertNotIn("sid-x", Explore.socket_sessions)
        self.assertEqual(Explore.socket_sessions["sid-y"]["platform"], "mobile")
        started.assert_called_once_with(42, "mobile", Explore.socket_sessions["sid-y"]["connected_at"])


if __name__ == "__main__":
    unittest.main()


class SeatTests(ExploreBackendTestCase):
    GUILD = "111"
    ADMIN = "1"
    CATALOG = {
        "sofa": {"id": "sofa", "fw": 2, "fh": 1, "seat": True},
        "bed": {"id": "bed", "fw": 1, "fh": 2, "seat": True},
        "table": {"id": "table", "fw": 1, "fh": 1, "seat": False},
    }

    def setUp(self):
        super().setUp()
        for name, value in (
            ("_furniture_catalog", dict(self.CATALOG)),
            ("_space_map_size", (23, 13)),
            ("_is_explore_guild_admin", lambda guild_id, user_id: str(user_id) == self.ADMIN),
        ):
            patcher = patch.object(Explore, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def enter(self, user_id, x, y):
        """A player standing at (x, y) in the room, as on_join and on_move would leave them."""
        sid = self.add_session(sid=f"sid-{user_id}", user_id=user_id, room=self.GUILD)
        Explore.socket_sessions[sid]["guild_ids"] = [self.GUILD]
        Explore.space_players.setdefault(self.GUILD, {})[user_id] = {
            "user_id": user_id, "x": x, "y": y, "direction": 2, "seat": None,
        }
        return sid

    def place(self, item_id, x, y):
        return Explore.place_space_object(self.GUILD, self.ADMIN, item_id, x, y, is_admin=True)

    def seat_of(self, user_id):
        return Explore.space_players[self.GUILD][user_id]["seat"]

    def seat_errors(self):
        return [call.args[1]["code"] for call in self.emitted("seat_error")]

    async def take(self, sid, x, y):
        await Explore.on_seat_take(sid, {"x": x, "y": y})

    async def test_sitting_down_is_announced_to_the_whole_room(self):
        self.place("sofa", 3, 4)
        sid = self.enter("2", 4, 5)
        await self.take(sid, 4, 4)

        me = Explore.space_players[self.GUILD]["2"]
        self.assertEqual((me["seat"], me["x"], me["y"]), ({"x": 4, "y": 4}, 4, 4))
        seated = self.emitted("user_seated")
        self.assertEqual(len(seated), 1)
        self.assertEqual(seated[0].args[1], {"guild_id": self.GUILD, "user_id": "2", "x": 4, "y": 4, "direction": 2})
        self.assertEqual(seated[0].kwargs["room"], self.GUILD)
        self.assertNotIn("skip_sid", seated[0].kwargs)  # 自己也要收到，才知道有沒有搶到位子

    async def test_only_the_bottom_row_of_seat_furniture_can_be_sat_on(self):
        self.place("table", 3, 4)
        self.place("bed", 6, 3)  # 佔 (6,3) 與 (6,4)，能坐的是 (6,4)
        sid = self.enter("2", 5, 4)
        for x, y in ((3, 4), (6, 3), (5, 5)):
            await self.take(sid, x, y)
        self.assertEqual(self.seat_errors(), ["not_a_seat"] * 3)
        await self.take(sid, 6, 4)
        self.assertEqual(self.seat_of("2"), {"x": 6, "y": 4})

    async def test_one_person_per_seat_and_only_from_nearby(self):
        self.place("sofa", 3, 4)
        first, second, far = self.enter("2", 3, 5), self.enter("3", 4, 5), self.enter("4", 10, 10)
        await self.take(first, 3, 4)
        await self.take(second, 3, 4)
        await self.take(far, 4, 4)
        await self.take(second, 4, 4)
        self.assertEqual(self.seat_errors(), ["occupied", "too_far"])
        self.assertEqual((self.seat_of("2"), self.seat_of("3"), self.seat_of("4")), ({"x": 3, "y": 4}, {"x": 4, "y": 4}, None))

    async def test_walking_away_frees_the_seat(self):
        self.place("sofa", 3, 4)
        sid = self.enter("2", 3, 5)
        await self.take(sid, 3, 4)
        await Explore.on_move(sid, {"map_id": 2, "x": 3, "y": 4, "direction": 2})
        self.assertEqual(self.seat_of("2"), {"x": 3, "y": 4})
        await Explore.on_move(sid, {"map_id": 2, "x": 3, "y": 5, "direction": 2})
        self.assertIsNone(self.seat_of("2"))
        await self.take(self.enter("3", 4, 5), 3, 4)
        self.assertEqual(self.seat_errors(), [])

    async def test_standing_up_is_announced_to_the_others(self):
        self.place("sofa", 3, 4)
        sid = self.enter("2", 3, 5)
        await self.take(sid, 3, 4)
        await Explore.on_seat_leave(sid, {"x": 2, "y": 4, "direction": 4})
        await Explore.on_seat_leave(sid, {"x": 2, "y": 4, "direction": 4})  # 已經站著：忽略

        me = Explore.space_players[self.GUILD]["2"]
        self.assertEqual((me["seat"], me["x"], me["y"], me["direction"]), (None, 2, 4, 4))
        stood = self.emitted("user_stood")
        self.assertEqual(len(stood), 1)
        self.assertEqual(stood[0].args[1], {"guild_id": self.GUILD, "user_id": "2", "x": 2, "y": 4, "direction": 4})
        self.assertEqual(stood[0].kwargs["skip_sid"], sid)

    async def test_picking_up_furniture_stands_its_sitters_up(self):
        sofa = self.place("sofa", 3, 4)
        first, second = self.enter("2", 3, 5), self.enter("3", 4, 5)
        await self.take(first, 3, 4)
        await self.take(second, 4, 4)
        await Explore.on_object_remove(self.enter(self.ADMIN, 1, 1), {"id": sofa["id"]})

        self.assertEqual((self.seat_of("2"), self.seat_of("3")), (None, None))
        stood = self.emitted("user_stood")
        self.assertEqual(sorted(call.args[1]["user_id"] for call in stood), ["2", "3"])
        self.assertEqual({(call.args[1]["x"], call.args[1]["y"]) for call in stood}, {(3, 4), (4, 4)})

    async def test_removal_waits_for_a_seat_lookup_then_stands_the_player(self):
        sofa = self.place("sofa", 3, 4)
        player = self.enter("2", 4, 5)
        admin = self.enter(self.ADMIN, 1, 1)
        checked, resume = asyncio.Event(), asyncio.Event()
        to_thread = asyncio.to_thread

        async def delay_after_read(fn, *args, **kwargs):
            result = await to_thread(fn, *args, **kwargs)
            if fn is Explore.find_space_seat:
                checked.set()
                await resume.wait()
            return result

        with patch.object(Explore.asyncio, "to_thread", side_effect=delay_after_read):
            take = asyncio.create_task(self.take(player, 4, 4))
            await asyncio.wait_for(checked.wait(), 2)
            remove = asyncio.create_task(Explore.on_object_remove(admin, {"id": sofa["id"]}))
            await asyncio.sleep(0)
            resume.set()
            await asyncio.gather(take, remove)
        self.assertEqual(Explore.get_space_objects(self.GUILD), [])
        self.assertIsNone(self.seat_of("2"))
        self.assertEqual(len(self.emitted("user_stood")), 1)

    async def test_rejoining_the_room_resets_the_seat(self):
        self.place("sofa", 3, 4)
        sid = self.enter("2", 3, 5)
        await self.take(sid, 3, 4)
        server = {"enabled": True, "require_join": False, "is_public": True, "invite_link": None}
        with patch.object(Explore, "get_explore_server", return_value=server), \
                patch.object(Explore, "_refresh_socket_membership", return_value=({self.GUILD}, True)):
            await Explore.on_join(sid, {"guild_id": self.GUILD, "map_id": 2, "x": 3, "y": 4})
        self.assertIsNone(self.seat_of("2"))
        snapshot = self.emitted("room_state")[0].args[1]["players"]
        self.assertTrue(all("seat" in player for player in snapshot))

    async def test_no_seats_in_the_lobby(self):
        sid = self.add_session(sid="sid-w", user_id="2", room="world")
        await self.take(sid, 3, 4)
        self.assertEqual(self.emitted("user_seated"), [])
        self.assertEqual(self.emitted("seat_error"), [])


class NoteTests(ExploreBackendTestCase):
    GUILD = "111"
    ADMIN = "1"
    CATALOG = {
        "guestbook": {"id": "guestbook", "fw": 2, "fh": 1, "seat": False, "board": True},
        "table": {"id": "table", "fw": 1, "fh": 1, "seat": False, "board": False},
    }

    def setUp(self):
        super().setUp()
        Explore._note_last_posted.clear()
        self.addCleanup(Explore._note_last_posted.clear)
        for name, value in (
            ("_furniture_catalog", dict(self.CATALOG)),
            ("_space_map_size", (23, 13)),
            ("_is_explore_guild_admin", lambda guild_id, user_id: str(user_id) == self.ADMIN),
            ("_get_chat_bridge_channel_id", lambda guild_id: None),
        ):
            patcher = patch.object(Explore, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def join(self, user_id, *, member=True, room=None):
        sid = self.add_session(sid=f"sid-{user_id}", user_id=user_id, room=room or self.GUILD)
        Explore.socket_sessions[sid]["guild_ids"] = [self.GUILD] if member else []
        return sid

    def board(self, x=3, y=4):
        return Explore.place_space_object(self.GUILD, self.ADMIN, "guestbook", x, y, is_admin=True)

    def note_errors(self):
        return [call.args[1]["code"] for call in self.emitted("note_error")]

    async def post(self, sid, text):
        await Explore.on_note_post(sid, {"text": text})

    async def test_members_leave_notes_and_the_room_is_told(self):
        self.board()
        await self.post(self.join("2"), "  see you tomorrow  ")

        notes = Explore.get_space_notes(self.GUILD)
        self.assertEqual([(n["user_id"], n["name"], n["text"]) for n in notes], [("2", "tester", "see you tomorrow")])
        posted = self.emitted("note_posted")
        self.assertEqual(len(posted), 1)
        self.assertEqual(posted[0].args[1], {"guild_id": self.GUILD, "note": notes[0]})
        self.assertEqual(posted[0].kwargs["room"], self.GUILD)
        self.assertNotIn("skip_sid", posted[0].kwargs)  # 自己也要收到，才知道留言的 id
        self.assertEqual(self.emitted("chat_message"), [])  # 留言不會跑進聊天

    async def test_draft_ack_is_correlated_and_old_room_is_ignored(self):
        self.board()
        sid = self.join("2")
        payload = {"text": "hello", "request_id": "n1", "guild_id": "222"}
        await Explore.on_note_post(sid, payload)
        self.assertFalse(Explore.get_space_notes(self.GUILD))
        await Explore.on_note_post(sid, {**payload, "guild_id": self.GUILD})
        self.assertEqual(self.emitted("note_posted")[0].args[1]["request_id"], "n1")
        await Explore.on_note_post(sid, {"text": "next", "request_id": "n2"})
        self.assertEqual(self.emitted("note_error")[0].args[1]["request_id"], "n2")

    async def test_notes_need_a_board_but_outlive_it(self):
        member = self.join("2")
        await self.post(member, "hello")
        self.assertEqual(self.note_errors(), ["no_board"])

        board = self.board()
        await self.post(member, "hello")
        Explore.remove_space_object(self.GUILD, self.ADMIN, board["id"], is_admin=True)
        self.assertEqual([n["text"] for n in Explore.get_space_notes(self.GUILD)], ["hello"])
        self.board(10, 2)  # 換個地方擺回去，留言還在
        self.assertEqual(len(Explore.get_space_notes(self.GUILD)), 1)

    async def test_visitors_can_read_but_not_post(self):
        self.board()
        await self.post(self.join("3", member=False), "hi")
        self.assertEqual(self.note_errors(), ["forbidden"])
        self.assertEqual(Explore.get_space_notes(self.GUILD), [])
        visitor = Explore._build_space_board_payload(self.GUILD, "3", set())
        admin = Explore._build_space_board_payload(self.GUILD, self.ADMIN, set())
        self.assertEqual((visitor["can_post"], visitor["can_manage"]), (False, False))
        self.assertEqual((admin["can_post"], admin["can_manage"], admin["bridged"]), (True, True, False))
        channel = fake_bridge_channel(self.GUILD, {"2": (True, True, True)})
        with patch.object(Explore, "_get_chat_bridge_channel_id", lambda guild_id: 555), \
                patch.object(Explore, "bot", SimpleNamespace(get_channel=MagicMock(return_value=channel))):
            # 只有能在橋接頻道發言的人，留言才會貼過去；訪客不是成員
            self.assertTrue(Explore._build_space_board_payload(self.GUILD, "2", {self.GUILD})["bridged"])
            self.assertFalse(Explore._build_space_board_payload(self.GUILD, "3", set())["bridged"])

    async def test_cooldown_and_per_user_limit(self):
        self.board()
        post = lambda user_id, now: Explore.post_space_note(self.GUILD, user_id, "n", f"t{now}", now=now)
        post("2", 1000)
        with self.assertRaises(Explore.SpaceObjectError) as ctx:
            post("2", 1010)
        self.assertEqual(ctx.exception.code, "too_fast")
        post("4", 1010)  # 冷卻是每個人分開算
        post("2", 1031)
        post("2", 1062)
        with self.assertRaises(Explore.SpaceObjectError) as ctx:
            post("2", 2000)
        self.assertEqual(ctx.exception.code, "note_limit")
        self.assertEqual(len(Explore.get_space_notes(self.GUILD)), Explore.NOTE_PER_USER + 1)

    async def test_text_is_filtered_capped_and_blank_is_ignored(self):
        self.board()
        member = self.join("2")
        await self.post(member, "   ")
        await Explore.on_note_post(member, None)
        self.assertEqual(self.emitted("note_posted"), [])
        await self.post(member, "fuck " + "a" * 300)
        text = Explore.get_space_notes(self.GUILD)[0]["text"]
        self.assertTrue(text.startswith("**** a"))
        self.assertEqual(len(text), Explore.NOTE_MAX_LENGTH)

    async def test_remove_rules(self):
        self.board()
        author, other, admin = self.join("2"), self.join("4"), self.join(self.ADMIN)
        first = Explore.post_space_note(self.GUILD, "2", "a", "one", now=1)["id"]
        second = Explore.post_space_note(self.GUILD, "4", "b", "two", now=1)["id"]

        await Explore.on_note_remove(other, {"id": first})
        await Explore.on_note_remove(author, {"id": first})
        await Explore.on_note_remove(admin, {"id": second})
        await Explore.on_note_remove(admin, {"id": second})
        await Explore.on_note_remove(admin, {"id": "x"})
        self.assertEqual(self.note_errors(), ["not_owner", "not_found"])
        self.assertEqual(Explore.get_space_notes(self.GUILD), [])
        removed = self.emitted("note_removed")
        self.assertEqual([call.args[1]["id"] for call in removed], [first, second])
        self.assertEqual(removed[0].kwargs["room"], self.GUILD)

    async def test_notes_are_scoped_and_the_lobby_has_none(self):
        self.board()
        note = Explore.post_space_note(self.GUILD, "2", "a", "one", now=1)
        await Explore.on_note_remove(self.join(self.ADMIN, room="222"), {"id": note["id"]})
        self.assertEqual(self.note_errors(), ["not_found"])
        await self.post(self.join("5", room="world"), "hi")
        self.assertEqual(self.emitted("note_posted"), [])
        self.assertEqual(len(Explore.get_space_notes(self.GUILD)), 1)

    async def test_bridge_gets_a_copy_that_is_deleted_with_the_note(self):
        self.board()
        partial = SimpleNamespace(delete=AsyncMock())
        channel = fake_bridge_channel(
            self.GUILD, {"2": (True, True, True)},
            send=AsyncMock(return_value=SimpleNamespace(id=999)),
            get_partial_message=MagicMock(return_value=partial),
        )
        fake_bot = SimpleNamespace(get_channel=MagicMock(return_value=channel))
        with patch.object(Explore, "bot", fake_bot), \
                patch.object(Explore, "_get_chat_bridge_channel_id", lambda guild_id: 555):
            member = self.join("2")
            await self.post(member, "@everyone hi")
            content = channel.send.await_args.args[0]
            self.assertEqual(content, "\U0001F4CC **tester**: @everyone hi")
            mentions = channel.send.await_args.kwargs["allowed_mentions"]
            self.assertFalse(mentions.everyone)

            note_id = Explore.get_space_notes(self.GUILD)[0]["id"]
            await Explore.on_note_remove(member, {"id": note_id})
        fake_bot.get_channel.assert_called_with(555)
        channel.get_partial_message.assert_called_once_with(999)
        partial.delete.assert_awaited_once()

    async def test_copy_is_deleted_if_the_note_went_away_while_posting(self):
        partial = SimpleNamespace(delete=AsyncMock())
        channel = fake_bridge_channel(
            self.GUILD, {"2": (True, True, True)},
            send=AsyncMock(return_value=SimpleNamespace(id=999)),
            get_partial_message=MagicMock(return_value=partial),
        )
        with patch.object(Explore, "bot", SimpleNamespace(get_channel=MagicMock(return_value=channel))), \
                patch.object(Explore, "_get_chat_bridge_channel_id", lambda guild_id: 555):
            await Explore._forward_note_to_discord(self.GUILD, {"id": 12345, "user_id": "2", "name": "a", "text": "gone"})
        partial.delete.assert_awaited_once()

    async def test_space_endpoint_returns_latest_notes_and_rights(self):
        self.board()
        for i in range(Explore.NOTE_VISIBLE + 2):
            Explore.post_space_note(self.GUILD, str(100 + i), "n", f"note {i}", now=i)
        client = Explore.app.test_client()

        def fetch(user_id):
            token = Explore._issue_explore_auth_token(int(user_id), "tester", {self.GUILD})
            with patch.object(Explore, "_refresh_explore_auth_guild_ids", return_value=None):
                return client.get(f"/api/explore/space/{self.GUILD}", headers={"Authorization": f"Bearer {token}"}).get_json()

        data = fetch("2")
        texts = [n["text"] for n in data["notes"]]
        self.assertEqual(len(texts), Explore.NOTE_VISIBLE)
        self.assertEqual((texts[0], texts[-1]), ("note 2", f"note {Explore.NOTE_VISIBLE + 1}"))
        self.assertEqual(data["board"]["can_post"], True)
        self.assertEqual(data["board"]["can_manage"], False)
        self.assertEqual(data["board"]["max_length"], Explore.NOTE_MAX_LENGTH)
        previous = fetch("100")["notes"]
        self.assertEqual([n["text"] for n in previous], ["note 0", *texts])
        self.assertEqual(len(fetch("102")["notes"]), Explore.NOTE_VISIBLE)

    async def test_old_personal_notes_can_be_removed_to_free_quota(self):
        self.board()
        for i in range(Explore.NOTE_PER_USER):
            Explore.post_space_note(self.GUILD, "2", "me", str(i), now=i * 60)
        for i in range(Explore.NOTE_VISIBLE):
            Explore.post_space_note(self.GUILD, 100 + i, "other", str(i), now=200 + i)
        visible = Explore.get_space_notes(self.GUILD, viewer_id="2")
        mine = [note for note in visible if note["user_id"] == "2"]
        self.assertEqual(len(mine), Explore.NOTE_PER_USER)
        Explore.remove_space_note(self.GUILD, "2", mine[0]["id"], is_admin=False)
        result = Explore.post_space_note(self.GUILD, "2", "me", "new", now=999)
        self.assertEqual(result["text"], "new")


class GrowthTests(ExploreBackendTestCase):
    GUILD = "111"
    ADMIN = "1"
    NOW = 100_000.0
    CATALOG = {
        "chair": {"id": "chair", "fw": 1, "fh": 1, "seat": True, "board": False, "unlock": 0},
        "statue": {"id": "statue", "fw": 1, "fh": 1, "seat": False, "board": False, "unlock": 2},
        "dragon": {"id": "dragon", "fw": 1, "fh": 1, "seat": False, "board": False, "unlock": 5},
    }

    def setUp(self):
        super().setUp()
        for name, value in (
            ("_furniture_catalog", dict(self.CATALOG)),
            ("_space_map_size", (23, 13)),
            ("_is_explore_guild_admin", lambda guild_id, user_id: str(user_id) == self.ADMIN),
        ):
            patcher = patch.object(Explore, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def enter(self, user_id, *, idle=0.0, seat=None, guild=None):
        """A player in the room whose last action was `idle` seconds before NOW."""
        Explore.space_players.setdefault(guild or self.GUILD, {})[user_id] = {
            "user_id": user_id, "x": 1, "y": 1, "direction": 2, "seat": seat, "active_at": self.NOW - idle,
        }

    def growth_events(self):
        return [call.args[1] for call in self.emitted("space_growth")]

    def minutes(self):
        return Explore.get_space_growth_minutes(self.GUILD)

    async def test_each_active_player_adds_a_minute_and_the_room_is_told(self):
        self.enter("2")
        self.enter("3", idle=60)
        await Explore._growth_tick(self.NOW)

        self.assertEqual(self.minutes(), 2)
        events = self.emitted("space_growth")
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].args[1], {"guild_id": self.GUILD, "minutes": 2, "unlocked": []})
        self.assertEqual(events[0].kwargs["room"], self.GUILD)

    async def test_idle_players_stop_counting_unless_seated_with_company(self):
        idle = Explore.GROWTH_IDLE_SECONDS + 1
        self.enter("2", idle=idle, seat={"x": 1, "y": 1})
        await Explore._growth_tick(self.NOW)
        self.assertEqual(self.minutes(), 0)  # 一個人坐著掛機不算
        self.assertEqual(self.growth_events(), [])

        self.enter("3", idle=idle)
        await Explore._growth_tick(self.NOW)
        self.assertEqual(self.minutes(), 1)  # 有人陪著坐的那位算，站著閒置的不算

    async def test_the_lobby_does_not_grow(self):
        self.enter("2", guild="world")
        await Explore._growth_tick(self.NOW)
        self.assertEqual(self.growth_events(), [])
        with closing(sqlite3.connect(database.db.db_path)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM explore_space_growth").fetchone()[0], 0)

    async def test_spaces_grow_separately(self):
        self.enter("2")
        self.enter("3", guild="222")
        self.enter("4", guild="222")
        await Explore._growth_tick(self.NOW)
        self.assertEqual((self.minutes(), Explore.get_space_growth_minutes("222")), (1, 2))
        self.assertEqual(sorted(call.kwargs["room"] for call in self.emitted("space_growth")), ["111", "222"])

    async def test_crossing_a_threshold_reports_what_was_unlocked(self):
        Explore.add_space_growth({self.GUILD: 2 * 60 - 1})
        self.enter("2")
        await Explore._growth_tick(self.NOW)
        await Explore._growth_tick(self.NOW)
        self.assertEqual(
            [(event["minutes"], event["unlocked"]) for event in self.growth_events()],
            [(120, ["statue"]), (121, [])],
        )

    async def test_locked_furniture_cannot_be_placed_even_by_admins(self):
        sid = self.add_session(sid="sid-admin", user_id=self.ADMIN, room=self.GUILD)
        await Explore.on_object_place(sid, {"item_id": "statue", "x": 3, "y": 4})
        await Explore.on_object_place(sid, {"item_id": "chair", "x": 5, "y": 4})
        self.assertEqual([call.args[1]["code"] for call in self.emitted("decor_error")], ["locked"])
        self.assertEqual([o["item_id"] for o in Explore.get_space_objects(self.GUILD)], ["chair"])

        Explore.add_space_growth({self.GUILD: 120})
        await Explore.on_object_place(sid, {"item_id": "statue", "x": 3, "y": 4})
        self.assertEqual([o["item_id"] for o in Explore.get_space_objects(self.GUILD)], ["chair", "statue"])

    async def test_moving_and_emoting_keep_a_player_active(self):
        sid = self.add_session(sid="sid-2", user_id="2", room=self.GUILD)
        self.enter("2", idle=self.NOW)  # active_at == 0
        await Explore.on_move(sid, {"map_id": 2, "x": 2, "y": 2})
        self.assertGreater(Explore.space_players[self.GUILD]["2"]["active_at"], self.NOW)

        Explore.space_players[self.GUILD]["2"]["active_at"] = 0
        await Explore.on_emote(sid, {"balloon_id": 1})
        self.assertGreater(Explore.space_players[self.GUILD]["2"]["active_at"], self.NOW)

    async def test_only_space_totals_are_stored(self):
        Explore.add_space_growth({self.GUILD: 5})
        with closing(sqlite3.connect(database.db.db_path)) as conn:
            columns = [row[1] for row in conn.execute("PRAGMA table_info(explore_space_growth)")]
            rows = conn.execute("SELECT * FROM explore_space_growth").fetchall()
        self.assertEqual(columns, ["space_key", "minutes"])  # 沒有 user_id：不記誰待了多久
        self.assertEqual(rows, [("guild:111", 5)])

    async def test_space_endpoint_returns_growth(self):
        Explore.add_space_growth({self.GUILD: 42})
        client = Explore.app.test_client()
        token = Explore._issue_explore_auth_token(2, "tester", {self.GUILD})
        with patch.object(Explore, "_refresh_explore_auth_guild_ids", return_value=None):
            space = client.get(f"/api/explore/space/{self.GUILD}", headers={"Authorization": f"Bearer {token}"}).get_json()
            lobby = client.get("/api/explore/space/world", headers={"Authorization": f"Bearer {token}"}).get_json()
        self.assertEqual(space["growth"], {"minutes": 42})
        self.assertIsNone(lobby["growth"])

    async def test_the_timers_start_once(self):
        start = MagicMock()
        with patch.object(Explore, "_background_tasks_started", False), patch.object(Explore.sio, "start_background_task", start):
            _real_ensure_background_tasks()
            _real_ensure_background_tasks()
        self.assertEqual([call.args[0] for call in start.call_args_list], [Explore._growth_loop, Explore._space_music_loop, Explore._space_voice_loop])


class CurrencyNameTests(ExploreBackendTestCase):
    async def test_casino_responses_show_the_global_currency_in_the_players_language(self):
        self.economy.display_currency = lambda name: "Global Coins" if name == "coin" else name
        with Explore.app.app_context():
            casino = Explore._casino_response(lambda: {"balance": 5, "currency_name": "coin"}).get_json()
            custom = Explore._casino_response(lambda: {"currency_name": "Gold"}).get_json()
            plain = Explore._casino_response(lambda: {"balance": 5}).get_json()
        self.assertEqual(casino, {"balance": 5, "currency_name": "Global Coins"})
        self.assertEqual(custom["currency_name"], "Gold")  # 伺服器自訂的名稱不翻
        self.assertNotIn("currency_name", plain)

    async def test_the_real_economy_maps_its_global_token(self):
        import Economy
        with patch.object(Explore, "_economy_mod", Economy):
            with Explore.i18n.use_locale("en"):
                english = Explore._display_currency_name(Economy.GLOBAL_CURRENCY_NAME)
                custom = Explore._display_currency_name("Gold")
            with Explore.i18n.use_locale("zh-TW"):
                chinese = Explore._display_currency_name(Economy.GLOBAL_CURRENCY_NAME)
        self.assertTrue(english.isascii() and english, english)
        self.assertEqual(chinese, Economy.GLOBAL_CURRENCY_NAME)
        self.assertEqual(custom, "Gold")


async def asgi_get(app, path="/", query=b""):
    """One GET through an ASGI app; returns (status, body)."""
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http",
        "path": path, "raw_path": path.encode(), "query_string": query, "root_path": "", "headers": [],
        "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", 80),
    }
    await app(scope, receive, send)
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    return status, b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")


class FlaskThreadTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def slow_app(environ, start_response):
        time.sleep(0.3)
        start_response("200 OK", [("Content-Type", "text/plain")])
        return [threading.current_thread().name.encode()]

    async def test_requests_do_not_wait_for_each_other(self):
        app = Explore.ThreadPoolWsgiToAsgi(self.slow_app)
        start = time.perf_counter()
        results = await asyncio.gather(*(asgi_get(app) for _ in range(3)))
        elapsed = time.perf_counter() - start
        self.assertLess(elapsed, 0.6)  # 排隊的話至少 0.9 秒
        self.assertEqual([status for status, _ in results], [200, 200, 200])
        self.assertTrue(all(body.startswith(b"explore-flask") for _, body in results))

    async def test_each_request_keeps_its_own_locale(self):
        def app(environ, start_response):
            with Explore.i18n.use_locale(environ["QUERY_STRING"]):
                time.sleep(0.2)
                locale = Explore.i18n.current_locale()
            start_response("200 OK", [("Content-Type", "text/plain")])
            return [locale.encode()]

        wrapped = Explore.ThreadPoolWsgiToAsgi(app)
        results = await asyncio.gather(asgi_get(wrapped, query=b"en"), asgi_get(wrapped, query=b"ja"))
        self.assertEqual([body for _, body in results], [b"en", b"ja"])

    async def test_only_matching_paths_use_the_thread_pool(self):
        app = Explore.ThreadPoolWsgiToAsgi(self.slow_app, ("/api/explore/",))

        async def timed(path):
            start = time.perf_counter()
            results = await asyncio.gather(*(asgi_get(app, path) for _ in range(2)))
            return time.perf_counter() - start, {body for _, body in results}

        explore_time, explore_threads = await timed("/api/explore/state")
        other_time, other_threads = await timed("/dashboard")
        self.assertLess(explore_time, 0.5)
        self.assertTrue(all(name.startswith(b"explore-flask") for name in explore_threads))
        # 網站其他模組的路由維持原本的單一執行緒（有些共享狀態沒有 lock）
        self.assertGreaterEqual(other_time, 0.55)
        self.assertFalse(any(name.startswith(b"explore-flask") for name in other_threads))

    async def test_the_site_is_served_through_the_thread_pool(self):
        self.assertIsInstance(Explore.flask_asgi, Explore.ThreadPoolWsgiToAsgi)
        self.assertEqual(Explore.flask_asgi.prefixes, ("/api/explore/", "/explore/"))
        status, body = await asgi_get(Explore.asgi_app, "/api/explore/space/world")
        self.assertEqual(status, 401)
        self.assertIn(b"Unauthorized", body)


class ChatLockTests(ExploreBackendTestCase):
    """P1：聊天限流的同步鎖裡不能 await，不然同一個 event loop 上的下一個事件會卡死整個 bot。"""

    async def test_rate_limit_notice_is_sent_without_holding_the_lock(self):
        sid = self.add_session(room="111")
        held = []

        async def emit(event, *args, **kwargs):
            if event == "chat_error":
                acquired = Explore._chat_lock.acquire(blocking=False)
                if acquired:
                    Explore._chat_lock.release()
                held.append(not acquired)

        with patch.object(Explore.sio, "emit", emit), patch.object(Explore, "_forward_chat_to_discord", AsyncMock()):
            await Explore.on_chat_send(sid, {"text": "one"})
            await Explore.on_chat_send(sid, {"text": "two"})  # 限流
        self.assertEqual(held, [False])

    async def test_a_slow_notice_does_not_block_other_chat(self):
        first, second = self.add_session("sid-a", "1", room="111"), self.add_session("sid-b", "2", room="111")
        Explore._chat_last_sent["1"] = time.time()  # 讓第一個人被限流
        release = asyncio.Event()

        async def emit(event, *args, **kwargs):
            if event == "chat_error":
                await release.wait()  # 提示還在傳送

        with patch.object(Explore.sio, "emit", emit), patch.object(Explore, "_forward_chat_to_discord", AsyncMock()):
            slow = asyncio.create_task(Explore.on_chat_send(first, {"text": "too fast"}))
            try:
                await asyncio.sleep(0)
                # 提示還在傳送時，鎖必須是空的。修正前鎖被佔住：在 event loop 上直接拿會把整個 loop 卡死，
                # 所以這裡在另一條執行緒用逾時去拿，修正前會在這裡失敗而不是卡住。
                acquired = await asyncio.to_thread(Explore._chat_lock.acquire, True, 1)
                if acquired:
                    Explore._chat_lock.release()
                self.assertTrue(acquired, "the chat lock is held while the rate-limit notice is being sent")
                await asyncio.wait_for(Explore.on_chat_send(second, {"text": "hi"}), 2)
                self.assertIn("2", Explore._chat_last_sent)
            finally:
                release.set()
                await slow

    def test_no_await_while_holding_a_sync_lock(self):
        # 整個 Explore.py 都不能在 `with <同步鎖>:` 裡 await
        import ast
        source = Path(Explore.__file__).read_text(encoding="utf-8-sig")
        problems = []
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.With) and any("lock" in ast.unparse(item.context_expr).lower() for item in node.items):
                for inner in ast.walk(node):
                    if isinstance(inner, (ast.Await, ast.AsyncWith, ast.AsyncFor)):
                        problems.append(f"{node.lineno}: {ast.unparse(inner)[:60]}")
        self.assertEqual(problems, [])


class SocketRevocationTests(ExploreBackendTestCase):
    """P1：權限不能只在 join 時檢查。設定改了、離開伺服器、token 到期，已經在空間裡的連線都要被請出去。"""

    GUILD = "111"

    def setUp(self):
        super().setUp()
        Explore.set_server_config(int(self.GUILD), "explore_config", {"enabled": True, "is_public": True})

    def enter(self, sid, user_id, member):
        self.add_session(sid, user_id, room=self.GUILD, token=f"tok-{user_id}")
        Explore.socket_sessions[sid]["guild_ids"] = [self.GUILD] if member else []
        if member:
            Explore.auth_tokens[f"tok-{user_id}"]["guild_ids"] = {self.GUILD}
        Explore.space_players.setdefault(self.GUILD, {})[user_id] = {"user_id": user_id, "x": 1, "y": 1}
        return sid

    def errors_to(self, sid):
        return [call.args[1] for call in self.emitted("error") if call.kwargs.get("to") == sid]

    async def settle(self):
        while Explore._access_check_tasks:
            await asyncio.gather(*list(Explore._access_check_tasks))

    async def test_expired_token_stops_working_after_connect(self):
        sid = self.enter("sid-v", "7", member=True)
        Explore.auth_tokens["tok-7"]["expires_at"] = time.time() - 1
        with patch.object(Explore, "_forward_chat_to_discord", AsyncMock()) as forward:
            await Explore.on_chat_send(sid, {"text": "still here?"})
        self.assertEqual(self.emitted("chat_message"), [])
        forward.assert_not_awaited()
        self.assertEqual(self.errors_to(sid), [{"message": "Unauthorized"}])

    async def test_making_the_space_private_removes_visitors_but_not_members(self):
        visitor = self.enter("sid-v", "7", member=False)
        member = self.enter("sid-m", "8", member=True)
        Explore.set_explore_privacy(int(self.GUILD), False)
        await self.settle()

        self.assertIsNone(Explore.socket_sessions[visitor]["guild_id"])
        self.assertEqual(self.errors_to(visitor), [{"message": "Forbidden", "guild_id": self.GUILD}])
        Explore.sio.leave_room.assert_any_await(visitor, self.GUILD)
        self.assertNotIn("7", Explore.space_players[self.GUILD])
        self.assertEqual(Explore.socket_sessions[member]["guild_id"], self.GUILD)
        self.assertEqual(self.errors_to(member), [])
        left = [call.args[1] for call in self.emitted("user_left")]
        self.assertEqual(left, [{"guild_id": self.GUILD, "user_id": "7"}])

    async def test_disabling_the_space_removes_everyone(self):
        member = self.enter("sid-m", "8", member=True)
        Explore.toggle_explore_server(int(self.GUILD), False)
        await self.settle()
        self.assertIsNone(Explore.socket_sessions[member]["guild_id"])
        self.assertEqual(self.errors_to(member)[0]["message"], "Server not enabled")

    async def test_leaving_the_server_removes_access_to_a_private_space(self):
        Explore.set_explore_privacy(int(self.GUILD), False)
        await self.settle()
        member = self.enter("sid-m", "8", member=True)
        other = self.enter("sid-o", "9", member=True)
        await Explore._on_member_left(int(self.GUILD), 8)

        self.assertIsNone(Explore.socket_sessions[member]["guild_id"])
        self.assertEqual(self.errors_to(member)[0]["message"], "Forbidden")
        self.assertEqual(Explore.socket_sessions[other]["guild_id"], self.GUILD)
        # 登入資料也一起更新，之後的 join 與 HTTP API 不會再用舊清單放行
        self.assertNotIn(self.GUILD, Explore.auth_tokens["tok-8"]["guild_ids"])
        self.assertIn(self.GUILD, Explore.auth_tokens["tok-9"]["guild_ids"])

    async def test_the_minute_loop_disconnects_expired_sessions(self):
        sid = self.enter("sid-v", "7", member=True)
        lobby = self.add_session("sid-l", "6", room=None, token="tok-6")
        Explore.auth_tokens["tok-7"]["expires_at"] = time.time() - 1
        Explore.auth_tokens["tok-6"]["expires_at"] = time.time() - 1
        ticks = AsyncMock(side_effect=[None, asyncio.CancelledError()])
        with patch.object(Explore.sio, "sleep", ticks), patch.object(Explore, "_growth_tick", AsyncMock()):
            with self.assertRaises(asyncio.CancelledError):
                await Explore._growth_loop()
        disconnected = {call.args[0] for call in Explore.sio.disconnect.await_args_list}
        self.assertEqual(disconnected, {sid, lobby})

    async def test_a_stale_membership_list_does_not_open_a_private_space(self):
        Explore.set_explore_privacy(int(self.GUILD), False)
        await self.settle()
        stale = (({self.GUILD}), False)  # Discord 查詢失敗，只剩登入時的舊清單
        for lookup, joined in (((None, None), False), ((False, None), False), ((True, object()), True)):
            with self.subTest(lookup=lookup[0]):
                self.emit.reset_mock()
                Explore.space_players.clear()
                sid = self.add_session("sid-j", "5", room=None, token="tok-5")
                with patch.object(Explore, "_refresh_socket_membership", return_value=stale), \
                        patch.object(Explore, "_lookup_guild_member", AsyncMock(return_value=lookup)):
                    await Explore.on_join(sid, {"guild_id": self.GUILD, "map_id": 2})
                self.assertEqual(Explore.socket_sessions[sid]["guild_id"], self.GUILD if joined else None)
                self.assertEqual(bool(self.emitted("joined")), joined)

    async def test_a_verified_list_still_opens_without_asking_the_bot(self):
        Explore.set_explore_privacy(int(self.GUILD), False)
        await self.settle()
        sid = self.add_session("sid-j", "5", room=None, token="tok-5")
        lookup = AsyncMock()
        with patch.object(Explore, "_refresh_socket_membership", return_value=({self.GUILD}, True)), \
                patch.object(Explore, "_lookup_guild_member", lookup):
            await Explore.on_join(sid, {"guild_id": self.GUILD, "map_id": 2})
        lookup.assert_not_awaited()
        self.assertEqual(Explore.socket_sessions[sid]["guild_id"], self.GUILD)

    async def test_membership_lookup_uses_the_cache_then_the_gateway(self):
        cached = SimpleNamespace(id=8)
        queried = SimpleNamespace(id=9)
        guild = SimpleNamespace(
            get_member=lambda uid: cached if uid == 8 else None,
            query_members=AsyncMock(side_effect=lambda user_ids, cache: [queried] if user_ids == [9] else []),
        )
        with patch.object(Explore.bot, "get_guild", lambda gid: guild if gid == 111 else None):
            self.assertEqual(await Explore._lookup_guild_member("111", "8"), (True, cached))
            self.assertEqual(await Explore._lookup_guild_member("111", "9"), (True, queried))
            self.assertEqual(await Explore._lookup_guild_member("111", "10"), (False, None))
            self.assertEqual(await Explore._lookup_guild_member("222", "8"), (None, None))
            guild.query_members.side_effect = asyncio.TimeoutError()
            self.assertEqual(await Explore._lookup_guild_member("111", "10"), (None, None))
        self.assertTrue(all(call.kwargs.get("cache") for call in guild.query_members.await_args_list))


class BridgePermissionTests(ExploreBackendTestCase):
    """P1：Discord 橋接要看玩家本人在頻道的權限，不是能不能進空間。"""

    GUILD = "111"

    def setUp(self):
        super().setUp()
        Explore._chat_history.clear()
        self.addCleanup(Explore._chat_history.clear)
        # 2 看得到也能發言；3 看得到但不能發言（例如被禁言）；4 是成員但看不到頻道；5 是訪客（不是成員）
        self.channel = fake_bridge_channel(
            self.GUILD,
            {"2": (True, True, True), "3": (True, False, True), "4": (False, False, False)},
            send=AsyncMock(return_value=SimpleNamespace(id=999)),
            get_partial_message=MagicMock(return_value=SimpleNamespace(delete=AsyncMock())),
        )
        fake_bot = SimpleNamespace(get_channel=MagicMock(return_value=self.channel), get_guild=lambda guild_id: None)
        for target, name, value in (
            (Explore, "bot", fake_bot),
            (Explore, "_get_chat_bridge_channel_id", lambda guild_id: 555 if str(guild_id) == self.GUILD else None),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for uid in ("2", "3", "4", "5"):
            self.add_session(f"sid-{uid}", uid, room=self.GUILD, token=f"tok-{uid}")

    def discord_message(self, text):
        return SimpleNamespace(
            author=SimpleNamespace(bot=False, id=77, display_name="mod", name="mod"),
            guild=SimpleNamespace(id=int(self.GUILD)),
            channel=SimpleNamespace(id=555),
            content=text,
        )

    async def test_discord_messages_only_reach_players_who_can_see_the_channel(self):
        await Explore.ExplorerCommands.on_message(None, self.discord_message("staff only"))
        calls = self.emitted("chat_message")
        self.assertEqual({call.kwargs.get("to") for call in calls}, {"sid-2", "sid-3"})
        self.assertTrue(all("room" not in call.kwargs for call in calls))

    async def test_only_players_who_can_talk_in_the_channel_are_forwarded(self):
        for uid in ("2", "3", "4", "5"):
            Explore._chat_last_sent.clear()
            await Explore.on_chat_send(f"sid-{uid}", {"text": f"from {uid}"})
        sent = [call.args[0] for call in self.channel.send.await_args_list]
        self.assertEqual(sent, ["\U0001F3AE **tester**: from 2"])
        # 遊戲裡大家仍然看得到彼此的聊天，只是不會被帶到 Discord
        self.assertEqual(len(self.emitted("chat_message")), 4)

    async def test_history_hides_discord_messages_from_players_who_cannot_read_the_channel(self):
        Explore._append_chat_history(self.GUILD, Explore._make_chat_message(self.GUILD, "77", "mod", "from discord", source="discord"))
        Explore._append_chat_history(self.GUILD, Explore._make_chat_message(self.GUILD, "2", "p", "from game"))
        server = {"enabled": True, "is_public": True, "require_join": False, "invite_link": None}
        texts = {}
        for uid, member in (("2", True), ("4", True), ("5", False)):
            sid = f"join-{uid}"
            self.add_session(sid, uid, room=None, token=f"tok-{uid}")
            self.emit.reset_mock()
            membership = ({self.GUILD} if member else set(), True)
            with patch.object(Explore, "get_explore_server", return_value=server), \
                    patch.object(Explore, "_refresh_socket_membership", return_value=membership):
                await Explore.on_join(sid, {"guild_id": self.GUILD, "map_id": 2})
            history = self.emitted("chat_history")
            texts[uid] = [message["text"] for message in history[0].args[1]["messages"]] if history else []
        self.assertEqual(texts, {"2": ["from discord", "from game"], "4": ["from game"], "5": ["from game"]})

    async def test_joining_empty_room_clears_previous_chat_history(self):
        server = {"enabled": True, "is_public": True, "require_join": False, "invite_link": None}
        with patch.object(Explore, "get_explore_server", return_value=server), \
                patch.object(Explore, "_refresh_socket_membership", return_value=({self.GUILD}, True)):
            await Explore.on_join("sid-2", {"guild_id": self.GUILD, "map_id": 2})
        history = self.emitted("chat_history")
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0].args[1], {"guild_id": self.GUILD, "messages": []})
        self.assertEqual(history[0].kwargs["to"], "sid-2")

    async def test_notes_are_copied_only_for_players_who_can_talk_in_the_channel(self):
        for uid in ("2", "3", "5"):
            await Explore._forward_note_to_discord(self.GUILD, {"id": int(uid), "user_id": uid, "name": "n", "text": f"note {uid}"})
        self.assertEqual([call.args[0] for call in self.channel.send.await_args_list], ["\U0001F4CC **n**: note 2"])
        rights = {uid: Explore._build_space_board_payload(self.GUILD, uid, {self.GUILD})["bridged"] for uid in ("2", "3", "4")}
        self.assertEqual(rights, {"2": True, "3": False, "4": False})

    async def test_a_channel_from_another_server_is_never_bridged(self):
        other = fake_bridge_channel("999", {"2": (True, True, True)}, send=AsyncMock())
        with patch.object(Explore, "bot", SimpleNamespace(get_channel=MagicMock(return_value=other))):
            self.assertIsNone(Explore._get_chat_bridge_channel(self.GUILD))
            await Explore._forward_chat_to_discord(self.GUILD, "p", "hi", "2")
        other.send.assert_not_awaited()


class SpaceMusicTests(ExploreBackendTestCase):
    """自動風琴：空間裡跟著 Yee 在這個伺服器播放的音樂；只有看得到那個語音頻道的成員收得到曲名。"""

    GUILD = "111"
    SONG = {
        "title": "Yee Song", "author": "Dino", "thumbnail": "/api/explore/music/thumbnail/abc",
        "url": "https://example.com/yee", "current": 42, "is_paused": False, "is_radio": False,
    }

    def setUp(self):
        super().setUp()
        Explore._space_music_sent.clear()
        Explore._music_member_lookups.clear()
        self.addCleanup(Explore._space_music_sent.clear)
        self.addCleanup(Explore._music_member_lookups.clear)
        self.state = dict(self.SONG)
        # 2 看得到語音頻道；4 是成員但看不到；5 不是成員
        self.can_view = {"2": True, "4": False}
        self.members = {int(uid): SimpleNamespace(id=int(uid)) for uid in self.can_view}
        channel = SimpleNamespace(
            id=777, permissions_for=lambda member: SimpleNamespace(view_channel=self.can_view[str(member.id)])
        )
        self.guild = SimpleNamespace(
            id=int(self.GUILD), voice_client=SimpleNamespace(channel=channel),
            get_member=lambda uid: self.members.get(int(uid)),
        )
        self.lookup = AsyncMock(return_value=(False, None))
        fake_bot = SimpleNamespace(get_guild=lambda gid: self.guild if int(gid) == int(self.GUILD) else None)
        for target, name, value in (
            (Explore, "bot", fake_bot),
            (Explore, "_get_music_state", lambda gid: dict(self.state) if self.state and int(gid) == int(self.GUILD) else None),
            (Explore, "_lookup_guild_member", self.lookup),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for uid in ("2", "4", "5"):
            self.add_session(f"sid-{uid}", uid, room=self.GUILD, token=f"tok-{uid}")

    def sent(self):
        return {call.kwargs["to"]: call.args[1] for call in self.emitted("space_music")}

    async def test_only_members_who_can_see_the_voice_channel_get_the_song(self):
        await Explore._sync_space_music()

        self.assertEqual(list(self.sent()), ["sid-2"])
        self.assertEqual(self.sent()["sid-2"], {
            "guild_id": self.GUILD, "playing": True, "title": "Yee Song", "author": "Dino",
            "thumbnail": "/api/explore/music/thumbnail/abc", "url": "https://example.com/yee",
            "is_paused": False, "is_radio": False,
        })  # 沒有播放進度：每一輪都會變，也用不到

    async def test_nothing_is_sent_again_until_something_changes(self):
        await Explore._sync_space_music()
        await Explore._sync_space_music()
        self.assertEqual(len(self.emitted("space_music")), 1)

        self.state["current"] = 99  # 播放進度不算變化
        await Explore._sync_space_music()
        self.assertEqual(len(self.emitted("space_music")), 1)

        self.state["is_paused"] = True
        await Explore._sync_space_music()
        self.state = dict(self.SONG, title="Next Song")
        await Explore._sync_space_music()
        self.state = None
        await Explore._sync_space_music()
        events = [call.args[1] for call in self.emitted("space_music")]
        self.assertEqual(
            [(event["playing"], event.get("title"), event.get("is_paused")) for event in events],
            [(True, "Yee Song", False), (True, "Yee Song", True), (True, "Next Song", False), (False, None, None)],
        )
        self.assertTrue(all(call.kwargs["to"] == "sid-2" for call in self.emitted("space_music")))

    async def test_losing_sight_of_the_channel_silences_the_organ(self):
        await Explore._sync_space_music()
        self.can_view["2"] = False  # 例如 bot 換到一個看不到的語音頻道
        await Explore._sync_space_music()
        self.assertEqual([call.args[1]["playing"] for call in self.emitted("space_music")], [True, False])

    async def test_an_uncached_member_is_looked_up_once(self):
        Explore.socket_sessions.clear()
        self.add_session("sid-6", "6", room=self.GUILD, token="tok-6")
        self.can_view["6"] = True
        member = SimpleNamespace(id=6)

        async def lookup(guild_id, user_id):
            self.members[6] = member  # 查到的成員會放進快取
            return True, member

        self.lookup.side_effect = lookup
        await Explore._sync_space_music()
        self.assertEqual(list(self.sent()), ["sid-6"])

        self.members.pop(6)
        self.state = dict(self.SONG, title="Next Song")
        await Explore._sync_space_music()
        self.lookup.assert_awaited_once()  # 查不到也不再查；這一輪就收不到

    async def test_non_members_are_never_told(self):
        Explore.socket_sessions.clear()
        self.add_session("sid-5", "5", room=self.GUILD, token="tok-5")
        await Explore._sync_space_music()
        await Explore._sync_space_music()
        self.assertEqual(self.emitted("space_music"), [])
        self.lookup.assert_awaited_once()

    async def test_the_lobby_and_other_spaces_are_left_alone(self):
        Explore.socket_sessions.clear()
        self.add_session("sid-lobby", "2", room="world", token="tok-2")
        self.add_session("sid-other", "2", room="222", token="tok-2b")
        await Explore._sync_space_music()
        self.assertEqual(self.emitted("space_music"), [])

    async def test_an_expired_login_gets_no_song(self):
        Explore.auth_tokens["tok-2"]["expires_at"] = time.time() - 1
        await Explore._sync_space_music()
        self.assertEqual(self.emitted("space_music"), [])

    async def test_joining_the_space_always_hears_the_current_state(self):
        # 遊戲進空間時會把之前收到的狀態當作過期，所以每次進來都要送，沒在播（或看不到）也送
        Explore.socket_sessions.clear()
        server = {"enabled": True, "is_public": False, "require_join": False, "invite_link": None}

        async def join(sid, user_id):
            self.add_session(sid, user_id, room=None, token=f"tok-{user_id}")
            with patch.object(Explore, "get_explore_server", return_value=server), \
                    patch.object(Explore, "_refresh_socket_membership", return_value=({self.GUILD}, True)), \
                    patch.object(Explore, "_get_chat_bridge_channel", return_value=None):
                await Explore.on_join(sid, {"guild_id": self.GUILD, "map_id": 2})

        await join("join-2", "2")
        await join("join-4", "4")
        self.assertEqual(self.sent()["join-2"]["title"], "Yee Song")
        self.assertEqual(self.sent()["join-4"], {"guild_id": self.GUILD, "playing": False})

        await join("join-2", "2")  # 同一條連線再進來一次：內容沒變也要送
        self.assertEqual(len([c for c in self.emitted("space_music") if c.kwargs["to"] == "join-2"]), 2)

    async def test_music_controls_in_the_game_update_the_organ_right_away(self):
        await Explore._emit_music_update(int(self.GUILD))
        self.assertEqual(list(self.sent()), ["sid-2"])

    async def test_disconnected_players_are_forgotten(self):
        await Explore._sync_space_music()
        Explore.socket_sessions.pop("sid-2")
        await Explore._sync_space_music()
        self.assertNotIn("sid-2", Explore._space_music_sent)


def fake_voice_member(user_id, name, *, bot=False, self_mute=False, mute=False, self_deaf=False, deaf=False):
    voice = SimpleNamespace(self_mute=self_mute, mute=mute, self_deaf=self_deaf, deaf=deaf)
    return SimpleNamespace(id=int(user_id), display_name=name, name=name.lower(), bot=bot, voice=voice)


class VoiceBoardTests(ExploreBackendTestCase):
    """語音看板：空間裡顯示誰在語音頻道；每個人只看得到自己在 Discord 看得到的頻道。"""

    GUILD = "111"
    ADMIN = "1"
    CATALOG = {
        "chair": {"id": "chair", "fw": 1, "fh": 1},
        "voice_board": {"id": "voice_board", "fw": 2, "fh": 1, "wall": True, "voice": True},
    }

    def setUp(self):
        super().setUp()
        Explore._space_voice_sent.clear()
        Explore._music_member_lookups.clear()
        self.addCleanup(Explore._space_voice_sent.clear)
        self.addCleanup(Explore._music_member_lookups.clear)
        self.bob = fake_voice_member(11, "bob", self_mute=True)
        self.lounge = SimpleNamespace(
            id=501, name="Lounge", position=0, category=None,
            members=[fake_voice_member(12, "Zed"), self.bob, fake_voice_member(13, "alice", deaf=True), fake_voice_member(99, "Yee", bot=True)],
            permissions_for=lambda member: SimpleNamespace(view_channel=True),
        )
        # 只有管理員看得到的頻道
        self.staff = SimpleNamespace(
            id=502, name="Staff", position=1, category=None,
            members=[fake_voice_member(14, "mod")],
            permissions_for=lambda member: SimpleNamespace(view_channel=member.id == int(self.ADMIN)),
        )
        self.empty = SimpleNamespace(id=503, name="Empty", position=2, category=None, members=[],
                                     permissions_for=lambda member: SimpleNamespace(view_channel=True))
        self.stage = SimpleNamespace(id=504, name="Stage", position=0, category=SimpleNamespace(position=5),
                                     members=[fake_voice_member(15, "speaker")],
                                     permissions_for=lambda member: SimpleNamespace(view_channel=True))
        self.viewers = {uid: SimpleNamespace(id=uid) for uid in (1, 2)}  # 3 是其他伺服器的訪客
        self.guild = SimpleNamespace(
            id=int(self.GUILD), voice_channels=[self.empty, self.staff, self.lounge], stage_channels=[self.stage],
            get_member=lambda uid: self.viewers.get(int(uid)),
        )
        self.lookup = AsyncMock(return_value=(False, None))
        fake_bot = SimpleNamespace(get_guild=lambda gid: self.guild if int(gid) == int(self.GUILD) else None)
        for target, name, value in (
            (Explore, "bot", fake_bot),
            (Explore, "_furniture_catalog", dict(self.CATALOG)),
            (Explore, "_space_map_size", (23, 13)),
            (Explore, "_is_explore_guild_admin", lambda guild_id, user_id: str(user_id) == self.ADMIN),
            (Explore, "_lookup_guild_member", self.lookup),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def join(self, user_id, *, member=True):
        sid = self.add_session(sid=f"sid-{user_id}", user_id=user_id, room=self.GUILD, token=f"tok-{user_id}")
        Explore.socket_sessions[sid]["guild_ids"] = [self.GUILD] if member else []
        return sid

    def hang_board(self):
        Explore.place_space_object(self.GUILD, self.ADMIN, "voice_board", 3, 1, is_admin=True)

    def sent(self):
        return {call.kwargs["to"]: call.args[1] for call in self.emitted("space_voice")}

    def test_view_lists_people_in_the_channels_the_viewer_can_see(self):
        admin = Explore._space_voice_view(self.guild, self.viewers[1])
        self.assertEqual([c["name"] for c in admin["channels"]], ["Lounge", "Staff", "Stage"])  # 空的頻道不列
        self.assertEqual(admin["total"], 5)  # bot 不算
        self.assertEqual(
            admin["channels"][0]["members"],
            [
                {"user_id": "13", "name": "alice", "muted": False, "deafened": True},
                {"user_id": "11", "name": "bob", "muted": True, "deafened": False},
                {"user_id": "12", "name": "Zed", "muted": False, "deafened": False},
            ],
        )
        member = Explore._space_voice_view(self.guild, self.viewers[2])
        self.assertEqual([c["name"] for c in member["channels"]], ["Lounge", "Stage"])  # 看不到 Staff
        self.assertEqual(member["total"], 4)

    def test_view_limits_names_and_channels(self):
        with patch.object(Explore, "VOICE_MEMBER_LIMIT", 2), patch.object(Explore, "VOICE_CHANNEL_LIMIT", 1):
            view = Explore._space_voice_view(self.guild, self.viewers[1])
        self.assertEqual(len(view["channels"]), 1)
        self.assertEqual((len(view["channels"][0]["members"]), view["channels"][0]["more"]), (2, 1))
        self.assertEqual((view["more_channels"], view["total"]), (2, 5))

    async def test_nothing_is_sent_without_a_voice_board(self):
        self.join(self.ADMIN)
        Explore.place_space_object(self.GUILD, self.ADMIN, "chair", 3, 4, is_admin=True)
        await Explore._sync_space_voice(force=True)
        self.assertEqual(self.sent(), {})

    async def test_each_player_gets_only_what_they_can_see(self):
        self.hang_board()
        self.join(self.ADMIN)
        self.join("2")
        self.join("3", member=False)  # 其他伺服器的訪客（公開空間）
        await Explore._sync_space_voice()

        sent = self.sent()
        self.assertEqual([c["name"] for c in sent["sid-1"]["channels"]], ["Lounge", "Staff", "Stage"])
        self.assertEqual([c["name"] for c in sent["sid-2"]["channels"]], ["Lounge", "Stage"])
        self.assertEqual(sent["sid-3"], {"guild_id": self.GUILD, "enabled": True, "visible": False})
        self.assertTrue(sent["sid-1"]["visible"] and sent["sid-1"]["enabled"])

    async def test_people_no_longer_in_the_server_see_nothing(self):
        # bot 的快取裡還有這個人，但他的 Discord 伺服器清單裡已經沒有這個伺服器（例如剛退出）
        self.hang_board()
        self.join("2", member=False)
        await Explore._sync_space_voice()
        self.assertEqual(self.sent()["sid-2"], {"guild_id": self.GUILD, "enabled": True, "visible": False})

    async def test_members_the_bot_cannot_find_see_nothing(self):
        self.hang_board()
        self.join("7")  # 名單上是成員，但 bot 查不到這個人
        await Explore._sync_space_voice()
        self.assertEqual(self.sent()["sid-7"]["visible"], False)
        self.lookup.assert_awaited_once()
        await Explore._sync_space_voice(force=True)
        self.lookup.assert_awaited_once()  # 每個程序只查一次

    async def test_expired_logins_see_nothing(self):
        self.hang_board()
        sid = self.join(self.ADMIN)
        Explore.auth_tokens[Explore.socket_sessions[sid]["auth_token"]]["expires_at"] = time.time() - 1
        await Explore._sync_space_voice()
        self.assertEqual(self.sent()["sid-1"]["visible"], False)

    async def test_only_changes_are_sent_again(self):
        self.hang_board()
        self.join("2")
        await Explore._sync_space_voice()
        await Explore._sync_space_voice()
        self.assertEqual(len(self.emitted("space_voice")), 1)

        self.bob.voice.self_mute = False  # bob 解除靜音
        await Explore._sync_space_voice()
        self.assertEqual(len(self.emitted("space_voice")), 2)
        self.assertFalse(self.emitted("space_voice")[-1].args[1]["channels"][0]["members"][1]["muted"])

        await Explore._sync_space_voice(sid="sid-2", force=True)
        self.assertEqual(len(self.emitted("space_voice")), 3)

    async def test_placing_a_board_sends_it_to_the_room(self):
        admin = self.join(self.ADMIN)
        self.join("2")
        await Explore.on_object_place(admin, {"item_id": "voice_board", "x": 3, "y": 1})
        self.assertEqual(sorted(self.sent()), ["sid-1", "sid-2"])

    async def test_admins_can_turn_it_off_and_no_names_are_sent(self):
        Explore._update_explore_server_config(int(self.GUILD), member_decor=True)
        self.hang_board()
        admin = self.join(self.ADMIN)
        member = self.join("2")

        await Explore.on_decor_settings(member, {"voice_board": False})
        self.assertEqual([c.args[1]["code"] for c in self.emitted("decor_error")], ["forbidden"])
        self.assertTrue(Explore.get_explore_server(int(self.GUILD))["voice_board"])

        await Explore.on_decor_settings(admin, {"voice_board": False})
        server = Explore.get_explore_server(int(self.GUILD))
        self.assertEqual((server["voice_board"], server["member_decor"]), (False, True))  # 成員佈置不受影響
        self.assertEqual(
            self.emitted("space_settings")[-1].args[1],
            {"guild_id": self.GUILD, "member_decor": True, "voice_board": False},
        )
        self.assertEqual(self.sent(), {sid: {"guild_id": self.GUILD, "enabled": False} for sid in ("sid-1", "sid-2")})

        await Explore.on_decor_settings(admin, {"voice_board": True})
        self.assertTrue(self.sent()["sid-2"]["visible"])

    async def test_old_clients_settings_leave_the_board_alone(self):
        admin = self.join(self.ADMIN)
        Explore._update_explore_server_config(int(self.GUILD), voice_board=False)
        await Explore.on_decor_settings(admin, {"member_decor": True})
        self.assertEqual(Explore.get_explore_server(int(self.GUILD))["voice_board"], False)
        before = len(self.emitted("space_settings"))
        await Explore.on_decor_settings(admin, {})
        self.assertEqual(len(self.emitted("space_settings")), before)

    def test_board_is_on_by_default(self):
        self.assertTrue(Explore._normalize_explore_server_config({})["voice_board"])
        self.assertTrue(Explore._normalize_explore_server_config({"member_decor": True})["voice_board"])  # 舊的設定
        self.assertFalse(Explore._normalize_explore_server_config({"voice_board": False})["voice_board"])
        server = Explore.get_explore_server(int(self.GUILD))
        self.assertTrue(Explore._build_space_decor_payload(self.GUILD, self.ADMIN, {self.GUILD}, server)["voice_board"])

    async def test_voice_state_updates_resync_that_space(self):
        with patch.object(Explore, "_sync_space_voice", AsyncMock()) as sync:
            member = SimpleNamespace(guild=SimpleNamespace(id=int(self.GUILD)))
            await Explore.ExplorerCommands.on_voice_state_update(SimpleNamespace(), member, None, None)
        sync.assert_awaited_once_with(self.GUILD, sid=None, force=False)

    async def test_sync_errors_are_logged_not_raised(self):
        with patch.object(Explore, "_sync_space_voice", AsyncMock(side_effect=RuntimeError("boom"))), \
                patch.object(Explore, "log") as fake_log:
            await Explore._sync_space_voice_safely(self.GUILD)
        fake_log.assert_called_once()


class VisitorSnapshotTests(ExploreBackendTestCase):
    MIDNIGHT = datetime(2026, 12, 12, 16, tzinfo=timezone.utc).timestamp()  # 台灣 12/13 零時

    def rows(self):
        with closing(database.db.get_connection()) as conn:
            return conn.execute(
                "SELECT day, build, metric, dim, bucket, count FROM explore_metrics_daily "
                "WHERE metric = ? ORDER BY day, bucket", (explore_metrics.VISITOR_SNAPSHOT,),
            ).fetchall()

    def test_counts_distinct_visitors_per_space_including_members_and_guests(self):
        now = self.MIDNIGHT
        for size in (1, 2, 3, 4):
            for uid in range(1, size + 1):
                Explore.record_space_visit(size, uid, "Name", uid == 1, now=now)
        Explore.record_space_visit(2, 1, "Again", True, now=now)
        Explore.record_space_visit(2, 99, "Hidden", True, now=now)
        Explore.set_visits_hidden(99, True)
        Explore._snapshot_space_visitors(now)
        self.assertEqual([(bucket, n) for *_, bucket, n in self.rows()], [("1", 1), ("2", 1), ("3+", 2)])

    def test_inclusive_seven_day_boundary_excludes_stale_future_and_non_guild_rows(self):
        now = self.MIDNIGHT
        cutoff = now - Explore.VISIT_KEEP_SECONDS
        with closing(database.db.get_connection()) as conn:
            conn.executemany(
                "INSERT INTO explore_space_visits VALUES (?, ?, NULL, 0, ?)",
                [("guild:1", "1", cutoff - 0.1), ("guild:1", "2", cutoff), ("guild:1", "3", now),
                 ("guild:1", "4", now + 0.1), ("world", "5", now), ("user:9", "6", now)],
            )
            conn.commit()
        Explore._snapshot_space_visitors(now)
        self.assertEqual([(bucket, n) for *_, bucket, n in self.rows()], [("1", 0), ("2", 1), ("3+", 0)])

    def test_empty_day_restart_new_build_and_taiwan_midnight(self):
        now = self.MIDNIGHT
        self.metrics.incr("street", "directory", "all")
        Explore._snapshot_space_visitors(now - 60)
        for uid in range(3):
            Explore.record_space_visit(7, uid + 1, None, False, now=now - 30)
        Explore._snapshot_space_visitors(now - 10)
        restarted = explore_metrics.MetricsBuffer(lambda: database.db.db_path, "nextbuild")
        with patch.object(Explore, "_metrics", restarted):
            Explore._snapshot_space_visitors(now - 1)
            Explore._snapshot_space_visitors(now)
        rows = self.rows()
        self.assertEqual(len(rows), 6)
        self.assertEqual([(day, build, count) for day, build, _, _, bucket, count in rows if bucket == "3+"],
                         [("2026-12-12", "testbuild", 0), ("2026-12-13", "nextbuild", 1)])
        self.assertEqual(self.metrics.flush(), 1)  # 快照沒有取走事件計數
        report = explore_metrics.format_summary(rows)
        self.assertIn("2026-12-12  3 位以上：0 間", report)
        self.assertIn("2026-12-13  3 位以上：1 間", report)

    async def test_concurrent_builds_only_commit_one_snapshot(self):
        def snapshot(build):
            buffer = explore_metrics.MetricsBuffer(lambda: database.db.db_path, build)
            with closing(database.db.get_connection()) as conn:
                explore_metrics.record_visitor_snapshot(buffer, conn, self.MIDNIGHT, Explore.VISIT_KEEP_SECONDS)

        await asyncio.gather(*(asyncio.to_thread(snapshot, build) for build in ("first", "second")))
        rows = self.rows()
        self.assertEqual(len(rows), 3)
        self.assertEqual(len({row[1] for row in rows}), 1)

    def test_interrupted_snapshot_rolls_back_and_can_retry(self):
        incr = self.metrics.incr

        def fail_second(metric, dim, bucket, *args, **kwargs):
            if bucket == "2":
                raise sqlite3.OperationalError("interrupted")
            return incr(metric, dim, bucket, *args, **kwargs)

        with patch.object(self.metrics, "incr", fail_second), self.assertRaises(sqlite3.OperationalError):
            Explore._snapshot_space_visitors(self.MIDNIGHT)
        self.assertEqual(self.rows(), [])
        Explore._snapshot_space_visitors(self.MIDNIGHT)
        self.assertEqual(len(self.rows()), 3)

    def test_cli_and_stored_values_are_anonymous_and_explain_opt_out(self):
        now = time.time()
        for uid in (812345670, 812345671, 812345672):
            Explore.record_space_visit(923456789, uid, "PrivateName", True, now=now)
        Explore._snapshot_space_visitors(now)
        output = io.StringIO()
        with patch.object(sys, "argv", ["explore_metrics.py", "--db", database.db.db_path, "--days", "7"]), \
                redirect_stdout(output):
            explore_metrics._main()
        report = output.getvalue()
        self.assertIn("3 位以上：1 間", report)
        self.assertIn("偏低", report)
        for private in ("923456789", "81234567", "PrivateName", "guild:"):
            self.assertNotIn(private, report + str(self.rows()))

    async def test_ready_loop_retries_failures_and_skips_successful_day_without_players(self):
        self.assertIn(Explore._visitor_snapshot_loop, Explore.on_ready_tasks)
        today, tomorrow = "2026-12-12", "2026-12-13"
        with patch.object(explore_metrics, "today_key", side_effect=[today, today, today, tomorrow]), \
                patch.object(Explore, "_snapshot_space_visitors",
                             side_effect=[sqlite3.OperationalError("locked"), today, tomorrow]) as snapshot, \
                patch.object(asyncio, "sleep", AsyncMock(side_effect=[None, None, None, asyncio.CancelledError()])), \
                patch.object(Explore, "log") as log, self.assertRaises(asyncio.CancelledError):
            await Explore._visitor_snapshot_loop()
        self.assertEqual(snapshot.call_count, 3)
        log.assert_called_once()


class VisitTests(ExploreBackendTestCase):
    """門牌卡片的「最近來過的人」：成員看得到成員的名字，其他伺服器的訪客只算人數，可以選擇不被列出。"""

    GUILD = "111"
    HOUR = 3600

    def setUp(self):
        super().setUp()
        self.NOW = float(int(time.time()))  # 讀名單的地方用現在的時間，測試資料要貼近現在
        guild = SimpleNamespace(
            id=int(self.GUILD), name="Yee Home", icon=SimpleNamespace(key="abc"),
            voice_client=None, get_member=lambda uid: None,
        )
        fake_bot = SimpleNamespace(guilds=[guild], get_guild=lambda gid: guild if str(gid) == self.GUILD else None)
        patcher = patch.object(Explore, "bot", fake_bot)
        patcher.start()
        self.addCleanup(patcher.stop)

    def visit(self, user_id, name, member=True, hours_ago=0.0):
        Explore.record_space_visit(self.GUILD, user_id, name, member, now=self.NOW - hours_ago * self.HOUR)

    def rows(self):
        with closing(sqlite3.connect(database.db.db_path)) as conn:
            return conn.execute(
                "SELECT space_key, user_id, name, is_member FROM explore_space_visits ORDER BY user_id"
            ).fetchall()

    def listed(self, viewer="1"):
        return Explore.get_space_visits(self.GUILD, viewer, now=self.NOW)

    async def test_members_see_other_members_newest_first(self):
        self.visit("2", "Alice", hours_ago=5)
        self.visit("3", "Bob", hours_ago=1)
        self.visit("1", "Me", hours_ago=0)
        visits = self.listed(viewer="1")
        self.assertEqual([(m["name"], m["ts"]) for m in visits["members"]], [("Bob", int(self.NOW - self.HOUR)), ("Alice", int(self.NOW - 5 * self.HOUR))])
        self.assertEqual((visits["more"], visits["others"]), (0, 0))

    async def test_visitors_from_other_servers_are_only_counted(self):
        self.visit("2", "Alice")
        self.visit("8", "Stranger", member=False)
        self.assertEqual(self.listed()["others"], 1)
        self.assertEqual([m["user_id"] for m in self.listed()["members"]], ["2"])
        self.assertEqual(self.rows(), [("guild:111", "2", "Alice", 1), ("guild:111", "8", None, 0)])  # 訪客的名字不存

    async def test_a_week_old_visit_is_gone(self):
        self.visit("2", "Alice", hours_ago=7 * 24 + 1)
        self.assertEqual(self.listed()["members"], [])
        self.visit("3", "Bob")  # 下一次寫入時刪掉過期的
        self.assertEqual([row[1] for row in self.rows()], ["3"])

    async def test_the_list_is_capped(self):
        for index in range(Explore.VISIT_LIST_LIMIT + 3):
            self.visit(str(100 + index), f"p{index}", hours_ago=index / 10)
        visits = self.listed()
        self.assertEqual(len(visits["members"]), Explore.VISIT_LIST_LIMIT)
        self.assertEqual(visits["more"], 3)
        self.assertEqual(visits["members"][0]["name"], "p0")

    async def test_non_members_see_no_names(self):
        self.visit("2", "Alice")
        payload = Explore._build_space_visits_payload(self.GUILD, "9", set())
        self.assertEqual(
            (payload["can_see"], payload["members"], payload["others"]),
            (False, [], 0),
        )
        member_view = Explore._build_space_visits_payload(self.GUILD, "1", {self.GUILD})
        self.assertEqual([m["name"] for m in member_view["members"]], ["Alice"])

    async def test_hiding_removes_every_visit_and_stops_new_ones(self):
        self.visit("2", "Alice")
        Explore.record_space_visit("222", "2", "Alice", True, now=self.NOW)
        Explore.set_visits_hidden("2", True)
        self.assertEqual(self.rows(), [])
        self.visit("2", "Alice")
        self.assertEqual(self.rows(), [])
        self.assertTrue(Explore._build_space_visits_payload(self.GUILD, "2", {self.GUILD})["hidden"])

        Explore.set_visits_hidden("2", False)
        self.visit("2", "Alice")
        self.assertEqual(len(self.rows()), 1)

    async def test_visit_preference_and_cleanup_commit_or_roll_back_together(self):
        self.visit("2", "Alice")
        with closing(database.db.get_connection()) as conn, conn:
            conn.execute("""CREATE TRIGGER fail_cleanup BEFORE DELETE ON explore_space_visits
                            BEGIN SELECT RAISE(ABORT, 'fixture'); END""")
        with self.assertRaises(sqlite3.Error):
            Explore.set_visits_hidden("2", True)
        self.assertFalse(Explore.is_visits_hidden("2"))
        self.assertEqual(len(self.rows()), 1)

    async def test_concurrent_hide_leaves_no_named_records(self):
        await asyncio.gather(
            asyncio.to_thread(self.visit, "2", "Alice"),
            asyncio.to_thread(Explore.pet_space_mascot, self.GUILD, "2", "Alice", True),
            asyncio.to_thread(Explore.set_visits_hidden, "2", True),
        )
        self.assertTrue(Explore.is_visits_hidden("2"))
        self.assertFalse(self.rows())
        self.assertFalse(Explore.get_mascot_petters(self.GUILD)["petters"])

    async def test_joining_records_the_visit_and_leaving_updates_its_time(self):
        server = {"enabled": True, "is_public": True, "require_join": False, "invite_link": None}

        async def join(sid, user_id, member):
            self.add_session(sid, user_id, room=None, token=f"tok-{user_id}")
            with patch.object(Explore, "get_explore_server", return_value=server), \
                    patch.object(Explore, "_refresh_socket_membership", return_value=({self.GUILD} if member else set(), True)), \
                    patch.object(Explore, "_get_chat_bridge_channel", return_value=None):
                await Explore.on_join(sid, {"guild_id": self.GUILD, "map_id": 2})

        await join("sid-2", "2", member=True)
        await join("sid-8", "8", member=False)
        self.assertEqual(self.rows(), [("guild:111", "2", "tester", 1), ("guild:111", "8", None, 0)])

        with closing(sqlite3.connect(database.db.db_path)) as conn:
            conn.execute("UPDATE explore_space_visits SET last_visit = 5")
            conn.commit()
        await Explore.on_leave("sid-2", {"guild_id": self.GUILD})
        await Explore.disconnect("sid-8")
        with closing(sqlite3.connect(database.db.db_path)) as conn:
            times = [row[0] for row in conn.execute("SELECT last_visit FROM explore_space_visits")]
        self.assertTrue(times and all(t >= self.NOW for t in times))  # 離開時更新成現在

    async def test_the_lobby_is_not_recorded(self):
        sid = self.add_session("sid-2", "2", room=None)
        await Explore.on_join(sid, {"guild_id": "world", "map_id": 1})
        self.assertEqual(self.rows(), [])

    async def test_only_what_the_card_needs_is_stored(self):
        with closing(sqlite3.connect(database.db.db_path)) as conn:
            columns = [row[1] for row in conn.execute("PRAGMA table_info(explore_space_visits)")]
        self.assertEqual(columns, ["space_key", "user_id", "name", "is_member", "last_visit"])

    def get(self, path, user_id=1, guild_ids=None):
        client = Explore.app.test_client()
        token = Explore._issue_explore_auth_token(user_id, "tester", guild_ids if guild_ids is not None else {self.GUILD})
        with patch.object(Explore, "_refresh_explore_auth_guild_ids", return_value=None):
            return client.get(path, headers={"Authorization": f"Bearer {token}"})

    async def test_space_data_has_the_door_plate_and_visits(self):
        self.visit("2", "Alice")
        body = self.get(f"/api/explore/space/{self.GUILD}").get_json()
        self.assertEqual(body["server"], {"name": "Yee Home", "icon_url": f"/api/explore/icon/guild/{self.GUILD}", "is_public": False})
        self.assertEqual([m["name"] for m in body["visits"]["members"]], ["Alice"])
        lobby = self.get("/api/explore/space/world").get_json()
        self.assertIsNone(lobby["server"])
        self.assertIsNone(lobby["visits"])

    async def test_visits_endpoint_follows_the_space_rules(self):
        self.visit("2", "Alice")
        self.assertEqual(self.get(f"/api/explore/space/{self.GUILD}/visits", guild_ids=set()).status_code, 403)  # 私人空間
        member = self.get(f"/api/explore/space/{self.GUILD}/visits").get_json()
        self.assertEqual([m["name"] for m in member["members"]], ["Alice"])

        Explore._update_explore_server_config(int(self.GUILD), is_public=True)
        visitor = self.get(f"/api/explore/space/{self.GUILD}/visits", user_id=9, guild_ids=set())
        self.assertEqual(visitor.status_code, 200)
        self.assertEqual((visitor.get_json()["can_see"], visitor.get_json()["members"]), (False, []))

    async def test_hide_endpoint(self):
        self.visit("1", "Me")
        client = Explore.app.test_client()
        token = Explore._issue_explore_auth_token(1, "tester", {self.GUILD})
        headers = {"Authorization": f"Bearer {token}"}
        self.assertEqual(client.post("/api/explore/visits/hidden", json={"hidden": "yes"}, headers=headers).status_code, 400)
        with patch.object(Explore, "write_user_value", side_effect=sqlite3.OperationalError("fixture")):
            failed = client.post("/api/explore/visits/hidden", json={"hidden": True}, headers=headers)
            self.assertEqual(failed.status_code, 503)
            self.assertEqual(len(self.rows()), 1)
        response = client.post("/api/explore/visits/hidden", json={"hidden": True}, headers=headers)
        self.assertEqual(response.get_json(), {"hidden": True})
        self.assertEqual(self.rows(), [])
        self.assertEqual(client.post("/api/explore/visits/hidden", json={"hidden": True}).status_code, 401)


class StatusTextTests(ExploreBackendTestCase):
    """狀態文字：頭上的一行小字。只在記憶體、只能用清單裡的項目，自訂文字過濾禁字。"""

    GUILD = "111"

    def setUp(self):
        super().setUp()
        Explore._xp_cooldowns.clear()
        self.addCleanup(Explore._xp_cooldowns.clear)
        self.sid = self.add_session("sid-1", "1", room=self.GUILD)
        Explore.space_players[self.GUILD] = {"1": {"user_id": "1", "name": "Alice", "seat": None, "status": None}}

    def test_normalize(self):
        normalize = Explore.normalize_player_status
        self.assertEqual(normalize({"preset": "focus"}), {"preset": "focus", "text": None})
        self.assertIsNone(normalize({"preset": "hacking"}))
        self.assertIsNone(normalize({"preset": None, "text": "   "}))
        self.assertIsNone(normalize("focus"))
        self.assertEqual(normalize({"text": "  寫\n報告  "}), {"preset": None, "text": "寫 報告"})
        self.assertEqual(len(normalize({"text": "長" * 40})["text"]), Explore.STATUS_TEXT_MAX)
        self.assertEqual(normalize({"preset": 3, "text": 5}), None)

    def test_custom_text_uses_the_chat_filter(self):
        Explore.set_server_config(int(self.GUILD), Explore.CHAT_BLOCKLIST_CONFIG_KEY, ["壞話"])
        self.assertEqual(Explore.normalize_player_status({"text": "說壞話了"}, self.GUILD)["text"], "說**了")
        self.assertEqual(Explore.normalize_player_status({"text": "說壞話了"}, "world")["text"], "說壞話了")

    async def test_status_is_stored_and_broadcast_to_the_room(self):
        await Explore.on_status_set(self.sid, {"preset": "music", "text": "lofi"})
        self.assertEqual(Explore.space_players[self.GUILD]["1"]["status"], {"preset": "music", "text": "lofi"})
        [call] = self.emitted("user_status")
        self.assertEqual(call.args[1], {"guild_id": self.GUILD, "user_id": "1", "status": {"preset": "music", "text": "lofi"}})
        self.assertEqual(call.kwargs, {"room": self.GUILD})  # 也送給自己：遊戲顯示過濾後的文字

    async def test_clearing_and_rate_limit(self):
        await Explore.on_status_set(self.sid, {"preset": "focus"})
        await Explore.on_status_set(self.sid, {"preset": "eat"})  # 一秒內第二次：丟掉
        self.assertEqual(Explore.space_players[self.GUILD]["1"]["status"]["preset"], "focus")
        Explore._xp_cooldowns["1"]["status_rate"] = 0.0
        await Explore.on_status_set(self.sid, {})
        self.assertIsNone(Explore.space_players[self.GUILD]["1"]["status"])
        self.assertEqual([call.args[1]["status"] for call in self.emitted("user_status")], [{"preset": "focus", "text": None}, None])

    async def test_status_ack_and_retry_identify_the_submission(self):
        await Explore.on_status_set(self.sid, {"preset": "focus", "request_id": "s1"})
        await Explore.on_status_set(self.sid, {"preset": "music", "request_id": "s2"})
        self.assertEqual(self.emitted("user_status")[0].args[1]["request_id"], "s1")
        retry, = self.emitted("status_retry")
        self.assertEqual(retry.kwargs, {"to": self.sid})
        self.assertEqual(retry.args[1]["request_id"], "s2")
        self.assertGreater(retry.args[1]["retry_ms"], 0)

    async def test_not_in_a_room_does_nothing(self):
        sid = self.add_session("sid-2", "2", room=None, token="tok-2")
        await Explore.on_status_set(sid, {"preset": "focus"})
        self.assertEqual(self.emitted("user_status"), [])

    async def test_joining_starts_without_a_status_and_hides_membership(self):
        Explore.space_players[self.GUILD]["1"]["status"] = {"preset": "focus", "text": None}
        server = {"enabled": True, "is_public": True, "require_join": False, "invite_link": None}

        async def join(sid, user_id, member):
            self.add_session(sid, user_id, room=None, token=f"tok-{user_id}")
            with patch.object(Explore, "get_explore_server", return_value=server), \
                    patch.object(Explore, "_refresh_socket_membership", return_value=({self.GUILD} if member else set(), True)), \
                    patch.object(Explore, "_get_chat_bridge_channel", return_value=None):
                await Explore.on_join(sid, {"guild_id": self.GUILD, "map_id": 2})

        await join("sid-3", "3", member=True)
        await join("sid-8", "8", member=False)
        players = Explore.space_players[self.GUILD]
        self.assertEqual((players["3"]["status"], players["3"]["member"], players["8"]["member"]), (None, True, False))
        for call in self.emitted("room_state"):
            self.assertTrue(all("member" not in p for p in call.args[1]["players"]))
        latest = self.emitted("room_state")[-1].args[1]["players"]
        self.assertEqual({p["user_id"]: p.get("status") for p in latest}, {"1": {"preset": "focus", "text": None}, "3": None, "8": None})


class FakeStatusChannel:
    """放狀態訊息的頻道：記錄傳送、編輯與刪除；deleted 裡的訊息編輯時回 404。"""

    def __init__(self, channel_id=900, forbidden=False):
        self.id = channel_id
        self.mention = f"<#{channel_id}>"
        self.log = []
        self.deleted = set()
        self.forbidden = forbidden
        self._next = 5000

    async def send(self, embed=None, view=None, **kwargs):
        self._next += 1
        self.log.append(("send", self._next, embed))
        return SimpleNamespace(id=self._next)

    def get_partial_message(self, message_id):
        channel = self

        class _Message:
            async def edit(self, embed=None, view=None):
                if int(message_id) in channel.deleted:
                    raise Explore.discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Message")
                if channel.forbidden:
                    raise Explore.discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Access")
                channel.log.append(("edit", int(message_id), embed))

            async def delete(self):
                channel.log.append(("delete", int(message_id), None))

        return _Message()

    def kinds(self):
        return [entry[0] for entry in self.log]


class StatusMessageTests(ExploreBackendTestCase):
    """bot 的狀態訊息：誰在裡面、在做什麼、成長與最近的到訪；隱私規則和門牌卡片相同。"""

    GUILD = "111"

    def setUp(self):
        super().setUp()
        Explore._update_explore_server_config(int(self.GUILD), enabled=True)
        patcher = patch.object(Explore, "_status_message_targets", None)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.channel = FakeStatusChannel()
        self.other_channel = FakeStatusChannel(channel_id=901)
        self.channels = {900: self.channel, 901: self.other_channel}
        self.everyone_sees_voice = True
        self.music = None
        voice = SimpleNamespace(permissions_for=lambda role: SimpleNamespace(view_channel=self.everyone_sees_voice))
        members = {1: SimpleNamespace(id=1, display_name="Alice（暱稱）"), 2: SimpleNamespace(id=2, display_name="Bob")}
        self.guild = SimpleNamespace(
            id=int(self.GUILD), name="Yee Home", preferred_locale=None,
            default_role=SimpleNamespace(id=int(self.GUILD)),
            voice_client=SimpleNamespace(channel=voice),
            get_member=lambda uid: members.get(int(uid)),
            get_channel=lambda cid: self.channels.get(int(cid)),
        )
        fake_bot = SimpleNamespace(
            get_guild=lambda gid: self.guild if str(gid) == self.GUILD else None,
            get_channel=lambda cid: self.channels.get(int(cid)),
        )
        for target, name, value in (
            (Explore, "bot", fake_bot),
            (Explore, "_get_music_state", lambda gid: dict(self.music) if self.music else None),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def put(self, user_id, name, member=True, seat=None, status=None):
        Explore.space_players.setdefault(self.GUILD, {})[str(user_id)] = {
            "user_id": str(user_id), "name": name, "member": member, "seat": seat, "status": status,
        }

    def snapshot(self):
        with Explore._presence_lock:
            players = [dict(p) for p in Explore.space_players.get(self.GUILD, {}).values()]
        stored = Explore._status_message_stored(self.GUILD, [p["user_id"] for p in players])
        return Explore._status_message_snapshot(self.guild, players, stored)

    def stored_entry(self):
        return Explore.get_server_config(int(self.GUILD), Explore.STATUS_MESSAGE_CONFIG_KEY, None)

    def test_only_members_are_named(self):
        self.put(1, "alice", seat=None, status={"preset": "focus", "text": None})
        self.put(2, "bob", seat={"x": 3, "y": 7})
        self.put(8, "stranger", member=False)
        self.put(9, "shy")
        Explore.set_visits_hidden(9, True)
        snap = self.snapshot()
        # 坐著的排前面；名字用伺服器暱稱；其他伺服器的訪客和選擇不被列出的人只算人數
        self.assertEqual(snap["players"], [
            {"name": "Bob", "seated": True, "status": None},
            {"name": "Alice（暱稱）", "seated": False, "status": {"preset": "focus", "text": None}},
        ])
        self.assertEqual(snap["unnamed"], 2)
        self.assertNotIn("stranger", json_dump(snap))
        self.assertNotIn("shy", json_dump(snap))

    def test_the_list_is_capped(self):
        for index in range(Explore.STATUS_MESSAGE_LIST_LIMIT + 4):
            self.put(100 + index, f"p{index:02d}")
        snap = self.snapshot()
        self.assertEqual((len(snap["players"]), snap["unnamed"]), (Explore.STATUS_MESSAGE_LIST_LIMIT, 4))

    def test_growth_in_whole_hours(self):
        Explore.add_space_growth({self.GUILD: 90})
        snap = self.snapshot()
        self.assertEqual((snap["hours"], snap["next_unlock_hours"]), (1, 1))  # 下一件 2 小時，還差 30 分鐘
        Explore.add_space_growth({self.GUILD: 200 * 60})
        self.assertIsNone(self.snapshot()["next_unlock_hours"])  # 全部解鎖

    def test_song_only_when_everyone_sees_the_voice_channel(self):
        self.music = {"title": "Yee Song", "author": "Dino", "is_paused": False}
        self.assertEqual(self.snapshot()["music"], {"title": "Yee Song", "author": "Dino"})
        self.everyone_sees_voice = False
        self.assertIsNone(self.snapshot()["music"])
        self.everyone_sees_voice = True
        self.music["is_paused"] = True
        self.assertIsNone(self.snapshot()["music"])

    def test_embed_lines(self):
        self.put(1, "alice", status={"preset": None, "text": "寫*報告*"})
        self.put(2, "bob", seat={"x": 3, "y": 7}, status={"preset": "music", "text": None})
        self.put(8, "stranger", member=False)
        self.music = {"title": "Yee Song", "author": "Dino", "is_paused": False}
        snap = self.snapshot()
        with Explore.i18n.use_locale("zh-TW"):
            embed = Explore._status_message_embed(snap)
        self.assertEqual(embed.title, "Yee Home 的探索空間")
        self.assertEqual(embed.description.split("\n"), [
            "現在有 3 位在裡面",
            "🪑 **Bob** · 🎧 聽音樂",
            "🚶 **Alice（暱稱）** · 💭 寫\\*報告\\*",
            "還有 1 位",
        ])
        self.assertEqual([field.name for field in embed.fields], ["🎵 正在播放", "🌱 大家一起待了", "👣 最近 7 天", "🐾 吉祥物"])
        with Explore.i18n.use_locale("en"):
            english = Explore._status_message_embed(snap)
        self.assertEqual(english.description.split("\n")[0], "3 people are here now")

    def test_the_mascot_is_shown_unless_hidden(self):
        def mascot_field(locale="zh-TW"):
            with Explore.i18n.use_locale(locale):
                embed = Explore._status_message_embed(self.snapshot())
            return next((field.value for field in embed.fields if "🐾" in field.name), None)

        self.assertEqual(mascot_field(), "🐕 **小柴** · Lv.1\n剛搬來，等大家來摸摸")
        self.assertEqual(mascot_field("en"), "🐕 **Mochi** · Lv.1\nJust moved in, waiting for a pet")
        Explore.add_space_growth({self.GUILD: 3 * 60})
        Explore.pet_space_mascot(self.GUILD, "1", "alice", True)
        Explore.update_space_mascot(self.GUILD, species="cat", name="小*黑*")
        self.assertEqual(mascot_field(), "🐈 **小\\*黑\\*** · Lv.3\n心情很好\n今天有 1 人摸過牠")
        self.assertEqual(mascot_field("en").split("\n")[-1], "Petted by 1 person today")
        self.assertNotIn("pets_total", json_dump(self.snapshot()["mascot"]))  # 每摸一下不用編輯
        Explore.update_space_mascot(self.GUILD, hidden=True)
        self.assertIsNone(self.snapshot()["mascot"])
        self.assertIsNone(mascot_field())

    def test_embed_when_empty_or_closed(self):
        with Explore.i18n.use_locale("zh-TW"):
            self.assertIn("現在沒有人在裡面", Explore._status_message_embed(self.snapshot()).description)
            Explore._update_explore_server_config(int(self.GUILD), enabled=False)
            self.put(1, "alice")
            closed = Explore._status_message_embed(self.snapshot())
        self.assertEqual(closed.description, "探索空間目前沒有開放。")

    async def test_post_saves_the_message_and_replaces_the_old_one(self):
        self.assertTrue(await Explore.post_status_message(self.guild, self.channel))
        first = self.stored_entry()
        self.assertEqual((first["channel_id"], first["message_id"]), ("900", "5001"))
        self.assertTrue(first["digest"])
        self.assertTrue(await Explore.post_status_message(self.guild, self.other_channel))
        self.assertEqual(self.channel.kinds(), ["send", "delete"])  # 換頻道時舊的那則刪掉
        self.assertEqual(self.stored_entry()["channel_id"], "901")

    async def test_edits_only_when_something_changes(self):
        await Explore.post_status_message(self.guild, self.channel)
        await Explore.refresh_status_message(self.GUILD)
        self.assertEqual(self.channel.kinds(), ["send"])
        self.put(1, "alice")
        await Explore.refresh_status_message(self.GUILD)
        await Explore.refresh_status_message(self.GUILD)
        self.assertEqual(self.channel.kinds(), ["send", "edit"])
        digest = self.stored_entry()["digest"]
        Explore.space_players[self.GUILD]["1"]["status"] = {"preset": "eat", "text": None}
        await Explore.refresh_status_message(self.GUILD)
        self.assertEqual(self.channel.kinds(), ["send", "edit", "edit"])
        self.assertNotEqual(self.stored_entry()["digest"], digest)

    async def test_restart_does_not_edit_an_unchanged_message(self):
        await Explore.post_status_message(self.guild, self.channel)
        Explore._status_message_targets = None  # bot 重啟：設定從資料庫重新讀
        await Explore.refresh_status_message(self.GUILD)
        self.assertEqual(self.channel.kinds(), ["send"])

    async def test_a_deleted_message_turns_it_off(self):
        await Explore.post_status_message(self.guild, self.channel)
        self.channel.deleted.add(5001)
        self.put(1, "alice")
        await Explore.refresh_status_message(self.GUILD)
        self.assertIsNone(self.stored_entry())
        self.assertNotIn(self.GUILD, Explore._load_status_message_targets())

    async def test_a_deleted_channel_turns_it_off(self):
        await Explore.post_status_message(self.guild, self.channel)
        del self.channels[900]
        self.put(1, "alice")
        await Explore.refresh_status_message(self.GUILD)
        self.assertIsNone(self.stored_entry())

    async def test_missing_permission_waits_for_the_next_change(self):
        await Explore.post_status_message(self.guild, self.channel)
        self.channel.forbidden = True
        self.put(1, "alice")
        with patch.object(Explore, "log") as log:
            await Explore.refresh_status_message(self.GUILD)
            await Explore.refresh_status_message(self.GUILD)
        self.assertEqual(log.call_count, 1)  # 第二輪內容沒變，不再重試
        self.assertIsNotNone(self.stored_entry())

    async def test_a_failed_send_keeps_the_setting(self):
        self.channel.send = AsyncMock(side_effect=Explore.discord.HTTPException(SimpleNamespace(status=500, reason="Server Error"), "boom"))
        with patch.object(Explore, "log"):
            self.assertFalse(await Explore.post_status_message(self.guild, self.channel))
        self.assertIsNone(self.stored_entry())

    async def test_failed_target_change_retracts_only_new_post_and_preserves_cached_setting(self):
        self.assertTrue(await Explore.post_status_message(self.guild, self.channel))
        original = self.stored_entry()
        with patch.object(Explore, "set_server_config", return_value=False), patch.object(Explore, "log"):
            self.assertFalse(await Explore.post_status_message(self.guild, self.other_channel))
            self.assertFalse(await Explore._delete_status_message(self.GUILD))
            self.assertEqual(Explore._load_status_message_targets()[self.GUILD], original)
        self.assertEqual(self.channel.kinds(), ["send"])
        self.assertEqual(self.other_channel.kinds(), ["send", "delete"])
        Explore._status_message_targets = None
        self.assertEqual(Explore._load_status_message_targets()[self.GUILD], original)

    def interaction(self, guild):
        return SimpleNamespace(
            guild=guild,
            response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )

    async def test_command_checks_the_space_and_permissions(self):
        cog = Explore.ExplorerCommands(Explore.bot)
        command = Explore.ExplorerCommands.status_channel.callback
        bot_member = SimpleNamespace(id=99)
        self.channel.permissions_for = lambda member: SimpleNamespace(view_channel=True, send_messages=True, embed_links=False)
        with patch.object(Explore, "_get_explore_bot_member", return_value=bot_member):
            interaction = self.interaction(self.guild)
            await command(cog, interaction, self.channel)
            self.assertTrue(interaction.response.send_message.await_args.kwargs.get("ephemeral"))
            self.assertEqual(self.channel.kinds(), [])

            self.channel.permissions_for = lambda member: SimpleNamespace(view_channel=True, send_messages=True, embed_links=True)
            Explore._update_explore_server_config(int(self.GUILD), enabled=False)
            interaction = self.interaction(self.guild)
            await command(cog, interaction, self.channel)
            self.assertTrue(interaction.response.send_message.await_args.kwargs.get("ephemeral"))

            Explore._update_explore_server_config(int(self.GUILD), enabled=True)
            interaction = self.interaction(self.guild)
            await command(cog, interaction, self.channel)
            self.assertEqual(self.channel.kinds(), ["send"])
            interaction.followup.send.assert_awaited_once()

            interaction = self.interaction(self.guild)
            await command(cog, interaction, None)  # 不給頻道：刪掉並關掉
            self.assertEqual(self.channel.kinds(), ["send", "delete"])
            self.assertIsNone(self.stored_entry())


class WeeklyRecapTests(ExploreBackendTestCase):
    """每週回顧：週日晚上 8 點（UTC+8）貼這一週的樣子；沒什麼的那週不貼；名單規則和門牌卡片一樣。"""

    GUILD = "111"
    TW = explore_metrics._DAY_TZ
    CATALOG = {
        "guestbook": {"id": "guestbook", "fw": 2, "fh": 1, "seat": False, "board": True, "unlock": 0},
        "statue": {"id": "statue", "fw": 1, "fh": 1, "seat": False, "board": False, "unlock": 2},
        "dragon": {"id": "dragon", "fw": 1, "fh": 1, "seat": False, "board": False, "unlock": 50},
    }

    def setUp(self):
        super().setUp()
        Explore._update_explore_server_config(int(self.GUILD), enabled=True)
        Explore._note_last_posted.clear()  # 留言的冷卻是整個程序共用的
        self.addCleanup(Explore._note_last_posted.clear)
        self.channel = FakeStatusChannel()
        self.channels = {900: self.channel}
        self.guild = SimpleNamespace(
            id=int(self.GUILD), name="Yee Home", preferred_locale=None,
            get_channel=lambda cid: self.channels.get(int(cid)),
        )
        fake_bot = SimpleNamespace(get_guild=lambda gid: self.guild if str(gid) == self.GUILD else None)
        for name, value in (
            ("bot", fake_bot),
            ("_furniture_catalog", dict(self.CATALOG)),
            ("_space_map_size", (23, 13)),
        ):
            patcher = patch.object(Explore, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        # 「現在」是最近一次星期日 8 點後一小時；資料用真的時間寫（比這個晚，一樣算在這 7 天裡）
        self.NOW = Explore.weekly_recap_boundary(time.time()) + 3600

    def entry(self, **changes):
        """開啟時記下的總數；since 預設在上週。"""
        base = {"channel_id": "900", **Explore._weekly_recap_baseline(self.GUILD, self.NOW - 3 * 86400)}
        base.update(changes)
        return base

    def stored_entry(self):
        return Explore.get_server_config(int(self.GUILD), Explore.WEEKLY_RECAP_CONFIG_KEY, None)

    def scheduled_entry(self):
        entry = self.entry()
        self.assertTrue(Explore.set_server_config(int(self.GUILD), Explore.WEEKLY_RECAP_CONFIG_KEY, entry))
        return entry

    def fill_the_week(self):
        """兩位成員和一位其他伺服器的訪客來過、選擇不被列出的人也來過；一起待了 3 小時，吉祥物被摸、長大；一件新家具（留言簿）、一則留言。"""
        Explore.record_space_visit(self.GUILD, 1, "Alice", True)
        Explore.record_space_visit(self.GUILD, 2, "Bob", True)
        Explore.record_space_visit(self.GUILD, 8, "Stranger", False)
        Explore.set_visits_hidden(9, True)
        Explore.record_space_visit(self.GUILD, 9, "Shy", True)
        Explore.add_space_growth({self.GUILD: 180})
        Explore.pet_space_mascot(self.GUILD, 1, "Alice", True)
        Explore.pet_space_mascot(self.GUILD, 8, "Stranger", False)
        Explore.place_space_object(self.GUILD, 1, "guestbook", 3, 4, is_admin=True)
        Explore.post_space_note(self.GUILD, 1, "Alice", "hi")

    def test_the_boundary_is_sunday_8pm_in_taiwan(self):
        sunday = datetime(2026, 12, 13, 20, 0, tzinfo=self.TW).timestamp()
        boundary = Explore.weekly_recap_boundary
        self.assertEqual(boundary(sunday), sunday)
        self.assertEqual(boundary(sunday - 1), sunday - 7 * 86400)
        self.assertEqual(boundary(sunday + 14 * 3600), sunday)  # 星期一早上
        self.assertEqual(boundary(sunday + 7 * 86400 - 60), sunday)  # 下週日 19:59
        self.assertEqual(boundary(sunday + 7 * 86400), sunday + 7 * 86400)

    def test_due_after_the_boundary_and_late_after_a_day(self):
        sunday = datetime(2026, 12, 13, 20, 0, tzinfo=self.TW).timestamp()
        due = Explore.weekly_recap_due
        self.assertIsNone(due({"since": sunday - 60}, sunday - 1))  # 還沒到
        self.assertEqual(due({"since": sunday - 60}, sunday + 60), "send")
        self.assertEqual(due({"since": sunday - 60}, sunday + 25 * 3600), "late")
        self.assertIsNone(due({"since": sunday + 60}, sunday + 120))  # 這週已經處理過（或剛開啟）
        self.assertEqual(due({"since": "garbage"}, sunday + 60), "send")

    def test_the_week_in_numbers(self):
        Explore.add_space_growth({self.GUILD: 100})  # 上週以前就有的：不算這週
        Explore.pet_space_mascot(self.GUILD, 7, "Earlier", True, now=self.NOW - 3 * 86400)
        entry = self.entry()
        self.fill_the_week()
        stored = Explore._weekly_recap_stored(self.GUILD, entry, self.NOW)
        self.assertEqual((stored["members"], stored["more"], stored["guests"]), (["Bob", "Alice"], 0, 1))
        self.assertNotIn("Shy", json_dump(stored))
        self.assertNotIn("Stranger", json_dump(stored))
        self.assertEqual((stored["minutes"], stored["minutes_total"], stored["unlocked"]), (180, 280, 1))  # 跨過 statue 的 2 小時
        self.assertEqual((stored["pets"], stored["grew"]), (2, True))
        self.assertEqual((stored["notes"], stored["objects"]), (1, 1))
        self.assertFalse(Explore.weekly_recap_is_empty(stored))

        with Explore.i18n.use_locale("en"):
            embed = Explore._weekly_recap_embed(self.guild, stored, self.NOW)
        text = json_dump(embed.to_dict())
        for expected in (
            "3 people came by", "Bob · Alice", "plus 1 visitor from another server",
            "3 h spent together this week", "4.7 h in total", "Unlocked 1 new piece of furniture",
            "Grew up this week!", "Petted 2 times", "1 new guestbook note", "1 new item placed",
        ):
            self.assertIn(expected, text)

    def test_a_hidden_mascot_is_left_out(self):
        Explore.update_space_mascot(self.GUILD, hidden=True)
        stored = Explore._weekly_recap_stored(self.GUILD, self.entry(), self.NOW)
        self.assertIsNone(stored["mascot"])
        with Explore.i18n.use_locale("en"):
            embed = Explore._weekly_recap_embed(self.guild, stored, self.NOW)
        self.assertNotIn("🐾 Mascot", [field.name for field in embed.fields])

    def test_a_preview_before_turning_it_on_shows_only_the_last_7_days(self):
        self.fill_the_week()
        stored = Explore._weekly_recap_stored(self.GUILD, {}, self.NOW)
        self.assertEqual((stored["minutes"], stored["pets"], stored["unlocked"], stored["grew"]), (None, None, 0, False))
        self.assertEqual(stored["minutes_total"], 180)
        with Explore.i18n.use_locale("en"):
            text = json_dump(Explore._weekly_recap_embed(self.guild, stored, self.NOW).to_dict())
        self.assertNotIn("this week", text.split("Growth", 1)[1].split("Mascot", 1)[0])
        self.assertIn("3 h in total", text)

    async def test_sends_once_then_counts_the_next_week_from_now(self):
        self.fill_the_week()
        self.assertEqual(await Explore.run_weekly_recap(self.GUILD, self.scheduled_entry(), self.NOW), "sent")
        self.assertEqual(self.channel.kinds(), ["send"])
        stored = self.stored_entry()
        self.assertEqual((stored["channel_id"], stored["since"], stored["minutes"]), ("900", self.NOW, 180))
        self.assertEqual(await Explore.run_weekly_recap(self.GUILD, stored, self.NOW + 600), "wait")
        self.assertEqual(self.channel.kinds(), ["send"])
        self.assertEqual(self.metric_rows()[("weekly_recap", "sent", "all")], 1)

    async def test_admin_disable_while_rendering_supersedes_the_scheduled_post(self):
        self.fill_the_week()
        entry = self.scheduled_entry()
        render = Explore._weekly_recap_render
        started, resume = asyncio.Event(), asyncio.Event()

        async def slow_render(*args):
            snapshot = await render(*args)
            started.set()
            await resume.wait()
            return snapshot

        with patch.object(Explore, "_weekly_recap_render", side_effect=slow_render):
            task = asyncio.create_task(Explore.run_weekly_recap(self.GUILD, entry, self.NOW))
            try:
                await asyncio.wait_for(started.wait(), 3)
                await asyncio.wait_for(Explore.ExplorerCommands.weekly_recap.callback(
                    Explore.ExplorerCommands(Explore.bot), self.interaction(), None,
                ), 3)
            finally:
                resume.set()
            self.assertEqual(await task, "wait")
        self.assertIsNone(self.stored_entry())
        self.assertFalse(self.channel.kinds())

    async def test_failed_schedule_write_does_not_post_or_advance_then_retry_only_once(self):
        self.fill_the_week()
        entry = self.scheduled_entry()
        with patch.object(Explore, "set_server_config", return_value=False), patch.object(Explore, "log"):
            for offset in (0, 300):
                self.assertEqual(await Explore.run_weekly_recap(self.GUILD, entry, self.NOW + offset), "failed")
            interaction = self.interaction()
            await Explore.ExplorerCommands.weekly_recap.callback(Explore.ExplorerCommands(Explore.bot), interaction)
            self.assertTrue(interaction.followup.send.await_args.kwargs.get("ephemeral"))
        self.assertEqual(self.stored_entry(), entry)
        self.assertFalse(self.channel.kinds())
        outcomes = await asyncio.gather(*(
            Explore.run_weekly_recap(self.GUILD, entry, self.NOW + 600) for _ in range(2)
        ))
        self.assertCountEqual(outcomes, ["sent", "wait"])
        self.assertEqual(self.channel.kinds(), ["send"])

    async def test_recap_uses_rendered_baseline_not_growth_during_delivery(self):
        entry = self.scheduled_entry()
        Explore.add_space_growth({self.GUILD: 8})
        send = self.channel.send

        async def grow(**kwargs):
            self.assertEqual(self.stored_entry()["since"], self.NOW)
            Explore.add_space_growth({self.GUILD: 2})
            return await send(**kwargs)

        self.channel.send = grow
        self.assertEqual(await Explore.run_weekly_recap(self.GUILD, entry, self.NOW), "sent")
        self.assertEqual(self.stored_entry()["minutes"], 8)
        self.assertEqual(Explore._weekly_recap_stored(self.GUILD, self.stored_entry(), self.NOW + 300)["minutes"], 2)

    async def test_a_quiet_week_is_not_posted(self):
        self.assertEqual(await Explore.run_weekly_recap(self.GUILD, self.scheduled_entry(), self.NOW), "empty")
        self.assertEqual(self.channel.kinds(), [])
        self.assertEqual(self.stored_entry()["since"], self.NOW)  # 下週從現在算

    async def test_too_late_skips_the_week(self):
        self.fill_the_week()
        late = self.NOW + 25 * 3600
        self.assertEqual(await Explore.run_weekly_recap(self.GUILD, self.scheduled_entry(), late), "late")
        self.assertEqual(self.channel.kinds(), [])
        self.assertEqual(self.stored_entry()["since"], late)

    async def test_a_closed_space_is_not_posted(self):
        self.fill_the_week()
        Explore._update_explore_server_config(int(self.GUILD), enabled=False)
        self.assertEqual(await Explore.run_weekly_recap(self.GUILD, self.scheduled_entry(), self.NOW), "disabled")
        self.assertEqual(self.channel.kinds(), [])

    async def test_a_deleted_channel_turns_it_off(self):
        self.fill_the_week()
        entry = self.entry()
        Explore.set_server_config(int(self.GUILD), Explore.WEEKLY_RECAP_CONFIG_KEY, entry)
        self.channels.clear()
        with patch.object(Explore, "log"):
            self.assertEqual(await Explore.run_weekly_recap(self.GUILD, entry, self.NOW), "gone")
        self.assertIsNone(self.stored_entry())

    async def test_no_permission_keeps_the_setting_for_next_week(self):
        self.fill_the_week()
        self.channel.send = AsyncMock(side_effect=Explore.discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Access"))
        with patch.object(Explore, "log"):
            self.assertEqual(await Explore.run_weekly_recap(self.GUILD, self.scheduled_entry(), self.NOW), "failed")
        self.assertEqual((self.stored_entry()["channel_id"], self.stored_entry()["since"]), ("900", self.NOW))

    async def test_a_server_the_bot_left_keeps_its_setting(self):
        entry = self.entry()
        Explore.set_server_config(int(self.GUILD), Explore.WEEKLY_RECAP_CONFIG_KEY, entry)
        with patch.object(Explore.bot, "get_guild", lambda gid: None):
            self.assertEqual(await Explore.run_weekly_recap(self.GUILD, entry, self.NOW), "missing")
        self.assertEqual(self.stored_entry(), entry)

    def test_only_valid_settings_are_loaded(self):
        Explore.set_server_config(int(self.GUILD), Explore.WEEKLY_RECAP_CONFIG_KEY, self.entry())
        Explore.set_server_config(222, Explore.WEEKLY_RECAP_CONFIG_KEY, {"channel_id": "abc"})
        Explore.set_server_config(333, Explore.WEEKLY_RECAP_CONFIG_KEY, None)
        self.assertEqual(list(Explore._load_weekly_recap_targets()), [self.GUILD])

    def interaction(self):
        return SimpleNamespace(
            guild=self.guild,
            response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )

    async def test_command_turns_it_on_previews_and_turns_it_off(self):
        cog = Explore.ExplorerCommands(Explore.bot)
        command = Explore.ExplorerCommands.weekly_recap.callback
        other = FakeStatusChannel(channel_id=901)
        self.channels[901] = other
        allowed = SimpleNamespace(view_channel=True, send_messages=True, embed_links=True)
        with patch.object(Explore, "_get_explore_bot_member", return_value=SimpleNamespace(id=99)):
            self.channel.permissions_for = lambda member: SimpleNamespace(view_channel=True, send_messages=True, embed_links=False)
            interaction = self.interaction()
            await command(cog, interaction, self.channel)
            self.assertTrue(interaction.response.send_message.await_args.kwargs.get("ephemeral"))
            self.assertIsNone(self.stored_entry())

            self.channel.permissions_for = lambda member: allowed
            Explore.add_space_growth({self.GUILD: 42})
            interaction = self.interaction()
            await command(cog, interaction, self.channel)
            reply = interaction.followup.send.await_args.args[0]
            self.assertIn("<#900>", reply)
            self.assertIn("<t:", reply)  # 下一次的時間用 Discord 的時間標記，每個人看到自己的時區
            first = self.stored_entry()
            self.assertEqual((first["channel_id"], first["minutes"]), ("900", 42))
            self.assertEqual(self.channel.kinds(), [])  # 開啟時不貼

            other.permissions_for = lambda member: allowed
            await command(cog, self.interaction(), other)  # 只換頻道：這一週照樣從開啟時算起
            self.assertEqual(self.stored_entry(), {**first, "channel_id": "901"})

            interaction = self.interaction()
            await command(cog, interaction, None, True)  # 預覽：只給自己看，不改設定
            self.assertTrue(interaction.followup.send.await_args.kwargs.get("ephemeral"))
            self.assertIsNotNone(interaction.followup.send.await_args.kwargs.get("embed"))
            self.assertEqual(self.stored_entry(), {**first, "channel_id": "901"})
            self.assertEqual(other.kinds(), [])

            await command(cog, self.interaction(), None)  # 不給頻道：關掉
            self.assertIsNone(self.stored_entry())

            Explore._update_explore_server_config(int(self.GUILD), enabled=False)
            interaction = self.interaction()
            await command(cog, interaction, self.channel)
            self.assertTrue(interaction.response.send_message.await_args.kwargs.get("ephemeral"))
            self.assertIsNone(self.stored_entry())


def json_dump(value) -> str:
    import json
    return json.dumps(value, ensure_ascii=False)


def json_load(text: str):
    import json
    return json.loads(text)


def re_findall(pattern: str, text: str) -> list[str]:
    import re
    return re.findall(pattern, text)


async def asgi_post(app, path, chunks, content_length=None):
    """One POST through an ASGI app; the body arrives in `chunks`. Returns (status, body, chunks the app read)."""
    sent = []
    pending = list(chunks)
    read = []

    async def receive():
        body = pending.pop(0) if pending else b""
        read.append(body)
        return {"type": "http.request", "body": body, "more_body": bool(pending)}

    async def send(message):
        sent.append(message)

    headers = [(b"content-type", b"application/json")]
    if content_length is not None:
        headers.append((b"content-length", str(content_length).encode()))
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
        "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "", "headers": headers,
        "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", 80),
    }
    await app(scope, receive, send)
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    return status, b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body"), read


class RequestBodyLimitTests(unittest.IsolatedAsyncioTestCase):
    """Explore 的請求內文有上限，超過就在收進來之前回 413（review P1：OAuth 請求大小限制）。"""

    def setUp(self):
        self.calls = []

        def echo_app(environ, start_response):
            body = environ["wsgi.input"].read()
            self.calls.append(len(body))
            start_response("200 OK", [("Content-Type", "text/plain")])
            return [str(len(body)).encode()]

        self.app = Explore.ThreadPoolWsgiToAsgi(echo_app, ("/api/explore/",), 1024)

    async def test_declared_oversized_body_is_refused_before_reading(self):
        status, body, read = await asgi_post(self.app, "/api/explore/auth/session", [b"x" * 5000], content_length=5000)
        self.assertEqual(status, 413)
        self.assertIn(b"too large", body)
        self.assertEqual(read, [])
        self.assertEqual(self.calls, [])

    async def test_streamed_oversized_body_stops_at_the_limit(self):
        status, _, read = await asgi_post(self.app, "/api/explore/auth/session", [b"x" * 600] * 5)
        self.assertEqual(status, 413)
        self.assertEqual(len(read), 2)  # 第二塊就超過 1024，不再往下收
        self.assertEqual(self.calls, [])

    async def test_small_bodies_and_other_site_routes_are_unchanged(self):
        status, body, _ = await asgi_post(self.app, "/api/explore/auth/session", [b"x" * 1024], content_length=1024)
        self.assertEqual((status, body), (200, b"1024"))
        # 網站其他模組不在這次的範圍內，維持原本的行為
        status, body, _ = await asgi_post(self.app, "/dashboard", [b"x" * 5000], content_length=5000)
        self.assertEqual((status, body), (200, b"5000"))

    async def test_the_site_limits_explore_bodies(self):
        self.assertEqual(Explore.flask_asgi.max_body_bytes, Explore.EXPLORE_MAX_BODY_BYTES)
        size = Explore.EXPLORE_MAX_BODY_BYTES + 1
        with patch.object(Explore, "_exchange_discord_code") as exchange:
            status, _, read = await asgi_post(Explore.asgi_app, "/api/explore/auth/session", [b"x" * size], content_length=size)
        self.assertEqual(status, 413)
        self.assertEqual(read, [])
        exchange.assert_not_called()


class LoginEntryLimitTests(ExploreBackendTestCase):
    """登入端點轉給 Discord 的量有上限（review P1：入口限流）。"""

    def setUp(self):
        super().setUp()
        self.client = Explore.app.test_client()
        self.now = 1000.0
        self.verify = MagicMock(return_value={"id": "42", "username": "tester"})
        self.discord_get = MagicMock(return_value=SimpleNamespace(status_code=401, json=lambda: {}))
        self.discord_post = MagicMock(return_value=SimpleNamespace(status_code=400, json=lambda: {}))
        for target, name, value in (
            (Explore, "_verify_discord_user_token", self.verify),
            (Explore, "_fetch_discord_user_guild_ids", MagicMock(return_value=set())),
            (Explore.requests, "get", self.discord_get),
            (Explore.requests, "post", self.discord_post),
            (Explore, "_login_bucket", Explore._TokenBucket(1.0, 2, clock=lambda: self.now)),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def login(self):
        return self.client.post("/api/explore/auth/session", json={"discord_token": "discord-abc"})

    async def test_logins_past_the_burst_are_refused_without_asking_discord(self):
        self.assertEqual([self.login().status_code for _ in range(2)], [200, 200])
        refused = self.login()
        self.assertEqual(refused.status_code, 429)
        self.assertEqual(refused.headers["Retry-After"], "1")
        self.assertEqual(self.verify.call_count, 2)

    async def test_the_limit_refills_over_time(self):
        for _ in range(2):
            self.login()
        self.assertEqual(self.login().status_code, 429)
        self.now += 1.0
        self.assertEqual(self.login().status_code, 200)

    async def test_every_route_that_forwards_credentials_is_limited(self):
        Explore._login_bucket.tokens = 0
        requests_to_try = (
            ("/api/explore/authenticate", {"json": {"code": "abc"}}),
            ("/api/explore/auth/discord-token", {"json": {"discord_token": "x"}}),
            ("/api/explore/auth/session", {"json": {"code": "abc"}}),
            ("/api/explore/auth/session", {"json": {"discord_token": "x"}}),
            ("/api/explore/skin", {"json": {}, "headers": {"Authorization": "Bearer x"}}),
        )
        for path, kwargs in requests_to_try:
            with self.subTest(path):
                self.assertEqual(self.client.post(path, **kwargs).status_code, 429)
        self.verify.assert_not_called()
        self.discord_get.assert_not_called()
        self.discord_post.assert_not_called()

    async def test_logins_cannot_take_more_than_their_share_of_threads(self):
        slots = threading.BoundedSemaphore(1)
        with patch.object(Explore, "_login_slots", slots):
            slots.acquire()  # 另一個登入正在等 Discord
            busy = self.login()
            slots.release()
            after = self.login()
        self.assertEqual(busy.status_code, 503)
        self.assertEqual(after.status_code, 200)
        self.assertEqual(self.verify.call_count, 1)
        self.assertLess(Explore.LOGIN_MAX_CONCURRENT, Explore.FLASK_WORKER_THREADS)

    async def test_default_limits_stay_below_discords_invalid_request_ban(self):
        # Discord：同一個 IP 10 分鐘內 10,000 個 401／403／429 會被暫時封鎖；一次登入最多兩個
        worst_case = (Explore.LOGIN_RATE_PER_SECOND * 600 + Explore.LOGIN_RATE_BURST) * 2
        self.assertLess(worst_case, 5000)


class MascotTests(ExploreBackendTestCase):
    """吉祥物：大家摸牠，每個人隔 20 小時算一次；名單規則和門牌一樣；管理員可以改名、換動物、藏起來。"""

    GUILD = "111"
    ADMIN = "1"
    HOUR = 3600

    def setUp(self):
        super().setUp()
        self.NOW = float(int(time.time()))  # 讀名單的地方用現在的時間，測試資料要貼近現在
        Explore._xp_cooldowns.clear()
        self.addCleanup(Explore._xp_cooldowns.clear)
        guild = SimpleNamespace(
            id=int(self.GUILD), name="Yee Home", icon=SimpleNamespace(key="abc"),
            voice_client=None, get_member=lambda uid: None,
        )
        fake_bot = SimpleNamespace(guilds=[guild], get_guild=lambda gid: guild if str(gid) == self.GUILD else None)
        for target, name, value in (
            (Explore, "bot", fake_bot),
            (Explore, "_is_explore_guild_admin", lambda guild_id, user_id: str(user_id) == self.ADMIN),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def pet(self, user_id, name="tester", member=True, hours_ago=0.0):
        return Explore.pet_space_mascot(self.GUILD, user_id, name, member, now=self.NOW - hours_ago * self.HOUR)

    def rows(self):
        with closing(sqlite3.connect(database.db.db_path)) as conn:
            return conn.execute(
                "SELECT user_id, name, is_member FROM explore_mascot_pets ORDER BY user_id"
            ).fetchall()

    def enter(self, user_id, name="tester", member=True):
        sid = self.add_session(sid=f"sid-{user_id}", user_id=user_id, room=self.GUILD, token=f"tok-{user_id}")
        Explore.space_players.setdefault(self.GUILD, {})[user_id] = {
            "user_id": user_id, "name": name, "member": member, "seat": None, "status": None,
        }
        return sid

    def test_level_follows_the_shared_growth_hours(self):
        level = Explore.mascot_level
        self.assertEqual([level(0), level(29), level(30), level(179), level(180)], [1, 1, 2, 2, 3])
        self.assertEqual([level(239 * 60), level(240 * 60)], [9, 10])
        self.assertEqual(level(10 ** 9), 10)
        self.assertEqual(level(None), 1)
        Explore.add_space_growth({self.GUILD: 6 * 60})
        self.assertEqual(Explore.get_space_mascot(self.GUILD)["level"], 4)

    def test_mood(self):
        mood = Explore.mascot_mood
        self.assertEqual(mood(None, self.NOW), "new")
        self.assertEqual(mood(self.NOW - 2 * self.HOUR, self.NOW), "happy")
        self.assertEqual(mood(self.NOW - 48 * self.HOUR, self.NOW), "ok")
        self.assertEqual(mood(self.NOW - 4 * 24 * self.HOUR, self.NOW), "lonely")

    def test_a_new_space_has_a_shiba_nobody_has_petted(self):
        self.assertEqual(
            Explore.get_space_mascot(self.GUILD, self.NOW),
            {"species": "shiba", "name": None, "hidden": False, "level": 1, "mood": "new", "pets_total": 0, "today": 0},
        )
        self.assertEqual(self.rows(), [])  # 讀取不會寫入

    def test_each_person_counts_once_every_20_hours(self):
        self.assertEqual(self.pet("2", hours_ago=30), {"counted": True})
        self.assertEqual(self.pet("2", hours_ago=29), {"counted": False})  # 一小時後再摸：開心但不算
        self.assertEqual(self.pet("2", hours_ago=9), {"counted": True})  # 離上次算的超過 20 小時
        self.assertEqual(self.pet("3"), {"counted": True})
        mascot = Explore.get_space_mascot(self.GUILD, self.NOW)
        self.assertEqual((mascot["pets_total"], mascot["today"], mascot["mood"]), (3, 2, "happy"))

    async def test_concurrent_first_pets_and_settings_preserve_the_count_and_name(self):
        first, second, duplicate, _ = await asyncio.gather(
            asyncio.to_thread(self.pet, "2"),
            asyncio.to_thread(self.pet, "3"),
            asyncio.to_thread(self.pet, "2"),
            asyncio.to_thread(Explore.update_space_mascot, self.GUILD, name="Rex"),
        )
        self.assertEqual(sum(int(row["counted"]) for row in (first, second, duplicate)), 2)
        mascot = Explore.get_space_mascot(self.GUILD, self.NOW)
        self.assertEqual((mascot["pets_total"], mascot["name"]), (2, "Rex"))

    async def test_mascot_ack_is_private_and_correlated(self):
        admin = self.enter(self.ADMIN)
        await Explore.on_mascot_settings(admin, {"name": "Rex", "request_id": "m1"})
        update, = self.emitted("mascot_state")
        self.assertNotIn("request_id", update.args[1])
        ack, = self.emitted("mascot_saved")
        self.assertEqual(ack.kwargs, {"to": admin})
        self.assertEqual(ack.args[1]["request_id"], "m1")
        self.assertEqual(ack.args[1]["mascot"]["name"], "Rex")
        await Explore.on_mascot_settings(admin, {"species": "dragon", "request_id": "m2"})
        self.assertEqual(self.emitted("mascot_error")[0].args[1]["request_id"], "m2")

    def test_uncounted_pets_do_not_reset_the_20_hours(self):
        self.pet("2", hours_ago=21)
        self.pet("2", hours_ago=10)  # 不算：還不到 20 小時
        self.assertEqual(self.pet("2"), {"counted": True})  # 從上一次「算進去」的時候開始算

    def test_only_members_who_allow_listing_are_named(self):
        Explore.set_visits_hidden("4", True)
        self.pet("2", "Alice")
        self.pet("4", "Shy")
        self.pet("8", "Stranger", member=False)
        self.assertEqual(self.rows(), [("2", "Alice", 1), ("4", None, 1), ("8", None, 0)])
        petters = Explore.get_mascot_petters(self.GUILD, "1", self.NOW)
        self.assertEqual([p["name"] for p in petters["petters"]], ["Alice"])
        self.assertEqual((petters["more"], petters["others"], petters["petted_by_me"]), (0, 2, False))

    def test_the_viewer_is_not_listed_but_knows_they_petted(self):
        self.pet("1", "Me")
        self.pet("2", "Alice", hours_ago=1)
        petters = Explore.get_mascot_petters(self.GUILD, "1", self.NOW)
        self.assertEqual([p["user_id"] for p in petters["petters"]], ["2"])
        self.assertTrue(petters["petted_by_me"])

    def test_the_list_is_today_only_capped_and_old_rows_are_deleted(self):
        for index in range(Explore.MASCOT_LIST_LIMIT + 2):
            self.pet(str(100 + index), f"p{index}", hours_ago=index / 10)
        self.pet("9", "Yesterday", hours_ago=25)
        petters = Explore.get_mascot_petters(self.GUILD, "1", self.NOW)
        self.assertEqual(len(petters["petters"]), Explore.MASCOT_LIST_LIMIT)
        self.assertEqual((petters["petters"][0]["name"], petters["more"]), ("p0", 2))
        self.assertNotIn("Yesterday", [p["name"] for p in petters["petters"]])

        self.pet("7", "Old", hours_ago=15 * 24)
        self.pet("3", "Now")  # 下一次寫入時刪掉兩週前的
        self.assertNotIn("7", [row[0] for row in self.rows()])

    def test_hiding_visits_forgets_the_name(self):
        self.pet("2", "Alice")
        Explore.set_visits_hidden("2", True)
        self.assertEqual(self.rows(), [("2", None, 1)])
        self.assertEqual(Explore.get_space_mascot(self.GUILD, self.NOW)["today"], 1)  # 次數還在

    def test_settings_change_only_what_is_given(self):
        Explore.update_space_mascot(self.GUILD, species="cat", name="煤炭")
        Explore.update_space_mascot(self.GUILD, hidden=True)
        mascot = Explore.get_space_mascot(self.GUILD)
        self.assertEqual((mascot["species"], mascot["name"], mascot["hidden"]), ("cat", "煤炭", True))
        Explore.update_space_mascot(self.GUILD, name=None, hidden=False)
        mascot = Explore.get_space_mascot(self.GUILD)
        self.assertEqual((mascot["species"], mascot["name"], mascot["hidden"]), ("cat", None, False))
        with self.assertRaises(Explore.SpaceObjectError) as raised:
            Explore.update_space_mascot(self.GUILD, species="dragon")
        self.assertEqual(raised.exception.code, "bad_species")

    def test_settings_keep_the_pet_count(self):
        self.pet("2")
        Explore.update_space_mascot(self.GUILD, species="pig")
        self.assertEqual(Explore.get_space_mascot(self.GUILD)["pets_total"], 1)

    def test_a_hidden_mascot_cannot_be_petted(self):
        Explore.update_space_mascot(self.GUILD, hidden=True)
        with self.assertRaises(Explore.SpaceObjectError) as raised:
            self.pet("2")
        self.assertEqual(raised.exception.code, "mascot_hidden")
        self.assertEqual(self.rows(), [])

    def test_names_are_trimmed_and_filtered(self):
        normalize = Explore.normalize_mascot_name
        Explore.set_server_config(int(self.GUILD), Explore.CHAT_BLOCKLIST_CONFIG_KEY, ["壞話"])
        self.assertEqual(normalize("  小\n 黑  ", self.GUILD), "小 黑")
        self.assertEqual(normalize("壞話狗", self.GUILD), "**狗")
        self.assertEqual(len(normalize("長" * 40, self.GUILD)), Explore.MASCOT_NAME_MAX)
        self.assertIsNone(normalize("   ", self.GUILD))
        self.assertIsNone(normalize(5, self.GUILD))

    def test_only_what_the_card_needs_is_stored(self):
        with closing(sqlite3.connect(database.db.db_path)) as conn:
            columns = [row[1] for row in conn.execute("PRAGMA table_info(explore_mascot_pets)")]
        self.assertEqual(columns, ["space_key", "user_id", "name", "is_member", "last_counted", "last_at"])

    async def test_petting_shows_hearts_to_the_whole_room(self):
        sid = self.enter("2", "Alice")
        await Explore.on_mascot_pet(sid, {})
        [call] = self.emitted("mascot_petted")
        self.assertEqual(call.kwargs, {"room": self.GUILD})
        body = call.args[1]
        self.assertEqual((body["guild_id"], body["user_id"], body["counted"]), (self.GUILD, "2", True))
        self.assertEqual((body["mascot"]["pets_total"], body["mascot"]["today"]), (1, 1))
        self.assertNotIn("petted_by_me", body["mascot"])  # 廣播的內容每個人都一樣
        self.assertEqual(self.rows(), [("2", "Alice", 1)])  # 名字用伺服器記的，不用送來的

    async def test_petting_is_rate_limited_and_needs_to_be_in_the_room(self):
        sid = self.enter("2")
        await Explore.on_mascot_pet(sid, {})
        await Explore.on_mascot_pet(sid, {})  # 1.5 秒內：丟掉
        self.assertEqual(len(self.emitted("mascot_petted")), 1)

        outsider = self.add_session("sid-5", "5", room=self.GUILD, token="tok-5")  # 還沒進到 space_players
        await Explore.on_mascot_pet(outsider, {})
        lobby = self.add_session("sid-6", "6", room="world", token="tok-6")
        await Explore.on_mascot_pet(lobby, {})
        self.assertEqual(len(self.emitted("mascot_petted")), 1)

    async def test_visitors_can_pet_without_leaving_a_name(self):
        sid = self.enter("8", "Stranger", member=False)
        await Explore.on_mascot_pet(sid, {})
        self.assertTrue(self.emitted("mascot_petted")[0].args[1]["counted"])
        self.assertEqual(self.rows(), [("8", None, 0)])

    async def test_petting_a_hidden_mascot_tells_only_that_player(self):
        Explore.update_space_mascot(self.GUILD, hidden=True)
        sid = self.enter("2")
        await Explore.on_mascot_pet(sid, {})
        self.assertEqual(self.emitted("mascot_petted"), [])
        [error] = self.emitted("mascot_error")
        self.assertEqual((error.args[1], error.kwargs), ({"guild_id": self.GUILD, "code": "mascot_hidden"}, {"to": sid}))

    async def test_only_admins_change_the_settings(self):
        member = self.enter("2")
        await Explore.on_mascot_settings(member, {"name": "Rex"})
        self.assertEqual([c.args[1]["code"] for c in self.emitted("mascot_error")], ["forbidden"])
        self.assertIsNone(Explore.get_space_mascot(self.GUILD)["name"])

        Explore.set_server_config(int(self.GUILD), Explore.CHAT_BLOCKLIST_CONFIG_KEY, ["壞話"])
        admin = self.enter(self.ADMIN)
        await Explore.on_mascot_settings(admin, {"name": " 壞話王 ", "species": "dog", "hidden": True})
        [state] = self.emitted("mascot_state")
        self.assertEqual(state.kwargs, {"room": self.GUILD})
        mascot = state.args[1]["mascot"]
        self.assertEqual((mascot["name"], mascot["species"], mascot["hidden"]), ("**王", "dog", True))

        await Explore.on_mascot_settings(admin, {"name": ""})  # 空字串：改回預設名字，其他不變
        mascot = self.emitted("mascot_state")[-1].args[1]["mascot"]
        self.assertEqual((mascot["name"], mascot["species"], mascot["hidden"]), (None, "dog", True))

        await Explore.on_mascot_settings(admin, {"species": "dragon"})
        self.assertEqual(self.emitted("mascot_error")[-1].args[1]["code"], "bad_species")
        await Explore.on_mascot_settings(admin, "nonsense")
        self.assertEqual(len(self.emitted("mascot_state")), 2)

    def get(self, path, user_id=1, guild_ids=None):
        client = Explore.app.test_client()
        token = Explore._issue_explore_auth_token(user_id, "tester", guild_ids if guild_ids is not None else {self.GUILD})
        with patch.object(Explore, "_refresh_explore_auth_guild_ids", return_value=None):
            return client.get(path, headers={"Authorization": f"Bearer {token}"})

    async def test_space_data_has_the_mascot(self):
        self.pet("1", "Me")
        admin = self.get(f"/api/explore/space/{self.GUILD}").get_json()["mascot"]
        self.assertEqual((admin["species"], admin["petted_by_me"], admin["can_manage"]), ("shiba", True, True))
        self.assertNotIn("petters", admin)  # 名單等打開卡片再讀
        member = self.get(f"/api/explore/space/{self.GUILD}", user_id=2).get_json()["mascot"]
        self.assertEqual((member["petted_by_me"], member["can_manage"]), (False, False))
        self.assertIsNone(self.get("/api/explore/space/world").get_json()["mascot"])

    async def test_mascot_endpoint_follows_the_space_rules(self):
        self.pet("2", "Alice")
        self.assertEqual(self.get(f"/api/explore/space/{self.GUILD}/mascot", guild_ids=set()).status_code, 403)  # 私人空間
        self.assertEqual(self.get("/api/explore/space/abc/mascot").status_code, 404)
        member = self.get(f"/api/explore/space/{self.GUILD}/mascot").get_json()
        self.assertEqual((member["can_see"], [p["name"] for p in member["petters"]]), (True, ["Alice"]))

        Explore._update_explore_server_config(int(self.GUILD), is_public=True)
        visitor = self.get(f"/api/explore/space/{self.GUILD}/mascot", user_id=9, guild_ids=set())
        self.assertEqual(visitor.status_code, 200)
        body = visitor.get_json()
        self.assertEqual((body["can_see"], body["petters"], body["others"], body["today"]), (False, [], 0, 1))


class SouvenirTests(ExploreBackendTestCase):
    """紀念品：個人持有、不能交易；去別的伺服器作客、摸三隻吉祥物、吉祥物長大時在場拿到；每人每個空間擺一件。"""

    GUILD = "111"
    ADMIN = "1"
    SIGNPOST = "souvenir_signpost"
    BEAR = "souvenir_hoodie_bear"
    PIE = "souvenir_cherry_pie"
    CATALOG = {
        "chair": {"id": "chair", "fw": 1, "fh": 1, "seat": False, "board": False, "unlock": 0},
        SIGNPOST: {"id": SIGNPOST, "fw": 1, "fh": 1, "seat": False, "board": False, "unlock": 0, "souvenir": True},
        BEAR: {"id": BEAR, "fw": 1, "fh": 1, "seat": False, "board": False, "unlock": 0, "souvenir": True},
        PIE: {"id": PIE, "fw": 1, "fh": 1, "seat": False, "board": False, "unlock": 0, "souvenir": True},
    }
    SERVER = {"enabled": True, "require_join": False, "is_public": True, "invite_link": None}
    HOUR = 3600

    def setUp(self):
        super().setUp()
        self.NOW = float(int(time.time()))
        Explore._xp_cooldowns.clear()
        self.addCleanup(Explore._xp_cooldowns.clear)
        guild = SimpleNamespace(
            id=int(self.GUILD), name="Yee Home", icon=None, voice_client=None, get_member=lambda uid: None,
        )
        fake_bot = SimpleNamespace(guilds=[guild], get_guild=lambda gid: guild if str(gid) == self.GUILD else None)
        for name, value in (
            ("bot", fake_bot),
            ("_furniture_catalog", dict(self.CATALOG)),
            ("_space_map_size", (23, 13)),
            ("_is_explore_guild_admin", lambda guild_id, user_id: str(user_id) == self.ADMIN),
        ):
            patcher = patch.object(Explore, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def got(self):
        """每一則 souvenir_got：(送給哪個連線, 哪一件)。"""
        return [(call.kwargs.get("to"), call.args[1]["item_id"]) for call in self.emitted("souvenir_got")]

    async def join(self, user_id, *, member, guild=None):
        guild = guild or self.GUILD
        sid = self.add_session(f"sid-{user_id}", user_id, room=None, token=f"tok-{user_id}")
        with patch.object(Explore, "get_explore_server", return_value=self.SERVER), \
                patch.object(Explore, "_refresh_socket_membership", return_value=({guild} if member else set(), True)), \
                patch.object(Explore, "_get_chat_bridge_channel", return_value=None):
            await Explore.on_join(sid, {"guild_id": guild, "map_id": 2})
        return sid

    def enter(self, user_id, *, member=True, guild=None):
        """已經在房間裡的玩家（摸吉祥物要用）。"""
        guild = guild or self.GUILD
        sid = self.add_session(f"sid-{user_id}-{guild}", user_id, room=guild, token=f"tok-{user_id}")
        Explore.socket_sessions[sid]["guild_ids"] = [guild] if member else []
        Explore.space_players.setdefault(guild, {})[user_id] = {
            "user_id": user_id, "name": "tester", "member": member, "seat": None, "status": None,
            "active_at": self.NOW,
        }
        return sid

    def test_each_person_gets_each_souvenir_once(self):
        self.assertTrue(Explore.grant_souvenir("2", self.SIGNPOST, now=self.NOW))
        self.assertFalse(Explore.grant_souvenir("2", self.SIGNPOST, now=self.NOW + 5))
        self.assertTrue(Explore.grant_souvenir("2", self.PIE, now=self.NOW + 1))
        self.assertFalse(Explore.grant_souvenir("2", "chair"))  # 一般家具不是紀念品
        self.assertFalse(Explore.grant_souvenir("2", "souvenir_unknown"))  # 目錄裡沒有
        self.assertEqual(Explore.get_user_souvenirs("2"), [self.SIGNPOST, self.PIE])
        self.assertEqual(Explore.get_user_souvenirs("3"), [])
        self.assertEqual(Explore.get_user_souvenirs("not-a-user"), [])

    def test_only_who_has_what_and_when_is_stored(self):
        Explore.grant_souvenir("2", self.SIGNPOST)
        with closing(sqlite3.connect(database.db.db_path)) as conn:
            columns = [row[1] for row in conn.execute("PRAGMA table_info(explore_inventory)")]
        self.assertEqual(columns, ["user_id", "item_id", "acquired_at"])  # 不記在哪個空間拿到

    def test_souvenirs_dropped_from_the_catalog_are_not_listed(self):
        Explore.grant_souvenir("2", self.SIGNPOST)
        trimmed = {key: value for key, value in self.CATALOG.items() if key != self.SIGNPOST}
        with patch.object(Explore, "_furniture_catalog", trimmed):
            self.assertEqual(Explore.get_user_souvenirs("2"), [])
            self.assertFalse(Explore.has_souvenir("2", self.SIGNPOST))

    async def test_a_new_souvenir_is_told_once_to_every_connection_of_that_person(self):
        self.add_session("sid-a", "2", room=self.GUILD, token="tok-a")
        self.add_session("sid-b", "2", room="world", token="tok-b")
        self.add_session("sid-c", "3", room=self.GUILD, token="tok-c")
        self.assertTrue(await Explore._award_souvenir("2", self.PIE))
        self.assertFalse(await Explore._award_souvenir("2", self.PIE))
        self.assertEqual(sorted(self.got()), [("sid-a", self.PIE), ("sid-b", self.PIE)])
        self.assertEqual(self.metric_rows()[("souvenir", self.PIE, "got")], 1)

    async def test_a_failed_grant_is_logged_not_raised(self):
        self.add_session("sid-a", "2", room=self.GUILD, token="tok-a")
        with patch.object(Explore, "grant_souvenir", side_effect=sqlite3.OperationalError("database is locked")):
            self.assertFalse(await Explore._award_souvenir("2", self.PIE))
        self.assertEqual(self.got(), [])

    async def test_visiting_another_server_as_a_guest_gives_the_signpost(self):
        await self.join("2", member=True)
        self.assertEqual(self.got(), [])  # 自己的伺服器不算
        await self.join("8", member=False)
        self.assertEqual(self.got(), [("sid-8", self.SIGNPOST)])
        await self.join("8", member=False)  # 再去一次：已經有了
        self.assertEqual(len(self.got()), 1)
        lobby = self.add_session("sid-9", "9", room=None, token="tok-9")
        await Explore.on_join(lobby, {"guild_id": "world", "map_id": 1})
        self.assertEqual(Explore.get_user_souvenirs("9"), [])  # 大廳不算

    async def test_petting_three_different_mascots_within_two_weeks_gives_the_bear(self):
        Explore.pet_space_mascot("222", "2", "tester", False, now=self.NOW - 15 * 24 * self.HOUR)  # 超過兩週
        Explore.pet_space_mascot("333", "2", "tester", False, now=self.NOW - 3 * self.HOUR)
        await Explore.on_mascot_pet(self.enter("2"), {})
        self.assertEqual(self.got(), [])  # 兩週內只有兩個空間

        Explore.pet_space_mascot("444", "2", "tester", False, now=self.NOW - 13 * 24 * self.HOUR)
        Explore._xp_cooldowns.clear()
        await Explore.on_mascot_pet("sid-2-111", {})  # 同一個空間再摸：開心但不算次數，還是算這個空間摸過
        self.assertEqual(self.got(), [("sid-2-111", self.BEAR)])
        self.assertEqual(Explore.count_petted_spaces("2", self.NOW), 3)

    async def test_being_there_when_the_mascot_grows_gives_the_pie(self):
        Explore.add_space_growth({self.GUILD: 29})  # 再一分鐘就到 Lv.2（0.5 小時）
        self.enter("2")
        self.enter("3")
        Explore.space_players[self.GUILD]["3"]["active_at"] = self.NOW - Explore.GROWTH_IDLE_SECONDS - 1  # 閒置的不算
        self.enter("4", guild="222")  # 別的空間沒有升級
        await Explore._growth_tick(self.NOW)
        self.assertEqual(self.got(), [("sid-2-111", self.PIE)])
        await Explore._growth_tick(self.NOW)  # 下一輪沒有升級
        self.assertEqual(len(self.got()), 1)

    async def test_a_hidden_mascot_growing_up_gives_nothing(self):
        Explore.update_space_mascot(self.GUILD, hidden=True)
        Explore.add_space_growth({self.GUILD: 29})
        self.enter("2")
        await Explore._growth_tick(self.NOW)
        self.assertEqual(self.got(), [])

    async def place(self, sid, item_id, x, y):
        await Explore.on_object_place(sid, {"item_id": item_id, "x": x, "y": y})

    def decor_errors(self):
        return [call.args[1]["code"] for call in self.emitted("decor_error")]

    async def test_placing_needs_the_souvenir_and_allows_one_per_person_per_space(self):
        Explore._update_explore_server_config(int(self.GUILD), member_decor=True)
        admin, member = self.enter(self.ADMIN), self.enter("2")
        await self.place(admin, self.SIGNPOST, 3, 4)
        self.assertEqual(self.decor_errors(), ["not_owned"])  # 管理員也要自己拿到

        Explore.grant_souvenir(self.ADMIN, self.SIGNPOST)
        Explore.grant_souvenir("2", self.SIGNPOST)
        await self.place(admin, self.SIGNPOST, 3, 4)
        await self.place(admin, self.SIGNPOST, 5, 4)
        await self.place(member, self.SIGNPOST, 7, 4)  # 別人的那一件可以並排
        self.assertEqual(self.decor_errors(), ["not_owned", "souvenir_placed"])
        placed = [(o["item_id"], o["placed_by"]) for o in Explore.get_space_objects(self.GUILD)]
        self.assertEqual(placed, [(self.SIGNPOST, self.ADMIN), (self.SIGNPOST, "2")])
        self.assertEqual(self.metric_rows()[("souvenir", self.SIGNPOST, "placed")], 2)

        # 收回後可以再擺；持有不受影響
        first = Explore.get_space_objects(self.GUILD)[0]
        await Explore.on_object_remove(admin, {"id": first["id"]})
        await self.place(admin, self.SIGNPOST, 3, 4)
        self.assertEqual(len(Explore.get_space_objects(self.GUILD)), 2)
        self.assertEqual(Explore.get_user_souvenirs(self.ADMIN), [self.SIGNPOST])

    async def test_souvenirs_count_toward_the_members_own_limit(self):
        Explore._update_explore_server_config(int(self.GUILD), member_decor=True)
        member = self.enter("2")
        Explore.grant_souvenir("2", self.PIE)
        for index in range(Explore.SPACE_MEMBER_OBJECT_LIMIT):
            await self.place(member, "chair", 1 + index, 4)
        await self.place(member, self.PIE, 1, 6)
        self.assertEqual(self.decor_errors(), ["member_limit"])

    async def test_space_data_lists_your_own_souvenirs_even_without_decorating_rights(self):
        Explore.grant_souvenir("2", self.BEAR)
        Explore.grant_souvenir("3", self.PIE)
        client = Explore.app.test_client()
        token = Explore._issue_explore_auth_token(2, "tester", {self.GUILD})
        with patch.object(Explore, "_refresh_explore_auth_guild_ids", return_value=None):
            decor = client.get(f"/api/explore/space/{self.GUILD}", headers={"Authorization": f"Bearer {token}"}).get_json()["decor"]
        self.assertFalse(decor["can_decorate"])
        self.assertEqual(decor["souvenirs"], [self.BEAR])

    def test_metrics_keep_only_known_actions_and_souvenir_ids(self):
        record = explore_metrics.record_souvenir
        record(self.metrics, self.PIE, "got")
        record(self.metrics, self.PIE, "stolen")
        record(self.metrics, "chair", "got")
        record(self.metrics, "souvenir_' OR 1", "got")
        self.assertEqual(
            {key: count for key, count in self.metric_rows().items() if key[0] == "souvenir"},
            {("souvenir", self.PIE, "got"): 1},
        )


class SeasonTests(ExploreBackendTestCase):
    """季節活動：日期是 UTC+8 的 0 點、結束那天不算；活動期間在空間裡和別人一起待著就拿到那一季的紀念品。"""

    GUILD = "111"
    SNOWMAN = "souvenir_snowman"
    TW = explore_metrics._DAY_TZ
    CATALOG = {
        "chair": {"id": "chair", "fw": 1, "fh": 1, "seat": False, "board": False, "unlock": 0},
        SNOWMAN: {"id": SNOWMAN, "fw": 1, "fh": 1, "seat": False, "board": False, "unlock": 0, "souvenir": True},
    }
    SEASONS = {"seasons": [
        {
            "id": "winter_test", "name": "冬季活動", "hint": "❄️ 到 {date}", "start": "2026-12-15", "end": "2027-01-05",
            "weather": "snow", "power": 4, "maps": [1, 2], "souvenir": SNOWMAN,
        },
        {"id": "overlap", "start": "2026-12-20", "end": "2026-12-25", "weather": "rain"},
    ]}

    def setUp(self):
        super().setUp()
        self.START = datetime(2026, 12, 15, tzinfo=self.TW).timestamp()
        self.END = datetime(2027, 1, 5, tzinfo=self.TW).timestamp()
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for name, value in (
            ("_seasons", self.load(self.SEASONS)),
            ("_furniture_catalog", dict(self.CATALOG)),
            ("_season_time", lambda: self.START + 3600),
        ):
            patcher = patch.object(Explore, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def load(self, content):
        path = Path(self.dir.name) / "seasons.json"
        path.write_text(content if isinstance(content, str) else json_dump(content), encoding="utf-8")
        return Explore._load_seasons(str(path))

    def enter(self, user_id, guild=None, idle=0.0, at=None):
        guild = guild or self.GUILD
        sid = self.add_session(f"sid-{user_id}", user_id, room=guild, token=f"tok-{user_id}")
        Explore.space_players.setdefault(guild, {})[user_id] = {
            "user_id": user_id, "seat": None, "active_at": (self.START + 3600 if at is None else at) - idle,
        }
        return sid

    def got(self):
        return sorted((call.kwargs.get("to"), call.args[1]["item_id"]) for call in self.emitted("souvenir_got"))

    def test_dates_are_taiwan_midnight_and_the_end_day_is_not_included(self):
        current = Explore.current_season
        self.assertIsNone(current(self.START - 1))
        self.assertEqual(current(self.START)["id"], "winter_test")
        self.assertEqual(current(self.END - 1)["id"], "winter_test")
        self.assertIsNone(current(self.END))
        # 重疊時用檔案裡排在前面的
        self.assertEqual(current(datetime(2026, 12, 22, tzinfo=self.TW).timestamp())["id"], "winter_test")
        self.assertEqual(current()["id"], "winter_test")  # 沒給時間：用伺服器的時鐘

    def test_bad_entries_are_dropped_not_held_forever(self):
        seasons = self.load({"seasons": [
            {"start": "2026-12-01", "end": "2026-12-02"},  # 沒有 id
            {"id": "typo", "start": "2026-13-01", "end": "2027-01-01"},
            {"id": "backwards", "start": "2027-01-05", "end": "2026-12-15"},
            "nonsense",
            {"id": "loose", "start": "2026-12-01", "end": "2026-12-02", "weather": "lava", "power": 99, "maps": ["1", True, 2], "greet": True},
            {"id": "text_greet", "start": "2026-12-01", "end": "2026-12-02", "greet": "3"},
            {"id": "zero_greet", "start": "2026-12-01", "end": "2026-12-02", "weather": "lanterns", "greet": 0},
        ]})
        self.assertEqual([season["id"] for season in seasons], ["loose", "text_greet", "zero_greet"])
        self.assertEqual((seasons[0]["weather"], seasons[0]["power"], seasons[0]["maps"], seasons[0]["souvenir"]), (None, 9, [2], None))
        # 拜年人數要是正整數，不然就沒有拜年；天燈是認得的天氣
        self.assertEqual([season["greet"] for season in seasons], [None, None, None])
        self.assertEqual(seasons[2]["weather"], "lanterns")
        with patch.object(Explore, "log"):
            self.assertEqual(self.load("{not json"), [])
            self.assertEqual(Explore._load_seasons(str(Path(self.dir.name) / "missing.json")), [])

    def test_the_game_asks_the_server_which_season_it_is(self):
        client = Explore.app.test_client()
        token = Explore._issue_explore_auth_token(2, "tester", {self.GUILD})
        headers = {"Authorization": f"Bearer {token}"}
        body = client.get("/api/explore/season", headers=headers).get_json()
        self.assertEqual(body["season"], {
            "id": "winter_test", "name": "冬季活動", "hint": "❄️ 到 {date}", "weather": "snow", "power": 4,
            "maps": [1, 2], "souvenir": self.SNOWMAN, "greet": None, "ends_at": int(self.END),
            "remaining_seconds": self.END - self.START - 3600,
        })
        with patch.object(Explore, "_season_time", lambda: self.END):
            self.assertEqual(client.get("/api/explore/season", headers=headers).get_json(), {"season": None})
        self.assertEqual(client.get("/api/explore/season").status_code, 401)

    async def test_spending_time_together_gives_the_season_souvenir(self):
        self.enter("2")
        self.enter("3")
        self.enter("4", idle=Explore.GROWTH_IDLE_SECONDS + 1)  # 閒置的不算
        self.enter("5", guild="222")  # 一個人待著不算
        await Explore._growth_tick(self.START + 3600)
        self.assertEqual(self.got(), [("sid-2", self.SNOWMAN), ("sid-3", self.SNOWMAN)])
        await Explore._growth_tick(self.START + 3600)  # 已經有了
        self.assertEqual(len(self.got()), 2)
        self.assertEqual(Explore.get_user_souvenirs("4"), [])

    async def test_nothing_outside_the_season(self):
        self.enter("2", at=self.END)
        self.enter("3", at=self.END)  # 兩個人都有在活動，只是活動已經結束
        await Explore._growth_tick(self.END)
        self.assertEqual(self.got(), [])

    async def test_a_season_without_a_souvenir_only_changes_the_weather(self):
        with patch.object(Explore, "_seasons", self.load({"seasons": [
            {"id": "rainy", "start": "2026-12-15", "end": "2027-01-05", "weather": "rain"},
        ]})):
            self.enter("2")
            self.enter("3")
            await Explore._growth_tick(self.START + 3600)
        self.assertEqual(self.got(), [])

    def test_the_game_file(self):
        if not Path(Explore.EXPLORE_SEASONS_PATH).is_file():
            self.skipTest("Explore 子模組沒有 checkout")
        seasons = Explore._load_seasons()
        self.assertGreaterEqual(len(seasons), 1)
        catalog = Explore._load_furniture_catalog()
        for season in seasons:
            self.assertIn(season["weather"], Explore.SEASON_WEATHERS)
            self.assertTrue(season["maps"])
            self.assertIn("{date}", season["hint"])
            if season["souvenir"]:
                self.assertTrue(catalog[season["souvenir"]]["souvenir"])
            if season["greet"]:
                self.assertTrue(season["souvenir"], "拜年的活動要有紀念品")
        # 活動不重疊（重疊時只會用排在前面的，後面那個等於白寫）
        spans = sorted((season["start"], season["end"]) for season in seasons)
        for (_, end), (start, _) in zip(spans, spans[1:]):
            self.assertLessEqual(end, start)


class SeasonGreetingTests(ExploreBackendTestCase):
    """拜年：有寫 greet 的活動，向站在旁邊的人拜年；和 greet 個不同的人拜過年（向你拜年的也算）就拿到紀念品。"""

    ROOM = "111"
    BANNER = "souvenir_new_year_banner"
    TW = explore_metrics._DAY_TZ
    CATALOG = {
        "chair": {"id": "chair", "fw": 1, "fh": 1, "seat": False, "board": False, "unlock": 0},
        BANNER: {"id": BANNER, "fw": 1, "fh": 1, "seat": False, "board": False, "unlock": 0, "souvenir": True},
    }
    SEASONS = {"seasons": [
        {
            "id": "lunar_test", "name": "農曆新年活動", "hint": "🧧 到 {date}", "start": "2027-02-04", "end": "2027-02-21",
            "weather": "lanterns", "power": 2, "maps": [1, 2], "souvenir": BANNER, "greet": 3,
        },
        {"id": "winter_test", "start": "2026-12-15", "end": "2027-01-05", "weather": "snow", "souvenir": BANNER},
    ]}

    def setUp(self):
        super().setUp()
        self.START = datetime(2027, 2, 4, tzinfo=self.TW).timestamp()
        self.END = datetime(2027, 2, 21, tzinfo=self.TW).timestamp()
        self.WINTER = datetime(2026, 12, 20, tzinfo=self.TW).timestamp()
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        path = Path(self.dir.name) / "seasons.json"
        path.write_text(json_dump(self.SEASONS), encoding="utf-8")
        for name, value in (
            ("_seasons", Explore._load_seasons(str(path))),
            ("_furniture_catalog", dict(self.CATALOG)),
            ("_season_time", lambda: self.START + 3600),
            ("_xp_cooldowns", {}),
            ("_greet_pruned_at", 0.0),
        ):
            patcher = patch.object(Explore, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def enter(self, user_id, x, y, room=None, map_id=2):
        room = room or self.ROOM
        sid = self.add_session(f"sid-{user_id}", user_id, room=room, token=f"tok-{user_id}")
        Explore.space_players.setdefault(room, {})[user_id] = {
            "user_id": user_id, "name": f"p{user_id}", "x": x, "y": y, "map_id": map_id, "seat": None, "active_at": 0.0,
        }
        return sid

    async def greet(self, user_id, target, wait=True):
        if wait:  # 不等兩次拜年之間的 2 秒
            Explore._xp_cooldowns.get(str(user_id), {}).pop("greet_rate", None)
        await Explore.on_season_greet(f"sid-{user_id}", {"user_id": target})

    def greets(self):
        return [(call.kwargs.get("room"), call.args[1]) for call in self.emitted("season_greet")]

    def greeted(self):
        return [(call.kwargs.get("to"), call.args[1]) for call in self.emitted("season_greeted")]

    def errors(self):
        return [(call.kwargs.get("to"), call.args[1]["code"]) for call in self.emitted("season_greet_error")]

    def got(self):
        return sorted((call.kwargs.get("to"), call.args[1]["item_id"]) for call in self.emitted("souvenir_got"))

    async def test_the_room_sees_the_greeting_and_only_the_two_people_hear_about_it(self):
        self.enter("2", 5, 5)
        self.enter("3", 5, 6)
        self.enter("4", 9, 9)  # 在旁邊看的人
        with patch.object(Explore.random, "randrange", return_value=2) as pick:
            await self.greet("2", "3")
        pick.assert_called_once_with(Explore.SEASON_GREET_PHRASES)
        self.assertEqual(self.greets(), [(self.ROOM, {"guild_id": self.ROOM, "map_id": 2, "from": "2", "to": "3", "phrase": 2})])
        progress = {"season_id": "lunar_test", "from": "2", "to": "3", "from_name": "p2", "to_name": "p3", "need": 3, "new": True}
        self.assertEqual(self.greeted(), [("sid-2", {**progress, "count": 1}), ("sid-3", {**progress, "count": 1})])
        self.assertEqual(self.got(), [])
        self.assertEqual(self.metric_rows().get(("season_greet", "lunar_test", "first")), 1)

    async def test_three_different_people_give_the_souvenir_and_being_greeted_counts(self):
        for user_id, x in (("2", 5), ("3", 6), ("4", 4), ("5", 7)):
            self.enter(user_id, x, 5)
        await self.greet("2", "3")
        await self.greet("4", "2")  # 別人向 2 拜年，2 也算一個
        await self.greet("3", "2")  # 同一對再拜一次（換人先拜）不算新的人
        self.assertEqual(self.got(), [])
        self.enter("5", 3, 5)
        await self.greet("2", "5")
        self.assertEqual(self.got(), [("sid-2", self.BANNER)])
        self.assertEqual(
            {uid: Explore.count_season_greetings("lunar_test", uid) for uid in ("2", "3", "4", "5")},
            {"2": 3, "3": 1, "4": 1, "5": 1},
        )
        self.assertEqual([data["new"] for _, data in self.greeted()[::2]], [True, True, False, True])
        await self.greet("3", "4")
        await self.greet("2", "4", wait=True)  # 已經有了：不會再給
        self.assertEqual(self.got(), [("sid-2", self.BANNER)])
        rows = self.metric_rows()
        self.assertEqual((rows.get(("season_greet", "lunar_test", "first")), rows.get(("season_greet", "lunar_test", "again"))), (4, 2))

    async def test_they_have_to_stand_close_on_the_same_map_in_the_same_room(self):
        self.enter("2", 5, 5)
        self.enter("3", 8, 5)  # 隔三格
        self.enter("4", 6, 6, map_id=1)  # 另一張地圖
        self.enter("5", 6, 6, room="222")  # 另一個房間
        await self.greet("2", "3")
        self.assertEqual(self.errors(), [("sid-2", "far")])
        for target in ("4", "5", "2", "abc", "", None):
            await self.greet("2", target)
        await Explore.on_season_greet("sid-nobody", {"user_id": "3"})
        self.assertEqual((self.greets(), len(self.errors())), ([], 1))
        Explore.space_players[self.ROOM]["3"].update(x=6, y=6)  # 斜對角：兩格，網路慢一點也算在旁邊
        await self.greet("2", "3")
        self.assertEqual([data["to"] for _, data in self.greets()], ["3"])

    async def test_too_fast_or_the_same_person_again_too_soon(self):
        self.enter("2", 5, 5)
        self.enter("3", 5, 6)
        self.enter("4", 5, 4)
        await self.greet("2", "3")
        await self.greet("2", "4", wait=False)  # 連按：直接不理
        self.assertEqual((len(self.greets()), self.errors()), (1, []))
        await self.greet("2", "3")  # 30 秒內再向同一個人拜年：告訴他剛拜過
        self.assertEqual(self.errors(), [("sid-2", "too_soon")])
        await self.greet("3", "2")  # 對方回拜不受影響
        Explore._xp_cooldowns["2"]["greet:3"] -= Explore.SEASON_GREET_PAIR_SECONDS
        await self.greet("2", "3")
        self.assertEqual([(data["from"], data["to"]) for _, data in self.greets()], [("2", "3"), ("3", "2"), ("2", "3")])
        self.assertEqual(Explore.count_season_greetings("lunar_test", "2"), 1)

    async def test_lobby_and_personal_rooms_work_too(self):
        self.enter("2", 5, 5, room="world", map_id=1)
        self.enter("3", 5, 6, room="world", map_id=1)
        self.enter("4", 1, 1, room="u4")
        self.enter("5", 1, 2, room="u4")
        await self.greet("2", "3")
        await self.greet("5", "4")  # 在 4 的房間向他拜年
        self.assertEqual([room for room, _ in self.greets()], ["world", "u4"])

    async def test_no_greetings_without_a_greeting_season(self):
        self.enter("2", 5, 5)
        self.enter("3", 5, 6)
        for now in (self.WINTER, self.END, self.START - 1):  # 冬季活動沒有拜年；結束了；還沒開始
            with patch.object(Explore, "_season_time", lambda now=now: now):
                await self.greet("2", "3")
        self.assertEqual((self.greets(), self.greeted(), self.errors()), ([], [], []))

    async def test_a_greeting_season_does_not_give_its_souvenir_for_time_together(self):
        self.enter("2", 5, 5)
        self.enter("3", 5, 6)
        for player in Explore.space_players[self.ROOM].values():
            player["active_at"] = self.START + 3600
        await Explore._growth_tick(self.START + 3600)
        self.assertEqual(self.got(), [])
        with patch.object(Explore, "_season_time", lambda: self.WINTER):  # 沒有拜年的活動照舊
            for player in Explore.space_players[self.ROOM].values():
                player["active_at"] = self.WINTER
            await Explore._growth_tick(self.WINTER)
        self.assertEqual(self.got(), [("sid-2", self.BANNER), ("sid-3", self.BANNER)])

    def test_greetings_are_deleted_a_week_after_the_season(self):
        Explore.record_season_greeting("lunar_test", 2, 3, self.START)
        Explore.record_season_greeting("gone", 2, 3, self.START)  # 檔案裡已經沒有的活動
        with self.assertRaises(ValueError):
            Explore.record_season_greeting("lunar_test", 2, 2, self.START)
        week = Explore.SEASON_GREET_KEEP_SECONDS
        self.assertEqual(Explore.prune_season_greetings(self.END + week - 60), 1)
        self.assertEqual(Explore.count_season_greetings("lunar_test", 2), 1)
        self.assertEqual(Explore.prune_season_greetings(self.END + week), 1)
        self.assertEqual(Explore.count_season_greetings("lunar_test", 2), 0)
        # 每分鐘的迴圈：一小時最多清一次
        with patch.object(Explore, "prune_season_greetings") as prune:
            Explore._maybe_prune_season_greetings(self.START)
            Explore._maybe_prune_season_greetings(self.START + 3599)
            Explore._maybe_prune_season_greetings(self.START + 3600)
        self.assertEqual(prune.call_count, 2)

    def test_the_game_gets_the_greeting_count(self):
        client = Explore.app.test_client()
        token = Explore._issue_explore_auth_token(2, "tester", {self.ROOM})
        body = client.get("/api/explore/season", headers={"Authorization": f"Bearer {token}"}).get_json()
        self.assertEqual((body["season"]["id"], body["season"]["greet"], body["season"]["weather"]), ("lunar_test", 3, "lanterns"))

    def test_the_game_has_as_many_phrases_as_the_server_picks_from(self):
        script = Path(Explore.EXPLORE_GAME_DIR) / "js" / "plugins" / "ExploreSeason.js"
        if not script.is_file():
            self.skipTest("Explore 子模組沒有 checkout")
        text = script.read_text(encoding="utf-8")
        line = next(line for line in text.splitlines() if "const GREETINGS = [" in line)
        self.assertEqual(line.count("N_("), Explore.SEASON_GREET_PHRASES)

    def test_metrics_only_take_season_ids(self):
        explore_metrics.record_season_greet(self.metrics, "lunar_test", True)
        explore_metrics.record_season_greet(self.metrics, "Not An Id!", True)
        explore_metrics.record_season_greet(self.metrics, "lunar_test", False)
        rows = {key: count for key, count in self.metric_rows().items() if key[0] == "season_greet"}
        self.assertEqual(rows, {("season_greet", "lunar_test", "first"): 1, ("season_greet", "lunar_test", "again"): 1})


class ChapterOneTests(ExploreBackendTestCase):
    """第一章：打完迷因大魔王拿到金屬管（之前就打完的人登入時補發）；村莊任務的進度變數會存到伺服器。"""

    PIPE = "souvenir_metal_pipe"
    SMALL_QUESTS = ("vill_rat", "vill_delivery", "vill_cabbage")
    CATALOG = {
        "chair": {"id": "chair", "fw": 1, "fh": 1, "seat": False, "board": False, "unlock": 0},
        PIPE: {"id": PIPE, "fw": 1, "fh": 1, "seat": False, "board": False, "unlock": 0, "souvenir": True},
    }

    def setUp(self):
        super().setUp()
        self.client = Explore.app.test_client()
        token = Explore._issue_explore_auth_token(42, "tester", set())
        self.headers = {"Authorization": f"Bearer {token}"}
        self.scheduled = []
        self.real_fire = Explore._fire_on_bot_loop
        for name, value in (
            ("_furniture_catalog", dict(self.CATALOG)),
            # Flask 執行緒把通知丟到 bot 的事件迴圈；測試先收起來，再在這裡跑
            ("_fire_on_bot_loop", lambda coro: self.scheduled.append(coro) or True),
        ):
            patcher = patch.object(Explore, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def got(self):
        return [(call.kwargs.get("to"), call.args[1]["item_id"]) for call in self.emitted("souvenir_got")]

    async def run_scheduled(self):
        while self.scheduled:
            await self.scheduled.pop(0)

    def finish_small_quests(self, user_id=42):
        for quest_id in self.SMALL_QUESTS:
            self.assertTrue(Explore.complete_user_quest(user_id, quest_id)[0])

    async def test_beating_the_boss_gives_the_metal_pipe_once(self):
        self.add_session("sid-a", "42")
        self.add_session("sid-b", "42", token="tok-b")
        self.add_session("sid-other", "7", token="tok-7")
        self.finish_small_quests()

        response = self.client.post("/api/explore/quests/complete", json={"quest_id": "vill_boss"}, headers=self.headers)
        await self.run_scheduled()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["souvenirs"], [self.PIPE])
        self.assertTrue(Explore.has_souvenir(42, self.PIPE))
        self.assertEqual(self.got(), [("sid-a", self.PIPE), ("sid-b", self.PIPE)])  # 只通知本人的每個連線
        self.assertEqual(self.metric_rows().get(("souvenir", self.PIPE, "got")), 1)

        again = self.client.post("/api/explore/quests/complete", json={"quest_id": "vill_boss"}, headers=self.headers)
        await self.run_scheduled()
        self.assertEqual(again.status_code, 400)
        self.assertEqual(len(self.got()), 2)
        self.assertEqual(self.metric_rows().get(("souvenir", self.PIPE, "got")), 1)

    async def test_other_quests_give_no_souvenir(self):
        self.add_session("sid-a", "42")
        response = self.client.post("/api/explore/quests/complete", json={"quest_id": "vill_rat"}, headers=self.headers)
        await self.run_scheduled()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["souvenirs"], [])
        self.assertEqual(Explore.get_user_souvenirs(42), [])
        self.assertEqual(self.got(), [])

    async def test_failed_boss_claim_gives_no_souvenir(self):
        # 前置任務沒做完：任務不算完成，也不給紀念品
        response = self.client.post("/api/explore/quests/complete", json={"quest_id": "vill_boss"}, headers=self.headers)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Explore.get_user_souvenirs(42), [])

    async def test_no_open_game_still_gets_the_souvenir(self):
        self.finish_small_quests()
        response = self.client.post("/api/explore/quests/complete", json={"quest_id": "vill_boss"}, headers=self.headers)

        self.assertEqual(response.get_json()["souvenirs"], [self.PIPE])
        self.assertTrue(Explore.has_souvenir(42, self.PIPE))
        self.assertEqual(self.scheduled, [])  # 沒有連線就不排通知

    async def test_earlier_finishers_get_it_when_they_check_quests(self):
        Explore.set_user_data(0, 42, Explore.EXPLORE_QUESTS_KEY, sorted((*self.SMALL_QUESTS, "vill_boss")))
        Explore.set_user_data(0, 7, Explore.EXPLORE_QUESTS_KEY, ["vill_rat"])
        other = {"Authorization": f"Bearer {Explore._issue_explore_auth_token(7, 'other', set())}"}

        for _ in range(2):
            self.assertEqual(self.client.get("/api/explore/quests", headers=self.headers).status_code, 200)
            self.assertEqual(self.client.get("/api/explore/quests", headers=other).status_code, 200)

        self.assertEqual(Explore.get_user_souvenirs(42), [self.PIPE])
        self.assertEqual(Explore.get_user_souvenirs(7), [])
        self.assertEqual(self.metric_rows().get(("souvenir", self.PIPE, "got")), 1)

    async def test_earlier_finishers_get_it_on_login(self):
        Explore.set_user_data(0, 42, Explore.EXPLORE_QUESTS_KEY, sorted((*self.SMALL_QUESTS, "vill_boss")))
        with patch.object(Explore, "_verify_discord_user_token", return_value={"id": "42", "username": "tester"}), \
                patch.object(Explore, "_fetch_discord_user_guild_ids", return_value=set()):
            response = self.client.post("/api/explore/auth/session", json={"discord_token": "discord-abc"})

        self.assertEqual(response.status_code, 200)
        self.assertTrue(Explore.has_souvenir(42, self.PIPE))

    async def test_a_broken_grant_does_not_fail_the_quest(self):
        self.finish_small_quests()
        with patch.object(Explore, "grant_souvenir", side_effect=sqlite3.OperationalError("locked")):
            response = self.client.post("/api/explore/quests/complete", json={"quest_id": "vill_boss"}, headers=self.headers)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["souvenirs"], [])
        self.assertIn("vill_boss", Explore.get_user_completed_quests(42))
        # 下次查任務時補發
        self.client.get("/api/explore/quests", headers=self.headers)
        self.assertTrue(Explore.has_souvenir(42, self.PIPE))

    def test_a_notice_that_cannot_be_scheduled_is_closed(self):
        coro = Explore._notify_souvenirs(42, [self.PIPE])
        with patch.object(Explore, "bot", SimpleNamespace(loop=None)):
            self.assertFalse(self.real_fire(coro))
        self.assertIsNone(coro.cr_frame)  # 關掉了，不會留下「從沒 await」的警告

    def test_quest_progress_variables_are_saved(self):
        Explore.set_explore_save_data(42, {
            "switches": {"4": True},
            "variables": {"11": 30, "12": 50, "13": 2, "14": 1, "15": 1, "16": 5, "17": 2},
        })
        has_save, saved = Explore.get_explore_save_data(42)
        self.assertTrue(has_save)
        # 11、12 是這一次的獎勵、17 是算線索的暫存，不存
        self.assertEqual(saved["variables"], {"13": 2, "14": 1, "15": 1, "16": 5})

    def test_village_events_only_save_the_listed_variables(self):
        """劇情地圖用到的任務變數（換頁條件、設定變數、腳本）都要在伺服器白名單裡，不然重新整理就忘了進度。"""
        data_dir = Path(Explore.EXPLORE_FURNITURE_PATH).parent
        if not (data_dir / "Map011.json").is_file():
            self.skipTest("game submodule not checked out")
        # 村莊、旅館（第一章），大草原、工作室、後室（第二章）
        story_events = [
            event
            for map_id in (10, 11, 12, 15, 16)
            for event in json_load((data_dir / f"Map{map_id:03d}.json").read_text(encoding="utf-8"))["events"]
            if event
        ]
        used, completes = set(), set()
        for event in story_events:
            for page in event["pages"]:
                if page["conditions"]["variableValid"]:
                    used.add(page["conditions"]["variableId"])
                for command in page["list"]:
                    params = command["parameters"]
                    if command["code"] == 122:
                        used.update(range(params[0], params[1] + 1))
                    elif command["code"] == 111 and params[0] == 1:
                        used.add(params[1])
                    elif command["code"] in (111, 355) and params and isinstance(params[-1], str):
                        used.update(int(n) for n in re_findall(r"\$gameVariables\.(?:value|setValue)\((\d+)", params[-1]))
                    elif command["code"] == 357 and params[1] == "CompleteQuest":
                        completes.add(params[3]["questId"])
        # 台詞卡、功德這些由 ExploreRemix.js 直接寫的變數也要存
        remix_js = (data_dir.parent / "js" / "plugins" / "ExploreRemix.js").read_text(encoding="utf-8")
        used.update(int(n) for n in re_findall(r"const V_\w+ = (\d+);", remix_js))
        scratch = {11, 12, 17, 26}  # 獎勵顯示、線索數量、第二章算數量用的暫存
        self.assertEqual(used - scratch, set(Explore.EXPLORE_SAVE_ALLOWED_VARIABLE_IDS))
        self.assertEqual(completes, set(Explore.QUEST_CATALOG))


class ChapterTwoTests(ExploreBackendTestCase):
    """第二章「原曲不使用」：打完第一章才能拿素材，五個素材湊齊才能首映；首映拿到職人的筆電。大草原的墓碑可以按 F。"""

    LAPTOP = "souvenir_remix_laptop"
    SAMPLES = ("ch2_band", "ch2_temple", "ch2_number", "ch2_laugh", "ch2_cats")
    CATALOG = {
        LAPTOP: {"id": LAPTOP, "fw": 1, "fh": 1, "seat": False, "board": False, "unlock": 0, "souvenir": True},
    }

    def setUp(self):
        super().setUp()
        self.client = Explore.app.test_client()
        self.headers = self.auth(42)
        self.scheduled = []
        for name, value in (
            ("_furniture_catalog", dict(self.CATALOG)),
            ("_fire_on_bot_loop", lambda coro: self.scheduled.append(coro) or True),
        ):
            patcher = patch.object(Explore, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def auth(user_id):
        return {"Authorization": f"Bearer {Explore._issue_explore_auth_token(user_id, f'user{user_id}', set())}"}

    def complete(self, quest_id, user_id=42):
        return Explore.complete_user_quest(user_id, quest_id)

    def finish_chapter_one(self, user_id=42):
        Explore.set_user_data(0, user_id, Explore.EXPLORE_QUESTS_KEY,
                              ["vill_boss", "vill_cabbage", "vill_delivery", "vill_rat"])

    def test_samples_need_chapter_one(self):
        for quest_id in self.SAMPLES:
            self.assertFalse(self.complete(quest_id)[0], quest_id)
        self.finish_chapter_one()
        for quest_id in self.SAMPLES:
            ok, result = self.complete(quest_id)
            self.assertTrue(ok, quest_id)
            self.assertEqual((result["coins"] if Explore._economy_available else 40, result["xp_gained"]), (40, 60))

    def test_the_premiere_needs_every_sample(self):
        self.finish_chapter_one()
        for quest_id in self.SAMPLES[:-1]:
            self.assertTrue(self.complete(quest_id)[0])
        payload = self.client.get("/api/explore/quests", headers=self.headers).get_json()
        self.assertFalse(payload["ch2_finale_ready"])
        self.assertFalse(self.complete("ch2_finale")[0])

        self.assertTrue(self.complete(self.SAMPLES[-1])[0])
        payload = self.client.get("/api/explore/quests", headers=self.headers).get_json()
        self.assertTrue(payload["ch2_finale_ready"])
        self.assertTrue(payload["vill_boss_ready"])

    async def test_the_premiere_gives_the_laptop_once(self):
        self.add_session("sid-a", "42")
        self.finish_chapter_one()
        for quest_id in self.SAMPLES:
            self.complete(quest_id)

        response = self.client.post("/api/explore/quests/complete", json={"quest_id": "ch2_finale"}, headers=self.headers)
        while self.scheduled:
            await self.scheduled.pop(0)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["souvenirs"], [self.LAPTOP])
        self.assertEqual([call.args[1]["item_id"] for call in self.emitted("souvenir_got")], [self.LAPTOP])
        self.assertEqual(self.metric_rows().get(("souvenir", self.LAPTOP, "got")), 1)

        again = self.client.post("/api/explore/quests/complete", json={"quest_id": "ch2_finale"}, headers=self.headers)
        self.assertEqual(again.status_code, 400)
        self.assertEqual(Explore.get_user_souvenirs(42), [self.LAPTOP])

    def test_samples_alone_give_no_souvenir(self):
        self.finish_chapter_one()
        for quest_id in self.SAMPLES:
            self.complete(quest_id)
        self.client.get("/api/explore/quests", headers=self.headers)
        self.assertEqual(Explore.get_user_souvenirs(42), [])

    def test_story_progress_variables_are_saved(self):
        variables = {str(v): v for v in range(11, 29)}
        # 台詞卡已擴充到 31 張（位元 0..30），確認高位元也能正常存取
        variables["20"] = (1 << 31) - 1
        Explore.set_explore_save_data(42, {"variables": variables})
        _, saved = Explore.get_explore_save_data(42)
        # 26 是暫存、28 沒有用到；其他第二章的進度都會存
        self.assertEqual(sorted(int(v) for v in saved["variables"]),
                         [13, 14, 15, 16, 18, 19, 20, 21, 22, 23, 24, 25, 27])
        self.assertEqual(saved["variables"]["20"], (1 << 31) - 1)

    def test_respects_count_each_person_once(self):
        self.assertEqual(self.client.get("/api/explore/respects", headers=self.headers).get_json(), {"count": 0})

        first = self.client.post("/api/explore/respects", headers=self.headers).get_json()
        again = self.client.post("/api/explore/respects", headers=self.headers).get_json()
        other = self.client.post("/api/explore/respects", headers=self.auth(7)).get_json()

        self.assertEqual(first, {"first": True, "count": 1})
        self.assertEqual(again, {"first": False, "count": 1})
        self.assertEqual(other, {"first": True, "count": 2})
        self.assertEqual(self.client.get("/api/explore/respects", headers=self.headers).get_json(), {"count": 2})
        rows = self.metric_rows()
        self.assertEqual((rows.get(("respects", "first", "all")), rows.get(("respects", "again", "all"))), (2, 1))

    def test_respects_need_login(self):
        self.assertEqual(self.client.post("/api/explore/respects").status_code, 401)
        self.assertEqual(self.client.get("/api/explore/respects").status_code, 401)
        self.assertEqual(Explore.count_respects(), 0)


class DirectoryTests(ExploreBackendTestCase):
    """大廳的公開空間目錄與隨機拜訪：只列任何人都進得去的空間，只露出大家都看得到的東西。"""

    OPEN, PRIVATE, JOIN, OFF, GONE, MINE = "201", "202", "203", "204", "205", "206"

    def setUp(self):
        super().setUp()
        guilds = {
            gid: SimpleNamespace(id=int(gid), name=name, icon=SimpleNamespace(key="k") if gid == self.OPEN else None,
                                 member_count=5, get_member=lambda uid: None, voice_client=None,
                                 voice_channels=[], stage_channels=[])
            for gid, name in (
                (self.OPEN, "Open Cafe"), (self.PRIVATE, "Secret Club"), (self.JOIN, "Join First"),
                (self.OFF, "Closed"), (self.MINE, "My Home"),
            )
        }
        fake_bot = SimpleNamespace(guilds=list(guilds.values()), get_guild=lambda gid: guilds.get(str(gid)))
        patcher = patch.object(Explore, "bot", fake_bot)
        patcher.start()
        self.addCleanup(patcher.stop)
        for gid, changes in (
            (self.OPEN, {"is_public": True}),
            (self.PRIVATE, {"is_public": False}),
            (self.JOIN, {"is_public": True, "require_join": True}),
            (self.OFF, {"is_public": True, "enabled": False}),
            (self.GONE, {"is_public": True}),  # bot 已經不在這個伺服器
            (self.MINE, {"is_public": True}),
        ):
            Explore._update_explore_server_config(int(gid), **changes)
        self.viewer_guilds = {self.MINE}

    def listed(self):
        return Explore.get_space_directory(self.viewer_guilds)

    def test_only_spaces_anyone_can_enter(self):
        entries = self.listed()
        self.assertEqual(sorted(e["id"] for e in entries), [self.OPEN, self.MINE])
        cafe = next(e for e in entries if e["id"] == self.OPEN)
        self.assertEqual(cafe, {
            "id": self.OPEN, "name": "Open Cafe", "icon_url": f"/api/explore/icon/guild/{self.OPEN}",
            "is_member": False, "inside": 0, "hours": 0, "recent": 0,
            "mascot": {"species": "shiba", "name": None, "level": 1},
        })
        self.assertTrue(next(e for e in entries if e["id"] == self.MINE)["is_member"])

    def test_busy_spaces_come_first(self):
        Explore.add_space_growth({self.MINE: 10 * 60})
        self.assertEqual([e["id"] for e in self.listed()], [self.MINE, self.OPEN])  # 待得久的在前
        Explore.record_space_visit(self.OPEN, "7", "Ann", False)
        self.assertEqual([e["id"] for e in self.listed()], [self.OPEN, self.MINE])  # 最近有人來的更前面
        Explore.space_presence[self.MINE] = {"1", "2"}
        entries = self.listed()
        self.assertEqual([(e["id"], e["inside"]) for e in entries], [(self.MINE, 2), (self.OPEN, 0)])  # 現在有人的最前面
        self.assertEqual(entries[1]["recent"], 1)

    def test_a_hidden_mascot_is_not_listed(self):
        Explore.update_space_mascot(self.OPEN, species="cat", name="Soot")
        self.assertEqual(next(e for e in self.listed() if e["id"] == self.OPEN)["mascot"]["name"], "Soot")
        Explore.update_space_mascot(self.OPEN, hidden=True)
        self.assertIsNone(next(e for e in self.listed() if e["id"] == self.OPEN)["mascot"])

    def test_the_list_is_capped(self):
        with patch.object(Explore, "DIRECTORY_LIMIT", 1):
            self.assertEqual(len(self.listed()), 1)

    def test_directory_sql_is_batched_and_limit_is_global(self):
        guilds = {gid: SimpleNamespace(id=gid, name="Cafe", icon=None) for gid in range(1000, 1200)}
        with closing(database.db.get_connection()) as conn:
            conn.executemany(
                "INSERT INTO server_configs VALUES (?, 'explore_config', ?)",
                [(gid, '{"is_public": true}') for gid in guilds],
            )
            conn.commit()
        # 最後一批也要參加排序；其餘同名同分的空間用 id 決勝。
        Explore.space_presence["1199"] = {"1"}
        connect = sqlite3.connect
        queries = []

        def traced(*args, **kwargs):
            conn = connect(*args, **kwargs)
            conn.set_trace_callback(queries.append)
            return conn

        for batch_size, expected_queries in ((500, 2), (99, 4)):
            queries.clear()
            with patch.object(Explore.bot, "get_guild", guilds.get), \
                    patch.object(Explore, "_DIRECTORY_BATCH_SIZE", batch_size), \
                    patch.object(sqlite3, "connect", traced):
                entries = self.listed()
            self.assertEqual(len(queries), expected_queries)
            self.assertEqual([e["id"] for e in entries], ["1199"] + [str(i) for i in range(1000, 1029)])

    def test_directory_uses_exact_visit_cutoff_and_unrounded_mascot_minutes(self):
        now = 1_900_000_000
        cutoff = now - Explore.VISIT_KEEP_SECONDS
        Explore.record_space_visit(self.OPEN, "7", "Ann", True, now=cutoff - 0.1)
        Explore.record_space_visit(self.OPEN, "8", None, False, now=cutoff)
        Explore.add_space_growth({self.OPEN: 30})
        with patch.object(Explore.time, "time", return_value=now):
            cafe = next(e for e in self.listed() if e["id"] == self.OPEN)
        self.assertEqual((cafe["recent"], cafe["hours"], cafe["mascot"]["level"]), (1, 0, 2))

    def test_directory_rechecks_viewer_presence_and_access_each_request(self):
        def cafe():
            entries = self.get("/api/explore/directory").get_json()["spaces"]
            return next((e for e in entries if e["id"] == self.OPEN), None)

        self.assertFalse(cafe()["is_member"])
        self.viewer_guilds = {self.OPEN}
        Explore.space_presence[self.OPEN] = {"1", "2"}
        entry = cafe()
        self.assertTrue(entry["is_member"])
        self.assertEqual(entry["inside"], 2)
        for changes in ({"is_public": False}, {"enabled": False}, {"require_join": True}):
            Explore._save_explore_server_config(int(self.OPEN), {"is_public": True, **changes})
            self.assertIsNone(cafe())
            Explore._save_explore_server_config(int(self.OPEN), {"is_public": True})
            self.assertIsNotNone(cafe())

    def test_random_visits_someone_elses_space(self):
        entries = self.listed()
        for _ in range(20):
            self.assertEqual(Explore.pick_random_space(entries)["id"], self.OPEN)  # 不會挑到自己是成員的
        self.assertIsNone(Explore.pick_random_space(entries, exclude=self.OPEN))  # 也不會挑到現在所在的

    def test_random_prefers_lively_spaces(self):
        quiet = {"id": "1", "is_member": False, "inside": 0, "recent": 0, "hours": 0}
        busy = {"id": "2", "is_member": False, "inside": 2, "recent": 4, "hours": 12}
        self.assertEqual(Explore.directory_weight(quiet), 1.0)
        self.assertEqual(Explore.directory_weight(busy), 1.0 + 6 + 4 + 2)
        self.assertEqual(Explore.directory_weight({**busy, "inside": 99, "recent": 99, "hours": 999}), 1.0 + 15 + 10 + 4)  # 有上限
        rng = SimpleNamespace(choices=MagicMock(return_value=[busy]))
        self.assertIs(Explore.pick_random_space([quiet, busy], rng=rng), busy)
        self.assertEqual(rng.choices.call_args.kwargs["weights"], [1.0, 13.0])

    def get(self, path):
        client = Explore.app.test_client()
        token = Explore._issue_explore_auth_token(9, "tester", set(self.viewer_guilds))
        return client.get(path, headers={"Authorization": f"Bearer {token}"})

    async def test_routes_and_anonymous_counts(self):
        body = self.get("/api/explore/directory").get_json()
        self.assertEqual(sorted(e["id"] for e in body["spaces"]), [self.OPEN, self.MINE])
        self.assertEqual(self.get("/api/explore/directory/random").get_json(), {"id": self.OPEN, "name": "Open Cafe"})
        self.assertEqual(self.get(f"/api/explore/directory/random?from={self.OPEN}").get_json(), {"id": None})
        self.assertEqual(Explore.app.test_client().get("/api/explore/directory").status_code, 401)
        rows = self.metric_rows()
        self.assertEqual(
            {key: count for key, count in rows.items() if key[0] == "street"},
            {("street", "directory", "all"): 1, ("street", "random", "all"): 1, ("street", "random_empty", "all"): 1},
        )

    async def test_visiting_another_servers_space_is_counted_once(self):
        server = {"enabled": True, "is_public": True, "require_join": False, "invite_link": None}

        async def join(guild_id, member):
            with patch.object(Explore, "get_explore_server", return_value=server), \
                    patch.object(Explore, "_refresh_socket_membership", return_value=({guild_id} if member else set(), True)), \
                    patch.object(Explore, "_get_chat_bridge_channel", return_value=None):
                await Explore.on_join("sid-9", {"guild_id": guild_id, "map_id": 2})

        self.add_session("sid-9", "9", room=None, token="tok-9")
        await join(self.OPEN, member=False)
        await join(self.OPEN, member=False)  # 重連回同一個空間不算
        await join(self.MINE, member=True)  # 自己的伺服器不算
        rows = self.metric_rows()
        self.assertEqual(rows.get(("street", "visit_other", "all")), 1)


class HomeRoomTests(ExploreBackendTestCase):
    """個人房間：房間編號、Activity 驗證、落點、誰能進、誰能佈置、留言，以及伺服器才有的東西不會跑進來。"""

    OWNER, FRIEND, STRANGER = "10", "20", "30"
    DM = "i-1-pc-777"
    OTHER_DM = "i-2-pc-888"
    GUILD = "111"
    CATALOG = {
        "sofa": {"id": "sofa", "fw": 2, "fh": 1, "seat": True, "board": False, "unlock": 0},
        "table": {"id": "table", "fw": 1, "fh": 1, "seat": False, "board": False, "unlock": 0},
        "guestbook": {"id": "guestbook", "fw": 2, "fh": 1, "seat": False, "board": True, "unlock": 0},
        "feast": {"id": "feast", "fw": 1, "fh": 1, "seat": False, "board": False, "unlock": 8},
        "frame": {"id": "frame", "fw": 1, "fh": 1, "seat": False, "board": False, "unlock": 0, "wall": True, "emoji": True},
        "poster": {"id": "poster", "fw": 1, "fh": 1, "seat": False, "board": False, "unlock": 0, "wall": True, "sticker": True},
        "voice": {"id": "voice", "fw": 2, "fh": 1, "seat": False, "board": False, "unlock": 0, "wall": True, "voice": True},
        "organ": {"id": "organ", "fw": 3, "fh": 1, "seat": False, "board": False, "unlock": 0, "music": True},
        "souvenir_snowman": {"id": "souvenir_snowman", "fw": 1, "fh": 1, "seat": False, "board": False, "unlock": 0, "souvenir": True},
    }

    def setUp(self):
        super().setUp()
        Explore._note_last_posted.clear()
        self.addCleanup(Explore._note_last_posted.clear)
        guild = SimpleNamespace(id=int(self.GUILD), name="Yee Home", icon=None, get_member=lambda uid: None)
        self.fake_bot = SimpleNamespace(
            application_id=999,
            get_guild=lambda gid: guild if str(gid) == self.GUILD else None,
            get_user=lambda uid: None,
        )
        # Discord 的 Activity instance：instance_id -> 現在在裡面的人
        self.instances = {}
        self.fetches = []

        def fetch(instance_id):
            self.fetches.append(instance_id)
            users = self.instances.get(instance_id)
            if users is None:
                return None
            # 格式和 Discord 一樣：i-<launch>-gc-<guild>-<channel>、i-<launch>-pc-<channel>
            parts = instance_id.split("-")
            kind = "pc" if "-pc-" in instance_id else "gc"
            location = {"kind": kind, "channel_id": parts[-1]}
            if kind == "gc":
                location["guild_id"] = parts[3]
            return {"application_id": "999", "instance_id": instance_id, "location": location, "users": list(users)}

        for target, name, value in (
            (Explore, "bot", self.fake_bot),
            (Explore, "_fetch_activity_instance", fetch),
            (Explore, "ACTIVITY_VERIFY_RETRY_SECONDS", 0),
            (Explore, "_furniture_catalog", dict(self.CATALOG)),
            (Explore, "_space_map_size", (23, 13)),
            (Explore, "_is_explore_guild_admin", lambda guild_id, user_id: False),
            (Explore, "_get_chat_bridge_channel", lambda guild_id: None),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    # --- 工具 ---

    def member(self, user_id, instance_id=DM, name=None, now=None):
        Explore.record_activity_member(instance_id, user_id, name or f"user{user_id}", now=now)

    def session(self, user_id, *, instance_id=DM, room=None):
        sid = self.add_session(f"sid-{user_id}", user_id, room=room, token=f"tok-{user_id}")
        Explore.socket_sessions[sid]["instance_id"] = instance_id
        Explore.auth_tokens[f"tok-{user_id}"]["instance_id"] = instance_id
        Explore.auth_tokens[f"tok-{user_id}"]["username"] = f"user{user_id}"
        return sid

    async def join(self, user_id, room, *, instance_id=DM):
        sid = self.session(user_id, instance_id=instance_id)
        await Explore.on_join(sid, {"guild_id": room, "map_id": 2, "x": 11, "y": 11})
        return sid

    def errors(self, event="error"):
        return [call.args[1] for call in self.emitted(event)]

    def decor_errors(self):
        return [call.args[1]["code"] for call in self.emitted("decor_error")]

    def login(self, user_id, **body):
        client = Explore.app.test_client()
        with patch.object(Explore, "_verify_discord_user_token", return_value={"id": user_id, "username": f"user{user_id}"}), \
                patch.object(Explore, "_fetch_discord_user_guild_ids", return_value=set()):
            return client.post("/api/explore/auth/session", json={"discord_token": f"discord-{user_id}", **body})

    def get(self, path, user_id, instance_id=DM):
        token = f"http-{user_id}"
        Explore.auth_tokens[token] = {
            "user_id": int(user_id), "username": f"user{user_id}", "guild_ids": set(), "instance_id": instance_id,
            "locale": "zh-TW", "expires_at": time.time() + 3600,
        }
        return Explore.app.test_client().get(path, headers={"Authorization": f"Bearer {token}"})

    # --- 房間編號 ---

    def test_room_ids_never_collide_with_servers_or_the_lobby(self):
        self.assertEqual(Explore.home_room_id(10), "u10")
        self.assertEqual(Explore.home_owner_id("u10"), "10")
        for room in ("10", "world", "u", "u1a", "u-1", "u²", "", None, "music:1"):
            self.assertIsNone(Explore.home_owner_id(room), room)
        self.assertEqual(Explore._space_key("u10"), "user:10")
        self.assertEqual(Explore._space_key("10"), "guild:10")

    def test_only_furniture_that_is_not_tied_to_a_server_fits_in_a_room(self):
        allowed = {item_id for item_id, item in self.CATALOG.items() if Explore.home_allows_item(item)}
        self.assertEqual(allowed, {"sofa", "table", "guestbook", "souvenir_snowman"})

    # --- Activity ---

    def test_activity_counts_only_when_discord_lists_the_player(self):
        self.instances[self.DM] = [self.OWNER]
        self.assertEqual(
            Explore.verify_activity_instance(self.DM, self.OWNER),
            {"instance_id": self.DM, "kind": "pc", "guild_id": None},
        )
        self.fetches.clear()
        self.assertIsNone(Explore.verify_activity_instance(self.DM, self.FRIEND))
        self.assertEqual(self.fetches, [self.DM, self.DM])  # 不在名單上時再問一次（剛開啟時可能還沒列進去）
        self.fetches.clear()
        self.assertIsNone(Explore.verify_activity_instance("i-404", self.OWNER))
        self.assertEqual(self.fetches, ["i-404"])  # 不存在的 instance 不重試
        self.fetches.clear()
        for bad in ("../applications", "i 1", "", None, 5, "x" * 201):
            self.assertIsNone(Explore.verify_activity_instance(bad, self.OWNER))
        self.assertEqual(self.fetches, [])
        # 名單是使用者物件時也認得
        self.assertIsNotNone(Explore._activity_from_instance({"users": [{"id": self.OWNER}]}, self.DM, self.OWNER))

    def test_the_lookup_asks_discord_with_the_bot_token(self):
        response = SimpleNamespace(status_code=200, json=lambda: {"users": ["10"]})
        real_fetch = _real_fetch_activity_instance  # setUp 換掉了模組上的那一個
        with patch.object(Explore.requests, "get", return_value=response) as get, \
                patch.object(Explore, "config", lambda key, *a, **k: "bot-secret" if key == "TOKEN" else None):
            self.assertEqual(real_fetch(self.DM), {"users": ["10"]})
            self.assertIsNone(real_fetch("../../users/@me"))
        get.assert_called_once()
        self.assertEqual(get.call_args.args[0], f"https://discord.com/api/v10/applications/999/activity-instances/{self.DM}")
        self.assertEqual(get.call_args.kwargs["headers"], {"Authorization": "Bot bot-secret"})
        with patch.object(Explore.requests, "get", return_value=SimpleNamespace(status_code=404, json=lambda: {})):
            self.assertIsNone(real_fetch(self.DM))
        with patch.object(Explore.requests, "get", side_effect=Explore.requests.ConnectionError("down")):
            self.assertIsNone(real_fetch(self.DM))
        # bot 還沒連上 Discord（不知道 app id）時不查
        self.fake_bot.application_id = None
        with patch.object(Explore.requests, "get") as get:
            self.assertIsNone(real_fetch(self.DM))
        get.assert_not_called()

    def test_only_known_room_actions_are_counted(self):
        for action in ("landed", "enter_own", "enter_other", "list", "u10", "visit_other"):
            explore_metrics.record_home(self.metrics, action)
        rows = {key: count for key, count in self.metric_rows().items() if key[0] == "home"}
        self.assertEqual(rows, {("home", action, "all"): 1 for action in ("landed", "enter_own", "enter_other", "list")})

    def test_the_first_player_in_an_activity_is_the_host(self):
        self.member(self.FRIEND, now=100.0)
        self.member(self.OWNER, now=101.0)
        self.member(self.FRIEND, name="renamed", now=200.0)  # 再登入一次不會變成後來的
        self.assertEqual(
            Explore.get_activity_members(self.DM, now=200.0),
            [{"user_id": self.FRIEND, "name": "renamed"}, {"user_id": self.OWNER, "name": "user10"}],
        )
        # 兩天沒再登入的紀錄：讀的時候不算，下一次有人登入時清掉
        later = 200.0 + Explore.ACTIVITY_MEMBER_KEEP_SECONDS + 1
        self.assertEqual(Explore.get_activity_members(self.DM, now=later), [])
        self.member(self.STRANGER, instance_id=self.OTHER_DM, now=later)
        with closing(sqlite3.connect(database.db.db_path)) as conn:
            self.assertEqual(conn.execute("SELECT user_id FROM explore_activity_members").fetchall(), [(int(self.STRANGER),)])

    def test_who_can_enter_a_room(self):
        self.member(self.OWNER)
        self.member(self.FRIEND)
        self.member(self.STRANGER, instance_id=self.OTHER_DM)
        self.assertTrue(Explore.can_enter_home(self.OWNER, self.OWNER, None))  # 自己的房間不用 Activity
        self.assertTrue(Explore.can_enter_home(self.OWNER, self.FRIEND, self.DM))
        self.assertFalse(Explore.can_enter_home(self.OWNER, self.STRANGER, self.OTHER_DM))
        self.assertFalse(Explore.can_enter_home(self.OWNER, self.STRANGER, self.DM))  # 報別人的 instance 也沒用
        self.assertFalse(Explore.can_enter_home(self.OWNER, self.FRIEND, None))

    # --- 登入與落點 ---

    def test_a_dm_activity_lands_everyone_in_the_hosts_room(self):
        self.instances[self.DM] = [self.OWNER]
        first = self.login(self.OWNER, instance_id=self.DM).get_json()
        self.instances[self.DM] = [self.OWNER, self.FRIEND]
        second = self.login(self.FRIEND, instance_id=self.DM).get_json()

        expected = {"kind": "home", "room": "u10", "owner": {"id": self.OWNER, "name": "user10"}}
        self.assertEqual(first["landing"], expected)
        self.assertEqual(second["landing"], expected)
        self.assertEqual(Explore.auth_tokens[second["auth_token"]]["instance_id"], self.DM)
        self.assertEqual(self.metric_rows().get(("home", "landed", "all")), 2)

    def test_a_server_with_explore_still_lands_in_its_space(self):
        gc = f"i-3-gc-{self.GUILD}-5"
        self.instances[gc] = [self.OWNER]
        with patch.object(Explore, "get_explore_server", return_value={"enabled": True}):
            body = self.login(self.OWNER, instance_id=gc, guild_id=self.GUILD).get_json()
        self.assertEqual(body["landing"], {"kind": "guild", "room": self.GUILD})
        self.assertIsNone(self.metric_rows().get(("home", "landed", "all")))

    def test_a_server_without_explore_lands_in_a_room(self):
        gc = "i-4-gc-222-5"
        self.instances[gc] = [self.OWNER]
        with patch.object(Explore, "get_explore_server", return_value={"enabled": True}):
            # bot 不在 222：使用者自己安裝 app 後在別的伺服器開啟
            body = self.login(self.OWNER, instance_id=gc, guild_id="222").get_json()
        self.assertEqual(body["landing"]["room"], "u10")
        with patch.object(Explore, "get_explore_server", return_value={"enabled": False}):
            body = self.login(self.OWNER, instance_id=f"i-3-gc-{self.GUILD}-5", guild_id=self.GUILD).get_json()
        self.assertEqual(body["landing"]["kind"], "home")

    def test_an_unconfirmed_activity_only_opens_your_own_room(self):
        self.instances[self.DM] = [self.OWNER]
        self.login(self.OWNER, instance_id=self.DM)
        # 自己報了房東的 instance，但 Discord 的名單上沒有他
        body = self.login(self.STRANGER, instance_id=self.DM).get_json()
        self.assertEqual(body["landing"]["room"], "u30")
        self.assertIsNone(Explore.auth_tokens[body["auth_token"]]["instance_id"])
        self.assertEqual([m["user_id"] for m in Explore.get_activity_members(self.DM)], [self.OWNER])

    def test_login_without_an_activity_has_no_landing(self):
        body = self.login(self.OWNER).get_json()
        self.assertNotIn("landing", body)
        body = self.login(self.OWNER, instance_id="not valid!").get_json()
        self.assertNotIn("landing", body)
        self.assertEqual(self.fetches, [])

    def test_a_failed_activity_check_does_not_fail_the_login(self):
        self.instances[self.DM] = [self.OWNER]
        with patch.object(Explore, "record_activity_member", side_effect=sqlite3.OperationalError("locked")):
            response = self.login(self.OWNER, instance_id=self.DM)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["landing"]["room"], "u10")

    # --- HTTP ---

    def test_room_data(self):
        self.member(self.OWNER)
        self.member(self.FRIEND)
        self.member(self.STRANGER, instance_id=self.OTHER_DM)
        Explore.place_space_object("u10", self.OWNER, "table", 3, 4, is_admin=True)

        owner = self.get("/api/explore/space/u10", self.OWNER).get_json()
        self.assertEqual(owner["kind"], "home")
        self.assertEqual([o["item_id"] for o in owner["objects"]], ["table"])
        self.assertEqual((owner["decor"]["can_decorate"], owner["decor"]["can_manage"]), (True, True))
        self.assertEqual(owner["server"]["name"], "user10")
        self.assertEqual(owner["home"], {"owner_id": self.OWNER, "is_owner": True})
        for key in ("growth", "visits", "mascot"):
            self.assertIsNone(owner[key])

        friend = self.get("/api/explore/space/u10", self.FRIEND).get_json()
        self.assertEqual((friend["decor"]["can_decorate"], friend["decor"]["can_manage"]), (False, False))
        self.assertEqual((friend["board"]["can_post"], friend["board"]["can_manage"], friend["board"]["bridged"]), (True, False, False))
        self.assertEqual(self.get("/api/explore/space/u10", self.STRANGER, self.OTHER_DM).status_code, 403)
        # 個人房間不是伺服器：伺服器資訊、吉祥物、名單、表情符號都沒有
        for path in ("/api/explore/server/u10", "/api/explore/space/u10/mascot", "/api/explore/space/u10/visits", "/api/explore/space/u10/emojis"):
            self.assertEqual(self.get(path, self.OWNER).status_code, 404, path)

    def test_the_room_list_shows_people_in_the_same_activity(self):
        self.member(self.FRIEND)
        self.member(self.OWNER)
        self.member(self.STRANGER, instance_id=self.OTHER_DM)
        Explore.space_presence["u20"] = {self.FRIEND, "40"}

        body = self.get("/api/explore/homes", self.OWNER).get_json()
        self.assertTrue(body["shared"])
        self.assertEqual(
            [(r["room"], r["name"], r["mine"], r["inside"]) for r in body["rooms"]],
            [("u10", "user10", True, 0), ("u20", "user20", False, 2)],
        )
        alone = self.get("/api/explore/homes", self.OWNER, None).get_json()
        self.assertEqual((alone["shared"], [r["room"] for r in alone["rooms"]]), (False, ["u10"]))
        self.assertEqual(self.metric_rows().get(("home", "list", "all")), 2)

    # --- Socket ---

    async def test_joining_rooms(self):
        self.member(self.OWNER)
        self.member(self.FRIEND)
        self.member(self.STRANGER, instance_id=self.OTHER_DM)

        owner = await self.join(self.OWNER, "u10")
        friend = await self.join(self.FRIEND, "u10")
        stranger = await self.join(self.STRANGER, "u10", instance_id=self.OTHER_DM)

        self.assertEqual(Explore.socket_sessions[owner]["guild_id"], "u10")
        self.assertEqual(Explore.socket_sessions[friend]["guild_id"], "u10")
        self.assertIsNone(Explore.socket_sessions[stranger]["guild_id"])
        self.assertEqual(self.errors(), [{"message": "Forbidden", "guild_id": "u10"}])
        self.assertEqual(set(Explore.space_players["u10"]), {self.OWNER, self.FRIEND})
        self.assertFalse(Explore.space_players["u10"][self.FRIEND]["member"])
        # 不記誰來過、不發旅人路標、不算跨伺服器拜訪；只有匿名的次數
        self.assertEqual(Explore.get_user_souvenirs(self.FRIEND), [])
        rows = self.metric_rows()
        self.assertEqual(rows.get(("home", "enter_own", "all")), 1)
        self.assertEqual(rows.get(("home", "enter_other", "all")), 1)
        self.assertIsNone(rows.get(("street", "visit_other", "all")))
        with closing(sqlite3.connect(database.db.db_path)) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM explore_space_visits").fetchone()[0], 0)

    async def test_visitors_are_asked_to_leave_when_they_no_longer_qualify(self):
        self.member(self.OWNER)
        self.member(self.FRIEND)
        owner = self.session(self.OWNER, instance_id=None, room="u10")
        friend = self.session(self.FRIEND, room="u10")
        self.assertIsNone(Explore._socket_access_problem(Explore.socket_sessions[owner]))
        self.assertIsNone(Explore._socket_access_problem(Explore.socket_sessions[friend]))
        with closing(sqlite3.connect(database.db.db_path)) as conn:
            conn.execute("DELETE FROM explore_activity_members")
            conn.commit()
        self.assertIsNone(Explore._socket_access_problem(Explore.socket_sessions[owner]))
        self.assertEqual(Explore._socket_access_problem(Explore.socket_sessions[friend]), {"message": "Forbidden", "guild_id": "u10"})

    async def test_only_the_owner_decorates_with_furniture_that_fits(self):
        self.member(self.OWNER)
        self.member(self.FRIEND)
        owner = await self.join(self.OWNER, "u10")
        friend = await self.join(self.FRIEND, "u10")

        await Explore.on_object_place(owner, {"item_id": "sofa", "x": 3, "y": 4})
        await Explore.on_object_place(friend, {"item_id": "table", "x": 8, "y": 4})
        for item_id in ("feast", "frame", "poster", "voice", "organ", "souvenir_snowman"):
            await Explore.on_object_place(owner, {"item_id": item_id, "x": 10, "y": 6, "emoji_id": "1", "sticker_id": "1"})
        self.assertEqual(self.decor_errors(), ["forbidden", "guild_only", "guild_only", "guild_only", "guild_only", "guild_only", "not_owned"])

        Explore.grant_souvenir(self.OWNER, "souvenir_snowman")
        await Explore.on_object_place(owner, {"item_id": "souvenir_snowman", "x": 10, "y": 6})
        objects = {o["item_id"]: o for o in Explore.get_space_objects("u10")}
        self.assertEqual(set(objects), {"sofa", "souvenir_snowman"})
        self.assertEqual(self.emitted("object_placed")[0].kwargs["room"], "u10")

        await Explore.on_object_move(friend, {"id": objects["sofa"]["id"], "x": 3, "y": 8})
        await Explore.on_object_remove(friend, {"id": objects["sofa"]["id"]})
        self.assertEqual(self.decor_errors()[-2:], ["forbidden", "not_owner"])
        await Explore.on_object_move(owner, {"id": objects["sofa"]["id"], "x": 3, "y": 8})
        await Explore.on_object_remove(owner, {"id": objects["souvenir_snowman"]["id"]})
        self.assertEqual([(o["item_id"], o["y"]) for o in Explore.get_space_objects("u10")], [("sofa", 8)])
        # 也不能動伺服器的設定
        await Explore.on_decor_settings(owner, {"member_decor": True})
        self.assertEqual(self.decor_errors()[-1], "forbidden")

        # 訪客可以坐
        Explore.space_players["u10"][self.FRIEND].update({"x": 3, "y": 8})
        await Explore.on_seat_take(friend, {"x": 3, "y": 8})
        self.assertEqual(self.emitted("user_seated")[0].args[1]["user_id"], self.FRIEND)

    async def test_visitors_leave_notes_and_the_owner_tidies_up(self):
        self.member(self.OWNER)
        self.member(self.FRIEND)
        owner = await self.join(self.OWNER, "u10")
        friend = await self.join(self.FRIEND, "u10")
        await Explore.on_object_place(owner, {"item_id": "guestbook", "x": 3, "y": 4})

        forward = AsyncMock()
        with patch.object(Explore, "_forward_note_to_discord", forward):
            await Explore.on_note_post(friend, {"text": "nice room 幹你娘"})
            await Explore.on_note_post(owner, {"text": "thanks"})
        notes = Explore.get_space_notes("u10")
        self.assertEqual([(n["user_id"], n["text"]) for n in notes], [(self.FRIEND, "nice room ***"), (self.OWNER, "thanks")])
        forward.assert_not_awaited()  # 個人房間的留言不會貼到 Discord

        await Explore.on_note_remove(friend, {"id": notes[1]["id"]})
        self.assertEqual([call.args[1]["code"] for call in self.emitted("note_error")], ["not_owner"])
        await Explore.on_note_remove(owner, {"id": notes[0]["id"]})
        self.assertEqual([n["text"] for n in Explore.get_space_notes("u10")], ["thanks"])

    async def test_server_only_things_stay_out_of_rooms(self):
        self.member(self.OWNER)
        owner = await self.join(self.OWNER, "u10")
        # 吉祥物：不能摸，也不能拿來湊「摸過 3 個空間」
        await Explore.on_mascot_pet(owner, {})
        self.assertEqual(self.emitted("mascot_petted"), [])
        self.assertEqual(Explore.count_petted_spaces(self.OWNER), 0)
        # 圖塊編輯器
        await Explore.on_edit_map(owner, {"x": 1, "y": 1, "z": 0, "tile_id": "A1"})
        self.assertEqual(self.errors()[-1]["message"], "Edit permission denied")
        # 共同成長（還有跟著它的季節紀念品）不算個人房間
        Explore.space_players["u10"][self.OWNER]["active_at"] = time.time()
        Explore.space_players["u10"]["11"] = {"user_id": "11", "seat": None, "active_at": time.time()}
        self.assertNotIn("u10", Explore._active_space_members(time.time()))
        await Explore._growth_tick()
        self.assertEqual(Explore.get_space_growth_minutes("u10"), 0)
        # 聊天照常，但不橋接
        await Explore.on_chat_send(owner, {"text": "hi"})
        self.assertEqual(self.emitted("chat_message")[0].kwargs["room"], "u10")
