import copy
import json
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import AutoReply as ar
import i18n
from component_limits import BYTE_BUDGET, json_size, utf16_length


def rule(trigger, response="ok"):
    return {"mode": "equals", "trigger": [trigger], "response": [response]}


class AutoReplyRuleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cog = ar.AutoReply(None)
        self.interaction = SimpleNamespace(
            guild=SimpleNamespace(id=1, get_channel=lambda cid: None),
            user=SimpleNamespace(id=2),
            response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        self.rules = [rule("original")]
        self.enterContext(patch.object(ar, "get_server_config", side_effect=lambda g, k, d:
                                       self.rules if k == "autoreplies" else d))
        self.save = self.enterContext(patch.object(ar, "set_server_config", return_value=True))
        self.enterContext(patch.object(ar, "t", side_effect=lambda key, **params: key))
        self.enterContext(patch.object(ar, "log"))

    async def import_rules(self, data, merge=False):
        file = SimpleNamespace(read=AsyncMock(return_value=json.dumps(data).encode()))
        await self.cog.import_autoreplies.callback(self.cog, self.interaction, file, str(merge))

    async def test_malformed_imports_preserve_all_existing_rules(self):
        for invalid in ({"rules": []}, None, [], "abc"):
            with self.subTest(data=invalid):
                await self.import_rules(invalid)
                self.interaction.followup.send.assert_awaited_with("autoreply.import.invalid_structure")
        for invalid in (None, {}, "x", {"trigger": ["x"], "response": ["y"]},
                        {**rule("x"), "mode": "unknown"}, {**rule("x"), "response": "hello"},
                        rule(None), rule(" "), rule("x", "{if:bad}"),
                        {**rule("["), "mode": "regex"}, {**rule("x"), "channel_mode": "invalid"},
                        {**rule("x"), "reply": "false"}, {**rule("x"), "channels": [True]},
                        {**rule("x"), "random_chance": 101}):
            with self.subTest(data=invalid):
                await self.import_rules([rule("valid"), invalid], merge=True)
                self.interaction.followup.send.assert_awaited_with("autoreply.import.invalid_rule")
        self.save.assert_not_called()
        self.assertEqual(self.rules, [rule("original")])

    async def test_failed_download_or_write_never_reports_success(self):
        file = SimpleNamespace(read=AsyncMock(side_effect=TimeoutError))
        await self.cog.import_autoreplies.callback(self.cog, self.interaction, file)
        self.save.assert_not_called()
        self.interaction.followup.send.assert_awaited_with("autoreply.import.download_failed")
        self.save.return_value = False
        await self.import_rules([rule("second")], merge=True)
        self.interaction.followup.send.assert_awaited_with("autoreply.err.save_failed")
        self.assertEqual(self.rules, [rule("original")])

    async def test_import_preserves_literal_commas_and_older_exports(self):
        await self.import_rules([{**rule("a,b", "x,y"), "channels": ["42"]}], merge=True)
        self.save.assert_called_once_with(1, "autoreplies", [rule("original"), {
            **rule("a,b", "x,y"), "channels": [42], "channel_mode": "all", "reply": False, "random_chance": 100,
        }])
        self.interaction.followup.send.assert_awaited_with("autoreply.import.done")
        for pack in ar.AUTOREPLY_TEMPLATE_PACKS.values():
            for entry in pack["rules"]:
                self.assertEqual(self.cog._validate_import_rule(entry), entry)

    async def test_long_trigger_options_target_the_right_rule_after_reordering(self):
        prefix = "x" * 110
        a, b = rule(prefix + "first"), rule(prefix + "second")
        self.rules = [a, b]
        options = await ar.list_autoreply_autocomplete(self.interaction, "")
        self.assertNotEqual(options[0].value, options[1].value)
        self.assertNotEqual(options[0].name, options[1].name)
        self.assertTrue(all(len(o.value) <= 100 and len(o.name) <= 100 for o in options))
        chosen = options[1].value
        self.rules.reverse()
        self.assertEqual((await ar.list_autoreply_autocomplete(self.interaction, "second"))[0].value, chosen)
        await self.cog.edit_autoreply.callback(self.cog, self.interaction, chosen, new_response="edited")
        edited, untouched = self.save.call_args.args[2]
        self.assertEqual(edited["response"], ["edited"])
        self.assertEqual(untouched, a)
        await self.cog.quick_add_autoreply.callback(self.cog, self.interaction, chosen, new_response="added")
        self.assertEqual(self.save.call_args.args[2][0]["response"], ["ok", "added"])
        await self.cog.remove_autoreply.callback(self.cog, self.interaction, chosen)
        self.save.assert_called_with(1, "autoreplies", [a])

    async def test_stale_and_ambiguous_selections_do_not_write(self):
        prefix = "z" * 110
        self.rules = [rule(prefix + "a"), rule(prefix + "b")]
        chosen = (await ar.list_autoreply_autocomplete(self.interaction, ""))[1].value
        self.rules[1]["response"] = ["updated by someone else"]
        await self.cog.remove_autoreply.callback(self.cog, self.interaction, chosen)
        await self.cog.edit_autoreply.callback(self.cog, self.interaction, prefix[:97] + "...", new_response="no")
        self.save.assert_not_called()
        self.assertEqual(self.interaction.response.send_message.await_args.args[0], "autoreply.err.ambiguous_trigger")
        await self.cog.remove_autoreply.callback(self.cog, self.interaction, prefix + "b")
        self.save.assert_called_once_with(1, "autoreplies", [self.rules[0]])

    async def test_legacy_text_and_rejected_edit_do_not_mutate_cached_rules(self):
        original = copy.deepcopy(self.rules)
        self.save.return_value = False
        await self.cog.quick_add_autoreply.callback(self.cog, self.interaction, "original", new_trigger="extra")
        self.assertEqual(self.rules, original)
        self.interaction.response.send_message.assert_awaited_once_with("autoreply.err.save_failed", ephemeral=True)


class AutoReplyListTests(unittest.IsolatedAsyncioTestCase):
    async def show(self, rules):
        self.interaction = SimpleNamespace(
            guild=SimpleNamespace(id=1), user=SimpleNamespace(id=2),
            response=SimpleNamespace(send_message=AsyncMock(), edit_message=AsyncMock()),
            edit_original_response=AsyncMock(),
        )
        with patch.object(ar, "get_server_config", return_value=rules):
            await ar.AutoReply.list_autoreplies.callback(ar.AutoReply(None), self.interaction)
        return self.interaction.response.send_message.await_args.kwargs

    async def press(self, button):
        await button.callback(self.interaction)
        return self.interaction.response.edit_message.await_args.kwargs["embed"]

    async def test_long_lists_are_split_without_losing_a_rule(self):
        full = {"mode": "contains", "channel_mode": "whitelist", "reply": True, "random_chance": 50}
        cases = {
            "chinese": [{**full, "trigger": ["早安" * 60], "response": ["晚安" * 60], "channels": [10**18 + n]} for n in range(50)],
            "emoji": [{**full, "trigger": ["😀" * 120], "response": ["🎉" * 120], "channels": []} for _ in range(50)],
            "many channels": [{**full, "trigger": ["hi"], "response": ["yo"], "channels": [10**18 + n for n in range(300)]}] * 12,
            "short": [rule(f"trigger {n}") for n in range(200)],
        }
        for locale in ("zh-TW", "en", "ja"):
            for name, rules in cases.items():
                with self.subTest(locale=locale, rules=name), i18n.use_locale(locale):
                    sent = await self.show(rules)
                    view, embeds = sent["view"], [sent["embed"]]
                    self.assertTrue(view.prev.disabled)
                    while not view.next.disabled:
                        embeds.append(await self.press(view.next))
                    self.assertGreater(len(embeds), 1)
                    self.assertEqual(embeds[-1].footer.text, f"{len(embeds)} / {len(embeds)}")
                    for embed in embeds:
                        self.assertLessEqual(utf16_length(embed.description), 4096)
                        self.assertLess(json_size({"embeds": [embed.to_dict()], "components": view.to_components()}), BYTE_BUDGET)
                    rows = "\n".join(embed.description for embed in embeds).split("\n")
                    self.assertEqual([row.split("**")[1] for row in rows], [f"{n}." for n in range(1, len(rules) + 1)])
                    self.assertEqual((await self.press(view.prev)).description, embeds[-2].description)
                    self.assertFalse(view.next.disabled)

    async def test_short_lists_stay_one_message_and_old_rules_are_not_changed(self):
        rules = [rule("hello"), rule("bye")]
        original = copy.deepcopy(rules)
        sent = await self.show(rules)
        self.assertNotIn("view", sent)
        self.assertIsNone(sent["embed"].footer.text)
        self.assertEqual(len(sent["embed"].description.split("\n")), 2)
        self.assertEqual(rules, original)

    async def test_only_the_person_who_ran_it_can_turn_pages_and_buttons_stop_working_later(self):
        view = (await self.show([rule("字" * 100, "字" * 100)] * 50))["view"]
        self.assertTrue(await view.interaction_check(self.interaction))
        other = SimpleNamespace(user=SimpleNamespace(id=3), response=SimpleNamespace(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(other))
        other.response.send_message.assert_awaited_once_with(i18n.t("autoreply.err.not_list_owner"), ephemeral=True)
        await view.on_timeout()
        self.interaction.edit_original_response.assert_awaited_once_with(view=view)
        self.assertTrue(view.prev.disabled and view.next.disabled)


class TemplateConditionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cog = ar.AutoReply(None)
        self.message = SimpleNamespace(
            content="hi", channel=SimpleNamespace(name="demo"),
            guild=SimpleNamespace(id=10, name="guild", icon=None, owner=None, banner=None,
                                  member_count=1, roles=[], premium_subscription_count=0),
            author=SimpleNamespace(id=1000000000000000001, name="name", display_avatar=None,
                                   mention="<@1>", created_at=datetime.now(timezone.utc)),
        )

    async def test_condition_preserves_snowflake_precision_and_numeric_order(self):
        result = await self.cog._process_response_v2(
            "{if:{authorid}==1000000000000000002:wrong:else:right}", self.message)
        self.assertEqual(result[0], "right")
        compare = self.cog._compare_condition_values
        self.assertFalse(compare("1000000000000000001", ">=", "1000000000000000002"))
        self.assertTrue(compare("2", "<=", "10.5"))
        self.assertTrue(compare("02", "==", "2.0"))

    async def test_one_roll_per_reply_including_delayed_edits(self):
        with patch.object(ar.random, "randint", side_effect=[99, 1]) as roll:
            text, _, _, _, delayed = await self.cog._process_response_v2(
                "{if:{random}>=90:high:else:low} {random}{edit:1}{random} {second}"
                "{newmsg:1}{random}{edit:1}{random}", self.message)
        self.assertEqual(text, "high 99")
        roll.assert_called_once_with(1, 100)
        self.assertEqual(delayed["initial_edits"][0]["template"], "99 {second}")
        self.assertEqual(delayed["followups"][0]["template"], "99")
        self.assertEqual(delayed["followups"][0]["edits"][0]["template"], "99")
