"""find_capabilities partial_matches and uncovered_tokens.

Found in a pilot: "review pull request" missed a skill described as reviewing a "PR", because every
token must match. Full matching is unchanged; near misses are listed apart, labelled as not matches.
Names are synthetic.
"""

import json
import tempfile
import unittest
from pathlib import Path

from org_context import cli
from org_context.capabilities import MAX_PARTIAL, find_capabilities
from org_context.inventory_context import Context


def cap(cid, summary, path="README.md"):
    return {
        "id": cid,
        "summary": summary,
        "responsibility": summary,
        "entrypoints": [{"path": path}],
    }


class NearMissTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "sample"
        (root / "src").mkdir(parents=True)
        (root / "README.md").write_text("x", encoding="utf-8")
        (root / "src" / "pull_request_tool.py").write_text("x", encoding="utf-8")
        caps = [
            cap("review-pr", "Reviews one open PR of this repository"),
            cap("merge-bot", "Merges a pull request once its review passes"),
            cap("lint", "Checks style"),
            cap("path-only", "Formats code", "src/pull_request_tool.py"),
        ] + [cap(f"review-{i}", f"Review helper {i}") for i in range(8)]
        manifest = {
            "schema_version": 1,
            "component": "c",
            "role": "r",
            "capabilities": caps,
        }
        (root / "org-context.manifest.json").write_text(
            json.dumps(manifest), encoding="utf-8"
        )
        db_path = Path(tmp.name) / "inv.sqlite"
        db = cli.connect(db_path)
        try:
            cli.scan(db, root)
        finally:
            db.close()
        self.context = Context(db_path)
        self.addCleanup(self.context.close)

    def find(self, query, **extra):
        return find_capabilities(self.context, {"query": query, **extra})

    def test_a_declaration_with_another_word_is_listed_as_a_partial_match(self):
        out = self.find("review pull request")
        self.assertEqual([r["capability_id"] for r in out["results"]], ["merge-bot"])
        partial = {p["capability_id"]: p for p in out["partial_matches"]}
        self.assertIn("review-pr", partial)
        self.assertEqual(partial["review-pr"]["matched_tokens"], ["review"])
        self.assertEqual(partial["review-pr"]["missing_tokens"], ["pull", "request"])
        self.assertIn("not matches", out["partial_semantics"])
        self.assertLessEqual(len(out["partial_matches"]), MAX_PARTIAL)
        # Ranked: more tokens matched first, then a token in the id.
        self.assertEqual(out["partial_matches"][0]["capability_id"], "review-pr")

    def test_a_token_only_in_a_path_does_not_make_a_partial_match(self):
        partial = self.find("pull formatting")["partial_matches"]
        self.assertNotIn("path-only", [p["capability_id"] for p in partial])

    def test_uncovered_tokens_name_words_no_capability_has(self):
        out = self.find("review kubernetes")
        self.assertEqual(out["results"], [])
        self.assertEqual(out["uncovered_tokens"], ["kubernetes"])
        self.assertTrue(
            all(p["matched_tokens"] == ["review"] for p in out["partial_matches"])
        )

    def test_initials_rank_a_near_miss_first_in_both_directions(self):
        partial = self.find("review pull request")["partial_matches"]
        self.assertEqual(
            partial[0]["matched_by_initials"],
            [{"initials": "pr", "tokens": ["pull", "request"]}],
        )
        spelled = self.find("pr lint")["partial_matches"]
        hit = {p["capability_id"]: p for p in spelled}["merge-bot"]
        self.assertEqual(
            hit["matched_by_initials"],
            [{"initials": "pr", "tokens": ["pr"], "spelled_out": ["pull", "request"]}],
        )

    def test_nothing_extra_when_the_page_is_full_or_past_the_first(self):
        full = self.find("review", limit=2)
        self.assertTrue(full["has_more"])
        self.assertNotIn("partial_matches", full)
        self.assertNotIn("partial_matches", self.find("review pull request", offset=1))

    def test_exact_matches_have_no_near_misses(self):
        out = self.find("lint")
        self.assertNotIn("partial_matches", out)
        self.assertNotIn("uncovered_tokens", out)


if __name__ == "__main__":
    unittest.main()
