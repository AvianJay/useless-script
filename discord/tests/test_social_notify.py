import asyncio
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock, patch

import discord
import i18n
import SocialNotify as ui
from social_notify.models import Event, SocialError, Source, parse_source
from social_notify.providers.youtube import classify
from social_notify.render import destination, render, validate_template
from social_notify.service import Service
from social_notify.store import Store

YT = Source("youtube", "UC" + "a" * 22, "Alice", "@alice")
NOW = 1_800_000_000


def post(item, at=NOW + 1):
    return Event(str(item), "video", at, f"https://www.youtube.com/watch?v={item}",
                 "@everyone <@123456789012345678> **title** {url}")


def server(gid):
    actor = NS(id=10, guild_permissions=NS(manage_guild=True))
    role = NS(id=gid + 100, mention=f"<@&{gid+100}>", mentionable=True, is_default=lambda: False)
    permissions = NS(view_channel=True, send_messages=True, embed_links=True, mention_everyone=False)
    guild = NS(id=gid, me=NS(id=99), unavailable=False, get_role=lambda rid: role if rid == role.id else None,
               get_member=lambda uid: actor if uid == actor.id else None)
    channel = NS(id=gid * 1000, name="news", guild=guild, type=discord.ChannelType.text,
                 permissions_for=lambda _: permissions, send=AsyncMock(return_value=NS(id=gid + 50)),
                 get_partial_message=Mock(return_value=NS(edit=AsyncMock(return_value=NS(id=gid + 50)))))
    guild.get_channel = Mock(side_effect=lambda cid: channel if cid == channel.id else None)
    return guild, channel, actor, role


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name) / "test.sqlite")
        await self.store.init()
        self.now = NOW
        self.guilds = {i: server(i) for i in (1, 2, 3)}
        self.bot = NS(get_guild=lambda gid: self.guilds[gid][0], user=NS(id=99),
                      wait_until_ready=asyncio.Event().wait)
        self.service = Service(self.bot, self.store, clock=lambda: self.now)
        self.youtube = NS(feed=AsyncMock(return_value=[post("old", NOW - 10)]), kinds=("video",))
        self.service.providers["youtube"] = self.youtube
        self.locales = patch.object(i18n, "resolve_locale", side_effect=lambda guild_id, **_: {
            1: "zh-TW", 2: "en", 3: "ja"}[guild_id])
        self.locales.start()
        self.addCleanup(self.locales.stop)

    async def add(self, gid=1, source=YT, kinds=("video",), role=True, **kwargs):
        guild, channel, actor, mention = self.guilds[gid]
        return await self.store.save(source, guild.id, channel.id, actor.id, kinds,
                                     mention.id if role else None, "{title}", self.now, **kwargs)

    async def ingest(self, events, sid=1):
        await self.store.ingest(sid, events, self.now, self.now + 300)

    async def test_shared_poll_baseline_order_locales_and_late_join(self):
        await self.add()
        await self.add(2)
        await self.service.poll()
        self.youtube.feed.assert_awaited_once()
        self.assertEqual(await self.store.queue(self.now), [])
        self.now += 200
        await self.add(3, role=False)
        self.youtube.feed.return_value = [post("b", NOW + 210), post("a"), post("old", NOW - 10)]
        self.now += 200
        await self.service.poll()
        self.assertEqual(self.youtube.feed.await_count, 2)
        await self.service.deliver()
        for gid, word in enumerate(("新發布", "released", "公開"), 1):
            calls = self.guilds[gid][1].send.await_args_list
            self.assertEqual([c.kwargs["embed"].url[-1] for c in calls], ["b"] if gid == 3 else ["a", "b"])
            payload = calls[0].kwargs
            self.assertIn(word, payload["embed"].title)
            self.assertNotIn("@everyone", payload["embed"].description)
            self.assertNotIn("<@123", payload["embed"].description)
            self.assertIn("{url}", payload["embed"].description)
            self.assertFalse(payload["allowed_mentions"].everyone)
            self.assertFalse(payload["allowed_mentions"].users)
            self.assertEqual(payload["allowed_mentions"].roles, False if gid == 3 else [self.guilds[gid][3]])
            self.assertEqual(payload["content"], None if gid == 3 else f"<@&{gid+100}>")
            self.assertEqual(payload["view"].children[0].url, payload["embed"].url)
        self.now += 400
        self.youtube.feed.return_value = [replace(post("a"), title="renamed"), post("b")]
        await self.service.poll()
        self.assertEqual(await self.store.queue(self.now), [])
        self.assertEqual((await self.store.metrics())["sent"], 5)

    async def test_pause_resume_remove_and_stale_edit(self):
        sub = await self.add()
        await self.ingest([])
        self.now += 5
        await self.ingest([post(1)])
        await self.store.disable(1, sub, 1)
        self.assertFalse(await self.store.queue(self.now))
        self.assertFalse(await self.store.due(self.now + 600))
        with self.assertRaisesRegex(SocialError, "stale"):
            await self.add(sub_id=sub, revision=1)
        self.now += 50
        await self.add(sub_id=sub, revision=2)
        await self.ingest([post(2, NOW + 10), post(3, self.now + 1)])
        self.assertEqual(len(await self.store.queue(self.now)), 1)
        await self.store.disable(1, sub, 3, None)
        self.assertFalse(await self.store.queue(self.now))
        self.assertFalse(await self.store.subscriptions(1))

    async def test_restart_reconciles_sent_and_pending_without_duplicate_mentions(self):
        await self.add()
        await self.ingest([])
        await self.ingest([post(1), post(2), post(3)])
        channel = self.guilds[1][1]
        jobs = await self.store.queue(self.now)
        sent = await self.store.claim(*jobs[0])
        await self.store.claim(*jobs[1])
        async def history(limit):
            yield NS(id=123, author=self.bot.user, embeds=[render(sent)["embed"]])
        channel.history = history
        self.service.store = Store(self.store.path)
        await self.service.store.init()
        await self.service.deliver()
        await self.service.deliver()
        channel.send.assert_awaited_once()
        self.assertEqual(await self.store.metrics(), {"sent": 2, "review": 1})
        self.assertTrue((await self.store.subscriptions(1))[0]["review"])

    async def test_delivery_retry_and_permission_isolation(self):
        for gid in self.guilds:
            await self.add(gid)
        await self.ingest([])
        await self.ingest([post(1)])
        self.guilds[1][0].get_channel.side_effect = lambda _: None
        self.guilds[2][3].mentionable = False
        send = self.guilds[3][1].send
        send.side_effect = [discord.RateLimited(35), NS(id=100)]
        await self.service.deliver()
        self.assertEqual((await self.store.subscriptions(1))[0]["reason"], "channel")
        self.assertEqual((await self.store.subscriptions(2))[0]["reason"], "role")
        self.assertFalse(await self.store.queue(self.now + 34))
        self.now += 35
        await self.service.deliver()
        self.assertEqual(send.await_count, 2)
        self.assertEqual((await self.store.subscriptions(3))[0]["last_sent"], self.now)

    async def test_recovery_window_gap_and_summary(self):
        await self.add()
        await self.store.ingest(1, [], NOW, NOW + 300, ["a"])
        self.now += 30000
        items = [post(0)] + [post(i, self.now - 10 + i) for i in range(1, 7)]
        await self.store.ingest(1, items, self.now, self.now + 300, ["b"])
        await self.service.deliver()
        calls = self.guilds[1][1].send.await_args_list
        self.assertEqual(len(calls), 4)
        self.assertFalse(calls[0].kwargs["allowed_mentions"].roles)
        self.assertIn("3", calls[0].kwargs["embed"].title)
        self.assertEqual([c.kwargs["embed"].url[-1] for c in calls[1:]], ["4", "5", "6"])
        self.assertEqual((await self.store.subscriptions(1))[0]["gap_at"], self.now)

    async def test_scheduled_postponed_live_end_and_already_ended(self):
        await self.add(kinds=("video", "live"))
        await self.add(2, kinds=("video",))
        await self.ingest([])
        self.now += 100
        video = post(1)
        for when in ("2027-01-15T09:00:00Z", "2027-01-16T09:00:00Z"):
            await self.ingest(classify(video, {"scheduledStartTime": when}, self.now))
            await self.service.deliver()
        channel = self.guilds[1][1]
        channel.send.assert_not_awaited()
        self.guilds[2][1].send.assert_awaited_once()
        self.assertEqual(await self.store.candidates(1, [video], self.now), [])
        self.assertEqual(len(await self.store.candidates(1, [], self.now + 21600)), 1)
        info = {"actualStartTime": "2027-01-15T08:01:00Z"}
        await self.ingest(classify(video, info, self.now))
        await self.service.deliver()
        channel.send.assert_awaited_once()
        self.assertTrue(channel.send.await_args.kwargs["allowed_mentions"].roles)
        info["actualEndTime"] = "2027-01-15T08:02:00Z"
        await self.ingest(classify(video, info, self.now) + classify(post(2), info, self.now))
        await self.service.deliver()
        channel.get_partial_message.assert_called_once_with(51)
        payload = channel.get_partial_message.return_value.edit.await_args.kwargs
        self.assertIsNone(payload["content"])
        self.assertFalse(payload["allowed_mentions"].roles)
        channel.send.assert_awaited_once()

    async def test_twitch_reopen_and_delayed_offline_recheck(self):
        await self.add(source=Source("twitch", "30", "Bob", "bob"), kinds=("live",))
        await self.ingest([])
        for session in ("one", "two", "two"):
            self.now += 60
            await self.ingest([Event(session, "live", self.now, "https://www.twitch.tv/bob", "Live", state="live")])
            await self.service.deliver()
        channel = self.guilds[1][1]
        self.assertEqual(channel.send.await_count, 2)
        channel.get_partial_message.assert_called_once()
        await self.ingest([])
        await self.service.deliver()
        self.assertEqual(channel.get_partial_message.call_count, 2)

    async def test_instagram_failure_does_not_block_youtube(self):
        await self.add()
        await self.add(2, Source("instagram", "90", "Amy", "amy"), ("post",))
        self.service.providers["instagram"] = NS(feed=AsyncMock(side_effect=SocialError("changed")))
        await self.service.poll()
        self.assertEqual((await self.store.subscriptions(1))[0]["last_ok"], NOW)
        self.assertEqual((await self.store.subscriptions(2))[0]["reason"], "changed")

    async def test_reconnect_and_shutdown(self):
        await asyncio.gather(self.service.start(), self.service.start())
        tasks = list(self.service.tasks)
        self.assertEqual(len(tasks), 3)
        await self.service.close()
        self.assertTrue(self.service.session.closed)
        self.assertTrue(all(t.done() for t in tasks))

    async def test_private_editor_rechecks_identity_and_announcement_warning(self):
        guild, channel, actor, role = self.guilds[1]
        channel.type = discord.ChannelType.news
        interaction = NS(guild=guild, guild_id=1, user=actor, is_guild_integration=lambda: True,
                         response=NS(is_done=lambda: True, defer=AsyncMock()), followup=NS(send=AsyncMock()),
                         edit_original_response=AsyncMock())
        editor = ui.Editor(self.service, interaction, YT, channel.id)
        with patch.object(ui, "modules", ["AutoPublish"]), patch.object(ui, "get_server_config", return_value={"enabled": True}):
            await editor.preview(interaction)
            self.assertIn("⚠", interaction.edit_original_response.await_args.kwargs["content"])
        channel.send.assert_not_awaited()
        self.assertTrue(await editor.interaction_check(interaction))
        interaction.guild = self.guilds[2][0]
        self.assertFalse(await editor.interaction_check(interaction))
        interaction.guild = guild
        actor.id += 1
        self.assertFalse(await editor.interaction_check(interaction))
        actor.id -= 1
        actor.guild_permissions.manage_guild = False
        self.assertFalse(await editor.interaction_check(interaction))
        actor.guild_permissions.manage_guild = True
        interaction.is_guild_integration = lambda: False
        self.assertFalse(await editor.interaction_check(interaction))
        self.assertTrue(interaction.followup.send.await_args.kwargs["ephemeral"])

    def test_reject_unsupported_destinations_templates_and_urls(self):
        guild, channel, actor, role = self.guilds[1]
        role.is_default = lambda: True
        with self.assertRaises(SocialError):
            destination(guild, channel.id, role.id, actor)
        channel.guild = self.guilds[2][0]
        with self.assertRaises(SocialError):
            destination(guild, channel.id, actor=actor)
        for template in ("{author.__class__}", "{title!r}", "{0}", "@here", "<@&12>", "{", "a"*501):
            with self.assertRaises(SocialError):
                validate_template(template)
        for url in ("http://localhost/", "https://youtube.com.evil/@test", "https://youtube.com@evil/@user",
                    "https://instagram.com/a/b/", "@ambiguous"):
            with self.assertRaises(SocialError):
                parse_source(url)
        self.assertEqual(parse_source("@example", "youtube"), ("youtube", "@example"))
        self.assertEqual(parse_source(YT.external_id), ("youtube", YT.external_id))

    async def test_concurrent_push_and_poll_do_not_collapse_normal_batch(self):
        await self.add()
        await self.ingest([])
        self.now += 300
        events = [post(i, NOW + i) for i in range(1, 6)]
        await asyncio.gather(self.ingest(events), self.ingest(list(reversed(events))))
        await self.service.deliver()
        calls = self.guilds[1][1].send.await_args_list
        self.assertEqual([c.kwargs["embed"].url[-1] for c in calls], list("12345"))
        self.assertEqual(len({c.kwargs["nonce"] for c in calls}), 5)

    async def test_move_discards_backlog_and_does_not_edit_previous_channel(self):
        sub = await self.add(kinds=("video", "live"))
        await self.ingest([])
        self.now += 10
        await self.ingest([replace(post(1), kind="live", state="live")])
        await self.service.deliver()
        await self.ingest([post(2)])
        guild, old, actor, _ = self.guilds[1]
        new = NS(**{**vars(old), "id": 888, "send": AsyncMock(return_value=NS(id=111))})
        guild.get_channel.side_effect = lambda cid: new if cid == 888 else old
        await self.store.save(YT, 1, 888, actor.id, ["video", "live"], None, "", self.now,
                              sub_id=sub, revision=1)
        await self.ingest([replace(post(1), kind="end", state="ended"), post(3, self.now + 5)])
        await self.service.deliver()
        new.send.assert_awaited_once()
        self.assertTrue(new.send.await_args.kwargs["embed"].url.endswith("3"))
        new.get_partial_message.assert_not_called()

    async def test_response_lost_and_unreadable_history_is_not_retried(self):
        await self.add()
        await self.ingest([])
        await self.ingest([post(1)])
        channel = self.guilds[1][1]
        channel.send.side_effect = TimeoutError
        channel.history = Mock(side_effect=discord.Forbidden(NS(status=403, reason="denied"), "denied"))
        await self.service.deliver()
        self.now += 500
        await self.service.deliver()
        channel.send.assert_awaited_once()
        self.assertEqual(await self.store.metrics(), {"review": 1})

    async def test_duplicate_add_opens_existing_editor_and_modal_saves_privately(self):
        guild, channel, actor, role = self.guilds[1]
        self.youtube.resolve = AsyncMock(return_value=YT)
        await self.add()
        interaction = NS(guild=guild, guild_id=1, user=actor, is_guild_integration=lambda: True,
                         response=NS(is_done=lambda: True, defer=AsyncMock(), send_modal=AsyncMock()),
                         edit_original_response=AsyncMock())
        cog = NS(service=self.service)
        await ui.SocialNotify.add.callback(cog, interaction, "@alice", channel, "youtube")
        interaction.response.defer.assert_awaited_once_with(ephemeral=True)
        editor = interaction.edit_original_response.await_args.kwargs["view"]
        self.assertEqual(editor.role, role.id)
        self.assertEqual(editor.template, "{title}")
        await editor.customize(interaction)
        modal = interaction.response.send_modal.await_args.args[0]
        self.assertLessEqual(len(modal.children[0].text), 45)
        await editor.clear_role(interaction)
        await editor.save(interaction)
        row, = await self.store.subscriptions(1)
        self.assertIsNone(row["role_id"])
        self.assertEqual(row["revision"], 2)
        channel.send.assert_not_awaited()
        await ui.SocialNotify.list_subscriptions.callback(cog, interaction)
        view = interaction.edit_original_response.await_args.kwargs["view"]
        self.assertEqual(len(view.select.options), 1)
        self.assertTrue(all(len(row["components"]) <= 5 for row in editor.to_components()))

    async def test_youtube_video_then_live_reuses_message_and_clears_mention(self):
        await self.add(kinds=("video", "live"))
        await self.ingest([])
        await self.ingest([post(1)])
        await self.service.deliver()
        await self.ingest([replace(post(1, NOW + 50), kind="live", state="live")])
        await self.service.deliver()
        channel = self.guilds[1][1]
        channel.send.assert_awaited_once()
        channel.get_partial_message.assert_called_once_with(51)
        self.assertIsNone(channel.get_partial_message.return_value.edit.await_args.kwargs["content"])
