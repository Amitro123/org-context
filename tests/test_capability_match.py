"""find_capabilities shows where a query matched, and cards keep the unindexed-path hint with a manifest."""

import json
import tempfile
import unittest
from pathlib import Path

from org_context import cli
from org_context.capabilities import find_capabilities
from org_context.inventory_context import Context

ROOT = Path(__file__).resolve().parents[1]


def capability(cid, summary, responsibility, entry, symbol=None, refs=()):
    ep = {"path": entry}
    if symbol:
        ep["symbol"] = symbol
    return {
        "id": cid,
        "summary": summary,
        "responsibility": responsibility,
        "entrypoints": [ep],
        "references": list(refs),
        "out_of_scope": [],
    }


MANIFEST = {
    "schema_version": 1,
    "component": "claude-metrics",
    "role": "observability-platform",
    "capabilities": [
        capability(
            "otel-collector-telemetry",
            "Collector pipeline that ships usage telemetry to Azure Monitor",
            "Receives OTLP data and exports it",
            "collector/config.azure.yaml",
            "otlphttp/azuremonitor",
            ["collector/privacy-test.yaml"],
        ),
        capability(
            "azure-collector-deployment",
            "Deploys the OTEL collector container with Azure Pipelines",
            "Builds and releases the collector image",
            "azure-pipelines.yml",
            "DeployStage",
        ),
        capability(
            "telemetry-privacy-redaction",
            "Redacts sensitive attributes before export",
            "Applies redaction transforms",
            "collector/config.azure.yaml",
            "transform/redact",
            ["collector/privacy-test.yaml"],
        ),
    ],
}
FILES = {
    "org-context.manifest.json": json.dumps(MANIFEST),
    "collector/config.azure.yaml": "receivers:\n  otlp: {}\n",
    "collector/privacy-test.yaml": "processors: {}\n",
    "azure-pipelines.yml": "steps:\n- script: echo deploy\n",
    "requirements.txt": "requests==2.0\n",
}


class Fixture(unittest.TestCase):
    def setUp(self, files=None):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "claudemetrics"
        for rel, text in (files or FILES).items():
            path = self.repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.db_path = self.root / "inventory.sqlite"
        self.db = cli.connect(self.db_path)
        self.addCleanup(self.db.close)
        self.result = cli.scan(self.db, self.repo)
        self.context = Context(self.db_path)
        self.addCleanup(self.context.close)

    def search(self, query, **extra):
        return find_capabilities(self.context, {"query": query, **extra})

    def by_id(self, query):
        return {r["capability_id"]: r for r in self.search(query)["results"]}


class MatchedFieldsTests(Fixture):
    def test_description_match_is_declared_text(self):
        hit = self.by_id("otel")["azure-collector-deployment"]
        self.assertEqual(hit["match_basis"], "declared_text")
        self.assertIn("summary", hit["matched_fields"])
        self.assertNotIn("entrypoint_path", hit["matched_by_token"]["otel"])

    def test_path_only_match_is_labelled(self):
        hits = self.by_id("privacy")
        self.assertEqual(
            set(hits), {"telemetry-privacy-redaction", "otel-collector-telemetry"}
        )
        self.assertEqual(
            hits["telemetry-privacy-redaction"]["match_basis"], "declared_text"
        )
        # the telemetry capability is returned only because a reference path contains the word
        self.assertEqual(
            hits["otel-collector-telemetry"]["match_basis"], "paths_and_symbols_only"
        )
        self.assertEqual(
            hits["otel-collector-telemetry"]["matched_fields"], ["reference_path"]
        )

    def test_symbol_match_is_named(self):
        hit = self.by_id("deploystage")["azure-collector-deployment"]
        self.assertEqual(hit["matched_fields"], ["entrypoint_symbol"])
        self.assertEqual(hit["match_basis"], "paths_and_symbols_only")

    def test_reference_path_match_is_named(self):
        hit = self.by_id("test")["telemetry-privacy-redaction"]
        self.assertEqual(hit["matched_fields"], ["reference_path"])
        self.assertEqual(hit["match_basis"], "paths_and_symbols_only")

    def test_mixed_match(self):
        hit = self.by_id("redact azure")["telemetry-privacy-redaction"]
        self.assertEqual(hit["match_basis"], "mixed")
        self.assertIn("summary", hit["matched_by_token"]["redact"])
        self.assertEqual(hit["matched_by_token"]["azure"], ["entrypoint_path"])

    def test_every_result_has_a_report_and_the_semantics_is_stated(self):
        result = self.search("collector")
        self.assertTrue(result["results"])
        for item in result["results"]:
            self.assertTrue(item["matched_fields"])
            self.assertEqual(set(item["matched_by_token"]), {"collector"})
            self.assertIn(
                item["match_basis"],
                ("declared_text", "paths_and_symbols_only", "mixed"),
            )
        self.assertTrue(
            result["match_semantics"]
        )  # caveat present; wording is not pinned

    def test_which_capabilities_match_is_unchanged(self):
        self.assertEqual(
            sorted(self.by_id("otel")),
            ["azure-collector-deployment", "otel-collector-telemetry"],
        )
        self.assertEqual(
            sorted(self.by_id("deployment")), ["azure-collector-deployment"]
        )
        self.assertEqual(self.search("nonexistent_xyz")["results"], [])

    def test_report_adds_no_scanned_text_beyond_declared_fields(self):
        text = json.dumps(self.search("collector"))
        self.assertNotIn("receivers", text)


