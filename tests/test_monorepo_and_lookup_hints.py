"""Hints found on a pilot of a two-package monorepo; every name here is synthetic.

- A `pip install` inside a script in a `run` block is counted, not silently skipped.
- find_projects_using points at related declared names (an npx binary vs. its package) and at
  GitHub Actions that workflows reference, since neither is a dependency row.
- A scan of a root with packages one level down suggests those folders as roots.
"""

import contextlib
import json
import os
import sqlite3
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

from org_context import cli, coverage_hints, inventory_status
from org_context.ci_installs import ci_install_declarations
from org_context.coverage_hints import MAX_SUGGESTED_ROOTS, nested_package_roots
from org_context.inventory_context import Context

GH = ".github/workflows/ci.yml"

SCRIPT_STEP = (
    "jobs:\n  t:\n    steps:\n"
    "      - uses: actions/checkout@v4\n"
    "      - uses: example-org/secret-scan-action@v2\n"
    "      - run: npx widgetctl install\n"
    "      - run: |\n"
    "          python - <<'PY'\n"
    "          import subprocess, sys\n"
    "          subprocess.check_call([sys.executable, '-m', 'pip', 'install', 'lintkit'])\n"
    "          PY\n"
    "      - run: node -e \"require('child_process').execSync('npm install fmtkit')\"\n"
    "      - run: pip install plainpkg\n"
)


class ScriptInstallTests(unittest.TestCase):
    def test_installs_inside_scripts_are_counted_not_extracted(self):
        notes = Counter()
        rows = ci_install_declarations(SCRIPT_STEP, "github", "ci-install:x", notes)
        self.assertEqual([r[1] for r in rows if r[0] == "python"], ["plainpkg"])
        self.assertNotIn("lintkit", [r[1] for r in rows])
        self.assertNotIn("fmtkit", [r[1] for r in rows])
        self.assertEqual(notes["ci_install_in_script"], 2)

    def test_plain_shell_installs_are_not_counted_as_scripts(self):
        notes = Counter()
        text = "jobs:\n  t:\n    steps:\n      - run: pip install a\n      - run: npm i b\n"
        ci_install_declarations(text, "github", "ci-install:x", notes)
        self.assertEqual(notes["ci_install_in_script"], 0)


class Monorepo(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.repo = self.base / "mono"
        self.path = self.base / "inventory.sqlite"

    def write(self, relative, text=""):
        p = self.repo / relative
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def scan(self, root):
        db = cli.connect(self.path)
        try:
            return cli.scan(db, root)
        finally:
            db.close()

    def find(self, technology):
        context = Context(self.path)
        self.addCleanup(context.close)
        return context.call("find_projects_using", {"technology": technology})


class FindProjectsHintTests(Monorepo):
    def setUp(self):
        super().setUp()
        self.write(GH, SCRIPT_STEP)
        self.write(
            "package.json",
            '{"name": "web", "devDependencies": {"@example/widgetctl": "1.0.0", '
            '"widgetctl-config": "1.0.0"}}',
        )
        self.result = self.scan(self.repo)

    def test_script_installs_reach_scan_coverage(self):
        omitted = {
            x["reason"]: x["count"]
            for x in self.result["coverage"]["omitted_declarations"]
            if x["path"] == GH
        }
        self.assertEqual(omitted.get("ci_install_in_script"), 2)

    def test_related_names_point_from_a_binary_to_its_package(self):
        found = self.find("widgetctl")
        self.assertEqual(
            {r["name"] for r in found["results"]}, {"widgetctl"}
        )  # the npx binary, stored under its own name
        related = found["related_names"]
        self.assertEqual(
            [(n["ecosystem"], n["name"]) for n in related["names"]],
            [("npm", "@example/widgetctl"), ("npm", "widgetctl-config")],
        )
        self.assertIn("not matches", related["semantics"])

    def test_workflow_actions_are_found_by_owner_repo_or_both(self):
        for token in (
            "secret-scan-action",
            "example-org",
            "Example-Org/Secret-Scan-Action",
        ):
            found = self.find(token)
            self.assertEqual(found["results"], [], token)
            matches = found["workflow_action_matches"]["matches"]
            self.assertEqual(
                [(m["path"], m["reference"]) for m in matches],
                [(GH, "example-org/secret-scan-action@v2")],
                token,
            )
            self.assertTrue(any("GitHub Action" in u for u in found["unknowns"]))
        self.assertEqual(
            self.find("checkout")["workflow_action_matches"]["matches"][0]["reference"],
            "actions/checkout@v4",
        )

    def test_no_hint_blocks_without_a_related_match(self):
        found = self.find("nothing-like-this")
        self.assertNotIn("workflow_action_matches", found)
        self.assertNotIn("related_names", found)
        # Partial words of an action name are not matches.
        self.assertNotIn("workflow_action_matches", self.find("secret"))


class NestedRootTests(Monorepo):
    def test_scan_suggests_package_folders_and_skips_the_rest(self):
        self.write("README.md", "# mono\n")
        self.write("backend/pyproject.toml", "[project]\nname='api'\n")
        self.write("frontend/package.json", '{"name": "web"}')
        self.write("packages/shared/requirements.txt", "requests==2.0\n")
        self.write("docs/index.md", "# docs\n")
        self.write("node_modules/dep/package.json", "{}")
        self.write(".hidden/pyproject.toml", "")
        self.write("deep/inner/pyproject.toml", "")
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "package.json").write_text("{}", encoding="utf-8")
        # Windows without symlink rights: the rest of the test still runs.
        with contextlib.suppress(OSError):
            os.symlink(outside, self.repo / "linked", target_is_directory=True)
        coverage = self.scan(self.repo)["coverage"]
        hint = coverage["nested_package_roots_suggested"]
        self.assertEqual(
            hint["paths"], ["backend", "frontend", "deep/inner", "packages/shared"]
        )
        self.assertFalse(hint["truncated"])
        self.assertIn("not discovered", hint["semantics"])
        inner = self.scan(self.repo / "backend")["coverage"]
        self.assertEqual(inner["nested_package_roots_suggested"]["paths"], [])

    def test_packages_outside_conventional_folders_are_suggested(self):
        # From a pilot: modules/<name> and samples/<group>/<name> got no suggestion, because only
        # packages/, apps/, services/ and libs/ were searched below the first level.
        self.write("pyproject.toml", "[project]\nname='mono'\n")
        self.write("modules/evaluation/pyproject.toml", "[project]\nname='ev'\n")
        self.write("samples/redteam/case-a/package.json", '{"name": "a"}')
        self.write("samples/redteam/case-b/requirements.txt", "x\n")
        self.write("a/b/c/d/e/pyproject.toml", "")  # below MAX_DEPTH
        self.write("packages/README.md", "# none\n")
        hint = self.scan(self.repo)["coverage"]["nested_package_roots_suggested"]
        self.assertEqual(
            hint["paths"],
            [
                "modules/evaluation",
                "samples/redteam/case-a",
                "samples/redteam/case-b",
            ],
        )
        self.assertEqual(hint["max_depth"], 4)
        self.assertFalse(hint["truncated"])

    def test_scans_with_the_older_search_are_flagged_for_rescan(self):
        self.write("pyproject.toml", "[project]\nname='mono'\n")
        self.scan(self.repo)
        db = sqlite3.connect(self.path)
        try:
            payload = json.loads(
                db.execute("SELECT payload FROM scan_coverage").fetchone()[0]
            )
            del payload["nested_package_roots_suggested"]
            db.execute("UPDATE scan_coverage SET payload=?", (json.dumps(payload),))
            db.commit()
        finally:
            db.close()
        context = Context(self.path)
        try:
            status = inventory_status.status(context, {})
        finally:
            context.close()
        self.assertIn("nested_package_roots_suggested.max_depth", json.dumps(status))

    def test_an_exhausted_listing_budget_is_reported(self):
        for i in range(30):
            self.write(f"wide/d{i:02d}/x.txt", "")
        with mock.patch.object(coverage_hints, "MAX_DIRS_LISTED", 10):
            hint = nested_package_roots(self.repo)
        self.assertTrue(hint["truncated"])

    def test_suggestions_are_bounded(self):
        for i in range(MAX_SUGGESTED_ROOTS + 5):
            self.write(f"packages/p{i:02d}/package.json", "{}")
        hint = nested_package_roots(self.repo)
        self.assertEqual(len(hint["paths"]), MAX_SUGGESTED_ROOTS)
        self.assertTrue(hint["truncated"])


