"""Manifest scan reliability: oversized manifests, reference read budget and path identity."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from org_context import cli, safe_io


def manifest(entry="src/a.py", refs=()):
    return {
        "schema_version": 1,
        "component": "svc",
        "role": "service",
        "capabilities": [
            {
                "id": "cap-one",
                "summary": "Does one thing",
                "responsibility": "Owns one thing",
                "entrypoints": [{"path": entry}],
                "references": list(refs),
                "out_of_scope": [],
            }
        ],
    }


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "service"
        self.repo.mkdir()
        self.db_path = self.root / "inventory.sqlite"
        self.db = cli.connect(self.db_path)
        self.addCleanup(self.db.close)

    def write(self, rel, data):
        p = self.repo.joinpath(*rel.split("/"))
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
        return p

    def write_manifest(self, doc, pad=0):
        text = json.dumps(doc) + " " * pad
        return self.write("org-context.manifest.json", text)

    def state(self):
        return {
            t: sorted(repr(tuple(r)) for r in self.db.execute("SELECT * FROM " + t))
            for t in (
                "projects",
                "evidence",
                "dependencies",
                "capabilities",
                "scan_coverage",
            )
        }

    def count(self, table):
        try:
            return self.db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]
        except Exception:  # noqa: BLE001
            return 0


class OversizedManifestTests(Base):  # R6
    def test_oversized_first_scan_fails_and_stores_nothing(self):
        self.write("src/a.py", "x = 1\n")
        self.write_manifest(manifest(), pad=cli.MAX_BYTES)
        with self.assertRaisesRegex(ValueError, "size limit"):
            cli.scan(self.db, self.repo)
        self.assertEqual(self.count("capabilities"), 0)
        self.assertEqual(self.count("projects"), 0)

    def test_oversized_rescan_preserves_previous_snapshot(self):
        self.write("src/a.py", "x = 1\n")
        self.write("requirements.txt", "requests==2.0\n")
        self.write_manifest(manifest())
        cli.scan(self.db, self.repo)
        before = self.state()
        self.assertEqual(self.count("capabilities"), 1)
        self.write_manifest(manifest(), pad=cli.MAX_BYTES)
        with self.assertRaises(ValueError):
            cli.scan(self.db, self.repo)
        self.assertEqual(self.state(), before)
        self.assertEqual(self.count("capabilities"), 1)

    def test_corrected_manifest_scans_again(self):
        self.write("src/a.py", "x = 1\n")
        self.write_manifest(manifest(), pad=cli.MAX_BYTES)
        with self.assertRaises(ValueError):
            cli.scan(self.db, self.repo)
        self.write_manifest(manifest())
        self.assertEqual(cli.scan(self.db, self.repo)["capability_count"], 1)

    def test_removing_the_manifest_clears_capabilities(self):
        self.write("src/a.py", "x = 1\n")
        path = self.write_manifest(manifest())
        cli.scan(self.db, self.repo)
        path.unlink()
        self.assertEqual(cli.scan(self.db, self.repo)["capability_count"], 0)

    def test_other_oversized_files_are_still_skipped(self):
        self.write("requirements.txt", "a" * (cli.MAX_BYTES + 1))
        res = cli.scan(self.db, self.repo)
        self.assertIn(
            {"path": "requirements.txt", "reason": "size_limit"}, res["skipped"]
        )


class ReferenceBudgetTests(Base):  # R7
    def test_references_count_against_the_scan_budget(self):
        refs = []
        for i in range(9):
            refs.append(f"docs/r{i}.md")
            self.write(f"docs/r{i}.md", b"x" * 250_000)
        self.write("src/a.py", "x = 1\n")
        self.write_manifest(manifest(refs=refs))
        with self.assertRaisesRegex(ValueError, "budget"):
            cli.scan(self.db, self.repo)
        self.assertEqual(self.count("capabilities"), 0)

    def test_failed_budget_scan_preserves_previous_snapshot(self):
        self.write("src/a.py", "x = 1\n")
        self.write_manifest(manifest())
        cli.scan(self.db, self.repo)
        before = self.state()
        refs = []
        for i in range(9):
            refs.append(f"docs/r{i}.md")
            self.write(f"docs/r{i}.md", b"x" * 250_000)
        self.write_manifest(manifest(refs=refs))
        with self.assertRaises(ValueError):
            cli.scan(self.db, self.repo)
        self.assertEqual(self.state(), before)

    def test_repeated_references_are_read_once(self):
        self.write("src/a.py", b"x" * 200_000)
        self.write_manifest(manifest(refs=["src/a.py"] * 5))
        real_read = safe_io.read_bytes
        reads = []

        def spy(root, relative, limit):
            if relative.endswith("a.py"):
                reads.append(1)
            return real_read(root, relative, limit)

        with mock.patch.object(safe_io, "read_bytes", spy):
            res = cli.scan(self.db, self.repo)
        self.assertEqual(res["capability_count"], 1)
        self.assertEqual(len(reads), 1)

    def test_references_within_budget_still_work(self):
        self.write("src/a.py", "x = 1\n")
        self.write("docs/r.md", "ref\n")
        self.write_manifest(manifest(refs=["docs/r.md"]))
        cli.scan(self.db, self.repo)
        payload = json.loads(
            self.db.execute("SELECT payload FROM capabilities").fetchone()[0]
        )
        self.assertEqual(
            payload["references"][0]["file_sha256"],
            hashlib.sha256(b"ref\n").hexdigest(),
        )


class SharedReadTests(
    Base
):  # R7 follow-up: one read per file per scan, shared with the main scan
    NAMES = (
        "README.md",
        "CLAUDE.md",
        "CODEOWNERS",
        "azure-pipelines-a.yml",
        "azure-pipelines-b.yml",
    )

    def fixture(self, refs=None):
        for name in self.NAMES:
            self.write(name, "#" + "x" * 239_999)
        self.write("src.py", "x=1\n")
        self.write_manifest(
            manifest(entry="src.py", refs=self.NAMES if refs is None else refs)
        )

    def count_opens(self):
        """Count repository file reads by file name (all scan reads go through safe_io)."""
        real_read, opens = safe_io.read_bytes, {}

        def spy(root, relative, limit):
            data = real_read(
                root, relative, limit
            )  # missing candidates raise, uncounted
            name = relative.rsplit("/", 1)[-1]
            opens[name] = opens.get(name, 0) + 1
            return data

        patcher = mock.patch.object(safe_io, "read_bytes", spy)
        patcher.start()
        self.addCleanup(patcher.stop)
        return opens

    def test_files_shared_with_the_main_scan_are_read_once(self):
        self.fixture()
        opens = self.count_opens()
        res = cli.scan(self.db, self.repo)
        # The manifest's capability, plus one declared_ci_workflow per pipeline in NAMES.
        self.assertEqual(res["capability_count"], 3)
        for name in self.NAMES:
            self.assertEqual(opens[name], 1, name)

    def test_references_match_candidates_before_and_after_the_manifest(self):
        # 'CLAUDE.md' sorts before the manifest, 'azure-pipelines-*' sorts before it, 'README.md' too;
        # 'requirements.txt' is a main candidate that sorts after it.
        self.write("requirements.txt", "requests\n")
        self.fixture(refs=["CLAUDE.md", "requirements.txt", "README.md"])
        opens = self.count_opens()
        cli.scan(self.db, self.repo)
        for name in ("CLAUDE.md", "requirements.txt", "README.md"):
            self.assertEqual(opens[name], 1, name)
        payload = json.loads(
            self.db.execute("SELECT payload FROM capabilities").fetchone()[0]
        )
        shas = {r["path"]: r["file_sha256"] for r in payload["references"]}
        self.assertEqual(
            shas["requirements.txt"], hashlib.sha256(b"requests\n").hexdigest()
        )

    def test_repeated_references_across_capabilities_are_read_once(self):
        self.write("src.py", "x=1\n")
        self.write("docs/big.md", b"x" * 200_000)
        doc = manifest(entry="src.py", refs=["docs/big.md"])
        second = json.loads(json.dumps(doc["capabilities"][0]))
        second["id"] = "cap-two"
        doc["capabilities"].append(second)
        self.write_manifest(doc)
        opens = self.count_opens()
        cli.scan(self.db, self.repo)
        self.assertEqual(opens["big.md"], 1)

    def test_real_exhaustion_still_fails_and_preserves_state(self):
        self.write("src.py", "x=1\n")
        self.write_manifest(manifest(entry="src.py"))
        cli.scan(self.db, self.repo)
        before = self.state()
        for name in self.NAMES:
            self.write(name, "#" + "x" * 239_999)
        extra = []
        for i in range(5):
            extra.append(f"docs/e{i}.md")
            self.write(f"docs/e{i}.md", b"x" * 250_000)
        self.write_manifest(manifest(entry="src.py", refs=list(self.NAMES) + extra))
        with self.assertRaisesRegex(ValueError, "budget|Total"):
            cli.scan(self.db, self.repo)
        self.assertEqual(self.state(), before)

    def test_oversized_reference_is_reported_not_hashed(self):
        self.write("src.py", "x=1\n")
        self.write("docs/huge.md", b"x" * (cli.MAX_BYTES + 10))
        self.write_manifest(manifest(entry="src.py", refs=["docs/huge.md"]))
        cli.scan(self.db, self.repo)
        payload = json.loads(
            self.db.execute("SELECT payload FROM capabilities").fetchone()[0]
        )
        self.assertEqual(
            payload["references"][0]["path_status"],
            "observed_local_file_over_size_limit",
        )
        self.assertIsNone(payload["references"][0]["file_sha256"])


class PathIdentityTests(Base):  # R8
    def test_leading_space_path_is_rejected_not_aliased(self):
        self.write(" code.py", "EXPECTED\n")
        self.write("code.py", "DIFFERENT\n")
        self.write_manifest(manifest(entry=" code.py"))
        with self.assertRaisesRegex(ValueError, "whitespace"):
            cli.scan(self.db, self.repo)

    def test_trailing_space_and_reference_paths_are_rejected(self):
        self.write("code.py", "x\n")
        self.write_manifest(manifest(entry="code.py "))
        with self.assertRaises(ValueError):
            cli.scan(self.db, self.repo)
        self.write_manifest(manifest(entry="code.py", refs=[" code.py"]))
        with self.assertRaises(ValueError):
            cli.scan(self.db, self.repo)

    def test_inner_spaces_keep_their_identity(self):
        self.write("my dir/code.py", "ONE\n")
        self.write("my  dir/code.py", "TWO\n")
        self.write_manifest(manifest(entry="my  dir/code.py"))
        cli.scan(self.db, self.repo)
        payload = json.loads(
            self.db.execute("SELECT payload FROM capabilities").fetchone()[0]
        )
        self.assertEqual(
            payload["entrypoints"][0]["file_sha256"],
            hashlib.sha256(b"TWO\n").hexdigest(),
        )

    def test_display_text_is_still_trimmed(self):
        self.write("code.py", "x\n")
        doc = manifest(entry="code.py")
        doc["capabilities"][0]["summary"] = "  Does one thing  "
        self.write_manifest(doc)
        cli.scan(self.db, self.repo)
        self.assertEqual(
            self.db.execute("SELECT summary FROM capabilities").fetchone()[0],
            "Does one thing",
        )


if __name__ == "__main__":
    unittest.main()
