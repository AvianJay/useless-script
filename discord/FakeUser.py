import discord
from discord import app_commands
from discord.ext import commands
from globalenv import get_server_config, set_server_config, get_user_data, set_user_data
from typing import Union
from datetime import datetime, timezone
from logger import log
import asyncio
import hashlib
import logging
import re
import i18n
from i18n import t


def filter_checker(content: str, guild: discord.Guild) -> bool:
    filters = get_server_config(str(guild.id), "fake_user_filters", [])
    for f in filters:
        try:
            if re.search(f, content):
                return True
        except re.error:
            continue
    return False


def check_mentions(content: str) -> bool:
    # 簡單檢查是否有 @everyone、@here 或 <@&role_id> 這類的提及
    if "@everyone" in content or "@here" in content:
        return True
    if re.search(r"<@&\d+>", content):
        return True
    return False


def is_antibeast_enabled(guild: discord.Guild | None) -> bool:
    if guild is None:
        return False

    config = get_server_config(guild.id, "antibeast", {})
    return isinstance(config, dict) and bool(config.get("enabled", False))


def can_send_mass_mentions(interaction: discord.Interaction) -> bool:
    if not interaction.guild or not interaction.channel:
        return False

    channel = interaction.channel
    if not channel.permissions_for(interaction.user).mention_everyone:
        return False
    if not channel.permissions_for(interaction.guild.me).mention_everyone:
        return False

    if is_antibeast_enabled(interaction.guild):
        return interaction.user.guild_permissions.manage_guild
    return True


_DELAY = re.compile(r"\{t(?::([^{}]*))?\}")


def _send_plan(message: str) -> list[tuple[float, str]]:
    """Use the same markers for validation and delivery. {t1} is ordinary text."""
    markers = list(_DELAY.finditer(message))
    if len(markers) > 2:
        raise ValueError(t("fakeuser.err.too_many_delays"))
    start, delay = 0, 0.0
    plan = []
    for marker in [*markers, None]:
        chunk = message[start:marker.start() if marker else None]
        if not chunk.strip():
            raise ValueError(t("fakeuser.err.delay_needs_content") if markers else t("fakeuser.err.empty_content"))
        if len(chunk) > 2000:
            raise ValueError(t("fakeuser.err.chunk_too_long"))
        plan.append((delay, chunk))
        if marker:
            seconds = marker[1]
            if seconds is not None and not re.fullmatch(r"\d+(?:\.\d+)?|\.\d+", seconds):
                raise ValueError(t("fakeuser.err.delay_out_of_range"))
            delay = float(seconds or 0)
            if delay > 2:
                raise ValueError(t("fakeuser.err.delay_out_of_range"))
            start = marker.end()
    return plan


