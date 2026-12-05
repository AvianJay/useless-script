import sys
import unittest
from pathlib import Path


DISCORD_DIR = Path(__file__).resolve().parents[1]
if str(DISCORD_DIR) not in sys.path:
    sys.path.insert(0, str(DISCORD_DIR))

from UtilCommands import parse_changelog, version as BOT_VERSION


SOURCE_LOCALE = "zh-TW"
TRANSLATED_LOCALES = ("en", "ja")


def _version_key(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in value.split("."))


def _versions(locale: str) -> list[str]:
    return [entry["version"] for entry in parse_changelog(locale=locale)]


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


if __name__ == "__main__":
    unittest.main()
