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
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.tmp = Path(t.name); self.repo = self.tmp / 'svc'; self.repo.mkdir()


class ReadOnlyCliTests(TmpCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try: code = cli.main(list(argv))
            except SystemExit as e: code = e.code
        return code, out.getvalue(), err.getvalue()

    def test_read_commands_do_not_create_a_missing_database(self):
        db = self.tmp / 'typo.sqlite'
        for cmd in (['list'], ['show', 'x'], ['search', '--technology', 'x'], ['export']):
            code, _, err = self.run_cli('--db', str(db), *cmd)
            self.assertEqual(code, 2); self.assertIn('not found', err)
            self.assertFalse(db.exists())

    def test_scan_creates_and_read_commands_do_not_write(self):
        (self.repo / 'requirements.txt').write_text('httpx\n')
        db = self.tmp / 'inv.sqlite'
        self.assertEqual(self.run_cli('--db', str(db), 'scan', str(self.repo))[0], 0)
        before = db.read_bytes()
        code, out, _ = self.run_cli('--db', str(db), 'search', '--technology', 'httpx')
        self.assertEqual((code, len(json.loads(out))), (0, 1))
        self.assertEqual(db.read_bytes(), before)


class SingleSnapshotTests(TmpCase):
    def make_ctx(self):
        (self.repo / 'requirements.txt').write_text('httpx\n')
        path = self.tmp / 'inv.sqlite'
        db = cli.connect(path); cli.scan(db, self.repo); db.close()
        ctx = Context(str(path)); self.addCleanup(getattr(ctx, 'close', lambda: None))
        return ctx

    def count_savepoints(self, ctx, fn):
        depth = {'cur': 0, 'max': 0, 'outer_opened': 0}
        real = discovery.snapshot
        import contextlib as cl
        @cl.contextmanager
        def counting(db):
            depth['cur'] += 1; depth['max'] = max(depth['max'], depth['cur'])
            if depth['cur'] == 1: depth['outer_opened'] += 1
            try:
                with real(db): yield
            finally: depth['cur'] -= 1
        with mock.patch('org_context.capabilities.snapshot', counting), mock.patch('org_context.discovery.snapshot', counting):
            fn()
        return depth

    def test_empty_find_capabilities_uses_one_outer_snapshot(self):
        ctx = self.make_ctx()
        d = self.count_savepoints(ctx, lambda: find_capabilities(ctx, {'query': 'nothing'}))
        self.assertEqual(d['outer_opened'], 1)

    def test_empty_find_projects_using_uses_one_outer_snapshot(self):
        ctx = self.make_ctx()
        d = self.count_savepoints(ctx, lambda: discovery.call(ctx, 'find_projects_using', {'technology': 'nope'}))
        self.assertEqual(d['outer_opened'], 1)


class ScanLimitTests(TmpCase):
    def test_discovery_limit_degrades_to_coverage(self):
        wf = self.repo / '.github' / 'workflows'; wf.mkdir(parents=True)
        for i in range(5): (wf / f'w{i}.yml').write_text('on: push\n')
        db = cli.connect(':memory:')
        with mock.patch.object(cli, 'MAX_FILES', 17):
            result = cli.scan(db, self.repo)
        self.assertTrue([s for s in result['skipped'] if s['reason'] == 'discovery_limit'])
        self.assertGreater(len(result['coverage']['checked']), 0)

    def test_total_budget_degrades_and_names_the_path(self):
        (self.repo / 'README.md').write_text('a' * 600)
        (self.repo / 'CLAUDE.md').write_text('b' * 600)
        db = cli.connect(':memory:')
        with mock.patch.object(cli, 'SCAN_TOTAL_BYTES', 1000):
            result = cli.scan(db, self.repo)
        over = [s for s in result['skipped'] if s['reason'] == 'scan_budget_exceeded']
        self.assertEqual(len(over), 1); self.assertIn(over[0]['path'], ('README.md', 'CLAUDE.md'))
        self.assertEqual(len(result['coverage']['checked']), 1)


if __name__ == '__main__':
    unittest.main()
