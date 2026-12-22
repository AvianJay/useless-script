import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ActivityRole
import HackedDetector
import aki


class ReadyLoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_cold_load_reconnect_and_unload(self):
        bot = MagicMock()
        bot.is_ready.return_value = False
        bot.wait_until_ready = AsyncMock(side_effect=asyncio.Event().wait)
        self.enterContext(patch.object(HackedDetector, "bot", bot))
        self.enterContext(patch.object(HackedDetector, "get_global_config", return_value=[]))
        self.enterContext(patch.object(ActivityRole, "get_all_server_config_key", return_value={}))
        role = ActivityRole.ActivityRole(bot)
        detector = HackedDetector.HackedDetector()
        game = aki.Aki(bot)
        cogs = (role, detector, game)
        loops = (role.flush_observed, role.process_pending_removals, role.refresh_games_index,
                 detector.expired_unverified_kick_task, game.cleanup_task)
        for cog in cogs:
            await cog.cog_load()
            self.assertIn("on_ready", dict(cog.get_listeners()))
        self.assertFalse(any(loop.is_running() for loop in loops))
        bot.is_ready.return_value = True
        for cog in cogs:
            await cog.on_ready()
        tasks = [loop.get_task() for loop in loops]
        await asyncio.sleep(0)
        self.assertTrue(all(loop.is_running() for loop in loops))
        for cog in cogs:
            await cog.on_ready()
        self.assertEqual(tasks, [loop.get_task() for loop in loops])
        for cog in cogs:
            await cog.cog_unload()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.assertFalse(any(loop.is_running() for loop in loops))
