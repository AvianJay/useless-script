import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch


DISCORD_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DISCORD_DIR))

from ai import AICommands, normalize_searxng_endpoint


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
    class FakeSession:
        def __init__(self, **_):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        def get(self, url, **kwargs):
            calls.append((url, kwargs))
            return responses[len(calls) - 1]

    return FakeSession


ARTICLE_HTML = b"""<!doctype html>
<html lang="en-GB">
<head>
  <title>Fallback title</title>
  <meta property="og:title" content="Example  Article">
  <meta name="description" content="A short summary.">
  <meta property="article:published_time" content="2026-12-01T08:00:00+08:00">
  <link rel="canonical" href="/articles/example">
  <style>body { color: red; }</style>
</head>
<body>
  <nav><a href="/">Home</a> <a href="/about">About</a></nav>
  <main>
    <h1>Example Article</h1>
    <p>First paragraph with an <a href="https://example.com/x">inline
       link</a> and <b>bold</b> text.</p>
    <ul><li>Alpha</li><li><p>Beta</p></li></ul>
    <table><tr><th>Name</th><th>Value</th></tr><tr><td>Speed</td><td>42</td></tr></table>
    <pre>line one
line two</pre>
    <script>alert("ignore me")</script>
    <div hidden>Hidden text</div>
    <p>""" + b"Filler sentence. " * 15 + b"""</p>
  </main>
  <footer>Copyright footer</footer>
</body>
</html>
"""


class SearxngEndpointTests(unittest.TestCase):
    def test_endpoint_is_reduced_to_the_instance_base_url(self):
        self.assertEqual(normalize_searxng_endpoint(" http://search-host:8080/ "), ("http://search-host:8080", None))
        self.assertEqual(
            normalize_searxng_endpoint("HTTPS://example.org/searxng/search"),
            ("https://example.org/searxng", None),
        )
        self.assertEqual(normalize_searxng_endpoint(""), ("", None))

    def test_endpoint_rejects_credentials_queries_and_other_schemes(self):
        for value in (
            "https://user:secret@example.org",
            "https://example.org/search?q=test",
            "ftp://example.org",
            "example.org:8080",
            "http://exa mple.org",
        ):
            with self.subTest(value=value):
                normalized, error = normalize_searxng_endpoint(value)
                self.assertIsNone(normalized)
                self.assertTrue(error)

    def test_language_is_normalized_to_the_case_searxng_accepts(self):
        normalize = AICommands._normalize_searxng_language

        self.assertEqual(normalize("zh-tw"), "zh-TW")
        self.assertEqual(normalize("ZH_tw"), "zh-TW")
        self.assertEqual(normalize("EN"), "en")
        self.assertEqual(normalize("Auto"), "auto")
        for value in (None, "", "english", "zh-Hant", "zh-Hant-TW", "en us"):
            with self.subTest(value=value):
                self.assertIsNone(normalize(value))


class SearxngRequestTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cog = AICommands(SimpleNamespace())

    async def test_request_requires_a_configured_endpoint(self):
        with (
            patch("ai._get_searxng_endpoint", return_value=""),
            patch("ai.aiohttp.ClientSession") as session,
        ):
            data, error = await self.cog._request_searxng({"q": "test"})

        self.assertIsNone(data)
        self.assertIn("ai-config searxng-endpoint", error)
        session.assert_not_called()

    async def test_request_asks_for_json_without_following_redirects(self):
        calls = []
        body = json.dumps({"results": [{"title": "Hit", "url": "https://example.com/"}]}).encode()

        with (
            patch("ai._get_searxng_endpoint", return_value="http://search-host:8080/"),
            patch("ai.aiohttp.ClientSession", fake_session([FakeResponse(body=body)], calls)),
        ):
            data, error = await self.cog._request_searxng({"q": "台北 天氣", "pageno": 2})

        self.assertIsNone(error)
        self.assertEqual(data["results"][0]["title"], "Hit")
        url, kwargs = calls[0]
        self.assertEqual(url, "http://search-host:8080/search")
        self.assertEqual(kwargs["params"], {"q": "台北 天氣", "pageno": 2, "format": "json"})
        self.assertIs(kwargs["allow_redirects"], False)

    async def test_request_explains_how_to_fix_a_disabled_json_format(self):
        with (
            patch("ai._get_searxng_endpoint", return_value="http://search-host:8080"),
            patch("ai.aiohttp.ClientSession", fake_session([FakeResponse(status=403)], [])),
        ):
            data, error = await self.cog._request_searxng({"q": "test"})

        self.assertIsNone(data)
        self.assertIn("search.formats", error)

    async def test_request_rejects_other_statuses_and_non_json_bodies(self):
        responses = [
            FakeResponse(status=302, headers={"Location": "https://example.com/"}),
            FakeResponse(body=b"<!doctype html><title>SearXNG</title>"),
            FakeResponse(body=b"[]"),
        ]
        errors = []

        with (
            patch("ai._get_searxng_endpoint", return_value="http://search-host:8080"),
            patch("ai.aiohttp.ClientSession", fake_session(responses, [])),
        ):
            for _ in responses:
                data, error = await self.cog._request_searxng({"q": "!!g test"})
                self.assertIsNone(data)
                errors.append(error)

        self.assertIn("HTTP 302", errors[0])
        self.assertIn("non-JSON", errors[1])
        self.assertIn("unexpected", errors[2])


class SearxngSearchToolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cog = AICommands(SimpleNamespace())

    def test_search_schema_exposes_searxng_filters(self):
        tools = {item["function"]["name"]: item["function"] for item in self.cog._build_ai_tools()}

        search_properties = tools["search_google"]["parameters"]["properties"]
        self.assertEqual(search_properties["time_range"]["enum"], ["day", "week", "month", "year"])
        self.assertIn("language", search_properties)
        self.assertIn("language", tools["search_google_images"]["parameters"]["properties"])
        for legacy in ("gl", "hl", "tbs"):
            self.assertNotIn(legacy, search_properties)

    async def test_search_maps_filters_and_compacts_the_response(self):
        payload = {
            "query": "taipei 101",
            "results": [
                {
                    "title": " Taipei  101 ",
                    "url": "https://example.com/a",
                    "content": "508 m\n tall",
                    "publishedDate": "2026-12-01T00:00:00",
                    "engines": ["google cse"],
                    "score": 1.0,
                },
                {"title": "Not a web page", "url": "magnet:?xt=urn:btih:abc"},
                {"title": "Second", "url": "https://example.com/b", "content": "", "publishedDate": None},
                {"title": "Third", "url": "https://example.com/c"},
            ],
            "answers": [{"answer": "508 metres", "url": None, "engine": "plugin"}],
            "infoboxes": [
                {
                    "infobox": "Taipei 101",
                    "id": "https://en.wikipedia.org/wiki/Taipei_101",
                    "content": "Skyscraper in Taipei",
                    "attributes": [{"label": "Height", "value": "508 m"}, {"label": "Image", "value": None}],
                }
            ],
            "suggestions": ["taipei 101 floors"],
            "corrections": [],
            "unresponsive_engines": [["duckduckgo", "access denied"]],
        }
        request = AsyncMock(return_value=(payload, None))

        with patch.object(self.cog, "_request_searxng", request):
            result = await self.cog._tool_search_google(
                {
                    "query": " taipei  101 ",
                    "language": "zh-tw",
                    "time_range": "WEEK",
                    "page": 2,
                    "max_results": 2,
                    "tbs": "qdr:h",
                },
                {},
            )

        request.assert_awaited_once_with(
            {"q": "taipei 101", "categories": "general", "pageno": 2, "language": "zh-TW", "time_range": "week"}
        )
        self.assertEqual(
            result["results"],
            [
                {
                    "position": 1,
                    "title": "Taipei 101",
                    "url": "https://example.com/a",
                    "snippet": "508 m tall",
                    "date": "2026-12-01T00:00:00",
                },
                {"position": 2, "title": "Second", "url": "https://example.com/b"},
            ],
        )
        self.assertEqual(result["search_parameters"], {"page": 2, "language": "zh-TW", "time_range": "week"})
        self.assertEqual(result["answers"], [{"answer": "508 metres"}])
        self.assertEqual(
            result["infoboxes"],
            [
                {
                    "title": "Taipei 101",
                    "content": "Skyscraper in Taipei",
                    "url": "https://en.wikipedia.org/wiki/Taipei_101",
                    "attributes": {"Height": "508 m"},
                }
            ],
        )
        self.assertEqual(result["suggestions"], ["taipei 101 floors"])
        self.assertEqual(result["unresponsive_engines"], ["duckduckgo: access denied"])
        self.assertNotIn("corrections", result)

    async def test_search_ignores_unsupported_filters_and_reports_empty_results(self):
        payload = {"results": [], "unresponsive_engines": [["google cse", "timeout"]]}
        request = AsyncMock(return_value=(payload, None))

        with patch.object(self.cog, "_request_searxng", request):
            result = await self.cog._tool_search_google(
                {"query": "nothing", "language": "zh-Hant", "time_range": "hour"},
                {},
            )

        request.assert_awaited_once_with({"q": "nothing", "categories": "general", "pageno": 1})
        self.assertEqual(result["results"], [])
        self.assertIn("search_ai", result["note"])
        self.assertEqual(result["unresponsive_engines"], ["google cse: timeout"])

    async def test_search_surfaces_request_errors_and_malformed_payloads(self):
        with patch.object(self.cog, "_request_searxng", AsyncMock(return_value=(None, "SearXNG request timed out"))):
            failed = await self.cog._tool_search_google({"query": "test"}, {})
        with patch.object(self.cog, "_request_searxng", AsyncMock(return_value=({"results": None}, None))):
            malformed = await self.cog._tool_search_google({"query": "test"}, {})
        missing_query = await self.cog._tool_search_google({"query": "  "}, {})

        self.assertEqual(failed, {"error": "SearXNG request timed out"})
        self.assertIn("unexpected", malformed["error"])
        self.assertIn("required", missing_query["error"])

    async def test_endpoint_command_saves_the_base_url_and_reports_a_test_search(self):
        ctx = SimpleNamespace(send=AsyncMock())
        probe = AsyncMock(return_value=({"results": [{}, {}, {}]}, None))

        with (
            patch("ai._set_searxng_endpoint") as setter,
            patch.object(self.cog, "_request_searxng", probe),
        ):
            await AICommands.ai_config_searxng_endpoint_text.callback(
                self.cog,
                ctx,
                endpoint=" http://search-host:8080/search ",
            )

        setter.assert_called_once_with("http://search-host:8080")
        response_text = ctx.send.await_args.args[0]
        self.assertIn("http://search-host:8080", response_text)
        self.assertIn("ok (3 results)", response_text)

    async def test_endpoint_command_reports_a_failed_test_search(self):
        ctx = SimpleNamespace(send=AsyncMock())
        probe = AsyncMock(return_value=(None, "SearXNG returned HTTP 403; add json to search.formats"))

        with (
            patch("ai._set_searxng_endpoint") as setter,
            patch.object(self.cog, "_request_searxng", probe),
        ):
            await AICommands.ai_config_searxng_endpoint_text.callback(
                self.cog,
                ctx,
                endpoint="https://example.org/searxng",
            )

        setter.assert_called_once_with("https://example.org/searxng")
        self.assertIn("failed (SearXNG returned HTTP 403", ctx.send.await_args.args[0])

    async def test_endpoint_command_rejects_invalid_values_and_clears(self):
        ctx = SimpleNamespace(send=AsyncMock())
        probe = AsyncMock()

        with (
            patch("ai._set_searxng_endpoint") as setter,
            patch.object(self.cog, "_request_searxng", probe),
        ):
            await AICommands.ai_config_searxng_endpoint_text.callback(
                self.cog,
                ctx,
                endpoint="https://user:secret@example.org",
            )
            setter.assert_not_called()
            self.assertIn("Invalid SearXNG endpoint", ctx.send.await_args.args[0])
            self.assertNotIn("secret", ctx.send.await_args.args[0])

            await AICommands.ai_config_searxng_endpoint_text.callback(self.cog, ctx, endpoint="clear")

        setter.assert_called_once_with("")
        probe.assert_not_awaited()


class WebpageFetchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cog = AICommands(SimpleNamespace())

    async def fetch(self, responses, args, calls=None):
        calls = [] if calls is None else calls
        with (
            patch("ai.aiohttp.ClientSession", fake_session(responses, calls)),
            patch.object(self.cog, "_create_ai_fetch_connector", return_value=object()),
            patch.object(self.cog, "_validate_public_fetch_target", AsyncMock(return_value=None)),
        ):
            return await self.cog._tool_fetch_webpage(args, {})

    async def test_webpage_rejects_private_url_without_request(self):
        with patch.object(self.cog, "_create_ai_fetch_connector") as connector:
            result = await self.cog._tool_fetch_webpage({"url": "http://127.0.0.1/admin"}, {})

        self.assertIn("error", result)
        connector.assert_not_called()

    async def test_webpage_extracts_main_content_and_metadata(self):
        response = FakeResponse(headers={"Content-Type": "text/html; charset=utf-8"}, body=ARTICLE_HTML)

        result = await self.fetch([response], {"url": "https://example.com/page"})

        self.assertEqual(
            result["content"],
            "\n".join(
                [
                    "# Example Article",
                    "First paragraph with an inline link and bold text.",
                    "- Alpha",
                    "- Beta",
                    "Name | Value",
                    "Speed | 42",
                    "line one",
                    "line two",
                    ("Filler sentence. " * 15).strip(),
                ]
            ),
        )
        self.assertEqual(
            result["metadata"],
            {
                "title": "Example Article",
                "description": "A short summary.",
                "published_time": "2026-12-01T08:00:00+08:00",
                "language": "en-GB",
                "canonical": "https://example.com/articles/example",
            },
        )
        self.assertEqual(result["url"], "https://example.com/page")
        self.assertNotIn("final_url", result)

    async def test_webpage_reads_charset_declared_in_meta_tag(self):
        text = "這是一段繁體中文內容。"
        body = (
            '<html><head><meta charset="big5"><title>測試頁面</title></head>'
            f"<body><p>{text}</p></body></html>"
        ).encode("big5")
        response = FakeResponse(headers={"Content-Type": "text/html"}, body=body)

        result = await self.fetch([response], {"url": "https://example.com/big5"})

        self.assertEqual(result["content"], text)
        self.assertEqual(result["metadata"], {"title": "測試頁面"})

    async def test_webpage_falls_back_to_body_and_truncates(self):
        body = b"<html><body><div>" + b"word " * 2000 + b"</div></body></html>"
        response = FakeResponse(headers={"Content-Type": "text/html"}, body=body)

        result = await self.fetch([response], {"url": "https://example.com/long", "max_chars": 600})

        self.assertEqual(len(result["content"]), 600)
        self.assertTrue(result["content"].startswith("word word"))
        self.assertTrue(result["content"].endswith("[truncated]"))
        self.assertIsNone(result["metadata"])

    async def test_webpage_parses_the_start_of_oversized_html(self):
        lead = b"<html><body><p>Lead paragraph.</p><p>"
        body = lead + b"x" * 5000 + b"</p></body></html>"
        response = FakeResponse(
            headers={"Content-Type": "text/html", "Content-Length": str(len(body))},
            body=body,
        )

        with patch.object(self.cog, "WEBPAGE_FETCH_MAX_BYTES", len(lead) + 3):
            result = await self.fetch([response], {"url": "https://example.com/huge"})

        self.assertEqual(result["content"], "Lead paragraph.\nxxx")

    async def test_webpage_returns_plain_text_responses_as_is(self):
        response = FakeResponse(
            headers={"Content-Type": "text/plain; charset=utf-8"},
            body="第一行\n\n\n\n第二行   結尾\n".encode("utf-8"),
        )

        result = await self.fetch([response], {"url": "https://example.com/notes.txt"})

        self.assertEqual(result["content"], "第一行\n\n第二行 結尾")
        self.assertEqual(result["metadata"], {"content_type": "text/plain"})

    async def test_webpage_reports_pages_without_readable_text(self):
        body = b'<html><head><title>App</title></head><body><div id="root"></div><script>render()</script></body></html>'
        response = FakeResponse(headers={"Content-Type": "text/html"}, body=body)

        result = await self.fetch([response], {"url": "https://example.com/app"})

        self.assertIn("JavaScript", result["error"])
        self.assertEqual(result["metadata"], {"title": "App"})

    async def test_webpage_follows_public_redirects_and_blocks_private_ones(self):
        public_calls = []
        followed = await self.fetch(
            [
                FakeResponse(status=301, headers={"Location": "/moved"}),
                FakeResponse(headers={"Content-Type": "text/html"}, body=b"<p>Moved content</p>"),
            ],
            {"url": "https://example.com/old"},
            public_calls,
        )
        private_calls = []
        blocked = await self.fetch(
            [FakeResponse(status=302, headers={"Location": "http://127.0.0.1/private"})],
            {"url": "https://example.com/redirect"},
            private_calls,
        )

        self.assertEqual(followed["content"], "Moved content")
        self.assertEqual(followed["final_url"], "https://example.com/moved")
        self.assertEqual([url for url, _ in public_calls], ["https://example.com/old", "https://example.com/moved"])
        self.assertIn("redirect target", blocked["error"])
        self.assertEqual(len(private_calls), 1)

    async def test_webpage_rejects_error_statuses_and_binary_content(self):
        missing = await self.fetch([FakeResponse(status=404)], {"url": "https://example.com/missing"})
        refused = await self.fetch([FakeResponse(status=403)], {"url": "https://example.com/blocked"})
        binary = await self.fetch(
            [FakeResponse(headers={"Content-Type": "application/pdf"}, body=b"%PDF-1.7")],
            {"url": "https://example.com/file.pdf"},
        )

        self.assertEqual(missing["status"], 404)
        self.assertIn("HTTP 404", missing["error"])
        self.assertNotIn("hint", missing)
        self.assertIn("HTTP 403", refused["error"])
        self.assertIn("search_ai", refused["hint"])
        self.assertIn("textual content types", binary["error"])


if __name__ == "__main__":
    unittest.main()
