from urllib.parse import urlsplit

from ..models import Event, Source, SocialError, TemporaryError, timestamp


class Instagram:
    def __init__(self, client, account, token, version, reels=False):
        self.client = client
        self.endpoint = f"https://graph.facebook.com/{version}/{account}"
        self.token = token
        self.kinds = ("post", "reel") if reels else ("post",)

    async def discover(self, username):
        fields = "id,caption,permalink,timestamp,media_type,thumbnail_url,media_url"
        if "reel" in self.kinds:
            fields += ",media_product_type"
        query = f"business_discovery.username({username}){{id,name,username,media.limit(25){{{fields}}}}}"
        try:
            result = await self.client.request("GET", self.endpoint,
                                               headers={"Authorization": f"Bearer {self.token}"},
                                               params={"fields": query})
        except TemporaryError as exc:
            if str(exc) == "bad_request":
                raise TemporaryError("unreadable") from None
            raise
        account = result.get("business_discovery")
        if not account or not account.get("id"):
            raise TemporaryError("unreadable")
        return account

    async def resolve(self, value):
        account = await self.discover(value)
        return Source("instagram", str(account["id"]), account.get("name") or value, value)

    async def feed(self, source):
        account = await self.discover(source["handle"])
        if str(account["id"]) != source["external_id"]:
            raise SocialError("changed")
        events = []
        for media in account.get("media", {}).get("data", []):
            url = media["permalink"]
            parsed = urlsplit(url)
            if parsed.scheme != "https" or parsed.netloc not in ("www.instagram.com", "instagram.com"):
                continue
            reel = "reel" in self.kinds and media.get("media_product_type") == "REELS"
            thumb = media.get("thumbnail_url") or (
                media.get("media_url") if media.get("media_type") != "VIDEO" else "")
            events.append(Event(str(media["id"]), "reel" if reel else "post",
                                timestamp(media["timestamp"]), url, media.get("caption", ""), thumb or ""))
        return events
