"""inventory_status: what an inventory holds and which scans predate a feature. Synthetic fixtures."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from org_context import DEPENDENCY_SCHEMA_VERSION, cli, wiki_fix
from org_context.inventory_context import Context
from org_context.inventory_status import FEATURE_FIELDS, status
from org_context.mcp_server import Session

PAGE = """---
title: Record batching
page_type: capability
summary: Splits records into fixed-size batches.
tags: [batching]
claims:
  - id: size
    kind: implements
    statement: The batch size is set at the top.
    anchors:
      - path: src/batch.py
        lines: [1, 1]
---

## Facts

- Size [claim:size].
"""


class StatusTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.path = self.base / "inventory.sqlite"

    def write(self, relative, text):
        p = self.base / relative
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def scan(self, *names):
        db = cli.connect(self.path)
        try:
            return [cli.scan(db, self.base / n)["project_id"] for n in names]
        finally:
            db.close()

    def status(self, **args):
        context = Context(self.path)
        self.addCleanup(context.close)
        return status(context, args)

    def test_empty_inventory_is_not_ready(self):
        cli.connect(self.path).close()
        out = self.status()
        self.assertFalse(out["ready"])
        self.assertEqual(out["totals"]["projects"], 0)
        self.assertEqual(out["projects"], [])

    def test_db_file_names_the_database_not_its_path(self):
        """Identity guard: db_file is the basename, not the full path (never the full path)."""
        nested = self.base / "nested" / "pilot.sqlite"
        nested.parent.mkdir(parents=True)
        self.write("api/requirements.txt", "requests==2.0\n")
        db = cli.connect(nested)
        try:
            cli.scan(db, self.base / "api")
        finally:
            db.close()
        context = Context(nested)
        self.addCleanup(context.close)
        out = status(context, {})
        self.assertEqual(out["db_file"], "pilot.sqlite")
        self.assertNotIn("/", out["db_file"])
        self.assertNotIn("\\", out["db_file"])

    def test_db_file_present_when_there_is_no_projects_table(self):
        """The early-return path (no `projects` table at all) also reports db_file."""
        nested = self.base / "nested" / "pilot.sqlite"
        nested.parent.mkdir(parents=True)
        db = sqlite3.connect(nested)
        self.addCleanup(db.close)
        ctx = SimpleNamespace(db=db, tables=set(), db_path=nested)
        out = status(ctx, {})
        self.assertFalse(out["ready"])
        self.assertEqual(out["db_file"], "pilot.sqlite")

    def test_fresh_scans_need_nothing_and_report_the_wiki(self):
        self.write("api/requirements.txt", "requests==2.0\n")
        self.write("lib/src/batch.py", "SIZE = 50\n")
        self.write("lib/.org-context/wiki/capabilities/record-batching.md", PAGE)
        self.assertTrue(wiki_fix.fix(self.base / "lib", head="unknown")["ok"])
        api, lib = self.scan("api", "lib")
        out = self.status()
        self.assertTrue(out["ready"])
        self.assertEqual(
            out["totals"],
            {
                "projects": 2,
                "dependency_declarations": 1,
                "capabilities": 0,
                "wiki_pages": 1,
            },
        )
        by_id = {p["project_id"]: p for p in out["projects"]}
        self.assertEqual(by_id[api]["rescan_recommended"], [])
        self.assertIsNone(by_id[api]["wiki"])
        self.assertEqual(
            by_id[lib]["wiki"],
            {
                "pages": 1,
                "claims": {"current": 1, "stale": 0, "missing": 0, "unchecked": 0},
            },
        )
        self.assertIn("scanned by this version", out["next_step"])

    def test_older_scans_name_what_a_rescan_adds(self):
        self.write("api/requirements.txt", "requests==2.0\n")
        (pid,) = self.scan("api")
        db = sqlite3.connect(self.path)
        payload = json.loads(
            db.execute("SELECT payload FROM scan_coverage").fetchone()[0]
        )
        for field, _ in FEATURE_FIELDS[2:]:
            del payload[field]
        payload["dependency_schema_version"] = 0
        db.execute("UPDATE scan_coverage SET payload=?", (json.dumps(payload),))
        db.commit()
        db.close()
        out = self.status()
        reasons = out["projects"][0]["rescan_recommended"]
        self.assertEqual(
            [r["missing"] for r in reasons],
            [
                f"dependency schema {DEPENDENCY_SCHEMA_VERSION} (scan has 0)",
                "plugin_manifests",
                "declared_package_names",
                "library_skill_files",
                "browser_extensions",
                "readme_path_references",
                "hooks",
                "mcp_servers",
                "project_summary",
                "ci_workflows",
                "npm_install_scripts_checked",
            ],
        )
        self.assertIn("provided_by", reasons[-9]["affects"])
        self.assertIn("load paths", reasons[-8]["affects"])
        self.assertIn("browser extensions", reasons[-7]["affects"])
        self.assertIn("missing files", reasons[-6]["affects"])
        self.assertIn("hooks", reasons[-5]["affects"])
        self.assertIn("MCP server", reasons[-4]["affects"])
        self.assertIn("README and package descriptions", reasons[-3]["affects"])
        self.assertIn("CI workflows", reasons[-2]["affects"])
        self.assertIn("npm install-time scripts", reasons[-1]["affects"])
        self.assertIn("Rescan api", out["next_step"])

    def test_legacy_database_without_coverage_or_wiki(self):
        db = sqlite3.connect(self.path)
        db.executescript(
            "CREATE TABLE projects(id TEXT,name TEXT,root TEXT,commit_sha TEXT,scanned_at TEXT);"
            "CREATE TABLE evidence(id TEXT); CREATE TABLE dependencies(project_id TEXT);"
            "INSERT INTO projects VALUES('a','old','/fixture','c','2026-01-01');"
        )
        db.commit()
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        ctx = SimpleNamespace(
            db=db,
            tables={"projects", "evidence", "dependencies"},
            db_path=self.path,
        )
        out = status(ctx, {})
        self.assertEqual(
            out["projects"][0]["rescan_recommended"][0]["missing"], "scan coverage"
        )
        self.assertIsNone(out["totals"]["capabilities"])
        self.assertIsNone(out["projects"][0]["wiki"])

    def test_paging_and_arguments(self):
        for n in range(3):
            self.write(f"p{n}/requirements.txt", "requests==2.0\n")
        self.scan("p0", "p1", "p2")
        first = self.status(limit=2)
        self.assertTrue(first["has_more"])
        rest = self.status(limit=2, offset=first["next_offset"])
        self.assertEqual(len(first["projects"]) + len(rest["projects"]), 3)
        self.assertFalse(rest["has_more"])
        for bad in ({"limit": 0}, {"project_id": "x"}, {"offset": -1}):
            with self.assertRaises(ValueError):
                self.status(**bad)

    def test_served_over_mcp_by_default(self):
        self.write("api/requirements.txt", "requests==2.0\n")
        self.scan("api")
        context = Context(self.path)
        self.addCleanup(context.close)
        session = Session(context)
        session.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "x",
                    "capabilities": {},
                    "clientInfo": {},
                },
            }
        )
        result = session.handle(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "inventory_status", "arguments": {}},
            }
        )["result"]
        self.assertFalse(result["isError"])
        self.assertTrue(json.loads(result["content"][0]["text"])["ready"])


if __name__ == "__main__":
    unittest.main()
