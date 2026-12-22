import asyncio
import copy
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch


DISCORD_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DISCORD_DIR))

import AntiBeast as antibeast_module


class AntiBeastRuleSyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_without_a_snapshot_does_not_change_permissions(self):
        cog = antibeast_module.AntiBeast(SimpleNamespace())
        guild = SimpleNamespace(id=2)
        cog._required_bot_permissions = lambda _: []
        cog._set_everyone_mention = AsyncMock()
        cog._sync_rule = AsyncMock()
        for rule_id in (None, 123):
            config = {"enabled": False, "rule_id": rule_id, "everyone_mention_before": None}
            await cog._apply_state(guild, config, enabled=False, reason="test")
        cog._set_everyone_mention.assert_not_awaited()
        cog._sync_rule.assert_awaited_once()
        config = {"enabled": True, "rule_id": 123, "everyone_mention_before": False}
        await cog._apply_state(guild, config, enabled=False, reason="test")
        cog._set_everyone_mention.assert_awaited_once_with(guild, False, reason="test")
        self.assertIsNone(config["everyone_mention_before"])

    async def test_reconciliation_does_not_undo_a_concurrent_edit(self):
        cog = antibeast_module.AntiBeast(SimpleNamespace())
        guild = SimpleNamespace(id=1)
        stored = {"enabled": True, "bypass_roles": [3, 8]}
        started, resume = asyncio.Event(), asyncio.Event()

        async def apply(guild, settings, **kwargs):
            settings["bypass_roles"].remove(8)  # deleted role
            started.set()
            await resume.wait()
            settings.update(rule_id=55, everyone_mention_before=False)

        with (
            patch.object(antibeast_module, "get_server_config", side_effect=lambda *args: copy.deepcopy(stored)),
            patch.object(antibeast_module, "set_server_config", side_effect=lambda g, k, v: stored.update(v) or True),
            patch.object(cog, "_apply_state", side_effect=apply),
        ):
            task = asyncio.create_task(cog._sync_enabled_guild_state(guild, reason="test"))
            await asyncio.wait_for(started.wait(), 2)
            stored["bypass_roles"].append(4)
            resume.set()
            self.assertTrue(await task)
        self.assertEqual(stored["bypass_roles"], [3, 4])
        self.assertEqual(stored["rule_id"], 55)
        self.assertIs(stored["everyone_mention_before"], False)

    async def test_parallel_bypass_additions_preserve_both_roles(self):
        cog = antibeast_module.AntiBeast(SimpleNamespace())
        guild = SimpleNamespace(id=1)
        stored = {"enabled": True, "bypass_roles": []}

        async def sync(*args, **kwargs):
            await asyncio.sleep(0)

        with (
            patch.object(antibeast_module, "get_server_config", side_effect=lambda *args: copy.deepcopy(stored)),
            patch.object(antibeast_module, "set_server_config", side_effect=lambda g, k, v: stored.update(v) or True),
            patch.object(cog, "_sync_rule", side_effect=sync),
        ):
            await asyncio.gather(*(cog.ensure_bypass(guild, SimpleNamespace(id=i)) for i in [3, 4, 3]))
        self.assertCountEqual(stored["bypass_roles"], [3, 4])

    async def test_sync_rule_builds_localized_action_for_guild(self):
        cog = antibeast_module.AntiBeast(SimpleNamespace())
        created_rule = SimpleNamespace(id=1234)
        guild = SimpleNamespace(
            id=5678,
            create_automod_rule=AsyncMock(return_value=created_rule),
        )
        config = {"bypass_roles": [], "rule_id": None}

        with (
            patch.object(cog, "_resolve_bypass_roles", return_value=[]),
            patch.object(cog, "_find_rule", new=AsyncMock(return_value=None)),
            patch.object(cog, "_build_trigger", return_value=object()),
            patch.object(antibeast_module.i18n, "resolve_locale", return_value="en") as resolve_locale,
            patch.object(antibeast_module, "t", return_value="localized block message"),
        ):
            rule = await cog._sync_rule(
                guild,
                config,
                enabled=True,
                create_if_missing=True,
                reason="test role reconciliation",
            )

        self.assertIs(rule, created_rule)
        self.assertEqual(config["rule_id"], created_rule.id)
        resolve_locale.assert_called_once_with(guild_id=guild.id)
        action = guild.create_automod_rule.await_args.kwargs["actions"][0]
        self.assertEqual(action.custom_message, "localized block message")


if __name__ == "__main__":
    unittest.main()
