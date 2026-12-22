import discord
import asyncio
from discord import app_commands
from discord.ext import commands
from globalenv import bot, start_bot, get_server_config, set_server_config
from logger import log
import logging

from i18n import t
from datetime import datetime, timezone
from weakref import WeakValueDictionary


@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
@app_commands.allowed_installs(guilds=True, users=False)
@app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
class AutoPublish(commands.GroupCog, name=app_commands.locale_str("autopublish", i18n_key="cmd.autopublish.autopublish.root.name")):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._publish_locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()
        super().__init__()

    @app_commands.command(name=app_commands.locale_str("view", i18n_key="cmd.autopublish.autopublish.view.name"), description=app_commands.locale_str("View announcement auto-publish settings", i18n_key="cmd.autopublish.autopublish.view.desc"))
    async def view_autopublish_settings(self, interaction: discord.Interaction):
        guild_id = interaction.guild.id if interaction.guild else None
        autopublish_settings = get_server_config(guild_id, "autopublish", {})

        await interaction.response.send_message(
            t("autopublish.msg.status_enabled" if autopublish_settings.get("enabled", False)
              else "autopublish.msg.status_disabled"), ephemeral=True)
        return

    @app_commands.command(name=app_commands.locale_str("settings", i18n_key="cmd.autopublish.autopublish.settings.name"), description=app_commands.locale_str("Configure auto-publishing", i18n_key="cmd.autopublish.autopublish.settings.desc"))
    @app_commands.describe(enable=app_commands.locale_str("Whether to enable auto-publishing", i18n_key="cmd.autopublish.autopublish.settings.param.enable"))
    @app_commands.choices(enable=[
        app_commands.Choice(name=app_commands.locale_str("Enable", i18n_key="cmd.autopublish.autopublish.settings.choice.true"), value="True"),
        app_commands.Choice(name=app_commands.locale_str("Disable", i18n_key="cmd.autopublish.autopublish.settings.choice.false"), value="False"),
    ])
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
    async def set_autopublish(self, interaction: discord.Interaction, enable: str):
        guild_id = interaction.guild.id if interaction.guild else None
        # check bot permissions
        if not interaction.guild.me.guild_permissions.manage_messages:
            await interaction.response.send_message(t("autopublish.err.missing_manage_messages"), ephemeral=True)
            return
        settings = get_server_config(guild_id, "autopublish", {}) or {}
        settings["enabled"] = enable == "True"
        set_server_config(guild_id, "autopublish", settings)
        await interaction.response.send_message(
            t("autopublish.msg.enabled" if enable == "True" else "autopublish.msg.disabled"), ephemeral=True)
        log(f"Auto-publish {'enabled' if enable == 'True' else 'disabled'}.", module_name="AutoPublish", guild=interaction.guild)
        return
    
    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        guild = message.guild
        if guild is None:
            return
        
        if message.channel.type == discord.ChannelType.news:
            if message.reference:
                return  # Ignore replies
            if message.interaction_metadata:
                return  # Ignore interaction messages
            if message.activity:
                return  # Ignore activity messages
            if message.poll:
                return  # Ignore poll messages
            permissions = message.channel.permissions_for(guild.me)
            if not (permissions.manage_messages and permissions.send_messages):
                return

            # Serialize only this channel. A failed or cancelled publish costs no slot.
            async with self._publish_locks.setdefault(message.channel.id, asyncio.Lock()):
                settings = get_server_config(guild.id, "autopublish", {}) or {}
                if not settings.get("enabled"):
                    return
                key = str(message.channel.id)
                hour = datetime.now(timezone.utc).strftime("%Y-%m-%d %H")
                channel = settings.get("channels", {}).get(key, {})
                count = channel.get("hour_published", 0) if channel.get("last_publish") == hour else 0
                if count >= 10:
                    return
                try:
                    await message.publish()
                except Exception as error:
                    log(f"Failed to publish message: {error}", level=logging.ERROR, module_name="AutoPublish", guild=guild)
                    return

                # Other channels and settings can change while Discord processes the request.
                settings = get_server_config(guild.id, "autopublish", {}) or {}
                channel = settings.setdefault("channels", {}).setdefault(key, {})
                channel.update(last_publish=hour, hour_published=count + 1)
                if not set_server_config(guild.id, "autopublish", settings):
                    log("Failed to save publish count", level=logging.ERROR, module_name="AutoPublish", guild=guild)
                log(f"Auto-published message {message.id} in guild {guild.id}", module_name="AutoPublish", guild=guild)


async def setup(client: commands.Bot):
    await client.add_cog(AutoPublish(client))


if __name__ == "__main__":
    asyncio.run(setup(bot))
    start_bot()