class ProvidedByTests(Monorepo):
    """A dependency on an internal package points at the scanned project that publishes it."""

    def setUp(self):
        super().setUp()
        self.write("lib/pyproject.toml", '[project]\nname = "Example_Util"\n')
        self.write("ui/package.json", '{"name": "@Example/Widgets"}')
        self.write("app/requirements.txt", "example-util==1.0\n")
        self.write("app/package.json", '{"dependencies": {"@example/widgets": "^2"}}')
        for part in ("lib", "ui", "app"):
            self.scan(self.repo / part)

    def test_both_ecosystems_name_their_provider(self):
        for token, eco, provider in (
            ("example.util", "python", "lib"),
            ("@example/widgets", "npm", "ui"),
        ):
            found = self.find(token)
            self.assertEqual([r["project_name"] for r in found["results"]], ["app"])
            self.assertEqual(
                [
                    (p["project_name"], p["ecosystem"], p["path"])
                    for p in found["provided_by"]["projects"]
                ],
                [
                    (
                        provider,
                        eco,
                        "pyproject.toml" if eco == "python" else "package.json",
                    )
                ],
            )
            self.assertIn("by name only", found["provided_by"]["semantics"])

    def test_provider_without_consumers_and_ecosystem_filter(self):
        self.write("app/requirements.txt", "")
        self.write("app/package.json", "{}")
        self.scan(self.repo / "app")
        found = self.find("example-util")
        self.assertEqual(found["results"], [])
        self.assertEqual(found["provided_by"]["projects"][0]["project_name"], "lib")
        self.assertTrue(any("provided_by" in u for u in found["unknowns"]))
        context = Context(self.path)
        self.addCleanup(context.close)
        npm_only = context.call(
            "find_projects_using", {"technology": "example-util", "ecosystem": "npm"}
        )
        self.assertNotIn("provided_by", npm_only)

    def test_invalid_names_are_not_recorded(self):
        self.write("bad/pyproject.toml", '[project]\nname = "-bad name-"\n')
        self.write("bad2/package.json", '{"name": ["not", "a", "string"]}')
        for part in ("bad", "bad2"):
            coverage = self.scan(self.repo / part)["coverage"]
            self.assertEqual(coverage["declared_package_names"], [])


if __name__ == "__main__":
    unittest.main()
