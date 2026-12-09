"""The MCP tool contract is pinned (docs/VERSIONING.md, "MCP tool contract").

Agents depend on tool names and input schemas. A change to either fails here until
tests/fixtures/mcp_tool_contract.json is regenerated on purpose and the change is classified in
CHANGELOG.md as additive or breaking. Regenerate with:

    python -c "import json; from org_context.mcp_server import Session, VERSION; t = Session(None, evidence_pages=True, wiki=True).tools; print(json.dumps({'protocol': VERSION, 'tools': [{'name': x['name'], 'inputSchema': x['inputSchema']} for x in t]}, indent=2, sort_keys=True))" > tests/fixtures/mcp_tool_contract.json
"""

import json
import unittest
from pathlib import Path

from org_context.mcp_server import TOOLS, VERSION, Session

GOLDEN = Path(__file__).parent / "fixtures" / "mcp_tool_contract.json"


def current():
    tools = Session(None, evidence_pages=True, wiki=True).tools
    return {
        "protocol": VERSION,
        "tools": [{"name": t["name"], "inputSchema": t["inputSchema"]} for t in tools],
    }


class McpContractTests(unittest.TestCase):
    def test_tool_names_and_input_schemas_match_the_pinned_contract(self):
        golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
        self.assertEqual(
            json.loads(json.dumps(current(), sort_keys=True)),
            golden,
            "The MCP tool contract changed: classify it in CHANGELOG.md (see "
            "docs/VERSIONING.md) and regenerate tests/fixtures/mcp_tool_contract.json.",
        )

    def test_default_tool_set_is_a_prefix_of_the_full_one(self):
        # Opt-in tools are only ever added after the default set, never in place of it.
        names = [t["name"] for t in current()["tools"]]
        self.assertEqual(names[: len(TOOLS)], [t["name"] for t in TOOLS])

    def test_no_tool_schema_uses_top_level_composition_keywords(self):
        # anyOf/oneOf/allOf at a tool's inputSchema root is rejected by some clients
        # (e.g. the Anthropic Messages API); enforce "required unless" at runtime instead.
        for tool in current()["tools"]:
            for keyword in ("anyOf", "oneOf", "allOf"):
                self.assertNotIn(
                    keyword,
                    tool["inputSchema"],
                    f"{tool['name']}'s inputSchema uses top-level {keyword}",
                )
