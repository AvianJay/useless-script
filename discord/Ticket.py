from globalenv import (
    bot, get_server_config, set_server_config, get_server_config_i18n,
    get_all_server_config_key, config, modules,
)
import i18n
from i18n import t
from logger import log
import discord
from discord import app_commands
from discord.ext import commands
import chat_exporter
import asyncio
import io
import re
import textwrap
import uuid
import logging
from datetime import datetime, timedelta, timezone

ACTIVE_TICKETS_KEY = "tickets_active"
COUNTER_KEY = "tickets_counter"
PANEL_MESSAGE_KEY = "ticket_panel_message"
TICKET_TYPES_KEY = "ticket_types"
TRANSCRIPT_MESSAGE_LIMIT = 2000
TRANSCRIPT_CACHE_TTL = 3600
TAIPEI_TIMEZONE = timezone(timedelta(hours=8))
MAX_TICKET_TYPES = 10
# Discord modal 限制
MODAL_TITLE_MAX = 45
MODAL_LABEL_MAX = 45
MODAL_PLACEHOLDER_MAX = 100
# 表單欄位字數：Discord TextInput 上限 4000；主題會整段放進 embed 欄位，受欄位值 1024 字限制
EMBED_FIELD_VALUE_MAX = 1024
SUBJECT_LENGTH_CEILING = EMBED_FIELD_VALUE_MAX
DETAIL_LENGTH_CEILING = 4000
SUBJECT_MAX_LENGTH_DEFAULT = 100
DETAIL_MAX_LENGTH_DEFAULT = 1000
TICKET_MODES = ("channel", "thread")
THREAD_AUTO_ARCHIVE_MINUTES = 10080  # Discord 允許的最長值（7 天）

BUTTON_STYLES = {
    "primary": discord.ButtonStyle.primary,
    "secondary": discord.ButtonStyle.secondary,
    "success": discord.ButtonStyle.success,
    "danger": discord.ButtonStyle.danger,
}

_guild_locks: dict[int, asyncio.Lock] = {}
_closing_channels: set[int] = set()


def _get_lock(guild_id: int) -> asyncio.Lock:
    lock = _guild_locks.get(guild_id)
    if lock is None:
        lock = asyncio.Lock()
        _guild_locks[guild_id] = lock
    return lock


# ============= Server config helpers =============

def get_active_tickets(guild_id: int) -> list:
    tickets = get_server_config(guild_id, ACTIVE_TICKETS_KEY, [])
    return tickets if isinstance(tickets, list) else []


def save_active_tickets(guild_id: int, tickets: list):
    set_server_config(guild_id, ACTIVE_TICKETS_KEY, tickets)


def find_ticket(guild_id: int, channel_id: int) -> dict | None:
    for entry in get_active_tickets(guild_id):
        if int(entry.get("channel_id", 0)) == channel_id:
            return entry
    return None


def resolve_ticket(guild_id: int, channel) -> dict | None:
    """Find the ticket entry for a channel; fall back to parsing the topic."""
    entry = find_ticket(guild_id, channel.id)
    if entry:
        return entry
    topic = getattr(channel, "topic", None) or ""
    # 新版機器格式優先；舊版中文格式為歷史資料的永久 fallback
    match = re.search(r"\[t:(\d+):(\d+)\]", topic)
    if not match:
        match = re.search(r"票口 #(\d+)｜開啟者: (\d+)", topic)  # i18n: skip (legacy topic reader)
    if match:
        return {
            "topic_fallback": True,
            "channel_id": channel.id,
            "owner_id": int(match.group(2)),
            "claimed_by": None,
            "subject": "",
            "opened_at": None,
            "number": int(match.group(1)),
            "message_id": None,
        }
    return None


# ============= Ticket types =============
# 類別為選填；未設定任何類別時面板顯示單一預設按鈕。
# 每個類別可覆寫分類/客服身分組/歡迎訊息，未覆寫的欄位使用全域設定。

def get_ticket_types(guild_id: int) -> list[dict]:
    types = get_server_config(guild_id, TICKET_TYPES_KEY, [])
    return [t for t in types if isinstance(t, dict) and t.get("id")] if isinstance(types, list) else []


def save_ticket_types(guild_id: int, types: list[dict]):
    set_server_config(guild_id, TICKET_TYPES_KEY, types)


def find_ticket_type(guild_id: int, type_id: str) -> dict | None:
    for t in get_ticket_types(guild_id):
        if t.get("id") == type_id:
            return t
    return None


def effective_category_id(guild_id: int, ticket_type: dict | None) -> int | None:
    if ticket_type and ticket_type.get("category_id"):
        return int(ticket_type["category_id"])
    value = get_server_config(guild_id, "ticket_category", None)
    return int(value) if value else None


def effective_staff_role_ids(guild_id: int, ticket_type: dict | None) -> list[int]:
    role_ids = get_staff_role_ids(guild_id)
    if ticket_type:
        for role_id in ticket_type.get("staff_roles") or []:
            try:
                role_id = int(role_id)
            except (TypeError, ValueError):
                continue
            if role_id not in role_ids:
                role_ids.append(role_id)
    return role_ids


def effective_welcome(guild_id: int, ticket_type: dict | None) -> str:
    if ticket_type and ticket_type.get("welcome_message"):
        return str(ticket_type["welcome_message"])
    # 歡迎訊息發在票口頻道（guild 共享），預設值以伺服器語言解析
    return str(get_server_config_i18n(
        guild_id, "ticket_welcome_message",
        "panel.ticket.ticket_welcome_message.default",
        locale=i18n.resolve_locale(guild_id=guild_id),
    ) or "")


def is_modal_enabled(guild_id: int) -> bool:
    return bool(get_server_config(guild_id, "ticket_modal_enabled", True))


def _config_int(guild_id: int, key: str, default: int) -> int:
    value = get_server_config(guild_id, key, default)
    try:
        return default if value is None or value == "" else int(value)
    except (TypeError, ValueError):
        return default


def get_modal_config(guild_id: int) -> dict:
    """開票表單設定；文字欄位空字串代表使用預設（由呼叫端以語言檔補上）。"""
    def text(key: str, limit: int) -> str:
        return str(get_server_config(guild_id, key, "") or "").strip()[:limit]

    def length_range(field: str, default_max: int, ceiling: int) -> tuple[int, int]:
        # 面板不會擋 min > max，這裡夾住，否則 Discord 會拒絕整個表單
        max_length = max(1, min(ceiling, _config_int(guild_id, f"ticket_modal_{field}_max_length", default_max)))
        min_length = max(0, min(max_length, _config_int(guild_id, f"ticket_modal_{field}_min_length", 0)))
        return min_length, max_length

    subject_min, subject_max = length_range("subject", SUBJECT_MAX_LENGTH_DEFAULT, SUBJECT_LENGTH_CEILING)
    detail_min, detail_max = length_range("detail", DETAIL_MAX_LENGTH_DEFAULT, DETAIL_LENGTH_CEILING)
    return {
        # title 在套用 {type} 後才截斷
        "title": str(get_server_config(guild_id, "ticket_modal_title", "") or "").strip(),
        "subject_label": text("ticket_modal_subject_label", MODAL_LABEL_MAX),
        "subject_placeholder": text("ticket_modal_subject_placeholder", MODAL_PLACEHOLDER_MAX),
        "subject_required": bool(get_server_config(guild_id, "ticket_modal_subject_required", True)),
        "subject_min_length": subject_min,
        "subject_max_length": subject_max,
        "detail_enabled": bool(get_server_config(guild_id, "ticket_modal_detail_enabled", True)),
        "detail_label": text("ticket_modal_detail_label", MODAL_LABEL_MAX),
        "detail_placeholder": text("ticket_modal_detail_placeholder", MODAL_PLACEHOLDER_MAX),
        "detail_required": bool(get_server_config(guild_id, "ticket_modal_detail_required", False)),
        "detail_min_length": detail_min,
        "detail_max_length": detail_max,
    }


def get_max_per_user(guild_id: int) -> int:
    try:
        value = int(get_server_config(guild_id, "ticket_max_per_user", 1) or 1)
    except (TypeError, ValueError):
        value = 1
    return max(1, min(10, value))


def get_staff_role_ids(guild_id: int) -> list[int]:
    roles = get_server_config(guild_id, "ticket_staff_roles", [])
    if not isinstance(roles, list):
        return []
    out = []
    for role_id in roles:
        try:
            out.append(int(role_id))
        except (TypeError, ValueError):
            continue
    return out


def is_staff(member: discord.Member, guild_id: int, entry: dict | None = None) -> bool:
    if member.guild_permissions.manage_guild:
        return True
    type_id = (entry or {}).get("type_id")
    ticket_type = find_ticket_type(guild_id, type_id) if type_id else None
    staff_ids = set(effective_staff_role_ids(guild_id, ticket_type))
    return any(role.id in staff_ids for role in member.roles)


def can_close_ticket(member: discord.Member, guild_id: int, entry: dict) -> bool:
    # Only administrators can recover an untracked legacy ticket. An editable
    # channel topic alone must not grant close rights to a purported owner.
    if entry.get("topic_fallback"):
        return member.guild_permissions.manage_guild
    return member.id == int(entry.get("owner_id", 0)) or is_staff(member, guild_id, entry)


