"""Regression cases for the follow-up review items; local fixtures only."""

import json
from pathlib import Path
import sqlite3
import tempfile
import tomllib
from types import SimpleNamespace
import unittest
from org_context import __version__, cli
from org_context.discovery import call as discovery_call, snapshot
from org_context.inventory_context import Context
from org_context.mcp_server import Session
from org_context.reference import load_demo

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = """jobs:
  test:
    steps:
      - uses: actions/checkout@v4
      - uses: "actions/setup-python@v5"
      - uses: 'actions/cache@v4' # pinned
      - uses: ${{ matrix.action }}
      - uses: "${{ matrix.other }}"
      - uses: "unterminated@v1
      - uses: ./local-action
"""


def request(name, args, rid=3):
    return {
        "jsonrpc": "2.0",
        "id": rid,
        "method": "tools/call",
        "params": {"name": name, "arguments": args},
    }


def initialize(session):
    session.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "t", "version": "1"},
            },
        }
    )
    session.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
    return session


class FollowupCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "service"
        self.repo.mkdir()
        self.path = self.root / "inventory.sqlite"
        self.db = cli.connect(self.path)
        self.addCleanup(self.db.close)

    def write(self, name, text):
        p = self.repo / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    unittest.main()


class PartialInventoryTests(FollowupCase):
    def test_reference_database_with_projects_only_is_explicit_not_opaque(self):
        fixture = {
            "project_id": "synthetic-test",
            "synthetic": True,
            "claims": [
                {
                    "id": "privacy",
                    "statement": "Synthetic only",
                    "adaptation": "Check fields",
                    "source_path": "sample.txt",
                    "source_text": "allowlist",
                }
            ],
            "unknowns": ["Not live"],
        }
        fixture_path = self.root / "fixture.json"
        fixture_path.write_text(json.dumps(fixture))
        partial = self.root / "partial.sqlite"
        load_demo(partial, fixture_path)
        db = sqlite3.connect(partial)
        pid = "a" * 64
        db.execute(
            "CREATE TABLE projects(id TEXT PRIMARY KEY,name TEXT,root TEXT UNIQUE,commit_sha TEXT,scanned_at TEXT)"
        )
        db.execute(
            "INSERT INTO projects VALUES(?,?,?,?,?)",
            (pid, "legacy", "/fixture/legacy", None, "old-time"),
        )
        db.commit()
        db.close()
        before = partial.read_bytes()
        context = Context(partial)
        self.addCleanup(context.close)
        card = context.call("project_card", {"project_id": pid})
        self.assertEqual(
            (card["status"], card["evidence"], card["dependencies"]), ("ok", [], [])
        )
        self.assertTrue(
            any(
                "evidence, dependencies missing" in x and "rescan required" in x
                for x in card["unknowns"]
            )
        )
        self.assertEqual(
            context.call("project_card", {"project_id": "synthetic-test"})["status"],
            "ok",
        )
        self.assertEqual(before, partial.read_bytes())


class SavepointTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE t(v)")
        self.db.commit()

    def test_exception_rolls_back_partial_work_and_closes_savepoint(self):
        with self.assertRaises(RuntimeError):
            with snapshot(self.db):
                self.db.execute("INSERT INTO t VALUES(1)")
                raise RuntimeError("failure")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM t").fetchone()[0], 0)
        self.assertFalse(self.db.in_transaction)

    def test_success_still_releases_without_open_transaction(self):
        with snapshot(self.db):
            self.db.execute("INSERT INTO t VALUES(1)")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM t").fetchone()[0], 1)
        self.assertFalse(self.db.in_transaction)


class VersionAndShowTests(FollowupCase):
    def test_server_version_matches_package_and_metadata(self):
        meta = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        # One source of truth: pyproject reads the version from the package attribute.
        self.assertIn("version", meta["project"]["dynamic"])
        self.assertEqual(
            meta["tool"]["setuptools"]["dynamic"]["version"],
            {"attr": "org_context.__version__"},
        )
        self.write("requirements.txt", "requests\n")
        cli.scan(self.db, self.repo)
        self.db.close()
        context = Context(self.path)
        self.addCleanup(context.close)
        response = Session(context).handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "t", "version": "1"},
                },
            }
        )
        self.assertEqual(response["result"]["serverInfo"]["version"], __version__)

    def test_show_includes_scan_coverage_for_current_and_empty_snapshots(self):
        self.write("requirements.txt", "requests\n")
        result = cli.scan(self.db, self.repo)
        self.assertEqual(
            cli.show(self.db, result["project_id"])["scan_coverage"], result["coverage"]
        )
        with self.db:
            self.db.execute("DELETE FROM scan_coverage")
        self.assertIsNone(cli.show(self.db, result["project_id"])["scan_coverage"])
