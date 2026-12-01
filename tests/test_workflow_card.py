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


class WorkflowCardTests(Fixture):  # P1: empty references are not "no deploy"
    def test_card_lists_workflows_with_explicit_flags(self):
        card = self.card()
        workflows = [e for e in card["evidence"] if e["kind"] == "workflow"]
        self.assertEqual(len(workflows), 3)
        self.assertEqual(
            card["coverage"]["workflow_body_semantics"], "lexical_references_only"
        )
        self.assertIs(card["coverage"]["deploy_steps_classified"], False)
        for e in workflows:
            self.assertIs(e["workflow_body"]["deploy_steps_not_classified"], True)
            self.assertTrue(
                e["workflow_body"]["note"]
            )  # caveat present; wording is not pinned
            self.assertTrue(
                any("deploy steps" in x for x in e["workflow_body"]["not_extracted"])
            )
        azure = next(e for e in workflows if e["path"] == "azure-pipelines.yml")
        self.assertEqual(azure["workflow_declarations"]["references"], [])
        self.assertIs(
            azure["workflow_declarations"]["deploy_steps_not_classified"], True
        )
        self.assertEqual(
            azure["workflow_declarations"]["body_semantics"], "lexical_references_only"
        )

    def test_path_mentions_are_lexical_and_non_authoritative(self):
        card = self.card(evidence_path="azure-pipelines.yml")
        body = card["evidence"][0]["workflow_body"]
        self.assertEqual(
            {(m["path"], m["kind"]) for m in body["path_mentions"]},
            {
                ("infra/main.bicep", "bicep"),
                ("collector/config.azure.yaml", "collector_config"),
            },
        )
        self.assertIn("not execution", body["path_mentions_semantics"])
        self.assertEqual(
            self.card(evidence_path="azure-pipelines-extra.yml")["evidence"][0][
                "workflow_body"
            ]["path_mentions"],
            [],
        )
        self.assertEqual(self.card()["coverage"]["workflow_path_mentions"], "recorded")

    def test_mentions_are_bounded_and_skip_urls_variables_and_comments(self):
        from org_context.coverage_hints import path_mentions

        lines = "".join(
            "    az deployment group create -f infra/m%d.bicep\n" % i for i in range(30)
        )
        mentions, over = path_mentions("steps:\n- script: |\n" + lines)
        self.assertEqual((len(mentions), over), (20, 10))
        text = (
            "curl https://example.com/collector/config.yaml\n$(Dir)/a.bicep ${{ x }}/b.bicep\n"
            "# infra/commented.bicep\nbicep ../../up.bicep\n"
        )
        self.assertEqual(path_mentions(text)[0], [])

    def test_no_secret_like_text_is_recorded_as_a_mention(self):
        payload = json.dumps(self.card()["evidence"])
        self.assertNotIn("registry.example", payload)

    def test_old_snapshot_without_mentions_says_rescan(self):
        coverage = json.loads(
            self.db.execute("SELECT payload FROM scan_coverage").fetchone()[0]
        )
        coverage.pop("workflow_path_mentions_by_path")
        with self.db:
            self.db.execute(
                "UPDATE scan_coverage SET payload=?", (json.dumps(coverage),)
            )
        card = Context(self.db_path)
        self.addCleanup(card.close)
        result = card.call("project_card", {"project_id": self.pid})
        self.assertEqual(
            result["coverage"]["workflow_path_mentions"], "unknown; rescan required"
        )
        self.assertIs(result["coverage"]["deploy_steps_classified"], False)
        workflow = next(e for e in result["evidence"] if e["kind"] == "workflow")
        self.assertEqual(
            workflow["workflow_body"]["path_mentions"], "unknown; rescan required"
        )
