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


class SnapshotConsistencyTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "repo"
        self.root.mkdir()
        self.db_path = Path(tmp.name) / "inventory.sqlite"
        self.writer = cli.connect(self.db_path)
        self.writer.execute("PRAGMA journal_mode=WAL")
        self.addCleanup(self.writer.close)

    def test_project_card_single_snapshot_under_concurrent_wal_rescan(self):
        source = self.root / "azure-pipelines.yml"
        source.write_text("steps:\n- template: old.yml\n", encoding="utf-8")
        old_sha = hashlib.sha256(source.read_bytes()).hexdigest()
        pid = cli.scan(self.writer, self.root)["project_id"]

        reader = Context(self.db_path)
        self.addCleanup(reader.close)
        interleaved = []

        def interleave(sql):
            if sql.startswith("SELECT id,path,sha256"):
                reader.db.set_trace_callback(None)
                source.write_text("steps:\n- template: new.yml\n", encoding="utf-8")
                cli.scan(self.writer, self.root)
                interleaved.append(True)

        reader.db.set_trace_callback(interleave)
        card = reader.call("project_card", {"project_id": pid})
        self.assertEqual(interleaved, [True])
        self.assertFalse(reader.db.in_transaction)

        ev = card["evidence"][0]
        # Must stay consistent with the old snapshot, never mixing new sha with old template ref.
        self.assertEqual(ev["sha256"], old_sha)
        self.assertEqual(
            ev["workflow_declarations"]["references"],
            [{"kind": "template", "reference": "old.yml"}],
        )

        # Subsequent read sees the new snapshot consistently.
        new_sha = hashlib.sha256(source.read_bytes()).hexdigest()
        card2 = reader.call("project_card", {"project_id": pid})
        ev2 = card2["evidence"][0]
        self.assertEqual(ev2["sha256"], new_sha)
        self.assertEqual(
            ev2["workflow_declarations"]["references"],
            [{"kind": "template", "reference": "new.yml"}],
        )
        self.assertFalse(reader.db.in_transaction)

    def test_project_card_mcp_session_single_snapshot_and_error_cleanup(self):
        source = self.root / "azure-pipelines.yml"
        source.write_text("steps:\n- template: old.yml\n", encoding="utf-8")
        old_sha = hashlib.sha256(source.read_bytes()).hexdigest()
        pid = cli.scan(self.writer, self.root)["project_id"]

        reader = Context(self.db_path)
        self.addCleanup(reader.close)
        session = _init_session(reader)

        def interleave(sql):
            if sql.startswith("SELECT id,path,sha256"):
                reader.db.set_trace_callback(None)
                source.write_text("steps:\n- template: new.yml\n", encoding="utf-8")
                cli.scan(self.writer, self.root)

        reader.db.set_trace_callback(interleave)
        res = _call_tool(session, "project_card", {"project_id": pid})
        self.assertFalse(res["isError"])
        card = json.loads(res["content"][0]["text"])
        self.assertEqual(card["evidence"][0]["sha256"], old_sha)
        self.assertEqual(
            card["evidence"][0]["workflow_declarations"]["references"],
            [{"kind": "template", "reference": "old.yml"}],
        )
        self.assertEqual(
            card["location"]["scan_root"], str(self.root.resolve(strict=True))
        )
        self.assertFalse(reader.db.in_transaction)

        # Error cleans up cleanly and subsequent read succeeds.
        err = _call_tool(
            session, "project_card", {"project_id": pid, "evidence_limit": 99}, rid=3
        )
        self.assertTrue(err["isError"])
        self.assertFalse(reader.db.in_transaction)
        ok = _call_tool(session, "project_card", {"project_id": pid}, rid=4)
        self.assertFalse(ok["isError"])
        self.assertEqual(
            json.loads(ok["content"][0]["text"])["evidence"][0][
                "workflow_declarations"
            ]["references"],
            [{"kind": "template", "reference": "new.yml"}],
        )
