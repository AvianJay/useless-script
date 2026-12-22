import importlib.util
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import BotCustomizer as profiles


def load_tags():
    # Don't register live commands or depend on service configuration.
    spec = importlib.util.spec_from_file_location("tags_under_test", ROOT / "r34.py")
    module = importlib.util.module_from_spec(spec)
    stub = MagicMock(on_close_tasks=set())
    stub.config.return_value = "fixture"
    with patch.dict(sys.modules, {"globalenv": stub}):
        spec.loader.exec_module(module)
    return module


class CommandHttpTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tags = load_tags()

    async def test_empty_autocomplete_never_sends_a_request(self):
        with patch.object(self.tags, "_download") as fetch:
            for value in ("", "  ", "\t"):
                self.assertEqual(await self.tags.r34_tags_autocomplete(None, value), [])
            fetch.assert_not_awaited()

    async def test_autocomplete_is_bounded_and_handles_malformed_results(self):
        rows = [None, {}, {"value": 0}, {"value": "x" * 100}]
        rows += [{"value": str(i)} for i in range(40)]
        with patch.object(self.tags, "_download", return_value=json.dumps(rows)) as fetch:
            choices = await self.tags.r34_tags_autocomplete(None, "a b")
            self.assertEqual([c.value for c in choices], [f"a {i}" for i in range(25)])
            self.assertEqual(fetch.await_args.kwargs["params"], {"q": "b"})
            self.assertLess(fetch.await_args.kwargs["timeout"], 3)
            for bad in (b"invalid", b"{}"):
                fetch.return_value = bad
                self.assertEqual(await self.tags.r34_tags_autocomplete(None, "x"), [])
            fetch.side_effect = TimeoutError
            self.assertEqual(await self.tags.r34_tags_autocomplete(None, "x"), [])

    async def test_stream_limit_without_content_length_and_session_reuse(self):
        async def chunks():
            yield b"12"
            yield b"34"

        with patch.object(aiohttp, "ClientSession") as factory:
            session = factory.return_value
            session.closed = False
            session.close = AsyncMock()
            response = session.get.return_value.__aenter__.return_value = MagicMock(
                status=200, content_length=None)
            response.content.iter_chunked.side_effect = lambda size: chunks()
            with self.assertRaises(ValueError):
                await self.tags._download("fixture", max_bytes=3)
            self.assertEqual(await self.tags._download("fixture", max_bytes=4), b"1234")
            factory.assert_called_once()
            await self.tags._close_session()
            session.close.assert_awaited_once()

    async def test_post_cache_preserves_unfiltered_results_and_encodes_parameters(self):
        posts = [{"file_url": "fixture", "tags": "ignored"}, {"file_url": "x", "tags": 1}]
        with patch.object(self.tags, "_download", return_value=json.dumps(posts)) as fetch:
            ok, _ = await self.tags.r34("one & two", exclude_tags=["ignored"])
            self.assertFalse(ok)
            self.assertEqual(await self.tags.r34("one & two"), (True, posts[0]))
            fetch.assert_awaited_once()
            self.assertEqual(fetch.await_args.kwargs["params"]["tags"], "one & two")

    async def test_upstream_error_does_not_leak_request_details(self):
        with patch.object(self.tags, "_download", side_effect=aiohttp.ClientError("fixture-detail")):
            ok, message = await self.tags.r34()
            self.assertFalse(ok)
            self.assertNotIn("fixture-detail", message)
            self.assertNotIn("fixture-detail", await self.tags.r34tags())

    async def test_profile_patch_checks_status_and_releases_session_on_unload(self):
        with patch.object(profiles, "on_close_tasks", set()), patch.object(aiohttp, "ClientSession") as factory:
            session = factory.return_value
            session.closed = False
            session.close = AsyncMock()
            response = session.patch.return_value.__aenter__.return_value
            response.status = 200
            response.content.read = AsyncMock()
            await profiles._patch_profile("fixture", {}, {"bio": None})
            response.status = 429
            with self.assertRaisesRegex(RuntimeError, "429"):
                await profiles._patch_profile("fixture", {}, {"bio": None})
            factory.assert_called_once()
            self.assertGreater(factory.call_args.kwargs["timeout"].total, 0)
            await profiles.BotCustomizer(None).cog_unload()
            self.assertFalse(profiles.on_close_tasks)
            session.close.assert_awaited_once()
