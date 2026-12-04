"""Regression tests for Review Round 3 findings R1-R4."""

import subprocess
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from org_context import cli
from org_context.mcp_server import Session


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


class GitRootPrefixWhitespaceTests(TestCase):
    def test_git_root_info_preserves_whitespace_and_handles_edge_cases(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "mono"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            self.assertEqual(
                cli.git_root_info(repo),
                {"git_root_relation": "repository_root", "git_relative_prefix": ""},
            )

            ordinary = repo / "components" / "eval"
            ordinary.mkdir(parents=True)
            self.assertEqual(
                cli.git_root_info(ordinary),
                {
                    "git_root_relation": "subdirectory",
                    "git_relative_prefix": "components/eval",
                },
            )

            leading_space = repo / " eval"
            leading_space.mkdir(parents=True)
            self.assertEqual(
                cli.git_root_info(leading_space),
                {"git_root_relation": "subdirectory", "git_relative_prefix": " eval"},
            )

            # Whitespace-only directory name is valid on POSIX filesystems; test directly where supported.
            space_only = repo / " "
            try:
                space_only.mkdir()
            except OSError:
                space_only = None
            if space_only is not None and space_only.is_dir():
                self.assertEqual(
                    cli.git_root_info(space_only),
                    {"git_root_relation": "subdirectory", "git_relative_prefix": " "},
                )

        # Cross-platform deterministic parsing checks (including POSIX whitespace-only and invalid prefixes).
        cases = [
            ("\n", {"git_root_relation": "repository_root", "git_relative_prefix": ""}),
            (
                "\r\n",
                {"git_root_relation": "repository_root", "git_relative_prefix": ""},
            ),
            (
                " eval/\n",
                {"git_root_relation": "subdirectory", "git_relative_prefix": " eval"},
            ),
            (" /\n", {"git_root_relation": "subdirectory", "git_relative_prefix": " "}),
            ("/\n", {"git_root_relation": "subdirectory", "git_relative_prefix": None}),
            (
                "\x07bad/\n",
                {"git_root_relation": "subdirectory", "git_relative_prefix": None},
            ),
            (
                "a" * 260 + "/\n",
                {"git_root_relation": "subdirectory", "git_relative_prefix": None},
            ),
        ]
        for stdout, expected in cases:
            with self.subTest(stdout=repr(stdout)):
                fake = subprocess.CompletedProcess(["git"], 0, stdout=stdout, stderr="")
                with patch("org_context.cli.subprocess.run", return_value=fake):
                    self.assertEqual(cli.git_root_info(Path(".")), expected)


class NestedProjectNameTests(TestCase):
    """A nested scan root is named <repository>/<prefix>, not only by its folder."""

    def test_names(self):
        root = Path("/fixture/mono/services/api")
        cases = [
            (
                {"git_root_relation": "repository_root", "git_relative_prefix": ""},
                "api",
            ),
            (
                {
                    "git_root_relation": "subdirectory",
                    "git_relative_prefix": "services/api",
                },
                "mono/services/api",
            ),
            ({"git_root_relation": "subdirectory", "git_relative_prefix": None}, "api"),
            (
                {
                    "git_root_relation": "not_git_or_unknown",
                    "git_relative_prefix": None,
                },
                "api",
            ),
            # A prefix deeper than the path itself cannot be trusted: keep the folder name.
            (
                {
                    "git_root_relation": "subdirectory",
                    "git_relative_prefix": "a/b/c/d/e/f",
                },
                "api",
            ),
        ]
        for info, expected in cases:
            self.assertEqual(cli.project_name(root, info), expected, info)

    def test_a_scanned_subdirectory_is_listed_with_its_repository(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "mono"
            sub = repo / "tools"
            sub.mkdir(parents=True)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            (sub / "requirements.txt").write_text("requests==2.0\n", encoding="utf-8")
            db = cli.connect(Path(tmp) / "inv.sqlite")
            try:
                res = cli.scan(db, sub)
                self.assertEqual(res["name"], "mono/tools")
                self.assertEqual(
                    db.execute("SELECT name FROM projects").fetchone()[0], "mono/tools"
                )
                self.assertEqual(cli.scan(db, repo)["name"], "mono")
            finally:
                db.close()
