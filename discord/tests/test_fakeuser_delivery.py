import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import FakeUser as fake


class FakeDeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.actor = NS(id=1, mention="<@1>")
        self.target = NS(id=2, name="test", display_name="test", mention="<@2>", display_avatar=NS(url="fixture"))
        self.audit = NS(send=AsyncMock())
        self.hook = NS(send=AsyncMock(), delete=AsyncMock())
        self.channel = NS(permissions_for=Mock(return_value=NS(manage_webhooks=True, mention_everyone=True,
                                                               send_messages=True)),
                          create_webhook=AsyncMock(return_value=self.hook))
        self.guild = NS(id=3, me=NS(id=4), get_channel=lambda _: self.audit)
        self.interaction = NS(guild=self.guild, user=self.actor, channel=self.channel, message=None,
                              response=AsyncMock(), followup=NS(send=AsyncMock()))
        self.cog = fake.FakeUser(NS(user=self.guild.me))
        self.admin = fake.FakeAdmin(self.cog.bot)
        self.settings = {"fake_user_log_channel": 4}
        self.enterContext(patch.object(fake, "get_server_config", side_effect=lambda g, k, d=None: self.settings.get(k, d)))
        self.enterContext(patch.object(fake, "get_user_data", side_effect=lambda g, u, k, d=None: d))
        self.set_user = self.enterContext(patch.object(fake, "set_user_data", return_value=True))
        self.set_server = self.enterContext(patch.object(fake, "set_server_config", return_value=True))
        self.log = self.enterContext(patch.object(fake, "log"))
        self.enterContext(patch.object(fake.i18n, "resolve_locale", return_value="en"))

    async def send(self, text):
        await self.cog.fake.callback(self.cog, self.interaction, self.target, text)

    def test_send_plan_uses_the_same_markers_for_validation_and_delivery(self):
        self.assertEqual(fake._send_plan("a{t:1.5}b{t}c"), [(0, "a"), (1.5, "b"), (0, "c")])
        self.assertEqual(fake._send_plan("a{t1}"), [(0, "a{t1}")])
        self.assertEqual(fake._send_plan("a{t:.5}b"), [(0, "a"), (0.5, "b")])
        for text in ("a{t:1}", "a{t:1}{t}b", "{t}a", "a{t}  ", "a{t:-1}b",
                     "a{t:abc}b", "a{t:2.1}b", "a{t}b{t}c{t}d", "a" * 2001, "  "):
            with self.subTest(text=text[:20]), self.assertRaises(ValueError):
                fake._send_plan(text)

    async def test_timeout_edits_actual_private_prompt_and_does_not_send(self):
        prompt = AsyncMock()
        self.interaction.followup.send.return_value = prompt
        with patch.object(fake.ConfirmMentionsView, "wait", fake.ConfirmMentionsView.on_timeout):
            await self.send("@everyone")
        prompt.edit.assert_awaited_once()
        self.assertIsNone(prompt.edit.await_args.kwargs["view"])
        self.channel.create_webhook.assert_not_awaited()

    async def test_ack_failure_or_timeout_during_confirmation_never_approves_send(self):
        view = fake.ConfirmMentionsView(self.actor)
        self.interaction.response.edit_message.side_effect = OSError("failed")
        with self.assertRaises(OSError):
            await view.confirm.callback(self.interaction)
        self.assertIsNone(view.result)
        self.assertTrue(view.is_finished())
        view = fake.ConfirmMentionsView(self.actor)
        started, finish = asyncio.Event(), asyncio.Event()

        async def delayed(**kwargs):
            started.set()
            await finish.wait()

        self.interaction.response.edit_message.side_effect = delayed
        task = asyncio.create_task(view.confirm.callback(self.interaction))
        await asyncio.wait_for(started.wait(), timeout=2)
        await view.on_timeout()
        finish.set()
        await task
        self.assertIsNone(view.result)

    async def test_cancel_is_not_send_without_mentions(self):
        async def cancel(view):
            await view.cancel.callback(self.interaction)
            return False

        with patch.object(fake.ConfirmMentionsView, "wait", cancel):
            await self.send("@here <@1>")
        self.hook.send.assert_not_awaited()

    async def test_no_mentions_turns_off_personal_notifications_too(self):
        async def choose(view):
            await view.send_without_mentions.callback(self.interaction)
            return False

        with patch.object(fake.ConfirmMentionsView, "wait", choose):
            await self.send("@here <@1>")
        mentions = self.hook.send.await_args.kwargs["allowed_mentions"]
        self.assertFalse(mentions.users or mentions.roles or mentions.everyone)

    async def test_unavailable_mass_mentions_are_silent_but_plain_mentions_work(self):
        with patch.object(fake, "can_send_mass_mentions", return_value=False):
            await self.send("@here <@1>")
        self.assertFalse(self.hook.send.await_args.kwargs["allowed_mentions"].users)
        await self.send("<@1>")
        self.assertTrue(self.hook.send.await_args.kwargs["allowed_mentions"].users)

    async def test_partial_delivery_audits_only_confirmed_messages(self):
        self.hook.send.side_effect = [object(), OSError("failed")]
        await self.send("first{t}second{t}third")
        self.assertEqual(self.hook.send.await_count, 2)
        self.assertTrue(self.hook.send.await_args.kwargs["wait"])
        self.hook.delete.assert_awaited_once()
        self.set_user.assert_called_with(3, 2, "fakeuser_history", [{"user": 1, "content": "first"}])
        description = self.audit.send.await_args.kwargs["embed"].description
        self.assertIn("first", description)
        self.assertNotIn("second", description)
        self.assertIn("3", self.interaction.followup.send.await_args.args[0])

    async def test_receipt_and_history_failure_do_not_suppress_audit(self):
        self.set_user.side_effect = [True, False]
        self.interaction.followup.send.side_effect = OSError("receipt failed")
        with self.assertRaises(OSError):
            await self.send("delivered")
        self.audit.send.assert_awaited_once()
        self.hook.send.assert_awaited_once()
        self.hook.delete.assert_awaited_once()

    async def test_cancelled_second_send_still_leaves_history(self):
        self.hook.send.side_effect = [object(), asyncio.CancelledError()]
        with self.assertRaises(asyncio.CancelledError):
            await self.send("first{t}second")
        self.hook.delete.assert_awaited_once()
        self.audit.send.assert_awaited_once()
        self.set_user.assert_called_with(3, 2, "fakeuser_history", [{"user": 1, "content": "first"}])

    async def test_admin_actions_do_not_report_failed_writes_as_successes(self):
        self.settings["fake_user_filters"] = ["old"]
        self.set_user.return_value = self.set_server.return_value = False
        for owner, command, args in (
            (self.admin, self.admin.fakeuser, (None,)),
            (self.admin, self.admin.fakeuser, (NS(id=9, permissions_for=self.channel.permissions_for),)),
            (self.admin, self.admin.filter, ("add", "new")),
            (self.admin, self.admin.filter, ("remove", "old")),
            (self.cog, self.cog.fake_blacklist, (self.target,)),
        ):
            self.interaction.response.send_message.reset_mock()
            await command.callback(owner, self.interaction, *args)
            self.interaction.response.send_message.assert_awaited_once_with(fake.t("common.err.generic"), ephemeral=True)
        self.assertEqual(self.settings["fake_user_filters"], ["old"])
        self.log.assert_not_called()

    async def test_large_filter_list_has_bounded_choices_and_pages_and_stable_removal(self):
        patterns = ["a" * 101 + str(i) for i in range(37)]
        self.settings["fake_user_filters"] = patterns
        choices = await self.admin.filter_autocomplete(self.interaction, "a")
        self.assertEqual(len(choices), 25)
        self.assertTrue(all(len(c.name) <= 100 and len(c.value) <= 100 for c in choices))
        await self.admin.filter.callback(self.admin, self.interaction, "view")
        view = self.interaction.response.send_message.await_args.kwargs["view"]
        self.assertGreater(len(view.pages), 1)
        self.assertTrue(all(len(p) <= 1800 for p in view.pages))
        self.assertTrue(view.prev.disabled)
        await view.next.callback(self.interaction)
        self.assertEqual(view.index, 1)
        self.settings["fake_user_filters"] = patterns[::-1]
        await self.admin.filter.callback(self.admin, self.interaction, "remove", choices[2].value)
        updated = self.set_server.call_args.args[-1]
        self.assertNotIn(patterns[2], updated)
        self.assertEqual(len(updated), 36)