def is_blacklisted(member: discord.Member, guild_id: int) -> bool:
    roles = get_server_config(guild_id, "ticket_blacklist_roles", [])
    if not isinstance(roles, list):
        return False
    blacklist_ids = set()
    for role_id in roles:
        try:
            blacklist_ids.add(int(role_id))
        except (TypeError, ValueError):
            continue
    return any(role.id in blacklist_ids for role in member.roles)


def get_ticket_mode(guild_id: int) -> str:
    """channel：每張票口一個新頻道；thread：在指定頻道下開私人討論串。"""
    mode = str(get_server_config(guild_id, "ticket_mode", "channel") or "channel")
    return mode if mode in TICKET_MODES else "channel"


def get_thread_parent(guild: discord.Guild) -> discord.TextChannel | None:
    """討論串模式的父頻道；未設定時沿用面板頻道。"""
    channel_id = (get_server_config(guild.id, "ticket_thread_channel", None)
                  or get_server_config(guild.id, "ticket_panel_channel", None))
    try:
        channel = guild.get_channel(int(channel_id)) if channel_id else None
    except (TypeError, ValueError):
        return None
    return channel if isinstance(channel, discord.TextChannel) else None


def archive_threads_on_close(guild_id: int) -> bool:
    return bool(get_server_config(guild_id, "ticket_thread_archive_on_close", True))


def ticket_exists(guild: discord.Guild, entry: dict) -> bool:
    channel_id = int(entry.get("channel_id", 0) or 0)
    if guild.get_channel_or_thread(channel_id):
        return True
    # 封存的討論串不在快取中；父頻道還在就視為存在，
    # 真正被刪除的由 on_raw_thread_delete / 啟動時的 API 檢查清掉
    if entry.get("kind") == "thread":
        return guild.get_channel(int(entry.get("parent_id", 0) or 0)) is not None
    return False


def count_open_tickets(guild: discord.Guild, user_id: int) -> tuple[int, list[int]]:
    """Count tickets owned by user whose channel still exists. Returns (count, channel_ids)."""
    channel_ids = [
        int(entry["channel_id"])
        for entry in get_active_tickets(guild.id)
        if int(entry.get("owner_id", 0)) == user_id and ticket_exists(guild, entry)
    ]
    return len(channel_ids), channel_ids


def _precheck_thread_parent(guild: discord.Guild, member: discord.Member) -> str | None:
    parent = get_thread_parent(guild)
    if parent is None:
        return t("ticket.err.no_thread_channel")
    bot_perms = parent.permissions_for(guild.me)
    if not (bot_perms.view_channel and bot_perms.create_private_threads
            and bot_perms.send_messages_in_threads and bot_perms.manage_threads
            and bot_perms.embed_links):
        return t("ticket.err.bot_thread_perms", channel=parent.mention)
    # 私人討論串的可見性與發言權都繼承自父頻道
    member_perms = parent.permissions_for(member)
    if not (member_perms.view_channel and member_perms.send_messages_in_threads):
        return t("ticket.err.member_thread_perms", channel=parent.mention)
    return None


def _precheck_category(guild: discord.Guild, ticket_type: dict | None) -> str | None:
    category_id = effective_category_id(guild.id, ticket_type)
    if not category_id:
        return t("ticket.err.no_category")
    category = guild.get_channel(int(category_id))
    if not isinstance(category, discord.CategoryChannel):
        return t("ticket.err.category_gone")
    bot_perms = category.permissions_for(guild.me)
    if not (bot_perms.view_channel and bot_perms.manage_channels and bot_perms.manage_roles):
        return t("ticket.err.bot_category_perms")
    if len(category.channels) >= 50:
        return t("ticket.err.category_full")
    return None


def precheck_open(guild: discord.Guild, member: discord.Member, ticket_type: dict | None = None) -> str | None:
    """Return an error message if the user cannot open a ticket, else None."""
    if not get_server_config(guild.id, "ticket_enabled", False):
        return t("ticket.err.disabled")
    if is_blacklisted(member, guild.id):
        return t("ticket.err.blacklisted")
    if get_ticket_mode(guild.id) == "thread":
        error = _precheck_thread_parent(guild, member)
    else:
        error = _precheck_category(guild, ticket_type)
    if error:
        return error
    limit = get_max_per_user(guild.id)
    count, channel_ids = count_open_tickets(guild, member.id)
    if count >= limit:
        mentions = i18n.join_list(f"<#{cid}>" for cid in channel_ids[:5])
        return t("ticket.err.limit_reached", count=count, limit=limit, mentions=mentions)
    return None


def sanitize_channel_name(name: str, number: int) -> str:
    name = name.strip().lower()
    name = re.sub(r"\s+", "-", name)
    name = re.sub(r"[^0-9a-z一-鿿_\-]", "", name)  # i18n: skip (channel-name charset, not display text)
    name = re.sub(r"-{2,}", "-", name).strip("-")
    if not name:
        name = f"ticket-{number}"
    return name[:100]


def sanitize_thread_name(name: str, number: int) -> str:
    # 討論串名稱沒有頻道的字元限制，只需去掉換行並限制長度
    name = re.sub(r"\s+", " ", name).strip()
    return (name or f"ticket-{number}")[:100]


# ============= Ticket creation =============

async def _create_ticket_channel(guild: discord.Guild, category: discord.CategoryChannel,
                                 opener: discord.Member, ticket_type: dict | None,
                                 number: int, name: str, topic: str) -> discord.TextChannel:
    guild_id = guild.id
    member_perms = discord.PermissionOverwrite(
        view_channel=True, send_messages=True, read_message_history=True,
        attach_files=True, embed_links=True,
    )
    staff_perms = discord.PermissionOverwrite(
        view_channel=True, send_messages=True, read_message_history=True,
        attach_files=True, embed_links=True, manage_messages=True,
    )
    bot_perms = discord.PermissionOverwrite(
        view_channel=True, send_messages=True, read_message_history=True,
        manage_channels=True, manage_messages=True,
        attach_files=True, embed_links=True,
    )

    if get_server_config(guild_id, "ticket_inherit_category_permissions", False):
        overwrites = dict(category.overwrites)
    else:
        overwrites = {guild.default_role: discord.PermissionOverwrite(view_channel=False)}
    overwrites[guild.me] = bot_perms
    overwrites[opener] = member_perms
    for role_id in effective_staff_role_ids(guild_id, ticket_type):
        role = guild.get_role(role_id)
        if role:
            overwrites[role] = staff_perms

    try:
        return await guild.create_text_channel(
            name=sanitize_channel_name(name, number),
            category=category,
            overwrites=overwrites,
            topic=topic,
            reason=f"Ticket #{number} - {opener}",
        )
    except discord.Forbidden:
        raise TicketError(t("ticket.err.bot_manage_channels"))
    except discord.HTTPException as e:
        log(f"Failed to create ticket channel: {e}", module_name="Ticket", level=logging.ERROR)
        raise TicketError(t("ticket.err.create_failed"))


async def _create_ticket_thread(parent: discord.TextChannel, opener: discord.Member,
                                number: int, name: str) -> discord.Thread:
    try:
        # invitable=False：只有擁有「管理討論串」的人能再拉人進來
        thread = await parent.create_thread(
            name=sanitize_thread_name(name, number),
            type=discord.ChannelType.private_thread,
            invitable=False,
            auto_archive_duration=THREAD_AUTO_ARCHIVE_MINUTES,
            reason=f"Ticket #{number} - {opener}",
        )
    except discord.Forbidden:
        raise TicketError(t("ticket.err.bot_thread_perms", channel=parent.mention))
    except discord.HTTPException as e:
        log(f"Failed to create ticket thread: {e}", module_name="Ticket", level=logging.ERROR)
        raise TicketError(t("ticket.err.thread_create_failed"))

    try:
        await thread.add_user(opener)
    except discord.HTTPException as e:
        # 開票者進不去的票口沒有意義，直接收掉
        log(f"Failed to add opener to ticket thread: {e}", module_name="Ticket", level=logging.ERROR)
        try:
            await thread.delete(reason=f"Ticket #{number} - opener could not be added")
        except discord.HTTPException:
            pass
        raise TicketError(t("ticket.err.thread_create_failed"))
    return thread


async def _mention_thread_staff(thread: discord.Thread, role_ids: list[int]):
    """在私人討論串提及客服身分組，Discord 會把（人數不多的）身分組成員加進討論串。"""
    if not get_server_config(thread.guild.id, "ticket_thread_mention_staff", True):
        return
    roles = [role for role in (thread.guild.get_role(role_id) for role_id in role_ids) if role]
    if not roles:
        return
    try:
        await thread.send(
            " ".join(role.mention for role in roles)[:2000],
            allowed_mentions=discord.AllowedMentions(everyone=False, users=False, roles=roles),
        )
    except discord.HTTPException as e:
        log(f"Failed to mention staff roles in ticket thread: {e}", module_name="Ticket", level=logging.WARNING)


