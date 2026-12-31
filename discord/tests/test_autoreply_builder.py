import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import AutoReply as ar
import globalenv
import i18n

# all.py enables AutoReply before importing the setup wizard. Isolate that
# configuration from tests that intentionally import it with optional cogs off.
with patch.dict(sys.modules), patch.object(globalenv, "modules", ["AutoReply"]), \
     patch.object(globalenv, "bot", NS(add_cog=AsyncMock(), get_cog=Mock())):
    sys.modules.pop("gettingstarted", None)
    import gettingstarted as gs


class AutoReplyColorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.cog = ar.AutoReply(None)
        self.interaction = NS(
            guild=NS(id=1, channels=[]),
            user=NS(id=2, guild_permissions=NS(manage_guild=True)),
            response=NS(send_modal=AsyncMock(), send_message=AsyncMock(), defer=AsyncMock(), is_done=lambda: False),
            followup=NS(send=AsyncMock()),
        )
        self.builder = ar.AutoReplyBuilderView(self.cog, self.interaction)
        self.builder.message = NS(edit=AsyncMock())
        self.enterContext(patch.object(ar, "get_server_config", side_effect=lambda g, k, d: d))
        self.save = self.enterContext(patch.object(ar, "set_server_config", return_value=True))
        self.enterContext(patch.object(ar, "log"))

    async def submit(self, response, color, *, chance="75"):
        modal = ar.AutoReplyBuilderContentModal(self.builder)
        payload = modal.to_components()
        for label, value in zip(payload, ("hello", response, color, chance), strict=True):
            label["component"]["value"] = value
        # Exercise nested Label dispatch, including a null or zero color.
        modal._refresh(self.interaction, payload, {})
        await modal.on_submit(self.interaction)
        return modal

    async def test_modal_uses_localized_labels_and_reads_existing_color_including_black(self):
        for locale in ("zh-TW", "en", "ja"):
            with self.subTest(locale=locale), i18n.use_locale(locale):
                self.builder.state["response_text"] = "{embedtitle:Hello}{embedcolor:#000000}"
                await self.builder.open_content_modal(self.interaction)
                modal = self.interaction.response.send_modal.await_args.args[0]
                fields = modal.to_components()
                self.assertEqual(modal.title, i18n.t("autoreply.modal.builder_title"))
                self.assertEqual([field["label"] for field in fields], [
                    i18n.t("autoreply.field.trigger"), i18n.t("autoreply.field.response"),
                    i18n.t("autoreply.modal.embed_color_label"), i18n.t("autoreply.modal.random_chance_label"),
                ])
                self.assertEqual([field["type"] for field in fields], [18] * 4)
                self.assertEqual([field["component"]["type"] for field in fields], [4, 4, 28, 4])
                picker = fields[2]
                self.assertNotIn("autoreply.", picker["label"])
                self.assertEqual(picker["description"], i18n.t("autoreply.modal.embed_color_hint"))
                self.assertLessEqual(len(picker["description"]), 100)
                self.assertFalse(picker["component"]["required"])
                self.assertEqual(picker["component"]["default"], 0)
                self.assertEqual(self.builder.build_embed().colour.value, 0)
                self.assertEqual(self.builder.build_embed(color=0xED4245).colour.value, 0xED4245)

    async def test_picked_color_reaches_the_saved_template_and_rendered_embed(self):
        await self.submit("Hi {user}", 0)
        self.assertEqual(self.builder.state["response_text"], "{embeddescription:Hi {user}}{embedcolor:000000}")
        self.assertEqual(self.builder.message.edit.await_args.kwargs["embed"].colour.value, 0)
        self.save.assert_not_called()
        await self.builder.save_rule(self.interaction)
        rule, = self.save.call_args.args[2]
        self.assertEqual((rule["trigger"], rule["random_chance"]), (["hello"], 75))
        message = NS(
            content="hello", channel=NS(name="demo"),
            guild=NS(id=1, name="guild", icon=None, owner=None, banner=None,
                     member_count=1, roles=[], premium_subscription_count=0),
            author=NS(id=2, name="name", display_avatar=None, mention="<@2>", created_at=datetime.now(timezone.utc)),
        )
        content, _, embed, _, _ = await self.cog._process_response_v2(rule["response"][0], message)
        self.assertFalse(content)
        self.assertEqual(embed.description, "Hi <@2>")
        self.assertEqual(embed.colour.value, 0)

    async def test_existing_template_edits_and_clear_preserve_all_other_directives(self):
        original = "Hi {user}{embedtitle:{guild}}{EmbedColor:0xabc123}{embedfield:When:{date}}"
        self.builder.state["response_text"] = original
        modal = await self.submit(original, 0x57F287)
        self.assertEqual(modal.color_input.default.value, 0xABC123)
        base = original.replace("{EmbedColor:0xabc123}", "")
        self.assertEqual(self.builder.state["response_text"], original.replace("{EmbedColor:0xabc123}", "{embedcolor:57F287}"))
        await self.submit(self.builder.state["response_text"], None)
        self.assertEqual(self.builder.state["response_text"], base)
        self.assertEqual(self.builder.build_embed().colour, discord.Colour.blurple())

    async def test_unchanged_picker_preserves_manual_mixed_and_dynamic_colors_verbatim(self):
        original = "{embedtitle:demo}{embedcolor:112233}"
        self.builder.state["response_text"] = original
        changed = original.replace("112233", "#ffeedd")
        await self.submit(changed, 0x112233)
        self.assertEqual(self.builder.state["response_text"], changed)
        for body in (original + "\n" + changed, "{embedtitle:demo}{embedcolor:{guildvar:theme}}", "a,b"):
            with self.subTest(body=body):
                self.builder.state["response_text"] = body
                modal = await self.submit(body, None)
                self.assertIsNone(modal.color_input.default)
                self.assertEqual(self.builder.state["response_text"], body)

    async def test_alternative_and_timed_embeds_are_colored_independently(self):
        color = discord.Colour(0x123ABC)
        tag = "{embedcolor:123ABC}"
        for delimiter in ("\n", ",", "{newmsg:1}", "{edit:2}"):
            with self.subTest(delimiter=delimiter):
                one, two = "{embedtitle:Hi {user}}", "{embeddescription:{if:1==1:yes:else:no}}"
                text = one + "{embedcolor:abc123}{embedcolor:cab123}" + delimiter + two
                result = ar._set_builder_color(text, color)
                self.assertEqual(result, one + tag + delimiter + two + tag)
                self.assertEqual(ar._builder_color(result), color.value)
                self.assertEqual(ar._set_builder_color(result, None), one + delimiter + two)

    async def test_preview_and_save_keep_commas_inside_fields_and_timed_edits_in_the_same_template(self):
        await self.submit("{embeddescription:Hi, {user}}{edit:1}Bye,Thanks", 0x123456)
        tag = "{embedcolor:123456}"
        expected = [
            f"{{embeddescription:Hi, {{user}}}}{tag}{{edit:1}}{{embeddescription:Bye}}{tag}",
            f"{{embeddescription:Thanks}}{tag}",
        ]
        preview = self.builder.build_embed().fields[1].value
        self.assertEqual(preview, "\n".join(f"• {reply}" for reply in expected))
        await self.builder.save_rule(self.interaction)
        saved, = self.save.call_args.args[2]
        self.assertEqual(saved["response"], expected)

    async def test_invalid_color_changes_and_invalid_chance_do_not_overwrite_draft(self):
        original = self.builder.state.copy()
        for text, chance, error in (
            ("a" * 1999, "75", "builder_color_too_long"),
            ("😀" * 999, "75", "builder_color_too_long"),
            ("{embedcolor:123456}", "75", "need_response"),
            ("{if:1==1:{embedtitle:yes}:else:no}", "75", "builder_color_complex"),
            ("{embedtitle:demo}{embedcolor:{guildvar:theme}}", "75", "builder_color_complex"),
            ("{react:😺}", "75", "builder_color_complex"),
            ("normal", "101", "random_chance_range"),
        ):
            with self.subTest(text=text[:40]):
                await self.submit(text, 0xFF00FF, chance=chance)
                self.interaction.response.send_message.assert_awaited_with(i18n.t(f"autoreply.err.{error}"), ephemeral=True)
                self.assertEqual(self.builder.state, original)
        self.builder.message.edit.assert_not_awaited()
        self.save.assert_not_called()

    async def test_modal_cannot_revive_a_closed_builder(self):
        self.builder.stop()
        await self.submit("test", 123)
        self.assertEqual(self.builder.state["response_text"], "")
        self.builder.message.edit.assert_not_awaited()
        self.interaction.response.send_message.assert_awaited_with(i18n.t("autoreply.builder.timed_out_desc"), ephemeral=True)

    async def test_setup_editor_rechecks_permissions_then_saves_existing_rule(self):
        rule = self.cog._build_autoreply_rule(self.interaction.guild, "equals", "hello", "{embedtitle:demo}")
        session = gs.GettingStartedSession(self.interaction.guild, 2, message=self.builder.message)
        session.render = AsyncMock()
        self.builder = gs.GettingStartedAutoReplyBuilderView(
            session, "AutoReply", self.cog, self.interaction, rule_index=0, snapshot=rule,
        )
        with patch.object(gs, "get_server_config", return_value=[rule]), \
             patch.object(gs, "set_server_config", return_value=True) as save, \
             patch.object(gs.bot, "get_cog", return_value=self.cog):
            self.interaction.user.guild_permissions.manage_guild = False
            await self.submit("{embedtitle:demo}", 0xFFFFFF)
            self.assertEqual(self.builder.state["response_text"], "{embedtitle:demo}")
            self.interaction.user.guild_permissions.manage_guild = True
            await self.submit("{embedtitle:demo}", 0xFFFFFF)
            await self.builder.save_rule(self.interaction)
            saved, = save.call_args.args[2]
            self.assertEqual(saved["response"], ["{embedtitle:demo}{embedcolor:FFFFFF}"])
            self.assertEqual(rule["response"], ["{embedtitle:demo}"])
            self.assertIn(("AutoReply", "autoreplies"), session.changes)
