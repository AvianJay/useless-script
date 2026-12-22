"""Owner-triggered updates. Git operations run in a worker; Cogs stay on the bot loop."""

import ast
import asyncio
import importlib
import importlib.util
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path


# Only independent extensions with no import-time registrations, persistent
# views, workers, or consumers holding references to the old module.
HOT_EXTENSIONS = frozenset({"AutoPublish", "Bazi", "BotCustomizer", "FakeUser", "StickyRole"})


class UpdateError(Exception):
    """Only sanitized, owner-facing messages; never relay Git stderr or source."""


@dataclass(frozen=True)
class UpdatePlan:
    branch: str
    base: str
    target: str
    extensions: tuple[str, ...] = ()
    cold_reason: str = ""
    release: str | None = None


def _interface(tree):
    # Command decorators, signatures, docstrings, imports, setup and lifecycle
    # must stay identical. In particular hot updates never need a tree.sync().
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name not in {
            "setup", "teardown", "__init__", "__new__", "cog_load", "cog_unload",
        }:
            node.body = node.body[:1] if ast.get_docstring(node, clean=False) is not None else []
    return ast.dump(tree)


def _without_version(tree):
    for node in tree.body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "version"
                and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)):
            version = node.value.value
            node.value.value = ""
            return ast.dump(tree), version
    return None, None


# i18n: skip-start (owner-only status, same policy as OwnerTools)
class GitCheckout:
    def __init__(self, root: Path):
        self.root = root

    def _git(self, *args):
        try:
            result = subprocess.run(
                ["git", *args], cwd=self.root, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=90,
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "Never"},
            )
        except (OSError, subprocess.TimeoutExpired):
            raise UpdateError(f"git {args[0]} 無法執行或逾時。") from None
        if result.returncode:
            raise UpdateError(f"git {args[0]} 失敗，請檢查 Git 分支、上游與工作目錄。")
        if args[0] == "show":
            try:
                return result.stdout.decode("utf-8-sig")
            except UnicodeDecodeError:
                raise UpdateError("更新中的 Python 程式碼不是有效的 UTF-8。") from None
        return result.stdout.decode("utf-8", "replace")

    def _head(self):
        return self._git("rev-parse", "--verify", "HEAD").strip()

    def _branch(self):
        return self._git("symbolic-ref", "--quiet", "HEAD").strip()

    def _check_checkout(self, branch, expected):
        if self._branch() != branch or self._head() != expected:
            raise UpdateError("分支或 HEAD 已變動，請重新檢查版本。")
        if self._git("status", "--porcelain", "--untracked-files=no"):
            raise UpdateError("有尚未提交的變更，拒絕覆寫工作目錄。")

    def source(self, revision, path):
        return self._git("show", f"{revision}:{path}")

    def plan(self, running_hash, loaded):
        branch, base = self._branch(), self._head()
        self._git("fetch", "--no-tags", "--no-recurse-submodules")
        target = self._git("rev-parse", "--verify", "@{upstream}^{commit}").strip()
        if base != target and self._git("merge-base", base, target).strip() != base:
            raise UpdateError("本機領先或與上游分歧，無法 fast-forward。")

        reason = "" if running_hash and base.startswith(running_hash) else "執行版本與 HEAD 不一致"
        extensions = []
        release = None
        fields = self._git(
            "diff", "--name-status", "-z", "--no-renames", base, target, "--", "discord/",
        ).split("\0")
        for status, path in zip(fields[::2], fields[1::2]):
            if path.startswith(("discord/docs/", "discord/tests/")) or (
                path.count("/") == 1 and path.startswith(("discord/README", "discord/changelog"))
                and path.endswith(".md")
            ):
                continue
            if status == "D" and path in {"discord/all.py", "discord/globalenv.py"}:
                raise UpdateError("新版已移除啟動所需的檔案，請手動部署。")
            if status not in ("A", "M") or path.count("/") != 1 or not path.endswith(".py"):
                reason = reason or "有刪除、改名或其他執行資源異動"
                continue
            module = Path(path).stem
            label = module if module.isidentifier() else "Python 模組"
            source = self.source(target, path)
            try:
                compile(source, path, "exec", dont_inherit=True)
                if status == "M" and module in HOT_EXTENSIONS and module in loaded:
                    if _interface(ast.parse(self.source(base, path))) == _interface(ast.parse(source)):
                        extensions.append(module)
                        continue
                elif status == "M" and module == "UtilCommands":
                    old_shape, _ = _without_version(ast.parse(self.source(base, path)))
                    new_shape, release = _without_version(ast.parse(source))
                    if release and old_shape == new_shape:
                        continue
            except (SyntaxError, ValueError) as exc:
                line = f"（第 {exc.lineno} 行）" if isinstance(exc, SyntaxError) and exc.lineno else ""
                raise UpdateError(f"{label} 語法檢查失敗{line}，未套用更新。") from None
            reason = reason or f"{label} 非可熱重載模組或介面已變動"
        return UpdatePlan(branch, base, target, tuple(extensions), reason, release)

    def advance(self, plan):
        self._check_checkout(plan.branch, plan.base)
        if plan.base != plan.target:
            # Never pull a moving upstream after reviewing a specific commit.
            try:
                self._git("merge", "--ff-only", "--no-autostash", "--no-overwrite-ignore", plan.target)
                self._check_checkout(plan.branch, plan.target)
            except UpdateError:
                # A timed-out merge may have already moved HEAD. Never reset an
                # unverified checkout (another process could have changed it).
                try:
                    self._check_checkout(plan.branch, plan.base)
                except UpdateError:
                    raise UpdateError(
                        f"無法確認更新後的工作目錄，請人工檢查 Git 與 Bot（原版本 {plan.base[:8]}）。"
                    ) from None
                raise

    def rollback(self, plan):
        if plan.base != plan.target:
            self._check_checkout(plan.branch, plan.target)
            self._git("reset", "--keep", plan.base)
            self._check_checkout(plan.branch, plan.base)


