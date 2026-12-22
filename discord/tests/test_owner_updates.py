"""Offline tests: real discord.py extensions and a disposable local Git upstream."""

import asyncio
import os
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bot_updates as updates
from tests.test_owner_eval import load_owner_tools_for_test, make_context


def extension(name, value):
    return f'''from discord.ext import commands

class {name}(commands.Cog):
    @commands.command(name="{name.lower()}")
    async def hello(self, ctx):
        return "{value}"

async def setup(bot):
    await bot.add_cog({name}())
'''


class CriticalUpdateTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_during_advance_waits_then_recovers_before_propagating(self):
        started, release = threading.Event(), threading.Event()
        steps = []

        def advance(plan):
            started.set()
            if not release.wait(5):
                raise TimeoutError
            steps.append("advance")

        checkout = SimpleNamespace(advance=advance, rollback=lambda plan: steps.append("rollback"))
        bot = MagicMock()
        bot.is_closed.return_value = False
        bot.extensions = {}
        plan = SimpleNamespace(extensions=(), cold_reason="", base="fixture")
        task = asyncio.create_task(updates.apply_hot(bot, checkout, plan))
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            for _ in range(2):
                task.cancel()
                await asyncio.sleep(0)
                self.assertFalse(task.done())
        finally:
            release.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(steps, ["advance", "rollback"])

    async def test_precondition_failure_does_not_undo_external_change(self):
        checkout = MagicMock()
        checkout.advance.side_effect = updates.UpdateError("checkout changed")
        bot = MagicMock()
        bot.is_closed.return_value = False
        plan = SimpleNamespace(extensions=(), cold_reason="")
        with self.assertRaisesRegex(updates.UpdateError, "checkout changed"):
            await updates.apply_hot(bot, checkout, plan)
        checkout.rollback.assert_not_called()


