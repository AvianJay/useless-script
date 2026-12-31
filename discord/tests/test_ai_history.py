import copy
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import ai_layout
import i18n
from ai import AICommands, AIResponseBuilder, ConversationManager


def user(text):
    return {"role": "user", "content": text}


def answer(text):
    return {"role": "assistant", "content": text}


class AIHistoryTests(unittest.IsolatedAsyncioTestCase):
    def turns(self, view):
        self.assertLessEqual(view.total_children_count, 40)
        self.assertLessEqual(view.content_length(), ai_layout.TEXT_BUDGET)
        units = sum(len(item.content.encode("utf-16-le")) // 2 for item in view.walk_children()
                    if isinstance(item, discord.ui.TextDisplay))
        self.assertLessEqual(units, ai_layout.TEXT_BUDGET)
        self.assertLessEqual(ai_layout.message_size(view.to_components()), ai_layout.BYTE_BUDGET)
        details, = [item for item in view.walk_children() if isinstance(item, discord.ui.Collapsible)]
        self.assertIn(len(details.items), range(1, 11))
        for item in details.items:
            self.assertFalse(item.expanded)
            self.assertNotIn("\n", item.label)
            self.assertIn(len(item.label.encode("utf-16-le")) // 2, range(1, 101))
            self.assertTrue(item.children)
        return details.items

    def test_one_item_per_turn_without_private_fields_or_active_choices(self):
        history = [
            user("How do I\nget there?"),
            {**answer("<container>Take the bus.<button>Which bus?</button></container>"),
             "reasoning_content": "hidden reasoning", "tool_history": [{"name": "hidden tool"}]},
            user("And then?"), answer("Walk."),
        ]
        original = copy.deepcopy(history)
        for locale in ("zh-TW", "en", "ja"):
            with self.subTest(locale=locale), i18n.use_locale(locale):
                view = AIResponseBuilder.create_history_view(history, len(history))
                first, second = self.turns(view)
                self.assertEqual([first.label, second.label], ["How do I get there?", "And then?"])
                self.assertIn(i18n.t("ai.value.role_user"), first.children[0].content)
                self.assertIn("How do I\nget there?", first.children[0].content)
                self.assertIn("Take the bus.", first.children[1].content)
                self.assertIn("Which bus?", first.children[1].content)
                self.assertNotIn("<button>", first.children[1].content)
                self.assertFalse(view.is_dispatchable())
                self.assertNotIn("hidden", json.dumps(view.to_components()))
        self.assertEqual(history, original)

    def test_history_window_is_ten_messages_not_ten_pairs(self):
        history = [user("outside"), answer("Orphan"), user("One"), user("Two"), answer("Second answer")]
        history.extend(user(str(index)) for index in range(6))
        view = AIResponseBuilder.create_history_view(history, len(history))
        turns = self.turns(view)
        self.assertEqual(len(turns), 9)
        self.assertIn("Orphan", turns[0].label)
        self.assertEqual([len(item.children) for item in turns[:3]], [1, 1, 2])
        self.assertIn("Second answer", turns[2].children[1].content)
        self.assertEqual(turns[-1].label, "5")
        self.assertNotIn("outside", json.dumps(view.to_components()))
        self.assertEqual(view.children[0].children[-1].content,
                         i18n.t("ai.msg.history_footer", shown_count=10, total_count=11))

    def test_long_unicode_previews_share_the_budget_without_losing_later_turns(self):
        for pattern in ("中文", "😀", '"\\\n日本語', "abc"):
            with self.subTest(pattern=pattern):
                history = [entry for i in range(5)
                           for entry in (user(f"Q{i} " + pattern * 1000), answer(f"A{i} " + pattern * 1000))]
                view = AIResponseBuilder.create_history_view(history, 200)
                turns = self.turns(view)
                self.assertEqual(len(turns), 5)
                for i, item in enumerate(turns):
                    self.assertTrue(item.label.startswith(f"Q{i} "))
                    self.assertTrue(item.label.endswith("…"))
                    self.assertIn(f"A{i} ", item.children[1].content)
                    self.assertTrue(item.children[1].content.endswith("…"))

    def test_empty_and_internal_entries_are_not_rendered(self):
        for history in ([], [{"role": "tool", "content": "hidden"}], [user("   "), answer("<container></container>")]):
            view = AIResponseBuilder.create_history_view(history, len(history))
            self.assertFalse(any(isinstance(item, discord.ui.Collapsible) for item in view.walk_children()))
            self.assertIn(i18n.t("ai.msg.history_empty_body"), [
                item.content for item in view.walk_children() if isinstance(item, discord.ui.TextDisplay)
            ])

    async def test_slash_is_private_and_prefix_does_not_expand_public_history_exposure(self):
        history = [user("Explain"), answer("a" * 250 + "private tail")]
        interaction = NS(user=NS(id=3), guild=NS(id=10), response=NS(send_message=AsyncMock()))
        ctx = NS(author=NS(id=3), guild=None, reply=AsyncMock())
        with patch.object(ConversationManager, "get_history", return_value=history) as get:
            await AICommands.ai_history.callback(None, interaction)
            get.assert_called_once_with(3, 10)
            await AICommands.ai_history_text.callback(None, ctx)
            get.assert_called_with(3, None)
        private = interaction.response.send_message.await_args.kwargs
        public = ctx.reply.await_args.kwargs
        self.assertTrue(private["ephemeral"])
        self.assertIn("private tail", self.turns(private["view"])[0].children[1].content)
        self.assertNotIn("private tail", json.dumps(public["view"].to_components()))
        self.assertEqual(private["allowed_mentions"].to_dict()["parse"], [])
        self.assertEqual(public["allowed_mentions"].to_dict(), discord.AllowedMentions.none().to_dict())