async def create_ticket(guild: discord.Guild, opener: discord.Member,
                        subject: str, detail: str,
                        ticket_type: dict | None = None) -> discord.TextChannel | discord.Thread:
    """Create a ticket channel or private thread. Raises TicketError with a user-facing message on failure."""
    guild_id = guild.id
    thread_mode = get_ticket_mode(guild_id) == "thread"
    parent = category = None
    if thread_mode:
        parent = get_thread_parent(guild)
        if parent is None:
            raise TicketError(t("ticket.err.no_thread_channel"))
    else:
        category = guild.get_channel(effective_category_id(guild_id, ticket_type) or 0)
        if not isinstance(category, discord.CategoryChannel):
            raise TicketError(t("ticket.err.category_gone"))

    number = int(get_server_config(guild_id, COUNTER_KEY, 0) or 0) + 1
    set_server_config(guild_id, COUNTER_KEY, number)

    template = str(get_server_config(guild_id, "ticket_name_template", "ticket-{number}") or "ticket-{number}")
    name = template.replace("{number}", str(number)).replace("{user}", opener.name)
    guild_loc = i18n.resolve_locale(guild_id=guild_id)
    # 表單關閉或主題非必填時 subject 可能為空
    display_subject = subject or t("ticket.msg.no_subject", locale=guild_loc)

    if thread_mode:
        channel = await _create_ticket_thread(parent, opener, number, name)
    else:
        # topic 開頭是機器格式（resolve_ticket 解析用），其後才是顯示文字
        topic = f"[t:{number}:{opener.id}] " + t("ticket.topic.display", locale=guild_loc, number=number, subject=display_subject[:60])
        channel = await _create_ticket_channel(guild, category, opener, ticket_type, number, name, topic)

    embed = discord.Embed(title=t("ticket.embed.title", locale=guild_loc, number=number), color=discord.Color.blurple())
    embed.add_field(name=t("ticket.field.opener", locale=guild_loc), value=opener.mention, inline=True)
    if ticket_type:
        embed.add_field(name=t("ticket.field.type", locale=guild_loc), value=ticket_type.get("label", "?"), inline=True)
    embed.add_field(name=t("ticket.field.subject", locale=guild_loc), value=display_subject[:EMBED_FIELD_VALUE_MAX], inline=True)
    # 描述上限可調到 4000 字，超過單一欄位上限時拆成多個欄位，後續欄位不重複標題
    detail = detail[:DETAIL_LENGTH_CEILING]
    for start in range(0, len(detail), EMBED_FIELD_VALUE_MAX):
        embed.add_field(
            name=t("ticket.field.detail", locale=guild_loc) if start == 0 else "\N{ZERO WIDTH SPACE}",
            value=detail[start:start + EMBED_FIELD_VALUE_MAX], inline=False,
        )
    embed.add_field(name=t("ticket.field.opened_at", locale=guild_loc), value=discord.utils.format_dt(discord.utils.utcnow(), "f"), inline=True)

    welcome = effective_welcome(guild_id, ticket_type)
    # 主題字數可調高，套進自訂歡迎訊息後可能超過訊息 2000 字上限
    welcome = welcome.replace("{user}", opener.mention).replace("{subject}", display_subject)[:2000]

    message = None
    try:
        with i18n.use_locale(guild_loc):
            control_view = TicketControlView()
        message = await channel.send(content=welcome, embed=embed, view=control_view)
    except discord.HTTPException as e:
        log(f"Failed to send ticket opening message: {e}", module_name="Ticket", level=logging.ERROR)

    if thread_mode:
        await _mention_thread_staff(channel, effective_staff_role_ids(guild_id, ticket_type))

    entry = {
        "channel_id": channel.id,
        "owner_id": opener.id,
        "claimed_by": None,
        "subject": subject,
        "opened_at": datetime.now(timezone.utc).isoformat(),
        "number": number,
        "message_id": message.id if message else None,
        "type_id": ticket_type.get("id") if ticket_type else None,
    }
    if thread_mode:
        entry["kind"] = "thread"
        entry["parent_id"] = parent.id
    tickets = get_active_tickets(guild_id)
    tickets.append(entry)
    save_active_tickets(guild_id, tickets)
    log(f"Ticket #{number} created (Guild: {guild_id}, User: {opener.id})", module_name="Ticket")
    return channel


class TicketError(Exception):
    """User-facing ticket error."""


# ============= Ticket closing =============

def _component_texts(components) -> list[str]:
    """V2 元件訊息的文字，包含容器、區塊與收合區塊裡面的。"""
    texts = []
    for component in components or ():
        if isinstance(component, discord.TextDisplay):
            texts.append(component.content)
        if isinstance(component, discord.CollapsibleComponent):
            for item in component.items:
                texts += [item.label, item.description, *_component_texts(item.children)]
        texts += _component_texts(getattr(component, "children", None))
    return texts


def _transcript_extras(message: discord.Message | discord.MessageSnapshot, locale: str) -> list[str]:
    """訊息本文以外的內容；開票時填的主題與描述就在 embed 裡。"""
    lines = []
    for embed in message.embeds:
        lines += [embed.title, embed.description]
        lines += [f"{field.name}: {field.value}" for field in embed.fields]
    lines += _component_texts(message.components)
    files = [(att.filename, att.url) for att in message.attachments]
    files += [(sticker.name, sticker.url) for sticker in message.stickers]
    lines += [f"[{t('ticket.transcript.attachment', locale=locale)}] {name}: {url}" for name, url in files]
    # 轉發的訊息本文是空的，內容在快照裡
    for snapshot in getattr(message, "message_snapshots", ()):
        lines += [snapshot.content, *_transcript_extras(snapshot, locale)]
    return [line for line in lines if line]


async def build_transcript_files(channel: discord.TextChannel | discord.Thread, entry: dict) -> tuple[list[discord.File], int]:
    """Export channel history. Returns (files, message_count): the HTML transcript when it could be
    rendered, followed by a much smaller plain-text copy that is always there to fall back on."""
    messages = [m async for m in channel.history(limit=TRANSCRIPT_MESSAGE_LIMIT)]
    count = len(messages)
    number = entry.get("number", "?")

    # guild 共享的檔案，以伺服器語言渲染。raw_export 會就地反轉清單並改寫訊息內容，所以純文字版要先做
    guild_loc = i18n.resolve_locale(guild_id=channel.guild.id)
    lines = [t("ticket.transcript.header", locale=guild_loc, number=number, count=count), ""]
    for msg in reversed(messages):
        ts = msg.created_at.astimezone(TAIPEI_TIMEZONE).strftime("%Y-%m-%d %H:%M:%S")
        lines.append(f"[{ts}] {msg.author} ({msg.author.id}): {msg.content}")
        extras = _transcript_extras(msg, guild_loc)
        if extras:
            lines.append(textwrap.indent("\n".join(extras), "    "))
    files = [discord.File(io.BytesIO("\n".join(lines).encode("utf-8", "replace")), filename=f"ticket-{number}.txt")]

    try:
        html = await chat_exporter.raw_export(
            channel,
            messages=messages,
            tz_info="Asia/Taipei",
            guild=channel.guild,
            bot=bot,
            raise_exceptions=True,  # 否則失敗時會回傳一句錯誤訊息，被當成正常的逐字稿
        )
        if html:
            files.insert(0, discord.File(io.BytesIO(html.encode("utf-8")), filename=f"ticket-{number}.html"))
    except Exception as e:
        log(f"chat_exporter transcript generation failed: {e}", module_name="Ticket", level=logging.ERROR)
    return files, count


async def _send_transcript_log(log_channel: discord.TextChannel, files: list[discord.File], message_count: int,
                               entry: dict, closer: discord.Member, reason: str | None) -> discord.Message | None:
    """Post the closing summary with the first file that uploads. Returns None if nothing was saved."""
    guild_id = log_channel.guild.id
    guild_loc = i18n.resolve_locale(guild_id=guild_id)
    embed = discord.Embed(title=t("ticket.embed.closed_title", locale=guild_loc, number=entry.get("number", "?")), color=discord.Color.red())
    embed.add_field(name=t("ticket.field.opener", locale=guild_loc), value=f"<@{entry['owner_id']}>", inline=True)
    claimed_by = entry.get("claimed_by")
    embed.add_field(name=t("ticket.field.claimer", locale=guild_loc), value=f"<@{claimed_by}>" if claimed_by else t("ticket.msg.unclaimed", locale=guild_loc), inline=True)
    embed.add_field(name=t("ticket.field.closer", locale=guild_loc), value=closer.mention, inline=True)
    if entry.get("subject"):
        embed.add_field(name=t("ticket.field.subject", locale=guild_loc), value=entry["subject"][:EMBED_FIELD_VALUE_MAX], inline=True)
    embed.add_field(name=t("ticket.field.message_count", locale=guild_loc), value=str(message_count), inline=True)
    if reason:
        embed.add_field(name=t("ticket.field.close_reason", locale=guild_loc), value=reason[:1024], inline=False)
    opened_at = entry.get("opened_at")
    if opened_at:
        try:
            opened_dt = datetime.fromisoformat(opened_at)
            duration = datetime.now(timezone.utc) - opened_dt
            hours, remainder = divmod(int(duration.total_seconds()), 3600)
            minutes = remainder // 60
            embed.add_field(name=t("ticket.field.duration", locale=guild_loc), value=t("common.unit.hours", locale=guild_loc, count=hours) + " " + t("common.unit.minutes", locale=guild_loc, count=minutes), inline=True)
        except ValueError:
            pass

    for file in files:
        try:
            log_message = await log_channel.send(embed=embed, file=file)
            break
        except Exception as e:
            log(f"Failed to send {file.filename} to log channel: {e}", module_name="Ticket", level=logging.WARNING)
    else:
        return None

    website_url = str(config("website_url", "") or "").rstrip("/")
    if "Website" in modules and website_url and any(
        att.filename.endswith(".html") for att in log_message.attachments
    ):
        view = discord.ui.View()
        view.add_item(discord.ui.Button(
            label=t("ticket.btn.view_transcript_web", locale=guild_loc),
            emoji="🌐",
            style=discord.ButtonStyle.link,
            url=f"{website_url}/tickets/{guild_id}/{log_message.id}",
        ))
        try:
            await log_message.edit(view=view)
        except Exception as e:
            log(f"Failed to add transcript link: {e}", module_name="Ticket", level=logging.WARNING)
    return log_message


