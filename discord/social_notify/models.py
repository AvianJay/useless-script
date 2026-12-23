from dataclasses import dataclass
from datetime import datetime
import re
from urllib.parse import unquote, urlsplit


class SocialError(Exception):
    """Only a catalog key (never an upstream response or credentials) reaches Discord."""


class TemporaryError(SocialError):
    def __init__(self, key="upstream", retry_after=0):
        super().__init__(key)
        self.retry_after = retry_after


@dataclass(frozen=True)
class Source:
    platform: str
    external_id: str
    name: str
    handle: str


@dataclass(frozen=True)
class Event:
    item_id: str
    kind: str
    published: float
    url: str
    title: str
    thumbnail: str = ""
    state: str = ""
    check_at: float = 0


def timestamp(value):
    return datetime.fromisoformat(value).timestamp()


YOUTUBE_ID = re.compile(r"UC[\w-]{22}", re.ASCII)
HANDLES = {
    "youtube": re.compile(r"@[\w.·-]{1,100}"),
    "instagram": re.compile(r"[a-zA-Z0-9_.]{1,30}"),
    "twitch": re.compile(r"[a-zA-Z0-9_]{1,25}"),
}


def parse_source(value, platform=None):
    value = value.strip()
    if value.startswith("@"):
        if not platform:
            raise SocialError("platform")
    elif YOUTUBE_ID.fullmatch(value):
        platform = "youtube"
    else:
        try:
            url = urlsplit(value)
        except ValueError:
            raise SocialError("invalid") from None
        host = url.netloc.lower().removeprefix("www.")
        platform = {"youtube.com": "youtube", "m.youtube.com": "youtube",
                    "instagram.com": "instagram", "twitch.tv": "twitch"}.get(host)
        if url.scheme not in ("http", "https") or not platform:
            raise SocialError("invalid")
        value = unquote(url.path.strip("/"))
        if platform == "youtube":
            value = value.removeprefix("channel/").split("/")[0]
    if platform != "youtube":
        value = value.removeprefix("@").lower()
    if platform == "youtube" and YOUTUBE_ID.fullmatch(value):
        return platform, value
    if platform not in HANDLES or not HANDLES[platform].fullmatch(value):
        raise SocialError("invalid")
    return platform, value
