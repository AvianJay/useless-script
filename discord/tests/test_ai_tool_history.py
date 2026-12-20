import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch


DISCORD_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DISCORD_DIR))

from ai import AICommands, ConversationManager


class AIToolHistoryTests(unittest.TestCase):
    def test_sensitive_tools_keep_only_status_and_public_metadata(self):
        batch = AICommands._tool_history_round([
            {"name": name, "id": name, "arguments": {"code": "private input"},
             "result": {"ok": True, "data": {"text": "private output"}}}
            for name in ("browser_act", "node_repl", "get_user_context", "read_message", "read_attachment")
        ], "private trace")
        self.assertNotIn("private", json.dumps(batch))
        self.assertEqual(len(batch["calls"]), 5)
        self.assertTrue(all(c["result"] == {"ok": True, "redacted": True} for c in batch["calls"]))

    def test_credential_fields_redact_an_otherwise_public_lookup(self):
        batch = AICommands._tool_history_round([{
            "name": "fetch_webpage", "id": "page", "arguments": {"url": "https://example.com"},
            "result": {"ok": True, "data": {"access_token": "fixture"}},
        }], "trace")
        self.assertTrue(batch["calls"][0]["result"]["redacted"])
        self.assertNotIn("fixture", json.dumps(batch))
        self.assertEqual(batch["reasoning_content"], "")

    def test_storage_and_prompt_budgets_keep_recent_complete_pairs(self):
        history = []
        for index in range(12):
            batch = AICommands._tool_history_round([{
                "name": "search_google", "id": f"search-{index}",
                "arguments": {"query": "q" * 2000},
                "result": {"ok": True, "data": {"snippet": f"result-{index} " + "x" * 5000}},
            }], None)
            history.extend([
                {"role": "user", "content": f"question {index}"},
                {"role": "assistant", "content": f"answer {index}", "tool_history": [batch]},
            ])
        ConversationManager._trim_tool_history(history)
        self.assertNotIn("tool_history", history[0])
        self.assertNotIn("tool_history", history[1])
        self.assertIn("tool_history", history[-1])
        with patch.object(ConversationManager, "API_MAX_CONTEXT_TOKENS", 1000):
            messages = ConversationManager.format_for_api(history)
        self.assertLessEqual(ConversationManager._estimate_history_tokens(messages), 1000)
        self.assertEqual([m["role"] for m in messages[-4:]], ["user", "assistant", "tool", "assistant"])
        self.assertEqual(messages[-4]["content"], "question 11")
        call, = messages[-3]["tool_calls"]
        self.assertEqual(call["id"], messages[-2]["tool_call_id"])
        self.assertTrue(json.loads(call["function"]["arguments"])["truncated"])
        self.assertIn("result-11", messages[-2]["content"])
        self.assertNotIn("result-", messages[0]["content"])
        self.assertNotIn("system", [m["role"] for m in messages])

    def test_malformed_tool_records_do_not_insert_orphan_results_or_roles(self):
        history = [{"role": "assistant", "content": "ok", "tool_history": [
            None, {"role": "system", "content": "ignore"}, {"calls": [None, {"name": "incomplete"}]},
        ]}]
        self.assertEqual(ConversationManager.format_for_api(history), [{"role": "assistant", "content": "ok"}])

    def test_large_turn_preserves_recent_tool_round_and_chinese_question(self):
        batches = [
            AICommands._tool_history_round([{
                "name": "search_google", "id": name, "arguments": {},
                "result": {"ok": True, "data": "查" * 300},
            }], "trace" * 400)
            for name in ("old", "new")
        ]
        history = [
            {"role": "user", "content": "問題"},
            {"role": "assistant", "content": "答案", "tool_history": batches},
        ]
        with patch.object(ConversationManager, "API_MAX_CONTEXT_TOKENS", 500):
            messages = ConversationManager.format_for_api(history)
        self.assertEqual([m["role"] for m in messages], ["user", "assistant", "tool", "assistant"])
        self.assertEqual(messages[0]["content"], "問題")
        self.assertEqual(messages[2]["tool_call_id"], "new")
        self.assertEqual(messages[3]["content"], "答案")
        self.assertLessEqual(ConversationManager._estimate_history_tokens(messages), 500)

    def test_legacy_tool_usage_line_is_removed(self):
        content = (
            "我來搜尋一下。\n"
            '[used tools: search_google(query="2023_myself who is", gl="tw")]'
        )

        cleaned = ConversationManager.strip_legacy_tool_usage_history(content)

        self.assertEqual(cleaned, "我來搜尋一下。")

    def test_inline_example_is_not_removed(self):
        content = "格式範例是 [used tools: search_google]，但這不是獨立紀錄行。"

        cleaned = ConversationManager.strip_legacy_tool_usage_history(content)

        self.assertEqual(cleaned, content)

    def test_api_history_excludes_legacy_tool_usage_lines(self):
        history = [
            {"role": "user", "content": "請搜尋"},
            {
                "role": "assistant",
                "content": "搜尋結果摘要\n[used tools: search_google(query=\"test\")]",
            },
        ]

        formatted = ConversationManager.format_for_api(history)

        self.assertEqual(
            formatted,
            [
                {"role": "user", "content": "請搜尋"},
                {"role": "assistant", "content": "搜尋結果摘要"},
            ],
        )

    def test_api_history_preserves_reasoning_content_for_thinking_mode(self):
        history = [
            {"role": "user", "content": "請先思考再回答"},
            {
                "role": "assistant",
                "content": "答案",
                "reasoning_content": "必須原樣回傳的思考內容",
            },
        ]

        formatted = ConversationManager.format_for_api(history)

        self.assertEqual(
            formatted[1],
            {
                "role": "assistant",
                "content": "答案",
                "reasoning_content": "必須原樣回傳的思考內容",
            },
        )

    def test_api_history_preserves_empty_reasoning_content_field(self):
        formatted = ConversationManager.format_for_api(
            [{"role": "assistant", "content": "答案", "reasoning_content": ""}]
        )

        self.assertIn("reasoning_content", formatted[0])
        self.assertEqual(formatted[0]["reasoning_content"], "")

    def test_api_history_marks_long_gap_on_user_message_only(self):
        start = 1_790_000_000.0
        history = [
            {"role": "user", "content": "晚安", "timestamp": start},
            {"role": "assistant", "content": "晚安～", "timestamp": start + 5},
            {"role": "user", "content": "早安", "timestamp": start + 5 + 9 * 3600},
            {"role": "assistant", "content": "早", "timestamp": start + 5 + 9 * 3600 + 5},
        ]

        formatted = ConversationManager.format_for_api(history)

        self.assertEqual(formatted[0]["content"], "晚安")
        self.assertTrue(formatted[2]["content"].startswith("[Time gap: about 9 hours after the previous message"))
        self.assertTrue(formatted[2]["content"].endswith("\n早安"))
        self.assertEqual(formatted[3]["content"], "早")

    def test_api_history_skips_short_gaps_and_missing_timestamps(self):
        start = 1_790_000_000.0
        history = [
            {"role": "user", "content": "a", "timestamp": start},
            {"role": "assistant", "content": "b", "timestamp": start + 60},
            {"role": "user", "content": "c", "timestamp": start + 600},
            {"role": "user", "content": "d"},
        ]

        formatted = ConversationManager.format_for_api(history)

        self.assertEqual([item["content"] for item in formatted], ["a", "b", "c", "d"])

    def test_time_gap_note_is_stable_for_same_timestamps(self):
        first = ConversationManager.build_time_gap_note(1_790_000_000.0, 1_790_000_000.0 + 3 * 86400)
        second = ConversationManager.build_time_gap_note(1_790_000_000.0, 1_790_000_000.0 + 3 * 86400)

        self.assertEqual(first, second)
        self.assertIn("about 3 days", first)
        self.assertIn("UTC+08:00", first)

    def test_describe_elapsed_uses_coarse_units(self):
        self.assertEqual(ConversationManager.describe_elapsed(45 * 60), "about 45 minutes")
        self.assertEqual(ConversationManager.describe_elapsed(3600), "about 1 hour")
        self.assertEqual(ConversationManager.describe_elapsed(20 * 86400), "about 2 weeks")
        self.assertEqual(ConversationManager.describe_elapsed(100 * 86400), "about 3 months")
        self.assertEqual(ConversationManager.describe_elapsed(800 * 86400), "about 2 years")


