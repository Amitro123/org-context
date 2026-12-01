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


class LauncherCoverageTests(Fixture):  # P1: py -m pip
    def test_requirements_installs_are_counted_for_every_pip_style(self):
        for path in (
            "azure-pipelines.yml",
            "azure-pipelines-extra.yml",
            ".github/workflows/ci.yml",
        ):
            self.assertEqual(
                self.omitted(path).get("ci_install_requirements_file"), 1, path
            )
        self.assertIn("azure-pipelines-extra.yml", self.result["coverage"]["checked"])

    def test_packages_still_come_from_requirements_txt(self):
        runtime = {
            d["name"] for d in self.card()["dependencies"] if d["scope"] == "runtime"
        }
        self.assertEqual(runtime, {"azure-monitor-ingestion", "pyyaml", "openai"})
        ci = {
            (d["name"], d["scope"])
            for d in self.card()["dependencies"]
            if d["scope"].startswith("ci-install:")
        }
        self.assertEqual(ci, {("pyyaml", "ci-install:.github/workflows/ci.yml")})

    def test_launcher_variants(self):
        for command in (
            "py -m pip install -r r.txt",
            "py -3 -m pip install -r r.txt",
            "py -3.11 -m pip install -r r.txt",
            "py -3.11-64 -m pip install -r r.txt",
            "py.exe -m pip install -r r.txt",
            "py -V:3.11 -m pip install -r r.txt",
            "python3.11 -m pip install -r r.txt",
            "python.exe -m pip install -r r.txt",
            "pip3.11 install -r r.txt",
            "py -m pip install --disable-pip-version-check -r r.txt",
        ):
            rows, notes = extract(steps(command))
            self.assertEqual(
                (rows, dict(notes)), ([], {"ci_install_requirements_file": 1}), command
            )

    def test_launcher_packages_are_stored(self):
        rows, _ = extract(steps("py -3.11 -m pip install requests==2.31"))
        self.assertEqual(rows, [("python", "requests", "==2.31")])
        rows, _ = extract(
            "steps:\n- script: py -m pip install --upgrade pip\n", "azure"
        )
        self.assertEqual(rows, [("python", "pip", "")])

    def test_unrecognised_launchers_stay_uncounted(self):
        for command in (
            "/usr/bin/python -m pip install x",
            "uv run pip install x",
            "poetry run pip install x",
            "py -m pytest",
            "pipenv install x",
            "conda install x",
        ):
            self.assertEqual(extract(steps(command)), ([], Counter()), command)
