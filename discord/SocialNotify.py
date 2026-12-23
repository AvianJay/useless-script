"""Yee's private /social subscription manager."""
import asyncio
import time

import discord
from discord import app_commands, ui
from discord.ext import commands

import i18n
from database import DB_PATH
from globalenv import bot, config, get_server_config, modules, on_close_tasks, start_bot
from i18n import t
from social_notify.models import SocialError, Source
from social_notify.render import PLATFORMS, destination, render, safe, validate_template
from social_notify.service import Service
from social_notify.store import Store

PAGE = 10
NONE = discord.AllowedMentions.none()


async def error(interaction, key):
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    await send(t(f"social.error.{key}"), ephemeral=True, allowed_mentions=NONE)


async def authorized(interaction, guild_id, owner):
    if (not interaction.guild or interaction.guild.id != guild_id or not interaction.is_guild_integration()
            or interaction.user.id != owner or not interaction.user.guild_permissions.manage_guild):
        await error(interaction, "denied")
        return False
    return True


def relative(value):
    return f"<t:{int(value)}:R>" if value else "—"


class PrivateView(ui.View):
    def __init__(self, service, interaction):
        super().__init__(timeout=300)
        self.service = service
        self.guild_id = interaction.guild.id
        self.owner = interaction.user.id

    async def interaction_check(self, interaction):
        return await authorized(interaction, self.guild_id, self.owner)

    async def on_error(self, interaction, exc, item):
        if isinstance(exc, SocialError):
            await error(interaction, str(exc))
        else:
            await super().on_error(interaction, exc, item)

    def button(self, key, callback, style=discord.ButtonStyle.secondary, row=3):
        button = ui.Button(label=t(f"social.{key}"), style=style, row=row)
        button.callback = callback
        self.add_item(button)


