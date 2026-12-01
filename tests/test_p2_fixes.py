"""Regression tests for the P2 code-review findings."""

import json
from pathlib import Path
import tempfile
import unittest
from org_context import cli, validation


class PluginManifestCapTests(unittest.TestCase):
    def test_plugin_json_fields_are_capped(self):
        with tempfile.TemporaryDirectory() as t:
            repo = Path(t) / "svc"
            (repo / ".claude-plugin").mkdir(parents=True)
            doc = {
                "name": "n" * 5000,
                "version": "1",
                "description": "d" * 5000,
                "plugins": [{"name": f"p{i}"} for i in range(500)],
            }
            (repo / ".claude-plugin" / "plugin.json").write_text(json.dumps(doc))
            db = cli.connect(":memory:")
            cli.scan(db, repo)
            row = db.execute(
                "SELECT content FROM evidence WHERE kind='plugin_manifest'"
            ).fetchone()
            summary = json.loads(row[0])
        self.assertEqual(len(summary["name"]), cli.MAX_MANIFEST_TEXT)
        self.assertEqual(len(summary["description"]), cli.MAX_MANIFEST_TEXT)
        self.assertEqual(len(summary["plugin_names"]), cli.MAX_PLUGIN_NAMES)


class ValidationModuleTests(unittest.TestCase):
    def test_public_helpers(self):
        self.assertEqual(
            validation.validate_relpath("a/b.py", "p", ValueError), "a/b.py"
        )
        with self.assertRaises(ValueError):
            validation.validate_relpath("../x", "p", ValueError)
        self.assertTrue(validation.CAP_ID.fullmatch("my-cap.1"))
        self.assertIsNone(validation.CAP_ID.fullmatch("Bad"))

    def test_skill_frontmatter_uses_no_private_symbols_from_capabilities(self):
        src = (Path(validation.__file__).parent / "skill_frontmatter.py").read_text()
        self.assertNotIn("from .capabilities import _", src)


if __name__ == "__main__":
    unittest.main()
