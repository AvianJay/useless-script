"""Shared, bounded HTTP transport for the official APIs."""
import asyncio
from collections import Counter

from ..models import TemporaryError


class Client:
    def __init__(self, session):
        self.session = session
        self.usage = Counter()
        self.limit = asyncio.Semaphore(5)

    async def request(self, method, url, *, raw=False, **kwargs):
        async with self.limit:
            self.usage[url.split("?")[0]] += 1
            async with self.session.request(method, url, allow_redirects=False, **kwargs) as res:
                if res.status == 429:
                    delay = res.headers.get("Retry-After", "60")
                    raise TemporaryError(retry_after=int(delay) if delay.isdecimal() else 60)
                if not 200 <= res.status < 300:
                    if res.status == 400 and url.startswith("https://graph.facebook.com/"):
                        # Graph API also reports token expiry as an OAuth error with HTTP 400.
                        if (await res.json(content_type=None)).get("error", {}).get("code") in (102, 190):
                            raise TemporaryError("auth")
                        raise TemporaryError("bad_request")
                    raise TemporaryError("auth" if res.status in (401, 403) else "upstream")
                if raw:
                    return await res.read()
                if res.status != 204:
                    return await res.json()