def _usable_log_channel(guild: discord.Guild) -> discord.TextChannel | None:
    """能存逐字稿的紀錄頻道；沒設定、已刪除或權限不足時回傳 None"""
    channel_id = get_server_config(guild.id, "ticket_log_channel", None)
    channel = guild.get_channel(int(channel_id)) if channel_id else None
    if channel is None:
        return None
    perms = channel.permissions_for(guild.me)
    if perms.view_channel and perms.send_messages and perms.attach_files:
        return channel
    log(f"Missing View Channel / Send Messages / Attach Files permission in log channel; transcripts are skipped (Guild: {guild.id})", module_name="Ticket", level=logging.WARNING)
    return None


async def close_ticket(channel: discord.TextChannel | discord.Thread, closer: discord.Member, reason: str = None) -> str | None:
    """Close a ticket channel. Returns an error message, or None on success."""
    guild = channel.guild
    entry = resolve_ticket(guild.id, channel)
    if entry is None:
        return t("ticket.err.not_a_ticket")
    if channel.id in _closing_channels:
        return t("ticket.err.already_closing")
    _closing_channels.add(channel.id)
    try:
        number = entry.get("number", "?")
        # 封存的討論串還看得到原文，其他關閉方式會把訊息一起刪掉
        keeps_history = isinstance(channel, discord.Thread) and archive_threads_on_close(guild.id)

        log_channel = _usable_log_channel(guild)
        transcript_files, message_count = [], 0
        if channel.permissions_for(guild.me).read_message_history:
            try:
                transcript_files, message_count = await build_transcript_files(channel, entry)
            except Exception as e:
                log(f"Failed to read ticket history: {e}", module_name="Ticket", level=logging.ERROR)
                if log_channel and not keeps_history:
                    return t("ticket.err.transcript_not_saved")
        else:
            log(f"Missing Read Message History permission; skipping transcript (Channel: {channel.id})", module_name="Ticket", level=logging.WARNING)

        # 會刪掉原文時，逐字稿存好才刪；封存則等關閉成功才通知紀錄頻道。兩種情況失敗重試都不會重複發送。
        log_message = None
        if log_channel and transcript_files and not keeps_history:
            log_message = await _send_transcript_log(log_channel, transcript_files, message_count, entry, closer, reason)
            if log_message is None:
                return t("ticket.err.transcript_not_saved")

        error = None
        if isinstance(channel, discord.Thread):
            error = await _close_ticket_thread(channel, entry, closer)
        else:
            try:
                await channel.delete(reason=f"Ticket #{number} closed by {closer}")
            except discord.NotFound:
                pass  # 頻道已被其他人刪除
            except Exception as exc:
                if isinstance(exc, discord.Forbidden):
                    try:
                        await channel.send(t("ticket.err.delete_no_permission", locale=i18n.resolve_locale(guild_id=guild.id)))
                    except discord.HTTPException:
                        pass
                log(f"Could not delete ticket channel {channel.id}: {exc}", module_name="Ticket", level=logging.WARNING)
                error = t("ticket.err.saved_but_not_deleted")
        if error:
            if log_message:
                # 伺服器錯誤或斷線時可能其實已經刪掉了，確認原文還在才撤回逐字稿
                try:
                    await guild.fetch_channel(channel.id)
                    await log_message.delete()
                except Exception:
                    pass
            return error

        # 重讀清單，避免覆蓋 await 期間建立的工單或與刪除事件重複清理。
        tickets = get_active_tickets(guild.id)
        remaining = [ticket for ticket in tickets if int(ticket.get("channel_id", 0)) != channel.id]
        if len(remaining) != len(tickets):
            save_active_tickets(guild.id, remaining)

        if log_channel and transcript_files and keeps_history:
            await _send_transcript_log(log_channel, transcript_files, message_count, entry, closer, reason)

        log(f"Ticket #{number} closed by {closer.id} (Guild: {guild.id})", module_name="Ticket")
        return None
    finally:
        _closing_channels.discard(channel.id)


async def _ensure_unarchived(thread: discord.Thread):
    """新增/移除討論串成員與修改設定都要求討論串未封存（閒置過久會被自動封存）。"""
    if thread.archived:
        await thread.edit(archived=False)


async def _close_ticket_thread(thread: discord.Thread, entry: dict, closer: discord.Member) -> str | None:
    guild = thread.guild
    guild_loc = i18n.resolve_locale(guild_id=guild.id)
    reason = f"Ticket #{entry.get('number', '?')} closed by {closer}"
    controls = notice = None
    try:
        if not archive_threads_on_close(guild.id):
            await thread.delete(reason=reason)
            return None
        await _ensure_unarchived(thread)
        # 封存後首訊息的按鈕已無作用，先拿掉避免誤按
        if entry.get("message_id"):
            try:
                message = thread.get_partial_message(int(entry["message_id"]))
                await message.edit(view=None)
                controls = message
            except discord.HTTPException:
                pass
        try:
            notice = await thread.send(t("ticket.msg.thread_closed", locale=guild_loc, user=closer.mention))
        except discord.HTTPException:
            pass
        await thread.edit(archived=True, locked=True, reason=reason)
        return None
    except discord.NotFound:
        return None  # 討論串已被其他人刪除
    except Exception as e:
        # 封存失敗時恢復可操作的按鈕，並撤回已關閉的訊息。
        if controls:
            try:
                await controls.edit(view=TicketControlView())
            except discord.HTTPException:
                pass
        if notice:
            try:
                await notice.delete()
            except discord.HTTPException:
                pass
        if isinstance(e, discord.Forbidden):
            try:
                await thread.send(t("ticket.err.thread_close_no_permission", locale=guild_loc))
            except discord.HTTPException:
                pass
        log(f"Failed to close ticket thread {thread.id}: {e}", module_name="Ticket", level=logging.WARNING)
        return t("ticket.err.saved_but_thread_not_closed")


def close_confirm_text(channel) -> str:
    guild = channel.guild
    if not isinstance(channel, discord.Thread):
        question = t("ticket.msg.close_confirm")
    elif archive_threads_on_close(guild.id):
        question = t("ticket.msg.close_confirm_thread_archive")
    else:
        question = t("ticket.msg.close_confirm_thread_delete")
    if channel.permissions_for(guild.me).read_message_history and _usable_log_channel(guild):
        return f"{question}\n{t('ticket.msg.close_transcript_saved')}"
    return f"{question}\n{t('ticket.msg.close_transcript_skipped')}"


# ============= Claiming =============

async def claim_ticket(interaction: discord.Interaction) -> str | None:
    """Claim the current ticket. Returns an error message, or None on success."""
    guild = interaction.guild
    channel = interaction.channel
    entry = find_ticket(guild.id, channel.id)
    if entry is None:
        return t("ticket.err.not_a_ticket")
    if not is_staff(interaction.user, guild.id, entry):
        return t("ticket.err.staff_only_claim")
    if entry.get("claimed_by"):
        return t("ticket.err.already_claimed", user=f"<@{entry['claimed_by']}>")

    tickets = get_active_tickets(guild.id)
    for ticket in tickets:
        if int(ticket.get("channel_id", 0)) == channel.id:
            ticket["claimed_by"] = interaction.user.id
            break
    save_active_tickets(guild.id, tickets)

    # 更新首訊息 embed 的認領者欄位
    message = None
    if interaction.message and interaction.message.embeds:
        message = interaction.message
    elif entry.get("message_id"):
        try:
            message = await channel.fetch_message(int(entry["message_id"]))
        except discord.HTTPException:
            message = None
    if message and message.embeds:
        guild_loc = i18n.resolve_locale(guild_id=guild.id)
        claimer_name = t("ticket.field.claimer", locale=guild_loc)
        embed = message.embeds[0]
        for index, field in enumerate(embed.fields):
            # 舊訊息可能已有 zh 欄位（legacy），新訊息用 guild 語言欄位名
            if field.name == claimer_name or field.name == "認領者":  # i18n: skip (legacy field reader)
                embed.set_field_at(index, name=claimer_name, value=interaction.user.mention, inline=True)
                break
        else:
            embed.add_field(name=claimer_name, value=interaction.user.mention, inline=True)
        try:
            await message.edit(embed=embed)
        except discord.HTTPException:
            pass

    try:
        await channel.send(t("ticket.msg.claimed_by", locale=i18n.resolve_locale(guild_id=guild.id), user=interaction.user.mention))
    except discord.HTTPException:
        pass
    return None


