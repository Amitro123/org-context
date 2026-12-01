"""Regression tests for Review Round 3 findings R1-R4."""

import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
from unittest import TestCase
from unittest.mock import patch

from org_context import cli
from org_context.inventory_context import Context
from org_context.mcp_server import Session
from org_context.reference import load_demo
from org_context.workflow_refs import MAX_REFS, pipeline_metadata


def _init_session(ctx):
    session = Session(ctx)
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


def _call_tool(session, name, arguments, rid=2):
    return session.handle(
        {
            "jsonrpc": "2.0",
            "id": rid,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
    )["result"]


class EvidencePaginationTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "repo"
        self.root.mkdir()
        wf = self.root / ".github" / "workflows"
        wf.mkdir(parents=True)
        for i in range(21):
            (wf / f"{i:02}.yml").write_text("jobs: {}\n", encoding="utf-8")
        (self.root / "azure-pipelines.yml").write_text(
            "stages:\n- template: checks/eval.yaml@templates\n", encoding="utf-8"
        )
        (self.root / "README.md").write_text("README_BODY_SENTINEL", encoding="utf-8")
        self.db_path = Path(tmp.name) / "inventory.sqlite"
        db = cli.connect(self.db_path)
        try:
            self.pid = cli.scan(db, self.root)["project_id"]
        finally:
            db.close()
        self.ctx = Context(self.db_path)
        self.addCleanup(self.ctx.close)

    def test_mcp_evidence_pagination_and_filtering_beyond_card_limit(self):
        session = _init_session(self.ctx)
        # Verify tool schema exposes evidence paging/filter controls while keeping 5 default tools.
        tools = session.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})[
            "result"
        ]["tools"]
        self.assertEqual(len(tools), 6)
        card_tool = next(t for t in tools if t["name"] == "project_card")
        for prop in (
            "evidence_offset",
            "evidence_limit",
            "evidence_kind",
            "evidence_path",
        ):
            self.assertIn(prop, card_tool["inputSchema"]["properties"])

        # Page through all 23 evidence records via MCP.
        collected = []
        offset = 0
        rid = 10
        while offset is not None:
            res = _call_tool(
                session,
                "project_card",
                {
                    "project_id": self.pid,
                    "evidence_offset": offset,
                    "evidence_limit": 10,
                },
                rid=rid,
            )
            rid += 1
            self.assertFalse(res["isError"])
            raw_text = res["content"][0]["text"]
            self.assertNotIn("README_BODY_SENTINEL", raw_text)
            page = json.loads(raw_text)
            self.assertEqual(page["evidence_offset"], offset)
            self.assertEqual(page["evidence_limit"], 10)
            self.assertEqual(page["evidence_order"], "path, id")
            collected.extend(page["evidence"])
            offset = page["evidence_next_offset"]
            if offset is None:
                self.assertFalse(page["evidence_has_more"])
                self.assertFalse(page["evidence_truncated"])
            else:
                self.assertTrue(page["evidence_has_more"])
                self.assertTrue(page["evidence_truncated"])

        paths = [e["path"] for e in collected]
        self.assertEqual(len(paths), 23)
        self.assertEqual(len(set(paths)), 23)
        self.assertEqual(paths, sorted(paths))
        azure = next(e for e in collected if e["path"] == "azure-pipelines.yml")
        self.assertEqual(
            azure["workflow_declarations"]["references"],
            [{"kind": "template", "reference": "checks/eval.yaml@templates"}],
        )
        readme = next(e for e in collected if e["path"] == "README.md")
        self.assertTrue(readme["content_withheld"])
        self.assertIsNone(readme["content_excerpt"])

        # Direct filter by path / kind retrieves Azure metadata in one MCP call.
        filtered_res = _call_tool(
            session,
            "project_card",
            {
                "project_id": self.pid,
                "evidence_kind": "workflow",
                "evidence_path": "azure-pipelines.yml",
            },
            rid=rid,
        )
        self.assertFalse(filtered_res["isError"])
        filtered = json.loads(filtered_res["content"][0]["text"])
        self.assertEqual(
            [e["path"] for e in filtered["evidence"]], ["azure-pipelines.yml"]
        )
        self.assertFalse(filtered["evidence_has_more"])
        self.assertIsNone(filtered["evidence_next_offset"])
        self.assertEqual(
            filtered["evidence"][0]["workflow_declarations"]["references"],
            [{"kind": "template", "reference": "checks/eval.yaml@templates"}],
        )

    def test_evidence_pagination_validation_and_blueprint_rejection(self):
        session = _init_session(self.ctx)
        bad_calls = [
            {"project_id": self.pid, "evidence_offset": -1},
            {"project_id": self.pid, "evidence_offset": True},
            {"project_id": self.pid, "evidence_offset": 100001},
            {"project_id": self.pid, "evidence_limit": 0},
            {"project_id": self.pid, "evidence_limit": 21},
            {"project_id": self.pid, "evidence_limit": False},
            {"project_id": self.pid, "evidence_kind": "secret"},
            {"project_id": self.pid, "evidence_path": ""},
            {"project_id": self.pid, "evidence_path": "x" * 257},
            {"project_id": self.pid, "include_content": True},
        ]
        for idx, args in enumerate(bad_calls, start=20):
            with self.subTest(args=args):
                res = _call_tool(session, "project_card", args, rid=idx)
                self.assertTrue(res["isError"])

        # get_reference_blueprint must reject evidence pagination controls.
        bp_res = _call_tool(
            session,
            "get_reference_blueprint",
            {"project_id": self.pid, "evidence_offset": 0},
            rid=50,
        )
        self.assertTrue(bp_res["isError"])

        # Synthetic reference must reject evidence pagination controls.
        with tempfile.TemporaryDirectory() as tmp:
            fixture = {
                "project_id": "synthetic-test",
                "synthetic": True,
                "claims": [
                    {
                        "id": "c1",
                        "statement": "s",
                        "adaptation": "a",
                        "source_path": "p.txt",
                        "source_text": "t",
                    }
                ],
                "unknowns": ["Not live"],
            }
            fp = Path(tmp) / "f.json"
            fp.write_text(json.dumps(fixture), encoding="utf-8")
            ref_db = Path(tmp) / "ref.sqlite"
            load_demo(ref_db, fp)
            ref_ctx = Context(ref_db)
            try:
                with self.assertRaises(ValueError):
                    ref_ctx.call(
                        "project_card",
                        {"project_id": "synthetic-test", "evidence_offset": 0},
                    )
            finally:
                ref_ctx.close()
