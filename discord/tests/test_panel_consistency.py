"""Regression checks for editing the same guild from multiple controls."""
import asyncio
import inspect
import shutil
import subprocess
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import globalenv
import gettingstarted as gs
from panel_values import dsize_setting, normalize_report_rate_limit, number_setting

with patch.object(globalenv, "modules", ["Website"]):
    import GuildPanel as web


class QuickEditTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.session = NS(guild=NS(id=1), render=AsyncMock(), save=AsyncMock(return_value=False),
                          mark_changed=MagicMock())
        self.interaction = NS(response=NS(send_message=AsyncMock()))
        self.entries = [
            {"channel_id": 1, "content": "A", "allow_mentions": False},
            {"channel_id": 2, "content": "B", "allow_mentions": False},
        ]
        self.rules = [{"trigger": [v], "response": [v]} for v in ("A", "B")]
        self.enterContext(patch.object(gs, "get_server_config", side_effect=lambda *args: self.rules))
        self.setter = self.enterContext(patch.object(gs, "set_server_config", return_value=True))
        self.enterContext(patch.object(gs, "get_stickymessage_module", return_value=None))
        self.enterContext(patch.object(gs, "get_stickymessage_setting", return_value={}))
        self.enterContext(patch.object(gs, "load_stickymessage_config",
                                       side_effect=lambda _: {"entries": self.entries}))

    async def test_sticky_after_reorder_updates_and_removes_only_original_channel(self):
        editor = gs.StickyMessageEditorView(self.session, "StickyMessage", index=0)
        self.entries.reverse()
        await editor.toggle_mentions(self.interaction)
        draft = self.session.render.await_args.kwargs["view"]
        draft.entry["content"] = "new"
        await draft.save(self.interaction)
        saved = self.session.save.await_args.args[-1]["entries"]
        self.assertEqual([entry["content"] for entry in saved], ["B", "new"])
        self.assertTrue(saved[1]["allow_mentions"])
        await editor.remove(self.interaction)
        self.assertEqual(self.session.save.await_args.args[-1]["entries"], [self.entries[0]])
        self.assertEqual(len(self.entries), 2)

    async def test_sticky_conflicted_draft_cannot_edit_move_or_remove(self):
        editor = gs.StickyMessageEditorView(self.session, "StickyMessage", index=0)
        self.entries[0]["content"] = "newer"
        for method in (editor.save, editor.move_down, editor.remove):
            await method(self.interaction)
        self.session.save.assert_not_awaited()
        self.assertEqual(self.interaction.response.send_message.await_count, 3)

    async def test_autoreply_reordered_while_delete_dialog_open(self):
        confirm = gs.AutoReplyDeleteConfirmView(self.session, "AutoReply", 0)
        self.rules.reverse()
        with patch.object(gs, "AutoReplyManagerView"):
            await confirm.confirm(self.interaction)
        self.setter.assert_called_once_with(1, "autoreplies", [self.rules[0]])
        self.session.mark_changed.assert_called_once()

    async def test_autoreply_stale_delete_clear_and_failed_write_do_not_mark_saved(self):
        confirm = gs.AutoReplyDeleteConfirmView(self.session, "AutoReply", 0)
        clear = gs.AutoReplyClearConfirmView(self.session, "AutoReply")
        self.rules[0]["response"] = ["new"]
        await confirm.confirm(self.interaction)
        await clear.confirm(self.interaction)
        self.setter.assert_not_called()
        self.setter.return_value = False
        await gs.AutoReplyDeleteConfirmView(self.session, "AutoReply", 0).confirm(self.interaction)
        self.setter.assert_called_once()
        self.assertEqual(len(self.rules), 2)
        self.session.mark_changed.assert_not_called()
        self.session.render.assert_not_awaited()

    async def test_autoreply_edit_resolves_snapshot_not_position(self):
        before = deepcopy(self.rules[0])
        after = {"trigger": ["C"], "response": ["reply"]}
        cog = MagicMock()
        cog._find_duplicate_triggers_in_list.return_value = []
        cog._find_conflicting_autoreply_triggers.return_value = []
        self.rules.reverse()
        gs.save_autoreply_rule(cog, 1, after, 0, snapshot=before)
        self.setter.assert_called_once_with(1, "autoreplies", [self.rules[0], after])
        self.rules[1]["response"] = ["changed"]
        with self.assertRaises(ValueError):
            gs.save_autoreply_rule(cog, 1, after, 0, snapshot=before)
        self.setter.assert_called_once()

    async def test_announcement_routes_to_dedicated_editor_without_scalar_writes(self):
        setting = {"database_key": "notice", "type": "moderation_announcement_config"}
        selection = NS(values=["notice"], parent_view=NS(settings=[setting], session=self.session, module_name="Moderate"))
        await gs.SettingSelect.callback(selection, self.interaction)
        view = self.session.render.await_args.kwargs["view"]
        self.assertIsInstance(view, gs.CompoundSettingUnavailableView)
        self.assertIn("/moderation-message-format", view.message)
        with self.assertRaises(ValueError):
            await gs.apply_registered_setting(1, "Moderate", setting, "text")
        self.setter.assert_not_called()

    async def test_antibeast_merges_other_fields_but_rejects_replaced_action(self):
        previous = {"kick": {"threshold": 3}, "bypass_roles": [7]}
        current = {"kick": {"threshold": 3}, "bypass_roles": [8]}
        with patch.object(gs, "load_antibeast_config", return_value=current), \
                patch.object(gs, "get_antibeast_setting", return_value={}):
            await gs.save_antibeast_config(self.session, self.interaction, "AntiBeast", previous,
                                           "kick", {"threshold": 4})
            self.assertEqual(self.session.save.await_args.args[-1]["bypass_roles"], [8])
            current["kick"]["threshold"] = 6
            await gs.save_antibeast_config(self.session, self.interaction, "AntiBeast", previous,
                                           "kick", {"threshold": 4})
        self.session.save.assert_awaited_once()
        self.interaction.response.send_message.assert_awaited_once()

    async def test_numeric_clear_writes_default_in_quick_setup(self):
        setting = number_setting("REPORT_RATE_LIMIT")
        await gs.apply_registered_setting(1, "ReportSystem", setting, None)
        self.setter.assert_called_once_with(1, "REPORT_RATE_LIMIT", 300)
        self.assertEqual(gs.coerce_scalar_setting_value(setting, "0"), 0)
        with self.assertRaises(ValueError):
            gs.coerce_scalar_setting_value({"type": "float"}, "nan")

    async def test_antibeast_save_waits_for_sync_and_preserves_other_edits(self):
        lock = asyncio.Lock()
        before = {"enabled": True, "bypass_roles": [7], "rule_id": 1, "everyone_mention_before": None}
        latest = {**before, "rule_id": 2, "bypass_roles": [7, 9], "everyone_mention_before": False}
        saved = []

        def save(gid, config, **edits):
            self.assertTrue(lock.locked())
            saved.append((config, edits))
            return config

        cog = NS(_guild_lock=lambda _: lock, _get_config=lambda _: deepcopy(latest),
                 _apply_state=AsyncMock(), _save_sync_fields=save)
        setting = {"database_key": "antibeast", "type": "antibeast_config",
                   "trigger": web._apply_antibeast_panel_config}
        with (
            patch.object(web.bot, "get_cog", return_value=cog),
            patch.object(web.bot, "get_guild", return_value=self.session.guild),
            patch.object(gs, "load_antibeast_config", return_value=before),
        ):
            async with lock:
                task = asyncio.create_task(gs.apply_registered_setting(
                    1, "AntiBeast", setting, {**before, "enabled": False},
                ))
                await asyncio.sleep(0)
                self.setter.assert_not_called()
                self.assertFalse(task.done())
            await task
            with self.assertRaises(ValueError):
                await gs.apply_registered_setting(1, "AntiBeast", setting, {**before, "bypass_roles": [3]})
        self.setter.assert_not_called()
        self.assertEqual(saved, [({**latest, "enabled": False}, {"enabled": False})])