def _registrations(bot, extensions):
    cogs = {(cog.__module__, str(name)) for name, cog in bot.cogs.items() if cog.__module__ in extensions}
    if {module for module, _ in cogs} != set(extensions):
        raise UpdateError("找不到預期的 Cog。")
    listeners = sorted(
        (event, callback.__module__, callback.__qualname__)
        for event, callbacks in bot.extra_events.items()
        for callback in callbacks if getattr(callback, "__module__", None) in extensions
    )
    return (
        cogs, listeners,
        {cmd.qualified_name for cmd in bot.walk_commands()},
        {cmd.qualified_name for cmd in bot.tree.walk_commands()},
    )


def _invalidate(checkout, name):
    # Git can replace an equal-size file twice within one second (rollback).
    # Invalidate the actual bytecode as well as the import finder's cache.
    source = checkout.root / "discord" / f"{name}.py"
    Path(importlib.util.cache_from_source(str(source))).unlink(missing_ok=True)
    importlib.invalidate_caches()


async def _restore(bot, checkout, attempted, old_modules):
    failed = []
    for name in reversed(attempted):
        try:
            _invalidate(checkout, name)
            # discord.py normally already reinstated the failed extension.
            if name not in bot.extensions:
                await bot.load_extension(name)
            elif bot.extensions[name] is not old_modules[name]:
                await bot.reload_extension(name)
        except Exception:
            # One broken extension must not strand earlier successful reloads.
            failed.append(name)
    if failed:
        raise UpdateError("無法還原：" + ", ".join(failed))


async def _finish_critical(coroutine):
    """Keep the maintenance lock until a checkout change or recovery actually finishes."""
    task = asyncio.create_task(coroutine)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    task.result()  # Surface failures even when the caller was also cancelled.
    return cancelled


async def apply_hot(bot, checkout, plan):
    if plan.cold_reason:
        raise UpdateError(plan.cold_reason)
    if not bot.is_ready() or bot.is_closed():
        raise UpdateError("Bot 尚未就緒，暫不熱更新。")
    before = _registrations(bot, plan.extensions)
    old_modules = {name: bot.extensions[name] for name in plan.extensions}
    attempted = []
    stage = "套用更新"
    # A cancelled to_thread await does not stop Git. Only roll back a confirmed
    # advance; a precondition failure must never undo another process's changes.
    cancelled = await _finish_critical(asyncio.to_thread(checkout.advance, plan))
    try:
        if cancelled:
            raise asyncio.CancelledError
        for name in plan.extensions:
            stage = f"重載 {name}"
            attempted.append(name)
            _invalidate(checkout, name)
            await bot.reload_extension(name)
        stage = "健康檢查"
        if (not bot.is_ready() or bot.is_closed()
                or any(name not in bot.extensions or bot.extensions[name] is old for name, old in old_modules.items())
                or _registrations(bot, plan.extensions) != before):
            raise UpdateError("健康檢查失敗。")
    except (Exception, asyncio.CancelledError) as error:
        async def recover():
            await asyncio.to_thread(checkout.rollback, plan)
            await _restore(bot, checkout, attempted, old_modules)
            if _registrations(bot, plan.extensions) != before:
                raise UpdateError("還原後指令不符。")

        try:
            cancelled = await _finish_critical(recover())
        except (Exception, asyncio.CancelledError):
            raise UpdateError(
                f"{stage}失敗，回滾未完成！請人工檢查 Git 與 Bot（原版本 {plan.base[:8]}）。"
            ) from None
        if isinstance(error, asyncio.CancelledError):
            raise
        if cancelled:
            raise asyncio.CancelledError
        raise UpdateError(f"{stage}失敗，已回滾 Git 與受影響的 Cogs。") from None
# i18n: skip-end
