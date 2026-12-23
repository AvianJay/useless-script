import asyncio
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiohttp


DISCORD_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DISCORD_DIR))

from ai import AICommands, normalize_fastcrw_endpoint
from tests.http_fakes import FakeResponse, fake_session


ENDPOINT = "http://127.0.0.1:3002"


def scrape_response(payload, status=200):
    return FakeResponse(status=status, body=json.dumps(payload).encode("utf-8"))


def page_payload(
    html="<h1>Title</h1><p>Body text.</p>",
    markdown="# Title\n\nBody text.",
    content_type="text/html",
    **metadata,
):
    """照 fastCRW 0.61 實際回應的形狀；html 或 content_type 給 None 代表回應裡沒有那個欄位。"""
    data = {
        "markdown": markdown,
        "sourceHash": "76c585e5417cefb628281f0f0417ed14eb474cbbab4a5fc1453a1368d92710f4",
        "renderDecision": {"kind": "autoDefault", "chosen": "http"},
        "creditCost": 1,
        "metadata": {
            "title": "Page title",
            "description": None,
            "sourceURL": "https://example.com/page",
            "statusCode": 200,
            "renderedWith": "http",
            "elapsedMs": 32,
            "viewport": ["width=device-width", "width=device-width"],
            **metadata,
        },
    }
    if html is not None:
        data["html"] = html
    if content_type is not None:
        data["contentType"] = content_type
    return {
        "success": True,
        "data": data,
        "warning": "JS escalation skipped: no chrome tier is configured above lightpanda",
    }


class FastcrwEndpointTests(unittest.TestCase):
    def test_endpoint_is_reduced_to_the_service_base_url(self):
        self.assertEqual(normalize_fastcrw_endpoint(" http://127.0.0.1:3002/ "), (ENDPOINT, None))
        self.assertEqual(normalize_fastcrw_endpoint("http://127.0.0.1:3002/v1/scrape"), (ENDPOINT, None))
        self.assertEqual(
            normalize_fastcrw_endpoint("https://scrape.example.org/crw/v1"),
            ("https://scrape.example.org/crw", None),
        )

    def test_endpoint_rejects_credentials_and_queries(self):
        for value in ("https://user:secret@scrape.example.org", "http://127.0.0.1:3002/v1/scrape?x=1", "127.0.0.1:3002"):
            with self.subTest(value=value):
                normalized, error = normalize_fastcrw_endpoint(value)
                self.assertIsNone(normalized)
                self.assertIn("fastCRW", error)


class FastcrwWebpageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cog = AICommands(SimpleNamespace())

    async def fetch(self, responses, args=None, *, calls=None, api_key="crw_test_key"):
        calls = [] if calls is None else calls
        direct = AsyncMock()
        with (
            patch("ai._get_fastcrw_endpoint", return_value=ENDPOINT + "/"),
            patch("ai._get_fastcrw_api_key", return_value=api_key),
            patch("ai.aiohttp.ClientSession", fake_session(responses, calls)),
            patch.object(self.cog, "_fetch_public_text_bytes", direct),
        ):
            result = await self.cog._tool_fetch_webpage(args or {"url": "https://example.com/page"}, {})
        # 設定了 fastCRW 之後，任何情況都不能改由 Bot 自己直接連出去。
        direct.assert_not_awaited()
        return result

    async def test_webpage_is_scraped_through_fastcrw_when_configured(self):
        calls = []
        payload = page_payload(
            html=(
                '<main><h1>Title</h1><p>Body with a <a href="https://example.com/next">link</a>.</p>'
                "<ul><li>One</li><li>Two</li></ul><script>ignored()</script></main>"
            ),
            markdown="# Title\n\nBody with a [link](https://example.com/next).\n\n*   One\n*   Two\n",
            ogTitle="Open Graph title",
            description="Summary.",
            language="zh-TW",
            canonicalUrl="https://example.com/canonical",
            sourceURL="https://example.com/moved",
            **{"og:site_name": "Example News", "article:published_time": "2026-12-23T20:40:00+08:00"},
        )

        result = await self.fetch([scrape_response(payload)], calls=calls)

        url, kwargs = calls[0]
        self.assertEqual(url, f"{ENDPOINT}/v1/scrape")
        self.assertEqual(
            kwargs["json"],
            {
                "url": "https://example.com/page",
                "formats": ["html", "markdown"],
                "onlyMainContent": True,
                "excludeTags": ["#p-lang-btn", ".mw-jump-link", ".mw-editsection"],
                "maxAge": 60000,
            },
        )
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer crw_test_key")
        self.assertIs(kwargs["allow_redirects"], False)
        # 內容來自 html，不是滿是連結網址的 markdown。
        self.assertEqual(result["content"], "# Title\nBody with a link.\n- One\n- Two")
        self.assertEqual(
            result["metadata"],
            {
                "title": "Open Graph title",
                "description": "Summary.",
                "site_name": "Example News",
                "published_time": "2026-12-23T20:40:00+08:00",
                "language": "zh-TW",
                "canonical": "https://example.com/canonical",
            },
        )
        self.assertEqual(result["url"], "https://example.com/page")
        self.assertEqual(result["final_url"], "https://example.com/moved")
        self.assertNotIn("warning", result)

    async def test_request_omits_authorization_without_an_api_key(self):
        calls = []

        result = await self.fetch([scrape_response(page_payload())], calls=calls, api_key="")

        self.assertNotIn("Authorization", calls[0][1]["headers"])
        self.assertEqual(result["content"], "# Title\nBody text.")
        self.assertEqual(result["metadata"], {"title": "Page title"})
        self.assertNotIn("final_url", result)

    async def test_rendered_pages_without_a_content_type_are_read_as_html(self):
        payload = page_payload(html="<article><h2>Quotes</h2><p>Rendered text.</p></article>", content_type=None)

        result = await self.fetch([scrape_response(payload)])

        self.assertEqual(result["content"], "## Quotes\nRendered text.")
        self.assertNotIn("content_type", result["metadata"])

    async def test_pdf_pages_use_the_markdown_because_they_have_no_html(self):
        payload = page_payload(html=None, markdown="## Report\n\n\n\nFirst  page.\n", content_type="application/pdf")

        result = await self.fetch([scrape_response(payload)])

        self.assertEqual(result["content"], "## Report\n\nFirst page.")
        self.assertEqual(result["metadata"], {"title": "Page title", "content_type": "application/pdf"})

    async def test_non_html_text_is_returned_without_html_parsing(self):
        raw = '{"name": "<b>cpython</b>", "stars": 1}'
        payload = page_payload(html=raw, markdown=raw, content_type="application/json; charset=utf-8", title=None)
        only_html = page_payload(html=raw, markdown="", content_type="text/plain", title=None)

        result = await self.fetch([scrape_response(payload)])
        from_html_field = await self.fetch([scrape_response(only_html)])

        self.assertEqual(result["content"], raw)
        self.assertEqual(result["metadata"], {"content_type": "application/json"})
        self.assertEqual(from_html_field["content"], raw)

    async def test_html_without_readable_text_falls_back_to_the_markdown(self):
        payload = page_payload(html='<div id="player"><svg><path d="M0 0"/></svg></div>', markdown="# Me at the zoo\n")

        result = await self.fetch([scrape_response(payload)])

        self.assertEqual(result["content"], "# Me at the zoo")

    async def test_only_the_start_of_a_huge_page_is_parsed(self):
        lead = "<p>Lead paragraph.</p>"
        payload = page_payload(html=lead + "<p>Later paragraph.</p>" * 50)

        with patch.object(AICommands, "FASTCRW_CONTENT_MAX_CHARS", len(lead)):
            result = await self.fetch([scrape_response(payload)])

        self.assertEqual(result["content"], "Lead paragraph.")

    async def test_long_content_is_truncated_to_the_requested_length(self):
        payload = page_payload(html="<p>" + "word " * 2000 + "</p>")

        result = await self.fetch(
            [scrape_response(payload)],
            {"url": "https://example.com/page", "max_chars": 600},
        )

        self.assertEqual(len(result["content"]), 600)
        self.assertTrue(result["content"].endswith("[truncated]"))

    async def test_content_served_under_an_error_status_keeps_the_status(self):
        result = await self.fetch([scrape_response(page_payload(statusCode=404))])

        self.assertEqual(result["content"], "# Title\nBody text.")
        self.assertEqual(result["metadata"], {"title": "Page title", "status": 404})

    async def test_private_urls_are_rejected_before_calling_fastcrw(self):
        calls = []

        result = await self.fetch([], {"url": "http://100.125.201.106:1080/"}, calls=calls)

        self.assertIn("public http/https URL", result["error"])
        self.assertEqual(calls, [])

    async def test_rejected_api_key_points_the_owner_to_the_command(self):
        payload = {"success": False, "error": "Invalid API key"}

        result = await self.fetch([scrape_response(payload, status=401)])

        self.assertIn("ai-config fastcrw-api-key", result["error"])

    async def test_site_refusals_carry_a_hint_and_never_fall_back(self):
        anti_bot = {
            "success": False,
            "data": {"metadata": {"statusCode": 403, "sourceURL": "https://example.com/page"}},
            "error": "Blocked by anti-bot (cloudflare): cloudflare block page (cf-error-details)",
            "errorCode": "anti_bot",
        }
        http_error = {
            "success": False,
            "error": "Target returned 429 Too Many Requests",
            "errorCode": "http_error",
            "data": {
                "markdown": "Slow down",
                "html": "<p>Slow down</p>",
                "metadata": {"statusCode": 429, "sourceURL": "https://example.com/page"},
            },
        }

        blocked = await self.fetch([scrape_response(anti_bot)])
        throttled = await self.fetch([scrape_response(http_error)])

        self.assertEqual(
            blocked["error"],
            "webpage fetch failed: Blocked by anti-bot (cloudflare): cloudflare block page (cf-error-details)",
        )
        self.assertEqual(blocked["error_code"], "anti_bot")
        self.assertIn("search_ai", blocked["hint"])
        self.assertEqual(throttled["status"], 429)
        self.assertEqual(throttled["error_code"], "http_error")
        self.assertIn("search_ai", throttled["hint"])
        self.assertNotIn("content", throttled)

    async def test_missing_pages_and_service_failures_are_reported_without_a_site_hint(self):
        not_found = {
            "success": False,
            "data": {"markdown": "# Page not found", "metadata": {"statusCode": 404}},
            "error": "Target returned 404 Not Found",
            "errorCode": "http_error",
        }
        unsupported = {
            "success": False,
            "error": "Unsupported content type: image/png (15770 bytes)",
            "errorCode": "unsupported_content_type",
        }
        timed_out = {"success": False, "error": "Timeout after 14747ms", "errorCode": "timeout"}
        rate_limited = {"success": False, "error": "Rate limit exceeded. Try again in 100ms.", "error_code": "rate_limited"}

        missing = await self.fetch([scrape_response(not_found)])
        image = await self.fetch([scrape_response(unsupported, status=422)])
        slow = await self.fetch([scrape_response(timed_out, status=504)])
        limited = await self.fetch([scrape_response(rate_limited, status=429)])
        gateway = await self.fetch([FakeResponse(status=502, body=b"<html>Bad Gateway</html>")])
        blank = await self.fetch([scrape_response(page_payload(html="<p> </p>", markdown="  \n"))])

        self.assertEqual(
            missing,
            {
                "error": "webpage fetch failed: Target returned 404 Not Found",
                "url": "https://example.com/page",
                "error_code": "http_error",
                "status": 404,
            },
        )
        self.assertEqual(image["error_code"], "unsupported_content_type")
        self.assertNotIn("hint", image)
        self.assertEqual(slow["error"], "webpage fetch failed: Timeout after 14747ms")
        self.assertIn("Rate limit exceeded", limited["error"])
        self.assertNotIn("hint", limited)
        self.assertEqual(gateway["error"], "fastCRW returned HTTP 502 without a JSON body")
        self.assertEqual(blank["error"], "webpage has no readable text")

    async def test_connection_problems_are_reported_without_falling_back(self):
        timed_out = await self.fetch([asyncio.TimeoutError()])
        refused = await self.fetch([aiohttp.ClientConnectionError("connection refused")])

        self.assertEqual(timed_out["error"], "fastCRW request timed out")
        self.assertEqual(refused["error"], "fastCRW request failed: ClientConnectionError")

    async def test_oversized_responses_are_rejected(self):
        with patch.object(self.cog, "FASTCRW_RESPONSE_MAX_BYTES", 64):
            result = await self.fetch([scrape_response(page_payload(html="<p>" + "x" * 500 + "</p>"))])

        self.assertEqual(result["error"], "fastCRW response was too large")

    def test_tool_description_follows_the_configured_backend(self):
        def description():
            tools = {item["function"]["name"]: item["function"] for item in self.cog._build_ai_tools()}
            return tools["fetch_webpage"]["description"]

        with patch("ai._get_fastcrw_endpoint", return_value=""):
            direct = description()
        with patch("ai._get_fastcrw_endpoint", return_value=ENDPOINT):
            scraped = description()

        self.assertIn("not rendered", direct)
        self.assertNotIn("PDF", direct)
        self.assertIn("rendered when necessary", scraped)
        self.assertIn("PDFs are converted to text", scraped)


class FastcrwConfigCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cog = AICommands(SimpleNamespace())
        self.ctx = SimpleNamespace(send=AsyncMock())

    def reply(self):
        return self.ctx.send.await_args.args[0]

    async def test_endpoint_command_saves_the_base_url_and_reports_a_test_scrape(self):
        scrape = AsyncMock(return_value={"metadata": {}, "content": "x" * 120, "final_url": "https://example.com/"})

        with (
            patch("ai._set_fastcrw_endpoint") as setter,
            patch.object(self.cog, "_fetch_webpage_with_fastcrw", scrape),
        ):
            await AICommands.ai_config_fastcrw_endpoint_text.callback(
                self.cog,
                self.ctx,
                endpoint=" http://127.0.0.1:3002/v1/scrape ",
            )

        setter.assert_called_once_with(ENDPOINT)
        scrape.assert_awaited_once_with("https://example.com/")
        self.assertIn(f"Updated fastcrw_endpoint: {ENDPOINT}", self.reply())
        self.assertIn("Test scrape: ok (120 chars)", self.reply())

    async def test_endpoint_command_rejects_invalid_values_and_clears(self):
        scrape = AsyncMock()

        with (
            patch("ai._set_fastcrw_endpoint") as setter,
            patch.object(self.cog, "_fetch_webpage_with_fastcrw", scrape),
        ):
            await AICommands.ai_config_fastcrw_endpoint_text.callback(
                self.cog,
                self.ctx,
                endpoint="https://user:secret@scrape.example.org",
            )
            setter.assert_not_called()
            self.assertIn("Invalid fastCRW endpoint", self.reply())
            self.assertNotIn("secret", self.reply())

            await AICommands.ai_config_fastcrw_endpoint_text.callback(self.cog, self.ctx, endpoint="off")

        setter.assert_called_once_with("")
        scrape.assert_not_awaited()

    async def test_api_key_command_never_echoes_the_key(self):
        scrape = AsyncMock(return_value={"error": "fastCRW rejected the API key; use ai-config fastcrw-api-key <key>"})

        with (
            patch("ai._set_fastcrw_api_key") as setter,
            patch("ai._get_fastcrw_endpoint", return_value=ENDPOINT),
            patch.object(self.cog, "_fetch_webpage_with_fastcrw", scrape),
        ):
            await AICommands.ai_config_fastcrw_api_key_text.callback(
                self.cog,
                self.ctx,
                api_key=" crw_super_secret_value ",
            )

        setter.assert_called_once_with("crw_super_secret_value")
        self.assertNotIn("crw_super_secret_value", self.reply())
        self.assertIn("Updated fastcrw_api_key: configured", self.reply())
        self.assertIn("Test scrape: failed (fastCRW rejected the API key", self.reply())

    async def test_api_key_command_skips_the_test_scrape_without_an_endpoint(self):
        scrape = AsyncMock()

        with (
            patch("ai._set_fastcrw_api_key"),
            patch("ai._get_fastcrw_endpoint", return_value=""),
            patch.object(self.cog, "_fetch_webpage_with_fastcrw", scrape),
        ):
            await AICommands.ai_config_fastcrw_api_key_text.callback(self.cog, self.ctx, api_key="crw_key")

        scrape.assert_not_awaited()
        self.assertEqual(self.reply(), "Updated fastcrw_api_key: configured")


if __name__ == "__main__":
    unittest.main()
