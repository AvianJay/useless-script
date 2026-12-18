import asyncio
import logging
import os
import random
import time
from urllib.parse import urlsplit

import aiohttp
import discord

import i18n
from .models import SocialError, parse_source
from .providers import Client
from .providers.instagram import Instagram
from .providers.twitch import Twitch
from .providers.youtube import YouTube
from .render import destination, marker, render

log = logging.getLogger("SocialNotify")


def providers(client, callback):
    enabled = {}
    env = os.environ
    if key := env.get("SOCIAL_YOUTUBE_KEY"):
        enabled["youtube"] = YouTube(client, key, env.get("SOCIAL_YOUTUBE_LIVE") == "1")
    if env.get("SOCIAL_IG_ACCOUNT") and env.get("SOCIAL_IG_TOKEN") and env.get("SOCIAL_IG_VERSION"):
        enabled["instagram"] = Instagram(client, env["SOCIAL_IG_ACCOUNT"], env["SOCIAL_IG_TOKEN"],
                                         env["SOCIAL_IG_VERSION"], env.get("SOCIAL_IG_REELS") == "1")
    if (callback and env.get("SOCIAL_TWITCH_ID") and env.get("SOCIAL_TWITCH_SECRET")
            and 10 <= len(env.get("SOCIAL_EVENTSUB_SECRET", "")) <= 100):
        enabled["twitch"] = Twitch(client, env["SOCIAL_TWITCH_ID"], env["SOCIAL_TWITCH_SECRET"],
                                   env["SOCIAL_EVENTSUB_SECRET"])
    return enabled


