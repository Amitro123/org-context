"""The docs name what the code has: facts are read from code and config, not hand-picked phrases.

Four merged PRs once left the README listing three skill patterns, the wrong tool count and a
stale get_reference_blueprint answer; nothing noticed until someone asked. This test fails on the
PR that adds a pattern, tool or CI job until the docs say so, and on any stated tool count that is
not a real one.
"""

import re
import unittest
from pathlib import Path

from org_context.ci_surface import ROLE as CI_WORKFLOW_ROLE
from org_context.hook_config import PATTERNS as HOOK_PATTERNS
from org_context.hook_config import ROLE as HOOK_ROLE
from org_context.mcp_config import PATTERNS as MCP_SERVER_PATTERNS
from org_context.mcp_config import ROLE as MCP_SERVER_ROLE
from org_context.mcp_server import Session
from org_context.skill_frontmatter import LIBRARY_PATTERNS, SKILL_PATTERNS

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
CURSOR_MCP = ROOT / "docs" / "CURSOR_MCP.md"
NUMBERS = {
    w: i
    for i, w in enumerate(
        [
            "zero",
            "one",
            "two",
            "three",
            "four",
            "five",
            "six",
            "seven",
            "eight",
            "nine",
            "ten",
            "eleven",
            "twelve",
        ]
    )
}
_NUMBER = "|".join(NUMBERS) + r"|\d+"
TOOL_COUNT = re.compile(
    r"\b(?P<n>" + _NUMBER + r")\s+(?:default\s+)?(?:metadata-only\s+)?"
    r"(?:MCP\s+)?tools\b"
    # "its tool count: six by default, ..." names a count without the word "tools"
    # following the number; this alternative catches that phrasing too.
    r"|tool\s+count:?\s+(?P<n2>" + _NUMBER + r")\b",
    re.IGNORECASE,
)


def read(path):
    return path.read_text(encoding="utf-8")


def prose_files():
    yield README
    yield ROOT / "ROADMAP.md"
    yield ROOT / "CONTRIBUTING.md"
    yield from sorted((ROOT / "docs").glob("*.md"))
    yield from sorted((ROOT / "skills").rglob("*.md"))


class DocsMatchCodeTests(unittest.TestCase):
    def test_every_skill_pattern_is_documented(self):
        for doc in (README, ROOT / "docs" / "CAPABILITY_MANIFEST.md"):
            text = read(doc)
            for pattern in [p for p, _ in SKILL_PATTERNS] + list(LIBRARY_PATTERNS):
                self.assertTrue(
                    pattern in text, f"{doc.name} does not mention {pattern}"
                )

    def test_every_mcp_tool_is_named_in_the_readme(self):
        text = read(README)
        tools = Session(None, evidence_pages=True, wiki=True).tools
        for name in (t["name"] for t in tools):
            self.assertTrue(
                name in text, f"README.md does not name the MCP tool {name}"
            )

    def test_every_ci_job_is_named_in_the_readme(self):
        workflow = read(ROOT / ".github" / "workflows" / "tests.yml")
        jobs = re.findall(r"^    name: (.+)$", workflow, re.MULTILINE)
        self.assertTrue(jobs)
        text = read(README)
        for job in jobs:
            # A matrix job is documented by its fixed prefix, e.g. "unittest".
            stem = job.split(" (", 1)[0].split("${{", 1)[0].strip()
            self.assertTrue(stem in text, f"README.md does not name the CI job {job!r}")

    def test_stated_tool_counts_are_real_ones(self):
        def size(**flags):
            return len(Session(None, **flags).tools)

        valid = {
            size(),
            size(evidence_pages=True),
            size(wiki=True),
            size(evidence_pages=True, wiki=True),
        }
        wrong = []
        for doc in prose_files():
            for line_no, line in enumerate(read(doc).splitlines(), 1):
                for match in TOOL_COUNT.finditer(line):
                    word = (match.group("n") or match.group("n2")).lower()
                    count = NUMBERS.get(word, int(word) if word.isdigit() else -1)
                    if count not in valid:
                        wrong.append(
                            f"{doc.relative_to(ROOT)}:{line_no}: {match.group(0)}"
                        )
        self.assertEqual(
            wrong,
            [],
            f"tool counts must be one of {sorted(valid)} (the real tool sets)",
        )

    def test_the_count_check_catches_a_stale_number(self):
        # Positive control: the pattern does find the phrasings that went stale before.
        for phrase in (
            "five tools by default",
            "has six tools",
            "6 default metadata-only tools",
            "its tool count: six by default, seven with `--evidence-pages`, eight with `--wiki`",
        ):
            self.assertIsNotNone(TOOL_COUNT.search(phrase), phrase)

    def test_cursor_mcp_states_what_is_indexed(self):
        text = read(CURSOR_MCP).lower()
        for not_indexed in ("bicep", "dockerfile", "collector", "opentelemetry"):
            self.assertIn(
                not_indexed,
                text,
                f"docs/CURSOR_MCP.md does not say {not_indexed} is not indexed",
            )
        roles = {HOOK_ROLE, MCP_SERVER_ROLE, CI_WORKFLOW_ROLE} | {
            role for _, role in SKILL_PATTERNS
        }
        for role in roles:
            self.assertIn(
                role.lower(),
                text,
                f"docs/CURSOR_MCP.md does not name the role {role!r}",
            )
        # Pin the path patterns too, so a source added by pattern (not just by role
        # string) can't silently drop out of "what is indexed" the way the skill
        # library patterns (LIBRARY_PATTERNS) did.
        raw_text = read(CURSOR_MCP)
        for pattern in (
            list(HOOK_PATTERNS)
            + list(MCP_SERVER_PATTERNS)
            + [p for p, _ in SKILL_PATTERNS]
            + list(LIBRARY_PATTERNS)
        ):
            self.assertIn(
                pattern,
                raw_text,
                f"docs/CURSOR_MCP.md does not mention the path pattern {pattern!r}",
            )


if __name__ == "__main__":
    unittest.main()
