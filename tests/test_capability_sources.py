"""One table of capability sources (org_context/capability_sources.py), checked against the code.

Adding a source used to mean editing eight places by hand; a missed one surfaced as a wrong
declaration_source or a stale count, found by review. Every check here fails when a source is added
to the scan but not to the table, or to the table but not to the docs, contract or status.
Fixture names are synthetic.
"""

import json
import tempfile
import unittest
from pathlib import Path

from org_context import (
    capability_sources,
    cli,
    extension_manifest,
    inventory_context,
    skill_frontmatter,
)
from org_context.capabilities import find_capabilities
from org_context.inventory_context import Context
from org_context.inventory_status import FEATURE_FIELDS

REPO = Path(__file__).resolve().parents[1]
FIXTURE = {
    "org-context.manifest.json": json.dumps(
        {
            "schema_version": 1,
            "component": "sample",
            "role": "service",
            "capabilities": [
                {
                    "id": "zeta-service",
                    "summary": "zeta",
                    "responsibility": "zeta",
                    "entrypoints": [{"path": "README.md"}],
                }
            ],
        }
    ),
    "README.md": "# Zeta\n\nThe zeta sample project.\n",
    "skills/zeta-skill/SKILL.md": "---\nname: zeta-skill\ndescription: zeta\n---\n",
    ".claude-plugin/plugin.json": json.dumps(
        {"name": "zeta-plugin", "description": "zeta"}
    ),
    ".claude/settings.json": json.dumps(
        {
            "hooks": {
                "Stop": [{"hooks": [{"type": "command", "command": "python zeta.py"}]}]
            }
        }
    ),
    ".mcp.json": json.dumps(
        {"mcpServers": {"zeta": {"command": "npx", "args": ["-y", "zeta-mcp"]}}}
    ),
    ".github/workflows/zeta.yml": "name: zeta\non: push\njobs:\n  t:\n    steps:\n      - run: make\n",
    "ext/manifest.json": json.dumps(
        {"manifest_version": 3, "name": "Zeta Ext", "description": "zeta"}
    ),
}


class CapabilitySourcesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        root = base / "sample"
        for rel, text in FIXTURE.items():
            path = root.joinpath(*rel.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        cls.db_path = base / "inventory.sqlite"
        db = cli.connect(cls.db_path)
        try:
            cls.result = cli.scan(db, root, readme_summary=True)
        finally:
            db.close()
        cls.context = Context(cls.db_path)
        cls.found = find_capabilities(cls.context, {"query": "zeta"})["results"]

    @classmethod
    def tearDownClass(cls):
        cls.context.close()
        cls.tmp.cleanup()

    def test_every_source_the_scan_writes_is_in_the_table_and_back(self):
        kinds = {r["manifest_evidence"]["kind"] for r in self.found}
        self.assertEqual(kinds, set(capability_sources.EVIDENCE_KINDS))

    def test_results_report_the_tables_declaration_source_and_semantics(self):
        for r in self.found:
            source = capability_sources.BY_EVIDENCE_KIND[r["manifest_evidence"]["kind"]]
            self.assertEqual(r["declaration_source"], source.declaration_source)
            self.assertEqual(r["declaration_semantics"], source.semantics)

    def test_module_constants_match_the_table(self):
        by_source = {s.declaration_source: s for s in capability_sources.SOURCES}
        for declared, kind in (
            (skill_frontmatter.DECLARATION_SOURCE, skill_frontmatter.EVIDENCE_KIND),
            (
                skill_frontmatter.PLUGIN_DECLARATION_SOURCE,
                skill_frontmatter.PLUGIN_EVIDENCE_KIND,
            ),
            (extension_manifest.DECLARATION_SOURCE, extension_manifest.EVIDENCE_KIND),
        ):
            self.assertEqual(by_source[declared].evidence_kind, kind)

    def test_evidence_kind_enum_lists_every_source(self):
        self.assertLessEqual(
            set(capability_sources.EVIDENCE_KINDS),
            set(inventory_context.EVIDENCE_KINDS),
        )

    def test_coverage_keys_are_written_and_named_by_inventory_status(self):
        features = dict(FEATURE_FIELDS)
        for source in capability_sources.SOURCES:
            if source.coverage_key is None:
                continue
            self.assertIn(source.coverage_key, self.result["coverage"])
            self.assertEqual(features.get(source.coverage_key), source.rescan_affects)

    def test_docs_name_every_declaration_source_and_coverage_key(self):
        for doc in ("README.md", "docs/CAPABILITY_MANIFEST.md"):
            text = (REPO / doc).read_text(encoding="utf-8")
            for source in capability_sources.SOURCES:
                with self.subTest(doc=doc, source=source.declaration_source):
                    for name in (source.declaration_source, source.coverage_key):
                        if name:
                            self.assertTrue(name in text, f"{doc} does not name {name}")


if __name__ == "__main__":
    unittest.main()
