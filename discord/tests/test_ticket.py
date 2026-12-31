import contextlib
import io
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

DISCORD_DIR = Path(__file__).resolve().parents[1]
if str(DISCORD_DIR) not in sys.path:
    sys.path.insert(0, str(DISCORD_DIR))

import globalenv
import i18n

with patch.object(globalenv, "modules", ["Website"]):
    import Ticket
    import Website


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
    thread.send = AsyncMock(return_value=SimpleNamespace(id=500, delete=AsyncMock()))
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

    async def test_archive_failure_keeps_ticket_and_controls_then_retry_logs_once(self):
        log_channel = MagicMock()
        log_channel.id = 10
        log_channel.send = AsyncMock()
        guild = self._guild(log_channel)
        thread = _fake_thread(guild)
        thread.edit.side_effect = [
            Ticket.discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "denied"), None,
        ]
        controls = MagicMock()
        controls.edit = AsyncMock()
        thread.get_partial_message.return_value = controls
        closer = SimpleNamespace(id=3, mention="<@3>")
        entry = {"channel_id": 99, "owner_id": 2, "message_id": 500, "kind": "thread", "parent_id": 10}
        config = {Ticket.ACTIVE_TICKETS_KEY: [entry], "ticket_log_channel": 10}
        with (
            patch.object(Ticket, "get_server_config", side_effect=_config_getter(config)),
            patch.object(Ticket, "set_server_config", side_effect=lambda guild, key, data: config.update({key: data})),
            patch.object(Ticket, "config", return_value=""),
            patch.object(Ticket, "build_transcript_files",
                         AsyncMock(return_value=([SimpleNamespace(filename="ticket-7.html")], 5))),
            patch.object(Ticket, "log"),
            patch.object(Ticket, "t", side_effect=lambda key, **kwargs: key),
            patch.object(i18n, "resolve_locale", return_value="en"),
        ):
            self.assertEqual(await Ticket.close_ticket(thread, closer), "ticket.err.saved_but_thread_not_closed")
            self.assertEqual(Ticket.find_ticket(1, 99), entry)
            self.assertEqual(Ticket.count_open_tickets(guild, 2), (1, [99]))
            self.assertIsInstance(controls.edit.await_args.kwargs["view"], Ticket.TicketControlView)
            thread.send.return_value.delete.assert_awaited_once()
            log_channel.send.assert_not_awaited()
            self.assertNotIn(99, Ticket._closing_channels)
            self.assertIsNone(await Ticket.close_ticket(thread, closer))
            self.assertIsNone(Ticket.find_ticket(1, 99))
            log_channel.send.assert_awaited_once()

    async def test_channel_delete_failure_keeps_ticket_until_deleted_or_not_found(self):
        channel = MagicMock(spec=Ticket.discord.TextChannel)
        channel.id = 99
        channel.guild = self._guild()
        channel.permissions_for.return_value = SimpleNamespace(read_message_history=False)
        channel.delete.side_effect = [
            Ticket.discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "denied"),
            Ticket.discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "deleted"),
        ]
        entry = {"channel_id": 99, "owner_id": 2}
        closer = SimpleNamespace(id=3)
        with (
            patch.object(Ticket, "get_server_config", side_effect=_config_getter({Ticket.ACTIVE_TICKETS_KEY: [entry]})),
            patch.object(Ticket, "save_active_tickets") as save,
            patch.object(Ticket, "log"),
            patch.object(Ticket, "t", side_effect=lambda key, **kwargs: key),
            patch.object(i18n, "resolve_locale", return_value="en"),
        ):
            self.assertEqual(await Ticket.close_ticket(channel, closer), "ticket.err.saved_but_not_deleted")
            save.assert_not_called()
            self.assertIsNone(await Ticket.close_ticket(channel, closer))
            save.assert_called_once_with(1, [])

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


