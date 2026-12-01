"""Regression tests for the P0 code-review findings."""

import contextlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock
from org_context import cli, discovery
from org_context.capabilities import find_capabilities
from org_context.inventory_context import Context


class TmpCase(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        self.repo = self.tmp / "svc"
        self.repo.mkdir()


class ReadOnlyCliTests(TmpCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cli.main(list(argv))
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def test_read_commands_do_not_create_a_missing_database(self):
        db = self.tmp / "typo.sqlite"
        for cmd in (
            ["list"],
            ["show", "x"],
            ["search", "--technology", "x"],
            ["export"],
        ):
            code, _, err = self.run_cli("--db", str(db), *cmd)
            self.assertEqual(code, 2)
            self.assertIn("not found", err)
            self.assertFalse(db.exists())

    def test_scan_creates_and_read_commands_do_not_write(self):
        (self.repo / "requirements.txt").write_text("httpx\n")
        db = self.tmp / "inv.sqlite"
        self.assertEqual(self.run_cli("--db", str(db), "scan", str(self.repo))[0], 0)
        before = db.read_bytes()
        code, out, _ = self.run_cli("--db", str(db), "search", "--technology", "httpx")
        self.assertEqual((code, len(json.loads(out))), (0, 1))
        self.assertEqual(db.read_bytes(), before)


class SingleSnapshotTests(TmpCase):
    def make_ctx(self):
        (self.repo / "requirements.txt").write_text("httpx\n")
        path = self.tmp / "inv.sqlite"
        db = cli.connect(path)
        cli.scan(db, self.repo)
        db.close()
        ctx = Context(str(path))
        self.addCleanup(getattr(ctx, "close", lambda: None))
        return ctx

    def count_savepoints(self, ctx, fn):
        depth = {"cur": 0, "max": 0, "outer_opened": 0}
        real = discovery.snapshot
        import contextlib as cl

        @cl.contextmanager
        def counting(db):
            depth["cur"] += 1
            depth["max"] = max(depth["max"], depth["cur"])
            if depth["cur"] == 1:
                depth["outer_opened"] += 1
            try:
                with real(db):
                    yield
            finally:
                depth["cur"] -= 1

        with (
            mock.patch("org_context.capabilities.snapshot", counting),
            mock.patch("org_context.discovery.snapshot", counting),
        ):
            fn()
        return depth

    def test_empty_find_capabilities_uses_one_outer_snapshot(self):
        ctx = self.make_ctx()
        d = self.count_savepoints(
            ctx, lambda: find_capabilities(ctx, {"query": "nothing"})
        )
        self.assertEqual(d["outer_opened"], 1)

    def test_empty_find_projects_using_uses_one_outer_snapshot(self):
        ctx = self.make_ctx()
        d = self.count_savepoints(
            ctx,
            lambda: discovery.call(ctx, "find_projects_using", {"technology": "nope"}),
        )
        self.assertEqual(d["outer_opened"], 1)


class ScanLimitTests(TmpCase):
    def test_discovery_limit_degrades_to_coverage(self):
        wf = self.repo / ".github" / "workflows"
        wf.mkdir(parents=True)
        for i in range(5):
            (wf / f"w{i}.yml").write_text("on: push\n")
        db = cli.connect(":memory:")
        with mock.patch.object(cli, "MAX_FILES", 3):
            result = cli.scan(db, self.repo)
        self.assertTrue(
            [s for s in result["skipped"] if s["reason"] == "discovery_limit"]
        )
        self.assertGreater(len(result["coverage"]["checked"]), 0)

    def test_total_budget_degrades_and_names_the_path(self):
        (self.repo / "README.md").write_text("a" * 600)
        (self.repo / "CLAUDE.md").write_text("b" * 600)
        db = cli.connect(":memory:")
        with mock.patch.object(cli, "SCAN_TOTAL_BYTES", 1000):
            result = cli.scan(db, self.repo)
        over = [s for s in result["skipped"] if s["reason"] == "scan_budget_exceeded"]
        self.assertEqual(len(over), 1)
        self.assertIn(over[0]["path"], ("README.md", "CLAUDE.md"))
        self.assertEqual(len(result["coverage"]["checked"]), 1)


if __name__ == "__main__":
    unittest.main()


class InspectorFollowUpTests(TmpCase):
    def test_discovery_limit_keeps_manifest_and_dependency_files(self):
        wf = self.repo / ".github" / "workflows"
        wf.mkdir(parents=True)
        for i in range(6):
            (wf / f"w{i}.yml").write_text("on: push\n")
        (self.repo / "requirements.txt").write_text("httpx\n")
        (self.repo / "pyproject.toml").write_text(
            '[project]\ndependencies=["requests"]\n'
        )
        db = cli.connect(":memory:")
        with mock.patch.object(cli, "MAX_FILES", 4):
            result = cli.scan(db, self.repo)
        self.assertEqual(result["dependency_count"], 2)
        dropped = {
            s["path"] for s in result["skipped"] if s["reason"] == "discovery_limit"
        }
        self.assertEqual(len(dropped), 4)
        self.assertTrue(all(p.startswith(".github/workflows/") for p in dropped))

    def test_absent_candidates_do_not_count_toward_the_cap(self):
        (self.repo / "requirements.txt").write_text("httpx\n")
        db = cli.connect(":memory:")
        with mock.patch.object(cli, "MAX_FILES", 1):
            result = cli.scan(db, self.repo)
        self.assertEqual((result["dependency_count"], result["skipped"]), (1, []))

    def test_show_tolerates_missing_scan_coverage_table(self):
        (self.repo / "requirements.txt").write_text("httpx\n")
        path = self.tmp / "legacy.sqlite"
        db = cli.connect(path)
        pid = cli.scan(db, self.repo)["project_id"]
        db.execute("DROP TABLE scan_coverage")
        db.commit()
        db.close()
        ro = cli.connect_readonly(path)
        self.addCleanup(ro.close)
        self.assertIsNone(cli.show(ro, pid)["scan_coverage"])

    def test_project_id_pattern_is_single_sourced(self):
        from org_context import discovery, evidence_pages

        schema = next(
            t for t in discovery.DISCOVERY_TOOLS if t["name"] == "shared_dependencies"
        )
        pat = schema["inputSchema"]["properties"]["project_ids"]["items"]["pattern"]
        self.assertEqual(pat, "^" + discovery.PROJECT_ID_PATTERN + "$")
        self.assertEqual(evidence_pages.HASH.pattern, discovery.PROJECT_ID_PATTERN)

    def test_shared_dependencies_reads_inside_one_snapshot(self):
        from org_context import discovery
        from org_context.inventory_context import Context

        (self.repo / "requirements.txt").write_text("httpx\n")
        path = self.tmp / "inv.sqlite"
        db = cli.connect(path)
        cli.scan(db, self.repo)
        db.close()
        ctx = Context(str(path))
        self.addCleanup(ctx.close)
        opened = {"depth": 0, "outer": 0}
        real = discovery.snapshot

        @contextlib.contextmanager
        def counting(d):
            opened["depth"] += 1
            opened["outer"] += opened["depth"] == 1
            try:
                with real(d):
                    yield
            finally:
                opened["depth"] -= 1

        with mock.patch.object(discovery, "snapshot", counting):
            out = discovery.call(ctx, "shared_dependencies", {})
        self.assertEqual(opened["outer"], 1)
        self.assertIn("empty_result", out)
