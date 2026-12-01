"""Regression tests for the P2 code-review findings."""

import json
import tempfile
import unittest
from pathlib import Path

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


class BundledTemplateTests(unittest.TestCase):
    def test_template_is_packaged_and_printable(self):
        import contextlib
        import io

        from org_context import retrieval_eval

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(retrieval_eval.main(["--print-template"]), 0)
        self.assertIsInstance(json.loads(out.getvalue()), dict)
        self.assertEqual(out.getvalue(), retrieval_eval.template_text())

    def test_wheel_declares_the_template_as_package_data(self):
        import tomllib

        meta = tomllib.loads(
            (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(
                encoding="utf-8"
            )
        )
        self.assertIn(
            "data/*.json", meta["tool"]["setuptools"]["package-data"]["org_context"]
        )


if __name__ == "__main__":
    unittest.main()


class LimitsAreSharedTests(unittest.TestCase):
    def test_no_module_spells_a_shared_cap_as_a_literal(self):
        src = Path(validation.__file__).parent
        literals = ("1000000", "100000")
        for name in (
            "evidence_pages.py",
            "capabilities.py",
            "discovery.py",
            "inventory_context.py",
        ):
            text = (src / name).read_text(encoding="utf-8")
            for lit in literals:
                self.assertNotIn(
                    lit, text, f"{name} still hard-codes {lit}; use org_context.limits"
                )

    def test_error_messages_name_the_shared_caps(self):
        from org_context import evidence_pages, limits

        with self.assertRaisesRegex(ValueError, str(limits.MAX_EVIDENCE_OFFSET)):
            evidence_pages.read_evidence(
                None,
                {
                    "project_id": "0" * 64,
                    "evidence_id": "0" * 64,
                    "offset": limits.MAX_EVIDENCE_OFFSET + 1,
                },
            )
