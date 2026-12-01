"""Issue #18 fixtures: CI launcher coverage, honest workflow cards, unindexed IaC/OTEL hints, API errors.

The fixture approximates a Python + Azure DevOps / GitHub Actions observability repository using only
synthetic files. Nothing here analyses collector, OpenTelemetry or infrastructure files.
"""

from collections import Counter
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from org_context import cli
from org_context.capabilities import find_capabilities
from org_context.ci_installs import ci_install_declarations
from org_context.inventory_context import Context, EVIDENCE_KINDS
from org_context.mcp_server import Session
from org_context.discovery import call as discovery_call

ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = "azure-monitor-ingestion==1.0.3\nPyYAML==6.0.1\nopenai==1.30.0\n"
AZURE = (
    "trigger: none\nsteps:\n"
    "- script: python -m pip install -r requirements.txt\n"
    "- script: |\n"
    "    az deployment group create --template-file infra/main.bicep\n"
    "    cp collector/config.azure.yaml $(Build.ArtifactStagingDirectory)/config.yaml\n"
    "    az containerapp update --name app --image registry.example/app:1\n"
)
AZURE_EXTRA = "steps:\n- script: py -m pip install --disable-pip-version-check -r requirements.txt\n"
GITHUB = "name: ci\non: push\njobs:\n  t:\n    steps:\n    - run: pip install PyYAML\n    - run: pip install -r requirements.txt\n"


def extract(text, flavor="github"):
    notes = Counter()
    rows = ci_install_declarations(text, flavor, "ci-install:x", notes)
    return [(r[0], r[1], r[2]) for r in rows], notes


def steps(command):
    return "jobs:\n  t:\n    steps:\n    - run: %s\n" % command


class Fixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "observability"
        self.repo.mkdir()
        for name, text in (
            ("requirements.txt", REQUIREMENTS),
            ("azure-pipelines.yml", AZURE),
            ("azure-pipelines-extra.yml", AZURE_EXTRA),
            (".github/workflows/ci.yml", GITHUB),
            ("README.md", "# observability\n"),
        ):
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.db_path = self.root / "inventory.sqlite"
        self.db = cli.connect(self.db_path)
        self.addCleanup(self.db.close)
        self.result = cli.scan(self.db, self.repo)
        self.pid = self.result["project_id"]
        self.context = Context(self.db_path)
        self.addCleanup(self.context.close)

    def card(self, **extra):
        return self.context.call("project_card", {"project_id": self.pid, **extra})

    def omitted(self, path):
        return {
            x["reason"]: x["count"]
            for x in self.result["coverage"]["omitted_declarations"]
            if x["path"] == path
        }


if __name__ == "__main__":
    unittest.main()


class ApiFootgunTests(Fixture):  # P3
    def test_evidence_kind_error_lists_kinds_and_where_dependencies_are(self):
        with self.assertRaises(ValueError) as caught:
            self.card(evidence_kind="dependency")
        message = str(caught.exception)
        for kind in EVIDENCE_KINDS:
            self.assertIn(kind, message)
        self.assertIn("dependencies are the root dependencies array", message)

    def test_evidence_limit_error_states_the_maximum(self):
        with self.assertRaisesRegex(ValueError, "1..20"):
            self.card(evidence_limit=21)

    def test_blueprint_extra_property_is_named(self):
        with self.assertRaises(ValueError) as caught:
            self.context.call(
                "get_reference_blueprint", {"project_id": self.pid, "capability": "x"}
            )
        self.assertIn("Unexpected properties: capability", str(caught.exception))
        self.assertIn("project_id only", str(caught.exception))
        with self.assertRaisesRegex(ValueError, "valid project_id"):
            self.context.call("get_reference_blueprint", {"capability": "x"})

    def test_card_extra_property_is_named_without_echoing_values(self):
        with self.assertRaises(ValueError) as caught:
            self.card(secret_token="VALUE_NOT_ECHOED")
        self.assertIn("secret_token", str(caught.exception))
        self.assertNotIn("VALUE_NOT_ECHOED", str(caught.exception))
        with self.assertRaises(ValueError) as caught:
            self.context.call("project_card", {"project_id": self.pid, "bad name!": 1})
        self.assertIn("<invalid name>", str(caught.exception))

    def test_single_scan_root_shared_dependencies_is_expected_empty(self):
        result = discovery_call(self.context, "shared_dependencies", {})
        self.assertEqual(result["groups"], [])
        self.assertIs(result["single_scan_root"], True)
        self.assertIn("Only one scan root", " ".join(result["unknowns"]))

    def test_default_tool_list_has_no_evidence_body_tool(self):
        names = [t["name"] for t in Session(self.context).tools]
        self.assertNotIn("read_evidence", names)
        descriptions = {
            t["name"]: t["description"] for t in Session(self.context).tools
        }
        self.assertTrue(descriptions["find_projects_using"])
        self.assertIn("deploy", descriptions["project_card"])
        self.assertTrue(descriptions["find_capabilities"])


class SelfTestAndDocsTests(Fixture):
    def test_self_test_prints_tools_and_exits_zero(self):
        done = subprocess.run(
            [
                sys.executable,
                "-m",
                "org_context.mcp_server",
                "--db",
                str(self.db_path),
                "--self-test",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        info = json.loads(done.stdout)
        self.assertIn("find_projects_using", info["tools"])
        self.assertNotIn("read_evidence", info["tools"])

    def test_skill_and_readme_state_the_limits(self):
        skill = (ROOT / "skills" / "org-context-discovery" / "SKILL.md").read_text(
            encoding="utf-8"
        )
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for phrase in (
            "empty `references`",
            "not indexed",
            "collector",
            "exact",
            "single scan root",
            "evidence_limit",
            "near_miss_hints",
            "Reload Window",
            "--self-test",
            "-r",
            "does not exist",
        ):
            self.assertIn(phrase, skill, phrase)
        for phrase in (
            "py -m pip",
            "not_indexed_path_patterns_suggested",
            "near_miss_hints",
            "--self-test",
        ):
            self.assertIn(phrase, readme, phrase)
