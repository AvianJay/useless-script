import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ActivityRole
import ai_skill_tools
from database import Database


class DatabaseFlagTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Database(str(Path(directory) / "test.db"))

    def test_legacy_false_is_disabled_after_restart(self):
        with closing(self.db.get_connection()) as conn, conn:
            conn.execute("INSERT INTO server_configs VALUES (1, 'activityrole_enabled', 'False')")
            conn.execute("INSERT INTO global_config VALUES ('ai_node_repl_enabled', 'False')")
            conn.execute("INSERT INTO user_data VALUES (2, 1, 'flag', 'False')")
        db = Database(self.db.db_path)
        self.assertIs(db.get_global_config("ai_node_repl_enabled", True), False)
        self.assertIs(db.get_server_config(1, "activityrole_enabled"), False)
        self.assertIs(db.get_all_server_config(1)["activityrole_enabled"], False)
        self.assertIs(db.get_all_server_config_key("activityrole_enabled")[1], False)
        self.assertIs(db.get_all_user_data(1, "flag", False)[2]["flag"], False)

    def test_flags_and_text_are_distinct_across_all_read_paths(self):
        for value in (False, True, "False", "true", {"enabled": False}, "2026-12-22"):
            with self.subTest(value=value):
                self.assertTrue(self.db.set_server_config(1, "flag", value))
                self.assertTrue(self.db.set_global_config("flag", value))
                self.assertTrue(self.db.set_user_data(2, 1, "flag", value))
                for result in (
                    self.db.get_server_config(1, "flag"),
                    self.db.get_all_server_config(1)["flag"],
                    self.db.get_all_server_config_key("flag")[1],
                    self.db.get_global_config("flag"),
                    self.db.get_user_data(2, 1, "flag"),
                    self.db.get_all_user_data(1, "flag", value)[2]["flag"],
                ):
                    self.assertEqual(result, value)
                    self.assertIs(type(result), type(value))
        self.db.set_user_data(2, 1, "flag", "False")
        self.assertFalse(self.db.get_all_user_data(1, "flag", False))

    async def test_disabled_features_stay_disabled_at_the_call_site(self):
        self.db.set_server_config(1, "activityrole_enabled", False)
        self.db.set_server_config(2, "activityrole_enabled", True)
        with patch.object(ActivityRole, "get_all_server_config_key", self.db.get_all_server_config_key):
            roles = ActivityRole.ActivityRole(None)
        self.assertFalse(roles._guild_enabled(1))
        self.assertTrue(roles._guild_enabled(2))

        self.db.set_global_config("ai_node_repl_enabled", False)
        context = {}
        ai_skill_tools.skill_session(context).loaded.add("data-analysis")
        with patch.object(ai_skill_tools, "get_global_config", self.db.get_global_config), \
                patch.object(ai_skill_tools, "NodeKernel") as kernel:
            with self.assertRaises(ai_skill_tools.NodeSandboxUnavailable):
                await ai_skill_tools.AISkillTools()._tool_node_repl({"code": "1"}, context)
            kernel.assert_not_called()

    def test_existing_database_gains_guild_key_index_without_losing_rows(self):
        self.db.set_user_data(2, 1, "score", 123)
        with closing(self.db.get_connection()) as conn, conn:
            conn.execute("DROP INDEX idx_user_data_guild_key")
        self.db.init_database()
        self.db.init_database()
        with closing(self.db.get_connection()) as conn:
            columns = conn.execute("PRAGMA index_info(idx_user_data_guild_key)").fetchall()
        self.assertEqual([col[2] for col in columns], ["guild_id", "data_key"])
        self.assertEqual(self.db.get_all_user_data(1, "score"), {2: {"score": 123}})