# ============= Views / Modal =============

async def open_ticket(interaction: discord.Interaction, ticket_type: dict | None,
                      subject: str, detail: str):
    """Create a ticket for an already-deferred interaction and report the result."""
    guild = interaction.guild
    async with _get_lock(guild.id):
        error = precheck_open(guild, interaction.user, ticket_type)
        if error:
            await interaction.followup.send(error, ephemeral=True)
            return
        try:
            channel = await create_ticket(guild, interaction.user, subject, detail, ticket_type=ticket_type)
        except TicketError as e:
            await interaction.followup.send(str(e), ephemeral=True)
            return
    await interaction.followup.send(t("ticket.msg.created", channel=channel.mention), ephemeral=True)


class TicketOpenModal(i18n.I18nModal, title=i18n.K("ticket.modal.open_title")):
    # 欄位依伺服器的表單設定動態建立；自訂文字是 guild 資料，原樣使用
    def __init__(self, guild_id: int, ticket_type: dict | None = None):
        super().__init__()
        self.ticket_type = ticket_type
        form = get_modal_config(guild_id)
        type_label = str(ticket_type.get("label", "")) if ticket_type else ""

        title = form["title"].replace("{type}", type_label).strip()[:MODAL_TITLE_MAX]
        if title:
            self.title = title
        elif ticket_type:
            self.title = t("ticket.modal.open_title_typed", label=type_label[:30])

        self.subject = discord.ui.TextInput(
            label=form["subject_label"] or t("ticket.modal.subject"),
            placeholder=form["subject_placeholder"] or None,
            required=form["subject_required"],
            min_length=form["subject_min_length"] or None,
            max_length=form["subject_max_length"],
        )
        self.add_item(self.subject)
        self.detail = None
        if form["detail_enabled"]:
            self.detail = discord.ui.TextInput(
                label=form["detail_label"] or t("ticket.modal.detail"),
                style=discord.TextStyle.paragraph,
                placeholder=form["detail_placeholder"] or None,
                required=form["detail_required"],
                min_length=form["detail_min_length"] or None,
                max_length=form["detail_max_length"],
            )
            self.add_item(self.detail)

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await open_ticket(
            interaction, self.ticket_type,
            str(self.subject.value or "").strip(),
            str(self.detail.value or "").strip() if self.detail else "",
        )


async def handle_open_button(interaction: discord.Interaction, ticket_type: dict | None):
    error = precheck_open(interaction.guild, interaction.user, ticket_type)
    if error:
        await interaction.response.send_message(error, ephemeral=True)
        return
    if not is_modal_enabled(interaction.guild.id):
        # 表單已關閉：直接開票，不詢問主題與描述
        await interaction.response.defer(ephemeral=True, thinking=True)
        await open_ticket(interaction, ticket_type, "", "")
        return
    await interaction.response.send_modal(TicketOpenModal(interaction.guild.id, ticket_type))


class TicketOpenButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"ticket_open:(?P<type_id>[0-9a-z]+|default)",
):
    """面板開票按鈕；type_id 編碼在 custom_id 中，重啟後不需逐一重新註冊。"""

    def __init__(self, type_id: str, *, label: str = None,
                 style: discord.ButtonStyle = discord.ButtonStyle.primary,
                 emoji: str | None = "🎫"):
        if label is None:
            label = t("ticket.btn.open")
        super().__init__(discord.ui.Button(
            label=label, style=style, emoji=emoji,
            custom_id=f"ticket_open:{type_id}",
        ))
        self.type_id = type_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match):
        return cls(match.group("type_id"))

    async def callback(self, interaction: discord.Interaction):
        ticket_type = None
        if self.type_id != "default":
            ticket_type = find_ticket_type(interaction.guild.id, self.type_id)
            if ticket_type is None:
                await interaction.response.send_message(
                    t("ticket.err.type_removed"), ephemeral=True,
                )
                return
        await handle_open_button(interaction, ticket_type)


class TicketPanelView(i18n.I18nView):
    """舊版單一按鈕面板（保留註冊讓既有面板訊息的按鈕繼續運作）。"""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label=i18n.K("ticket.btn.open"), style=discord.ButtonStyle.primary, emoji="🎫", custom_id="ticket_open_button")
    async def open_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await handle_open_button(interaction, None)


def build_panel_view(guild_id: int) -> discord.ui.View:
    """Build the panel view: one button per ticket type, or a single default button."""
    # 面板是 guild 共享的，按鈕預設文字以伺服器語言渲染
    guild_loc = i18n.resolve_locale(guild_id=guild_id)
    view = discord.ui.View(timeout=None)
    types = get_ticket_types(guild_id)[:MAX_TICKET_TYPES]
    if not types:
        with i18n.use_locale(guild_loc):
            view.add_item(TicketOpenButton("default"))
        return view
    for entry in types:
        view.add_item(TicketOpenButton(
            str(entry["id"]),
            label=str(entry.get("label") or t("ticket.btn.open", locale=guild_loc))[:80],
            style=BUTTON_STYLES.get(str(entry.get("style", "primary")), discord.ButtonStyle.primary),
            emoji=str(entry["emoji"]) if entry.get("emoji") else None,
        ))
    return view


