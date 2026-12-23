import asyncio
import time

from ..models import Event, Source, SocialError, TemporaryError, timestamp

HELIX = "https://api.twitch.tv/helix/"


class Twitch:
    kinds = ("live",)

    def __init__(self, client, client_id, client_secret, secret):
        self.client = client
        self.client_id = client_id
        self.client_secret = client_secret
        self.secret = secret
        self.expires = 0
        self.lock = asyncio.Lock()

    async def request(self, method, resource, **kwargs):
        async with self.lock:
            if time.monotonic() >= self.expires:
                data = await self.client.request("POST", "https://id.twitch.tv/oauth2/token", data={
                    "client_id": self.client_id, "client_secret": self.client_secret,
                    "grant_type": "client_credentials"})
                self.token = data["access_token"]
                self.expires = time.monotonic() + data["expires_in"] - 60
        try:
            return await self.client.request(method, HELIX + resource, headers={
                "Client-Id": self.client_id, "Authorization": f"Bearer {self.token}"}, **kwargs)
        except TemporaryError as exc:
            if str(exc) == "auth":
                self.expires = 0
            raise

    async def resolve(self, value):
        result = await self.request("GET", "users", params={"login": value})
        if not result["data"]:
            raise SocialError("invalid")
        user = result["data"][0]
        return Source("twitch", user["id"], user["display_name"], user["login"])

    async def feed(self, source):
        data = await self.request("GET", "streams", params={"user_id": source["external_id"]})
        return [Event(item["id"], "live", timestamp(item["started_at"]),
                      f"https://www.twitch.tv/{item['user_login']}", item["title"],
                      item.get("thumbnail_url", "").replace("{width}", "320").replace("{height}", "180"),
                      "live") for item in data["data"] if item["user_id"] == source["external_id"]]

    async def reconcile(self, store, source, callback):
        path = "eventsub/subscriptions"
        sid = source["id"]
        params = {"user_id": source["external_id"]}
        remote = {}
        while True:
            page = await self.request("GET", path, params=params)
            for sub in page["data"]:
                if sub["transport"].get("callback") == callback and sub["type"] in ("stream.online", "stream.offline"):
                    remote[sub["type"]] = sub
            cursor = page.get("pagination", {}).get("cursor")
            if not cursor:
                break
            params["after"] = cursor
        for kind in ("stream.online", "stream.offline"):
            sub = remote.get(kind)
            if sub and (not source["active"] or sub["status"] not in
                        ("enabled", "webhook_callback_verification_pending")):
                await self.request("DELETE", path, params={"id": sub["id"]})
                sub = None
            if source["active"] and not sub:
                result = await self.request("POST", path, json={
                    "type": kind, "version": "1", "condition": {"broadcaster_user_id": source["external_id"]},
                    "transport": {"method": "webhook", "callback": callback, "secret": self.secret}})
                sub = result["data"][0]
            await store.hook(sid, kind, sub["id"] if sub else None)
