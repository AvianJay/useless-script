"""Synthetic monitor and activity data only: no real process or network access."""
import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import globalenv
from command_totals import command_attempt_count

with patch.object(globalenv, "modules", []):
    import PresenceChange as presence
    import PSMonitor as monitor


class PresenceTests(unittest.TestCase):
    def setUp(self):
        self.settings = {}
        self.enterContext(patch.object(presence, "activities", []))
        self.enterContext(patch.object(presence, "status"))
        self.enterContext(patch.object(presence, "bot", NS(user=None, users=[], guilds=[], latency=0)))
        self.enterContext(patch.object(presence, "config", self.settings.get))
        self.stats = self.enterContext(patch.object(presence, "get_global_config", return_value={"a": 1}))

    def test_invalid_entries_skipped_and_failed_reload_preserves_previous_list(self):
        self.settings["bot_activities"] = [{}, {"type": None, "name": "bad"}, {"name": "valid"}]
        presence.load_config()
        previous = presence.activities
        self.assertEqual([act.name for act in previous], ["valid"])
        self.stats.assert_not_called()
        for invalid in (None, "not a list", [None, {"name": 42}]):
            self.settings["bot_activities"] = invalid
            presence.load_config()
            self.assertIs(presence.activities, previous)
        self.settings["bot_activities"] = []
        presence.load_config()
        self.assertEqual(presence.activities, [])

    def test_multiple_templates_share_stats_and_intervals_are_bounded(self):
        self.settings["bot_activities"] = [{"name": "a {command_stats}"}, {"name": "b {command_stats}"}]
        presence.load_config()
        self.assertEqual([act.name for act in presence.activities], ["a 3", "b 3"])
        self.assertEqual(self.stats.call_count, 3)
        for value in (None, 0, -1, "Infinity", "NaN", "bad", True):
            self.settings["presence_loop_time"] = value
            self.assertEqual(presence._presence_interval(), 60)
        for value, expected in ((1, 5), ("12", 12), (1e10, 86400)):
            self.settings["presence_loop_time"] = value
            self.assertEqual(presence._presence_interval(), expected)
        with patch.object(presence, "config", side_effect=OSError("fixture")):
            self.assertEqual(presence._presence_interval(), 60)

    def test_prefix_failures_are_already_in_usage_but_slash_failures_are_not(self):
        history = {"command_usage_stats": {"a": 1}, "command_error_stats": {"a": 1}}
        self.assertEqual(command_attempt_count(history.get), 1)
        history.update(app_command_usage_stats={"b": 2}, app_command_error_stats={"c": 1})
        self.assertEqual(command_attempt_count(history.get), 4)


class MonitorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.report = NS(send=AsyncMock())
        self.alert = NS(send=AsyncMock())
        self.channels = {1: self.report, 2: self.alert}
        config = {"process_monitor_channel_id": 1, "process_monitor_alert_channel_id": 2}
        self.enterContext(patch.object(monitor, "config", config.get))
        self.enterContext(patch.object(monitor, "log"))
        self.processes = Mock(return_value=[NS(
            info={"pid": 42, "name": "fixture", "cpu_percent": 90, "memory_percent": 5},
            memory_info=lambda: NS(rss=100),
        )])
        self.enterContext(patch.object(monitor, "psutil", NS(
            cpu_percent=lambda _: 90, virtual_memory=lambda: NS(percent=5, used=5, total=100),
            process_iter=self.processes,
        )))

    def make_monitor(self):
        return monitor.PSMonitor(NS(loop=asyncio.get_running_loop(), get_channel=self.channels.get))

    async def test_missing_report_does_not_suppress_alerts_or_history_and_vice_versa(self):
        cog = self.make_monitor()
        del self.channels[1]
        await cog.monitor_processes()
        self.alert.send.assert_awaited_once()
        del self.channels[2]
        self.channels[1] = self.report
        await cog.monitor_processes()
        self.report.send.assert_awaited_once()
        self.assertEqual(cog.cpu_history, [90, 90])

    async def test_each_destination_recovers_independently_on_the_next_tick(self):
        cog = self.make_monitor()
        self.alert.send.side_effect = [OSError("unavailable"), None]
        self.report.send.side_effect = [None, TimeoutError()]
        await cog.monitor_processes()
        await cog.monitor_processes()
        self.assertEqual(self.report.send.await_count, 2)
        self.assertEqual(self.alert.send.await_count, 2)
        self.assertEqual(cog.memory_history, [5, 5])

    async def test_process_scan_failure_still_yields_system_metrics(self):
        cog = self.make_monitor()
        self.processes.side_effect = OSError("fixture")
        await cog.monitor_processes()
        self.report.send.assert_awaited_once()
        self.alert.send.assert_not_awaited()
        self.assertEqual(cog.cpu_history, [90])
