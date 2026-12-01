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


class FindProjectsPagingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "inventory.sqlite"
        db = sqlite3.connect(self.path)
        db.executescript(
            "CREATE TABLE projects(id TEXT,name TEXT,root TEXT,commit_sha TEXT,scanned_at TEXT); CREATE TABLE evidence(id TEXT,project_id TEXT,path TEXT,sha256 TEXT); CREATE TABLE dependencies(project_id TEXT,ecosystem TEXT,name TEXT,specification TEXT,scope TEXT,evidence_id TEXT);"
        )
        for i in range(60):
            pid = "%064x" % i
            eid = "%064x" % (1000 + i)
            db.execute(
                "INSERT INTO projects VALUES(?,?,?,?,?)",
                (pid, "p%d" % i, "/fixture/%d" % i, None, "2026-11-22"),
            )
            db.execute(
                "INSERT INTO evidence VALUES(?,?,?,?)",
                (eid, pid, "requirements.txt", "a" * 64),
            )
            db.execute(
                "INSERT INTO dependencies VALUES(?,?,?,?,?,?)",
                (pid, "python", "pydantic", ">=2", "runtime", eid),
            )
        db.commit()
        db.close()
        db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        self.addCleanup(db.close)
        self.ctx = SimpleNamespace(
            db=db, tables={"projects", "dependencies", "evidence"}
        )

    def search(self, **args):
        return discovery_call(
            self.ctx, "find_projects_using", {"technology": "pydantic", **args}
        )

    def test_default_first_page_is_unchanged_but_has_a_continuation(self):
        page = self.search()
        self.assertEqual(len(page["results"]), 50)
        self.assertTrue(page["truncated"])
        self.assertTrue(page["has_more"])
        self.assertEqual(page["next_offset"], 50)

    def test_pages_are_complete_ordered_and_non_overlapping(self):
        seen = []
        offset = 0
        while offset is not None:
            page = self.search(offset=offset, limit=7)
            seen += [x["project_id"] for x in page["results"]]
            offset = page["next_offset"]
        self.assertEqual(len(seen), 60)
        self.assertEqual(len(set(seen)), 60)
        self.assertEqual(seen, sorted(seen))
        last = self.search(offset=55)
        self.assertEqual(len(last["results"]), 5)
        self.assertFalse(last["has_more"])
        self.assertIsNone(last["next_offset"])

    def test_invalid_paging_is_rejected(self):
        for args in (
            {"limit": 0},
            {"limit": 51},
            {"offset": -1},
            {"offset": 100001},
            {"limit": True},
            {"offset": "0"},
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.search(**args)

    def test_schema_and_context_expose_the_same_contract(self):
        shared = self.ctx

        class Delegate(Context):
            def __init__(self):
                self.db = shared.db
                self.tables = shared.tables
                self.reference = None

        direct = Delegate().call(
            "find_projects_using", {"technology": "pydantic", "offset": 58, "limit": 5}
        )
        self.assertEqual((len(direct["results"]), direct["has_more"]), (2, False))
        session = initialize(Session(Delegate()))
        tool = next(
            t
            for t in session.handle(
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
            )["result"]["tools"]
            if t["name"] == "find_projects_using"
        )
        self.assertIn("offset", tool["inputSchema"]["properties"])
        self.assertIn("limit", tool["inputSchema"]["properties"])
        response = session.handle(
            request(
                "find_projects_using",
                {"technology": "pydantic", "offset": 50, "limit": 10},
            )
        )
        self.assertEqual(
            len(json.loads(response["result"]["content"][0]["text"])["results"]), 10
        )
