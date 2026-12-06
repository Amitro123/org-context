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

    def test_a_tool_named_only_in_values_is_uncovered_not_absent(self):
        # From a pilot: a scanner named only in an env var and a curl/tar install, never as a
        # command's own first word, is a coverage gap, not evidence the repo doesn't use it.
        self.write(
            ".github/workflows/bootstrap.yml",
            "name: Bootstrap\n"
            "on: push\n"
            "jobs:\n"
            "  setup:\n"
            "    env:\n"
            "      GITLEAKS_VERSION: 8.18.0\n"
            "    steps:\n"
            "      - run: |\n"
            "          curl -L https://github.com/gitleaks/gitleaks/releases/download/v8/gitleaks.tar.gz -o g.tar.gz\n"
            "          tar -xzf g.tar.gz\n",
        )
        self.scan()
        context = Context(self.db_path)
        try:
            result = find_capabilities(context, {"query": "gitleaks"})
        finally:
            context.close()
        self.assertEqual(result["results"], [])
        self.assertEqual(result["uncovered_tokens"], ["gitleaks"])
        self.assertIn("not indexed", result["uncovered_semantics"])
        self.assertIn("not the same as not present", result["uncovered_semantics"])
        self.assertTrue(
            any("not indexed by design" in u for u in result["unknowns"])
        )

    def test_a_two_word_query_gets_a_near_miss_not_a_silent_zero(self):
        # From a pilot: "eval gate" (two words) returned 0 hits while "eval" alone matched, with
        # no signal that one word of the query was the gap, not the whole query.
        self.write(
            ".github/workflows/governance-eval.yml",
            "name: Governance eval\n"
            "on: push\n"
            "jobs:\n"
            "  evaluation:\n"
            "    name: evaluation (in-tree-eval)\n"
            "    steps:\n"
            "      - run: pytest modules/evaluation\n",
        )
        self.scan()
        context = Context(self.db_path)
        try:
            out = find_capabilities(context, {"query": "eval gate"})
        finally:
            context.close()
        self.assertEqual(out["results"], [])
        self.assertIn("uncovered_tokens", out)
        self.assertIn("gate", out["uncovered_tokens"])
        partial_ids = [p["capability_id"] for p in out.get("partial_matches", [])]
        self.assertIn("ci.governance-eval", partial_ids)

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

    def test_heredoc_body_is_not_read_as_commands(self):
        # From a pilot: a step wrote an inline Python failure body via a heredoc, then posted
        # it with gh. The heredoc's own source (import, raise, payload, continue, the local
        # def name, and its EOF marker) is data, not a program.
        out = ci_surface.extract(
            "jobs:\n  a:\n    steps:\n      - run: |\n"
            "          python - <<'EOF'\n"
            "          import sys\n"
            "          payload = {}\n"
            "          def write_failure_body():\n"
            "              raise SystemExit(1)\n"
            "          continue\n"
            "          EOF\n"
            "          gh pr comment 1 --body x\n",
            "github",
        )
        self.assertEqual(out["programs"], ["python", "gh"])

    def test_heredoc_with_dash_and_quoted_delimiter_is_skipped(self):
        # "cat" is a filtered builtin regardless; what matters is that the heredoc body
        # ("raise_something_else") never becomes its own program.
        out = ci_surface.extract(
            "jobs:\n  a:\n    steps:\n      - run: |\n"
            "          cat <<-\"DONE\" >> out.txt\n"
            "          raise_something_else\n"
            "          \tDONE\n"
            "          real-tool\n",
            "github",
        )
        self.assertEqual(out["programs"], ["real-tool"])

    def test_security_named_workflow_without_a_scanner_is_described_accurately(self):
        # From a pilot: `governance-security.yml` is security-named but only bootstraps, tests
        # and lints; org-context's own programs list already said so, but nothing called that
        # out, so an agent trusting the title alone would name the wrong component.
        summary, responsibility, _ = ci_surface.describe(
            ".github/workflows/governance-security.yml",
            ci_surface.extract(
                "name: Governance security\non: push\njobs:\n  check:\n    steps:\n"
                "      - run: pip install -r requirements.txt\n"
                "      - run: pytest -q\n"
                "      - run: ruff check .\n",
                "github",
            ),
            [],
        )
        self.assertEqual(summary, "Governance security")
        self.assertIn("no recognized scanner tool", responsibility)
        self.assertIn("pytest", responsibility)

    def test_security_named_workflow_with_a_scanner_gets_no_caveat(self):
        _, responsibility, _ = ci_surface.describe(
            ".github/workflows/security.yml",
            ci_surface.extract(
                "name: Security\non: push\njobs:\n  scan:\n    steps:\n"
                "      - run: semgrep --config auto\n",
                "github",
            ),
            [],
        )
        self.assertNotIn("no recognized scanner tool", responsibility)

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