async def show_list(service, interaction, page=0):
    rows = await service.store.subscriptions(interaction.guild.id)
    page = min(page, max(0, (len(rows) - 1) // PAGE))
    view = Subscriptions(service, interaction, rows, page) if rows else None
    content = t("social.list", page=page + 1, pages=(len(rows) + PAGE - 1) // PAGE) if rows else t("social.empty")
    await interaction.edit_original_response(content=content, embed=None, view=view, allowed_mentions=NONE)


class Subscriptions(PrivateView):
    def __init__(self, service, interaction, rows, page):
        super().__init__(service, interaction)
        self.page = page
        self.rows = rows[page * PAGE:(page + 1) * PAGE]
        options = []
        for index, item in enumerate(self.rows):
            channel = interaction.guild.get_channel(item["channel_id"])
            status = t("social.paused" if item["reason"] else "social.active")
            options.append(discord.SelectOption(
                label=f"{PLATFORMS[item['platform']]} · {item['name']}"[:100],
                value=str(index), description=f"#{channel.name if channel else item['channel_id']} · {status}"[:100]))
        self.select = ui.Select(options=options, placeholder=t("social.choose"), row=0)
        self.select.callback = self.open
        self.add_item(self.select)
        if page:
            self.button("previous", self.previous)
        if len(rows) > (page + 1) * PAGE:
            self.button("next", self.next)

    async def open(self, interaction):
        item = self.rows[int(self.select.values[0])]
        source = Source(item["platform"], item["external_id"], item["name"], item["handle"])
        await Editor(self.service, interaction, source, item["channel_id"], item, self.page).preview(interaction)

    async def previous(self, interaction):
        await interaction.response.defer()
        await show_list(self.service, interaction, self.page - 1)

    async def next(self, interaction):
        await interaction.response.defer()
        await show_list(self.service, interaction, self.page + 1)


class Template(ui.Modal):
    def __init__(self, editor):
        super().__init__(title=t("social.template"))
        self.editor = editor
        self.text = ui.TextInput(placeholder="{author} · {title} {url}", default=editor.template,
                                 max_length=500, required=False, style=discord.TextStyle.paragraph)
        self.add_item(ui.Label(text=t("social.pattern"), component=self.text))

    async def on_submit(self, interaction):
        if not await self.editor.interaction_check(interaction):
            return
        try:
            validate_template(self.text.value)
        except SocialError as exc:
            return await error(interaction, str(exc))
        self.editor.template = self.text.value
        await self.editor.preview(interaction)


class Editor(PrivateView):
    def __init__(self, service, interaction, source, channel, current=None, page=0):
        super().__init__(service, interaction)
        self.source = source
        self.channel = channel
        self.current = current or {}
        self.page = page
        self.template = self.current.get("template", "")
        self.role = self.current.get("role_id")
        self.warned = False
        provider = service.providers.get(source.platform)
        choices = provider.kinds if provider else ()
        self.kinds = self.current["kinds"].split(",") if current else list(choices[:1])
        if choices:
            options = [discord.SelectOption(label=t(f"social.kind.{kind}"), value=kind,
                                             default=kind in self.kinds) for kind in choices]
            self.events = ui.Select(options=options, min_values=1, max_values=len(options),
                                    placeholder=t("social.events"), row=0)
            self.events.callback = self.set_events
            self.add_item(self.events)
            self.roles = ui.RoleSelect(placeholder=t("social.mention"), min_values=0, row=1)
            self.roles.callback = self.set_role
            self.add_item(self.roles)
            self.channels = ui.ChannelSelect(channel_types=[discord.ChannelType.text, discord.ChannelType.news],
                                             placeholder=t("social.destination"), row=2)
            self.channels.callback = self.set_channel
            self.add_item(self.channels)
            self.button("template", self.customize)
            self.button("clear", self.clear_role)
            self.button("resume" if self.current.get("reason") else "save", self.save, discord.ButtonStyle.success)
        if current:
            if not current["reason"]:
                self.button("pause", self.pause, row=4)
            self.button("remove", self.confirm_remove, discord.ButtonStyle.danger, row=4)
        self.button("back", self.back, row=4)

    async def set_events(self, interaction):
        self.kinds = list(self.events.values)
        for option in self.events.options:
            option.default = option.value in self.kinds
        await self.preview(interaction)

    async def set_role(self, interaction):
        role = self.roles.values[0].id if self.roles.values else None
        destination(interaction.guild, self.channel, role, interaction.user)
        self.role = role
        await self.preview(interaction)

    async def clear_role(self, interaction):
        self.role = None
        await self.preview(interaction)

    async def set_channel(self, interaction):
        channel = self.channels.values[0].id
        destination(interaction.guild, channel, self.role, interaction.user)
        self.channel = channel
        await self.preview(interaction)

    async def customize(self, interaction):
        await interaction.response.send_modal(Template(self))

    def publishes(self, guild):
        channel = guild.get_channel(self.channel)
        return bool(channel and channel.type == discord.ChannelType.news and "AutoPublish" in modules
                    and get_server_config(guild.id, "autopublish", {}).get("enabled"))

    async def preview(self, interaction):
        source = self.source
        kind = self.kinds[0]
        item = self.current
        self.warned = self.publishes(interaction.guild)
        lines = [t("social.preview", platform=PLATFORMS[source.platform], name=safe(source.name, 100),
                   channel=self.channel, role=f"<@&{self.role}>" if self.role else t("social.none"),
                   events=", ".join(t(f"social.kind.{k}") for k in self.kinds))]
        if item:
            lines.append(t("social.history", check=relative(item["last_ok"]), sent=relative(item["last_sent"])))
            if item["reason"]:
                lines.append(t("social.paused") + " · " + t(f"social.error.{item['reason']}"))
            if item["error"]:
                lines.append(t(f"social.error.{item['error']}"))
            if item["review"]:
                lines.append(t("social.review"))
            if item["gap_at"]:
                lines.append(t("social.gap", time=relative(item["gap_at"])))
        if self.warned:
            lines.append(t("social.warning"))
        if source.platform not in self.service.providers:
            lines.append(t("social.error.disabled"))
        urls = {"youtube": f"https://www.youtube.com/channel/{source.external_id}",
                "instagram": f"https://www.instagram.com/{source.handle}/",
                "twitch": f"https://www.twitch.tv/{source.handle}"}
        async with i18n.guild_scope(self.guild_id):
            example = render(dict(platform=source.platform, kind=kind, name=source.name, id=0, item_id="preview",
                                  title=t("social.example"), published=time.time(), url=urls[source.platform],
                                  template=self.template, thumbnail=""))
        edit = interaction.edit_original_response if interaction.response.is_done() else interaction.response.edit_message
        await edit(content="\n".join(lines), embed=example["embed"], view=self, allowed_mentions=NONE)

    async def save(self, interaction):
        destination(interaction.guild, self.channel, self.role, interaction.user)
        validate_template(self.template)
        provider = self.service.providers.get(self.source.platform)
        if not provider or not set(self.kinds).issubset(provider.kinds):
            raise SocialError("disabled")
        if self.publishes(interaction.guild) and not self.warned:
            return await self.preview(interaction)
        await interaction.response.defer()
        if self.current.get("reason") == "changed":
            resolved = await self.service.resolve("@" + self.source.handle, self.source.platform)
            if resolved.external_id != self.source.external_id:
                raise SocialError("changed")
        sub_id = self.current.get("id")
        async with self.service.lock(sub_id or 0):
            await self.service.store.save(self.source, self.guild_id, self.channel, self.owner,
                                          self.kinds, self.role, self.template, self.service.clock(),
                                          sub_id=sub_id, revision=self.current.get("revision"))
        await interaction.edit_original_response(content=t("social.saved"), embed=None, view=None)
        self.stop()

    async def disable(self, interaction, reason):
        await interaction.response.defer()
        async with self.service.lock(self.current["id"]):
            await self.service.store.disable(self.guild_id, self.current["id"], self.current["revision"], reason)
        await show_list(self.service, interaction, self.page)
        self.stop()

    async def pause(self, interaction):
        await self.disable(interaction, "manual")

    async def confirm_remove(self, interaction):
        self.clear_items()
        self.button("confirm", self.remove, discord.ButtonStyle.danger)
        self.button("back", self.back)
        await interaction.response.edit_message(content=t("social.sure", name=safe(self.source.name, 100),
                                                        channel=self.channel), embed=None, view=self, allowed_mentions=NONE)

    async def remove(self, interaction):
        await self.disable(interaction, None)

    async def back(self, interaction):
        await interaction.response.defer()
        await show_list(self.service, interaction, self.page)
        self.stop()


@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
@app_commands.allowed_installs(guilds=True, users=False)
@app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
class SocialNotify(commands.GroupCog,
                   group_name=app_commands.locale_str("social", i18n_key="cmd.social.root.name"),
                   group_description=app_commands.locale_str("Social notifications", i18n_key="cmd.social.root.desc")):
    def __init__(self, bot):
        self.bot = bot
        callback = config("website_url", "") if "Website" in modules else ""
        self.service = Service(bot, Store(DB_PATH), callback)
        super().__init__()

    async def cog_load(self):
        on_close_tasks.add(self.service.close)
        if self.bot.is_ready():
            await self.service.start()

    @commands.Cog.listener()
    async def on_ready(self):
        await self.service.start()

    async def cog_unload(self):
        on_close_tasks.discard(self.service.close)
        await self.service.close()

    @app_commands.command(name=app_commands.locale_str("add", i18n_key="cmd.social.add.name"),
                          description=app_commands.locale_str("Preview a subscription", i18n_key="cmd.social.add.desc"))
    @app_commands.describe(
        url=app_commands.locale_str("Creator URL, YouTube channel ID or @handle", i18n_key="cmd.social.add.param.url"),
        channel=app_commands.locale_str("Notification channel", i18n_key="cmd.social.add.param.channel"),
        platform=app_commands.locale_str("Required for @handles", i18n_key="cmd.social.add.param.platform"))
    @app_commands.choices(platform=[app_commands.Choice(name=name, value=key) for key, name in PLATFORMS.items()])
    async def add(self, interaction: discord.Interaction, url: str, channel: discord.TextChannel, platform: str = None):
        if not await authorized(interaction, interaction.guild_id, interaction.user.id):
            return
        await interaction.response.defer(ephemeral=True)
        try:
            destination(interaction.guild, channel.id, actor=interaction.user)
            source = await self.service.resolve(url, platform)
            rows = await self.service.store.subscriptions(interaction.guild_id)
            current = next((r for r in rows if r["external_id"] == source.external_id
                            and r["platform"] == source.platform and r["channel_id"] == channel.id), None)
            await Editor(self.service, interaction, source, channel.id, current).preview(interaction)
        except SocialError as exc:
            await error(interaction, str(exc))

    @app_commands.command(name=app_commands.locale_str("list", i18n_key="cmd.social.list.name"),
                          description=app_commands.locale_str("Manage subscriptions", i18n_key="cmd.social.list.desc"))
    async def list_subscriptions(self, interaction: discord.Interaction):
        if await authorized(interaction, interaction.guild_id, interaction.user.id):
            await interaction.response.defer(ephemeral=True)
            await show_list(self.service, interaction)


asyncio.run(bot.add_cog(SocialNotify(bot)))

if __name__ == "__main__":
    start_bot()
