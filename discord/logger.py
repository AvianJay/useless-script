import discord
from discord.ext import commands
from discord import app_commands
from globalenv import config, bot, start_bot, modules, get_server_config, set_server_config, add_app_command_error_handler
import i18n
from i18n import t
import asyncio
import logging
import traceback
from datetime import datetime, timezone, timedelta
import os
import sys
from pathlib import Path
from expiring_dict import ExpiringDict
import random

# Track pending log tasks for graceful shutdown
_pending_log_tasks: set = set()
_shutting_down = False
_webhook_bridge_installed = False
_ui_error_bridge_installed = False
_webhook_cache = {}
_pending_discord_batches = {}
_pending_discord_batch_task = None

DISCORD_LOG_BATCH_DELAY = 1.0
DISCORD_LOG_BATCH_SIZE = 10
DISCORD_LOG_CHAR_LIMIT = 6000
_daily_handler = None
_daily_loggers = set()
DEBUG_MODE = "--debug" in sys.argv
LOGGER_LEVEL = logging.DEBUG if DEBUG_MODE else logging.INFO


def _should_send_level_to_discord(level: int) -> bool:
    return DEBUG_MODE or level != logging.DEBUG

def cleanup_old_logs(days=7):
    """清理超過指定天數的舊日誌檔案"""
    logs_dir = Path("logs")
    if not logs_dir.exists():
        logs_dir.mkdir(parents=True)
        return
    
    cutoff_date = datetime.now() - timedelta(days=days)
    deleted_count = 0
    
    for log_file in logs_dir.glob("bot-*.log"):
        try:
            # 獲取檔案的修改時間
            file_time = datetime.fromtimestamp(log_file.stat().st_mtime)
            if file_time < cutoff_date:
                log_file.unlink()
                deleted_count += 1
                print(f"[Logger] Deleted old log: {log_file.name}")
        except Exception as e:
            print(f"[Logger] Failed to delete log file {log_file.name}: {e}")

    if deleted_count > 0:
        print(f"[Logger] Deleted {deleted_count} old log file(s)")


def _unique_guild_ids(*guild_ids):
    unique_ids = []
    for guild_id in guild_ids:
        if not guild_id:
            continue
        if guild_id not in unique_ids:
            unique_ids.append(guild_id)
    return unique_ids


def _get_cached_sync_webhook(webhook_url: str | None):
    if not webhook_url:
        return None

    webhook = _webhook_cache.get(webhook_url)
    if webhook:
        return webhook

    try:
        webhook = discord.SyncWebhook.from_url(webhook_url)
    except Exception:
        return None

    _webhook_cache[webhook_url] = webhook
    return webhook


def _load_stored_sync_webhook(*storage_guild_ids, config_key: str = "log_webhook_url"):
    for guild_id in _unique_guild_ids(*storage_guild_ids):
        webhook_url = get_server_config(guild_id, config_key)
        webhook = _get_cached_sync_webhook(webhook_url)
        if webhook:
            return webhook, webhook_url
    return None, None


def _remember_webhook_url(webhook_url: str, *storage_guild_ids, config_key: str = "log_webhook_url"):
    for guild_id in _unique_guild_ids(*storage_guild_ids):
        set_server_config(guild_id, config_key, webhook_url)


def _forget_webhook_url(webhook_url: str | None, *storage_guild_ids, config_key: str = "log_webhook_url"):
    if webhook_url:
        _webhook_cache.pop(webhook_url, None)

    for guild_id in _unique_guild_ids(*storage_guild_ids):
        if get_server_config(guild_id, config_key) == webhook_url:
            set_server_config(guild_id, config_key, None)


