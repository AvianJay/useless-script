import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock


DISCORD_DIR = Path(__file__).resolve().parents[1]
if str(DISCORD_DIR) not in sys.path:
    sys.path.insert(0, str(DISCORD_DIR))

from UtilCommands import (
    CHANGELOG_EMBED_CHARS,
    ChangeLogView,
    changelog_github_url,
    parse_changelog,
    truncate_changelog_content,
    version as BOT_VERSION,
)


SOURCE_LOCALE = "zh-TW"
TRANSLATED_LOCALES = ("en", "ja")


def _version_key(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in value.split("."))


def _versions(locale: str) -> list[str]:
    return [entry["version"] for entry in parse_changelog(locale=locale)]


class ChangelogPaginationTests(unittest.IsolatedAsyncioTestCase):
    async def test_repeated_clicks_and_failed_edits_do_not_break_navigation(self):
        view = ChangeLogView([{"version": v, "content": "test"} for v in ("2", "1")])
        action = SimpleNamespace(response=SimpleNamespace(defer=AsyncMock()), edit_original_response=AsyncMock())
        await asyncio.gather(view.next_button.callback(action), view.next_button.callback(action))
        self.assertEqual(view.current_page, 1)
        action.edit_original_response.assert_awaited_once()
        action.edit_original_response.side_effect = RuntimeError("failed")
        with self.assertRaises(RuntimeError):
            await view.prev_button.callback(action)
        self.assertEqual(view.current_page, 1)
        self.assertTrue(view.next_button.disabled)
        action.edit_original_response.side_effect = None
        await asyncio.gather(view.prev_button.callback(action), view.prev_button.callback(action))
        self.assertEqual(view.current_page, 0)
        self.assertTrue(view.prev_button.disabled)


class ChangelogLocaleSyncTests(unittest.TestCase):
    def test_translations_match_the_newest_source_versions(self):
        source = _versions(SOURCE_LOCALE)
        self.assertTrue(source)
        for locale in TRANSLATED_LOCALES:
            with self.subTest(locale=locale):
                translated = _versions(locale)
                self.assertTrue(translated)
                # 翻譯版可以只保留較新的歷史，但不能漏掉中間的版本或順序不同
                self.assertEqual(translated, source[:len(translated)])

    def test_newest_entry_matches_the_bot_version(self):
        release, _, suffix = BOT_VERSION.partition("-")
        newest = _versions(SOURCE_LOCALE)[0]
        if suffix:
            # 開發版：這一版的更新日誌可能還沒開始寫，但不能超前程式碼的版本
            self.assertLessEqual(_version_key(newest), _version_key(release))
        else:
            self.assertEqual(newest, release)


class ChangelogEmbedTests(unittest.TestCase):
    MORE = "... [GitHub](https://example.invalid)"

    def test_every_version_fits_in_an_embed_description(self):
        for locale in (SOURCE_LOCALE, *TRANSLATED_LOCALES):
            for entry in parse_changelog(locale=locale):
                with self.subTest(locale=locale, version=entry["version"]):
                    shown = truncate_changelog_content(entry["content"], self.MORE)
                    self.assertLessEqual(len(shown), CHANGELOG_EMBED_CHARS)
                    if len(entry["content"]) > CHANGELOG_EMBED_CHARS:
                        self.assertTrue(shown.endswith(self.MORE))
                    else:
                        self.assertEqual(shown, entry["content"])

    def test_truncates_before_a_top_level_item(self):
        content = "\n".join(f"* item {i}\n  * {'x' * 30}" for i in range(10))
        shown = truncate_changelog_content(content, self.MORE, limit=200)
        kept, _, more = shown.partition("\n\n")
        self.assertLessEqual(len(shown), 200)
        self.assertEqual(more, self.MORE)
        self.assertTrue(content.startswith(kept))
        self.assertTrue(content[len(kept):].startswith("\n* item "))

    def test_github_url_matches_locale_file_and_version_anchor(self):
        self.assertEqual(
            changelog_github_url("0.25.0", locale=SOURCE_LOCALE),
            "https://github.com/AvianJay/useless-script/blob/main/discord/changelog.md#0250",
        )
        self.assertTrue(changelog_github_url("0.25.0", locale="en").endswith("/discord/changelog.en.md#0250"))
        self.assertTrue(changelog_github_url(locale="ja").endswith("/discord/changelog.ja.md"))


if __name__ == "__main__":
    unittest.main()
