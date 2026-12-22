import discord
from discord import app_commands
from globalenv import bot, start_bot, set_server_config, get_server_config, get_server_config_i18n
import i18n
from i18n import t
from discord.ext import commands
import asyncio
import random
from logger import log
import logging
import os
from weakref import WeakValueDictionary


@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
@app_commands.checks.bot_has_permissions(manage_channels=True, move_members=True)
@app_commands.allowed_installs(guilds=True, users=False)
@app_commands.allowed_contexts(guilds=True, dms=False, private_channels=False)
class DynamicVoice(commands.GroupCog, name=app_commands.locale_str("dynamic-voice", i18n_key="cmd.dynamicvoice.dynamic_voice.root.name")):
    def __init__(self, bot):
        self.bot = bot
        self._guild_locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()

    @app_commands.command(name=app_commands.locale_str("setup", i18n_key="cmd.dynamicvoice.dynamic_voice.setup.name"), description=app_commands.locale_str("Set up dynamic voice channels", i18n_key="cmd.dynamicvoice.dynamic_voice.setup.desc"))
    @app_commands.describe(channel=app_commands.locale_str("Choose a channel", i18n_key="cmd.dynamicvoice.dynamic_voice.setup.param.channel"), channel_category=app_commands.locale_str("Choose a channel category", i18n_key="cmd.dynamicvoice.dynamic_voice.setup.param.channel_category"), channel_name=app_commands.locale_str("Channel name template ({user} inserts the user's name)", i18n_key="cmd.dynamicvoice.dynamic_voice.setup.param.channel_name"))
    @app_commands.checks.has_permissions(administrator=True)
    async def setup(self, interaction: discord.Interaction, channel: discord.VoiceChannel, channel_category: discord.CategoryChannel, channel_name: str | None = None):
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild.id
        # set channel limit
        play_audio_enabled = get_server_config(guild_id, "dynamic_voice_play_audio", False)
        warn = ""
        try:
            await channel.edit(user_limit=2 if play_audio_enabled else 1)
        except Exception as e:
            log(f"Failed to set the user limit of channel '{channel.name}' to 1: {e}", level=logging.WARNING, module_name="DynamicVoice", guild=interaction.guild)
            warn = t("dynamicvoice.warn.user_limit_failed", channel=channel.name) + "\n"
        # check bot permissions
        if not channel.guild.me.guild_permissions.manage_channels or not channel.guild.me.guild_permissions.move_members:
            await interaction.followup.send(t("dynamicvoice.err.missing_perms") + f"\n- {warn}", ephemeral=True)
            return
        # Save configuration to database
        set_server_config(guild_id, "dynamic_voice_channel", channel.id)
        set_server_config(guild_id, "dynamic_voice_channel_category", channel_category.id)
        # 沒指定就存 None，讓讀取端每次用當下的伺服器語言解析預設值；
        # 存渲染後的字串會把語言凍結在設定當下。
        set_server_config(guild_id, "dynamic_voice_channel_name", channel_name)
        # print(f"[+] Set up dynamic voice channel in guild {guild_id}, channel {channel.id}, category {channel_category.id}, name {channel_name}")
        log(f"Dynamic voice set up in guild {guild_id}: channel {channel.id}, category {channel_category.id}, name {channel_name}", module_name="DynamicVoice", guild=interaction.guild)
        await interaction.followup.send(
            t("dynamicvoice.msg.setup_done", channel=channel.mention, category=channel_category.name)
            + f"\n- {warn}", ephemeral=True)

    @app_commands.command(name=app_commands.locale_str("disable", i18n_key="cmd.dynamicvoice.dynamic_voice.disable.name"), description=app_commands.locale_str("Disable dynamic voice channels", i18n_key="cmd.dynamicvoice.dynamic_voice.disable.desc"))
    @app_commands.checks.has_permissions(administrator=True)
    async def disable(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild.id
        # Remove configuration from database
        set_server_config(guild_id, "dynamic_voice_channel", None)
        set_server_config(guild_id, "dynamic_voice_channel_category", None)
        set_server_config(guild_id, "dynamic_voice_channel_name", None)
        log("Dynamic voice disabled", module_name="DynamicVoice", guild=interaction.guild)
        await interaction.followup.send(t("dynamicvoice.msg.disabled"), ephemeral=True)
    
    @app_commands.command(name=app_commands.locale_str("play-audio", i18n_key="cmd.dynamicvoice.dynamic_voice.play_audio.name"), description=app_commands.locale_str("Play a sound before switching dynamic voice channels", i18n_key="cmd.dynamicvoice.dynamic_voice.play_audio.desc"))
    @app_commands.describe(enable=app_commands.locale_str("Whether to play a sound before entering the channel", i18n_key="cmd.dynamicvoice.dynamic_voice.play_audio.param.enable"))
    @app_commands.choices(enable=[
        app_commands.Choice(name=app_commands.locale_str("Enable", i18n_key="cmd.dynamicvoice.dynamic_voice.play_audio.choice.true"), value="True"),
        app_commands.Choice(name=app_commands.locale_str("Disable", i18n_key="cmd.dynamicvoice.dynamic_voice.play_audio.choice.false"), value="False")
    ])
    @app_commands.checks.has_permissions(administrator=True)
    async def play_audio(self, interaction: discord.Interaction, enable: str):
        enable = (enable == "True")
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild.id
        # connect to voice channel and standby to play audio when user joins the dynamic voice channel
        if enable:
            channel_id = get_server_config(guild_id, "dynamic_voice_channel")
            if not channel_id:
                await interaction.followup.send(t("dynamicvoice.err.not_set_up"), ephemeral=True)
                return
            channel = interaction.guild.get_channel(channel_id)
            if not channel:
                await interaction.followup.send(t("dynamicvoice.err.channel_missing"), ephemeral=True)
                return
            # check bot permissions
            if not channel.guild.me.guild_permissions.connect or not channel.guild.me.guild_permissions.speak:
                await interaction.followup.send(t("dynamicvoice.err.missing_voice_perms"), ephemeral=True)
                return
            # try:
            #     await channel.connect()
            # except Exception as e:
            #     log(f"無法連接到頻道 '{channel.name}': {e}", level=logging.ERROR, module_name="DynamicVoice", guild=interaction.guild)
            #     await interaction.followup.send(f"錯誤：無法連接到語音頻道 '{channel.name}'。", ephemeral=True)
            #     return
            # set voice channel limit members to 1
            try:
                await channel.edit(user_limit=1)
            except Exception as e:
                log(f"Failed to set the user limit for channel '{channel.name}': {e}", level=logging.ERROR, module_name="DynamicVoice", guild=interaction.guild)
        else:
            channel_id = get_server_config(guild_id, "dynamic_voice_channel")
            if not channel_id:
                await interaction.followup.send(t("dynamicvoice.err.not_set_up"), ephemeral=True)
                return
            channel = interaction.guild.get_channel(channel_id)
            voice_client = discord.utils.get(self.bot.voice_clients, guild=channel.guild)
            if voice_client and voice_client.is_connected():
                await voice_client.disconnect()
                log(f"Disconnected from channel '{channel.name}'", module_name="DynamicVoice", guild=interaction.guild)
            try:
                await channel.edit(user_limit=1)
            except Exception as e:
                log(f"Failed to set user limit for channel '{channel.name}': {e}", level=logging.ERROR, module_name="DynamicVoice", guild=interaction.guild)
        set_server_config(guild_id, "dynamic_voice_play_audio", enable)
        log(f"Dynamic voice join sound {'enabled' if enable else 'disabled'}.", module_name="DynamicVoice", guild=interaction.guild)
        await interaction.followup.send(
            t("dynamicvoice.msg.play_audio_enabled" if enable else "dynamicvoice.msg.play_audio_disabled"),
            ephemeral=True)
    
    # @app_commands.command(name=app_commands.locale_str("blacklist"), description="設定動態語音頻道黑名單")
    # async def blacklist(self, interaction: discord.Interaction, user: discord.User):
    #     guild_id = interaction.guild.id
    #     blacklisted_users = get_server_config(guild_id, "dynamic_voice_blacklist", [])
    #     if user.id in blacklisted_users:
    #         await interaction.followup.send("該用戶已在黑名單中。", ephemeral=True)
    #         return
    #     blacklisted_users.append(user.id)
    #     set_server_config(guild_id, "dynamic_voice_blacklist", blacklisted_users)
    #     await interaction.followup.send("已將該用戶加入黑名單。", ephemeral=True)

    # @app_commands.command(name=app_commands.locale_str("unblacklist"), description="移除動態語音頻道黑名單")
    # async def unblacklist(self, interaction: discord.Interaction, user: discord.User):
    #     guild_id = interaction.guild.id
    #     blacklisted_users = get_server_config(guild_id, "dynamic_voice_blacklist", [])
    #     if user.id not in blacklisted_users:
    #         await interaction.followup.send("該用戶不在黑名單中。", ephemeral=True)
    #         return
    #     blacklisted_users.remove(user.id)
    #     set_server_config(guild_id, "dynamic_voice_blacklist", blacklisted_users)
    #     await interaction.followup.send("已將該用戶移除黑名單。", ephemeral=True)
    
    @app_commands.command(name=app_commands.locale_str("blacklist-role", i18n_key="cmd.dynamicvoice.dynamic_voice.blacklist_role.name"), description=app_commands.locale_str("Set a dynamic voice channel blacklist role", i18n_key="cmd.dynamicvoice.dynamic_voice.blacklist_role.desc"))
    async def blacklist_role(self, interaction: discord.Interaction, role: discord.Role):
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild.id
        blacklisted_roles = get_server_config(guild_id, "dynamic_voice_blacklist_roles", [])
        if role.id in blacklisted_roles:
            await interaction.followup.send(t("dynamicvoice.err.role_already_blacklisted"), ephemeral=True)
            return
        blacklisted_roles.append(role.id)
        set_server_config(guild_id, "dynamic_voice_blacklist_roles", blacklisted_roles)
        await interaction.followup.send(t("dynamicvoice.msg.role_blacklisted"), ephemeral=True)
        log(f"Role {role.name} added to the blacklist", module_name="DynamicVoice", user=interaction.user, guild=interaction.guild)
    
    @app_commands.command(name=app_commands.locale_str("unblacklist-role", i18n_key="cmd.dynamicvoice.dynamic_voice.unblacklist_role.name"), description=app_commands.locale_str("Remove a dynamic voice channel blacklist role", i18n_key="cmd.dynamicvoice.dynamic_voice.unblacklist_role.desc"))
    async def unblacklist_role(self, interaction: discord.Interaction, role: discord.Role):
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild.id
        blacklisted_roles = get_server_config(guild_id, "dynamic_voice_blacklist_roles", [])
        if role.id not in blacklisted_roles:
            await interaction.followup.send(t("dynamicvoice.err.role_not_blacklisted"), ephemeral=True)
            return
        blacklisted_roles.remove(role.id)
        set_server_config(guild_id, "dynamic_voice_blacklist_roles", blacklisted_roles)
        await interaction.followup.send(t("dynamicvoice.msg.role_unblacklisted"), ephemeral=True)
        log(f"Role {role.name} removed from the blacklist", module_name="DynamicVoice", user=interaction.user, guild=interaction.guild)
    
    @app_commands.command(name=app_commands.locale_str("view-blacklist-roles", i18n_key="cmd.dynamicvoice.dynamic_voice.view_blacklist_roles.name"), description=app_commands.locale_str("View dynamic voice channel blacklist roles", i18n_key="cmd.dynamicvoice.dynamic_voice.view_blacklist_roles.desc"))
    async def view_blacklist_roles(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        guild_id = interaction.guild.id
        blacklisted_roles = get_server_config(guild_id, "dynamic_voice_blacklist_roles", [])
        if not blacklisted_roles:
            await interaction.followup.send(t("dynamicvoice.msg.blacklist_empty"), ephemeral=True)
            return
        role_mentions = []
        for role_id in blacklisted_roles:
            role = interaction.guild.get_role(role_id)
            if role:
                role_mentions.append(role.mention)
            else:
                role_mentions.append(t("dynamicvoice.msg.deleted_role", role_id=role_id))
        await interaction.followup.send(
            t("dynamicvoice.msg.blacklist_header") + "\n" + "\n".join(role_mentions), ephemeral=True)

    @staticmethod
    def _in_lobby(member, channel_id: int) -> bool:
        current = getattr(member.voice, "channel", None)
        return current is not None and current.id == channel_id

    @staticmethod
    def _join_sound_path():
        folder = os.path.join(os.path.dirname(__file__), "assets", "dynamic_voice_audio")
        if os.path.isdir(folder):
            files = [f for f in os.listdir(folder) if f.endswith((".mp3", ".wav", ".ogg"))]
            if files:
                return os.path.join(folder, random.choice(files))
        return f"assets/dynamic_voice_join_{random.randint(1, 7)}.mp3"

    async def _play_join_sound(self, member, lobby):
        # Only use the connection we opened, never an existing music player.
        if member.guild.voice_client or not self._in_lobby(member, lobby.id):
            return
        voice = None
        try:
            voice = await lobby.connect()
            await asyncio.sleep(1)
            path = await asyncio.to_thread(self._join_sound_path)
            if not self._in_lobby(member, lobby.id) or not voice.is_connected() or voice.is_playing():
                return
            voice.play(discord.FFmpegPCMAudio(path))
            while voice.is_playing():
                if not self._in_lobby(member, lobby.id):
                    voice.stop()
                    break
                await asyncio.sleep(0.1)
        except Exception as e:
            log(f"Failed to play the join sound: {e}", level=logging.ERROR, module_name="DynamicVoice", guild=member.guild)
        finally:
            if voice is not None:
                try:
                    await voice.disconnect()
                except Exception as e:
                    log(f"Failed to disconnect join sound: {e}", level=logging.WARNING, module_name="DynamicVoice", guild=member.guild)

    async def _prepare_and_move(self, member, lobby, channel, blacklisted_roles):
        guild = member.guild
        await channel.set_permissions(member, manage_channels=True, create_events=True, use_embedded_activities=True)
        for role_id in blacklisted_roles:
            role = guild.get_role(role_id)
            if role:
                await channel.set_permissions(role, connect=False, send_messages=False, create_private_threads=False, create_public_threads=False)
        await channel.set_permissions(guild.default_role, manage_channels=False, create_events=False, manage_webhooks=False, mention_everyone=False, use_external_apps=False)
        if get_server_config(guild.id, "dynamic_voice_play_audio", False):
            await self._play_join_sound(member, lobby)

        # The event's after.channel is a snapshot, not the member's current room.
        if not self._in_lobby(member, lobby.id) or get_server_config(guild.id, "dynamic_voice_channel") != lobby.id:
            return False
        await member.move_to(channel)
        return True

    async def _cleanup_empty(self, guild, *, created=None, moved=False):
        """Called under the guild lock. Keep failures tracked for the next sweep."""
        tracked = get_server_config(guild.id, "created_dynamic_channels", []) or []
        if not tracked:
            return
        lobby_id = get_server_config(guild.id, "dynamic_voice_channel")
        removed = set()
        for channel_id in dict.fromkeys(tracked):
            # Don't delete an entry channel or a just-occupied room before
            # Discord's voice state update reaches the cache.
            if channel_id == lobby_id or (moved and channel_id == created.id):
                continue
            try:
                channel = created if created and created.id == channel_id else guild.get_channel(channel_id)
                if channel is None:
                    # Only a confirmed 404 is final. An uncached channel's
                    # member list is not a reliable reason to delete it.
                    await guild.fetch_channel(channel_id)
                    continue
                if channel.members:
                    continue
                await channel.delete()
            except discord.NotFound:
                pass
            except Exception as e:
                log(f"Failed to clean up dynamic voice channel {channel_id}: {e}", level=logging.WARNING, module_name="DynamicVoice", guild=guild)
                continue
            removed.add(channel_id)
        if removed:
            set_server_config(guild.id, "created_dynamic_channels", [cid for cid in tracked if cid not in removed])

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        if before.channel == after.channel:
            return
        guild = member.guild
        if not get_server_config(guild.id, "dynamic_voice_channel"):
            return
        # Serialize channel setup and sweeps so cleanup never sees half-built rooms
        # or overwrites a concurrent update to created_dynamic_channels.
        async with self._guild_locks.setdefault(guild.id, asyncio.Lock()):
            lobby_id = get_server_config(guild.id, "dynamic_voice_channel")
            created = None
            moved = False
            try:
                if (not lobby_id or not after.channel or after.channel.id != lobby_id
                        or member.id == guild.me.id or not self._in_lobby(member, lobby_id)):
                    return
                blacklisted = get_server_config(guild.id, "dynamic_voice_blacklist_roles", [])
                locale = i18n.resolve_locale(guild_id=guild.id)
                if any(role.id in blacklisted for role in member.roles):
                    await member.move_to(None, reason=t("dynamicvoice.audit.blacklisted", locale=locale))
                    return
                category_id = get_server_config(guild.id, "dynamic_voice_channel_category")
                category = guild.get_channel(category_id) if category_id else None
                template = get_server_config_i18n(
                    guild.id, "dynamic_voice_channel_name", "panel.dynamicvoice.dynamic_voice_channel_name.default",
                    locale=locale,
                )
                created = await guild.create_voice_channel(
                    name=template.format(user=member.name), category=category, bitrate=guild.bitrate_limit,
                    overwrites=category.overwrites if category else None,
                )
                tracked = get_server_config(guild.id, "created_dynamic_channels", []) or []
                if set_server_config(guild.id, "created_dynamic_channels", [*tracked, created.id]) is False:
                    if not created.members:
                        await created.delete()
                    raise RuntimeError("Could not track new dynamic voice channel")
                if self._in_lobby(member, lobby_id):
                    moved = await self._prepare_and_move(member, after.channel, created, blacklisted)
            except Exception as e:
                log(f"Failed to set up dynamic voice for {member.id}: {e}", level=logging.ERROR, module_name="DynamicVoice", guild=guild)
            finally:
                await self._cleanup_empty(guild, created=created, moved=moved)

    @commands.Cog.listener()
    async def on_ready(self):
        for guild in self.bot.guilds:
            guild_id = guild.id
            play_audio_enabled = get_server_config(guild_id, "dynamic_voice_play_audio", False)
            channel_id = get_server_config(guild_id, "dynamic_voice_channel")
            if channel_id and not guild.unavailable:
                async with self._guild_locks.setdefault(guild_id, asyncio.Lock()):
                    await self._cleanup_empty(guild)
            if play_audio_enabled and channel_id:
                channel = guild.get_channel(channel_id)
                if channel:
                    if channel.user_limit != 1:
                        await channel.edit(user_limit=1)
                # if channel:
                #     try:
                #         await channel.connect()
                #         log(f"已連接到 '{channel.name}'", module_name="DynamicVoice", guild=guild)
                #     except Exception as e:
                #         log(f"無法連接到頻道 '{channel.name}': {e}", level=logging.ERROR, module_name="DynamicVoice", guild=guild)

asyncio.run(bot.add_cog(DynamicVoice(bot)))
                    

if __name__ == "__main__":
    start_bot()