class TicketTranscriptTests(unittest.IsolatedAsyncioTestCase):
    """Once a channel is deleted, the transcript in the log channel is the only copy left."""

    # Threads are deleted too when the server turns off archiving.
    KINDS = (Ticket.discord.TextChannel, Ticket.discord.Thread)

    def setUp(self):
        self.events = []
        self.entry = {"channel_id": 99, "owner_id": 2, "number": 7, "subject": "Refund"}
        self.config = {"ticket_log_channel": 10, "ticket_thread_archive_on_close": False}
        self.closer = SimpleNamespace(id=3, mention="<@3>")
        self.guild = SimpleNamespace(
            id=1, me=object(), get_channel=lambda cid: {10: self.log_channel}.get(cid), fetch_channel=AsyncMock())
        self.log_message = SimpleNamespace(
            id=700, attachments=[], edit=AsyncMock(),
            delete=AsyncMock(side_effect=lambda: self.events.append("withdraw")))
        self.log_channel = SimpleNamespace(
            guild=self.guild, permissions_for=lambda _: Ticket.discord.Permissions.all(),
            send=AsyncMock(side_effect=self._save))
        self.files = [SimpleNamespace(filename="ticket-7.html"), SimpleNamespace(filename="ticket-7.txt")]
        self.enterContext(patch.object(Ticket, "get_server_config", side_effect=_config_getter(self.config)))
        self.enterContext(patch.object(
            Ticket, "set_server_config", side_effect=lambda guild, key, value: self.config.update({key: value})))
        self.enterContext(patch.object(Ticket, "config", return_value=""))
        self.enterContext(patch.object(Ticket, "log"))
        self.enterContext(patch.object(Ticket, "t", side_effect=lambda key, **kwargs: key))
        self.enterContext(patch.object(i18n, "resolve_locale", return_value="en"))
        self.build = self.enterContext(patch.object(
            Ticket, "build_transcript_files", AsyncMock(return_value=(self.files, 5))))

    def _save(self, *, embed, file):
        self.events.append(file.filename)
        return self.log_message

    def _error(self, status=500):
        return Ticket.discord.HTTPException(SimpleNamespace(status=status, reason="fixture"), "fixture")

    def _ticket(self, kind):
        channel = MagicMock(spec=kind)
        channel.id = 99
        channel.guild = self.guild
        channel.permissions_for.return_value = Ticket.discord.Permissions.all()
        channel.delete.side_effect = lambda **_: self.events.append("delete")
        self.config[Ticket.ACTIVE_TICKETS_KEY] = [self.entry]
        self.events.clear()
        self.log_channel.send.side_effect = self._save
        return channel

    async def test_transcript_is_saved_before_the_original_is_deleted(self):
        for kind in self.KINDS:
            with self.subTest(kind=kind.__name__):
                channel = self._ticket(kind)
                self.assertIsNone(await Ticket.close_ticket(channel, self.closer))
                self.assertEqual(self.events, ["ticket-7.html", "delete"])
                self.assertIsNone(Ticket.find_ticket(1, 99))

    async def test_rejected_html_falls_back_to_the_text_copy(self):
        for kind in self.KINDS:
            with self.subTest(kind=kind.__name__):
                channel = self._ticket(kind)
                self.log_channel.send.side_effect = [self._error(413), self.log_message]
                self.assertIsNone(await Ticket.close_ticket(channel, self.closer))
                self.assertEqual(self.log_channel.send.await_args.kwargs["file"].filename, "ticket-7.txt")
                channel.delete.assert_awaited_once()

    async def test_nothing_is_deleted_until_the_transcript_is_saved(self):
        for kind in self.KINDS:
            with self.subTest(kind=kind.__name__):
                channel = self._ticket(kind)
                for history, upload in ((self._error(), None), (OSError(), None), (None, self._error(403)), (None, OSError())):
                    self.build.side_effect = history
                    self.log_channel.send.side_effect = upload or self._save
                    self.assertEqual(await Ticket.close_ticket(channel, self.closer), "ticket.err.transcript_not_saved")
                    channel.delete.assert_not_awaited()
                    self.assertEqual(Ticket.find_ticket(1, 99), self.entry)
                self.log_channel.send.side_effect = self._save
                self.assertIsNone(await Ticket.close_ticket(channel, self.closer))
                self.assertEqual(self.events, ["ticket-7.html", "delete"])

    async def test_failed_deletion_withdraws_the_transcript_so_a_retry_logs_once(self):
        for kind in self.KINDS:
            with self.subTest(kind=kind.__name__):
                for failure in (self._error(403), OSError("connection reset")):
                    channel = self._ticket(kind)
                    channel.delete.side_effect = [failure, None]
                    self.assertIn("saved_but", await Ticket.close_ticket(channel, self.closer))
                    self.assertEqual(self.events, ["ticket-7.html", "withdraw"])
                    self.assertEqual(Ticket.find_ticket(1, 99), self.entry)
                    self.assertIsNone(await Ticket.close_ticket(channel, self.closer))
                    self.assertEqual(self.events, ["ticket-7.html", "withdraw", "ticket-7.html"])

    async def test_transcript_stays_when_a_failed_deletion_went_through_after_all(self):
        gone = Ticket.discord.NotFound(SimpleNamespace(status=404, reason="fixture"), "fixture")
        for kind in self.KINDS:
            for failure, lookup in ((self._error(503), gone), (OSError("connection reset"), OSError("still offline"))):
                with self.subTest(kind=kind.__name__, failure=failure):
                    channel = self._ticket(kind)
                    channel.delete.side_effect = failure
                    self.guild.fetch_channel.side_effect = lookup
                    await Ticket.close_ticket(channel, self.closer)
                    self.assertEqual(self.events, ["ticket-7.html"])

    async def test_closing_continues_when_the_website_button_cannot_be_added(self):
        self.log_message.attachments = [SimpleNamespace(filename="ticket-7.html")]
        self.log_message.edit.side_effect = OSError("connection reset")
        with patch.object(Ticket, "modules", ["Website"]), patch.object(Ticket, "config", return_value="https://example.org"):
            for kind in self.KINDS:
                with self.subTest(kind=kind.__name__):
                    self.assertIsNone(await Ticket.close_ticket(self._ticket(kind), self.closer))
                    self.assertEqual(self.events, ["ticket-7.html", "delete"])
        self.assertEqual(self.log_message.edit.await_count, 2)

    async def test_ticket_still_closes_without_a_usable_log_channel(self):
        no_files = Ticket.discord.Permissions(view_channel=True, send_messages=True, embed_links=True)
        for kind in self.KINDS:
            for log_channel_id, permissions in ((None, Ticket.discord.Permissions.all()), (10, no_files)):
                with self.subTest(kind=kind.__name__, log_channel=log_channel_id):
                    channel = self._ticket(kind)
                    self.config["ticket_log_channel"] = log_channel_id
                    self.log_channel.permissions_for = lambda _: permissions
                    self.build.side_effect = self._error()
                    self.assertIsNone(await Ticket.close_ticket(channel, self.closer))
                    self.assertEqual(self.events, ["delete"])

    async def test_close_confirmation_says_whether_a_transcript_will_be_kept(self):
        everything = Ticket.discord.Permissions.all()
        limited = Ticket.discord.Permissions(view_channel=True, send_messages=True, embed_links=True)
        kinds = (
            (Ticket.discord.TextChannel, False, "ticket.msg.close_confirm"),
            (Ticket.discord.Thread, False, "ticket.msg.close_confirm_thread_delete"),
            (Ticket.discord.Thread, True, "ticket.msg.close_confirm_thread_archive"),
        )
        cases = (
            ("saved", 10, everything, everything, True),
            ("not set", None, everything, everything, False),
            ("deleted", 11, everything, everything, False),
            ("cannot attach files", 10, limited, everything, False),
            ("cannot read the ticket", 10, everything, limited, False),
        )
        for kind, archive, question in kinds:
            for name, log_channel_id, log_permissions, ticket_permissions, kept in cases:
                with self.subTest(question=question, case=name):
                    channel = self._ticket(kind)
                    channel.archived = False
                    channel.permissions_for.return_value = ticket_permissions
                    self.log_channel.permissions_for = lambda _: log_permissions
                    self.config.update(ticket_log_channel=log_channel_id, ticket_thread_archive_on_close=archive)
                    note = "ticket.msg.close_transcript_saved" if kept else "ticket.msg.close_transcript_skipped"
                    self.assertEqual(Ticket.close_confirm_text(channel), f"{question}\n{note}")
                    # 說的要跟實際關閉時做的一樣
                    self.assertIsNone(await Ticket.close_ticket(channel, self.closer))
                    self.assertEqual("ticket-7.html" in self.events, kept)

    async def test_unreadable_history_does_not_block_archiving(self):
        thread = self._ticket(Ticket.discord.Thread)
        thread.archived = False
        self.config["ticket_thread_archive_on_close"] = True
        self.build.side_effect = self._error()
        self.assertIsNone(await Ticket.close_ticket(thread, self.closer))
        self.assertTrue(thread.edit.await_args.kwargs["archived"])
        self.assertEqual(self.events, [])

    async def test_setup_refuses_a_log_channel_that_would_reject_transcripts(self):
        everything = SimpleNamespace(
            id=5, name="tickets", mention="<#5>", permissions_for=lambda _: Ticket.discord.Permissions.all())
        log_channel = SimpleNamespace(id=10, mention="<#10>", permissions_for=lambda _: Ticket.discord.Permissions(
            view_channel=True, send_messages=True, attach_files=True))
        interaction = SimpleNamespace(
            guild=self.guild, response=SimpleNamespace(defer=AsyncMock()), followup=SimpleNamespace(send=AsyncMock()))
        before = dict(self.config)
        await Ticket.TicketCog.setup.callback(
            None, interaction, everything, everything, SimpleNamespace(id=6), log_channel, False)
        self.assertIn("ticket.err.setup_log_perms", interaction.followup.send.await_args.args[0])
        self.assertEqual(self.config, before)

    async def test_setup_without_a_log_channel_keeps_and_checks_the_current_one(self):
        everything = Ticket.discord.Permissions.all()
        target = SimpleNamespace(id=5, name="tickets", mention="<#5>", permissions_for=lambda _: everything)
        self.log_channel.id, self.log_channel.mention = 10, "<#10>"
        no_files = Ticket.discord.Permissions(view_channel=True, send_messages=True, embed_links=True)
        for current, permissions, expected in (
            (10, everything, "ticket.setup.log_channel"),
            (10, no_files, "- ticket.err.setup_log_perms"),
            (None, everything, "ticket.setup.log_channel_unset"),
            (11, everything, "ticket.setup.log_channel_unset"),  # 頻道已刪除
        ):
            with self.subTest(current=current, expected=expected):
                self.config["ticket_log_channel"] = current
                self.log_channel.permissions_for = lambda _: permissions
                interaction = SimpleNamespace(
                    guild=self.guild, response=SimpleNamespace(defer=AsyncMock()), followup=SimpleNamespace(send=AsyncMock()))
                await Ticket.TicketCog.setup.callback(
                    None, interaction, target, target, SimpleNamespace(id=6, mention="<@&6>"), None, False)
                self.assertIn(expected, interaction.followup.send.await_args.args[0].split("\n"))
                self.assertEqual(self.config["ticket_log_channel"], current)


