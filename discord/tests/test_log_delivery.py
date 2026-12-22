import logging
import sys
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import Feedback
import logger


class LogDeliveryTests(unittest.TestCase):
    def test_guild_and_global_are_independent_and_identical_channels_are_not_duplicated(self):
        guild = NS(id=3, name="test", icon=None)
        for global_id, guild_id, expected in ((None, 42, [42]), (5, 42, [5, 42]), (5, 5, [5]), (5, None, [5])):
            with (
                self.subTest(global_id=global_id, guild_id=guild_id),
                patch.object(logger, "config", side_effect=lambda key, default: global_id if key == "log_channel_id" else default),
                patch.object(logger, "get_server_config", return_value=guild_id),
                patch.object(logger.i18n, "resolve_locale", return_value="en"),
            ):
                queue = Mock()
                logger._route_log(queue, "test", logging.INFO, "Test", None, guild)
                self.assertEqual([call.args[0] for call in queue.call_args_list], expected)

    def test_rollover_closes_only_our_handler_and_reuses_one_file_across_modules(self):
        a, b = logging.Logger("a"), logging.Logger("b")
        other = logging.NullHandler()
        a.addHandler(other)
        with (
            patch.object(logger, "_daily_handler", None),
            patch.object(logger, "_daily_loggers", set()),
            patch.object(logger, "datetime") as clock,
            patch.object(logger.logging, "getLogger", side_effect={"a": a, "b": b}.get),
            patch.object(logger.Path, "mkdir"),
            patch.object(logger.logging, "FileHandler", side_effect=lambda path, **kw: Mock(baseFilename=str(path))) as create,
        ):
            clock.now.return_value = datetime(2026, 12, 31)
            logger._daily_logger("a")
            logger._daily_logger("b")
            first = logger._daily_handler
            clock.now.return_value = datetime(2027, 1, 1)
            logger._daily_logger("b")
            logger._daily_logger("a")
            self.assertEqual(create.call_count, 2)
            first.close.assert_called_once()
            self.assertIn("2027-01-01", logger._daily_handler.baseFilename)
            self.assertEqual(a.handlers, [other, logger._daily_handler])
            self.assertEqual(b.handlers, [logger._daily_handler])

    def test_batches_split_long_messages_without_losing_text(self):
        sizes = [700] * 10 + [5000] + [10] * 15
        embeds = [discord.Embed(title="demo", description="x" * n) for n in sizes]
        batches = list(logger._log_batches(embeds))
        for batch in batches:
            self.assertLessEqual(len(batch), 10)
            self.assertLessEqual(sum(map(len, batch)), 6000)
            self.assertTrue(all(len(item.description) <= 4096 for item in batch))
        self.assertEqual("".join(item.description for b in batches for item in b), "x" * sum(sizes))


class FeedbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_long_submission_and_reply_reach_the_right_user_in_full(self):
        user = NS(id=123, name="test", display_name="test", display_avatar=None, send=AsyncMock())
        channel = NS(send=AsyncMock())
        action = NS(user=user, response=AsyncMock())
        submit = NS(response=AsyncMock())
        text = "a" * 1024 + "b" * 976
        with (
            patch.object(Feedback, "config", return_value=1),
            patch.object(Feedback.bot, "get_channel", return_value=channel),
            patch.object(Feedback.bot, "fetch_user", return_value=user) as fetch,
            patch.object(Feedback.i18n, "resolve_locale", return_value="en"),
        ):
            await Feedback.FeedbackCog.feedback_command.callback(None, action)
            modal = action.response.send_modal.await_args.args[0]
            modal.feedback_input = NS(value=text)
            await modal.on_submit(submit)
            payload = channel.send.await_args.kwargs
            original = payload["embed"]
            self.assertEqual(original.fields[0].value, "123")
            action.message = NS(embeds=[original])
            await payload["view"].provide_feedback.callback(action)
            reply = action.response.send_modal.await_args.args[0]
            reply.reply_input = NS(value=text)
            await reply.on_submit(NS(response=AsyncMock()))
            fetch.assert_awaited_once_with(123)
            for fields in (original.fields[1:], user.send.await_args.kwargs["embed"].fields):
                self.assertTrue(all(len(f.value) <= 1024 for f in fields))
                self.assertEqual("".join(f.value for f in fields), text)