class RoleOnlyQueryTests(Fixture):
    def test_role_only_returns_every_capability_of_that_role(self):
        result = find_capabilities(self.context, {"role": "observability-platform"})
        self.assertEqual(len(result["results"]), 3)
        self.assertFalse(result["has_more"])
        for item in result["results"]:
            self.assertFalse(item["matched_by_token"])

    def test_empty_string_query_with_role_behaves_the_same_as_omitted(self):
        result = find_capabilities(
            self.context, {"role": "observability-platform", "query": ""}
        )
        self.assertEqual(len(result["results"]), 3)
        self.assertFalse(result["has_more"])
        for item in result["results"]:
            self.assertFalse(item["matched_by_token"])

    def test_query_still_required_without_role(self):
        with self.assertRaises(ValueError):
            find_capabilities(self.context, {})
        with self.assertRaises(ValueError):
            find_capabilities(self.context, {"query": ""})

    def test_role_only_results_have_their_own_basis_not_a_text_match(self):
        # #74 F2: with no tokens there is no text match; "declared_text" claimed one.
        for args in (
            {"role": "observability-platform"},
            {"role": "observability-platform", "query": ""},
            {"role": "observability-platform", "query": "   "},
        ):
            with self.subTest(args=args):
                result = find_capabilities(self.context, args)
                self.assertTrue(result["results"])
                for item in result["results"]:
                    self.assertEqual(item["match_basis"], "role_only")
                    self.assertEqual(item["matched_fields"], [])

    def test_a_query_with_no_tokens_is_rejected_with_or_without_a_role(self):
        # #74 F1: a non-empty query that yields no tokens matched every capability of the role.
        for query in ("--", "!", " - . "):
            for extra in ({}, {"role": "observability-platform"}):
                with (
                    self.subTest(query=query, extra=extra),
                    self.assertRaisesRegex(ValueError, "alphanumeric token"),
                ):
                    find_capabilities(self.context, {"query": query, **extra})

    def test_unknown_keys_are_named_in_the_error(self):
        # #74 F3: an unknown key with a role was diagnosed as "query is required".
        for args in (
            {"role": "observability-platform", "foo": 1},
            {"query": "collector", "foo": 1},
            {"foo": 1, "bar": 2},
        ):
            with self.subTest(args=args):
                with self.assertRaises(ValueError) as caught:
                    find_capabilities(self.context, args)
                message = str(caught.exception)
                self.assertIn("unknown argument", message)
                self.assertNotIn("query is required", message)
                for key in set(args) - {"query", "role"}:
                    self.assertIn(repr(key), message)

    def test_role_only_pages_across_two_pages(self):
        first = find_capabilities(
            self.context, {"role": "observability-platform", "limit": 2}
        )
        self.assertTrue(first["has_more"])
        self.assertEqual(first["next_offset"], 2)
        self.assertEqual(len(first["results"]), 2)
        second = find_capabilities(
            self.context,
            {"role": "observability-platform", "limit": 2, "offset": 2},
        )
        self.assertFalse(second["has_more"])
        self.assertEqual(len(second["results"]), 1)
        self.assertEqual(
            {r["capability_id"] for r in first["results"] + second["results"]},
            {
                "otel-collector-telemetry",
                "azure-collector-deployment",
                "telemetry-privacy-redaction",
            },
        )


class SkillMatchTests(Fixture):
    def setUp(self):
        super().setUp(
            {
                "skills/pay/SKILL.md": "---\nname: pay\ndescription: Takes payments for invoices\n---\nbody\n"
            }
        )

    def test_skill_frontmatter_matches_report_fields(self):
        hit = self.by_id("payments")["pay"]
        self.assertEqual(hit["declaration_source"], "declared_skill_frontmatter")
        self.assertEqual(hit["match_basis"], "declared_text")
        self.assertEqual(hit["matched_fields"], ["summary"])


class CardHintWithManifestTests(Fixture):
    def card(self):
        return self.context.call(
            "project_card", {"project_id": self.result["project_id"]}
        )

    def test_hint_stays_when_a_manifest_exists_and_says_why(self):
        # azure-pipelines.yml is a workflow, so the root has workflow evidence next to a manifest
        hint = self.card()["coverage"]["not_indexed_path_patterns_suggested"]
        self.assertIs(hint["capability_declarations_indexed"], True)
        self.assertIn("collector/**/*.yaml", hint["patterns"])
        self.assertTrue(hint["note"])
        self.assertTrue(hint["semantics"])  # caveats present; wording is not pinned

    def test_hint_without_a_manifest_has_no_note(self):
        files = {k: v for k, v in FILES.items() if k != "org-context.manifest.json"}
        Fixture.setUp(self, files)
        hint = self.card()["coverage"]["not_indexed_path_patterns_suggested"]
        self.assertIs(hint["capability_declarations_indexed"], False)
        self.assertNotIn("note", hint)

    def test_no_hint_without_workflow_evidence(self):
        Fixture.setUp(
            self,
            {
                "requirements.txt": "requests==2.0\n",
                "org-context.manifest.json": json.dumps(MANIFEST),
            },
        )
        self.assertNotIn("not_indexed_path_patterns_suggested", self.card()["coverage"])


class DocsTests(unittest.TestCase):
    def test_docs_and_skill_state_both_behaviours(self):
        skill = (ROOT / "skills" / "org-context-discovery" / "SKILL.md").read_text(
            encoding="utf-8"
        )
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        extraction = (ROOT / "docs" / "WORKFLOW_EXTRACTION.md").read_text(
            encoding="utf-8"
        )
        for text in (skill, readme):
            self.assertIn("matched_fields", text)
            self.assertIn("paths_and_symbols_only", text)
        self.assertIn("capability_declarations_indexed", extraction)
        self.assertIn(
            "matched_fields",
            (ROOT / "docs" / "CAPABILITY_MANIFEST.md").read_text(encoding="utf-8"),
        )


if __name__ == "__main__":
    unittest.main()