class WebPanelTests(unittest.TestCase):
    def test_antibeast_failed_sync_does_not_write_or_report_success(self):
        before = {"enabled": False, "bypass_roles": []}
        setting = {"database_key": "antibeast", "type": "antibeast_config",
                   "trigger": AsyncMock(side_effect=RuntimeError("fixture"))}
        payload = {"module": "test", "key": "antibeast", "value": {**before, "enabled": True}}
        with (
            web.app.test_request_context(json=payload),
            patch.dict(web.settings, {"test": {"settings": [setting]}}),
            patch.object(web, "get_server_config", return_value=before),
            patch.object(web, "set_server_config") as save,
            patch.object(web, "_coerce_antibeast_config", return_value=payload["value"]),
            patch.object(web, "log"),
        ):
            response = web.app.make_response(inspect.unwrap(web.api_set_settings)("1"))
        self.assertEqual(response.status_code, 500)
        setting["trigger"].assert_awaited_once_with(1, payload["value"], before)
        save.assert_not_called()

    def post(self, key, value):
        payload = {"module": "test", "key": key, "value": value}
        with (
            web.app.test_request_context(json=payload),
            patch.dict(web.settings, {"test": {"settings": [number_setting(key)]}}),
            patch.object(web, "get_server_config", return_value=None),
            patch.object(web, "set_server_config", return_value=True) as save,
            patch.object(web, "log"),
        ):
            response = web.app.make_response(inspect.unwrap(web.api_set_settings)("1"))
        return response, save

    def test_numeric_post_boundaries_and_resets(self):
        for key, raw in (("dsize_surgery_max", 0), ("dsize_surgery_max", "101"),
                         ("dsize_max", 1001), ("dsize_drop_item_chance", -1),
                         ("REPORT_RATE_LIMIT", 2**31), ("REPORT_RATE_LIMIT", 0.5),
                         ("REPORT_RATE_LIMIT", True)):
            with self.subTest(key=key, raw=raw):
                response, save = self.post(key, raw)
                self.assertEqual(response.status_code, 400)
                save.assert_not_called()
        for key, raw, expected in (("dsize_surgery_max", "", 10), ("dsize_surgery_percent", None, 10),
                                   ("dsize_drop_item_chance", "0", 0), ("REPORT_RATE_LIMIT", 0, 0),
                                   ("REPORT_RATE_LIMIT", "  ", 300)):
            with self.subTest(key=key, raw=raw):
                response, save = self.post(key, raw)
                self.assertEqual(response.get_json()["value"], expected)
                save.assert_called_once_with(1, key, expected)
        self.assertEqual(dsize_setting("dsize_surgery_max", 0), 10)
        self.assertEqual(dsize_setting("dsize_drop_item_chance", 0), 0)
        self.assertEqual(normalize_report_rate_limit(None), 300)
        self.assertEqual(normalize_report_rate_limit("0"), 0)

    def test_web_color_is_normalized_or_rejected(self):
        self.assertEqual(web._coerce("#5865f2", "color"), "5865F2")
        self.assertIsNone(web._coerce("", "color"))
        for invalid in ("fff", "red", 5865):
            with self.subTest(invalid), self.assertRaises(ValueError):
                web._coerce(invalid, "color")

    @unittest.skipUnless(shutil.which("node"), "Node required for web color input tests")
    def test_web_color_input_keeps_swatch_and_text_in_sync(self):
        source = (ROOT / "static/js/panel.js").read_text(encoding="utf-8")
        section = source[source.index("const DEFAULT_COLOR ="):source.index("function buildTextInput(")]
        script = """
            const assert = require('node:assert/strict');
            const saves = [];
            const debounceSave = (mod, key, value) => saves.push(value);
            const document = {createElement: () => {
                const classes = new Set(), listeners = {};
                return {listeners, children: [], setAttribute() {}, append(...items) { this.children.push(...items); },
                    addEventListener(name, run) { listeners[name] = run; },
                    classList: {toggle: (c, on) => on ? classes.add(c) : classes.delete(c),
                        remove: c => classes.delete(c), contains: c => classes.has(c)}};
            }};
        """ + section + """
            const build = value => buildColorInput('Ticket', {database_key: 'color', display: 'Color'}, value).children;
            const type = (input, value) => { input.value = value; input.listeners.input(); };
            for (const [saved, text, color] of [['ed4245', 'ED4245', '#ed4245'], [null, '', '#5865f2'], ['fff', '', '#5865f2']]) {
                const [swatch, hex] = build(saved);
                assert.deepEqual([hex.value, swatch.value], [text, color]);
            }
            const [swatch, hex] = build(null);
            type(swatch, '#57f287'); assert.equal(hex.value, '57F287');
            type(hex, '#ED42'); assert.ok(hex.classList.contains('invalid')); assert.equal(swatch.value, '#57f287');
            type(hex, '#ed4245'); assert.ok(!hex.classList.contains('invalid')); assert.equal(swatch.value, '#ed4245');
            type(hex, ''); assert.equal(swatch.value, '#5865f2');
            assert.deepEqual(saves, ['57F287', 'ED4245', null]);
        """
        subprocess.run([shutil.which("node"), "-"], input=script, text=True,
                       encoding="utf-8", capture_output=True, check=True, timeout=10)

    @unittest.skipUnless(shutil.which("node"), "Node required for web save queue tests")
    def test_saves_are_serialized_per_key_without_stale_callbacks(self):
        source = (ROOT / "static/js/panel.js").read_text(encoding="utf-8")
        section = source[source.index("// ---- Saving ----"):source.index("function setIndicator(")]
        script = """
            const assert = require('node:assert/strict');
            const currentValues = {}, GUILD_ID = 1, t = k => k;
            const sent = [], callbacks = [], indicators = [], errors = [];
            const setIndicator = (id, cls) => indicators.push([id, cls]);
            const showToast = msg => errors.push(msg);
            const turn = () => new Promise(resolve => setTimeout(resolve, 10));
            function fetch(url, options) {
                const {value} = JSON.parse(options.body);
                return new Promise((resolve, reject) => sent.push({value, reject,
                    finish: () => resolve({json: async () => ({success: true, value})})}));
            }
        """ + section + """
            (async () => {
                const queue = value => debounceSave('mod','key',value,0, r => callbacks.push(r.value));
                queue('first'); await turn();
                queue('second'); await turn();
                queue('last'); await turn();
                const other = doSave('mod', 'another', 1);
                await turn();
                assert.deepEqual(sent.map(r => r.value), ['first', 1]);
                sent[1].finish(); await other;
                sent[0].finish(); await turn();
                assert.deepEqual(sent.map(r => r.value), ['first', 1, 'last']);
                assert.equal(currentValues.mod.key, undefined);
                assert.deepEqual(callbacks, []);
                sent[2].finish(); await turn();
                assert.deepEqual(callbacks, ['last']);
                assert.equal(currentValues.mod.key, 'last');
                const old = doSave('mod', 'key', 2); await turn();
                const latest = doSave('mod', 'key', 3);
                sent[3].reject(new Error('obsolete'));
                assert.ok((await old).superseded);
                await turn(); sent[4].finish(); await latest;
                assert.equal(currentValues.mod.key, 3);
                assert.deepEqual(errors, []);
                assert.deepEqual(indicators.at(-1), ['mod::key', 'saved']);
            })().catch(e => { console.error(e); process.exitCode = 1; });
        """
        subprocess.run([shutil.which("node"), "-"], input=script, text=True,
                       encoding="utf-8", capture_output=True, check=True, timeout=10)
