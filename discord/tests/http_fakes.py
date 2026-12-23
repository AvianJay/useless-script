from types import SimpleNamespace


class FakeResponse:
    def __init__(self, status=200, headers=None, body=b""):
        self.status = status
        self.headers = headers or {}
        self.content = SimpleNamespace(iter_chunked=self._iter_chunked)
        self._body = body

    async def _iter_chunked(self, size):
        for start in range(0, len(self._body), size):
            yield self._body[start:start + size]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False


def fake_session(responses, calls):
    """Stand-in for aiohttp.ClientSession: replays responses in order and records (url, kwargs)."""

    class FakeSession:
        def __init__(self, **_):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        def _request(self, url, **kwargs):
            calls.append((url, kwargs))
            response = responses[len(calls) - 1]
            if isinstance(response, BaseException):
                raise response
            return response

        get = _request
        post = _request

    return FakeSession
