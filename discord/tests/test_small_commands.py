import asyncio
import io
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import Bazi
import CustomPrefix as prefix
import OwOify as owo
import globalenv
import petpet
from database import Database

with patch.object(globalenv, "modules", ["Website"]):
    import GuildPanel
    import gettingstarted


def user(uid):
    return NS(id=uid, bot=False, display_name="Fixture", display_avatar=NS(url="fixture"))


class PrefixTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Database(str(Path(root) / "test.db"))
        self.guild = NS(id=8)
        self.member = user(9)
        self.bot = NS(user=NS(mention="<@1>"))
        self.cog = prefix.CustomPrefix(self.bot)
        self.send = AsyncMock()
        self.message = NS(guild=self.guild, author=self.member, channel=NS(send=self.send), content="!ping")
        self.enterContext(patch.object(prefix, "bot", self.bot))
        self.enterContext(patch.object(prefix, "config", return_value="!"))
        self.enterContext(patch.object(prefix, "get_server_config", self.db.get_server_config))
        self.enterContext(patch.object(prefix, "get_user_data", return_value=False))
        self.enterContext(patch.object(prefix, "usercache", {}))
        self.enterContext(patch.object(prefix, "_pending_tips", set()))

    async def test_prefixes_are_text_and_clear_restores_default(self):
        setting = {"database_key": "custom_prefix", "type": "string"}
        for value in ("007", "null", "false", "None", "none", "123 ", "!!", "[]"):
            with self.subTest(value=value):
                raw = GuildPanel._coerce(value, "string", setting=setting)
                self.assertEqual(raw, gettingstarted.coerce_scalar_setting_value(setting, value))
                self.assertTrue(self.db.set_server_config(8, "custom_prefix", raw))
                self.assertEqual(prefix.get_prefix(self.guild), value)
                self.assertEqual(await prefix.determine_prefix(None, self.message), value)
                self.assertEqual(self.db.get_all_server_config(8)["custom_prefix"], value)
                self.assertEqual(self.db.get_all_server_config_key("custom_prefix")[8], value)
        for blank in ("", " ", None):
            raw = GuildPanel._coerce(blank, "string", setting=setting)
            self.assertTrue(self.db.set_server_config(8, "custom_prefix", raw))
            self.assertEqual(await prefix.determine_prefix(None, self.message), "!")
        with closing(self.db.get_connection()) as conn, conn:
            conn.executemany("INSERT INTO server_configs VALUES (?, 'custom_prefix', ?)",
                             [(8, "None"), (9, "007"), (10, "null")])
        self.assertEqual(prefix.get_prefix(self.guild), "!")
        self.assertEqual(prefix.get_prefix(NS(id=9)), "007")
        self.assertEqual(prefix.get_prefix(NS(id=10)), "null")
        self.db.set_server_config(8, "unrelated", "007")
        self.assertEqual(self.db.get_server_config(8, "unrelated"), 7)

    async def test_valid_prefix_is_not_corrected_and_other_guild_has_separate_cooldown(self):
        for guild_id in (8, 10):
            self.db.set_server_config(guild_id, "custom_prefix", "!!")
        self.message.content = "!!ping"
        await self.cog._on_message_impl(self.message)
        self.send.assert_not_awaited()
        self.message.content = "!ping"
        for guild_id in (8, 8, 10):
            self.message.guild = NS(id=guild_id)
            await self.cog._on_message_impl(self.message)
        self.assertEqual(self.send.await_count, 2)

    async def test_only_one_inflight_reminder_and_failure_is_retryable(self):
        self.db.set_server_config(8, "custom_prefix", "?")
        start, finish = asyncio.Event(), asyncio.Event()

        async def first(*args, **kwargs):
            start.set()
            await finish.wait()
            raise OSError("fixture")

        self.send.side_effect = first
        initial = asyncio.create_task(self.cog._on_message_impl(self.message))
        await asyncio.wait_for(start.wait(), timeout=2)
        await asyncio.wait_for(self.cog._on_message_impl(self.message), timeout=2)
        self.send.assert_awaited_once()
        finish.set()
        with self.assertRaises(OSError):
            await initial
        self.send.side_effect = None
        await self.cog._on_message_impl(self.message)
        self.assertEqual(self.send.await_count, 2)

    async def test_setting_failures_never_claim_success(self):
        ctx = NS(guild=self.guild, send=self.send, author=self.member)
        interaction = NS(guild=self.guild, user=self.member, response=AsyncMock())
        with (
            patch.object(prefix, "log") as logger,
            patch.object(prefix.asyncio, "sleep", new_callable=AsyncMock),
            patch.object(prefix, "set_server_config", return_value=False),
            patch.object(prefix, "set_user_data", return_value=False),
        ):
            await self.cog.setprefix.callback(self.cog, ctx, "!!")
            self.send.assert_awaited_once_with(prefix.t("common.err.generic"))
            await prefix.DontRemindMeProfixView().dont_remind_prefix.callback(interaction)
            interaction.response.send_message.assert_awaited_once_with(prefix.t("common.err.generic"), ephemeral=True)
            logger.assert_not_called()


class PetPetTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.sender, self.target = user(1), user(2)
        self.ctx = NS(guild=None, author=self.sender, reply=AsyncMock(), typing=MagicMock(),
                      channel=NS(id=4, fetch_message=AsyncMock(return_value=NS(author=self.target))),
                      message=NS(reference=NS(resolved=None, message_id=3, channel_id=4)))
        self.logger = self.enterContext(patch.object(petpet, "log"))
        self.cog = petpet.PetPetCommand(NS(tree=Mock()))

    async def test_empty_reply_cache_fetches_original_author_not_sender(self):
        with patch.object(petpet, "_deliver", new_callable=AsyncMock) as deliver:
            await self.cog.petpet_command.callback(self.cog, self.ctx)
            self.ctx.channel.fetch_message.assert_awaited_once_with(3)
            deliver.assert_awaited_once_with(self.ctx.reply, self.sender, self.target, None)
            self.ctx.channel.fetch_message.side_effect = OSError("unavailable")
            await self.cog.petpet_command.callback(self.cog, self.ctx)
            self.ctx.reply.assert_awaited_once_with(petpet.t_("petpet.err.reply_unavailable"))
            deliver.assert_awaited_once()

    async def test_stats_after_delivery_never_trigger_a_second_reply(self):
        with (
            patch.object(petpet, "_petpet_file", new_callable=AsyncMock, return_value="attachment"),
            patch.object(petpet, "_record_counts", side_effect=sqlite3.OperationalError("db busy")),
        ):
            await petpet._deliver(self.ctx.reply, self.sender, self.target, None)
        self.ctx.reply.assert_awaited_once_with(file="attachment")
        self.logger.assert_called_once()

    async def test_stats_transaction_rolls_back_the_first_increment_and_supports_self_pets(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        db = Database(str(Path(root) / "pet.db"))
        with patch.object(petpet, "db", db):
            await asyncio.gather(*(asyncio.to_thread(petpet._record_counts, 1, 1) for _ in range(5)))
            self.assertEqual(db.get_user_data(1, None, "petpet_count"), 5)
            self.assertEqual(db.get_user_data(1, None, "get_petpet_count"), 5)
            with closing(db.get_connection()) as conn, conn:
                conn.execute("""CREATE TRIGGER fail BEFORE INSERT ON user_data
                                WHEN NEW.data_key='get_petpet_count'
                                BEGIN SELECT RAISE(ABORT, 'fixture'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                petpet._record_counts(1, 2)
            self.assertEqual(db.get_user_data(1, None, "petpet_count"), 5)
            self.assertIsNone(db.get_user_data(2, None, "get_petpet_count"))

    async def test_background_render_uses_module_relative_assets(self):
        self.assertEqual(petpet._ASSET_DIR, ROOT / "assets" / "petpet")
        self.assertTrue(all((petpet._ASSET_DIR / f"pet{i}.gif").is_file() for i in range(10)))
        self.target.display_avatar = MagicMock()
        loop_thread = threading.get_ident()
        threads = []

        def render(source, dest):
            threads.append(threading.get_ident())
            dest.write(b"fixture")

        with patch.object(petpet, "_download_avatar", new_callable=AsyncMock, return_value=io.BytesIO()), \
                patch.object(petpet, "make", side_effect=render):
            result = await petpet._petpet_file(self.target)
        self.assertEqual(result.fp.read(), b"fixture")
        result.close()
        self.assertNotEqual(threads[0], loop_thread)

    async def test_avatar_download_rejects_error_status_and_oversized_stream(self):
        session = MagicMock()
        response = MagicMock()
        session.get.return_value.__aenter__.return_value = response
        response.raise_for_status = Mock(side_effect=OSError("not found"))
        with patch.object(petpet.aiohttp, "ClientSession") as create, patch.object(petpet, "_MAX_AVATAR_BYTES", 5):
            create.return_value.__aenter__.return_value = session
            with self.assertRaises(OSError):
                await petpet._download_avatar("fixture")
            response.content.iter_chunked.assert_not_called()
            self.assertIs(create.call_args.kwargs["timeout"], petpet._AVATAR_TIMEOUT)
            response.raise_for_status.side_effect = None
            response.content.iter_chunked.return_value.__aiter__.return_value = [b"123", b"456"]
            with self.assertRaises(ValueError):
                await petpet._download_avatar("fixture")


class TextCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_extended_owo_output_is_a_complete_attachment_on_all_paths(self):
        sender = user(1)
        ix = NS(user=sender, response=AsyncMock())
        ctx = NS(author=sender, reply=AsyncMock())
        content = "！" * 1500
        cog = owo.OwOify(NS(tree=Mock()))
        with patch.object(owo.random, "choice", side_effect=lambda phrases: phrases[0]), \
                patch.object(owo.random, "random", return_value=1):
            await cog.owoify.callback(cog, ix, content)
            await cog.owoify_context_menu(ix, NS(author=sender, content=content))
            await cog.owoify_command.callback(cog, ctx, text=content)
        for call in ix.response.send_message.await_args_list + ctx.reply.await_args_list:
            self.assertIsNone(call.kwargs["embed"].description)
            file = call.kwargs["file"]
            self.assertEqual(file.fp.read().decode(), "！ >w<" * 1500)
            file.close()

    async def test_phrase_and_option_boundaries(self):
        cog = owo.OwOify(NS(tree=Mock()))
        ctx = NS(author=user(1), reply=AsyncMock())
        with patch.object(owo.random, "random", return_value=1), patch.object(owo, "owoify", return_value="ok") as english:
            self.assertEqual(owo.owoify_chinese("真的很"), "超、超超級...的")
            for value in ("option --english-only in text", "text --english", "--english-only"):
                await cog.owoify_command.callback(cog, ctx, text=value)
                self.assertEqual(ctx.reply.await_args.kwargs["embed"].description, value)
            english.assert_not_called()
            await cog.owoify_command.callback(cog, ctx, text="--english text --english")
            english.assert_called_once_with("text --english")

    async def test_first_supported_lunar_date_is_january_31(self):
        ix = NS(response=AsyncMock())
        cmd = Bazi.BaziCog.bazi_command.callback
        for day in (1, 30):
            with patch.object(Bazi, "paipan") as compute:
                await cmd(None, ix, 1900, 1, day, public=True)
            compute.assert_not_called()
            self.assertTrue(ix.response.send_message.await_args.kwargs["ephemeral"])
        await cmd(None, ix, 1900, 1, 31, public=True)
        self.assertFalse(ix.response.send_message.await_args.kwargs["ephemeral"])
        with patch.object(Bazi, "gregorian_to_lunar", side_effect=RuntimeError("fixture")):
            with self.assertRaises(RuntimeError):
                Bazi.paipan(2001, 1, 1)
