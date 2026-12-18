"""The docs name what the code has: facts are read from code and config, not hand-picked phrases.

Four merged PRs once left the README listing three skill patterns, the wrong tool count and a
stale get_reference_blueprint answer; nothing noticed until someone asked. This test fails on the
PR that adds a pattern, tool or CI job until the docs say so, and on any stated tool count that is
not a real one.
"""

import re
import unittest
from pathlib import Path

from org_context import cli, extension_manifest, project_summary
from org_context.capability_sources import EVIDENCE_KINDS
from org_context.ci_surface import ROLE as CI_WORKFLOW_ROLE
from org_context.hook_config import PATTERNS as HOOK_PATTERNS
from org_context.hook_config import ROLE as HOOK_ROLE
from org_context.mcp_config import PATTERNS as MCP_SERVER_PATTERNS
from org_context.mcp_config import ROLE as MCP_SERVER_ROLE
from org_context.mcp_server import Session
from org_context.skill_frontmatter import (
    LIBRARY_PATTERNS,
    PLUGIN_ROLE,
    SKILL_PATTERNS,
)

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

# "7 by default, 8 with `--evidence-pages`, 9 with `--wiki`, 10 with both": every number on such a
# line names one Session flag set, so each is checked against that set, not only the first.
FLAGGED_COUNT = re.compile(
    r"\b(?P<n>" + _NUMBER + r")\s+(?:tools\s+)?"
    r"(?P<flags>by default|with `--evidence-pages`|with `--wiki`|with both)",
    re.IGNORECASE,
)
FLAG_SETS = {
    "by default": {},
    "with `--evidence-pages`": {"evidence_pages": True},
    "with `--wiki`": {"wiki": True},
    "with both": {"evidence_pages": True, "wiki": True},
}
# A documented signature, e.g. `find_capabilities(query?, role?, ...)`.
SIGNATURE = re.compile(r"`(?P<name>[a-z_]+)\((?P<params>[^`()]*)\)`")
# The roles each capability source's scan writes. A source added to capability_sources fails
# test_every_capability_source_has_its_roles_here until its roles are listed here (and so
# checked in docs/CURSOR_MCP.md). The manifest's role is free text, so it has none of its own.
ROLES_BY_EVIDENCE_KIND = {
    "capability_manifest": (),
    "skill_frontmatter": tuple(sorted({role for _, role in SKILL_PATTERNS})),
    "plugin_manifest": (PLUGIN_ROLE,),
    "extension_manifest": (extension_manifest.ROLE,),
    "hook_config": (HOOK_ROLE,),
    "mcp_config": (MCP_SERVER_ROLE,),
    "project_summary": (project_summary.ROLE,),
    "workflow": (CI_WORKFLOW_ROLE,),
}


def count_errors(text, size):
    """Each 'N <flag set>' in a paragraph that states the tool count, where N is not that set's size.

    Paragraphs, not lines: the sentence wraps, and its later numbers sit on the next line.
    """
    wrong = []
    for para in re.split(r"\n\s*\n", text):
        joined = " ".join(para.split())
        if not TOOL_COUNT.search(joined) and "tool count" not in joined.lower():
            continue
        for match in FLAGGED_COUNT.finditer(joined):
            word = match.group("n").lower()
            count = NUMBERS.get(word, int(word) if word.isdigit() else -1)
            expected = size(**FLAG_SETS[match.group("flags").lower()])
            if count != expected:
                wrong.append(f"{match.group(0)!r} (is {expected})")
    return wrong


def signature_errors(text, tools):
    """Documented signatures whose parameters or optional marks differ from the inputSchema."""
    wrong = []
    for match in SIGNATURE.finditer(text):
        tool = tools.get(match.group("name"))
        if tool is None:
            continue
        schema = tool["inputSchema"]
        params = [p.strip() for p in match.group("params").split(",") if p.strip()]
        documented = {p.rstrip("?"): p.endswith("?") for p in params}
        schema_props = set(schema.get("properties", {}))
        required = set(schema.get("required", ()))
        expected = {name: name not in required for name in schema_props}
        if documented != expected:
            wrong.append(f"{match.group(0)}: schema is {sorted(expected.items())}")
    return wrong


def section(text, heading):
    start = text.index(heading)
    end = text.find("\n## ", start + len(heading))
    return text[start : end if end != -1 else len(text)]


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

    def test_every_number_on_a_tool_count_line_is_real(self):
        def size(**flags):
            return len(Session(None, **flags).tools)

        wrong = []
        for doc in prose_files():
            for err in count_errors(read(doc), size):
                wrong.append(f"{doc.relative_to(ROOT)}: {err}")
        self.assertEqual(wrong, [])

    def test_the_flagged_count_check_catches_a_later_stale_number(self):
        # Positive control: a line whose first number is right and a later one is not.
        def size(**flags):
            return len(Session(None, **flags).tools)

        right = size()
        stale = size(wiki=True) + 1
        # Wrapped as in docs/CURSOR_MCP.md: the stale number is on the second line.
        line = (
            f"its tool count: {right} by default, {size(evidence_pages=True)} with\n"
            f"`--evidence-pages`, {stale} with `--wiki`, "
            f"{size(evidence_pages=True, wiki=True)} with both"
        )
        self.assertEqual(len(count_errors(line, size)), 1)

    def test_documented_signatures_match_the_input_schema(self):
        tools = {
            t["name"]: t for t in Session(None, evidence_pages=True, wiki=True).tools
        }
        wrong = []
        for doc in prose_files():
            for err in signature_errors(read(doc), tools):
                wrong.append(f"{doc.relative_to(ROOT)}: {err}")
        self.assertEqual(wrong, [])

    def test_the_signature_check_catches_a_wrong_optional_mark(self):
        # Positive control: query written as required, which the schema does not require.
        tools = {t["name"]: t for t in Session(None).tools}
        self.assertTrue(
            signature_errors(
                "`find_capabilities(query, role?, project_id?, offset?, limit?)`", tools
            )
        )
        self.assertFalse(
            signature_errors(
                "`find_capabilities(query?, role?, project_id?, offset?, limit?)`",
                tools,
            )
        )

    def test_every_capability_source_has_its_roles_here(self):
        self.assertEqual(set(ROLES_BY_EVIDENCE_KIND), set(EVIDENCE_KINDS))

    def test_what_is_indexed_names_every_role_and_its_paths(self):
        text = section(read(CURSOR_MCP), "## What is indexed")
        for roles in ROLES_BY_EVIDENCE_KIND.values():
            for role in roles:
                self.assertIn(
                    f"`role: {role}`",
                    text,
                    f"docs/CURSOR_MCP.md 'What is indexed' does not list role {role!r}",
                )
        paths = (
            [p for p in cli.PATTERNS if p.startswith(".github/workflows/")]
            + list(cli.PIPELINE_PATTERNS)
            + [p for p in cli.PATTERNS + cli.ALLOWED if p.endswith("plugin.json")]
            + list(extension_manifest.PATTERNS)
        )
        for pattern in paths:
            self.assertIn(
                f"`{pattern}`",
                text,
                f"docs/CURSOR_MCP.md 'What is indexed' does not list {pattern!r}",
            )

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
