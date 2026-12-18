"""Regression tests for declarations parsers dropped without a stored row or a counted note.

Each case is an input form a parser saw and lost silently (issues #65-#69); the generators in
tests/test_no_silent_drop.py cover their sibling forms. Synthetic inputs only.
"""

import json
import pathlib
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

from org_context import ci_surface, cli, extension_manifest, skill_frontmatter


class ScanCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "svc"
        self.repo.mkdir()
        self.db = cli.connect(":memory:")
        self.addCleanup(self.db.close)

    def write(self, name, text):
        p = self.repo / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def omitted(self, result, path):
        return {
            x["reason"]: x["count"]
            for x in result["coverage"]["omitted_declarations"]
            if x["path"] == path
        }


class PluginManifestTests(ScanCase):
    """#65: wrong-typed plugin.json fields and unreadable plugins[] entries are counted."""

    def test_wrong_typed_plugin_fields_are_counted(self):
        path = ".claude-plugin/plugin.json"
        self.write(
            path,
            json.dumps({"name": "demo-kit", "version": 1, "description": ["x"]}),
        )
        result = cli.scan(self.db, self.repo)
        self.assertEqual(self.omitted(result, path), {"field_wrong_type": 2})

    def test_nameless_and_non_object_marketplace_entries_are_counted(self):
        path = ".claude-plugin/marketplace.json"
        plugins = [{"name": "ok"}, "bare", {"name": 7}, {"source": "./x"}, None]
        self.write(path, json.dumps({"name": "market", "plugins": plugins}))
        result = cli.scan(self.db, self.repo)
        self.assertEqual(self.omitted(result, path), {"plugin_entry_unreadable": 4})

    def test_marketplace_plugin_source_with_wrong_typed_fields_is_counted(self):
        self.write(
            ".claude-plugin/marketplace.json",
            json.dumps({"name": "m", "plugins": [{"name": "p", "source": "./p"}]}),
        )
        self.write(
            "p/.claude-plugin/plugin.json", json.dumps({"name": "p", "version": 2})
        )
        result = cli.scan(self.db, self.repo)
        self.assertEqual(
            self.omitted(result, "p/.claude-plugin/plugin.json"),
            {"field_wrong_type": 1},
        )


class WorkflowActionTests(unittest.TestCase):
    """#66: flow-style and quoted-key `uses` steps are listed or counted."""

    def test_quoted_key_and_flow_style_uses_are_not_lost(self):
        text = "\n".join(
            [
                "on: push",
                "jobs:",
                "  t:",
                "    steps:",
                "      - uses: actions/cache@v4",
                '      - "uses": actions/checkout@v4',
                "      - 'uses' : actions/setup-node@v4",
                "      - {uses: actions/setup-python@v5}",
                "      - {name: x, uses: actions/upload-artifact@v4}",
                "      - uses : ./local",
            ]
        )
        notes = Counter()
        actions = cli.workflow_actions(text, notes)
        self.assertEqual(
            actions,
            [
                "actions/cache@v4",
                "actions/checkout@v4",
                "actions/setup-node@v4",
                "./local",
            ],
        )
        self.assertEqual(notes, Counter({"unsupported_expression": 2}))


class CiSurfaceUnterminatedTests(ScanCase):
    """#67: an unterminated quoted or flow scalar is counted, not lost."""

    TEXT = 'on: push\njobs:\n  a:\n    steps:\n    - name: "oops\n  b:\n    steps:\n    - name: later\n'

    def test_extract_counts_the_unterminated_scalar(self):
        out = ci_surface.extract(self.TEXT, "github")
        self.assertEqual(out["unterminated_scalar"], 1)
        closed = ci_surface.extract(self.TEXT.replace('"oops', '"oops"'), "github")
        self.assertEqual(closed["unterminated_scalar"], 0)

    def test_unterminated_flow_item_is_counted(self):
        text = "on: push\njobs:\n  a:\n    steps:\n    - [oops\n  b:\n    runs-on: x\n"
        self.assertEqual(ci_surface.extract(text, "github")["unterminated_scalar"], 1)

    def test_the_note_reaches_the_scan_coverage(self):
        path = ".github/workflows/ci.yml"
        self.write(path, self.TEXT)
        result = cli.scan(self.db, self.repo)
        self.assertEqual(
            self.omitted(result, path), {"ci_surface_unterminated_scalar": 1}
        )
        self.write("azure-pipelines.yml", "steps:\n- script: 'oops\n- script: b\n")
        result = cli.scan(self.db, self.repo)
        self.assertEqual(
            self.omitted(result, "azure-pipelines.yml"),
            {"ci_surface_unterminated_scalar": 1},
        )


