"""Two scans into one inventory at the same time: the second waits instead of failing.

A scan opened a deferred transaction (BEGIN), read, then upgraded to a write lock. Two scans that
both read first deadlock on the upgrade, and SQLite answers one of them "database is locked" at
once instead of waiting: in a run of two looping scans, about one in seven failed. BEGIN
IMMEDIATE takes the write lock first, so the other scan waits within the busy timeout. Readers
were never affected (they read one snapshot) and a failed scan rolled back whole.
"""

import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from org_context import cli

SCANS_PER_WRITER = 25


class ConcurrentScanTests(unittest.TestCase):
    def test_two_writers_never_fail_with_database_is_locked(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            roots = []
            for name in ("one", "two"):
                root = base / name
                root.mkdir()
                (root / "requirements.txt").write_text(
                    "".join(f"pkg{n}==1.0\n" for n in range(200))
                )
                roots.append(root)
            db_path = base / "inv.sqlite"
            setup = cli.connect(db_path)
            setup.close()
            failures = []

            def writer(root):
                for _ in range(SCANS_PER_WRITER):
                    db = cli.connect(db_path)
                    try:
                        cli.scan(db, root)
                    except sqlite3.OperationalError as exc:
                        failures.append(str(exc))
                    finally:
                        db.close()

            threads = [threading.Thread(target=writer, args=(r,)) for r in roots]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(failures, [])
