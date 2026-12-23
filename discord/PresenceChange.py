import math
import asyncio
import discord
from discord.ext import commands
import random
from globalenv import bot, start_bot, config, on_ready_tasks, modules, get_global_config
from command_totals import command_attempt_count
from logger import log
import logging
if "UtilCommands" in modules:
    import UtilCommands
else:
    log("UtilCommands module not found, some features may be missing.", level=logging.WARNING, module_name="PresenceChange")
    UtilCommands = None

status_map = {
    "online": discord.Status.online,
    "idle": discord.Status.idle,
    "dnd": discord.Status.dnd,
    "invisible": discord.Status.invisible
}
status = discord.Status.online
activity_type_map = {
    "playing": discord.ActivityType.playing,
    "streaming": discord.ActivityType.streaming,
    "listening": discord.ActivityType.listening,
    "watching": discord.ActivityType.watching,
    "competing": discord.ActivityType.competing,
}
activities = []


def _presence_interval():
    try:
        interval = config("presence_loop_time", 60)
        value = float(interval) if not isinstance(interval, bool) else 60.0
    except Exception:
        # Keep throttling even while the configuration source is unavailable.
        return 60.0
    if not math.isfinite(value) or value <= 0:
        return 60.0
    return min(86400.0, max(5.0, value))


def load_config():
    global status, activities
    next_status = status_map.get(str(config("bot_status", "online")), discord.Status.online)
    configured = config("bot_activities", [])
    if not isinstance(configured, list):
        return
    next_activities = []
    attempts = None
    for act in configured:
        if not isinstance(act, dict):
            continue
        name = act.get("name")
        type_str = act.get("type", "playing")
        if not isinstance(name, str) or not name.strip() or not isinstance(type_str, str):
            continue
        if "{latency_ms}" in name:
            try:
                bot_latency = f"{round(bot.latency * 1000)}ms"
            except (TypeError, ValueError, OverflowError):
                bot_latency = "N/A"
            name = name.replace("{latency_ms}", bot_latency)
        if "{uptime}" in name:
            try:
                uptime_str = UtilCommands.get_time_text(UtilCommands.get_uptime_seconds()) if UtilCommands else "N/A"
            except Exception:
                uptime_str = "N/A"
            name = name.replace("{uptime}", uptime_str)
        if "{command_stats}" in name:
            if attempts is None:
                attempts = str(command_attempt_count(get_global_config))
            name = name.replace("{command_stats}", attempts)
        if "{prefix}" in name:
            name = name.replace("{prefix}", str(config("prefix", "!")))
        name = name.replace("{bot_name}", bot.user.name if bot.user else "Bot")
        name = name.replace("{version}", UtilCommands.version if UtilCommands else "unknown")
        if "{user_count}" in name:
            name = name.replace("{user_count}", str(len(bot.users)))
        if "{guild_count}" in name:
            name = name.replace("{guild_count}", str(len(bot.guilds)))
        name = name.replace("{random_number_1_100}", str(random.randint(1, 100)))
        name = name.replace("{full_version}", UtilCommands.full_version if UtilCommands else "unknown")
        type_enum = activity_type_map.get(type_str.lower(), discord.ActivityType.playing)
        if name:
            next_activities.append(discord.Activity(type=type_enum, name=name))
    # [] intentionally clears presence; a broken reload must not clear a valid one.
    if not configured or next_activities:
        status, activities = next_status, next_activities

async def set_presence():
    await bot.wait_until_ready()
    log("Status update task started", module_name="PresenceChange")
    # 若你有可能在 reconnect 時重複啟動，請在 on_ready 那裡用 flag 防止重複 create_task
    try:
        while not bot.is_closed():
            try:
                load_config()
            except Exception as e:
                log(f"Error reloading config: {e}", level=logging.ERROR, module_name="PresenceChange")

            loop_time = _presence_interval()

            if not activities:
                try:
                    await bot.change_presence(status=status, activity=None)
                    # print("[+] Status set to", status)
                except Exception as e:
                    log(f"Failed to change presence: {e}", level=logging.ERROR, module_name="PresenceChange")
                await asyncio.sleep(loop_time)
                continue

            for activity in activities:
                if bot.is_closed():
                    return
                try:
                    await bot.change_presence(status=status, activity=activity)
                    # print(f"[+] Status set to {status}, activity: {activity.type.name} {activity.name}")
                except Exception as e:
                    log(f"Failed to change presence: {e}", level=logging.ERROR, module_name="PresenceChange")
                await asyncio.sleep(loop_time)
    except asyncio.CancelledError:
        log("Status update task cancelled", module_name="PresenceChange")


async def set_starting_presence():
    # 機器人狀態文字是 Discord 全域單一字串，無法依觀看者語言分別顯示，故不納入翻譯
    await bot.change_presence(status=discord.Status.idle, activity=discord.Activity(type=discord.ActivityType.playing, name="正在啟動..."))  # i18n: skip

# Load the initial list in set_presence() after the bot is ready, not during import.
class PresenceChange(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._started = False
    
    @commands.Cog.listener()
    async def on_ready(self):
        if not self._started:
            self._started = True
            bot.loop.create_task(set_starting_presence())


asyncio.run(bot.add_cog(PresenceChange(bot)))


on_ready_tasks.append(set_presence)


if __name__ == "__main__":
    start_bot()
