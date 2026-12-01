"""Regression tests for the P1 code-review findings."""

import contextlib
import io
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock
from org_context import cli, mcp_server
from org_context.inventory_context import Context

INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "t"},
    },
}


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        self.repo = self.tmp / "svc"
        self.repo.mkdir()
        (self.repo / "requirements.txt").write_text("httpx\nrequests\n")
        (self.repo / "README.md").write_text("hello body text")
        self.path = self.tmp / "inv.sqlite"
        db = cli.connect(self.path)
        self.pid = cli.scan(db, self.repo)["project_id"]
        db.close()
        self.ctx = Context(str(self.path))
        self.addCleanup(self.ctx.close)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cli.main(["--db", str(self.path), *argv])
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()


class McpTests(Base):
    def test_tools_list_works_without_initialized_notification(self):
        s = mcp_server.Session(self.ctx)
        s.handle(INIT)
        r = s.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        self.assertIn("tools", r["result"])

    def test_tools_list_before_initialize_is_still_rejected(self):
        r = mcp_server.Session(self.ctx).handle(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
        )
        self.assertEqual(r["error"]["code"], -32002)

    def test_project_id_schema_matches_validators(self):
        for tool in mcp_server.TOOLS:
            props = tool["inputSchema"]["properties"]
            if "project_id" in props:
                self.assertIn("pattern", props["project_id"], tool["name"])
        card = next(t for t in mcp_server.TOOLS if t["name"] == "project_card")
        pat = card["inputSchema"]["properties"]["project_id"]["pattern"]
        self.assertIsNone(re.fullmatch(pat, "x" * 129))
        self.assertTrue(re.fullmatch(pat, self.pid))

    def test_unexpected_failure_is_logged_and_typed(self):
        s = mcp_server.Session(self.ctx)
        s.handle(INIT)
        with mock.patch(
            "org_context.mcp_server.discovery_call", side_effect=KeyError("boom")
        ):
            with self.assertLogs("org_context.mcp", level="ERROR") as logs:
                r = s.handle(
                    {
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {"name": "list_projects", "arguments": {}},
                    }
                )
        self.assertEqual(r["result"]["error_type"], "KeyError")
        self.assertTrue(r["result"]["isError"])
        self.assertIn("KeyError", logs.output[0])
        self.assertNotIn("boom", r["result"]["content"][0]["text"])


class CliBoundTests(Base):
    def test_show_omits_bodies_by_default_and_pages(self):
        code, out, _ = self.run_cli("show", self.pid)
        data = json.loads(out)
        self.assertEqual(code, 0)
        self.assertTrue(all("content" not in e for e in data["evidence"]))
        self.assertNotIn("hello body text", out)
        data = json.loads(self.run_cli("show", self.pid, "--limit", "1")[1])
        self.assertEqual((len(data["evidence"]), len(data["dependencies"])), (1, 1))

    def test_show_content_is_opt_in(self):
        self.assertIn("hello body text", self.run_cli("show", self.pid, "--content")[1])

    def test_search_is_limited_and_validated(self):
        self.assertEqual(
            len(json.loads(self.run_cli("search", "--technology", "httpx")[1])), 1
        )
        self.assertEqual(
            self.run_cli("search", "--technology", "httpx", "--limit", "0")[0], 2
        )
        self.assertEqual(
            json.loads(
                self.run_cli("search", "--technology", "httpx", "--offset", "1")[1]
            ),
            [],
        )

    def test_search_normalizes_like_the_mcp_tool(self):
        (self.repo / "requirements.txt").write_text("Fast_API\n")
        db = cli.connect(self.path)
        cli.scan(db, self.repo)
        db.close()
        cli_rows = json.loads(self.run_cli("search", "--technology", "fast.api")[1])
        ctx = Context(str(self.path))
        self.addCleanup(ctx.close)  # Windows cannot delete an open database
        mcp = mcp_server.discovery_call(
            ctx, "find_projects_using", {"technology": "fast.api"}
        )
        self.assertEqual(len(cli_rows), len(mcp["results"]))
        self.assertEqual(len(cli_rows), 1)


if __name__ == "__main__":
    unittest.main()