def _daily_logger(module_name: str):
    """Rotate the shared file at local midnight without closing unrelated handlers."""
    global _daily_handler
    path = Path("logs") / f"bot-{datetime.now():%Y-%m-%d}.log"
    if _daily_handler is None or Path(_daily_handler.baseFilename).name != path.name:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(path, encoding="utf-8")
        handler.setLevel(LOGGER_LEVEL)
        handler.setFormatter(logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s"))
        if _daily_handler is not None:
            for previous in _daily_loggers:
                previous.removeHandler(_daily_handler)
                previous.addHandler(handler)
            _daily_handler.close()
        _daily_handler = handler
    target = logging.getLogger(module_name)
    if target not in _daily_loggers:
        target.setLevel(LOGGER_LEVEL)
        target.addHandler(_daily_handler)
        target.propagate = False
        _daily_loggers.add(target)
    return target


def _log_batches(embeds):
    """Preserve long descriptions while respecting both embed and message limits."""
    batch, size = [], 0
    for embed in embeds:
        text = embed.description or ""
        capacity = min(4096, DISCORD_LOG_CHAR_LIMIT - (len(embed) - len(text)))
        if capacity <= 0:
            # Not produced by _build_log_embed; don't lose the rest of the batch.
            continue
        for offset in range(0, max(len(text), 1), capacity):
            part = embed
            if len(text) > capacity:
                part = embed.copy()
                part.description = text[offset:offset + capacity]
            if batch and (len(batch) >= DISCORD_LOG_BATCH_SIZE or size + len(part) > DISCORD_LOG_CHAR_LIMIT):
                yield batch
                batch, size = [], 0
            batch.append(part)
            size += len(part)
    if batch:
        yield batch


def _build_log_embed(message: str, level: int, module_name: str, user: discord.User = None, guild: discord.Guild = None):
    color = 0x00ff00 if level == logging.INFO else 0xffff00 if level == logging.WARNING else 0xff0000 if level == logging.ERROR else 0x0000ff
    embed = discord.Embed(title=module_name[:256], description=message, color=color)
    embed.timestamp = datetime.now(timezone.utc)
    # 欄位名以「該 guild 的語言」渲染——log embed 也會送到 guild 的日誌頻道，
    # 主要讀者是該伺服器的管理員
    embed_locale = i18n.resolve_locale(guild_id=guild.id) if guild else i18n.SOURCE_LOCALE
    if user:
        embed.add_field(name=t("logger.field.user_id", locale=embed_locale),
                        value=user.id, inline=False)
        to_show_name = f"{user.display_name} ({user.name})" if user.display_name != user.name else user.name
        embed.set_author(name=to_show_name, icon_url=user.display_avatar.url if user.display_avatar else None)
    if guild:
        embed.add_field(name=t("logger.field.guild_id", locale=embed_locale),
                        value=guild.id, inline=False)
        embed.set_footer(text=guild.name if guild.name else guild.id, icon_url=guild.icon.url if guild.icon else None)
    return embed


def _create_webhook_send_kwargs(*, embed=None, embeds=None):
    send_kwargs = {
        "username": bot.user.name if bot.user else "Logger",
    }
    if embed is not None:
        send_kwargs["embed"] = embed
    if embeds is not None:
        send_kwargs["embeds"] = embeds
    if bot.user:
        send_kwargs["avatar_url"] = bot.user.default_avatar.url
    return send_kwargs


async def _resolve_sync_webhook(channel_id: int | None, *storage_guild_ids, config_key: str = "log_webhook_url"):
    candidate_guild_ids = _unique_guild_ids(*storage_guild_ids)

    webhook, webhook_url = _load_stored_sync_webhook(*candidate_guild_ids, config_key=config_key)
    if webhook:
        return webhook, webhook_url, tuple(candidate_guild_ids)

    if not channel_id:
        return None, None, tuple(candidate_guild_ids)

    channel = bot.get_channel(channel_id)
    if not channel and not bot.is_ready():
        try:
            await asyncio.wait_for(bot.wait_until_ready(), timeout=15.0)
        except (Exception, asyncio.TimeoutError, asyncio.CancelledError):
            return None, None, tuple(candidate_guild_ids)
        channel = bot.get_channel(channel_id)

    candidate_guild_ids = _unique_guild_ids(
        *candidate_guild_ids,
        channel.guild.id if channel and getattr(channel, "guild", None) else None,
    )

    webhook, webhook_url = _load_stored_sync_webhook(*candidate_guild_ids, config_key=config_key)
    if webhook:
        return webhook, webhook_url, tuple(candidate_guild_ids)

    if not channel or not hasattr(channel, "create_webhook"):
        return None, None, tuple(candidate_guild_ids)

    try:
        create_kwargs = {"name": bot.user.name if bot.user else "Logger"}
        if bot.user:
            create_kwargs["avatar"] = await bot.user.default_avatar.read()
        webhook = await channel.create_webhook(**create_kwargs)
        webhook_url = webhook.url
        _remember_webhook_url(webhook_url, *candidate_guild_ids, config_key=config_key)
        return discord.SyncWebhook.from_url(webhook_url), webhook_url, tuple(candidate_guild_ids)
    except discord.HTTPException as e:
        if e.code != 30007:  # Maximum number of webhooks reached
            raise

    webhooks = await channel.webhooks()
    for existing_webhook in webhooks:
        existing_url = getattr(existing_webhook, "url", None)
        candidate = _get_cached_sync_webhook(existing_url)
        if candidate:
            _remember_webhook_url(existing_url, *candidate_guild_ids, config_key=config_key)
            return candidate, existing_url, tuple(candidate_guild_ids)

    if webhooks:
        existing_url = getattr(webhooks[0], "url", None)
        if existing_url:
            _remember_webhook_url(existing_url, *candidate_guild_ids, config_key=config_key)
            return discord.SyncWebhook.from_url(existing_url), existing_url, tuple(candidate_guild_ids)

    return None, None, tuple(candidate_guild_ids)


async def _send_log_embeds(channel_id: int | None, embeds: list[discord.Embed], *storage_guild_ids, config_key: str = "log_webhook_url"):
    if not channel_id:
        return False

    candidate_guild_ids = tuple(_unique_guild_ids(*storage_guild_ids))
    webhook, webhook_url = _load_stored_sync_webhook(*candidate_guild_ids, config_key=config_key)
    if not webhook:
        webhook, webhook_url, candidate_guild_ids = await _resolve_sync_webhook(channel_id, *candidate_guild_ids, config_key=config_key)
    if not webhook:
        return False

    for chunk in _log_batches(embeds):
        try:
            await asyncio.to_thread(webhook.send, **_create_webhook_send_kwargs(embeds=chunk))
        except (discord.NotFound, discord.Forbidden):
            _forget_webhook_url(webhook_url, *candidate_guild_ids, config_key=config_key)
            webhook, webhook_url, candidate_guild_ids = await _resolve_sync_webhook(channel_id, *candidate_guild_ids, config_key=config_key)
            if not webhook:
                return False
            await asyncio.to_thread(webhook.send, **_create_webhook_send_kwargs(embeds=chunk))
    return True


def _send_log_embed_now(channel_id: int | None, embed: discord.Embed, *storage_guild_ids, config_key: str = "log_webhook_url"):
    return _send_log_embeds_now(channel_id, [embed], *storage_guild_ids, config_key=config_key)


def _send_log_embeds_now(channel_id: int | None, embeds: list[discord.Embed], *storage_guild_ids, config_key: str = "log_webhook_url"):
    if not channel_id:
        return False

    webhook, _ = _load_stored_sync_webhook(*storage_guild_ids, config_key=config_key)
    if not webhook:
        return False

    for chunk in _log_batches(embeds):
        webhook.send(**_create_webhook_send_kwargs(embeds=chunk))
    return True


def _track_log_task(task: asyncio.Task):
    _pending_log_tasks.add(task)
    task.add_done_callback(_pending_log_tasks.discard)


async def _flush_discord_batches():
    global _pending_discord_batches
    if not _pending_discord_batches:
        return

    batches = _pending_discord_batches
    _pending_discord_batches = {}

    for (channel_id, storage_guild_ids, config_key), embeds in batches.items():
        try:
            await _send_log_embeds(channel_id, embeds, *storage_guild_ids, config_key=config_key)
        except Exception as e:
            print(f"[!] Error flushing Discord log batch: {e}")
            traceback.print_exc()


async def _discord_batch_worker():
    global _pending_discord_batch_task
    try:
        while _pending_discord_batches:
            if not _shutting_down:
                await asyncio.sleep(DISCORD_LOG_BATCH_DELAY)
            await _flush_discord_batches()
    finally:
        _pending_discord_batch_task = None
        if _pending_discord_batches and not _shutting_down:
            loop = asyncio.get_running_loop()
            _pending_discord_batch_task = loop.create_task(_discord_batch_worker())
            _track_log_task(_pending_discord_batch_task)


def _queue_discord_embed(channel_id: int | None, embed: discord.Embed, *storage_guild_ids, config_key: str = "log_webhook_url"):
    global _pending_discord_batch_task
    if not channel_id:
        return

    destination_key = (channel_id, tuple(_unique_guild_ids(*storage_guild_ids)), config_key)
    _pending_discord_batches.setdefault(destination_key, []).append(embed)

    if _pending_discord_batch_task and not _pending_discord_batch_task.done():
        return

    loop = asyncio.get_running_loop()
    _pending_discord_batch_task = loop.create_task(_discord_batch_worker())
    _track_log_task(_pending_discord_batch_task)


def _queue_startup_discord_embed(channel_id: int | None, embed: discord.Embed, *storage_guild_ids, config_key: str = "log_webhook_url"):
    if not channel_id:
        return

    destination_key = (channel_id, tuple(_unique_guild_ids(*storage_guild_ids)), config_key)
    batch = _pending_discord_batches.setdefault(destination_key, [])
    batch.append(embed)

    if len(batch) < DISCORD_LOG_BATCH_SIZE:
        return

    if _send_log_embeds_now(channel_id, batch, *storage_guild_ids, config_key=config_key):
        _pending_discord_batches.pop(destination_key, None)


def _unwrap_app_command_error(error: app_commands.AppCommandError):
    return getattr(error, "original", error)


def _format_exception_trace(error: BaseException):
    return ''.join(traceback.format_exception(type(error), error, error.__traceback__)).strip()


def _format_interaction_context(interaction: discord.Interaction):
    details = []

    interaction_type = getattr(getattr(interaction, "type", None), "name", None)
    if interaction_type:
        details.append(f"Interaction type: {interaction_type}")

    command = getattr(interaction, "command", None)
    if command:
        if isinstance(command, app_commands.ContextMenu):
            details.append(f"Command: {command.qualified_name} ({command.type.name})")
        else:
            details.append(f"Command: /{command.qualified_name}")
    elif isinstance(getattr(interaction, "data", None), dict):
        interaction_name = interaction.data.get("name")
        if interaction_name:
            details.append(f"Interaction name: {interaction_name}")

    if interaction.channel:
        channel_name = getattr(interaction.channel, "name", type(interaction.channel).__name__)
        details.append(f"Channel: {channel_name} ({interaction.channel.id})")

    if hasattr(interaction, "namespace") and interaction.namespace:
        params = []
        for key, value in interaction.namespace.__dict__.items():
            if key.startswith('_'):
                continue
            params.append(f"{key}={value}")
        if params:
            details.append(f"Params: {', '.join(params)}")

    return "\n".join(details)


def _extract_user_and_guild(*context_objects):
    for obj in context_objects:
        if isinstance(obj, discord.Interaction):
            return obj.user, obj.guild
        if isinstance(obj, commands.Context):
            return obj.author, obj.guild
        if isinstance(obj, discord.Message):
            return obj.author, obj.guild
    return None, None


def _log_interaction_exception(title: str, interaction: discord.Interaction, error: BaseException, *, item=None):
    details = _format_interaction_context(interaction)
    if item is not None:
        item_name = getattr(item, "custom_id", None) or getattr(item, "label", None) or getattr(item, "placeholder", None)
        item_summary = item.__class__.__name__ if not item_name else f"{item.__class__.__name__} ({item_name})"
        details = f"{details}\nComponent: {item_summary}" if details else f"Component: {item_summary}"

    trace_text = _format_exception_trace(error)
    message = (
        f"{title}\n"
        f"{details}\n"
        f"Error type: {type(error).__name__}\n"
        f"Error message: {error}\n"
        f"Traceback:\n{trace_text}"
    ).strip()

    log(
        message,
        module_name="Logger",
        level=logging.ERROR,
        user=interaction.user,
        guild=interaction.guild,
    )

async def _log(*messages, level = logging.INFO, module_name: str = "General", user: discord.User = None, guild: discord.Guild = None, echo_console: bool = True):
    global _shutting_down
    
    logger = _daily_logger(module_name)

    message = ' '.join(str(m) for m in messages)
    if level == logging.INFO:
        logger.info(message)
    elif level == logging.WARNING:
        logger.warning(message)
    elif level == logging.ERROR:
        logger.error(message)
    elif level == logging.DEBUG:
        logger.debug(message)
    else:
        logger.log(level, message)

    # Also print to console
    if echo_console:
        print(f"[{module_name}] {message}", f"guild={guild.id}" if guild else "", f"user={user.id}" if user else "")
    
    # 如果正在關閉，不要嘗試發送到 Discord
    if _shutting_down or bot.is_closed():
        return
    if not _should_send_level_to_discord(level):
        return

    try:
        _route_log(_queue_discord_embed, message, level, module_name, user, guild)
    except Exception as e:
        print(f"[!] Discord log routing failed: {type(e).__name__}")


def _route_log(queue, message, level, module_name, user, guild):
    global_channel = config("log_channel_id", None)
    guild_channel = get_server_config(guild.id, "log_channel_id") if guild else None
    if not (global_channel or guild_channel):
        return
    embed = _build_log_embed(message, level, module_name, user=user, guild=guild)
    if global_channel:
        queue(global_channel, embed, config("backend_guild_id", 0))
    if guild_channel and guild_channel != global_channel:
        queue(guild_channel, embed.copy(), guild.id)

def log(*messages, level = logging.INFO, module_name: str = "General", user: discord.User = None, guild: discord.Guild = None):
    global _shutting_down
    if "logger" not in modules:
        return
    # 關閉時只同步輸出到 console，不建立新的 async task
    if _shutting_down:
        message = ' '.join(str(m) for m in messages)
        print(f"[{module_name}] {message}", f"guild={guild.id}" if guild else "", f"user={user.id}" if user else "")
        return
    try:
        loop = asyncio.get_running_loop()
        task = loop.create_task(_log(*messages, level=level, module_name=module_name, user=user, guild=guild))
        _track_log_task(task)
    except RuntimeError:
        # No running loop, just print to console
        message = ' '.join(str(m) for m in messages)
        print(f"[{module_name}] {message}", f"guild={guild.id}" if guild else "", f"user={user.id}" if user else "")
        if _shutting_down or bot.is_closed():
            return
        if not _should_send_level_to_discord(level):
            return

        try:
            _route_log(_queue_startup_discord_embed, message, level, module_name, user, guild)
        except Exception as e:
            print(f"[!] Error sending startup log message to Discord channel: {e}")
            traceback.print_exc()


def _enqueue_webhook_log_from_record(record: logging.LogRecord):
    if _shutting_down or "logger" not in modules:
        return
    if not _should_send_level_to_discord(record.levelno):
        return

    if getattr(record, "_skip_webhook_bridge", False):
        return

    try:
        message = record.getMessage()
    except Exception:
        message = str(record.msg)

    if record.exc_info:
        exc_text = ''.join(traceback.format_exception(*record.exc_info)).strip()
        if exc_text:
            message = f"{message}\n{exc_text}" if message else exc_text
    elif record.stack_info:
        message = f"{message}\n{record.stack_info}" if message else record.stack_info

    module_name = record.name or "General"

    try:
        loop = asyncio.get_running_loop()
        task = loop.create_task(_log(message, level=record.levelno, module_name=module_name, echo_console=False))
        _track_log_task(task)
    except RuntimeError:
        print(f"[{module_name}] {message}")


class WebhookBridgeHandler(logging.Handler):
    def emit(self, record: logging.LogRecord):
        if record.name.startswith("General") and getattr(record, "_skip_webhook_bridge", False):
            return
        _enqueue_webhook_log_from_record(record)


def install_webhook_bridge():
    global _webhook_bridge_installed
    if _webhook_bridge_installed:
        return

    root_logger = logging.getLogger()
    for handler in root_logger.handlers:
        if isinstance(handler, WebhookBridgeHandler):
            _webhook_bridge_installed = True
            return

    bridge_handler = WebhookBridgeHandler(level=LOGGER_LEVEL)
    root_logger.addHandler(bridge_handler)
    _webhook_bridge_installed = True


def install_ui_error_bridge():
    global _ui_error_bridge_installed
    if _ui_error_bridge_installed:
        return

    async def _view_on_error(self, interaction: discord.Interaction, error: Exception, item):
        _log_interaction_exception("UI component error", interaction, error, item=item)

    async def _modal_on_error(self, interaction: discord.Interaction, error: Exception):
        _log_interaction_exception("Modal interaction error", interaction, error)

    discord.ui.View.on_error = _view_on_error
    discord.ui.Modal.on_error = _modal_on_error
    _ui_error_bridge_installed = True


async def flush_logs():
    """等待所有待處理的 log 任務完成"""
    global _shutting_down
    _shutting_down = True
    await _flush_discord_batches()
    if _pending_log_tasks:
        # 給每個任務最多 2 秒完成
        try:
            await asyncio.wait_for(
                asyncio.gather(*_pending_log_tasks, return_exceptions=True),
                timeout=2.0
            )
        except asyncio.TimeoutError:
            # 取消還沒完成的任務
            for task in _pending_log_tasks:
                task.cancel()
        _pending_log_tasks.clear()

@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
@app_commands.allowed_installs(guilds=True, users=False)
@app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
class LoggerCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        # 設置應用程式指令錯誤處理
        add_app_command_error_handler(self.on_app_command_error)
        # 清理舊日誌檔案
        cleanup_old_logs(days=7)
        self.error_user_cache = ExpiringDict(ttl=60)  # 用於記錄已經提示過錯誤的用戶，避免重複提示
        self.dm_message_log_cache = ExpiringDict(ttl=30)  # 用於避免短時間內重複記錄相同私訊

    @app_commands.default_permissions(manage_guild=True, manage_webhooks=True)
    @app_commands.allowed_installs(guilds=True, users=False)
    @app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
    @app_commands.command(
        name=app_commands.locale_str("set-log-channel", i18n_key="cmd.logger.set_log_channel.name"),
        description=app_commands.locale_str(
            "Set the log channel (logs are not sent to a channel if unset)",
            i18n_key="cmd.logger.set_log_channel.desc"))
    @app_commands.describe(
        channel=app_commands.locale_str(
            "The log channel", i18n_key="cmd.logger.set_log_channel.param.channel"))
    async def set_log_channel(self, interaction: discord.Interaction, channel: discord.TextChannel = None):
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild.id
        set_server_config(guild_id, "log_channel_id", channel.id if channel else None)
        if channel:
            await interaction.followup.send(
                t("logger.msg.log_channel_set", channel=channel.mention), ephemeral=True)
        else:
            await interaction.followup.send(
                t("logger.msg.log_channel_cleared"), ephemeral=True)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author == self.bot.user:
            return
        # only log dm messages
        if isinstance(message.channel, discord.DMChannel):
            # get channel recipient (the other user in the DM)
            recipient = message.channel.recipients[0] if message.channel.recipients else None
            content = message.content or ""
            if message.attachments:
                content += " [attachments: " + ", ".join(attachment.filename for attachment in message.attachments) + "]"
            if message.embeds:
                content += " [embeds]"
            if message.stickers:
                content += " [stickers]"
            if message.components:
                content += " [components]"
            message_cache_key = (message.channel.id, content)
            if message_cache_key in self.dm_message_log_cache:
                return
            self.dm_message_log_cache[message_cache_key] = True
            log(f"DM received from {message.author}: {content}", module_name="Logger", level=logging.INFO, user=recipient)

    @commands.Cog.listener()
    async def on_command(self, ctx):
        log(f"Command triggered: {ctx.command} by {ctx.author}", module_name="Logger", level=logging.INFO, user=ctx.author, guild=ctx.guild)

    @commands.Cog.listener()
    async def on_command_error(self, ctx, error):
        # 未知指令：忽略
        if isinstance(error, commands.CommandNotFound):
            return

        # text command 的 listener 不在 choke point 內，需顯式開 scope
        # （使用者語言 > 伺服器語言 > last_locale）
        async with i18n.guild_scope(ctx.guild.id if ctx.guild else None,
                                    user_id=ctx.author.id):
            if isinstance(error, commands.MissingPermissions):
                missing = ', '.join(error.missing_permissions)
                if ctx.author.id not in self.error_user_cache:
                    message = t("logger.err.missing_permissions", missing=missing)
                    if ctx.author.id in config('owners'):
                        message += "\n" + t("logger.err.owner_permission_joke")
                    await ctx.send(message, allowed_mentions=discord.AllowedMentions.none())
                    self.error_user_cache[ctx.author.id] = True
                log(f"Command {ctx.command} by {ctx.author} missing permissions: {missing}", module_name="Logger", level=logging.WARNING, user=ctx.author, guild=ctx.guild)
                return

            if isinstance(error, commands.BotMissingPermissions):
                missing = ', '.join(error.missing_permissions)
                if ctx.author.id not in self.error_user_cache:
                    await ctx.send(t("logger.err.bot_missing_permissions", missing=missing), allowed_mentions=discord.AllowedMentions.none())
                    self.error_user_cache[ctx.author.id] = True
                log(f"Command {ctx.command} bot missing permissions: {missing}", module_name="Logger", level=logging.WARNING, user=ctx.author, guild=ctx.guild)
                return

            if isinstance(error, commands.CommandOnCooldown):
                # CommandOnCooldown 不是 CheckFailure，不接的話會掉到最後的泛用錯誤訊息
                if ctx.author.id not in self.error_user_cache:
                    await ctx.send(t("logger.err.cooldown", seconds=f"{error.retry_after:.1f}"), allowed_mentions=discord.AllowedMentions.none())
                    self.error_user_cache[ctx.author.id] = True
                log(f"Command {ctx.command} by {ctx.author} is on cooldown: {error.retry_after:.1f}s", module_name="Logger", level=logging.INFO, user=ctx.author, guild=ctx.guild)
                return

            if isinstance(error, commands.CheckFailure):
                if ctx.author.id not in self.error_user_cache:
                    variant = random.randrange(5)
                    await ctx.send(i18n.t_enum("logger.err.checkfail", str(variant)), allowed_mentions=discord.AllowedMentions.none())
                    self.error_user_cache[ctx.author.id] = True
                log(f"Command {ctx.command} by {ctx.author} failed a check: {error}", module_name="Logger", level=logging.WARNING, user=ctx.author, guild=ctx.guild)
                return

            if ctx.author.id not in self.error_user_cache:
                await ctx.send(t("logger.err.command_error"), allowed_mentions=discord.AllowedMentions.none())
                self.error_user_cache[ctx.author.id] = True
            log(f"Command {ctx.command} by {ctx.author} raised an error: {error}", module_name="Logger", level=logging.ERROR, user=ctx.author, guild=ctx.guild)

    @commands.Cog.listener()
    async def on_guild_join(self, guild):
        log(f"Joined guild: {guild.name} (ID: {guild.id})", module_name="Logger", level=logging.INFO)

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        log(f"Left guild: {guild.name} (ID: {guild.id})", module_name="Logger", level=logging.INFO)

    @commands.Cog.listener()
    async def on_app_command_completion(self, interaction: discord.Interaction, application_command: discord.app_commands.Command):
        # 收集詳細資訊
        details = []
        
        # 基本指令資訊
        if isinstance(application_command, discord.app_commands.ContextMenu):
            details.append(f"Type: context menu ({application_command.type.name})")
            details.append(f"Name: {application_command.qualified_name}")
        else:
            details.append("Type: slash command")
            details.append(f"Name: /{application_command.qualified_name}")

        # 指令參數
        if hasattr(interaction, 'namespace') and interaction.namespace:
            params = []
            for key, value in interaction.namespace.__dict__.items():
                if not key.startswith('_'):
                    # 格式化參數值
                    if isinstance(value, (discord.User, discord.Member)):
                        params.append(f"{key}=@{value.name} ({value.id})")
                    elif isinstance(value, (discord.TextChannel, discord.VoiceChannel, discord.Thread)):
                        params.append(f"{key}=#{value.name} ({value.id})")
                    elif isinstance(value, discord.Role):
                        params.append(f"{key}=@{value.name} ({value.id})")
                    else:
                        params.append(f"{key}={value}")
            if params:
                details.append(f"Params: {', '.join(params)}")

        # 頻道資訊
        if interaction.channel:
            channel_type = type(interaction.channel).__name__
            if hasattr(interaction.channel, 'name'):
                details.append(f"Channel: #{interaction.channel.name} ({channel_type}, ID: {interaction.channel.id})")
            else:
                details.append(f"Channel: {channel_type} (ID: {interaction.channel.id})")

        # 組合所有詳細資訊
        log_message = "App command completed\n" + "\n".join(details)
        
        log(log_message, module_name="Logger", level=logging.INFO, user=interaction.user, guild=interaction.guild)

    async def on_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        """處理應用程式指令錯誤"""
        original_error = _unwrap_app_command_error(error)
        _log_interaction_exception("App command error", interaction, original_error)

        # 向用戶顯示友善的錯誤訊息（error dispatch 與指令同 task，
        # tree choke point 設定的 locale 仍然有效）
        if isinstance(error, app_commands.MissingPermissions):
            missing = ', '.join(error.missing_permissions)
            error_message = t("logger.err.missing_permissions", missing=missing)
        elif isinstance(error, app_commands.BotMissingPermissions):
            missing = ', '.join(error.missing_permissions)
            error_message = t("logger.err.bot_missing_permissions", missing=missing)
        elif isinstance(error, app_commands.CommandOnCooldown):
            error_message = t("logger.err.cooldown", seconds=f"{error.retry_after:.1f}")
        elif isinstance(error, app_commands.CheckFailure):
            error_message = t("logger.err.check_failure")
        else:
            error_message = t("logger.err.generic", error=str(original_error))

        try:
            if interaction.response.is_done():
                await interaction.followup.send(error_message, ephemeral=True)
            else:
                await interaction.response.send_message(error_message, ephemeral=True)
        except Exception as e:
            # 如果無法發送錯誤訊息，至少記錄下來
            log(
                f"Failed to send error message to user: {e}\nOriginal error: {original_error}",
                module_name="Logger",
                level=logging.ERROR,
                user=interaction.user,
                guild=interaction.guild,
            )

    # @commands.Cog.listener()
    # async def on_ready(self):
    #     log("機器人已準備就緒。", module_name="Logger", level=logging.INFO)
        
    @commands.Cog.listener()
    async def on_error(self, event_method, *args, **kwargs):
        user, guild = _extract_user_and_guild(*args, *kwargs.values())
        log(
            f"Error in event {event_method}.\nTraceback:\n{traceback.format_exc().strip()}",
            module_name="Logger",
            level=logging.ERROR,
            user=user,
            guild=guild,
        )

if "logger" in modules:
    install_webhook_bridge()
    install_ui_error_bridge()
    asyncio.run(bot.add_cog(LoggerCog(bot)))

if __name__ == "__main__":
    start_bot()
