"""Empty discovery pages explain themselves: no sources in scope, no match in scope, or end of pages."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from org_context import cli, empty_results
from org_context.capabilities import find_capabilities
from org_context.discovery import call as discovery_call
from org_context.inventory_context import Context
from org_context.mcp_server import Session

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = {
    "schema_version": 1,
    "component": "svc",
    "role": "service",
    "capabilities": [
        {
            "id": f"cap-{i}",
            "summary": f"Handles billing {i}",
            "responsibility": f"Owns billing {i}",
            "entrypoints": [{"path": "src.py"}],
            "references": [],
            "out_of_scope": [],
        }
        for i in range(3)
    ],
}


class Inventory(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db_path = self.root / "inventory.sqlite"
        self.db = cli.connect(self.db_path)
        self.addCleanup(self.db.close)

    def repo(self, name, files):
        repo = self.root / name
        repo.mkdir()
        for rel, text in files.items():
            path = repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                text if isinstance(text, str) else json.dumps(text), encoding="utf-8"
            )
        return repo

    def scan(self, name, files):
        return cli.scan(self.db, self.repo(name, files))["project_id"]

    def context(self):
        context = Context(self.db_path)
        self.addCleanup(context.close)
        return context

    def projects(self, **args):
        return discovery_call(self.context(), "find_projects_using", args)

    def shared(self, **args):
        return discovery_call(self.context(), "shared_dependencies", args)

    def capabilities(self, **args):
        return find_capabilities(self.context(), args)


class FindProjectsUsingTests(Inventory):
    def test_no_sources_when_nothing_declares_dependencies(self):
        self.scan("a", {"README.md": "# a\n"})
        result = self.projects(technology="requests")
        empty = result["empty_result"]
        self.assertEqual(
            (empty["kind"], empty["detail"]),
            (empty_results.NO_SOURCES, "no_dependency_declarations_in_inventory"),
        )
        self.assertEqual(empty["sources_in_scope"]["dependency_declarations"], 0)
        self.assertEqual(empty["scope"]["projects_in_inventory"], 1)
        self.assertIn("coverage gap", empty["meaning"])

    def test_ecosystem_filter_that_excludes_every_declaration(self):
        self.scan("a", {"requirements.txt": "requests==2.0\n"})
        empty = self.projects(technology="requests", ecosystem="npm")["empty_result"]
        self.assertEqual(
            (empty["kind"], empty["detail"]),
            (empty_results.NO_SOURCES, "ecosystem_filter_excludes_all_declarations"),
        )
        self.assertEqual(empty["sources_in_scope"]["ecosystems_declared"], ["python"])

    def test_no_match_when_sources_exist(self):
        self.scan("a", {"requirements.txt": "requests==2.0\nflask==3.0\n"})
        result = self.projects(technology="django")
        empty = result["empty_result"]
        self.assertEqual(
            (empty["kind"], empty["detail"]),
            (empty_results.NO_MATCH, "no_declared_package_name_equals_the_token"),
        )
        self.assertEqual(empty["sources_in_scope"]["dependency_declarations"], 2)
        self.assertEqual(empty["sources_in_scope"]["declaring_source_files"], 1)
        self.assertIn("none matched", empty["meaning"])
        self.assertIn("near_miss_hints", result)

    def test_end_of_pagination_is_not_a_miss(self):
        self.scan("a", {"requirements.txt": "requests==2.0\n"})
        self.scan("b", {"requirements.txt": "requests==2.1\n"})
        page = self.projects(technology="requests", limit=1)
        self.assertEqual(len(page["results"]), 1)
        self.assertNotIn("empty_result", page)
        past = self.projects(technology="requests", offset=2)
        empty = past["empty_result"]
        self.assertEqual(past["results"], [])
        self.assertEqual(
            (empty["kind"], empty["total_matches"]), (empty_results.END_OF_PAGES, 2)
        )
        self.assertNotIn("near_miss_hints", past)
        last = self.projects(technology="requests", offset=1, limit=1)
        self.assertEqual((len(last["results"]), last["has_more"]), (1, False))
        self.assertNotIn("empty_result", last)

    def test_missing_inventory_tables(self):
        bare = sqlite3.connect(self.root / "bare.sqlite")
        bare.execute("CREATE TABLE reference_projects(id TEXT)")
        bare.commit()
        bare.close()
        context = Context(self.root / "bare.sqlite")
        self.addCleanup(context.close)
        empty = discovery_call(context, "find_projects_using", {"technology": "x"})[
            "empty_result"
        ]
        self.assertEqual(
            (empty["kind"], empty["detail"]),
            (empty_results.NO_SOURCES, "no_scanned_inventory"),
        )

    def test_non_empty_pages_have_no_explanation(self):
        self.scan("a", {"requirements.txt": "requests==2.0\n"})
        self.assertNotIn("empty_result", self.projects(technology="requests"))


class SharedDependenciesTests(Inventory):
    def test_single_root_has_no_sources_for_a_comparison(self):
        self.scan("a", {"requirements.txt": "requests==2.0\n"})
        empty = self.shared()["empty_result"]
        self.assertEqual(
            (empty["kind"], empty["detail"]),
            (empty_results.NO_SOURCES, "fewer_than_two_scan_roots_in_scope"),
        )
        self.assertEqual(empty["scope"]["projects_in_scope"], 1)

    def test_two_roots_without_declarations(self):
        self.scan("a", {"README.md": "# a\n"})
        self.scan("b", {"README.md": "# b\n"})
        empty = self.shared()["empty_result"]
        self.assertEqual(
            (empty["kind"], empty["detail"]),
            (empty_results.NO_SOURCES, "no_dependency_declarations_in_scope"),
        )

    def test_one_root_declares_everything(self):
        self.scan("a", {"requirements.txt": "requests==2.0\n"})
        self.scan("b", {"README.md": "# b\n"})
        empty = self.shared()["empty_result"]
        self.assertEqual(
            (empty["kind"], empty["detail"]),
            (
                empty_results.NO_SOURCES,
                "fewer_than_two_projects_with_declarations_in_scope",
            ),
        )

    def test_no_package_is_shared(self):
        self.scan("a", {"requirements.txt": "requests==2.0\n"})
        self.scan("b", {"requirements.txt": "flask==3.0\n"})
        empty = self.shared()["empty_result"]
        self.assertEqual(
            (empty["kind"], empty["detail"]),
            (empty_results.NO_MATCH, "no_package_declared_by_two_or_more_projects"),
        )
        self.assertEqual(empty["sources_in_scope"]["projects_with_declarations"], 2)

    def test_end_of_pagination(self):
        self.scan("a", {"requirements.txt": "requests==2.0\nflask==3.0\n"})
        self.scan("b", {"requirements.txt": "requests==2.1\nflask==3.1\n"})
        first = self.shared(limit=1)
        self.assertEqual((len(first["groups"]), first["has_more"]), (1, True))
        self.assertNotIn("empty_result", first)
        empty = self.shared(offset=2)["empty_result"]
        self.assertEqual(
            (empty["kind"], empty["total_matches"]), (empty_results.END_OF_PAGES, 2)
        )

    def test_ecosystem_filter_changes_the_scope(self):
        self.scan("a", {"requirements.txt": "requests==2.0\n"})
        self.scan("b", {"requirements.txt": "requests==2.1\n"})
        empty = self.shared(ecosystem="npm")["empty_result"]
        self.assertEqual(empty["kind"], empty_results.NO_SOURCES)
        self.assertEqual(empty["scope"]["ecosystem"], "npm")


class FindCapabilitiesTests(Inventory):
    def test_no_sources_without_manifest_or_frontmatter(self):
        pid = self.scan("a", {"requirements.txt": "requests==2.0\n"})
        empty = self.capabilities(query="billing")["empty_result"]
        self.assertEqual(
            (empty["kind"], empty["detail"]),
            (
                empty_results.NO_SOURCES,
                "no_capability_manifest_or_skill_frontmatter_indexed_in_scope",
            ),
        )
        self.assertEqual(empty["sources_in_scope"]["declared_capabilities"], 0)
        # The code keeps its pre-plugin name (renaming it would break clients); the
        # meaning lists every source, plugin manifests and the wiki included.
        for source in ("org-context.manifest.json", "plugin.json", "search_wiki"):
            self.assertIn(source, empty["detail_meaning"])
        empty = self.capabilities(query="billing", project_id=pid)["empty_result"]
        self.assertEqual(empty["sources_in_scope"]["projects_in_scope"], 1)

    def test_unknown_project_is_a_missing_source(self):
        self.scan("a", {"requirements.txt": "requests==2.0\n"})
        empty = self.capabilities(query="billing", project_id="0" * 64)["empty_result"]
        self.assertEqual(
            (empty["kind"], empty["detail"]),
            (empty_results.NO_SOURCES, "project_id_not_in_inventory"),
        )

    def test_no_match_with_declared_capabilities(self):
        self.scan("a", {"org-context.manifest.json": MANIFEST, "src.py": "x = 1\n"})
        result = self.capabilities(query="otel")
        empty = result["empty_result"]
        self.assertEqual(
            (empty["kind"], empty["detail"]),
            (empty_results.NO_MATCH, "no_declared_capability_matches_the_query"),
        )
        self.assertEqual(empty["sources_in_scope"]["declared_capabilities"], 3)
        self.assertEqual(
            empty["sources_in_scope"]["by_declaration_source"],
            {
                "capability_manifest": 3,
                "skill_frontmatter": 0,
                "plugin_manifest": 0,
                "extension_manifest": 0,
                "hook_config": 0,
                "mcp_config": 0,
                "project_summary": 0,
                "workflow": 0,
            },
        )
        self.assertEqual(empty["sources_in_scope"]["roles_declared"], ["service"])
        self.assertIn("not_indexed_path_patterns_suggested", result)

    def test_role_filter_that_excludes_everything(self):
        self.scan("a", {"org-context.manifest.json": MANIFEST, "src.py": "x = 1\n"})
        empty = self.capabilities(query="billing", role="evaluation")["empty_result"]
        self.assertEqual(
            (empty["kind"], empty["detail"]),
            (
                empty_results.NO_MATCH,
                "role_filter_matches_no_declared_capability_in_scope",
            ),
        )

    def test_skill_frontmatter_counts_as_a_source(self):
        self.scan(
            "a",
            {
                "skills/pay/SKILL.md": "---\nname: pay\ndescription: Takes payments for invoices\n---\nbody\n"
            },
        )
        empty = self.capabilities(query="otel")["empty_result"]
        self.assertEqual(empty["kind"], empty_results.NO_MATCH)
        self.assertEqual(
            empty["sources_in_scope"]["by_declaration_source"],
            {
                "capability_manifest": 0,
                "skill_frontmatter": 1,
                "plugin_manifest": 0,
                "extension_manifest": 0,
                "hook_config": 0,
                "mcp_config": 0,
                "project_summary": 0,
                "workflow": 0,
            },
        )

    def test_end_of_pagination(self):
        self.scan("a", {"org-context.manifest.json": MANIFEST, "src.py": "x = 1\n"})
        first = self.capabilities(query="billing", limit=2)
        self.assertEqual((len(first["results"]), first["has_more"]), (2, True))
        self.assertNotIn("empty_result", first)
        past = self.capabilities(query="billing", offset=3)
        self.assertEqual(
            (
                past["results"],
                past["empty_result"]["kind"],
                past["empty_result"]["total_matches"],
            ),
            ([], empty_results.END_OF_PAGES, 3),
        )
        self.assertNotIn("empty_result", self.capabilities(query="billing", offset=2))

    def test_missing_tables(self):
        bare = sqlite3.connect(self.root / "bare.sqlite")
        bare.execute("CREATE TABLE reference_projects(id TEXT)")
        bare.commit()
        bare.close()
        context = Context(self.root / "bare.sqlite")
        self.addCleanup(context.close)
        empty = find_capabilities(context, {"query": "x"})["empty_result"]
        self.assertEqual(
            (empty["kind"], empty["detail"]),
            (empty_results.NO_SOURCES, "no_scanned_inventory"),
        )


class ContractTests(Inventory):
    def test_kinds_and_text_are_stable_and_never_claim_absence(self):
        self.assertEqual(
            empty_results.KINDS,
            ("no_sources_in_scope", "no_match_in_scope", "end_of_pagination"),
        )
        with self.assertRaises(ValueError):
            empty_results.explain("nothing", "t", {}, {})
        self.scan("a", {"requirements.txt": "requests==2.0\n"})
        for empty in (
            self.projects(technology="django")["empty_result"],
            self.projects(technology="requests", offset=5)["empty_result"],
        ):
            self.assertIn("absent, unused or not deployed", empty["does_not_mean"])
            self.assertTrue(empty["next_step"])

    def test_the_explanation_is_valid_json_and_has_no_scanned_text(self):
        self.scan(
            "a",
            {
                "requirements.txt": "requests==2.0\n",
                "README.md": "SECRET_SENTINEL_TEXT\n",
            },
        )
        text = json.dumps(self.projects(technology="django"))
        self.assertNotIn("SECRET_SENTINEL_TEXT", text)

    def test_explanation_reads_one_snapshot_and_changes_nothing(self):
        self.scan("a", {"requirements.txt": "requests==2.0\n"})
        before = [tuple(r) for r in self.db.execute("SELECT * FROM dependencies")]
        self.projects(technology="django")
        self.assertEqual(
            [tuple(r) for r in self.db.execute("SELECT * FROM dependencies")], before
        )

    def test_tool_descriptions_mention_the_explanation(self):
        descriptions = {
            t["name"]: t["description"] for t in Session(self.context()).tools
        }
        for name in ("find_projects_using", "shared_dependencies", "find_capabilities"):
            self.assertIn("empty_result", descriptions[name], name)

    def test_docs_and_skill_describe_the_three_kinds(self):
        skill = (ROOT / "skills" / "org-context-discovery" / "SKILL.md").read_text(
            encoding="utf-8"
        )
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for kind in empty_results.KINDS:
            self.assertIn(kind, skill, kind)
            self.assertIn(kind, readme, kind)


if __name__ == "__main__":
    unittest.main()
