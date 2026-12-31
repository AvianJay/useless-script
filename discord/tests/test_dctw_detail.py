import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import discord

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import component_limits as limits
import dctw
import i18n


class DirectoryDetailTests(unittest.IsolatedAsyncioTestCase):
    async def detail(self, resource="bots", *, owned=False, **fields):
        item = {"id": 42, "name": "Directory demo", "description": "Short description", **fields}
        cog = NS(
            _get_read_api_key=Mock(return_value=None),
            _is_owned_listing=AsyncMock(return_value=owned),
            _format_user_refs=AsyncMock(return_value="A developer" if fields.get("devs") else ""),
            _format_server_admins=AsyncMock(return_value="An admin" if fields.get("admins") else ""),
            _do_post_action=AsyncMock(),
        )
        view = await dctw.DCTWDetailView.build(
            cog, user_id=12, resource=resource, sort_mode="votes", items=[item] * 11,
            page_index=1, query_text="demo", selected_item=item,
        )
        payload = view.to_components()
        self.assertLessEqual(view.total_children_count, 40)
        self.assertLessEqual(view.content_length(), limits.TEXT_BUDGET)
        self.assertLessEqual(limits.message_size(payload), limits.BYTE_BUDGET)
        for row in payload:
            if row["type"] == 1:
                self.assertIn(len(row["components"]), range(1, 6))
        return view

    @staticmethod
    def links(view):
        controls = [
            item for row in view.to_components() if row["type"] == 1
            for item in row["components"]
        ]
        menu, = [item for item in controls if item["type"] == 25]
        return (
            [item["url"] for item in controls if item.get("url")],
            [item for group in menu["groups"] for item in group["components"]],
        )

    async def test_bot_summary_is_visible_and_secondary_links_are_native_actions(self):
        for locale in ("zh-TW", "en", "ja"):
            with self.subTest(locale=locale), i18n.use_locale(locale):
                view = await self.detail(
                    owned=True, introduce="Extended introduction", devs=[42],
                    socialLinks={"X": "https://x.example.com/demo"}, avatar="https://example.com/bot.png",
                    inviteLink="https://example.com/invite", serverLink="support.example.com", webLink="example.com",
                )
                details, = [item for item in view.walk_children() if isinstance(item, discord.ui.Collapsible)]
                self.assertEqual([item.label for item in details.items], [
                    i18n.t(f"dctw.heading.{key}") for key in ("introduce", "social_links", "developers")
                ])
                self.assertFalse(any(item.expanded for item in details.items))
                self.assertEqual([child.content for child in details.walk_children()], [
                    "Extended introduction", "X: https://x.example.com/demo", "A developer",
                ])
                visible = [item.content for item in view.children[0].children if isinstance(item, discord.ui.TextDisplay)]
                self.assertIn("Short description", "\n".join(visible))
                self.assertNotIn("Extended introduction", "\n".join(visible))
                primary, actions = self.links(view)
                self.assertEqual(primary, ["https://example.com/invite"])
                self.assertEqual([action["url"] for action in actions], [
                    "https://support.example.com", "https://example.com", "https://dctw.xyz/bots/42",
                ])
                for action in actions:
                    self.assertEqual((action["type"], action["style"]), (26, 3))
                    self.assertNotIn("custom_id", action)
                self.assertIn(view.bump_button, list(view.walk_children()))

    async def test_server_features_and_admins_fold_without_hiding_join_or_voting(self):
        view = await self.detail(
            "servers", admins=[{"id": 42}], features="Community, Events", inviteLink="https://example.com/join",
        )
        details, = [item for item in view.walk_children() if isinstance(item, discord.ui.Collapsible)]
        self.assertEqual([item.label for item in details.items], [
            i18n.t("dctw.heading.server_features"), i18n.t("dctw.heading.admins"),
        ])
        self.assertEqual(self.links(view)[0], ["https://example.com/join"])
        self.assertNotIn(view.bump_button, list(view.walk_children()))
        other = NS(user=NS(id=1), response=NS(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(other))
        self.assertTrue(other.response.send_message.await_args.kwargs["ephemeral"])
        owner = NS(user=NS(id=12), response=NS(edit_message=AsyncMock()))
        self.assertTrue(await view.interaction_check(owner))
        await view.vote_button.callback(owner)
        view.cog._do_post_action.assert_awaited_once_with(owner, "servers", 42, "vote")
        await view.back_button.callback(owner)
        listing = owner.response.edit_message.await_args.kwargs["view"]
        self.assertEqual((listing.page_index, listing.sort_mode, listing.query_text), (1, "votes", "demo"))

    async def test_empty_duplicates_and_invalid_links_do_not_create_empty_components(self):
        view = await self.detail(
            introduce="Short description", socialLinks={"X": "javascript:void(0)"},
            inviteLink="https://example.com/invite", serverLink="https://example.com/invite",
            webLink="https://example.com/" + "z" * 513,
        )
        self.assertFalse(any(isinstance(item, discord.ui.Collapsible) for item in view.walk_children()))
        primary, actions = self.links(view)
        self.assertEqual(primary, ["https://example.com/invite"])
        self.assertEqual([action["url"] for action in actions], ["https://dctw.xyz/bots/42"])
        no_invite = await self.detail(inviteLink="https://", serverLink="https://support.example.com")
        self.assertEqual(self.links(no_invite)[0], [])
        self.assertEqual(len(self.links(no_invite)[1]), 2)

    async def test_large_template_still_has_a_preview_controls_and_a_link_to_the_full_page(self):
        view = await self.detail(
            "templates", description="說明🌏" * 4000, introduce="日本語" * 5000,
            shareLink="https://example.com/apply",
            screenshots=[f"https://example.com/{'x' * 490}/{index}.png" for index in range(10)],
        )
        self.assertIn(view.comments_button, list(view.walk_children()))
        self.assertEqual(self.links(view)[0], ["https://example.com/apply"])
        self.assertEqual(self.links(view)[1][0]["url"], "https://dctw.xyz/templates/42")
        details, = [item for item in view.walk_children() if isinstance(item, discord.ui.Collapsible)]
        self.assertTrue(details.items[0].description.endswith("…"))
        self.assertLessEqual(len(details.items[0].description.encode("utf-16-le")) // 2, 100)
        self.assertTrue(all(item.content.endswith("…") for item in details.walk_children()))
        self.assertEqual(len(view.selected_item["description"]), 12000)