class TicketCloseConfirmView(i18n.I18nView):
    def __init__(self, closer: discord.Member, reason: str = None):
        super().__init__(timeout=60)
        self.closer = closer
        self.reason = reason

    @discord.ui.button(label=i18n.K("ticket.btn.confirm_close"), style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        entry = resolve_ticket(interaction.guild.id, interaction.channel)
        if entry is None:
            await interaction.response.edit_message(content=t("ticket.err.not_a_ticket"), view=None)
            self.stop()
            return
        if interaction.user.id != self.closer.id or not can_close_ticket(interaction.user, interaction.guild.id, entry):
            await interaction.response.send_message(t("ticket.err.close_permission"), ephemeral=True)
            return
        await interaction.response.edit_message(content=t("ticket.msg.closing"), view=None)
        error = await close_ticket(interaction.channel, self.closer, reason=self.reason)
        if error or isinstance(interaction.channel, discord.Thread):
            try:
                await interaction.edit_original_response(
                    content=error or t("ticket.embed.closed_title", number=entry.get("number", "?")),
                )
            except discord.HTTPException:
                pass
        self.stop()

    @discord.ui.button(label=i18n.K("common.btn.cancel"), style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(content=t("ticket.msg.close_cancelled"), view=None)
        self.stop()


class TicketControlView(i18n.I18nView):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label=i18n.K("ticket.btn.claim"), style=discord.ButtonStyle.secondary, emoji="🙋", custom_id="ticket_claim_button")
    async def claim_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        error = await claim_ticket(interaction)
        if error:
            await interaction.response.send_message(error, ephemeral=True)
        elif not interaction.response.is_done():
            await interaction.response.defer()

    @discord.ui.button(label=i18n.K("ticket.btn.close"), style=discord.ButtonStyle.danger, emoji="🔒", custom_id="ticket_close_button")
    async def close_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        entry = resolve_ticket(interaction.guild.id, interaction.channel)
        if entry is None:
            await interaction.response.send_message(t("ticket.err.not_a_ticket"), ephemeral=True)
            return
        if not can_close_ticket(interaction.user, interaction.guild.id, entry):
            await interaction.response.send_message(t("ticket.err.close_permission"), ephemeral=True)
            return
        await interaction.response.send_message(
            close_confirm_text(interaction.channel),
            view=TicketCloseConfirmView(interaction.user),
            ephemeral=True,
        )


# ============= Panel publishing =============

def build_panel_embed(guild_id: int) -> discord.Embed:
    color = discord.Color.blurple()
    raw_color = str(get_server_config(guild_id, "ticket_panel_color", "") or "").strip().lstrip("#")
    if re.fullmatch(r"[0-9a-fA-F]{6}", raw_color):
        color = discord.Color(int(raw_color, 16))
    # 面板發佈到公開頻道（guild 共享），預設值以伺服器語言解析
    guild_locale = i18n.resolve_locale(guild_id=guild_id)
    embed = discord.Embed(
        title=str(get_server_config_i18n(
            guild_id, "ticket_panel_title",
            "panel.ticket.ticket_panel_title.default", locale=guild_locale) or ""),
        description=str(get_server_config_i18n(
            guild_id, "ticket_panel_description",
            "panel.ticket.ticket_panel_description.default", locale=guild_locale) or ""),
        color=color,
    )
    image_url = str(get_server_config(guild_id, "ticket_panel_image", "") or "").strip()
    if image_url.startswith(("http://", "https://")):
        embed.set_image(url=image_url)
    return embed


async def publish_panel(guild: discord.Guild, channel: discord.TextChannel) -> str | None:
    """Publish the ticket panel to a channel, removing the previous panel. Returns an error message or None."""
    try:
        message = await channel.send(embed=build_panel_embed(guild.id), view=build_panel_view(guild.id))
    except discord.Forbidden:
        return t("ticket.err.panel_no_permission")
    except discord.HTTPException as e:
        log(f"Failed to publish ticket panel: {e}", module_name="Ticket", level=logging.ERROR)
        return t("ticket.err.panel_publish_failed")

    # 刪除舊面板訊息
    old = get_server_config(guild.id, PANEL_MESSAGE_KEY, None)
    if isinstance(old, dict) and old.get("message_id"):
        old_channel = guild.get_channel(int(old.get("channel_id", 0) or 0))
        if old_channel and not (old_channel.id == channel.id and int(old["message_id"]) == message.id):
            try:
                old_message = await old_channel.fetch_message(int(old["message_id"]))
                await old_message.delete()
            except discord.HTTPException:
                pass
    set_server_config(guild.id, PANEL_MESSAGE_KEY, {"channel_id": channel.id, "message_id": message.id})
    return None


async def refresh_panel(guild: discord.Guild) -> bool:
    """Edit the existing panel message in place (e.g. after type changes). Returns True on success."""
    info = get_server_config(guild.id, PANEL_MESSAGE_KEY, None)
    if not isinstance(info, dict) or not info.get("message_id"):
        return False
    channel = guild.get_channel(int(info.get("channel_id", 0) or 0))
    if channel is None:
        return False
    try:
        message = await channel.fetch_message(int(info["message_id"]))
        await message.edit(embed=build_panel_embed(guild.id), view=build_panel_view(guild.id))
        return True
    except discord.HTTPException:
        return False


# ============= Slash commands =============

# 讓客服與開票人能使用各自的指令；設定類指令個別驗證 manage_guild。
@app_commands.guild_only()
@app_commands.allowed_installs(guilds=True, users=False)
@app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
class TicketCog(commands.GroupCog, name=app_commands.locale_str("ticket", i18n_key="cmd.ticket.ticket.root.name")):
    def __init__(self, bot):
        self.bot = bot
        self.persistent_views_registered = False
        self._prune_task: asyncio.Task | None = None

    @app_commands.command(name=app_commands.locale_str("panel", i18n_key="cmd.ticket.ticket.panel.name"), description=app_commands.locale_str("Publish the ticket panel message", i18n_key="cmd.ticket.ticket.panel.desc"))
    @app_commands.describe(channel=app_commands.locale_str("Channel to publish the panel in (defaults to the configured panel channel)", i18n_key="cmd.ticket.ticket.panel.param.channel"))
    @app_commands.checks.has_permissions(manage_guild=True)
    async def panel(self, interaction: discord.Interaction, channel: discord.TextChannel = None):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        if channel is None:
            channel_id = get_server_config(guild.id, "ticket_panel_channel", None)
            channel = guild.get_channel(int(channel_id)) if channel_id else None
        if not isinstance(channel, discord.TextChannel):
            await interaction.followup.send(t("ticket.err.panel_channel_missing"), ephemeral=True)
            return

        error = await publish_panel(guild, channel)
        if error:
            await interaction.followup.send(error, ephemeral=True)
            return
        await interaction.followup.send(t("ticket.msg.panel_published", channel=channel.mention), ephemeral=True)

    @app_commands.command(name=app_commands.locale_str("setup", i18n_key="cmd.ticket.ticket.setup.name"), description=app_commands.locale_str("Quickly set up the ticket system", i18n_key="cmd.ticket.ticket.setup.desc"))
    @app_commands.describe(
        category=app_commands.locale_str("Category where ticket channels are created", i18n_key="cmd.ticket.ticket.setup.param.category"),
        panel_channel=app_commands.locale_str("Channel for the ticket panel with its open button", i18n_key="cmd.ticket.ticket.setup.param.panel_channel"),
        staff_role=app_commands.locale_str("Staff role (add more roles in the server panel)", i18n_key="cmd.ticket.ticket.setup.param.staff_role"),
        log_channel=app_commands.locale_str("Channel for transcripts after closing (omit to keep the current setting)", i18n_key="cmd.ticket.ticket.setup.param.log_channel"),
        publish=app_commands.locale_str("Publish the panel message immediately (default: yes)", i18n_key="cmd.ticket.ticket.setup.param.publish"),
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def setup(
        self,
        interaction: discord.Interaction,
        category: discord.CategoryChannel,
        panel_channel: discord.TextChannel,
        staff_role: discord.Role,
        log_channel: discord.TextChannel = None,
        publish: bool = True,
    ):
        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild

        problems = []
        category_perms = category.permissions_for(guild.me)
        if not (category_perms.view_channel and category_perms.manage_channels and category_perms.manage_roles):
            problems.append(t("ticket.err.setup_category_perms", category=category.name))
        panel_perms = panel_channel.permissions_for(guild.me)
        if not (panel_perms.view_channel and panel_perms.send_messages and panel_perms.embed_links):
            problems.append(t("ticket.err.setup_panel_perms", channel=panel_channel.mention))
        if log_channel is None:
            # 沒指定就沿用原本的紀錄頻道
            log_channel_id = get_server_config(guild.id, "ticket_log_channel", None)
            log_channel = guild.get_channel(int(log_channel_id)) if log_channel_id else None
        if log_channel:
            log_perms = log_channel.permissions_for(guild.me)
            if not (log_perms.view_channel and log_perms.send_messages and log_perms.embed_links and log_perms.attach_files):
                problems.append(t("ticket.err.setup_log_perms", channel=log_channel.mention))
        if problems:
            await interaction.followup.send(t("ticket.err.setup_problems") + "\n" + "\n".join(f"- {p}" for p in problems), ephemeral=True)
            return

        set_server_config(guild.id, "ticket_category", category.id)
        set_server_config(guild.id, "ticket_panel_channel", panel_channel.id)
        staff_roles = get_staff_role_ids(guild.id)
        if staff_role.id not in staff_roles:
            staff_roles.append(staff_role.id)
        set_server_config(guild.id, "ticket_staff_roles", staff_roles)
        if log_channel:
            set_server_config(guild.id, "ticket_log_channel", log_channel.id)
        set_server_config(guild.id, "ticket_enabled", True)

        lines = [
            t("ticket.setup.done"),
            t("ticket.setup.category", category=category.name),
            t("ticket.setup.panel_channel", channel=panel_channel.mention),
            t("ticket.setup.staff_role", role=staff_role.mention),
            t("ticket.setup.log_channel", channel=log_channel.mention) if log_channel else t("ticket.setup.log_channel_unset"),
        ]
        if publish:
            error = await publish_panel(guild, panel_channel)
            lines.append(t("ticket.setup.panel_failed", error=error) if error else t("ticket.setup.panel_published"))
        else:
            lines.append(t("ticket.setup.panel_pending"))
        lines.append(t("ticket.setup.more_options"))
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @app_commands.command(name=app_commands.locale_str("close", i18n_key="cmd.ticket.ticket.close.name"), description=app_commands.locale_str("Close the current ticket", i18n_key="cmd.ticket.ticket.close.desc"))
    @app_commands.describe(reason=app_commands.locale_str("Close reason (recorded in the transcript summary)", i18n_key="cmd.ticket.ticket.close.param.reason"))
    async def close(self, interaction: discord.Interaction, reason: str = None):
        entry = resolve_ticket(interaction.guild.id, interaction.channel)
        if entry is None:
            await interaction.response.send_message(t("ticket.err.not_a_ticket"), ephemeral=True)
            return
        if not can_close_ticket(interaction.user, interaction.guild.id, entry):
            await interaction.response.send_message(t("ticket.err.close_permission"), ephemeral=True)
            return
        await interaction.response.send_message(
            close_confirm_text(interaction.channel),
            view=TicketCloseConfirmView(interaction.user, reason=reason),
            ephemeral=True,
        )

    @app_commands.command(name=app_commands.locale_str("claim", i18n_key="cmd.ticket.ticket.claim.name"), description=app_commands.locale_str("Claim the current ticket", i18n_key="cmd.ticket.ticket.claim.desc"))
    async def claim(self, interaction: discord.Interaction):
        error = await claim_ticket(interaction)
        if error:
            await interaction.response.send_message(error, ephemeral=True)
        else:
            await interaction.response.send_message(t("ticket.msg.claimed"), ephemeral=True)

    @app_commands.command(name=app_commands.locale_str("add", i18n_key="cmd.ticket.ticket.add.name"), description=app_commands.locale_str("Add a user to the current ticket", i18n_key="cmd.ticket.ticket.add.desc"))
    @app_commands.describe(member=app_commands.locale_str("The user to add", i18n_key="cmd.ticket.ticket.add.param.member"))
    async def add(self, interaction: discord.Interaction, member: discord.Member):
        entry = find_ticket(interaction.guild.id, interaction.channel.id)
        if entry is None:
            await interaction.response.send_message(t("ticket.err.not_a_ticket"), ephemeral=True)
            return
        if not is_staff(interaction.user, interaction.guild.id, entry):
            await interaction.response.send_message(t("ticket.err.staff_only_members"), ephemeral=True)
            return
        channel = interaction.channel
        if isinstance(channel, discord.Thread):
            # 看不到父頻道的人即使被加入私人討論串也看不到內容
            if channel.parent is not None and not channel.parent.permissions_for(member).view_channel:
                await interaction.response.send_message(
                    t("ticket.err.member_cannot_view_parent", member=member.mention, channel=channel.parent.mention),
                    ephemeral=True,
                )
                return
            try:
                await _ensure_unarchived(channel)
                await channel.add_user(member)
            except discord.HTTPException:
                await interaction.response.send_message(t("ticket.err.bot_thread_members"), ephemeral=True)
                return
        else:
            try:
                await channel.set_permissions(
                    member,
                    view_channel=True, send_messages=True,
                    read_message_history=True, attach_files=True, embed_links=True,
                )
            except discord.Forbidden:
                await interaction.response.send_message(t("ticket.err.bot_perms_edit"), ephemeral=True)
                return
        await interaction.response.send_message(t("ticket.msg.member_added", member=member.mention))

    @app_commands.command(name=app_commands.locale_str("remove", i18n_key="cmd.ticket.ticket.remove.name"), description=app_commands.locale_str("Remove a user from the current ticket", i18n_key="cmd.ticket.ticket.remove.desc"))
    @app_commands.describe(member=app_commands.locale_str("The user to remove", i18n_key="cmd.ticket.ticket.remove.param.member"))
    async def remove(self, interaction: discord.Interaction, member: discord.Member):
        entry = find_ticket(interaction.guild.id, interaction.channel.id)
        if entry is None:
            await interaction.response.send_message(t("ticket.err.not_a_ticket"), ephemeral=True)
            return
        if not is_staff(interaction.user, interaction.guild.id, entry):
            await interaction.response.send_message(t("ticket.err.staff_only_members"), ephemeral=True)
            return
        if member.id == int(entry.get("owner_id", 0)):
            await interaction.response.send_message(t("ticket.err.cannot_remove_opener"), ephemeral=True)
            return
        channel = interaction.channel
        if isinstance(channel, discord.Thread):
            try:
                await _ensure_unarchived(channel)
                await channel.remove_user(member)
            except discord.HTTPException:
                await interaction.response.send_message(t("ticket.err.bot_thread_members"), ephemeral=True)
                return
        else:
            try:
                await channel.set_permissions(member, overwrite=None)
            except discord.Forbidden:
                await interaction.response.send_message(t("ticket.err.bot_perms_edit"), ephemeral=True)
                return
        await interaction.response.send_message(t("ticket.msg.member_removed", member=member.mention))

    # ============= Ticket types =============

    types_group = app_commands.Group(
        name=app_commands.locale_str("types", i18n_key="cmd.ticket.types.root.name"),
        description=app_commands.locale_str("Manage ticket types (multiple open buttons on the panel)", i18n_key="cmd.ticket.types.root.desc"),
    )

    async def _type_id_autocomplete(self, interaction: discord.Interaction, current: str):
        if not interaction.user.guild_permissions.manage_guild:
            return []
        return [
            app_commands.Choice(name=f"{t.get('emoji', '') or ''} {t.get('label', '?')}".strip(), value=str(t["id"]))
            for t in get_ticket_types(interaction.guild.id)
            if current.lower() in str(t.get("label", "")).lower()
        ][:25]

    @types_group.command(name=app_commands.locale_str("add", i18n_key="cmd.ticket.types.add.name"), description=app_commands.locale_str("Add a ticket type", i18n_key="cmd.ticket.types.add.desc"))
    @app_commands.describe(
        label=app_commands.locale_str("Button label (e.g. Technical Support)", i18n_key="cmd.ticket.types.add.param.label"),
        emoji=app_commands.locale_str("Button emoji (optional)", i18n_key="cmd.ticket.types.add.param.emoji"),
        style=app_commands.locale_str("Button color (default: blue)", i18n_key="cmd.ticket.types.add.param.style"),
        category=app_commands.locale_str("Dedicated channel category for this type (defaults to the global setting)", i18n_key="cmd.ticket.types.add.param.category"),
        staff_role=app_commands.locale_str("Extra staff role for this type (defaults to global staff only)", i18n_key="cmd.ticket.types.add.param.staff_role"),
        welcome=app_commands.locale_str("Dedicated welcome message; {user} and {subject} supported (defaults to global)", i18n_key="cmd.ticket.types.add.param.welcome"),
    )
    @app_commands.choices(style=[
        app_commands.Choice(name=app_commands.locale_str("Blue", i18n_key="cmd.ticket.types.add.choice.primary"), value="primary"),
        app_commands.Choice(name=app_commands.locale_str("Gray", i18n_key="cmd.ticket.types.add.choice.secondary"), value="secondary"),
        app_commands.Choice(name=app_commands.locale_str("Green", i18n_key="cmd.ticket.types.add.choice.success"), value="success"),
        app_commands.Choice(name=app_commands.locale_str("Red", i18n_key="cmd.ticket.types.add.choice.danger"), value="danger"),
    ])
    @app_commands.checks.has_permissions(manage_guild=True)
    async def types_add(self, interaction: discord.Interaction, label: str,
                        emoji: str = None, style: str = "primary",
                        category: discord.CategoryChannel = None,
                        staff_role: discord.Role = None, welcome: str = None):
        types = get_ticket_types(interaction.guild.id)
        if len(types) >= MAX_TICKET_TYPES:
            await interaction.response.send_message(t("ticket.err.type_limit", limit=MAX_TICKET_TYPES), ephemeral=True)
            return
        types.append({
            "id": uuid.uuid4().hex[:8],
            "label": label.strip()[:80],
            "emoji": (emoji or "").strip() or None,
            "style": style if style in BUTTON_STYLES else "primary",
            "category_id": category.id if category else None,
            "staff_roles": [staff_role.id] if staff_role else [],
            "welcome_message": (welcome or "").strip() or None,
        })
        save_ticket_types(interaction.guild.id, types)
        refreshed = await refresh_panel(interaction.guild)
        await interaction.response.send_message(
            t("ticket.msg.type_added", label=label) + (t("ticket.msg.panel_refreshed") if refreshed else t("ticket.msg.panel_republish_hint")),
            ephemeral=True,
        )

    @types_group.command(name=app_commands.locale_str("edit", i18n_key="cmd.ticket.types.edit.name"), description=app_commands.locale_str("Edit a ticket type", i18n_key="cmd.ticket.types.edit.desc"))
    @app_commands.describe(
        type=app_commands.locale_str("The type to edit", i18n_key="cmd.ticket.types.edit.param.type"),
        label=app_commands.locale_str("New button label", i18n_key="cmd.ticket.types.edit.param.label"),
        emoji=app_commands.locale_str("New button emoji (enter - to clear)", i18n_key="cmd.ticket.types.edit.param.emoji"),
        style=app_commands.locale_str("New button color", i18n_key="cmd.ticket.types.edit.param.style"),
        category=app_commands.locale_str("New dedicated category (overrides when chosen)", i18n_key="cmd.ticket.types.edit.param.category"),
        staff_role=app_commands.locale_str("New extra staff role (overrides when chosen)", i18n_key="cmd.ticket.types.edit.param.staff_role"),
        welcome=app_commands.locale_str("New dedicated welcome message (enter - to clear and use the global one)", i18n_key="cmd.ticket.types.edit.param.welcome"),
    )
    @app_commands.choices(style=[
        app_commands.Choice(name=app_commands.locale_str("Blue", i18n_key="cmd.ticket.types.edit.choice.primary"), value="primary"),
        app_commands.Choice(name=app_commands.locale_str("Gray", i18n_key="cmd.ticket.types.edit.choice.secondary"), value="secondary"),
        app_commands.Choice(name=app_commands.locale_str("Green", i18n_key="cmd.ticket.types.edit.choice.success"), value="success"),
        app_commands.Choice(name=app_commands.locale_str("Red", i18n_key="cmd.ticket.types.edit.choice.danger"), value="danger"),
    ])
    @app_commands.autocomplete(type=_type_id_autocomplete)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def types_edit(self, interaction: discord.Interaction, type: str,
                         label: str = None, emoji: str = None, style: str = None,
                         category: discord.CategoryChannel = None,
                         staff_role: discord.Role = None, welcome: str = None):
        types = get_ticket_types(interaction.guild.id)
        target = next((t for t in types if t.get("id") == type), None)
        if target is None:
            await interaction.response.send_message(t("ticket.err.type_not_found"), ephemeral=True)
            return
        if label is not None:
            target["label"] = label.strip()[:80]
        if emoji is not None:
            target["emoji"] = None if emoji.strip() == "-" else emoji.strip() or None
        if style in BUTTON_STYLES:
            target["style"] = style
        if category is not None:
            target["category_id"] = category.id
        if staff_role is not None:
            target["staff_roles"] = [staff_role.id]
        if welcome is not None:
            target["welcome_message"] = None if welcome.strip() == "-" else welcome.strip() or None
        save_ticket_types(interaction.guild.id, types)
        refreshed = await refresh_panel(interaction.guild)
        await interaction.response.send_message(
            t("ticket.msg.type_updated", label=target["label"]) + (t("ticket.msg.panel_refreshed") if refreshed else t("ticket.msg.panel_republish_hint")),
            ephemeral=True,
        )

    @types_group.command(name=app_commands.locale_str("remove", i18n_key="cmd.ticket.types.remove.name"), description=app_commands.locale_str("Remove a ticket type", i18n_key="cmd.ticket.types.remove.desc"))
    @app_commands.describe(type=app_commands.locale_str("The type to remove", i18n_key="cmd.ticket.types.remove.param.type"))
    @app_commands.autocomplete(type=_type_id_autocomplete)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def types_remove(self, interaction: discord.Interaction, type: str):
        types = get_ticket_types(interaction.guild.id)
        remaining = [t for t in types if t.get("id") != type]
        if len(remaining) == len(types):
            await interaction.response.send_message(t("ticket.err.type_not_found"), ephemeral=True)
            return
        save_ticket_types(interaction.guild.id, remaining)
        refreshed = await refresh_panel(interaction.guild)
        await interaction.response.send_message(
            t("ticket.msg.type_removed") + (t("ticket.msg.panel_refreshed") if refreshed else t("ticket.msg.panel_republish_hint")),
            ephemeral=True,
        )

    @types_group.command(name=app_commands.locale_str("list", i18n_key="cmd.ticket.types.list.name"), description=app_commands.locale_str("List all ticket types", i18n_key="cmd.ticket.types.list.desc"))
    @app_commands.checks.has_permissions(manage_guild=True)
    async def types_list(self, interaction: discord.Interaction):
        types = get_ticket_types(interaction.guild.id)
        if not types:
            await interaction.response.send_message(
                t("ticket.msg.no_types"),
                ephemeral=True,
            )
            return
        guild = interaction.guild
        lines = []
        for entry_type in types:
            parts = [f"{entry_type.get('emoji', '') or ''} **{entry_type.get('label', '?')}**".strip(), t("ticket.types.style", style=entry_type.get('style', 'primary'))]
            if entry_type.get("category_id"):
                cat = guild.get_channel(int(entry_type["category_id"]))
                parts.append(t("ticket.types.category", category=cat.name if cat else t("ticket.types.deleted")))
            if entry_type.get("staff_roles"):
                parts.append(t("ticket.types.staff") + i18n.join_list(f"<@&{r}>" for r in entry_type["staff_roles"]))
            if entry_type.get("welcome_message"):
                parts.append(t("ticket.types.custom_welcome"))
            lines.append("- " + "｜".join(parts))
        embed = discord.Embed(
            title=t("ticket.embed.types_title", count=len(types), limit=MAX_TICKET_TYPES),
            description="\n".join(lines),
            color=discord.Color.blurple(),
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # ============= Events =============

    @commands.Cog.listener()
    async def on_ready(self):
        if not self.persistent_views_registered:
            bot.add_view(TicketPanelView())
            bot.add_view(TicketControlView())
            bot.add_dynamic_items(TicketOpenButton)
            self.persistent_views_registered = True
            # 離線期間被刪除的封存討論串只能靠 API 確認，每個 process 檢查一次即可
            self._prune_task = asyncio.create_task(self._prune_deleted_threads())

        # 清除頻道已不存在的票口紀錄
        for guild_id, tickets in get_all_server_config_key(ACTIVE_TICKETS_KEY).items():
            if not isinstance(tickets, list) or not tickets:
                continue
            guild = bot.get_guild(int(guild_id))
            if guild is None:
                continue
            remaining = [t for t in tickets if ticket_exists(guild, t)]
            if len(remaining) != len(tickets):
                save_active_tickets(int(guild_id), remaining)
                log(f"Cleaned {len(tickets) - len(remaining)} stale ticket entries (Guild: {guild_id})", module_name="Ticket")

    async def _prune_deleted_threads(self):
        for guild_id, tickets in get_all_server_config_key(ACTIVE_TICKETS_KEY).items():
            if not isinstance(tickets, list):
                continue
            guild = bot.get_guild(int(guild_id))
            if guild is None:
                continue
            deleted = set()
            for entry in tickets:
                channel_id = int(entry.get("channel_id", 0) or 0)
                if entry.get("kind") != "thread" or guild.get_channel_or_thread(channel_id):
                    continue
                try:
                    await guild.fetch_channel(channel_id)
                except discord.NotFound:
                    deleted.add(channel_id)
                except discord.HTTPException:
                    continue
            if deleted:
                # 重新讀取，避免覆蓋 await 期間其他地方寫入的變更
                current = get_active_tickets(guild.id)
                save_active_tickets(guild.id, [e for e in current if int(e.get("channel_id", 0) or 0) not in deleted])
                log(f"Cleaned {len(deleted)} deleted ticket threads (Guild: {guild.id})", module_name="Ticket")

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        # 父頻道被刪除時底下的討論串也會一起消失
        tickets = get_active_tickets(channel.guild.id)
        remaining = [
            t for t in tickets
            if int(t.get("channel_id", 0)) != channel.id and int(t.get("parent_id", 0) or 0) != channel.id
        ]
        if len(remaining) != len(tickets):
            save_active_tickets(channel.guild.id, remaining)

    @commands.Cog.listener()
    async def on_raw_thread_delete(self, payload: discord.RawThreadDeleteEvent):
        tickets = get_active_tickets(payload.guild_id)
        remaining = [t for t in tickets if int(t.get("channel_id", 0)) != payload.thread_id]
        if len(remaining) != len(tickets):
            save_active_tickets(payload.guild_id, remaining)

    @commands.Cog.listener()
    async def on_member_remove(self, member):
        for entry in get_active_tickets(member.guild.id):
            if int(entry.get("owner_id", 0)) != member.id:
                continue
            # 封存中的討論串不在快取，略過即可（發訊息反而會把它解除封存）
            channel = member.guild.get_channel_or_thread(int(entry.get("channel_id", 0)))
            if channel:
                try:
                    await channel.send(t("ticket.msg.opener_left", locale=i18n.resolve_locale(guild_id=member.guild.id)))
                except discord.HTTPException:
                    pass


# ============= Website transcript route =============

if "Website" in modules:
    from Website import app
    from flask import Response, abort
    from expiring_dict import ExpiringDict

    _transcript_cache = ExpiringDict(ttl=TRANSCRIPT_CACHE_TTL)  # key -> html bytes 或 None（負快取）

    def _transcript_response(html: bytes) -> Response:
        # 逐字稿裡是別人寫的內容，又跟管理面板同網域，所以隔離起來：頁面的指令碼照常運作，
        # 但不能用登入中的身分讀寫本站。不要加 allow-same-origin，加了就等於沒隔離
        return Response(html, mimetype="text/html", headers={
            "Content-Security-Policy": "sandbox allow-scripts allow-downloads allow-popups allow-popups-to-escape-sandbox",
        })

    async def _fetch_transcript_attachment(guild_id: int, message_id: int) -> bytes | None:
        # 從該伺服器自己的設定反查紀錄頻道，並確認頻道屬於該伺服器，
        # 避免此 route 變成任意附件 proxy
        channel_id = get_server_config(guild_id, "ticket_log_channel", None)
        if not channel_id:
            return None
        channel = bot.get_channel(int(channel_id))
        if channel is None or getattr(channel, "guild", None) is None or channel.guild.id != guild_id:
            return None
        # 沒權限就不打 API，避免註定失敗的請求消耗 rate limit
        perms = channel.permissions_for(channel.guild.me)
        if not (perms.view_channel and perms.read_message_history):
            return None
        try:
            message = await channel.fetch_message(message_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return None
        if bot.user is None or message.author.id != bot.user.id:
            return None
        for attachment in message.attachments:
            if attachment.filename.endswith(".html"):
                try:
                    return await attachment.read()
                except discord.HTTPException:
                    return None
        return None

    @app.route("/tickets/<int:guild_id>/<int:message_id>")
    def ticket_transcript_view(guild_id, message_id):
        cache_key = f"{guild_id}:{message_id}"
        if cache_key in _transcript_cache:
            cached = _transcript_cache[cache_key]
            if cached is None:
                abort(404)
            return _transcript_response(cached)

        try:
            html = asyncio.run_coroutine_threadsafe(
                _fetch_transcript_attachment(guild_id, message_id), bot.loop,
            ).result(timeout=15)
        except Exception as e:
            log(f"Failed to read ticket transcript: {e}", module_name="Ticket", level=logging.WARNING)
            return Response(t("ticket.err.transcript_unavailable"), status=503, mimetype="text/plain; charset=utf-8")

        _transcript_cache[cache_key] = html
        if html is None:
            abort(404)
        return _transcript_response(html)


asyncio.run(bot.add_cog(TicketCog(bot)))

if __name__ == "__main__":
    from globalenv import start_bot
    start_bot()
