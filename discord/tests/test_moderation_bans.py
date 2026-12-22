import asyncio
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import Moderate


class BanDeadlineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.guild = SimpleNamespace(id=1, name="guild", ban=AsyncMock(), unban=AsyncMock())
        self.user = SimpleNamespace(id=2)
        self.expired = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
        self.deadline = None
        self.enterContext(patch.object(Moderate, "_pending_unban_times", {}))
        self.enterContext(patch.object(Moderate, "log"))
        self.enterContext(patch.object(Moderate.i18n, "resolve_locale", return_value="en"))
        self.enterContext(patch.object(Moderate.ModerationNotify, "ignore_user"))
        self.enterContext(patch.object(Moderate.ModerationNotify, "notify_user", AsyncMock(return_value=None)))
        self.enterContext(patch.object(Moderate, "get_user_data", side_effect=lambda *args: self.deadline))
        self.save = self.enterContext(patch.object(Moderate, "set_user_data", side_effect=self._save))

    def _save(self, guild_id, user_id, key, value):
        self.assertEqual((guild_id, user_id, key), (1, 2, "unban_time"))
        self.deadline = value
        return True

    async def _scan_once(self, after_scan=None):
        async def bans():
            yield SimpleNamespace(user=self.user)
            if after_scan:
                await after_scan()

        self.guild.bans = bans
        bot = SimpleNamespace(
            guilds=[self.guild], wait_until_ready=AsyncMock(), is_closed=Mock(side_effect=[False, False, True])
        )
        with patch.object(Moderate, "bot", bot), patch.object(Moderate.asyncio, "sleep", AsyncMock()):
            await Moderate.check_unban()

    async def test_failed_temp_ban_does_not_leave_a_deadline_for_a_permanent_ban(self):
        self.guild.ban.side_effect = [RuntimeError("rejected"), None]
        self.assertFalse(await Moderate.ban_user(self.guild, self.user, "temporary", duration=60))
        self.save.assert_not_called()
        self.assertTrue(await Moderate.ban_user(self.guild, self.user, "permanent"))
        self.save.assert_called_once_with(1, 2, "unban_time", None)
        await self._scan_once()
        self.guild.unban.assert_not_awaited()

    async def test_failed_replacement_preserves_existing_schedule(self):
        self.deadline = self.expired
        self.guild.ban.side_effect = RuntimeError("rejected")
        self.assertFalse(await Moderate.ban_user(self.guild, self.user, "permanent"))
        self.assertEqual(self.deadline, self.expired)
        await self._scan_once()
        self.guild.unban.assert_awaited_once()
        self.assertIsNone(self.deadline)

    async def test_new_deadline_invalidates_already_scanned_candidate(self):
        self.deadline = self.expired

        async def extend():
            self.assertTrue(await Moderate.ban_user(self.guild, self.user, "extended", duration=600))

        await self._scan_once(extend)
        self.guild.unban.assert_not_awaited()
        self.assertGreater(datetime.fromisoformat(self.deadline), datetime.now(timezone.utc))

    async def test_auto_unban_waits_for_in_flight_permanent_ban_then_rechecks(self):
        self.deadline = self.expired
        release = asyncio.Event()

        async def delayed_ban(*args, **kwargs):
            await release.wait()

        self.guild.ban.side_effect = delayed_ban
        pending = asyncio.create_task(Moderate.ban_user(self.guild, self.user, "permanent"))
        await asyncio.sleep(0)
        self.guild.ban.assert_awaited_once()
        self.save.assert_not_called()
        unban = asyncio.create_task(Moderate._unban_user(
            self.guild, self.user, "expired", expected_deadline=self.expired,
        ))
        await asyncio.sleep(0)
        self.assertFalse(unban.done())
        release.set()
        self.assertTrue(await pending)
        self.assertFalse(await unban)
        self.guild.unban.assert_not_awaited()
        self.assertIsNone(self.deadline)

    async def test_failed_clear_suppresses_stale_deadline_until_retry_succeeds(self):
        self.deadline = self.expired
        self.save.side_effect = lambda *args: False
        self.assertTrue(await Moderate.ban_user(self.guild, self.user, "permanent"))
        await self._scan_once()
        self.guild.unban.assert_not_awaited()
        self.save.side_effect = self._save
        await self._scan_once()
        self.assertIsNone(self.deadline)
        self.assertFalse(Moderate._pending_unban_times)

    async def test_manual_unban_only_clears_schedule_after_success(self):
        self.deadline = self.expired
        self.guild.unban.side_effect = [RuntimeError("rejected"), None]
        with self.assertRaises(RuntimeError):
            await Moderate._unban_user(self.guild, self.user, "manual")
        self.save.assert_not_called()
        self.assertTrue(await Moderate._unban_user(self.guild, self.user, "manual"))
        self.assertIsNone(self.deadline)
