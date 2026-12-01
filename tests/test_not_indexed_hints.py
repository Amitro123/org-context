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


class NotIndexedHintTests(Fixture):  # P1: OTEL / IaC wall
    def test_card_suggests_unscanned_paths_without_claiming_them(self):
        hint = self.card()["coverage"]["not_indexed_path_patterns_suggested"]
        self.assertIn("collector/**/*.yaml", hint["patterns"])
        self.assertIn("infra/**/*.bicep", hint["patterns"])
        self.assertIn("**/otel*.yaml", hint["patterns"])
        self.assertTrue(hint["semantics"])
        self.assertIn("OpenAPI/IaC analysis", self.result["coverage"]["unsupported"])
        self.assertEqual(self.result["capability_count"], 0)

    def test_no_hint_without_workflows_or_with_indexed_capabilities(self):
        (self.repo / "azure-pipelines.yml").unlink()
        (self.repo / "azure-pipelines-extra.yml").unlink()
        (self.repo / ".github" / "workflows" / "ci.yml").unlink()
        cli.scan(self.db, self.repo)
        self.assertNotIn("not_indexed_path_patterns_suggested", self.card()["coverage"])

    def test_empty_find_capabilities_cannot_be_read_as_absence(self):
        for query in ("otel", "collector", "bicep"):
            result = find_capabilities(self.context, {"query": query})
            self.assertEqual(result["results"], [])
            text = " ".join(result["unknowns"])
            self.assertTrue(result["unknowns"])
            self.assertIn("empty_result", result)
            self.assertIn("collector YAML, Bicep", text)
            self.assertIn(
                "collector/**/*.yaml",
                result["not_indexed_path_patterns_suggested"]["patterns"],
            )

    def test_collector_yaml_is_never_indexed_as_a_capability(self):
        (self.repo / "collector").mkdir()
        (self.repo / "collector" / "config.azure.yaml").write_text(
            "receivers:\n  otlp: {}\n", encoding="utf-8"
        )
        result = cli.scan(self.db, self.repo)
        self.assertEqual(result["capability_count"], 0)
        self.assertNotIn("collector/config.azure.yaml", result["coverage"]["checked"])
