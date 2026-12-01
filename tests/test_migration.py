"""Migration test: build a v0 dependency schema, assert upgrade and rollback."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from org_context import DEPENDENCY_SCHEMA_VERSION
from org_context.cli import _migrate_dependency_specs, scan


class MigrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "project"
        self.repo.mkdir()

    def _make_v0_db(self):
        """Create a database with the v0 dependency schema (no specification in unique key)."""
        path = self.root / "v0.sqlite"
        db = sqlite3.connect(path)
        db.executescript("""
        CREATE TABLE projects(
            id TEXT PRIMARY KEY, name TEXT, root TEXT UNIQUE,
            commit_sha TEXT, scanned_at TEXT
        );
        CREATE TABLE evidence(
            id TEXT PRIMARY KEY, project_id TEXT REFERENCES projects(id),
            path TEXT, sha256 TEXT, kind TEXT, method TEXT, content TEXT
        );
        CREATE TABLE dependencies(
            project_id TEXT REFERENCES projects(id),
            ecosystem TEXT, name TEXT, specification TEXT, scope TEXT,
            evidence_id TEXT REFERENCES evidence(id),
            UNIQUE(project_id, ecosystem, name, scope, evidence_id)
        );
        CREATE TABLE scan_coverage(
            project_id TEXT PRIMARY KEY REFERENCES projects(id),
            payload TEXT NOT NULL
        );
        PRAGMA user_version=0;
        """)
        db.commit()
        return db

    def test_v0_to_current_migration(self):
        db = self._make_v0_db()
        self.addCleanup(db.close)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 0)

        db.execute("BEGIN")
        _migrate_dependency_specs(db)
        db.commit()

        self.assertEqual(
            db.execute("PRAGMA user_version").fetchone()[0],
            DEPENDENCY_SCHEMA_VERSION,
        )
        indexes = db.execute("PRAGMA index_list(dependencies)").fetchall()
        new_key = (
            "project_id",
            "ecosystem",
            "name",
            "scope",
            "evidence_id",
            "specification",
        )
        keys = set()
        for idx in indexes:
            if idx[2]:
                cols = tuple(
                    r[0]
                    for r in db.execute(
                        "SELECT name FROM pragma_index_info(?) ORDER BY seqno",
                        (idx[1],),
                    )
                )
                keys.add(cols)
        self.assertIn(new_key, keys)

    def test_migration_failure_rolls_back(self):
        db = self._make_v0_db()
        self.addCleanup(db.close)
        pid = "a" * 64
        eid = "b" * 64
        db.execute(
            "INSERT INTO projects VALUES(?,?,?,?,?)",
            (pid, "test", str(self.repo), None, "2026-01-01"),
        )
        db.execute(
            "INSERT INTO evidence VALUES(?,?,?,?,?,?,?)",
            (eid, pid, "requirements.txt", "c" * 64, "manifest", "parser", None),
        )
        db.execute(
            "INSERT INTO dependencies VALUES(?,?,?,?,?,?)",
            (pid, "python", "requests", ">=2", "runtime", eid),
        )
        db.commit()

        before_rows = [tuple(r) for r in db.execute("SELECT * FROM dependencies")]

        original = _migrate_dependency_specs

        def fail_after(d):
            original(d)
            raise RuntimeError("injected failure")

        with db:
            try:
                db.execute("BEGIN")
                fail_after(db)
            except RuntimeError:
                db.rollback()

        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 0)
        after_rows = [tuple(r) for r in db.execute("SELECT * FROM dependencies")]
        self.assertEqual(before_rows, after_rows)

    def test_scan_through_v0_db_works(self):
        """Full scan through a v0 db triggers migration."""
        db = self._make_v0_db()
        self.addCleanup(db.close)
        (self.repo / "requirements.txt").write_text("requests\n", encoding="utf-8")
        result = scan(db, self.repo)
        self.assertGreaterEqual(result["dependency_count"], 1)
        self.assertEqual(
            db.execute("PRAGMA user_version").fetchone()[0],
            DEPENDENCY_SCHEMA_VERSION,
        )


if __name__ == "__main__":
    unittest.main()
