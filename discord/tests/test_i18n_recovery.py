"""Regression cases for catalog reload, offline tooling and document indexing."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import doc_markdown
import i18n
from tools.i18n import extract, lint, migrate_commands


class CatalogRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name, value in (
            ("LOCALES_DIR", self.root),
            ("_catalogs", {}),
            ("_resolved", {}),
            ("_loaded", False),
            ("_dir_signature", None),
        ):
            self.enterContext(patch.object(i18n, name, value))
        self.zh = self.root / "zh-TW.json"
        self.zh.write_text('{"greeting":"hello-zh"}', encoding="utf-8-sig")
        self.en = self.root / "en.json"
        self.en.write_text('{"greeting":"hello-en"}', encoding="utf-8")

    def test_lint_does_not_import_or_create_database(self):
        # A fresh interpreter catches import-time initialization, even if another
        # test in this process already imported the application's database.
        code = """
import sys
sys.path.insert(0, sys.argv[1])
sys.modules['database'] = None
from tools.i18n import lint
report = lint.Report()
lint.check_catalogs(report)
assert not report.errors
"""
        subprocess.run([sys.executable, "-I", "-B", "-c", code, str(ROOT)],
                       cwd=self.root, capture_output=True, timeout=30, check=True)
        self.assertFalse((self.root / "data.db").exists())

    def test_broken_reload_keeps_all_old_languages_and_reports_failure_to_lint(self):
        counts = i18n.reload_catalogs()
        self.assertEqual(i18n.t("greeting", locale="en"), "hello-en")
        self.zh.write_text('{"greeting":"updated"}', encoding="utf-8")
        for broken in ('{', '[]', '{"greeting": 3}'):
            with self.subTest(broken=broken):
                self.en.write_text(broken, encoding="utf-8")
                with self.assertLogs("i18n", level="ERROR"):
                    self.assertEqual(i18n.reload_catalogs(), counts)
                self.assertEqual(i18n.lookup("greeting", "zh-TW"), "hello-zh")
                self.assertEqual(i18n.lookup("greeting", "en"), "hello-en")
                report = lint.Report()
                lint.check_catalogs(report)
                self.assertIn("en.json", report.errors[0])
        self.en.write_text('{"greeting":"fixed"}', encoding="utf-8")
        i18n.reload_catalogs()
        self.assertEqual(i18n.t("greeting", locale="en"), "fixed")
        self.assertEqual(i18n.lookup("greeting", "zh-TW"), "updated")

    def test_missing_language_is_not_an_improvement(self):
        i18n.reload_catalogs()
        self.en.unlink()
        with self.assertLogs("i18n", level="ERROR"):
            i18n.reload_catalogs()
        self.assertEqual(i18n.lookup("greeting", "en"), "hello-en")
        ratchet = self.root / ".coverage.json"
        before = '{"en":0,"ja":3}'
        ratchet.write_text(before, encoding="utf-8")
        report = lint.Report()
        with patch.object(lint, "RATCHET_FILE", ratchet):
            lint.check_ratchet(report, {"ja": 0}, update=False)
        self.assertIn("missing locale: en", report.errors[0])
        self.assertEqual(ratchet.read_text(encoding="utf-8"), before)

    def test_placeholder_names_follow_format_fields_not_literal_braces(self):
        report = lint.Report()
        text = "{{literal}} {value!r:>{width}} {0:.2f} {1.name!r} {}"
        self.assertEqual(lint._placeholder_names(text, report, "fixture"), {"value", "width"})
        self.assertEqual(len(report.errors), 3)
        self.assertTrue(all("positional-placeholder" in error for error in report.errors))

    def test_each_plural_variant_requires_its_own_substitutions(self):
        self.zh.write_text('{"item":"{name} {count}"}', encoding="utf-8")
        self.en.write_text('{"item":{"one":"one","other":"{name} {count}"}}', encoding="utf-8")
        report = lint.Report()
        lint.check_catalogs(report)
        self.assertEqual(len(report.errors), 1)
        self.assertIn("en:item.one", report.errors[0])
        self.assertIn("name", report.errors[0])


class TranslationToolTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.module = self.root / "Example.py"

    def test_runtime_keys_check_both_conditional_branches_and_delayed_fields(self):
        self.module.write_text(
            'import i18n\nfrom i18n import t as tr\n'
            'tr("ok" if enabled else "missing.toggle")\n'
            'i18n.K("missing.label")\n'
            'tr("items")\n'
            'i18n.tn("items", n)\ntr("items", **params)\n'
            'tr("optional", default="fallback")\ntr(dynamic_key)\n',
            encoding="utf-8",
        )
        catalogs = {"zh-TW": {"ok": "ok", "items": "項目"},
                    "en": {"items": {"one": "item", "other": "items"}}}
        report = lint.Report()
        with patch.object(lint, "ROOT", self.root), patch.object(i18n, "_catalogs", catalogs):
            lint.check_source_references(report)
        self.assertEqual(len(report.errors), 3, report.errors)
        for issue in ("missing.toggle", "missing.label", "missing count"):
            self.assertTrue(any(issue in error for error in report.errors), issue)

    def test_ui_keys_must_be_resolved_at_instance_creation_not_module_import(self):
        self.module.write_text(
            'import i18n\nfrom i18n import t\n'
            'class Eager(i18n.I18nModal, title=i18n.K("ok")):\n'
            '    field = discord.ui.TextInput(label=t("ok"))\n'
            'class Plain(discord.ui.View):\n'
            '    @discord.ui.button(label=i18n.K("ok"))\n'
            '    async def click(self): pass\n'
            'class Good(i18n.I18nView):\n'
            '    @discord.ui.button(label=i18n.K("ok"))\n'
            '    async def click(self):\n'
            '        class Local(discord.ui.Modal, title=t("ok")): pass\n',
            encoding="utf-8",
        )
        report = lint.Report()
        with patch.object(lint, "ROOT", self.root), patch.object(i18n, "_catalogs", {"zh-TW": {"ok": "ok"}}):
            lint.check_source_references(report)
        self.assertEqual(len(report.errors), 2, report.errors)
        self.assertTrue(all("[ui-locale]" in error for error in report.errors))

    def test_skip_regions_are_identical_in_extraction_and_lint(self):
        self.module.write_text(
            '# i18n: skip-start\nprint("測試")\nprint(f"顯示 {x}")\n'
            '# i18n: skip-end\nprint("省略")  # i18n: skip\nprint("保留")\n',
            encoding="utf-8",
        )
        self.assertEqual([row["line"] for row in extract.scan_file(self.module)], [6])
        migrated = self.root / ".migrated"
        migrated.write_text("Example\n", encoding="utf-8")
        report = lint.Report()
        with patch.object(lint, "MIGRATED_FILE", migrated), patch.object(lint, "ROOT", self.root):
            lint.check_hardcoded(report)
        self.assertEqual(len(report.errors), 1)
        self.assertIn("Example.py:6", report.errors[0])

    def test_slug_collisions_abort_extraction_and_rewrite_before_any_write(self):
        original = (
            '@app_commands.command(name="foo-bar", description="first")\nasync def a(): pass\n'
            '@app_commands.command(name="foo_bar", description="second")\nasync def b(): pass\n'
        )
        self.module.write_text(original, encoding="utf-8")
        scanner = migrate_commands.ModuleScanner(self.module)
        scanner.scan()
        with (
            patch.object(migrate_commands, "_load_translations", return_value={}),
            patch.object(migrate_commands, "EN_COMMANDS", self.root / "en.json"),
            patch.object(migrate_commands, "ZH_COMMANDS", self.root / "zh.json"),
        ):
            for action in (migrate_commands.do_extract, migrate_commands.do_rewrite):
                with self.assertRaisesRegex(ValueError, r"foo_bar.name: Example.py:1 and Example.py:3"):
                    action([scanner])
        self.assertEqual(self.module.read_text(encoding="utf-8"), original)
        self.assertFalse(list(self.root.glob("*.json")))

    def test_migration_cannot_reuse_an_explicit_key(self):
        self.module.write_text(
            '@app_commands.command(name="foo-bar")\nasync def a(): pass\n'
            '@app_commands.command(name=app_commands.locale_str("foo_bar", '
            'i18n_key="cmd.example.foo_bar.name"))\nasync def b(): pass\n', encoding="utf-8")
        scanner = migrate_commands.ModuleScanner(self.module)
        scanner.scan()
        with self.assertRaisesRegex(ValueError, "cmd.example.foo_bar.name"):
            migrate_commands._check_unique_keys([scanner])


class DocumentRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.docs = self.root / "docs"
        self.enterContext(patch.object(doc_markdown, "_docs_site_cache", {}))
        for locale in ("zh-TW", "en"):
            directory = self.docs / locale
            (directory / "sections").mkdir(parents=True)
            (directory / "sections" / "intro.md").write_text(f"# {locale}", encoding="utf-8")
            manifest = {"groups": [{"title": "guides", "items": [{"id": "intro"}]}]}
            (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8-sig")

    def test_bom_manifest_and_failed_reload(self):
        report = lint.Report()
        with patch.object(lint, "ROOT", self.root):
            lint.check_manifest_parity(report)
        self.assertFalse(report.errors)
        original = doc_markdown.load_docs_site(self.docs, "en")
        self.assertIn("en", original[1][0]["html"])
        (self.docs / "en" / "manifest.json").write_text("{", encoding="utf-8")
        with self.assertLogs("doc_markdown", level="WARNING"):
            self.assertEqual(doc_markdown.load_docs_site(self.docs, "en"), original)

    def test_broken_manifest_on_first_load_falls_back_to_source(self):
        (self.docs / "en" / "manifest.json").write_text("[]", encoding="utf-8")
        with self.assertLogs("doc_markdown", level="WARNING"):
            _, sections = doc_markdown.load_docs_site(self.docs, "en")
        self.assertFalse(sections[0]["translated"])
        self.assertIn("zh-TW", sections[0]["html"])
        self.assertTrue(doc_markdown.load_docs_site(self.docs)[1][0]["translated"])

    def test_fences_do_not_split_sections_and_untitled_text_is_searchable(self):
        index = doc_markdown.extract_markdown_search_entries
        for fence in ("```", "~~~~"):
            text = f"# Page\n## One\n{fence}python\n# comment\nx = 1\n{fence}\nAfter\n## Two\nEnd"
            entries = index(text, "docs/demo.md")
            self.assertEqual([e["title"] for e in entries], ["Page", "Page / One", "Page / Two"])
            self.assertIn("x = 1 After", entries[1]["text"])
        entries = index("intro only", "docs/demo.md")
        self.assertEqual((entries[0]["title"], entries[0]["text"]), ("demo", "intro only"))
