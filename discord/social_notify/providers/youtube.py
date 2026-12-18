from dataclasses import replace
import re
from xml.etree import ElementTree

from ..models import Event, Source, SocialError, timestamp

API = "https://www.googleapis.com/youtube/v3/"
HUB = "https://pubsubhubbub.appspot.com/subscribe"
NS = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}


def topic(channel):
    return f"https://www.youtube.com/feeds/videos.xml?channel_id={channel}"


def parse_feed(xml, channel):
    root = ElementTree.fromstring(xml)
    if root.findtext("yt:channelId", namespaces=NS) not in (channel, channel.removeprefix("UC")):
        raise SocialError("invalid")
    events = []
    for entry in root.findall("a:entry", NS):
        video = entry.findtext("yt:videoId", "", NS)
        if not re.fullmatch(r"[\w-]{11}", video, re.ASCII):
            continue
        events.append(Event(video, "video", timestamp(entry.findtext("a:published", namespaces=NS)),
                            f"https://www.youtube.com/watch?v={video}",
                            entry.findtext("a:title", "", NS),
                            f"https://i.ytimg.com/vi/{video}/hqdefault.jpg"))
    return events


def classify(event, details, now):
    """Keep scheduled items under observation even after they leave the feed."""
    if not details:
        return [replace(event, state="regular")]
    start = details.get("actualStartTime")
    end = details.get("actualEndTime")
    if end:
        return [replace(event, state="ended"),
                replace(event, kind="end", state="ended", published=timestamp(end))]
    if start:
        return [replace(event, state="live", check_at=now + 120),
                replace(event, kind="live", state="live", published=timestamp(start))]
    scheduled = timestamp(details["scheduledStartTime"]) if details.get("scheduledStartTime") else now
    delay = min(21600, max(60, scheduled - now - 300))
    return [replace(event, state="scheduled", check_at=now + delay)]


class YouTube:
    def __init__(self, client, key, live=False):
        self.client = client
        self.key = key
        self.kinds = ("video", "live") if live else ("video",)

    async def resolve(self, value):
        field = "forHandle" if value.startswith("@") else "id"
        data = await self.client.request("GET", API + "channels",
                                         params={"part": "snippet", field: value, "key": self.key})
        if not data["items"]:
            raise SocialError("invalid")
        item = data["items"][0]
        return Source("youtube", item["id"], item["snippet"]["title"], value)

    async def feed(self, source):
        xml = await self.client.request("GET", topic(source["external_id"]), raw=True)
        return parse_feed(xml, source["external_id"])

    async def videos(self, candidates, now):
        events = []
        for offset in range(0, len(candidates), 50):
            batch = candidates[offset:offset + 50]
            data = await self.client.request("GET", API + "videos", params={
                "part": "liveStreamingDetails,snippet", "key": self.key,
                "id": ",".join(event.item_id for event in batch)})
            items = {item["id"]: item for item in data["items"]}
            for event in batch:
                item = items.get(event.item_id)
                if item is None:
                    if event.state:
                        events.append(replace(event, check_at=now + 3600))
                    continue  # deleted/private, never guess whether it went live
                event = replace(event, title=item["snippet"]["title"])
                events.extend(classify(event, item.get("liveStreamingDetails"), now))
        return events

    async def subscribe(self, source, callback, mode):
        await self.client.request("POST", HUB, raw=True, data={
            "hub.callback": callback, "hub.topic": topic(source["external_id"]),
            "hub.mode": mode, "hub.verify": "async"})