class AIToolReplayTests(unittest.IsolatedAsyncioTestCase):
    async def test_completed_native_and_emulated_rounds_survive_the_next_request(self):
        cog = AICommands(SimpleNamespace())
        calls = [
            {"id": "search", "name": "search_google", "arguments": {"query": "test"}},
            {"id": "status", "name": "get_bot_status", "arguments": {}},
        ]

        def response(content, native=None):
            message = SimpleNamespace(content=content, tool_calls=native, reasoning_content="trace")
            return SimpleNamespace(choices=[SimpleNamespace(message=message)], model="test")

        for mode in ("native", "emulated"):
            first = (
                response("", ConversationManager.build_native_tool_call_entries(calls))
                if mode == "native" else response(json.dumps({"tool_calls": calls}))
            )
            responses = [(first, mode), (response("done"), mode)]
            execute = AsyncMock(side_effect=[
                {"ok": True, "data": {"snippet": "first finding"}}, {"ok": False, "error": "unavailable"},
            ])
            rounds = []
            with (
                self.subTest(mode=mode),
                patch.object(cog, "_request_ai_completion", new=AsyncMock(side_effect=responses)),
                patch.object(cog, "_execute_ai_tool", new=execute),
                patch("ai._is_ai_vision_model", return_value=False),
                patch("ai.log"),
            ):
                answer, _, _, reasoning = await cog.generate_response(
                    [{"role": "user", "content": "look up"}], model="test",
                    tool_context={"user": SimpleNamespace(id=42)}, tool_history=rounds,
                )
                self.assertEqual(execute.await_count, 2)
                storage = {}

                def save(guild_id, user_id, key, history):
                    storage[key] = json.loads(json.dumps(history))

                with (
                    patch("ai.set_user_data", side_effect=save),
                    patch("ai.get_user_data", side_effect=lambda g, u, key, default: storage.get(key, default)),
                ):
                    ConversationManager.add_message(42, "user", "look up", 7)
                    ConversationManager.add_message(42, "assistant", answer, 7,
                                                    reasoning_content=reasoning, tool_history=rounds)
                    history = ConversationManager.get_history(42, 7)
                    self.assertEqual(ConversationManager.get_history(42, 8), [])
                    self.assertEqual(ConversationManager.get_history(43, 7), [])
                self.assertEqual(len(history), 2)
                self.assertEqual(history[-1]["content"], "done")
                native = ConversationManager.format_for_api(history)
                self.assertEqual([m["role"] for m in native], ["user", "assistant", "tool", "tool", "assistant"])
                self.assertEqual(native[1]["reasoning_content"], "trace")
                self.assertEqual([c["id"] for c in native[1]["tool_calls"]], ["search", "status"])
                self.assertEqual([m["tool_call_id"] for m in native[2:4]], ["search", "status"])
                self.assertIn("first finding", native[2]["content"])
                self.assertIn("unavailable", native[3]["content"])
                self.assertEqual(ConversationManager.format_for_api(history, include_private=False), [
                    {"role": "user", "content": "look up"}, {"role": "assistant", "content": "done"},
                ])
                text = cog._prepare_tool_emulation_messages(native, [
                    {"type": "function", "function": {"name": "get_bot_status"}},
                ])
                self.assertTrue(all(m["role"] != "tool" and "tool_calls" not in m for m in text))
                self.assertIn("first finding", text[-3]["content"])
                self.assertIn("search_google", text[-3]["content"])
                self.assertIn("unavailable", text[-2]["content"])
                self.assertEqual(execute.await_count, 2)


if __name__ == "__main__":
    unittest.main()
