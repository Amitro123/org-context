"""MCP server configurations as capabilities (declared_mcp_config). Synthetic fixtures.

The inventory records which MCP servers a repository connects its agents to, never what it
passes them: env values, headers, URL paths and queries and other arguments are where tokens live.
"""

import json
import os
import tempfile
import unittest
from pathlib import Path

from org_context import cli, inventory_status, mcp_config
from org_context.capabilities import find_capabilities
from org_context.inventory_context import Context

SECRETS = (
    "SECRET_ENV_VALUE",
    "SECRET_HEADER",
    "SECRET_QUERY",
    "SECRET_PATH",
    "SECRET_ARG",
)


class McpConfigTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.root = base / "svc"
        self.root.mkdir()
        self.db_path = base / "inv.sqlite"

    def write(self, rel, value):
        path = self.root.joinpath(*rel.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        text = value if isinstance(value, str) else json.dumps(value)
        path.write_text(text, encoding="utf-8")

    def scan(self):
        db = cli.connect(self.db_path)
        try:
            return cli.scan(db, self.root)
        finally:
            db.close()

    def find(self, query, **extra):
        context = Context(self.db_path)
        try:
            return find_capabilities(context, {"query": query, **extra})["results"]
        finally:
            context.close()

    def dump(self):
        db = cli.connect(self.db_path)
        try:
            return json.dumps(
                [
                    [list(r) for r in db.execute("SELECT * FROM " + t)]
                    for t in ("capabilities", "evidence", "scan_coverage")
                ]
            )
        finally:
            db.close()

    def test_servers_become_capabilities_without_their_secrets(self):
        self.write("srv/run.py", "print()")
        self.write(
            ".mcp.json",
            {
                "mcpServers": {
                    "files": {
                        "command": "npx",
                        "args": ["-y", "@scope/files-mcp", "--token", "SECRET_ARG"],
                        "env": {"API_KEY": "SECRET_ENV_VALUE"},
                    },
                    "local": {"command": "/usr/bin/python3", "args": ["srv/run.py"]},
                    "remote": {
                        "type": "http",
                        "url": "https://u:p@mcp.example.invalid/SECRET_PATH?k=SECRET_QUERY",
                        "headers": {"Authorization": "SECRET_HEADER"},
                    },
                }
            },
        )
        result = self.scan()
        rows = {r["capability_id"]: r for r in self.find("mcp", role="mcp-server")}
        self.assertEqual(sorted(rows), ["mcp.files", "mcp.local", "mcp.remote"])
        self.assertEqual(
            rows["mcp.files"]["summary"],
            "MCP server files (stdio: npx @scope/files-mcp)",
        )
        self.assertEqual(
            rows["mcp.local"]["summary"], "MCP server local (stdio: python3 srv/run.py)"
        )
        self.assertEqual(
            rows["mcp.local"]["entrypoints"][1]["path_status"],
            "observed_local_file_not_read",
        )
        self.assertEqual(
            rows["mcp.remote"]["summary"],
            "MCP server remote (http at mcp.example.invalid)",
        )
        self.assertEqual(rows["mcp.files"]["declaration_source"], "declared_mcp_config")
        self.assertEqual(result["coverage"]["mcp_servers"]["indexed"], 3)
        stored = self.dump()
        # The dump holds what is stored (positive control), and none of what must not be.
        self.assertIn("mcp.example.invalid", stored)
        self.assertIn("@scope/files-mcp", stored)
        for secret in SECRETS + ("API_KEY", "Authorization", "u:p"):
            self.assertNotIn(secret, stored)

    def test_editor_files_plugins_and_name_collisions(self):
        self.write(
            ".vscode/mcp.json",
            {"servers": {"db": {"command": "uvx", "args": ["db-mcp"]}}},
        )
        self.write(
            ".cursor/mcp.json", {"mcpServers": {"db": {"url": "https://a.invalid"}}}
        )
        self.write("plugins/kit/.mcp.json", {"mcpServers": {"db": {"command": "node"}}})
        self.scan()
        ids = sorted(r["capability_id"] for r in self.find("db", role="mcp-server"))
        self.assertEqual(ids, ["kit:mcp.db", "mcp.db", "mcp.db-2"])

    def test_unusable_entries_and_files_are_counted(self):
        self.write(
            ".mcp.json",
            {
                "mcpServers": {
                    "ok": {"command": "node"},
                    "no-command": {"args": ["x"]},
                    "bad-args": {"command": "node", "args": "x"},
                    "not-a-dict": 3,
                }
            },
        )
        self.write(".cursor/mcp.json", "{not json")
        self.write(".vscode/mcp.json", {"other": 1})
        cov = self.scan()["coverage"]["mcp_servers"]
        self.assertEqual(cov["indexed"], 1)
        self.assertEqual(cov["servers_not_indexed"], {"invalid_server": 3})
        self.assertEqual(
            cov["skipped"], [{"path": ".cursor/mcp.json", "reason": "malformed_json"}]
        )
        self.assertEqual(cov["files_without_servers"], 1)

    def test_option_values_are_never_taken_as_a_package_or_script(self):
        # From an external review: the first non-option argument, and any argument with a script
        # extension, were stored, so an option's value could be. Synthetic values only.
        self.write("srv/run.py", "print()")
        self.write(
            ".mcp.json",
            {
                "mcpServers": {
                    "reg": {
                        "command": "npx",
                        "args": [
                            "--registry",
                            "SECRET_A",
                            "reg-mcp",
                            "--token",
                            "SECRET_B.py",
                        ],
                    },
                    "after": {
                        "command": "npx",
                        "args": ["-y", "after-mcp", "--key", "SECRET_C.py"],
                    },
                    "uvx": {"command": "uvx", "args": ["--index-url", "SECRET_D", "x"]},
                    "py": {
                        "command": "python",
                        "args": ["-u", "srv/run.py", "--secret-file", "SECRET_E.py"],
                    },
                    "py-opt": {
                        "command": "python",
                        "args": ["--config", "SECRET_F.py", "srv/run.py"],
                    },
                    "uv": {
                        "command": "uv",
                        "args": ["run", "--with", "SECRET_G.py", "srv/run.py"],
                    },
                }
            },
        )
        result = self.scan()
        rows = {r["capability_id"]: r for r in self.find("mcp", role="mcp-server")}
        # What known syntax identifies is kept (positive controls) ...
        self.assertIn("package after-mcp", rows["mcp.after"]["responsibility"])
        self.assertEqual(
            [e["path"] for e in rows["mcp.py"]["entrypoints"][1:]], ["srv/run.py"]
        )
        # ... and a launcher whose package is not identifiable says so, and is counted.
        self.assertIn("package not identified", rows["mcp.reg"]["responsibility"])
        cov = result["coverage"]["mcp_servers"]
        self.assertEqual(cov["launcher_package_not_identified"], 2)
        self.assertEqual(cov["argument_rules"], mcp_config.ARGUMENT_RULES)
        for cid in ("mcp.py-opt", "mcp.uv"):
            self.assertEqual(len(rows[cid]["entrypoints"]), 1, cid)
        context = Context(self.db_path)
        try:
            served = json.dumps(
                [
                    find_capabilities(context, {"query": "mcp"}),
                    context.call("project_card", {"project_id": result["project_id"]}),
                    inventory_status.status(context, {}),
                ]
            )
        finally:
            context.close()
        stored = self.dump()
        self.assertIn("after-mcp", stored)
        self.assertIn("after-mcp", served)
        for secret in "ABCDEFG":
            self.assertNotIn("SECRET_" + secret, stored)
            self.assertNotIn("SECRET_" + secret, served)

    def test_scans_with_older_argument_rules_are_flagged_for_rescan(self):
        self.write(".mcp.json", {"mcpServers": {"a": {"command": "node"}}})
        result = self.scan()
        db = cli.connect(self.db_path)
        try:
            payload = json.loads(
                db.execute("SELECT payload FROM scan_coverage").fetchone()[0]
            )
            del payload["mcp_servers"]["argument_rules"]
            db.execute("UPDATE scan_coverage SET payload=?", (json.dumps(payload),))
            db.commit()
        finally:
            db.close()
        context = Context(self.db_path)
        try:
            status = inventory_status.status(context, {})
        finally:
            context.close()
        self.assertIn("MCP argument rules", json.dumps(status))
        self.assertTrue(result["project_id"])

    @unittest.skipIf(os.name == "nt", "symlinks need privileges on Windows")
    def test_symlinked_config_is_not_followed(self):
        outside = self.root.parent / "outside.json"
        outside.write_text(
            json.dumps({"mcpServers": {"leak": {"command": "node"}}}), encoding="utf-8"
        )
        (self.root / ".mcp.json").symlink_to(outside)
        cov = self.scan()["coverage"]["mcp_servers"]
        self.assertEqual(cov["indexed"], 0)
        self.assertEqual(cov["skipped"][0]["reason"], "symlink")


if __name__ == "__main__":
    unittest.main()
