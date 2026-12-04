import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

DISCORD_DIR = Path(__file__).resolve().parents[1]
if str(DISCORD_DIR) not in sys.path:
    sys.path.insert(0, str(DISCORD_DIR))

import i18n
import Ticket


class TicketRuntimeNameTests(unittest.IsolatedAsyncioTestCase):
    def test_translation_helper_is_imported(self):
        self.assertIs(Ticket.t, i18n.t)

    async def test_claim_precheck_can_translate_before_ticket_loop(self):
        interaction = SimpleNamespace(
            guild=SimpleNamespace(id=1),
            channel=SimpleNamespace(id=2),
        )
        with (
            patch.object(Ticket, "find_ticket", return_value=None),
            patch.object(Ticket, "t", side_effect=lambda key, **kwargs: key),
        ):
            result = await Ticket.claim_ticket(interaction)

        self.assertEqual(result, "ticket.err.not_a_ticket")

    async def test_panel_command_can_translate_missing_channel_error(self):
        interaction = SimpleNamespace(
            response=SimpleNamespace(defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
            guild=SimpleNamespace(id=1, get_channel=lambda channel_id: None),
        )
        with (
            patch.object(Ticket, "get_server_config", return_value=None),
            patch.object(Ticket, "t", side_effect=lambda key, **kwargs: key),
        ):
            await Ticket.TicketCog.panel.callback(None, interaction, None)

        interaction.response.defer.assert_awaited_once_with(ephemeral=True)
        interaction.followup.send.assert_awaited_once_with(
            "ticket.err.panel_channel_missing", ephemeral=True,
        )

    async def test_panel_command_can_translate_success(self):
        class FakeTextChannel:
            mention = "#tickets"

        channel = FakeTextChannel()
        interaction = SimpleNamespace(
            response=SimpleNamespace(defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
            guild=SimpleNamespace(id=1),
        )
        publish_panel = AsyncMock(return_value=None)
        with (
            patch.object(Ticket.discord, "TextChannel", FakeTextChannel),
            patch.object(Ticket, "publish_panel", publish_panel),
            patch.object(Ticket, "t", side_effect=lambda key, **kwargs: key),
        ):
            await Ticket.TicketCog.panel.callback(None, interaction, channel)

        publish_panel.assert_awaited_once_with(interaction.guild, channel)
        interaction.followup.send.assert_awaited_once_with(
            "ticket.msg.panel_published", ephemeral=True,
        )


def _config_getter(values: dict):
    return lambda guild_id, key, default=None: values.get(key, default)


class TicketOpenModalConfigTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_form_uses_localized_texts(self):
        with (
            patch.object(Ticket, "get_server_config", side_effect=_config_getter({})),
            i18n.use_locale("en"),
        ):
            modal = Ticket.TicketOpenModal(1)

        self.assertEqual(modal.title, "Open a ticket")
        self.assertEqual(len(modal.children), 2)
        self.assertEqual(modal.subject.label, "Subject")
        self.assertIsNone(modal.subject.placeholder)
        self.assertTrue(modal.subject.required)
        self.assertEqual(modal.detail.label, "Description")
        self.assertFalse(modal.detail.required)

    async def test_custom_form_texts_and_type_placeholder(self):
        values = {
            "ticket_modal_title": "申請 {type}",
            "ticket_modal_subject_label": "你的遊戲 ID",
            "ticket_modal_subject_placeholder": "例如 Steve123",
            "ticket_modal_subject_required": False,
            "ticket_modal_detail_label": "原因",
            "ticket_modal_detail_placeholder": "請說明原因",
            "ticket_modal_detail_required": True,
        }
        with patch.object(Ticket, "get_server_config", side_effect=_config_getter(values)):
            modal = Ticket.TicketOpenModal(1, {"id": "abc", "label": "白名單"})

        self.assertEqual(modal.title, "申請 白名單")
        self.assertEqual(modal.subject.label, "你的遊戲 ID")
        self.assertEqual(modal.subject.placeholder, "例如 Steve123")
        self.assertFalse(modal.subject.required)
        self.assertEqual(modal.detail.label, "原因")
        self.assertEqual(modal.detail.placeholder, "請說明原因")
        self.assertTrue(modal.detail.required)

    async def test_texts_are_truncated_to_discord_limits(self):
        values = {
            "ticket_modal_title": "T" * 100,
            "ticket_modal_subject_label": "L" * 100,
            "ticket_modal_subject_placeholder": "P" * 200,
        }
        with patch.object(Ticket, "get_server_config", side_effect=_config_getter(values)):
            modal = Ticket.TicketOpenModal(1)

        self.assertEqual(len(modal.title), Ticket.MODAL_TITLE_MAX)
        self.assertEqual(len(modal.subject.label), Ticket.MODAL_LABEL_MAX)
        self.assertEqual(len(modal.subject.placeholder), Ticket.MODAL_PLACEHOLDER_MAX)

    async def test_default_length_limits(self):
        with patch.object(Ticket, "get_server_config", side_effect=_config_getter({})):
            modal = Ticket.TicketOpenModal(1)

        self.assertIsNone(modal.subject.min_length)
        self.assertEqual(modal.subject.max_length, 100)
        self.assertIsNone(modal.detail.min_length)
        self.assertEqual(modal.detail.max_length, 1000)

    async def test_custom_length_limits(self):
        values = {
            "ticket_modal_subject_min_length": 3,
            "ticket_modal_subject_max_length": 32,
            "ticket_modal_detail_min_length": "50",
            "ticket_modal_detail_max_length": "4000",
        }
        with patch.object(Ticket, "get_server_config", side_effect=_config_getter(values)):
            modal = Ticket.TicketOpenModal(1)

        self.assertEqual(modal.subject.min_length, 3)
        self.assertEqual(modal.subject.max_length, 32)
        self.assertEqual(modal.detail.min_length, 50)
        self.assertEqual(modal.detail.max_length, 4000)

    async def test_length_limits_are_clamped(self):
        values = {
            # 最少字數大於最多字數 → 以最多字數為準
            "ticket_modal_subject_min_length": 500,
            "ticket_modal_subject_max_length": 20,
            # 超出 Discord / embed 上限與負數
            "ticket_modal_detail_min_length": -5,
            "ticket_modal_detail_max_length": 99999,
        }
        with patch.object(Ticket, "get_server_config", side_effect=_config_getter(values)):
            modal = Ticket.TicketOpenModal(1)

        self.assertEqual(modal.subject.min_length, 20)
        self.assertEqual(modal.subject.max_length, 20)
        self.assertIsNone(modal.detail.min_length)
        self.assertEqual(modal.detail.max_length, Ticket.DETAIL_LENGTH_CEILING)

        values = {"ticket_modal_subject_max_length": 5000, "ticket_modal_detail_max_length": "abc"}
        with patch.object(Ticket, "get_server_config", side_effect=_config_getter(values)):
            form = Ticket.get_modal_config(1)
        self.assertEqual(form["subject_max_length"], Ticket.SUBJECT_LENGTH_CEILING)
        self.assertEqual(form["detail_max_length"], Ticket.DETAIL_MAX_LENGTH_DEFAULT)

    async def test_detail_field_can_be_hidden(self):
        values = {"ticket_modal_detail_enabled": False}
        with patch.object(Ticket, "get_server_config", side_effect=_config_getter(values)):
            modal = Ticket.TicketOpenModal(1)

        self.assertEqual(modal.children, [modal.subject])
        self.assertIsNone(modal.detail)

        interaction = SimpleNamespace(response=SimpleNamespace(defer=AsyncMock()))
        modal.subject._value = "  help  "
        open_ticket = AsyncMock()
        with patch.object(Ticket, "open_ticket", open_ticket):
            await modal.on_submit(interaction)
        open_ticket.assert_awaited_once_with(interaction, None, "help", "")


class TicketOpenButtonTests(unittest.IsolatedAsyncioTestCase):
    def _interaction(self):
        return SimpleNamespace(
            guild=SimpleNamespace(id=1),
            user=SimpleNamespace(id=2),
            response=SimpleNamespace(defer=AsyncMock(), send_modal=AsyncMock(), send_message=AsyncMock()),
        )

    async def test_modal_disabled_opens_ticket_directly(self):
        interaction = self._interaction()
        open_ticket = AsyncMock()
        with (
            patch.object(Ticket, "precheck_open", return_value=None),
            patch.object(Ticket, "get_server_config", side_effect=_config_getter({"ticket_modal_enabled": False})),
            patch.object(Ticket, "open_ticket", open_ticket),
        ):
            await Ticket.handle_open_button(interaction, None)

        interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
        interaction.response.send_modal.assert_not_awaited()
        open_ticket.assert_awaited_once_with(interaction, None, "", "")

    async def test_modal_enabled_by_default(self):
        interaction = self._interaction()
        open_ticket = AsyncMock()
        with (
            patch.object(Ticket, "precheck_open", return_value=None),
            patch.object(Ticket, "get_server_config", side_effect=_config_getter({})),
            patch.object(Ticket, "open_ticket", open_ticket),
        ):
            await Ticket.handle_open_button(interaction, None)

        interaction.response.send_modal.assert_awaited_once()
        self.assertIsInstance(interaction.response.send_modal.await_args.args[0], Ticket.TicketOpenModal)
        open_ticket.assert_not_awaited()


_FULL_THREAD_PERMS = Ticket.discord.Permissions(
    view_channel=True, create_private_threads=True, send_messages_in_threads=True,
    manage_threads=True, embed_links=True,
)


def _fake_thread(guild, thread_id=99):
    thread = MagicMock(spec=Ticket.discord.Thread)
    thread.id = thread_id
    thread.guild = guild
    thread.archived = False
    thread.mention = f"<#{thread_id}>"
    thread.send = AsyncMock(return_value=SimpleNamespace(id=500))
    return thread


def _fake_parent(channel_id=5, bot_perms=_FULL_THREAD_PERMS, member_perms=_FULL_THREAD_PERMS):
    parent = MagicMock(spec=Ticket.discord.TextChannel)
    parent.id = channel_id
    parent.mention = f"<#{channel_id}>"
    me = object()
    parent.permissions_for.side_effect = lambda target: bot_perms if target is me else member_perms
    return parent, me


class TicketThreadModeTests(unittest.IsolatedAsyncioTestCase):
    def _guild(self, parent=None, me=None, roles=None, threads=None):
        channels = {parent.id: parent} if parent is not None else {}
        roles = roles or {}
        threads = threads or {}
        return SimpleNamespace(
            id=1, me=me,
            get_channel=lambda cid: channels.get(cid),
            get_channel_or_thread=lambda cid: threads.get(cid) or channels.get(cid),
            get_role=lambda rid: roles.get(rid),
        )

    def _precheck(self, guild, values):
        member = SimpleNamespace(id=2, roles=[])
        config = {"ticket_enabled": True, "ticket_mode": "thread", **values}
        with (
            patch.object(Ticket, "get_server_config", side_effect=_config_getter(config)),
            patch.object(Ticket, "get_active_tickets", return_value=[]),
            patch.object(Ticket, "t", side_effect=lambda key, **kwargs: key),
        ):
            return Ticket.precheck_open(guild, member)

    def test_unknown_mode_falls_back_to_channel(self):
        with patch.object(Ticket, "get_server_config", side_effect=_config_getter({"ticket_mode": "bogus"})):
            self.assertEqual(Ticket.get_ticket_mode(1), "channel")

    def test_precheck_thread_mode_skips_category_and_uses_panel_channel(self):
        parent, me = _fake_parent()
        guild = self._guild(parent, me)
        self.assertIsNone(self._precheck(guild, {"ticket_panel_channel": parent.id}))

    def test_precheck_thread_mode_requires_parent_channel(self):
        self.assertEqual(self._precheck(self._guild(), {}), "ticket.err.no_thread_channel")

    def test_precheck_thread_mode_checks_bot_permissions(self):
        parent, me = _fake_parent(bot_perms=Ticket.discord.Permissions(view_channel=True, send_messages_in_threads=True))
        guild = self._guild(parent, me)
        self.assertEqual(self._precheck(guild, {"ticket_thread_channel": parent.id}), "ticket.err.bot_thread_perms")

    def test_precheck_thread_mode_checks_opener_permissions(self):
        parent, me = _fake_parent(member_perms=Ticket.discord.Permissions(view_channel=True))
        guild = self._guild(parent, me)
        self.assertEqual(self._precheck(guild, {"ticket_thread_channel": parent.id}), "ticket.err.member_thread_perms")

    async def test_create_ticket_opens_private_thread(self):
        parent, me = _fake_parent()
        role = SimpleNamespace(id=10, mention="<@&10>")
        guild = self._guild(parent, me, roles={10: role})
        thread = _fake_thread(guild)
        parent.create_thread = AsyncMock(return_value=thread)
        opener = SimpleNamespace(id=2, name="alice", mention="<@2>")
        config = {"ticket_mode": "thread", "ticket_thread_channel": parent.id, "ticket_staff_roles": [10]}
        save = MagicMock()
        with (
            patch.object(Ticket, "get_server_config", side_effect=_config_getter(config)),
            patch.object(Ticket, "set_server_config"),
            patch.object(Ticket, "get_server_config_i18n", return_value="Hi {user}"),
            patch.object(Ticket, "get_active_tickets", return_value=[]),
            patch.object(Ticket, "save_active_tickets", save),
            patch.object(Ticket, "log"),
            patch.object(i18n, "resolve_locale", return_value="en"),
        ):
            channel = await Ticket.create_ticket(guild, opener, "help", "")

        self.assertIs(channel, thread)
        kwargs = parent.create_thread.await_args.kwargs
        self.assertEqual(kwargs["name"], "ticket-1")
        self.assertEqual(kwargs["type"], Ticket.discord.ChannelType.private_thread)
        self.assertFalse(kwargs["invitable"])
        self.assertEqual(kwargs["auto_archive_duration"], Ticket.THREAD_AUTO_ARCHIVE_MINUTES)
        thread.add_user.assert_awaited_once_with(opener)
        self.assertEqual(thread.send.await_count, 2)
        self.assertEqual(thread.send.await_args_list[0].kwargs["content"], "Hi <@2>")
        staff_call = thread.send.await_args_list[1]
        self.assertEqual(staff_call.args[0], "<@&10>")
        self.assertEqual(staff_call.kwargs["allowed_mentions"].roles, [role])
        saved = save.call_args.args[1][0]
        self.assertEqual(saved["channel_id"], 99)
        self.assertEqual(saved["kind"], "thread")
        self.assertEqual(saved["parent_id"], parent.id)
        self.assertEqual(saved["message_id"], 500)

    async def test_create_ticket_thread_can_skip_staff_mention(self):
        parent, me = _fake_parent()
        guild = self._guild(parent, me, roles={10: SimpleNamespace(id=10, mention="<@&10>")})
        thread = _fake_thread(guild)
        parent.create_thread = AsyncMock(return_value=thread)
        config = {
            "ticket_mode": "thread", "ticket_thread_channel": parent.id,
            "ticket_staff_roles": [10], "ticket_thread_mention_staff": False,
        }
        with (
            patch.object(Ticket, "get_server_config", side_effect=_config_getter(config)),
            patch.object(Ticket, "set_server_config"),
            patch.object(Ticket, "get_server_config_i18n", return_value="Hi"),
            patch.object(Ticket, "get_active_tickets", return_value=[]),
            patch.object(Ticket, "save_active_tickets"),
            patch.object(Ticket, "log"),
            patch.object(i18n, "resolve_locale", return_value="en"),
        ):
            await Ticket.create_ticket(guild, SimpleNamespace(id=2, name="a", mention="<@2>"), "", "")

        self.assertEqual(thread.send.await_count, 1)

    async def test_long_detail_is_split_across_embed_fields(self):
        parent, me = _fake_parent()
        guild = self._guild(parent, me)
        thread = _fake_thread(guild)
        parent.create_thread = AsyncMock(return_value=thread)
        config = {"ticket_mode": "thread", "ticket_thread_channel": parent.id, "ticket_thread_mention_staff": False}
        detail = "a" * 1024 + "b" * 1024 + "c" * 500
        with (
            patch.object(Ticket, "get_server_config", side_effect=_config_getter(config)),
            patch.object(Ticket, "set_server_config"),
            patch.object(Ticket, "get_server_config_i18n", return_value="Hi {subject}"),
            patch.object(Ticket, "get_active_tickets", return_value=[]),
            patch.object(Ticket, "save_active_tickets"),
            patch.object(Ticket, "log"),
            patch.object(i18n, "resolve_locale", return_value="en"),
        ):
            await Ticket.create_ticket(guild, SimpleNamespace(id=2, name="a", mention="<@2>"), "s" * 3000, detail)

        kwargs = thread.send.await_args_list[0].kwargs
        self.assertLessEqual(len(kwargs["content"]), 2000)
        fields = kwargs["embed"].fields
        detail_fields = [f for f in fields if f.inline is False]
        self.assertEqual([f.value for f in detail_fields], ["a" * 1024, "b" * 1024, "c" * 500])
        self.assertEqual(detail_fields[0].name, "Description")
        self.assertTrue(all(f.name == "\N{ZERO WIDTH SPACE}" for f in detail_fields[1:]))
        subject_field = next(f for f in fields if f.name == "Subject")
        self.assertEqual(len(subject_field.value), Ticket.EMBED_FIELD_VALUE_MAX)

    async def test_thread_is_removed_when_opener_cannot_be_added(self):
        parent, me = _fake_parent()
        guild = self._guild(parent, me)
        thread = _fake_thread(guild)
        thread.add_user.side_effect = Ticket.discord.HTTPException(SimpleNamespace(status=500, reason="x"), "boom")
        parent.create_thread = AsyncMock(return_value=thread)
        with (
            patch.object(Ticket, "get_server_config", side_effect=_config_getter({"ticket_mode": "thread", "ticket_thread_channel": parent.id})),
            patch.object(Ticket, "set_server_config"),
            patch.object(Ticket, "log"),
            patch.object(Ticket, "t", side_effect=lambda key, **kwargs: key),
            patch.object(i18n, "resolve_locale", return_value="en"),
        ):
            with self.assertRaises(Ticket.TicketError) as ctx:
                await Ticket.create_ticket(guild, SimpleNamespace(id=2, name="a", mention="<@2>"), "", "")

        self.assertEqual(str(ctx.exception), "ticket.err.thread_create_failed")
        thread.delete.assert_awaited_once()

    async def _close(self, config):
        guild = self._guild()
        guild.me = object()
        thread = _fake_thread(guild)
        thread.permissions_for.return_value = SimpleNamespace(read_message_history=False)
        partial = MagicMock()
        partial.edit = AsyncMock()
        thread.get_partial_message.return_value = partial
        entry = {"channel_id": 99, "owner_id": 2, "number": 7, "message_id": 500, "kind": "thread", "parent_id": 5}
        save = MagicMock()
        with (
            patch.object(Ticket, "get_server_config", side_effect=_config_getter(config)),
            patch.object(Ticket, "resolve_ticket", return_value=entry),
            patch.object(Ticket, "get_active_tickets", return_value=[entry]),
            patch.object(Ticket, "save_active_tickets", save),
            patch.object(Ticket, "log"),
            patch.object(i18n, "resolve_locale", return_value="en"),
        ):
            result = await Ticket.close_ticket(thread, SimpleNamespace(id=3, mention="<@3>"))
        save.assert_called_once_with(1, [])
        return result, thread, partial

    async def test_close_thread_archives_and_locks_by_default(self):
        result, thread, partial = await self._close({})
        self.assertIsNone(result)
        thread.edit.assert_awaited_once()
        self.assertTrue(thread.edit.await_args.kwargs["archived"])
        self.assertTrue(thread.edit.await_args.kwargs["locked"])
        partial.edit.assert_awaited_once_with(view=None)
        thread.delete.assert_not_awaited()

    async def test_close_thread_can_delete_instead(self):
        result, thread, _ = await self._close({"ticket_thread_archive_on_close": False})
        self.assertIsNone(result)
        thread.delete.assert_awaited_once()
        thread.edit.assert_not_awaited()

    def test_archived_thread_counts_while_parent_exists(self):
        parent, me = _fake_parent()
        entry = {"channel_id": 99, "kind": "thread", "parent_id": parent.id}
        self.assertTrue(Ticket.ticket_exists(self._guild(parent, me), entry))
        self.assertFalse(Ticket.ticket_exists(self._guild(), entry))
        self.assertFalse(Ticket.ticket_exists(self._guild(), {"channel_id": 99}))

    async def test_thread_and_parent_deletion_clear_entries(self):
        tickets = [
            {"channel_id": 99, "kind": "thread", "parent_id": 5},
            {"channel_id": 98, "kind": "thread", "parent_id": 6},
            {"channel_id": 40},
        ]
        save = MagicMock()
        with (
            patch.object(Ticket, "get_active_tickets", return_value=list(tickets)),
            patch.object(Ticket, "save_active_tickets", save),
        ):
            await Ticket.TicketCog.on_raw_thread_delete(None, SimpleNamespace(guild_id=1, thread_id=99))
            save.assert_called_once_with(1, tickets[1:])
            save.reset_mock()
            await Ticket.TicketCog.on_guild_channel_delete(None, SimpleNamespace(id=6, guild=SimpleNamespace(id=1)))
            save.assert_called_once_with(1, [tickets[0], tickets[2]])


if __name__ == "__main__":
    unittest.main()
