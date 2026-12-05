"""CI workflows and pipelines as capabilities (declared_ci_workflow). Synthetic fixtures.

From a pilot: a monorepo's security scan and evaluation gate ran only in CI, so find_capabilities
returned nothing for "security" and no result linked the gate to the pipeline that calls it.
Values in a workflow (env, with, inputs, if, command arguments, URLs) are where tokens live; only
declared structure is stored.
"""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from org_context import ci_surface, cli
from org_context.capabilities import find_capabilities
from org_context.inventory_context import Context

WORKFLOW = """\
name: Governance security
on:
  push:
  pull_request:
jobs:
  scan:
    name: Secret scan
    runs-on: ubuntu-latest
    container: ghcr.io/example/scanner:1.2
    env:
      API_TOKEN: SECRET_ENV
    steps:
      - uses: actions/checkout@v4
      - name: Run gitleaks
        run: |
          TOKEN=SECRET_ASSIGN gitleaks detect --token SECRET_ASSIGNED_ARG
          gitleaks detect --report-path out.json --password SECRET_ARG
      - name: Semgrep
        run: docker run --rm returntocorp/semgrep semgrep --config SECRET_DOCKER_ARG
      - run: python modules/evaluation/run_gate.py --key SECRET_KEY https://SECRET_HOST.invalid/x
        if: ${{ secrets.SECRET_IF }}
        with:
          token: SECRET_WITH
      - run: $SECRET_VAR_PROGRAM --flag
      - run: tool --out SECRET_SLASH/not-in-repo.txt
      - run: curl -H "Authorization: SECRET_HEADER" https://example.invalid
"""

PIPELINE = """\
trigger:
- main
stages:
- stage: Gate
  displayName: Evaluation gate
  jobs:
  - job: run_eval
    steps:
    - task: Bash@3
      inputs:
        script: promptfoo eval --api-key SECRET_INPUT
    - script: npx --registry SECRET_REGISTRY promptfoo eval
      displayName: Promptfoo
    - template: modules/evaluation/templates/gate.yml@self
      parameters:
        key: SECRET_PARAM
"""

SECRETS = [
    "SECRET_ENV",
    "SECRET_ASSIGN",
    "SECRET_ASSIGNED_ARG",
    "SECRET_ARG",
    "SECRET_DOCKER_ARG",
    "SECRET_KEY",
    "SECRET_HOST",
    "SECRET_IF",
    "SECRET_WITH",
    "SECRET_VAR_PROGRAM",
    "SECRET_HEADER",
    "SECRET_INPUT",
    "SECRET_REGISTRY",
    "SECRET_PARAM",
    "SECRET_SLASH",
    "API_TOKEN",
    "Authorization",
    "example.invalid",
]


class CiSurfaceScanTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "mono"
        self.root.mkdir()
        self.db_path = self.base / "inv.sqlite"

    def write(self, rel, text):
        path = self.root.joinpath(*rel.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def scan(self, root=None):
        db = cli.connect(self.db_path)
        try:
            return cli.scan(db, root or self.root)
        finally:
            db.close()

    def find(self, query):
        context = Context(self.db_path)
        try:
            return find_capabilities(context, {"query": query})["results"]
        finally:
            context.close()

    def fixture(self):
        self.write(".github/workflows/security.yml", WORKFLOW)
        self.write("azure-pipelines.yml", PIPELINE)
        self.write("modules/evaluation/run_gate.py", "print()\n")
        self.write("modules/evaluation/templates/gate.yml", "steps: []\n")

    def test_ci_structure_is_searchable(self):
        self.fixture()
        result = self.scan()
        for query in ("security", "semgrep", "gitleaks", "secret scan"):
            ids = [r["capability_id"] for r in self.find(query)]
            self.assertEqual(ids, ["ci.security"], query)
        # The pipeline that calls the gate's template, by the path it names.
        (row,) = self.find("evaluation templates")
        self.assertEqual(row["capability_id"], "ci.azure-pipelines")
        self.assertEqual(row["declaration_source"], "declared_ci_workflow")
        self.assertIn(
            "modules/evaluation/templates/gate.yml",
            [r["path"] for r in row["references"]],
        )
        # promptfoo is found as the program the Bash@3 task's script starts; after
        # `npx --registry <value>` it is not taken, since the option's value may come first.
        (row,) = self.find("promptfoo")
        self.assertNotIn("npx promptfoo", row["responsibility"])
        self.assertEqual(self.find("zzqxnotaword"), [])
        cov = result["coverage"]["ci_workflows"]
        self.assertEqual(cov["indexed"], 2)
        self.assertEqual(cov["extraction_rules"], ci_surface.EXTRACTION_RULES)
        # npx --registry <value>: the launcher's package is not identifiable, and is counted.
        self.assertEqual(cov["program_target_not_identified"], 1)

    def test_values_are_never_stored_or_served(self):
        self.fixture()
        result = self.scan()
        db = cli.connect(self.db_path)
        try:
            stored = json.dumps(
                [
                    [list(r) for r in db.execute("SELECT * FROM " + t)]
                    for t in (
                        "capabilities",
                        "evidence",
                        "scan_coverage",
                        "dependencies",
                    )
                ]
            )
        finally:
            db.close()
        context = Context(self.db_path)
        try:
            served = json.dumps(
                [
                    find_capabilities(context, {"query": "ci"}),
                    context.call("project_card", {"project_id": result["project_id"]}),
                ]
            )
        finally:
            context.close()
        # Positive controls: the declared structure is there.
        for kept in (
            "Secret scan",
            "actions/checkout",
            "returntocorp/semgrep",
            "ghcr.io/example/scanner:1.2",
            "gitleaks",
            "modules/evaluation/run_gate.py",
            "Bash@3",
            "promptfoo",
        ):
            self.assertIn(kept, stored, kept)
            self.assertIn(kept, served, kept)
        for secret in SECRETS:
            self.assertNotIn(secret, stored, secret)
            self.assertNotIn(secret, served, secret)

    def test_ids_do_not_collide(self):
        self.write(".github/workflows/ci.yml", "name: a\non: push\n")
        self.write(".github/workflows/ci.yaml", "name: b\non: push\n")
        self.scan()
        ids = sorted(r["capability_id"] for r in self.find("ci"))
        self.assertEqual(ids, ["ci.ci", "ci.ci-2"])

    def test_bounds_are_counted(self):
        jobs = "".join(f"  j{i:03d}:\n    runs-on: x\n" for i in range(60))
        self.write(".github/workflows/many.yml", "on: push\njobs:\n" + jobs)
        cov = self.scan()["coverage"]["ci_workflows"]
        self.assertEqual(cov["truncated"][".github/workflows/many.yml"]["jobs"], 10)

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_github_workflows_in_a_subdirectory_are_not_active(self):
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.write(
            "modules/evaluation/.github/workflows/gate.yml", "name: gate\non: push\n"
        )
        self.write("modules/evaluation/azure-pipelines.yml", "trigger:\n- main\n")
        self.scan(self.root / "modules" / "evaluation")
        rows = {r["capability_id"]: r for r in self.find("ci")}
        self.assertIn("Not run by GitHub", rows["ci.gate"]["responsibility"])
        self.assertNotIn(
            "Not run by GitHub", rows["ci.azure-pipelines"]["responsibility"]
        )


class ExtractTests(unittest.TestCase):
    def test_a_command_starting_with_an_assignment_or_variable_is_skipped(self):
        out = ci_surface.extract(
            "jobs:\n  a:\n    steps:\n      - run: |\n"
            "          A=1 secret-tool x\n          $TOOL y\n          ${{ inputs.t }} z\n"
            "          echo hi\n          real-tool\n",
            "github",
        )
        self.assertEqual(out["programs"], ["real-tool"])

    def test_a_launcher_package_read_by_known_syntax_is_kept(self):
        out = ci_surface.extract(
            "jobs:\n  a:\n    steps:\n      - run: npx -y promptfoo eval\n", "github"
        )
        self.assertEqual(out["programs"], ["npx", "npx promptfoo"])

    def test_docker_image_after_an_unknown_option_is_not_taken(self):
        out = ci_surface.extract(
            "jobs:\n  a:\n    steps:\n      - run: docker run -e SECRET_E img\n",
            "github",
        )
        self.assertEqual(out["images"], [])
        self.assertEqual(out["program_target_not_identified"], 1)

    def test_on_as_a_list_or_scalar(self):
        for text, events in (
            ("on: push\n", ["push"]),
            ("on: [push, pull_request]\n", ["push", "pull_request"]),
            ("on:\n  - push\n  - schedule\n", ["push", "schedule"]),
        ):
            with self.subTest(text=text):
                self.assertEqual(ci_surface.extract(text, "github")["events"], events)


if __name__ == "__main__":
    unittest.main()