class Service:
    def __init__(self, bot, store, callback="", clock=time.time):
        self.bot = bot
        self.store = store
        self.clock = clock
        self.callback = callback.rstrip("/") if callback.startswith("https://") and urlsplit(callback).hostname else ""
        self.tasks = []
        self.providers = {}
        self.lifecycle = asyncio.Lock()
        self.poll_limit = asyncio.Semaphore(5)
        self.locks = [asyncio.Lock() for _ in range(64)]

    def lock(self, sub_id):
        return self.locks[sub_id % len(self.locks)]

    async def start(self):
        async with self.lifecycle:
            if self.tasks:
                return
            await self.store.init()
            self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15))
            self.client = Client(self.session)
            self.providers = providers(self.client, self.callback)
            workers = [(self.poll, 10), (self.deliver, 3), (self.report, 300)]
            if self.callback:
                workers.append((self.hooks, 30))
            self.tasks = [asyncio.create_task(self.loop(fn, delay), name=f"social.{fn.__name__}")
                          for fn, delay in workers]

    async def close(self):
        async with self.lifecycle:
            if not self.tasks:
                return
            for task in self.tasks:
                task.cancel()
            await asyncio.gather(*self.tasks, return_exceptions=True)
            self.tasks.clear()
            self.providers.clear()
            await self.session.close()

    async def loop(self, fn, delay):
        while True:
            await self.bot.wait_until_ready()
            try:
                await fn()
            except Exception as exc:
                log.error("Social %s failed (%s)", fn.__name__, type(exc).__name__)
            await asyncio.sleep(delay)

    async def report(self):
        log.info("Deliveries %s API requests %s", await self.store.metrics(), dict(self.client.usage))

    async def resolve(self, value, platform):
        platform, handle = parse_source(value, platform)
        if platform not in self.providers:
            raise SocialError("disabled")
        try:
            return await self.providers[platform].resolve(handle)
        except SocialError:
            raise
        except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError):
            raise SocialError("upstream") from None

    async def hooks(self):
        for source in await self.store.hooks_due(self.clock()):
            provider = self.providers.get(source["platform"])
            if not provider:
                continue
            sid = source["id"]
            callback = f"{self.callback}/api/social/{source['platform']}/{sid}/{source['token']}"
            await self.store.hook_retry(sid, self.clock() + 300)
            try:
                if source["platform"] == "youtube":
                    await provider.subscribe(source, callback, "subscribe" if source["active"] else "unsubscribe")
                else:
                    await provider.reconcile(self.store, source, callback)
                    await self.store.hook_retry(sid, self.clock() + 3600)
            except Exception as exc:
                log.warning("Subscription %s failed (%s)", sid, type(exc).__name__)

    async def poll(self):
        now = self.clock()
        sources = await self.store.due(now)
        async with asyncio.TaskGroup() as group:
            for source in sources:
                provider = self.providers.get(source["platform"])
                if provider and (source["next_poll"] <= now or "live" in provider.kinds):
                    group.create_task(self.check(source))

    async def check(self, source):
        async with self.poll_limit:
            now = self.clock()
            sid = source["id"]
            provider = self.providers[source["platform"]]
            feed_ids = None
            next_poll = source["next_poll"]
            events = []
            try:
                if next_poll <= now:
                    events = await provider.feed(source)
                    if source["platform"] != "twitch":
                        feed_ids = [e.item_id for e in events]
                    interval = {"instagram": 720, "twitch": 600,
                                "youtube": 3600 if source["lease"] > now else 300}[source["platform"]]
                    next_poll = now + interval * random.uniform(0.9, 1.1)
                    if source["platform"] == "youtube" and source["lease"] > now:
                        next_poll = min(next_poll, source["lease"])
                if source["platform"] == "youtube" and "live" in provider.kinds and "live" in source["interests"]:
                    batch = await self.store.candidates(sid, events, now)
                    events = await provider.videos(batch, now)
                await self.store.ingest(sid, events, now, next_poll, feed_ids)
                log.info("Checked source %s, lag %.1fs", sid, max(0, now - source["next_poll"]) if source["next_poll"] else 0)
            except Exception as exc:
                key = str(exc) if isinstance(exc, SocialError) else "upstream"
                delay = getattr(exc, "retry_after", 0) or min(3600, 30 * 2 ** min(source["failures"], 7))
                await self.store.failed(sid, key, now + delay)
                log.warning("Source %s failed (%s) retry in %ss", sid, type(exc).__name__, delay)

    async def deliver(self):
        for sub, event in await self.store.queue(self.clock()):
            async with self.lock(sub):
                job = await self.store.claim(sub, event)
                if job:
                    await self.send(job)

    async def recover(self, job, channel):
        try:
            async for message in channel.history(limit=50):
                if message.author.id != self.bot.user.id:
                    continue
                if any(e.url == job["url"] and e.footer.text == marker(job) for e in message.embeds):
                    await self.store.finish(job, "sent", message=message.id, now=self.clock())
                    return
        except (discord.HTTPException, aiohttp.ClientError, OSError):
            pass
        await self.store.finish(job, "review", error="uncertain")

    async def send(self, job):
        guild = self.bot.get_guild(job["guild_id"])
        edit = job.get("edit")
        if job["kind"] == "end" and not edit:
            await self.store.finish(job, "skipped")
            return
        if guild and guild.unavailable:
            await self.store.finish(job, job["status"], retry=self.clock() + 60)
            return
        retry = min(3600, 10 * 2 ** min(job["attempts"], 9))
        sending = False
        try:
            if not guild:
                raise SocialError("channel")
            if job["status"] == "sending" and not edit:
                channel, _ = destination(guild, job["channel_id"])
                await self.recover(job, channel)
                return
            role_id = None if edit or job["summary"] else job["role_id"]
            actor = None
            if role_id:
                actor = guild.get_member(job["editor"]) or await guild.fetch_member(job["editor"])
            channel, role = destination(guild, job["channel_id"], role_id, actor)
            async with i18n.guild_scope(guild.id):
                payload = render(job, role)
                if edit:
                    sent = await channel.get_partial_message(edit).edit(**payload)
                else:
                    sending = True
                    # discord.py enables nonce enforcement, including on its internal HTTP retries.
                    sent = await channel.send(nonce=f"yee-{job['id']}-{job['event_id']}", **payload)
            await self.store.finish(job, "sent", message=sent.id, now=self.clock())
            return
        except (SocialError, discord.Forbidden, discord.NotFound) as exc:
            if edit and isinstance(exc, discord.NotFound) and exc.code == 10008:
                await self.store.finish(job, "failed", error="deleted")
                return
            reason = str(exc) if isinstance(exc, SocialError) else "channel"
            await self.store.disable(guild=job["guild_id"], sub_id=job["id"],
                                     revision=job["revision"], reason=reason)
            return
        except discord.RateLimited as exc:
            retry = exc.retry_after
        except discord.HTTPException as exc:
            if exc.status == 429:
                retry = float(exc.response.headers.get("Retry-After", retry))
            elif exc.status < 500:
                await self.store.finish(job, "failed", error=str(exc.status))
                return
        except (TimeoutError, OSError, aiohttp.ClientError):
            if sending:
                await self.recover(job, channel)
                return
        await self.store.finish(job, "pending", retry=self.clock() + retry, error="transient")