def _reversed_glob(self, pattern):
    return iter(sorted(_ORIGINAL_GLOB(self, pattern), reverse=True))


_ORIGINAL_GLOB = pathlib.Path.glob


class CandidateCutOrderTests(unittest.TestCase):
    """#68: the candidate cut keeps the first paths in sorted order and counts the rest."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def collect_both_orders(self, collect):
        forward = collect()
        with mock.patch.object(pathlib.Path, "glob", _reversed_glob):
            backward = collect()
        return forward, backward

    def test_extension_manifests_cut_is_order_independent_and_counted(self):
        count = extension_manifest.MAX_CANDIDATES + 44
        for i in range(count):
            d = self.root / f"e{i:03d}"
            d.mkdir()
            (d / "manifest.json").write_text(
                json.dumps(
                    {"manifest_version": 3, "name": f"Ext {i}", "description": "d"}
                ),
                encoding="utf-8",
            )
        forward, backward = self.collect_both_orders(
            lambda: extension_manifest.collect(self.root, set(), cli.safe)
        )
        expected = [
            f"e{i:03d}/manifest.json" for i in range(extension_manifest.MAX_FILES)
        ]
        for decls, cov in (forward, backward):
            self.assertEqual([d["path"] for d in decls], expected)
            self.assertEqual(cov["skipped_by_reason"]["candidate_limit"], 44)
            self.assertTrue(cov["truncated"])
        self.assertEqual(forward[1], backward[1])

    def test_library_skill_cut_is_order_independent_and_counted(self):
        count = skill_frontmatter.MAX_SKILL_CANDIDATES + 10
        for i in range(count):
            d = self.root / "skills" / f"s{i:03d}"
            d.mkdir(parents=True)
            (d / "SKILL.md").write_text(
                f"---\nname: s{i:03d}\ndescription: d\n---\n", encoding="utf-8"
            )
        forward, backward = self.collect_both_orders(
            lambda: skill_frontmatter.collect_skill_declarations(
                self.root, set(), cli.safe
            )
        )
        for decls, cov in (forward, backward):
            self.assertEqual(decls[0]["path"], "skills/s000/SKILL.md")
            self.assertEqual(cov["skipped_by_reason"]["candidate_limit"], 10)
        self.assertEqual(forward[1], backward[1])


class PyprojectCommentEntryTests(unittest.TestCase):
    """#69: a pyproject entry starting with '#' (or empty) is an unsupported_expression."""

    def test_comment_and_blank_entries_are_counted(self):
        text = "[project]\nname='x'\ndependencies = ['a>=1', '#note', 'b', '  ']\n"
        rows, notes, _ = cli.parse_with_notes("pyproject.toml", text)
        self.assertEqual([r[1] for r in rows], ["a", "b"])
        self.assertEqual(notes, Counter({"unsupported_expression": 2}))

    def test_requirements_comments_and_blank_lines_stay_uncounted(self):
        rows, notes, _ = cli.parse_with_notes(
            "requirements.txt", "# heading\n\na\n   \n"
        )
        self.assertEqual([r[1] for r in rows], ["a"])
        self.assertEqual(sum(notes.values()), 0)


if __name__ == "__main__":
    unittest.main()
