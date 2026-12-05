"""find_capabilities dependency_matches: a library a project uses is not a declared capability.

Found in a value test: "which repos provide an MCP server?" found nothing in find_capabilities,
though one project declared the mcp package and find_projects_using found it. Names are synthetic.
"""

import json
import tempfile
import unittest
from pathlib import Path

from org_context import cli
from org_context.capabilities import MAX_DEPENDENCY_MATCHES, find_capabilities
from org_context.inventory_context import Context


class DependencyMatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.roots = []
        for name, reqs in (
            ("bot", "python-telegram-bot==21.0\nhttpx\n"),
            ("server", "mcp>=1.0\nhttpx\n"),
        ):
            root = base / name
            root.mkdir()
            (root / "requirements.txt").write_text(reqs, encoding="utf-8")
            self.roots.append(root)
        (base / "server" / "package.json").write_text(
            json.dumps({"name": "s", "dependencies": {"@scope/mcp-kit": "1"}}),
            encoding="utf-8",
        )
        db_path = base / "inv.sqlite"
        db = cli.connect(db_path)
        try:
            for root in self.roots:
                cli.scan(db, root)
        finally:
            db.close()
        self.context = Context(db_path)
        self.addCleanup(self.context.close)

    def find(self, query, **extra):
        return find_capabilities(self.context, {"query": query, **extra})

    def test_a_query_word_that_names_a_dependency_points_to_find_projects_using(self):
        out = self.find("mcp server")
        self.assertEqual(out["results"], [])
        self.assertEqual(
            [
                (d["ecosystem"], d["name"], d["projects"])
                for d in out["dependency_matches"]
            ],
            [("npm", "@scope/mcp-kit", 1), ("python", "mcp", 1)],
        )
        self.assertEqual(
            out["dependency_matches"][1]["next_call"],
            {
                "tool": "find_projects_using",
                "arguments": {"technology": "mcp", "ecosystem": "python"},
            },
        )
        self.assertIn("not capabilities", out["dependency_matches_semantics"])

    def test_a_word_matches_a_name_part_not_a_substring(self):
        names = [d["name"] for d in self.find("telegram")["dependency_matches"]]
        self.assertEqual(names, ["python-telegram-bot"])
        self.assertNotIn("dependency_matches", self.find("gram"))

    def test_ranked_by_projects_and_bounded(self):
        out = self.find("httpx")
        self.assertEqual(out["dependency_matches"][0]["projects"], 2)
        self.assertLessEqual(len(out["dependency_matches"]), MAX_DEPENDENCY_MATCHES)

    def test_project_scope_and_short_words(self):
        pid = cli.digest(str(self.roots[0].resolve()))
        self.assertNotIn("dependency_matches", self.find("mcp", project_id=pid))
        self.assertNotIn("dependency_matches", self.find("ai"))

    def test_the_tool_it_names_finds_the_project(self):
        call = self.find("mcp")["dependency_matches"][-1]["next_call"]
        found = self.context.call(call["tool"], call["arguments"])["results"]
        self.assertEqual([r["project_name"] for r in found], ["server"])


if __name__ == "__main__":
    unittest.main()