class TicketTranscriptFileTests(unittest.IsolatedAsyncioTestCase):
    def _message(self, content="", **extra):
        fields = {"embeds": [], "components": [], "attachments": [], "stickers": [], "message_snapshots": [], **extra}
        return SimpleNamespace(
            content=content, author=SimpleNamespace(id=2), created_at=datetime(2026, 1, 1, tzinfo=timezone.utc), **fields)

    async def _build(self, oldest_first):
        async def history(limit):
            for message in reversed(oldest_first):
                yield message

        channel = SimpleNamespace(id=99, guild=SimpleNamespace(id=1), history=history)
        with (
            patch.object(Ticket, "log"),
            patch.object(i18n, "resolve_locale", return_value="en"),
            contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()),
        ):
            files, count = await Ticket.build_transcript_files(channel, {"number": 7})
        self.assertEqual(count, len(oldest_first))
        return [file.filename for file in files], files[-1].fp.getvalue().decode()

    async def test_failed_html_export_leaves_a_readable_text_copy(self):
        # These stand-ins make the real exporter fail; it used to hand back its own error text as the transcript.
        embed = Ticket.discord.Embed(title="Ticket #7").add_field(name="Description", value="line one\nline two")
        text_display = Ticket.discord.TextDisplay({"type": 10, "id": 1, "content": "panel text"})
        collapsible = Ticket.discord.CollapsibleComponent({"type": 24, "items": [
            {"label": "More", "components": [{"type": 10, "content": "folded text"}]},
        ]})
        forwarded = self._message("forwarded text")
        names, text = await self._build([
            self._message("welcome", embeds=[embed]),
            self._message(components=[SimpleNamespace(children=[text_display, collapsible])]),
            self._message(message_snapshots=[forwarded]),
            self._message(stickers=[SimpleNamespace(name="wave", url="https://example.org/wave.png")]),
            self._message("goodbye", attachments=[SimpleNamespace(filename="a.png", url="https://example.org/a.png")]),
        ])
        self.assertEqual(names, ["ticket-7.txt"])
        self.assertNotIn("Whoops", text)
        self.assertIn("[2026-01-01 08:00:00]", text)  # Taipei time, like the HTML version
        expected = ["welcome", "    Ticket #7", "    Description: line one", "    line two", "    panel text",
                    "    More", "    folded text", "    forwarded text", "wave: https://example.org/wave.png", "goodbye", "a.png: https://example.org/a.png"]
        positions = [text.index(part) for part in expected]
        self.assertEqual(positions, sorted(positions))

    async def test_text_copy_is_taken_before_the_exporter_rewrites_messages(self):
        async def export(channel, *, messages, **kwargs):
            messages.reverse()
            for message in messages:
                message.content = "<b>rewritten</b>"
            return "<html></html>"

        with patch.object(Ticket.chat_exporter, "raw_export", side_effect=export):
            names, text = await self._build([self._message("first"), self._message("second")])
        self.assertEqual(names, ["ticket-7.html", "ticket-7.txt"])
        self.assertLess(text.index("first"), text.index("second"))
        self.assertNotIn("rewritten", text)