class ConfirmMentionsView(i18n.I18nView):
    def __init__(self, user: Union[discord.User, discord.Member]):
        super().__init__(timeout=30)
        self.user = user
        self.prompt = None
        self.result = None
        self._deciding = False

    async def on_timeout(self):
        self.stop()
        if self.prompt and self.result is None:
            with i18n.use_locale(i18n.resolve_locale(user_id=self.user.id)):
                content = t("fakeuser.msg.confirm_timed_out")
            try:
                await self.prompt.edit(content=content, view=None)
            except discord.HTTPException:
                pass  # An expired/deleted prompt is still a cancellation.

    async def _choose(self, interaction, result, text):
        if interaction.user != self.user:
            await interaction.response.send_message(t("fakeuser.err.not_your_button"), ephemeral=True)
            return
        if self._deciding or self.is_finished():
            await interaction.response.defer()
            return
        self._deciding = True
        try:
            await interaction.response.edit_message(content=text, view=None)
            if not self.is_finished():
                self.result = result
        finally:
            self.stop()

    @discord.ui.button(label=i18n.K("fakeuser.btn.confirm_send"), style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._choose(interaction, True, t("fakeuser.msg.confirmed_with_mentions"))

    @discord.ui.button(label=i18n.K("fakeuser.btn.send_without_mentions"), style=discord.ButtonStyle.secondary)
    async def send_without_mentions(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._choose(interaction, False, t("fakeuser.msg.confirmed_without_mentions"))

    @discord.ui.button(label=i18n.K("fakeuser.btn.cancel_edit"), style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._choose(interaction, None, t("fakeuser.msg.send_cancelled"))


async def _audit(interaction, channel, user, message, *, filtered=False):
    """Record only acknowledged chunks. A history error must not prevent channel auditing."""
    ok = True
    if not filtered:
        try:
            history = get_user_data(interaction.guild.id, user.id, "fakeuser_history", [])
            history = history[-9:] if isinstance(history, list) else []
            history.append({"user": interaction.user.id, "content": message})
            ok = bool(set_user_data(interaction.guild.id, user.id, "fakeuser_history", history))
        except Exception:
            ok = False
    for offset in range(0, len(message), 3500):
        try:
            description = t(
                "fakeuser.value.filtered_log_desc" if filtered else "fakeuser.value.sent_log_desc",
                moderator=interaction.user.mention, target=user.mention, message=message[offset:offset+3500],
            )
            embed = discord.Embed(title=t("fakeuser.embed.log_title"), description=description,
                                  color=discord.Color.red(), timestamp=datetime.now(timezone.utc))
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except Exception:
            ok = False
    log(f"FakeUser target={user.id} filtered={filtered} audit_ok={ok}",
        level=logging.INFO if ok else logging.ERROR, module_name="FakeUser",
        user=interaction.user, guild=interaction.guild)
    return ok


class FakeUser(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
    
    @app_commands.allowed_installs(guilds=True, users=False)
    @app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
    @app_commands.command(name=app_commands.locale_str("fake", i18n_key="cmd.fakeuser.fake.name"), description=app_commands.locale_str("Speak as another user", i18n_key="cmd.fakeuser.fake.desc"))
    @app_commands.describe(user=app_commands.locale_str("The user to impersonate", i18n_key="cmd.fakeuser.fake.param.user"), message=app_commands.locale_str("The message to send", i18n_key="cmd.fakeuser.fake.param.message"))
    async def fake(self, interaction: discord.Interaction, user: Union[discord.User, discord.Member], message: str):
        await interaction.response.defer(ephemeral=True)
        if interaction.channel.permissions_for(interaction.guild.me).manage_webhooks is False:
            await interaction.followup.send(t("fakeuser.err.no_webhook_permission"), ephemeral=True)
            return
        user_last_used = get_user_data(0, str(interaction.user.id), "fake_rate_limit_last", None)
        if user_last_used:
            last_time = datetime.fromisoformat(user_last_used)
            if (datetime.now(timezone.utc) - last_time).total_seconds() < 30:
                log("Fake-user rate limit triggered", module_name="FakeUser", user=interaction.user, guild=interaction.guild)
                await interaction.followup.send(t("fakeuser.err.rate_limited"), ephemeral=True)
                return
        if not set_user_data(0, str(interaction.user.id), "fake_rate_limit_last", datetime.now(timezone.utc).isoformat()):
            await interaction.followup.send(t("common.err.generic"), ephemeral=True)
            return
        guild_id = str(interaction.guild.id) if interaction.guild else None
        log_channel_id = get_server_config(guild_id, "fake_user_log_channel")
        log_channel = interaction.guild.get_channel(log_channel_id) if interaction.guild and log_channel_id else None
        if not log_channel:
            await interaction.followup.send(t("fakeuser.err.not_enabled"), ephemeral=True)
            return
        
        user_blacklist = get_user_data(interaction.guild.id if interaction.guild else 0, user.id, "fake_user_blacklist", [])
        if str(interaction.user.id) in user_blacklist:
            await interaction.followup.send(t("fakeuser.err.target_blacklisted", user=user), ephemeral=True)
            log(f"Attempted to impersonate blacklisted user {user}", module_name="FakeUser", user=interaction.user, guild=interaction.guild)
            return
        elif str(self.bot.user.id) in user_blacklist:
            await interaction.followup.send(t("fakeuser.err.target_blacklisted", user=user), ephemeral=True)
            log(f"Attempted to impersonate blacklisted user {user}", module_name="FakeUser", user=interaction.user, guild=interaction.guild)
            return

        message = message.replace("\\n", "\n")  # 允許使用 \n 來換行

        if filter_checker(message, interaction.guild):
            await _audit(interaction, log_channel, user, message, filtered=True)
            await interaction.followup.send(t("fakeuser.err.filter_triggered"), ephemeral=True)
            return

        try:
            send_plan = _send_plan(message)
        except ValueError as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return

        allowed_mentions = discord.AllowedMentions(everyone=False, roles=False, users=True)
        if check_mentions(message):
            allowed_mentions = discord.AllowedMentions.none()
            if can_send_mass_mentions(interaction):
                view = ConfirmMentionsView(interaction.user)
                view.prompt = await interaction.followup.send(
                    t("fakeuser.msg.confirm_mentions_prompt"), view=view, ephemeral=True, wait=True,
                )
                if await view.wait() or view.result is None:
                    return
                if view.result and can_send_mass_mentions(interaction):
                    allowed_mentions = discord.AllowedMentions(everyone=True, users=True, roles=True)

        sent = []
        webhook = None
        audited = True
        try:
            webhook = await interaction.channel.create_webhook(
                name=user.name, reason=t("fakeuser.audit.impersonate_reason", moderator=interaction.user, target=user),
            )
            avatar_url = user.display_avatar or user.avatar or user.default_avatar
            for delay, chunk in send_plan:
                if delay:
                    await asyncio.sleep(delay)
                await webhook.send(content=chunk, username=user.display_name, avatar_url=avatar_url.url,
                                   allowed_mentions=allowed_mentions, wait=True)
                sent.append(chunk)
        except Exception as error:
            log(f"FakeUser send failed after {len(sent)} chunks: {type(error).__name__}",
                level=logging.ERROR, module_name="FakeUser", user=interaction.user, guild=interaction.guild)
        finally:
            try:
                if sent:
                    audited = await _audit(interaction, log_channel, user, "\n".join(sent))
            finally:
                if webhook is not None:
                    try:
                        await webhook.delete()
                    except Exception as error:
                        log(f"FakeUser webhook cleanup failed: {type(error).__name__}",
                            level=logging.ERROR, module_name="FakeUser", guild=interaction.guild)

        # Private receipts are last. Never replay public sends if this reply fails.
        if len(sent) != len(send_plan):
            receipt = t("fakeuser.msg.incomplete", delivered=len(sent), total=len(send_plan))
        else:
            receipt = t("fakeuser.msg.sent", count=len(sent))
        if not audited:
            receipt += "\n" + t("fakeuser.err.audit_failed")
        await interaction.followup.send(receipt, ephemeral=True)

    @app_commands.allowed_installs(guilds=True, users=False)
    @app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
    @app_commands.command(name=app_commands.locale_str("fake-blacklist", i18n_key="cmd.fakeuser.fake_blacklist.name"), description=app_commands.locale_str("Manage the fake-user blacklist", i18n_key="cmd.fakeuser.fake_blacklist.desc"))
    @app_commands.describe(user=app_commands.locale_str("User to add/remove from the blacklist (pick this bot to mean everyone)", i18n_key="cmd.fakeuser.fake_blacklist.param.user"))
    async def fake_blacklist(self, interaction: discord.Interaction, user: Union[discord.User, discord.Member]):
        guild_id = interaction.guild.id if interaction.guild else None
        blacklist = list(get_user_data(guild_id, interaction.user.id, "fake_user_blacklist", []) or [])
        if str(user.id) in blacklist:
            blacklist.remove(str(user.id))
            added = False
        else:
            blacklist.append(str(user.id))
            added = True
        if not set_user_data(guild_id, interaction.user.id, "fake_user_blacklist", blacklist):
            await interaction.response.send_message(t("common.err.generic"), ephemeral=True)
            return
        if user.id == self.bot.user.id:
            await interaction.response.send_message(t("fakeuser.msg.blacklist_everyone_toggled", action=t("fakeuser.value.blacklist_added") if added else t("fakeuser.value.blacklist_removed")), ephemeral=True)
        else:
            await interaction.response.send_message(t("fakeuser.msg.blacklist_toggled", user=user.mention, action=t("fakeuser.value.blacklist_added") if added else t("fakeuser.value.blacklist_removed")), ephemeral=True)
        log(f"{'Added' if added else 'Removed'} user {user} ({user.id}) {'to' if added else 'from'} the fake-user blacklist", module_name="FakeUser", user=interaction.user, guild=interaction.guild)


def _filter_ref(pattern):
    # An invalid regex prefix cannot collide with a user-provided valid rule.
    return "(?id:" + hashlib.sha256(pattern.encode()).hexdigest()[:24] + ")"


def _filter_pages(filters):
    pages = []
    page = ""
    for pattern in filters:
        line = f"- `{pattern}`"
        if len(pattern) > 100:
            line = f"- `{_filter_ref(pattern)}`\n`{pattern}`"
        if page and len(page) + len(line) + 1 > 1800:
            pages.append(page)
            page = ""
        while len(line) > 1800:
            pages.append(line[:1800])
            line = line[1800:]
        page = f"{page}\n{line}" if page else line
    if page:
        pages.append(page)
    return pages


class FilterPages(i18n.I18nView):
    def __init__(self, pages):
        super().__init__(timeout=180)
        self.pages = pages
        self.index = 0

    def content(self):
        self.prev.disabled = self.index == 0
        self.next.disabled = self.index == len(self.pages) - 1
        return t("fakeuser.value.current_filters", filter_list=self.pages[self.index]) + f"\n({self.index+1}/{len(self.pages)})"

    @discord.ui.button(label=i18n.K("common.btn.prev"))
    async def prev(self, interaction, button):
        self.index = max(0, self.index - 1)
        await interaction.response.edit_message(content=self.content(), view=self, allowed_mentions=discord.AllowedMentions.none())

    @discord.ui.button(label=i18n.K("common.btn.next"))
    async def next(self, interaction, button):
        self.index = min(len(self.pages) - 1, self.index + 1)
        await interaction.response.edit_message(content=self.content(), view=self, allowed_mentions=discord.AllowedMentions.none())


@app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
@app_commands.allowed_installs(guilds=True, users=False)
@app_commands.default_permissions(manage_guild=True)
class FakeAdmin(commands.GroupCog, name=app_commands.locale_str("fake-admin", i18n_key="cmd.fakeuser.fake_admin.root.name"), description=app_commands.locale_str("Fake-user admin commands", i18n_key="cmd.fakeuser.fake_admin.root.desc")):
    def __init__(self, bot):
        self.bot = bot

    async def filter_autocomplete(self, interaction: discord.Interaction, current: str):
        guild_id = str(interaction.guild.id) if interaction.guild else None
        filters = get_server_config(guild_id, "fake_user_filters", [])
        choices = []
        for pattern in filters:
            if current.casefold() not in pattern.casefold():
                continue
            if len(pattern) > 100:
                ref = _filter_ref(pattern)
                choices.append(app_commands.Choice(name=f"{pattern[:64]}… {ref}", value=ref))
            else:
                choices.append(app_commands.Choice(name=pattern, value=pattern))
            if len(choices) == 25:
                break
        return choices

    @app_commands.command(name=app_commands.locale_str("filter", i18n_key="cmd.fakeuser.fake_admin.filter.name"), description=app_commands.locale_str("Configure filters for the fake-user feature", i18n_key="cmd.fakeuser.fake_admin.filter.desc"))
    @app_commands.describe(mode=app_commands.locale_str("What do you want to do?", i18n_key="cmd.fakeuser.fake_admin.filter.param.mode"), regex=app_commands.locale_str("Regex to filter; only needed for add or remove", i18n_key="cmd.fakeuser.fake_admin.filter.param.regex"))
    @app_commands.choices(mode=[
        app_commands.Choice(name=app_commands.locale_str("Add filter", i18n_key="cmd.fakeuser.fake_admin.filter.choice.add"), value="add"),
        app_commands.Choice(name=app_commands.locale_str("Remove filter", i18n_key="cmd.fakeuser.fake_admin.filter.choice.remove"), value="remove"),
        app_commands.Choice(name=app_commands.locale_str("View filters", i18n_key="cmd.fakeuser.fake_admin.filter.choice.view"), value="view")
    ])
    @app_commands.autocomplete(regex=filter_autocomplete)
    async def filter(self, interaction: discord.Interaction, mode: str, regex: str = None):
        guild_id = str(interaction.guild.id) if interaction.guild else None
        filters = list(get_server_config(guild_id, "fake_user_filters", []) or [])
        if mode == "add":
            if not regex:
                await interaction.response.send_message(t("fakeuser.err.regex_required_add"), ephemeral=True)
                return
            if regex in filters:
                await interaction.response.send_message(t("fakeuser.err.filter_already_exists"), ephemeral=True)
                return
            # 簡單驗證正則表達式是否有效
            try:
                re.compile(regex)
            except re.error:
                await interaction.response.send_message(t("fakeuser.err.invalid_regex"), ephemeral=True)
                return
            filters.append(regex)
            if not set_server_config(guild_id, "fake_user_filters", filters):
                await interaction.response.send_message(t("common.err.generic"), ephemeral=True)
                return
            await interaction.response.send_message(t("fakeuser.msg.filter_added", regex=regex[:1800]), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            log(f"Added fake-user filter {_filter_ref(regex)}", module_name="FakeAdmin", user=interaction.user, guild=interaction.guild)
        elif mode == "remove":
            if not regex:
                await interaction.response.send_message(t("fakeuser.err.regex_required_remove"), ephemeral=True)
                return
            if regex.startswith("(?id:"):
                regex = next((f for f in filters if _filter_ref(f) == regex), None)
            if regex not in filters:
                await interaction.response.send_message(t("fakeuser.err.filter_not_found"), ephemeral=True)
                return
            filters.remove(regex)
            if not set_server_config(guild_id, "fake_user_filters", filters):
                await interaction.response.send_message(t("common.err.generic"), ephemeral=True)
                return
            await interaction.response.send_message(t("fakeuser.msg.filter_removed", regex=regex[:1800]), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
            log(f"Removed fake-user filter {_filter_ref(regex)}", module_name="FakeAdmin", user=interaction.user, guild=interaction.guild)
        else:
            if not filters:
                await interaction.response.send_message(t("fakeuser.value.no_filters"), ephemeral=True)
                return
            view = FilterPages(_filter_pages(filters))
            await interaction.response.send_message(
                view.content(), ephemeral=True, view=view if len(view.pages) > 1 else None,
                allowed_mentions=discord.AllowedMentions.none(),
            )

    @app_commands.allowed_installs(guilds=True, users=False)
    @app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.command(name=app_commands.locale_str("log-channel", i18n_key="cmd.fakeuser.fake_admin.log_channel.name"), description=app_commands.locale_str("Set the fake-user log channel", i18n_key="cmd.fakeuser.fake_admin.log_channel.desc"))
    @app_commands.describe(channel=app_commands.locale_str("The log channel to set; leave empty to disable this feature", i18n_key="cmd.fakeuser.fake_admin.log_channel.param.channel"))
    async def fakeuser(self, interaction: discord.Interaction, channel: discord.TextChannel = None):
        guild_id = str(interaction.guild.id) if interaction.guild else None
        if channel and not channel.permissions_for(interaction.guild.me).send_messages:
            await interaction.response.send_message(t("fakeuser.err.no_send_permission"), ephemeral=True)
            return
        if not set_server_config(guild_id, "fake_user_log_channel", channel.id if channel else None):
            await interaction.response.send_message(t("common.err.generic"), ephemeral=True)
            return
        if channel:
            await interaction.response.send_message(t("fakeuser.msg.log_channel_set", channel=channel.mention), ephemeral=True)
            log(f"Set fake-user log channel to {channel} ({channel.id})", module_name="FakeUser", user=interaction.user, guild=interaction.guild)
        else:
            await interaction.response.send_message(t("fakeuser.msg.disabled"), ephemeral=True)
            log("Disabled the fake-user feature", module_name="FakeUser", user=interaction.user, guild=interaction.guild)


async def setup(client: commands.Bot):
    await client.add_cog(FakeUser(client))
    await client.add_cog(FakeAdmin(client))
