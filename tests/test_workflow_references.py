"""Regression cases for the follow-up review items; local fixtures only."""

import json
import tempfile
import unittest
from pathlib import Path

from org_context import cli

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = """jobs:
  test:
    steps:
      - uses: actions/checkout@v4
      - uses: "actions/setup-python@v5"
      - uses: 'actions/cache@v4' # pinned
      - uses: ${{ matrix.action }}
      - uses: "${{ matrix.other }}"
      - uses: "unterminated@v1
      - uses: ./local-action
"""


def request(name, args, rid=3):
    return {
        "jsonrpc": "2.0",
        "id": rid,
        "method": "tools/call",
        "params": {"name": name, "arguments": args},
    }


def initialize(session):
    session.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "t", "version": "1"},
            },
        }
    )
    session.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
    return session


class FollowupCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "service"
        self.repo.mkdir()
        self.path = self.root / "inventory.sqlite"
        self.db = cli.connect(self.path)
        self.addCleanup(self.db.close)

    def write(self, name, text):
        p = self.repo / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    unittest.main()


class WorkflowReferenceTests(FollowupCase):
    def test_quoted_references_are_extracted_and_unparsed_values_are_counted(self):
        self.write(".github/workflows/check.yml", WORKFLOW)
        result = cli.scan(self.db, self.repo)
        evidence = cli.show(self.db, result["project_id"])["evidence"]
        content = json.loads(
            next(e for e in evidence if e["kind"] == "workflow")["content"]
        )
        self.assertEqual(
            content["declared_action_references"],
            [
                "actions/checkout@v4",
                "actions/setup-python@v5",
                "actions/cache@v4",
                "./local-action",
            ],
        )
        omitted = {
            x["reason"]: x["count"]
            for x in result["coverage"]["omitted_declarations"]
            if x["path"] == ".github/workflows/check.yml"
        }
        # The unclosed quote hides the rest of the file from the CI surface (#67); no install
        # text is behind it, so ci_installs has nothing to report.
        self.assertEqual(
            omitted,
            {
                "ci_surface_unterminated_scalar": 1,
                "dynamic_action_reference": 2,
                "unsupported_expression": 1,
            },
        )
        self.assertNotIn("matrix", json.dumps(result["coverage"]))
        self.assertNotIn("ci_install_unterminated", json.dumps(result["coverage"]))

    def test_comment_and_empty_values(self):
        self.write(
            ".github/workflows/a.yaml",
            "steps:\n  - uses: actions/checkout@v4 # keep\n  - uses:\n",
        )
        result = cli.scan(self.db, self.repo)
        omitted = result["coverage"]["omitted_declarations"]
        content = json.loads(
            cli.show(self.db, result["project_id"])["evidence"][0]["content"]
        )
        self.assertEqual(content["declared_action_references"], ["actions/checkout@v4"])
        self.assertIn(
            {
                "path": ".github/workflows/a.yaml",
                "reason": "unsupported_expression",
                "count": 1,
            },
            omitted,
        )