class TicketTranscriptPageTests(unittest.TestCase):
    def test_page_cannot_act_as_the_signed_in_visitor(self):
        # The page holds what ticket members wrote and shares its site with the admin panel.
        Ticket._transcript_cache.pop("1:2", None)
        self.addCleanup(Ticket._transcript_cache.pop, "1:2", None)
        client = Website.app.test_client()

        def fetch(coroutine, loop):
            coroutine.close()
            return SimpleNamespace(result=lambda timeout: "<p>哈囉</p>".encode())

        with patch.object(Ticket.asyncio, "run_coroutine_threadsafe", side_effect=fetch) as fetched:
            for source in ("fetched", "cached"):
                with self.subTest(source=source):
                    response = client.get("/tickets/1/2")
                    self.assertEqual((response.status_code, response.content_type), (200, "text/html; charset=utf-8"))
                    self.assertEqual(response.get_data(as_text=True), "<p>哈囉</p>")
                    policy = response.headers["Content-Security-Policy"].split()
                    self.assertEqual(policy[0], "sandbox")
                    self.assertIn("allow-scripts", policy)
                    self.assertNotIn("allow-same-origin", policy)
            fetched.assert_called_once()


class TicketTypeStaffTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.entry = {"channel_id": 99, "owner_id": 2, "type_id": "support"}
        self.config = {
            Ticket.ACTIVE_TICKETS_KEY: [self.entry],
            Ticket.TICKET_TYPES_KEY: [
                {"id": "support", "staff_roles": ["42"]},
                {"id": "billing", "staff_roles": [43]},
            ],
            "ticket_staff_roles": [44],
        }
        self.staff = SimpleNamespace(
            id=3, mention="<@3>", roles=[SimpleNamespace(id=42)], guild_permissions=SimpleNamespace(manage_guild=False),
        )
        self.interaction = SimpleNamespace(
            guild=SimpleNamespace(id=1), user=self.staff, message=None,
            channel=SimpleNamespace(id=99, send=AsyncMock(), set_permissions=AsyncMock()),
            response=SimpleNamespace(send_message=AsyncMock(), edit_message=AsyncMock()),
        )
        self.enterContext(patch.object(Ticket, "get_server_config", side_effect=_config_getter(self.config)))
        self.enterContext(patch.object(Ticket, "save_active_tickets"))
        self.enterContext(patch.object(Ticket, "close_confirm_text", return_value="close?"))
        self.enterContext(patch.object(Ticket, "t", side_effect=lambda key, **kwargs: key))
        self.enterContext(patch.object(i18n, "resolve_locale", return_value="en"))

    async def test_type_staff_can_claim_close_and_manage_members(self):
        interaction = self.interaction
        self.assertIsNone(await Ticket.claim_ticket(interaction))
        self.assertEqual(self.entry["claimed_by"], self.staff.id)
        member = SimpleNamespace(id=4, mention="<@4>")
        await Ticket.TicketCog.add.callback(None, interaction, member)
        await Ticket.TicketCog.remove.callback(None, interaction, member)
        self.assertEqual(interaction.channel.set_permissions.await_count, 2)
        await Ticket.TicketCog.close.callback(None, interaction)
        self.assertIsInstance(interaction.response.send_message.await_args.kwargs["view"], Ticket.TicketCloseConfirmView)
        await Ticket.TicketControlView().close_button.callback(interaction)
        self.assertIsInstance(interaction.response.send_message.await_args.kwargs["view"], Ticket.TicketCloseConfirmView)

    async def test_type_staff_not_promoted_to_other_types_or_default(self):
        for type_id in ("billing", None, "removed"):
            with self.subTest(type_id=type_id):
                self.entry["type_id"] = type_id
                self.assertEqual(await Ticket.claim_ticket(self.interaction), "ticket.err.staff_only_claim")
                self.assertFalse(Ticket.can_close_ticket(self.staff, 1, self.entry))
        self.staff.roles = [SimpleNamespace(id=44)]
        self.assertTrue(Ticket.is_staff(self.staff, 1, self.entry))
        self.staff.roles = []
        self.staff.id = self.entry["owner_id"]
        self.assertTrue(Ticket.can_close_ticket(self.staff, 1, self.entry))
        self.assertFalse(Ticket.is_staff(self.staff, 1, self.entry))

    async def test_close_confirmation_rechecks_revoked_role(self):
        view = Ticket.TicketCloseConfirmView(self.staff)
        self.staff.roles = []
        with patch.object(Ticket, "close_ticket", AsyncMock()) as close:
            await view.confirm.callback(self.interaction)
            close.assert_not_awaited()
            self.interaction.response.send_message.assert_awaited_once_with("ticket.err.close_permission", ephemeral=True)

    async def test_untracked_channel_topic_is_not_proof_of_ownership(self):
        self.interaction.channel = SimpleNamespace(id=100, topic="[t:42:3]")
        await Ticket.TicketCog.close.callback(None, self.interaction)
        self.interaction.response.send_message.assert_awaited_once_with("ticket.err.close_permission", ephemeral=True)
        self.staff.guild_permissions.manage_guild = True
        await Ticket.TicketCog.close.callback(None, self.interaction)
        self.assertIsInstance(self.interaction.response.send_message.await_args.kwargs["view"], Ticket.TicketCloseConfirmView)

    async def test_close_confirmation_reports_archive_result(self):
        self.interaction.channel = _fake_thread(self.interaction.guild)
        self.interaction.edit_original_response = AsyncMock()
        for error in (None, "ticket.err.saved_but_thread_not_closed"):
            with patch.object(Ticket, "close_ticket", AsyncMock(return_value=error)):
                await Ticket.TicketCloseConfirmView(self.staff).confirm.callback(self.interaction)
            self.interaction.edit_original_response.assert_awaited_with(content=error or "ticket.embed.closed_title")

    async def test_group_allows_staff_but_setup_commands_still_require_manage_guild(self):
        group = Ticket.TicketCog(None).__cog_app_commands_group__
        self.assertIsNone(group.default_permissions)
        interaction = SimpleNamespace(permissions=Ticket.discord.Permissions.none())
        for command in ("panel", "setup", "types_add", "types_edit", "types_remove", "types_list"):
            with self.subTest(command=command), self.assertRaises(Ticket.app_commands.MissingPermissions):
                for check in getattr(Ticket.TicketCog, command).checks:
                    check(interaction)


if __name__ == "__main__":
    unittest.main()
