import discord
from discord.ext import commands, tasks
import psutil
from globalenv import bot, config, start_bot
import asyncio
import logging
from logger import log

class PSMonitor(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.cpu_history = []
        self.memory_history = []
        
    async def cog_unload(self):
        self.monitor_processes.cancel()

    @commands.Cog.listener()
    async def on_ready(self):
        if not self.monitor_processes.is_running():
            self.monitor_processes.start()

    # i18n: skip-start (owner-facing ops monitoring, posts to a single operator-configured channel)
    async def _deliver(self, channel_id, *, destination, **payload):
        if not channel_id:
            return
        try:
            channel = self.bot.get_channel(int(channel_id))
            if channel is None:
                return
            await asyncio.wait_for(channel.send(**payload), timeout=30)
        except Exception as error:
            # A deleted channel, lost permission or timeout is local to this destination.
            log(f"Monitor {destination} delivery failed: {type(error).__name__}",
                level=logging.WARNING, module_name="PSMonitor")

    @tasks.loop(minutes=5)
    async def monitor_processes(self):
        channel_id = config('process_monitor_channel_id')
        alert_channel_id = config('process_monitor_alert_channel_id')

        # Run process iteration in executor to prevent blocking
        def get_process_data():
            _alerts = []
            _cpu_highest = None
            _mem_highest = None
            cpu_threshold = config('cpu_usage_threshold', 80)
            mem_threshold = config('memory_usage_threshold', 80)
            
            for proc in psutil.process_iter(['pid', 'name', 'cpu_percent', 'memory_percent']):
                try:
                    p_info = proc.info
                    p_cpu = p_info['cpu_percent']
                    p_mem = p_info['memory_percent']
                    p_mem_mb = proc.memory_info().rss / 1024 / 1024

                    # psutil.process_iter cpu_percent might be 0 on first call or instant
                    # But for now we stick to what was there, maybe users are fine with it or it works due to internal state.
                    # Note: process.cpu_percent() returns usage since LAST call. 
                    # If this runs every 5 mins, it returns average usage over 5 mins.
                    
                    if p_cpu is not None and p_cpu > cpu_threshold:
                        _alerts.append(f"偵測到高 CPU 佔用程序: {p_info['name']} (PID: {p_info['pid']}) - {p_cpu}%")

                    if p_mem is not None and p_mem > mem_threshold:
                        _alerts.append(f"偵測到高記憶體佔用程序: {p_info['name']} (PID: {p_info['pid']}) - {p_mem_mb:.2f}MB ({p_mem}%)")
                    
                    if (not _cpu_highest) or (p_cpu is not None and (_cpu_highest['cpu_percent'] is None or p_cpu > _cpu_highest['cpu_percent'])):
                        _cpu_highest = p_info
                    if (not _mem_highest) or (p_mem is not None and (_mem_highest['memory_percent'] is None or p_mem > _mem_highest['memory_percent'])):
                        _mem_highest = p_info
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
            return _alerts, _cpu_highest, _mem_highest

        try:
            cpu_usage = await self.bot.loop.run_in_executor(None, psutil.cpu_percent, 1)
            memory = psutil.virtual_memory()
        except Exception as error:
            log(f"Monitor system sample failed: {type(error).__name__}",
                level=logging.WARNING, module_name="PSMonitor")
            return
        memory_usage = memory.used / 1024 / 1024
        memory_total = memory.total / 1024 / 1024
        
        self.cpu_history.append(cpu_usage)
        self.memory_history.append(memory.percent)
        self.cpu_history = self.cpu_history[-12:]
        self.memory_history = self.memory_history[-12:]
        if not channel_id and not alert_channel_id:
            return

        try:
            alerts, cpu_highest_process_info, memory_highest_process_info = await self.bot.loop.run_in_executor(None, get_process_data)
        except Exception as error:
            log(f"Monitor process sample failed: {type(error).__name__}",
                level=logging.WARNING, module_name="PSMonitor")
            alerts, cpu_highest_process_info, memory_highest_process_info = [], None, None
        
        # render in embed
        embed = discord.Embed(title="系統資源佔用", color=0x00ff00)
        embed.add_field(name="CPU 佔用 (%)", value=", ".join(map(str, self.cpu_history)), inline=False)
        embed.add_field(name="記憶體佔用 (%)", value=", ".join(map(str, self.memory_history)), inline=False)
        embed.add_field(name="記憶體使用量 (MB)", value=f"{memory_usage:.2f} / {memory_total:.2f}", inline=False)
        if cpu_highest_process_info:
            embed.add_field(name="最高 CPU 佔用程序", value=f"{cpu_highest_process_info['name']} (PID: {cpu_highest_process_info['pid']}) - {cpu_highest_process_info['cpu_percent']}%", inline=False)
        if memory_highest_process_info:
            embed.add_field(name="最高記憶體佔用程序", value=f"{memory_highest_process_info['name']} (PID: {memory_highest_process_info['pid']}) - {memory_highest_process_info['memory_percent']}%", inline=False)
        deliveries = [self._deliver(channel_id, destination="report", embed=embed)]
        if alerts:
            alert_message = "\n".join(alerts)
            if len(alert_message) > 1900:
                alert_message = alert_message[:1900] + "\n...(截斷)"
            deliveries.append(self._deliver(
                alert_channel_id, destination="alert", content=f"**程序資源佔用警告:**\n{alert_message}",
            ))
        await asyncio.gather(*deliveries)
    # i18n: skip-end

asyncio.run(bot.add_cog(PSMonitor(bot)))

if __name__ == "__main__":
    start_bot()
