"""What a project says it is (project_summary) and marketplace plugin sources. Synthetic fixtures."""

import json
import os
import tempfile
import unittest
from pathlib import Path

from org_context import cli, project_summary
from org_context.capabilities import find_capabilities
from org_context.inventory_context import Context

MARKER = "README_OPENING_SENTINEL_7c1d"
README = (
    "# 📄 Sample Ledger Bot\n"
    "[![build](https://x.invalid/b.svg)](https://x.invalid) ![logo](logo.png)\n\n"
    f"> A chat bot that answers ledger questions over Telegram. {MARKER}\n\n"
    "```sh\npip install secretcommand\n```\n"
    "| a | b |\n"
)


class ReadmeParsingTests(unittest.TestCase):
    def test_title_and_prose_skip_badges_images_code_and_tables(self):
        title, prose = project_summary.from_readme(README)
        self.assertEqual(title, "📄 Sample Ledger Bot")
        self.assertIn("answers ledger questions over Telegram", prose)
        self.assertNotIn("x.invalid", prose)
        self.assertNotIn("secretcommand", prose)
        self.assertNotIn("|", prose)

    def test_frontmatter_setext_heading_and_bound(self):
        text = "---\nlayout: x\n---\nLedger Tool\n===\n\n" + "word " * 500
        title, prose = project_summary.from_readme(text)
        self.assertEqual(title, "Ledger Tool")
        self.assertNotIn("layout", prose)
        self.assertLessEqual(len(prose), project_summary.MAX_PROSE)

    def test_only_a_top_level_heading_is_a_title(self):
        title, prose = project_summary.from_readme(
            "## Quick start\n\nRun the ledger tool.\n"
        )
        self.assertEqual((title, prose), ("", "Run the ledger tool."))

    def test_package_description(self):
        self.assertEqual(
            project_summary.package_description(
                "pyproject.toml",
                '[project]\nname="a"\ndescription="Parses PDF files"\n',
            ),
            "Parses PDF files",
        )
        self.assertEqual(
            project_summary.package_description(
                "package.json", json.dumps({"description": 3})
            ),
            "",
        )


class ScanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name).resolve()
        self.root = base / "ledger"
        self.root.mkdir()
        self.db_path = base / "inventory.sqlite"

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, rel, text):
        path = self.root.joinpath(*rel.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def scan(self, **kwargs):
        db = cli.connect(self.db_path)
        try:
            return cli.scan(db, self.root, **kwargs)
        finally:
            db.close()

    def find(self, query, **args):
        context = Context(self.db_path)
        try:
            return find_capabilities(context, {"query": query, **args})
        finally:
            context.close()

    def test_readme_is_not_indexed_without_the_opt_in(self):
        self.write("README.md", README)
        result = self.scan()
        self.assertFalse(result["coverage"]["project_summary"]["readme_opt_in"])
        self.assertEqual(self.find("telegram")["results"], [])
        self.assertNotIn(MARKER, json.dumps(self.find("ledger")))

    def test_opt_in_indexes_the_readme_opening(self):
        self.write("README.md", README)
        self.write(
            "pyproject.toml", '[project]\nname = "ledger"\ndescription = "Ledger Q&A"\n'
        )
        result = self.scan(readme_summary=True)
        self.assertEqual(result["coverage"]["project_summary"]["indexed"], 1)
        (row,) = self.find("telegram")["results"]
        self.assertEqual(
            (row["role"], row["capability_id"], row["declaration_source"]),
            ("project", "project-summary", "declared_project_summary"),
        )
        self.assertEqual(row["summary"], "📄 Sample Ledger Bot")
        self.assertIn("Ledger Q&A", row["responsibility"])
        self.assertEqual(
            [e["path"] for e in row["entrypoints"]], ["README.md", "pyproject.toml"]
        )

    def test_package_description_is_indexed_by_default(self):
        self.write("package.json", json.dumps({"name": "a", "description": "PDF tool"}))
        self.scan()
        (row,) = self.find("pdf")["results"]
        self.assertEqual(row["summary"], "PDF tool")

    def test_nothing_to_say_means_no_capability(self):
        self.write("requirements.txt", "requests\n")
        result = self.scan(readme_summary=True)
        self.assertEqual(result["coverage"]["project_summary"]["indexed"], 0)
        self.assertEqual(result["capability_count"], 0)

    def test_marketplace_source_plugin_is_indexed(self):
        self.write(
            ".claude-plugin/marketplace.json",
            json.dumps(
                {
                    "name": "m",
                    "plugins": [
                        {"name": "ledger-deck", "source": "./plugin"},
                        {"name": "outside", "source": "../elsewhere"},
                        {"name": "remote", "source": {"source": "github"}},
                        {"name": "gone", "source": "./missing"},
                    ],
                }
            ),
        )
        self.write(
            "plugin/.claude-plugin/plugin.json",
            json.dumps({"name": "ledger-deck", "description": "Builds ledger decks"}),
        )
        result = self.scan()
        found = self.find("ledger deck", role="plugin")["results"]
        self.assertEqual([r["capability_id"] for r in found], ["ledger-deck"])
        self.assertEqual(result["coverage"]["plugin_manifests"]["indexed"], 1)
        skipped = {s["path"]: s["reason"] for s in result["coverage"]["skipped"]}
        self.assertEqual(
            skipped.get("../elsewhere/.claude-plugin/plugin.json"),
            "marketplace_source_not_local",
        )
        self.assertNotIn("missing/.claude-plugin/plugin.json", skipped)

    @unittest.skipIf(os.name == "nt", "symlinks need privileges on Windows")
    def test_marketplace_source_symlink_is_not_followed(self):
        outside = Path(self.tmp.name).resolve() / "outside"
        (outside / ".claude-plugin").mkdir(parents=True)
        (outside / ".claude-plugin" / "plugin.json").write_text(
            json.dumps({"name": "leak", "description": "outside the root"}),
            encoding="utf-8",
        )
        (self.root / "plugin").symlink_to(outside, target_is_directory=True)
        self.write(
            ".claude-plugin/marketplace.json",
            json.dumps({"plugins": [{"name": "leak", "source": "./plugin"}]}),
        )
        self.scan()
        self.assertEqual(self.find("leak")["results"], [])


if __name__ == "__main__":
    unittest.main()
