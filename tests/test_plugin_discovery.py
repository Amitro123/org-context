"""Discovery in a Claude Code plugin marketplace: plugin agents, repo-local .claude/ skills and agents,
hook-only plugins described by plugin.json, and plugin-scoped capability ids.

Found on a real marketplace of 11 plugins, where 7 plugin agents, 3 .claude/ skills and 6 hook-only
plugins were invisible to find_capabilities. Fixture names here are synthetic.
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from org_context import cli, skill_frontmatter
from org_context.capabilities import find_capabilities
from org_context.inventory_context import Context
from org_context.wiki_format import parse_page


def skill(name, description):
    return f"---\nname: {name}\ndescription: {description}\n---\nBody.\n"


def plugin(name=None, description=None):
    doc = {}
    if name is not None:
        doc["name"] = name
    if description is not None:
        doc["description"] = description
    return json.dumps(doc)


FIXTURE = {
    "plugins/alpha/.claude-plugin/plugin.json": plugin(
        "alpha", "Hook-only plugin that recolours the prompt"
    ),
    "plugins/alpha/hooks/hooks.json": "{}",
    "plugins/beta/.claude-plugin/plugin.json": plugin(
        "beta", "Shared board for sub-agents"
    ),
    "plugins/beta/skills/board/SKILL.md": skill(
        "board", "A shared file of facts with evidence"
    ),
    "plugins/beta/agents/verifier.md": skill("verifier", "Checks beta's claims"),
    "plugins/gamma/agents/verifier.md": skill("verifier", "Checks gamma's leads"),
    ".claude/skills/release/SKILL.md": skill(
        "release", "Cuts a release of the marketplace"
    ),
    ".claude/agents/helper.md": skill("helper", "Helps with chores"),
    "agents/verifier.md": skill("verifier", "Root verifier"),
}


class PluginDiscoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "market"
        self.root.mkdir()
        self.db_path = self.base / "inventory.sqlite"

    def write(self, files):
        for rel, text in files.items():
            path = self.root.joinpath(*rel.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")

    def scan(self):
        db = cli.connect(self.db_path)
        try:
            return cli.scan(db, self.root)
        finally:
            db.close()

    def rows(self):
        context = Context(self.db_path)
        self.addCleanup(context.close)
        query = (
            "SELECT e.path, c.capability_id, c.component, c.role FROM capabilities c "
            "JOIN evidence e ON e.id=c.evidence_id ORDER BY e.path"
        )
        return [tuple(r) for r in context.db.execute(query)]

    def find(self, query):
        context = Context(self.db_path)
        self.addCleanup(context.close)
        return find_capabilities(context, {"query": query})

    def test_every_kind_is_discovered_with_its_id_component_and_role(self):
        self.write(FIXTURE)
        result = self.scan()
        self.assertEqual(
            self.rows(),
            [
                (".claude/agents/helper.md", "helper", "market", "agent"),
                (".claude/skills/release/SKILL.md", "release", "market", "skill"),
                ("agents/verifier.md", "verifier", "market", "agent"),
                (
                    "plugins/alpha/.claude-plugin/plugin.json",
                    "alpha",
                    "alpha",
                    "plugin",
                ),
                ("plugins/beta/.claude-plugin/plugin.json", "beta", "beta", "plugin"),
                ("plugins/beta/agents/verifier.md", "beta:verifier", "beta", "agent"),
                ("plugins/beta/skills/board/SKILL.md", "beta:board", "beta", "skill"),
                (
                    "plugins/gamma/agents/verifier.md",
                    "gamma:verifier",
                    "gamma",
                    "agent",
                ),
            ],
        )
        self.assertEqual(result["coverage"]["skill_frontmatter"]["skipped"], [])
        plugins = result["coverage"]["plugin_manifests"]
        self.assertEqual(
            (plugins["candidates_found"], plugins["indexed"], plugins["skipped"]),
            (2, 2, []),
        )

    def test_hook_only_plugin_is_found_by_its_description(self):
        self.write(FIXTURE)
        self.scan()
        out = self.find("recolours prompt")
        self.assertEqual([r["capability_id"] for r in out["results"]], ["alpha"])
        top = out["results"][0]
        self.assertEqual(top["match_basis"], "declared_text")
        self.assertEqual(top["declaration_source"], "declared_plugin_manifest")
        self.assertEqual(top["role"], "plugin")
        self.assertIn("hooks", top["declaration_semantics"])
        self.assertEqual(
            top["entrypoints"][0]["path"], "plugins/alpha/.claude-plugin/plugin.json"
        )
        counts = self.find("nothing-matches-this")["empty_result"]["sources_in_scope"][
            "by_declaration_source"
        ]
        self.assertEqual(counts["plugin_manifest"], 2)

    def test_same_name_in_two_plugins_is_two_capabilities(self):
        self.write(FIXTURE)
        self.scan()
        ids = sorted(r["capability_id"] for r in self.find("verifier")["results"])
        self.assertEqual(ids, ["beta:verifier", "gamma:verifier", "verifier"])

    def test_a_plugin_and_its_own_agent_do_not_collide(self):
        self.write(
            {
                "plugins/auditor/.claude-plugin/plugin.json": plugin(
                    "auditor", "Independent audit"
                ),
                "plugins/auditor/agents/auditor.md": skill("auditor", "Runs the audit"),
            }
        )
        self.scan()
        self.assertEqual(
            sorted(r[1] for r in self.rows()), ["auditor", "auditor:auditor"]
        )

    def test_root_bare_collision_is_still_skipped(self):
        self.write(
            {".claude/agents/verifier.md": skill("verifier", "first"), **FIXTURE}
        )
        result = self.scan()
        skipped = result["coverage"]["skill_frontmatter"]["skipped"]
        self.assertEqual(
            skipped,
            [{"path": "agents/verifier.md", "reason": "duplicate_capability_id"}],
        )

    def test_an_explicit_manifest_id_wins_over_a_plugin_name(self):
        self.write(FIXTURE)
        (self.root / "src.py").write_text("x = 1\n")
        manifest = {
            "schema_version": 1,
            "component": "market",
            "role": "library",
            "capabilities": [
                {
                    "id": "alpha",
                    "summary": "Declared on purpose",
                    "responsibility": "Owns the alpha id",
                    "entrypoints": [{"path": "src.py"}],
                }
            ],
        }
        (self.root / "org-context.manifest.json").write_text(json.dumps(manifest))
        result = self.scan()
        self.assertIn(
            {
                "path": "plugins/alpha/.claude-plugin/plugin.json",
                "reason": "duplicate_capability_id",
            },
            result["coverage"]["plugin_manifests"]["skipped"],
        )

    def test_plugin_manifest_boundaries(self):
        # Why each: no description is the common hook-only case; bidi and control characters are
        # rejected like skill frontmatter; an id that is not kebab-case would not match CAP_ID; a
        # marketplace.json is evidence only; a root single-plugin repository counts too.
        self.write(
            {
                "plugins/nodesc/.claude-plugin/plugin.json": plugin("nodesc"),
                "plugins/bidi/.claude-plugin/plugin.json": plugin("bidi", "safe‮text"),
                "plugins/badname/.claude-plugin/plugin.json": plugin("Bad Name", "x"),
                "plugins/noname/.claude-plugin/plugin.json": plugin(None, "x"),
                "plugins/long/.claude-plugin/plugin.json": plugin("long", "x" * 1025),
                ".claude-plugin/marketplace.json": json.dumps(
                    {"name": "market", "plugins": []}
                ),
                ".claude-plugin/plugin.json": plugin(
                    "single", "A single-plugin repository"
                ),
            }
        )
        result = self.scan()
        skipped = {
            s["path"]: s["reason"]
            for s in result["coverage"]["plugin_manifests"]["skipped"]
        }
        self.assertEqual(
            skipped,
            {
                "plugins/nodesc/.claude-plugin/plugin.json": "missing_description",
                "plugins/bidi/.claude-plugin/plugin.json": "invalid_field",
                "plugins/badname/.claude-plugin/plugin.json": "invalid_name",
                "plugins/noname/.claude-plugin/plugin.json": "missing_name",
                "plugins/long/.claude-plugin/plugin.json": "field_too_long",
            },
        )
        self.assertEqual(
            self.rows(), [(".claude-plugin/plugin.json", "single", "market", "plugin")]
        )

    def test_symlinked_claude_skills_are_skipped(self):
        outside = self.base / "outside"
        (outside / "evil").mkdir(parents=True)
        (outside / "evil" / "SKILL.md").write_text(skill("evil", "outside the root"))
        (self.root / ".claude").mkdir()
        try:
            (self.root / ".claude" / "skills").symlink_to(
                outside, target_is_directory=True
            )
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        result = self.scan()
        reasons = {
            s["reason"] for s in result["coverage"]["skill_frontmatter"]["skipped"]
        }
        self.assertEqual(reasons, {"symlink"})
        self.assertEqual(self.rows(), [])

    def test_file_limit_still_applies_to_the_new_patterns(self):
        self.write(
            {f".claude/agents/a{n}.md": skill(f"a{n}", "agent") for n in range(5)}
        )
        with mock.patch.object(skill_frontmatter, "MAX_SKILL_FILES", 3):
            result = self.scan()
        cov = result["coverage"]["skill_frontmatter"]
        self.assertEqual(cov["indexed"], 3)
        self.assertEqual(cov["skipped_by_reason"], {"file_limit": 2})

    def test_wiki_pages_may_reference_plugin_scoped_ids(self):
        page = (
            "---\nid: capabilities/x\ntitle: X\npage_type: capability\nsummary: s.\n"
            "capability_ids: [beta:board, alpha]\nsource_commit: unknown\n"
            "generated_at: 2026-12-03T00:00:00Z\ngenerator: org-context-wiki@1\nclaims:\n"
            "  - id: c\n    kind: declares\n    statement: s.\n    anchors:\n"
            "      - path: a.py\n        sha256: "
            + "0" * 64
            + "\n---\n\n## Facts\n\n- f [claim:c].\n"
        )
        parsed, issues = parse_page("capabilities/x", page.encode())
        self.assertEqual(parsed["capability_ids"], ["beta:board", "alpha"])
        self.assertFalse([i for i in issues if i["level"] == "error"])


if os.name == "nt":  # pragma: no cover
    PluginDiscoveryTests.test_symlinked_claude_skills_are_skipped = unittest.skip(
        "symlinks need privileges on Windows"
    )(PluginDiscoveryTests.test_symlinked_claude_skills_are_skipped)
