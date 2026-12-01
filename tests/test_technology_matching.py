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


class TechnologyMatchingTests(Fixture):  # P2: exact token, near-miss hints
    def find(self, technology, **extra):
        return discovery_call(
            self.context, "find_projects_using", {"technology": technology, **extra}
        )

    def test_exact_name_matches_and_documents_how(self):
        result = self.find("azure-monitor-ingestion")
        self.assertEqual(
            [r["name"] for r in result["results"]], ["azure-monitor-ingestion"]
        )
        self.assertIn("exact declared package name", result["matching"])
        self.assertEqual(
            [r["name"] for r in self.find("Azure_Monitor.Ingestion")["results"]],
            ["azure-monitor-ingestion"],
        )

    def test_shorthand_is_empty_with_near_miss_hint_not_a_match(self):
        result = self.find("azure-monitor")
        self.assertEqual(result["results"], [])
        names = [
            (n["ecosystem"], n["name"]) for n in result["near_miss_hints"]["names"]
        ]
        self.assertEqual(names, [("python", "azure-monitor-ingestion")])
        self.assertTrue(result["near_miss_hints"]["semantics"])
        self.assertTrue(result["matching"] and result["unknowns"])

    def test_product_family_without_a_package_has_no_hints(self):
        result = self.find("opentelemetry")
        self.assertEqual(result["results"], [])
        self.assertEqual(result["near_miss_hints"]["names"], [])
        self.assertTrue(result["unknowns"])

    def test_hints_respect_ecosystem_wildcards_and_paging(self):
        self.assertEqual(
            self.find("azure-monitor", ecosystem="npm")["near_miss_hints"]["names"], []
        )
        self.assertEqual(self.find("%")["near_miss_hints"]["names"], [])
        self.assertEqual(self.find("a_b%c")["near_miss_hints"]["names"], [])
        self.assertNotIn("near_miss_hints", self.find("azure-monitor", offset=1))
        self.assertNotIn("near_miss_hints", self.find("azure-monitor-ingestion"))