class CheckoutTests(unittest.IsolatedAsyncioTestCase):
    def git(self, *args):
        return subprocess.run(
            ["git", *args], cwd=self.root, capture_output=True, check=True, text=True,
        ).stdout.strip()

    def commit(self, files):
        for name, data in files.items():
            (self.root / "discord" / name).write_text(data, encoding="utf-8")
        self.git("add", "discord")
        self.git("commit", "-qm", "test")
        return self.git("rev-parse", "HEAD")

    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull}))
        self.root = Path(self.enterContext(TemporaryDirectory()))
        (self.root / "discord").mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Offline test")
        self.git("config", "user.email", "test@example.invalid")
        self.base = self.commit({
            "AutoPublish.py": extension("AutoPublish", "old"),
            "Bazi.py": extension("Bazi", "old"),
            "UtilCommands.py": 'version = "1"\n',
            "globalenv.py": "default_config = {}\n",
        })
        # A local tracking branch (remote ".") means fetch can never contact a server.
        self.git("switch", "-qc", "upstream")
        self.checkout = updates.GitCheckout(self.root)

    def plan(self):
        self.git("switch", "-q", "main")
        self.git("branch", "--set-upstream-to=upstream")
        return self.checkout.plan(self.base[:8], {"AutoPublish", "Bazi"})

    def test_changes_to_interface_core_or_added_files_require_cold(self):
        self.commit({"AutoPublish.py": extension("AutoPublish", "new").replace("hello(self, ctx)", "hello(self, ctx, n)")})
        self.assertIn("AutoPublish", self.plan().cold_reason)
        self.git("switch", "-q", "upstream")
        self.commit({"AutoPublish.py": extension("AutoPublish", "old"), "globalenv.py": "default_config = {'key': 1}\n"})
        self.assertIn("globalenv", self.plan().cold_reason)
        self.git("switch", "-q", "upstream")
        self.commit({"globalenv.py": "default_config = {}\n", "NewCog.py": ""})
        self.assertIn("NewCog", self.plan().cold_reason)

    def test_invalid_python_does_not_move_head(self):
        self.commit({"AutoPublish.py": "def invalid("})
        with self.assertRaisesRegex(updates.UpdateError, "語法"):
            self.plan()
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)

    def test_bom_source_is_safe_but_unloaded_or_stale_runtime_requires_restart(self):
        self.commit({"Bazi.py": "\ufeff" + extension("Bazi", "new")})
        plan = self.plan()
        self.assertFalse(plan.cold_reason)
        self.assertEqual(plan.extensions, ("Bazi",))
        self.assertTrue(self.checkout.plan(self.base, set()).cold_reason)
        self.assertIn("HEAD", self.checkout.plan("unknown", {"Bazi"}).cold_reason)

    def test_renamed_cog_requires_restart_and_divergent_branch_is_rejected(self):
        self.git("mv", "discord/Bazi.py", "discord/Other.py")
        self.git("commit", "-qm", "rename")
        self.assertTrue(self.plan().cold_reason)
        local = self.commit({"OtherLocal.py": "# local\n"})
        with self.assertRaisesRegex(updates.UpdateError, "fast-forward"):
            self.checkout.plan(local, {"Bazi"})
        self.assertEqual(self.git("rev-parse", "HEAD"), local)

    def test_dirty_or_moved_checkout_is_never_reset(self):
        target = self.commit({"AutoPublish.py": extension("AutoPublish", "new")})
        plan = self.plan()
        source = self.root / "discord" / "Bazi.py"
        old = source.read_text(encoding="utf-8")
        source.write_text("# local edit", encoding="utf-8")
        with self.assertRaisesRegex(updates.UpdateError, "尚未提交"):
            self.checkout.advance(plan)
        source.write_text(old, encoding="utf-8")
        self.checkout.advance(plan)
        source.write_text("# new local edit", encoding="utf-8")
        with self.assertRaisesRegex(updates.UpdateError, "尚未提交"):
            self.checkout.rollback(plan)
        self.assertEqual(self.git("rev-parse", "HEAD"), target)
        self.assertEqual(source.read_text(), "# new local edit")
        other = self.commit({"Bazi.py": old + "\n# another commit"})
        with self.assertRaisesRegex(updates.UpdateError, "HEAD"):
            self.checkout.rollback(plan)
        self.assertEqual(self.git("rev-parse", "HEAD"), other)

    async def prepare_bot(self):
        self.enterContext(patch.object(sys, "path", [str(self.root / "discord"), *sys.path]))
        self.enterContext(patch.dict(sys.modules))
        bot = load_owner_tools_for_test().bot
        bot.is_ready = MagicMock(return_value=True)
        for name in ("AutoPublish", "Bazi"):
            sys.modules.pop(name, None)
            await bot.load_extension(name)
        self.addAsyncCleanup(bot.close)
        return bot

    async def test_only_changed_cog_reloads_and_version_only_change_is_safe(self):
        target = await asyncio.to_thread(self.commit, {
            "AutoPublish.py": extension("AutoPublish", "new"),
            "UtilCommands.py": 'version = "2"\n',
            "changelog.md": "changes",
        })
        plan = await asyncio.to_thread(self.plan)
        self.assertEqual(plan.release, "2")
        self.assertEqual(plan.extensions, ("AutoPublish",))
        bot = await self.prepare_bot()
        unaffected = bot.get_cog("Bazi")
        await updates.apply_hot(bot, self.checkout, plan)
        self.assertEqual(await bot.get_command("autopublish")(None), "new")
        self.assertIs(bot.get_cog("Bazi"), unaffected)
        self.assertEqual(self.git("rev-parse", "HEAD"), target)

    async def test_failed_health_restores_both_cogs_and_git(self):
        await asyncio.to_thread(self.commit, {name + ".py": extension(name, "new") for name in ("AutoPublish", "Bazi")})
        plan = await asyncio.to_thread(self.plan)
        bot = await self.prepare_bot()
        bot.is_ready.side_effect = [True, False]
        with self.assertRaisesRegex(updates.UpdateError, "已回滾"):
            await updates.apply_hot(bot, self.checkout, plan)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)
        for name in ("autopublish", "bazi"):
            self.assertEqual(await bot.get_command(name)(None), "old")

    async def test_rollback_conflict_is_reported_without_clobbering_edits(self):
        target = await asyncio.to_thread(self.commit, {"Bazi.py": extension("Bazi", "new")})
        plan = await asyncio.to_thread(self.plan)
        bot = await self.prepare_bot()
        source = self.root / "discord" / "Bazi.py"

        async def concurrent_edit(name):
            source.write_text("# external edit", encoding="utf-8")
            raise RuntimeError

        with patch.object(bot, "reload_extension", concurrent_edit):
            with self.assertRaisesRegex(updates.UpdateError, "回滾未完成"):
                await updates.apply_hot(bot, self.checkout, plan)
        self.assertEqual(source.read_text(), "# external edit")
        self.assertEqual(self.git("rev-parse", "HEAD"), target)

    async def test_reload_failure_after_first_cog_rolls_back(self):
        await asyncio.to_thread(self.commit, {name + ".py": extension(name, "new") for name in ("AutoPublish", "Bazi")})
        plan = await asyncio.to_thread(self.plan)
        bot = await self.prepare_bot()
        reload_extension = bot.reload_extension
        calls = []

        async def fail_second(name):
            calls.append(name)
            if name == "Bazi":
                raise RuntimeError("internal detail")
            await reload_extension(name)

        with patch.object(bot, "reload_extension", fail_second):
            with self.assertRaisesRegex(updates.UpdateError, "已回滾") as failure:
                await updates.apply_hot(bot, self.checkout, plan)
        self.assertNotIn("internal detail", str(failure.exception))
        self.assertEqual(calls, ["AutoPublish", "Bazi", "AutoPublish"])
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)
        self.assertEqual(await bot.get_command("autopublish")(None), "old")
        self.assertEqual(await bot.get_command("bazi")(None), "old")


class OwnerUpdateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.owner = load_owner_tools_for_test()
        self.owner.UtilCommands.version = "1"
        self.owner.UtilCommands.git_commit_hash = "aaa"
        self.bot = self.owner.bot
        self.ctx = make_context()
        self.checkout = self.enterContext(patch.object(self.owner, "GitCheckout")).return_value
        self.checkout.plan.return_value = updates.UpdatePlan("main", "aaa", "bbb", ("Bazi",))
        self.close = self.enterContext(patch.object(self.bot, "close", new_callable=AsyncMock))
        self.launch = self.enterContext(patch.object(subprocess, "Popen"))
        self.hook = AsyncMock()
        self.hook.__name__ = "flush"
        self.owner.on_close_tasks = self.owner.globalenv.on_close_tasks = {self.hook}
        self.enterContext(patch.object(self.owner, "get_latest_full_version", return_value="2 (bbb)"))
        self.config_check = self.enterContext(patch.object(self.owner, "get_missing_config_entries", return_value=([], None, None)))

    def status(self):
        return self.ctx.send.return_value.edit.await_args.kwargs["content"]

    async def test_all_opted_in_extensions_reload_without_duplicate_registrations(self):
        stubs = {
            "globalenv": self.owner.globalenv, "logger": MagicMock(), "ai_provider": MagicMock(),
            "i18n": SimpleNamespace(I18nView=discord.ui.View, K=str, t=lambda key, **kw: key, SOURCE_LOCALE="zh-TW"),
        }
        with patch.dict(sys.modules, stubs):
            for name in updates.HOT_EXTENSIONS:
                sys.modules.pop(name, None)
                await self.bot.load_extension(name)
            expected = updates._registrations(self.bot, updates.HOT_EXTENSIONS)
            for name in updates.HOT_EXTENSIONS:
                await self.bot.reload_extension(name)
            self.assertEqual(updates._registrations(self.bot, updates.HOT_EXTENSIONS), expected)
            self.assertEqual(len(self.bot.extra_events["on_message"]), 1)
            self.assertEqual(len(self.bot.extra_events["on_member_join"]), 1)
            for name in updates.HOT_EXTENSIONS:
                await self.bot.unload_extension(name)

    async def test_preview_hot_only_and_no_change_do_not_shutdown(self):
        await self.owner.update.callback(self.ctx, mode="check")
        self.assertIn("Bazi", self.status())
        self.checkout.plan.return_value = updates.UpdatePlan("main", "aaa", "bbb", cold_reason="core")
        await self.owner.update.callback(self.ctx, mode="hot")
        self.assertIn("core", self.status())
        self.checkout.plan.return_value = updates.UpdatePlan("main", "aaa", "aaa")
        await self.owner.update.callback(self.ctx)
        self.assertIn("最新", self.status())
        self.checkout.advance.assert_not_called()
        self.hook.assert_not_awaited()
        self.close.assert_not_awaited()

    async def test_config_timeout_before_checkout_or_shutdown(self):
        self.config_check.return_value = ([{"key": "example", "type_name": "bool", "default": True}], 2, None)
        self.checkout.plan.return_value = updates.UpdatePlan("main", "aaa", "bbb", cold_reason="core")
        with patch.object(self.owner.RestartConfigReviewView, "wait", new_callable=AsyncMock):
            await self.owner.update.callback(self.ctx)
        self.assertIn("逾時", self.status())
        self.checkout.advance.assert_not_called()
        self.hook.assert_not_awaited()
        self.close.assert_not_awaited()

    async def test_owner_gate_and_hot_success_only_refresh_runtime_version(self):
        self.assertFalse(await self.owner.update.checks[0](self.ctx))
        with patch.object(self.owner, "config", return_value=[self.ctx.author.id]):
            self.assertTrue(await self.owner.update.checks[0](self.ctx))
        plan = updates.UpdatePlan("main", "aaa", "bbb", ("Bazi",), release="2")
        self.checkout.plan.return_value = plan
        with patch.object(updates, "apply_hot", new_callable=AsyncMock) as apply:
            await self.owner.update.callback(self.ctx)
        apply.assert_awaited_once_with(self.bot, self.checkout, plan)
        self.assertEqual(self.owner.UtilCommands.full_version, "2 (bbb)")
        self.launch.assert_not_called()
        self.hook.assert_not_awaited()
        self.close.assert_not_awaited()
        self.config_check.assert_not_called()

    async def test_config_save_failure_rolls_back_before_shutdown(self):
        plan = updates.UpdatePlan("main", "aaa", "bbb", cold_reason="core")
        self.checkout.plan.return_value = plan
        self.config_check.return_value = ([], 3, None)
        with patch.object(self.owner, "apply_config_updates", return_value=([], "failed")):
            await self.owner.update.callback(self.ctx)
        self.checkout.advance.assert_called_once_with(plan)
        self.checkout.rollback.assert_called_once_with(plan)
        self.hook.assert_not_awaited()
        self.close.assert_not_awaited()

    def test_config_write_failure_preserves_original_file(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "settings-test.json"
            path.write_text("{}", encoding="utf-8")
            with patch.object(self.owner, "read_runtime_config", return_value=(path, {})):
                _, error = self.owner.apply_config_updates({"unsupported": object()})
            self.assertEqual(error, "TypeError")
            self.assertEqual(path.read_text(), "{}")
            self.assertEqual(list(Path(directory).iterdir()), [path])

    async def test_local_restart_can_skip_git_and_handle_cancelled_hook(self):
        self.hook.side_effect = asyncio.CancelledError()
        await self.owner.restart.callback(self.ctx, mode="local")
        self.checkout.plan.assert_not_called()
        self.checkout.advance.assert_not_called()
        self.assertIn("CancelledError", self.status())
        self.close.assert_awaited_once()

    async def test_restart_launches_configured_command_after_checkout_and_hooks(self):
        events = []
        self.checkout.advance.side_effect = lambda plan: events.append("checkout")
        self.hook.side_effect = lambda: events.append("hook")
        self.launch.side_effect = lambda *args, **kwargs: events.append("launch")
        self.close.side_effect = lambda: events.append("close")
        with patch.object(self.owner, "config", return_value="custom-restart") as config:
            await self.owner.restart.callback(self.ctx)
        config.assert_called_once_with("restart_command")
        self.assertEqual(events, ["checkout", "hook", "launch", "close"])
        self.assertEqual(self.launch.call_args.args[0], "custom-restart")
        self.assertEqual(self.launch.call_args.kwargs["cwd"], self.owner.REPO_ROOT)
        self.assertTrue(self.launch.call_args.kwargs["shell"])
        self.assertFalse(self.owner.on_close_tasks)

    async def test_automatic_cold_update_uses_default_restart_command(self):
        self.checkout.plan.return_value = updates.UpdatePlan("main", "aaa", "bbb", cold_reason="core")
        with patch.object(self.owner, "config", return_value="python all.py"):
            await self.owner.update.callback(self.ctx)
        self.launch.assert_called_once()
        self.assertEqual(self.launch.call_args.args[0], [sys.executable, "all.py"])
        self.assertEqual(self.launch.call_args.kwargs["cwd"], self.owner.REPO_ROOT / "discord")
        self.assertFalse(self.launch.call_args.kwargs["shell"])
        self.hook.assert_awaited_once()
        self.close.assert_awaited_once()

    async def test_forced_cold_update_reports_launch_error_before_disconnect(self):
        self.launch.side_effect = OSError("internal detail")
        with patch.object(self.owner, "config", return_value=["restart-bot"]):
            await self.owner.update.callback(self.ctx, mode="cold")
        self.launch.assert_called_once()
        self.assertFalse(self.launch.call_args.kwargs["shell"])
        self.assertIn("無法啟動重啟指令", self.status())
        self.assertNotIn("internal detail", self.status())
        self.close.assert_not_awaited()

    async def test_missing_command_requests_manual_start(self):
        await self.owner.restart.callback(self.ctx, mode="local")
        self.launch.assert_not_called()
        self.assertIn("手動啟動", self.status())
        self.close.assert_awaited_once()

    async def test_shutdown_and_update_are_mutually_exclusive(self):
        async with self.owner._maintenance_lock:
            await self.owner.shutdown.callback(self.ctx)
            await self.owner.update.callback(self.ctx)
        self.checkout.plan.assert_not_called()
        self.close.assert_not_awaited()
        with patch.object(self.owner, "config", return_value="python all.py"):
            await self.owner.shutdown.callback(self.ctx)
        self.launch.assert_not_called()
        self.close.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
