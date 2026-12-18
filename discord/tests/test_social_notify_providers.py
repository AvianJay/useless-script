import hmac
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from flask import Flask

from social_notify.models import Event, SocialError, Source, TemporaryError
from social_notify.providers.instagram import Instagram
from social_notify.providers.twitch import Twitch
from social_notify.providers.youtube import YouTube, parse_feed, topic
from social_notify.service import Service, providers
from social_notify.store import Store
from social_notify.webhooks import register

CHANNEL = "UC" + "x" * 22
NOW = 1_800_000_000
STAMP = "2027-01-15T08:00:00Z"
FEED = f"""<feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="http://www.youtube.com/xml/schemas/2015">
 <yt:channelId>{CHANNEL}</yt:channelId>
 <entry><yt:videoId>abcDE_123-4</yt:videoId><title>A &amp; B</title>
 <published>{STAMP}</published><updated>2027-01-15T10:30:00Z</updated></entry></feed>"""


class ProviderTests(IsolatedAsyncioTestCase):
    async def test_youtube_id_handle_feed_and_batch_limits(self):
        client = NS(request=AsyncMock(return_value={"items": [{"id": CHANNEL, "snippet": {"title": "Alice"}}]}))
        yt = YouTube(client, "test", True)
        self.assertEqual((await yt.resolve("@alice")).external_id, CHANNEL)
        self.assertEqual(client.request.await_args.kwargs["params"]["forHandle"], "@alice")
        await yt.resolve(CHANNEL)
        self.assertEqual(client.request.await_args.kwargs["params"]["id"], CHANNEL)
        client.request.return_value = FEED
        event, = await yt.feed({"external_id": CHANNEL})
        self.assertEqual(event.title, "A & B")
        self.assertEqual(event.published, NOW)
        with self.assertRaises(SocialError):
            parse_feed(FEED, "different")
        items = [{"id": str(i), "snippet": {"title": str(i)}} for i in range(51)]
        client.request.reset_mock()
        client.request.side_effect = [{"items": items[:50]}, {"items": items[50:]}]
        result = await yt.videos([Event(str(i), "video", NOW, "url", "") for i in range(51)], NOW)
        self.assertEqual(len(result), 51)
        self.assertEqual(client.request.await_count, 2)

    async def test_instagram_business_discovery_empty_carousel_reels_and_auth(self):
        client = NS(request=AsyncMock(return_value={}))
        ig = Instagram(client, "11", "test", "v24.0")
        with self.assertRaisesRegex(TemporaryError, "unreadable"):
            await ig.resolve("private")
        profile = {"id": "15", "username": "alice", "media": {"data": []}}
        client.request.return_value = {"business_discovery": profile}
        source = vars(await ig.resolve("alice"))
        self.assertEqual(await ig.feed(source), [])
        self.assertNotIn("media_product_type", client.request.await_args.kwargs["params"]["fields"])
        base = dict(id="20", timestamp=STAMP, permalink="https://www.instagram.com/p/abc/",
                    media_type="CAROUSEL_ALBUM", children={"data": [{"id": "1"}, {"id": "2"}]})
        profile["media"]["data"] = [base]
        event, = await ig.feed(source)
        self.assertEqual((event.item_id, event.kind, event.thumbnail), ("20", "post", ""))
        profile["media"]["data"] = [dict(base, media_type="VIDEO", media_product_type="REELS")]
        self.assertEqual((await ig.feed(source))[0].kind, "post")
        reels = Instagram(client, "11", "test", "v24.0", reels=True)
        self.assertEqual((await reels.feed(source))[0].kind, "reel")
        profile["id"] = "16"
        with self.assertRaisesRegex(SocialError, "changed"):
            await ig.feed(source)
        client.request.side_effect = TemporaryError("auth")
        with self.assertRaisesRegex(TemporaryError, "auth"):
            await ig.feed(source)

    def test_deployment_gates(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(providers(None, ""), {})
        with patch.dict("os.environ", {"SOCIAL_YOUTUBE_KEY": "test", "SOCIAL_TWITCH_ID": "id",
                                        "SOCIAL_TWITCH_SECRET": "secret", "SOCIAL_EVENTSUB_SECRET": "testsecret"}, clear=True):
            self.assertEqual(providers(None, "")["youtube"].kinds, ("video",))
            self.assertNotIn("twitch", providers(None, ""))
            self.assertIn("twitch", providers(None, "https://example.org"))


class CallbackTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name) / "test.sqlite")
        await self.store.init()
        self.now = NOW
        self.service = Service(None, self.store, "https://example.org", lambda: self.now)
        self.yt = YouTube(NS(request=AsyncMock()), "test")
        self.tw = Twitch(NS(request=AsyncMock()), "client", "secret", "testsecret")
        self.service.providers = {"youtube": self.yt, "twitch": self.tw}
        app = Flask(__name__)
        app.testing = True
        register(app, lambda: self.service, lambda: self.now)
        self.web = app.test_client()

    async def subscribe(self, platform):
        source = Source(platform, CHANNEL if platform == "youtube" else "42", "Alice", "alice")
        await self.store.save(source, 1, 10, 100, ["video" if platform == "youtube" else "live"], None, "", NOW)
        row, = await self.store.hooks_due(NOW)
        self.path = f"/api/social/{platform}/1/{row['token']}"
        await self.store.ingest(1, [], NOW, NOW + 300)

    async def test_websub_topic_challenge_expiry_throttle_and_unsubscribe(self):
        await self.subscribe("youtube")
        await self.service.hooks()
        self.assertEqual(self.yt.client.request.await_args.kwargs["data"]["hub.mode"], "subscribe")
        args = {"hub.mode": "subscribe", "hub.topic": topic(CHANNEL), "hub.challenge": "ok", "hub.lease_seconds": "1000"}
        self.assertEqual(self.web.get(self.path, query_string={**args, "hub.topic": "wrong"}).status_code, 404)
        self.assertEqual(self.web.get(self.path, query_string=args).data, b"ok")
        self.assertFalse(await self.store.hooks_due(NOW + 799))
        self.assertTrue(await self.store.hooks_due(NOW + 800))
        self.assertEqual(self.web.post(self.path, data=b"x"*300000).status_code, 413)
        self.assertEqual(self.web.post(self.path + "x", data=b"x").status_code, 404)
        self.assertEqual(self.web.post(self.path, data=b"untrusted").status_code, 204)
        self.assertTrue(await self.store.due(NOW))
        self.assertFalse(await self.store.queue(NOW))
        self.yt.client.request.return_value = FEED
        await self.service.poll()
        self.now += 10
        self.web.post(self.path, data=b"duplicate")
        self.assertFalse(await self.store.due(self.now))
        self.assertTrue(await self.store.due(NOW + 1000))
        await self.store.disable(1, 1, 1, None)
        await self.service.hooks()
        self.assertEqual(self.yt.client.request.await_args.kwargs["data"]["hub.mode"], "unsubscribe")
        self.assertEqual(self.web.get(self.path, query_string={**args, "hub.mode": "unsubscribe"}).data, b"ok")
        self.assertFalse(await self.store.hooks_due(NOW + 10000))

    def send_twitch(self, mid, kind="notification", stamp=STAMP, bad=False, user="42"):
        body = json.dumps({"subscription": {"id": "sub", "type": "stream.online",
                                           "condition": {"broadcaster_user_id": user}},
                           "challenge": "test", "event": {"id": "stream"}}).encode()
        digest = hmac.digest(b"testsecret", (mid + stamp).encode() + body, "sha256")
        headers = {"Twitch-Eventsub-Message-Id": mid, "Twitch-Eventsub-Message-Timestamp": stamp,
                   "Twitch-Eventsub-Message-Type": kind,
                   "Twitch-Eventsub-Message-Signature": "sha256=" + digest.hex()}
        return self.web.post(self.path, data=body + b" " if bad else body,
                             content_type="application/json", headers=headers)

    async def test_eventsub_challenge_hmac_replay_and_authoritative_recheck(self):
        await self.subscribe("twitch")
        self.assertEqual(self.send_twitch("1", "webhook_callback_verification").data, b"test")
        await self.store.hook(1, "stream.online", "sub")
        self.assertEqual(self.send_twitch("2", bad=True).status_code, 403)
        self.assertEqual(self.send_twitch("2", user="43").status_code, 403)
        self.assertEqual(self.send_twitch("2", stamp="2027-01-15T07:40:00Z").status_code, 403)
        self.assertEqual(self.send_twitch("2").status_code, 204)
        self.assertTrue(await self.store.due(NOW))
        self.assertEqual(await self.store.queue(NOW), [])
        self.tw.request = AsyncMock(return_value={"data": [{"id": "stream", "user_id": "42",
                                    "user_login": "alice", "started_at": "2027-01-15T08:00:01Z", "title": "Live"}]})
        await self.service.poll()
        self.assertEqual(self.send_twitch("2").status_code, 204)
        await self.service.poll()
        self.tw.request.assert_awaited_once()
        self.assertEqual(len(await self.store.queue(NOW)), 1)

    async def test_twitch_eventsub_create_and_remove(self):
        await self.subscribe("twitch")
        self.tw.request = AsyncMock(side_effect=[{"data": []}, {"data": [{"id": "a"}]}, {"data": [{"id": "b"}]}])
        await self.service.hooks()
        hooks = await self.store.hooks(1)
        self.assertEqual(hooks, {"stream.online": "a", "stream.offline": "b"})
        await self.store.disable(1, 1, 1, None)
        remote = [{"id": rid, "type": kind, "transport": {"callback": self.service.callback + self.path}}
                  for kind, rid in hooks.items()]
        self.tw.request.side_effect = [{"data": remote}, None, None]
        await self.service.hooks()
        self.assertEqual(await self.store.hooks(1), {})
        self.assertEqual(self.tw.request.await_args.args[0], "DELETE")
