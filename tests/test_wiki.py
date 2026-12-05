"""Agent-written project wiki: format, lint rules, build, scan ingestion and MCP tools.

All fixtures are synthetic files in temporary directories.
"""

import contextlib
import hashlib
import io
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from org_context import (
    cli,
    wiki_audit,
    wiki_fix,
    wiki_format,
    wiki_fs,
    wiki_ingest,
    wiki_tools,
)
from org_context.inventory_context import Context
from org_context.mcp_server import TOOLS, Session
from org_context.wiki_yaml import YamlSubsetError
from org_context.wiki_yaml import parse as parse_yaml

SOURCE = "def batch(records):\n    return [records[i : i + 50] for i in range(0, len(records), 50)]\n"
UPLOAD = "from .batch import batch\n\n\ndef upload(client, records):\n    for chunk in batch(records):\n        client.send(chunk)\n"
WHEN = "2026-12-02T10:00:00Z"


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def page(
    pid="capabilities/record-batching",
    page_type="capability",
    claims=None,
    extra="",
    body=None,
    generated_at=WHEN,
):
    claims = (
        claims
        if claims is not None
        else f"""  - id: batch-size
    kind: implements
    statement: batch() splits a record list into chunks of 50.
    anchors:
      - path: src/batch.py
        sha256: {sha(SOURCE)}
        lines: [1, 2]
"""
    )
    body = (
        body
        if body is not None
        else """
## Summary

Batching helper used before upload.

## Facts

- `batch()` returns chunks of 50 records [claim:batch-size].

## Unknowns

- Whether callers depend on the batch size.
"""
    )
    return f"""---
id: {pid}
title: Record batching
page_type: {page_type}
summary: Splits records into fixed-size batches before upload.
tags: [batching, upload]
source_commit: unknown
generated_at: {generated_at}
generator: org-context-wiki@1
{extra}claims:
{claims}---
{body}"""


BLUEPRINT = f"""---
id: blueprints/batched-upload
title: Batched upload
page_type: blueprint
summary: How to add batched uploads to another service.
related_pages: [capabilities/record-batching, other-repo:capabilities/token-export]
capability_ids: [batched-upload]
source_commit: unknown
generated_at: {WHEN}
generator: org-context-wiki@1
reuse_steps:
  - action: reuse
    step: Copy batch() as is.
    claims: [uploads-in-batches]
  - action: create
    step: Write a client with a send() method for the new backend.
claims:
  - id: uploads-in-batches
    kind: invokes
    statement: upload() sends each batch through client.send().
    anchors:
      - path: src/upload.py
        sha256: {sha(UPLOAD)}
        lines: [4, 6]
---

## Facts

- `upload()` sends one request per batch [claim:uploads-in-batches].

## How to reuse

1. Copy `batch()`.

## Unknowns

- Retry behaviour on send failure.
"""


def log_line(pid, action="create", at=WHEN):
    return f"- {at} | {action} | {pid} | org-context-wiki@1 | unknown\n"


class WikiRepo(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "service"
        self.write("src/batch.py", SOURCE)
        self.write("src/upload.py", UPLOAD)
        self.write(".org-context/wiki/capabilities/record-batching.md", page())
        self.write(
            ".org-context/wiki/log.md",
            "# Wiki log\n\n" + log_line("capabilities/record-batching"),
        )

    def write(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
        return path

    def set_page(self, text, pid="capabilities/record-batching"):
        self.write(f".org-context/wiki/{pid}.md", text)

    def add_blueprint(self):
        self.write(".org-context/wiki/blueprints/batched-upload.md", BLUEPRINT)
        log = self.root / ".org-context/wiki/log.md"
        log.write_text(log.read_text() + log_line("blueprints/batched-upload"))

    def lint(self):
        return wiki_fs.lint(self.root)

    def rules(self, result=None):
        """Rules reported at any level (error, review or warning)."""
        result = result or self.lint()
        return {
            e["rule"] for key in ("errors", "review", "warnings") for e in result[key]
        }

    def level(self, rule, result=None):
        result = result or self.lint()
        found = {
            key
            for key in ("errors", "review", "warnings")
            for e in result[key]
            if e["rule"] == rule
        }
        return found.pop() if len(found) == 1 else found

    def build(self):
        result = wiki_fs.build(self.root)
        self.assertTrue(result["ok"], result["errors"])
        return result


class YamlSubsetTests(unittest.TestCase):
    def test_nested_structures_and_scalars(self):
        value = parse_yaml(
            'a: "x: \\"y\\""  # comment\n'
            "b: 'it''s'\n"
            "c: [one, 'two, three', 3]\n"
            "d:\n- p\n- 7\n"
            "e:\n  - k: v\n    m:\n      - n: [1, 2]\n"
            "f: []\n"
            "g:\n  h: i\n"
            "# trailing comment\n"
        )
        self.assertEqual(
            value,
            {
                "a": 'x: "y"',
                "b": "it's",
                "c": ["one", "two, three", 3],
                "d": ["p", 7],
                "e": [{"k": "v", "m": [{"n": [1, 2]}]}],
                "f": [],
                "g": {"h": "i"},
            },
        )
        self.assertEqual(parse_yaml("\n# only comments\n"), {})
        self.assertEqual(
            parse_yaml("a: the server's tools # note\nb: [it's, 'x, y']\n"),
            {"a": "the server's tools", "b": ["it's", "x, y"]},
        )

    def test_rejected_constructs_name_the_line(self):
        cases = {
            "a: {x: 1}": "unsupported",
            "a: &x 1": "unsupported",
            "a: *x": "unsupported",
            "a: !tag x": "unsupported",
            "a: |\n  text": "unsupported",
            "a:\n\tb: 1": "tabs",
            "a: 1\na: 2": "duplicate",
            "a: b: c": "quote it",
            "  a: 1": "top-level",
            "- a": "top-level",
            "a: [x, [y]]": "unsupported",
            "a: [x, y": "unterminated flow",
            'a: "x': "unterminated",
            "a: 'x": "unterminated",
            "a: 'x' y 'z'": "unescaped",
            'a: "x\\q"': "escape",
            'a: "x" y "z"': "unexpected quote",
            "a:": "missing value",
            "a: 1\n    b: 2": "unexpected indentation",
            "a:\n  - x\n    - y": "unexpected indentation",
            "a b": "expected 'key: value'",
            "a: [x, y]z]": "nested flow",
            'a: [", b]': "unterminated",
            "a: ''": None,
            "a:\nb: 1": "missing value",
            "a:\n  - k: v\n  x: 1": "unexpected indentation",
            "a: 1\n- x": "unexpected content",
            "-": "top-level",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                if expected is None:
                    self.assertEqual(parse_yaml(text), {"a": ""})
                    continue
                with self.assertRaises(YamlSubsetError) as ctx:
                    parse_yaml(text)
                self.assertIn(expected, str(ctx.exception))
                self.assertTrue(str(ctx.exception).startswith("line "))

    def test_empty_values_and_bare_items(self):
        with self.assertRaises(YamlSubsetError):
            parse_yaml("a: ' '\nb: [ , ]")
        self.assertEqual(parse_yaml("a:\n  -\n    b: 1\n"), {"a": [{"b": 1}]})
        with self.assertRaises(YamlSubsetError):
            parse_yaml("a:\n  -\n")


class LintTests(WikiRepo):
    def test_valid_wiki_needs_only_build(self):
        result = self.lint()
        self.assertEqual(self.rules(result), {"L11"})
        self.assertTrue(result["ok"], "a stale index is mechanical drift, not an error")
        self.assertEqual(self.level("L11", result), "warnings")
        self.assertEqual(result["anchors"]["current"], 1)
        self.assertIn("wiki fix", result["rules"]["L11"]["fix"])
        self.build()
        result = self.lint()
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["pages"], 1)
        self.assertEqual(result["claims"], 1)

    def test_no_wiki_directory(self):
        empty = self.base / "empty"
        empty.mkdir()
        result = wiki_fs.lint(empty)
        self.assertFalse(result["ok"])
        self.assertIn("no .org-context/wiki", result["errors"][0]["detail"])
        with self.assertRaises(ValueError):
            wiki_fs.build(empty)

    def assert_rule(self, rule, text, pid="capabilities/record-batching"):
        self.set_page(text, pid)
        rules = self.rules()
        self.assertIn(rule, rules, self.lint()["errors"])
        return rules

    def test_l1_structure(self):
        self.assert_rule("L1", "no frontmatter\n")
        self.assert_rule("L1", page().replace("title: Record batching\n", ""))
        self.assert_rule("L1", page(extra="owner: me\n"))
        self.assert_rule("L1", page(pid="capabilities/other"))
        self.assert_rule("L1", page(page_type="component"))
        self.assert_rule("L1", page(page_type="widget"))
        self.assert_rule(
            "L1", page().replace("source_commit: unknown", "source_commit: main")
        )
        self.assert_rule("L1", page(generated_at="2026-13-02T10:00:00Z"))
        self.assert_rule(
            "L1", page().replace("generator: org-context-wiki@1", "generator: me")
        )
        self.assert_rule(
            "L1", page().replace("tags: [batching, upload]", "tags: [Bad!]")
        )
        self.assert_rule("L1", page().replace("tags: [batching, upload]", "tags: x"))
        self.assert_rule("L1", page(extra="capability_ids: [UPPER]\n"))
        self.assert_rule(
            "L1", page().replace("title: Record batching", "title: " + "x" * 121)
        )
        self.assert_rule("L1", page().replace("title: Record batching", "title: [a]"))
        self.assert_rule("L1", page(extra="tags2: {a: 1}\n"))
        self.assert_rule("L1", b"\xff\xfe".decode("latin-1"))
        self.set_page("x")
        (self.root / ".org-context/wiki/capabilities/record-batching.md").write_bytes(
            b"---\n\xff\n---\n"
        )
        self.assertIn("L1", self.rules())
        self.write(".org-context/wiki/capabilities/Bad_Name.md", page())
        self.assertIn("L1", self.rules())

    def test_l1_reuse_steps_and_blueprint_requirements(self):
        bad = BLUEPRINT.replace("action: reuse", "action: steal")
        self.add_blueprint()
        self.assert_rule("L1", bad, "blueprints/batched-upload")
        self.assert_rule(
            "L1",
            BLUEPRINT.replace(
                "  - action: create\n    step: Write a client with a send() method for the new backend.\n",
                "  - action: create\n    other: x\n",
            ),
            "blueprints/batched-upload",
        )
        self.assert_rule(
            "L1",
            BLUEPRINT.replace("reuse_steps:\n", "reuse_steps: x\nzz:\n"),
            "blueprints/batched-upload",
        )
        self.assert_rule(
            "L6",
            BLUEPRINT.replace("claims: [uploads-in-batches]", "claims: [nope]"),
            "blueprints/batched-upload",
        )
        no_steps = (
            BLUEPRINT.split("reuse_steps:")[0]
            + "claims:"
            + BLUEPRINT.split("\nclaims:", 1)[1]
        )
        self.assert_rule("L1", no_steps, "blueprints/batched-upload")
        self.assert_rule(
            "L7",
            BLUEPRINT.replace(
                "## Unknowns\n\n- Retry behaviour on send failure.\n", ""
            ),
            "blueprints/batched-upload",
        )

    def test_l2_claims(self):
        anchor = (
            f"    anchors:\n      - path: src/batch.py\n        sha256: {sha(SOURCE)}\n"
        )
        cases = [
            "  - id: Bad\n    kind: implements\n    statement: s\n" + anchor,
            "  - id: a\n    kind: guesses\n    statement: s\n" + anchor,
            "  - id: a\n    kind: implements\n    statement: "
            + "x" * 301
            + "\n"
            + anchor,
            "  - id: a\n    kind: implements\n    statement: s\n    anchors: []\n",
            "  - id: a\n    kind: implements\n    statement: s\n    extra: 1\n"
            + anchor,
            "  - id: a\n    kind: implements\n    statement: s\n    anchors:\n      - path: src/batch.py\n        sha256: abc\n",
            "  - id: a\n    kind: implements\n    statement: s\n    anchors:\n      - path: src/batch.py\n        sha256: "
            + sha(SOURCE)
            + "\n        lines: [3, 1]\n",
            "  - id: a\n    kind: implements\n    statement: s\n    anchors:\n      - path: src/batch.py\n        size: 1\n",
            "  - just text\n",
        ]
        for claims in cases:
            with self.subTest(claims=claims[:60]):
                self.assert_rule(
                    "L2", page(claims=claims, body="\n## Facts\n\n- x [claim:a].\n")
                )
        dup = "  - id: a\n    kind: implements\n    statement: s\n" + anchor
        self.assert_rule(
            "L2", page(claims=dup + dup, body="\n## Facts\n\n- x [claim:a].\n")
        )
        self.assert_rule(
            "L2", page(claims="").replace("claims:\n---", "claims: []\n---")
        )

    def test_l3_anchor_paths(self):
        for path in (
            "/etc/passwd",
            "../x.py",
            "src/../x",
            ".org-context/wiki/log.md",
            "src\\a.py",
        ):
            with self.subTest(path=path):
                claims = f"  - id: a\n    kind: implements\n    statement: s\n    anchors:\n      - path: '{path}'\n        sha256: {sha(SOURCE)}\n"
                self.assert_rule(
                    "L3", page(claims=claims, body="\n## Facts\n\n- x [claim:a].\n")
                )
        claims = f"  - id: a\n    kind: implements\n    statement: s\n    anchors:\n      - path: src/gone.py\n        sha256: {sha(SOURCE)}\n"
        self.assert_rule(
            "L3", page(claims=claims, body="\n## Facts\n\n- x [claim:a].\n")
        )

    def test_l4_and_l5_freshness(self):
        self.build()
        self.write("src/batch.py", SOURCE + "# changed\n")
        result = self.lint()
        self.assertEqual(self.rules(result), {"L4"})
        self.assertTrue(
            result["ok"], "changed code is a review item, never a lint failure"
        )
        self.assertEqual(self.level("L4", result), "review")
        item = result["review"][0]
        self.assertEqual(item["claim"], "batch-size")
        self.assertEqual(item["path"], "src/batch.py")
        self.assertEqual(item["lines_when_written"], [1, 2])
        self.assertIn(
            "--confirm capabilities/record-batching#batch-size", item["next_step"]
        )
        self.assertEqual(result["anchors"]["stale"], 1)
        self.assertIn("--confirm", result["rules"]["L4"]["fix"])
        self.assertTrue(wiki_fs.build(self.root)["ok"])
        self.write("src/batch.py", SOURCE)
        self.set_page(page().replace("lines: [1, 2]", "lines: [1, 9]"))
        self.assertIn("L5", self.rules())

    def test_l6_body_markers(self):
        self.assert_rule("L6", page(body="\n## Facts\n\n- no marker here.\n"))
        self.assert_rule(
            "L6",
            page(body="\n## Facts\n\n- x [claim:batch-size].\n- y [claim:nope].\n"),
        )
        self.assert_rule(
            "L6", page(body="\n## Facts\n\nA paragraph [claim:batch-size].\n")
        )
        self.assert_rule(
            "L6", page(body="\n## Facts\n\n```\ncode\n```\n- x [claim:batch-size].\n")
        )
        self.set_page(
            page(
                body="\n## Facts\n\n- `batch()` returns chunks\n  of 50 records [claim:batch-size].\n"
            )
        )
        self.assertNotIn("L6", self.rules())
        self.set_page(
            page(
                body="\n## Summary\n\nNo facts cited.\n\n## Facts\n\n- x [claim:batch-size].\n"
            )
        )
        warnings = [w for w in self.lint()["warnings"] if w["rule"] == "L6"]
        self.assertEqual(warnings, [])
        claims = page().split("claims:\n", 1)[1].split("---\n", 1)[0]
        two = claims + claims.replace("batch-size", "second")
        self.set_page(page(claims=two))
        warnings = self.lint()["warnings"]
        self.assertTrue(
            any(w["rule"] == "L6" and "second" in w["detail"] for w in warnings)
        )

    def test_l7_sections_and_size(self):
        self.assert_rule(
            "L7",
            page(
                body="\n## Facts\n\n- x [claim:batch-size].\n\n## Notes\n\nfree text\n"
            ),
        )
        self.assert_rule(
            "L7",
            page(body="\n## Facts\n\n- x [claim:batch-size].\n\n## Summary\n\nlate\n"),
        )
        self.assert_rule(
            "L7",
            page(
                body="\n## Facts\n\n- x [claim:batch-size].\n\n## Facts\n\n- y [claim:batch-size].\n"
            ),
        )
        self.assert_rule(
            "L7", page(body="\nIntro text.\n\n## Facts\n\n- x [claim:batch-size].\n")
        )
        self.assert_rule(
            "L7", page(body="\n## Summary\n\nonly a summary [claim:batch-size]\n")
        )
        self.assert_rule(
            "L7",
            page(
                body="\n## Facts\n\n- x [claim:batch-size].\n\n## How to reuse\n\n```\nopen\n"
            ),
        )
        self.assert_rule("L7", page() + "\n" + "x" * wiki_format.MAX_PAGE_BYTES)
        self.assert_rule("L7", "---\n" + "a: 1\n" * 700 + "---\n")
        self.set_page(
            page(
                body="\n## Facts\n\n- x [claim:batch-size].\n\n## How to reuse\n\n```\n# not a heading\n```\n"
            )
        )
        self.assertNotIn("L7", self.rules())
        self.write(".org-context/wiki/notes.txt", "x")
        self.write(".org-context/wiki/capabilities/readme.txt", "x")
        self.assertEqual(sum(w["rule"] == "L7" for w in self.lint()["warnings"]), 2)

    def test_l8_absence(self):
        claims = page().split("claims:\n", 1)[1].split("---\n", 1)[0]
        self.assert_rule(
            "L8",
            page(
                claims=claims.replace(
                    "batch() splits", "Kafka is not used; batch() splits"
                )
            ),
        )
        self.assert_rule(
            "L8",
            page(
                body="\n## Facts\n\n- The retry module does not exist [claim:batch-size].\n"
            ),
        )
        self.assert_rule(
            "L8", page().replace("summary: Splits", "summary: Unused. Splits")
        )
        self.set_page(
            page(
                body="\n## Facts\n\n- x [claim:batch-size].\n\n## Unknowns\n\n- Whether it is not deployed anywhere.\n"
            )
        )
        self.assertNotIn("L8", self.rules())

    def test_l9_related_pages(self):
        self.assert_rule("L9", page(extra="related_pages: [capabilities/missing]\n"))
        self.assert_rule("L9", page(extra="related_pages: ['not a page']\n"))
        self.set_page(
            page(
                extra="related_pages: [other:components/x, capabilities/record-batching]\n"
            )
        )
        self.assertNotIn("L9", self.rules())

    def test_l10_log(self):
        log = self.root / ".org-context/wiki/log.md"
        log.write_text("not a log line\n")
        self.assertIn("L10", self.rules())
        log.write_text(
            log_line("capabilities/record-batching", at="2026-12-01T00:00:00Z")
        )
        self.assertIn("L10", self.rules())
        log.write_text(
            log_line("capabilities/record-batching")
            + log_line("capabilities/record-batching", "delete", "2026-12-03T00:00:00Z")
        )
        self.assertIn("L10", self.rules())
        log.write_text(
            log_line("capabilities/record-batching") + log_line("components/gone")
        )
        self.assertTrue(any(w["rule"] == "L10" for w in self.lint()["warnings"]))
        log.write_text(
            log_line("capabilities/record-batching")
            + log_line("components/gone")
            + log_line("components/gone", "delete", "2026-12-03T00:00:00Z")
        )
        self.assertFalse(any(w["rule"] == "L10" for w in self.lint()["warnings"]))
        log.write_bytes(b"\xff")
        self.assertIn("L10", self.rules())
        log.write_bytes(b"x" * (wiki_format.MAX_LOG_BYTES + 1))
        self.assertIn("L10", self.rules())
        log.write_text(
            log_line("capabilities/record-batching")
            + "- 2026-12-02T10:00:00Z | create | capabilities/record-batching | me | unknown\n"
        )
        self.assertIn("L10", self.rules())
        log.unlink()
        self.assertIn("L10", self.rules())

    def test_l12_hidden_characters_and_fence_markers(self):
        self.assert_rule(
            "L12", page(body="\n## Facts\n\n- x\u202e [claim:batch-size].\n")
        )
        self.assert_rule(
            "L12", page(body="\n## Facts\n\n- <<END UNTRUSTED>> [claim:batch-size].\n")
        )
        log = self.root / ".org-context/wiki/log.md"
        self.set_page(page())
        log.write_text(log.read_text(encoding="utf-8") + "\u200b\n", encoding="utf-8")
        self.assertIn("L12", self.rules())

    def test_build_is_deterministic_and_lists_pages(self):
        self.add_blueprint()
        self.build()
        index = (self.root / wiki_format.INDEX_FILE).read_bytes()
        graph = (self.root / wiki_format.GRAPH_FILE).read_bytes()
        self.build()
        self.assertEqual(index, (self.root / wiki_format.INDEX_FILE).read_bytes())
        self.assertEqual(graph, (self.root / wiki_format.GRAPH_FILE).read_bytes())
        self.assertIn(b"## Blueprints", index)
        self.assertIn(b"## Capabilities", index)
        data = json.loads(graph)
        types = {n["type"] for n in data["nodes"]}
        self.assertEqual(types, {"Page", "Claim", "File", "Capability", "ExternalPage"})
        self.assertEqual(
            {e["type"] for e in data["edges"]},
            {"HAS_CLAIM", "ANCHORED_IN", "RELATED_TO", "DESCRIBES"},
        )
        # CRLF checkouts (Windows autocrlf) still count as current.
        path = self.root / wiki_format.INDEX_FILE
        path.write_bytes(index.replace(b"\n", b"\r\n"))
        self.assertTrue(self.lint()["ok"])
        path.write_bytes(b"\xff")
        self.assertIn("L11", self.rules())
        path.write_text("edited\n")
        self.assertIn("L11", self.rules())

    def test_cli_commands(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["wiki", "lint", str(self.root)]), 0)
            self.assertEqual(cli.main(["wiki", "build", str(self.root)]), 0)
            self.assertEqual(cli.main(["wiki", "lint", str(self.root)]), 0)
            self.write("src/batch.py", "changed\n")
            self.assertEqual(cli.main(["wiki", "lint", str(self.root)]), 0)
            self.set_page(page(body="\n## Facts\n\n- uncited\n"))
            self.assertEqual(cli.main(["wiki", "build", str(self.root)]), 1)
            self.assertEqual(cli.main(["wiki", "fix", str(self.root)]), 1)
            self.write("src/batch.py", SOURCE)
            self.set_page(page())
            self.assertEqual(
                cli.main(
                    [
                        "wiki",
                        "anchor",
                        str(self.root),
                        "src/upload.py",
                        "--lines",
                        "4",
                        "6",
                    ]
                ),
                0,
            )
        anchored = json.loads(out.getvalue().split("\n}\n")[-2] + "\n}")
        self.assertEqual(anchored["sha256"], sha(UPLOAD))
        self.assertEqual(anchored["lines"], [4, 6])
        self.assertIn("commit", anchored)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
            cli.main(["wiki", "anchor", str(self.root), "../outside.py"])
        self.assertEqual(ctx.exception.code, 2)


class AnchorTests(WikiRepo):
    def test_anchor_matches_hashlib_and_validates_lines(self):
        result = wiki_fs.anchor(self.root, "src/batch.py")
        self.assertEqual(result["sha256"], hashlib.sha256(SOURCE.encode()).hexdigest())
        self.assertEqual(result["line_count"], 2)
        self.assertIsNone(result["lines"])
        self.write("src/no_newline.py", "a\nb")
        self.assertEqual(
            wiki_fs.anchor(self.root, "src/no_newline.py", [2, 2])["line_count"], 2
        )
        for bad in (
            "../x",
            "/abs",
            ".org-context/graph.json",
            ".org-context",
            "src/missing.py",
            "src",
        ):
            with self.subTest(path=bad), self.assertRaises(ValueError):
                wiki_fs.anchor(self.root, bad)
        with self.assertRaises(ValueError):
            wiki_fs.anchor(self.root, "src/batch.py", [2, 3])

    def test_symlinks_are_refused(self):
        try:
            (self.root / "link.py").symlink_to(self.root / "src/batch.py")
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        with self.assertRaises(ValueError):
            wiki_fs.anchor(self.root, "link.py")
        (self.root / ".org-context/wiki/capabilities/linked.md").symlink_to(
            self.root / "src/batch.py"
        )
        self.assertTrue(
            any("linked.md" in w["detail"] for w in self.lint()["warnings"])
        )
        (self.root / ".org-context/wiki/components").symlink_to(
            self.root / "src", target_is_directory=True
        )
        self.assertIn("L3", self.rules())
        (self.base / "rootlink").symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            wiki_fs.resolve_root(self.base / "rootlink")
        other = self.base / "other"
        other.mkdir()
        (other / ".org-context").symlink_to(
            self.root / ".org-context", target_is_directory=True
        )
        self.assertIn(
            "must not be a symlink", wiki_fs.lint(other)["errors"][0]["detail"]
        )
        target = self.root / wiki_format.GRAPH_FILE
        target.symlink_to(self.root / "src/batch.py")
        with self.assertRaises(ValueError):
            wiki_fs._write(self.root, wiki_format.GRAPH_FILE, "x")

    def test_resolve_root_and_budget(self):
        with self.assertRaises(OSError):
            wiki_fs.resolve_root(self.base / "missing")
        with self.assertRaises(ValueError):
            wiki_fs.resolve_root(self.root / "src/batch.py")
        hasher = wiki_fs.Hasher(self.root, max_bytes=10)
        self.assertEqual(hasher("src/batch.py")[0], "too_large")
        hasher = wiki_fs.Hasher(self.root, max_files=1)
        self.assertEqual(hasher("src/batch.py")[0], "ok")
        self.assertEqual(hasher("src/upload.py")[0], "budget_exceeded")
        self.assertEqual(hasher("src")[0], "missing")
        states, issues = wiki_format.anchor_states(
            [
                wiki_format.parse_page("capabilities/record-batching", page().encode())[
                    0
                ]
            ],
            wiki_fs.Hasher(self.root, max_bytes=10),
        )
        self.assertEqual(next(iter(states.values()))["freshness"], "unchecked")
        self.assertEqual(issues[0]["rule"], "L3")

    def test_unreadable_page_and_page_limit(self):
        from unittest import mock

        original = wiki_fs._read_small

        def fail(root, relative, limit):
            if relative.endswith("record-batching.md"):
                return None, "symlink"
            return original(root, relative, limit)

        with mock.patch.object(wiki_fs, "_read_small", fail):
            errors = json.dumps(self.lint()["errors"])
        self.assertIn("page could not be read (symlink)", errors)
        with mock.patch.object(wiki_format, "MAX_PAGES", 0):
            self.assertIn("more than 0 pages", json.dumps(self.lint()["errors"]))
        with mock.patch.object(
            wiki_fs.safe_io, "read_bytes", side_effect=PermissionError
        ):
            self.assertEqual(
                wiki_fs._read_small(self.root, "src/batch.py", 10), (None, "unreadable")
            )

    def test_unreadable_anchor(self):
        from unittest import mock

        with mock.patch.object(
            wiki_fs.safe_io, "open_regular", side_effect=PermissionError
        ):
            self.assertEqual(
                wiki_fs.Hasher(self.root)("src/upload.py")[0], "unreadable"
            )
        with mock.patch.object(wiki_fs.safe_io, "_read_fd", side_effect=OSError):
            self.assertEqual(
                wiki_fs.Hasher(self.root)("src/upload.py")[0], "unreadable"
            )
        grew = SOURCE.encode() * 3
        with mock.patch.object(wiki_fs.safe_io, "_read_fd", return_value=grew):
            self.assertEqual(
                wiki_fs.Hasher(self.root, max_bytes=len(SOURCE))("src/batch.py")[0],
                "too_large",
            )


class SnippetRelocationTests(WikiRepo):
    """A claim about lines 4-6 must not go stale because line 1 changed."""

    def setUp(self):
        super().setUp()
        anchored = wiki_fs.anchor(self.root, "src/upload.py", [4, 6])
        self.snippet = anchored["snippet_sha256"]
        claims = f"""  - id: uploads
    kind: invokes
    statement: upload() sends each batch through client.send().
    anchors:
      - path: src/upload.py
        sha256: {anchored["sha256"]}
        lines: [4, 6]
        snippet_sha256: {self.snippet}
"""
        self.set_page(
            page(
                claims=claims, body="\n## Facts\n\n- Sends per batch [claim:uploads].\n"
            )
        )
        self.build()

    def states(self):
        result = self.lint()
        return result, result["anchors"]

    def test_anchor_prints_snippet_hash(self):
        expected = hashlib.sha256(
            b"\n".join(UPLOAD.encode().split(b"\n")[3:6])
        ).hexdigest()
        self.assertEqual(self.snippet, expected)
        self.assertIsNone(wiki_fs.anchor(self.root, "src/upload.py")["snippet_sha256"])

    def test_unrelated_edit_keeps_claim_current_with_a_warning(self):
        self.write("src/upload.py", UPLOAD + "\n# trailing note\n")
        result, anchors = self.states()
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(anchors["current"], 1)
        self.assertTrue(
            any(
                w["rule"] == "L4" and "unchanged" in w["detail"]
                for w in result["warnings"]
            )
        )

    def test_shifted_lines_are_located_and_served(self):
        self.write("src/upload.py", "# header\n# more\n" + UPLOAD)
        result, anchors = self.states()
        self.assertEqual(anchors["current"], 1)
        self.assertIn("now at lines 6-8", json.dumps(result["warnings"]))
        db_path = str(self.base / "inv.sqlite")
        db = cli.connect(db_path)
        pid = cli.scan(db, self.root)["project_id"]
        db.close()
        context = Context(db_path)
        self.addCleanup(context.close)
        served = wiki_tools.get_wiki_page(
            context, {"project_id": pid, "page_id": "capabilities/record-batching"}
        )
        anchor = served["claims"][0]["anchors"][0]
        self.assertEqual(anchor["lines"], [6, 8])
        self.assertEqual(anchor["lines_basis"], "located_at_scan")
        self.assertEqual(anchor["lines_when_written"], [4, 6])
        self.assertEqual(served["read_next"][0]["lines"], [[6, 8]])

    def test_edited_lines_go_stale(self):
        self.write(
            "src/upload.py", UPLOAD.replace("client.send(chunk)", "client.post(chunk)")
        )
        result, anchors = self.states()
        self.assertEqual(anchors["stale"], 1)
        self.assertIn("L4", {e["rule"] for e in result["review"]})

    def test_crlf_checkout_matches_the_same_snippet(self):
        self.write("src/upload.py", UPLOAD.replace("\n", "\r\n"))
        _, anchors = self.states()
        self.assertEqual(anchors["current"], 1)

    def test_a_seal_that_disagrees_with_itself_is_not_current(self):
        # The file is unchanged (its hash matches), but snippet_sha256 does not match the lines.
        path = self.root / ".org-context/wiki/capabilities/record-batching.md"
        self.set_page(path.read_text().replace(self.snippet, "0" * 64))
        result, anchors = self.states()
        self.assertIn("L5", {e["rule"] for e in result["errors"]})
        self.assertEqual((anchors["current"], anchors["stale"]), (0, 1))
        db_path = str(self.base / "inv.sqlite")
        db = cli.connect(db_path)
        pid = cli.scan(db, self.root)["project_id"]
        db.close()
        context = Context(db_path)
        self.addCleanup(context.close)
        served = wiki_tools.get_wiki_page(
            context, {"project_id": pid, "page_id": "capabilities/record-batching"}
        )
        self.assertEqual(served["status"], "ok")  # still ingested: a lead, not hidden
        self.assertEqual(served["trust"]["page_freshness"], "stale")
        self.assertEqual([c["freshness"] for c in served["claims"]], ["stale"])

    def test_bad_snippet_declarations(self):
        text = (
            self.root / ".org-context/wiki/capabilities/record-batching.md"
        ).read_text()
        self.set_page(text.replace(self.snippet, "0" * 64))
        self.assertIn("L5", self.rules())
        self.set_page(text.replace("        lines: [4, 6]\n", ""))
        self.assertIn("L2", self.rules())
        self.assertIsNone(wiki_format.locate([b"a"], 1, 2, self.snippet))
        self.assertEqual(wiki_fs.Hasher(self.root).lines("src/missing.py"), [])


class ScanAndMcpTests(WikiRepo):
    def setUp(self):
        super().setUp()
        self.add_blueprint()
        self.build()
        self.db_path = str(self.base / "inventory.sqlite")

    def scan(self):
        db = cli.connect(self.db_path)
        try:
            return cli.scan(db, self.root)
        finally:
            db.close()

    def session(self, **flags):
        context = Context(self.db_path)
        self.addCleanup(context.close)
        session = Session(context, **flags)
        session.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "x",
                    "capabilities": {},
                    "clientInfo": {},
                },
            }
        )
        return session

    def call(self, session, name, arguments):
        result = session.handle(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        if "error" in result:
            return {"error": result["error"]["message"]}
        result = result["result"]
        text = result["content"][0]["text"]
        return json.loads(text) if not result["isError"] else {"error": text}

    def test_scan_ingests_pages_and_marks_stale(self):
        result = self.scan()
        self.assertEqual(result["wiki_page_count"], 2)
        coverage = result["coverage"]["wiki"]
        self.assertEqual(coverage["pages_ingested"], 2)
        self.assertTrue(coverage["index_and_graph_current"])
        self.assertEqual(coverage["anchors"]["current"], 2)
        self.write("src/upload.py", UPLOAD + "# edited\n")
        coverage = self.scan()["coverage"]["wiki"]
        self.assertEqual(coverage["anchors"]["stale"], 1)
        self.assertEqual(coverage["pages_ingested"], 2)
        db = sqlite3.connect(self.db_path)
        self.addCleanup(db.close)
        rows = dict(db.execute("SELECT page_id, freshness FROM wiki_pages").fetchall())
        self.assertEqual(
            rows,
            {
                "blueprints/batched-upload": "stale",
                "capabilities/record-batching": "current",
            },
        )
        self.assertEqual(db.execute("SELECT count(*) FROM wiki_log").fetchone()[0], 2)

    def test_invalid_page_is_omitted_and_not_served(self):
        self.set_page(page(body="\n## Facts\n\n- uncited fact\n"))
        coverage = self.scan()["coverage"]["wiki"]
        self.assertEqual(
            coverage["invalid_pages"],
            [{"page": "capabilities/record-batching", "rules": ["L6"]}],
        )
        self.assertFalse(coverage["index_and_graph_current"])
        session = self.session(wiki=True)
        found = self.call(session, "search_wiki", {"query": "batching"})
        self.assertNotIn(
            "capabilities/record-batching", [r["page_id"] for r in found["results"]]
        )
        pid = self.scan()["project_id"]
        missing = self.call(
            session,
            "get_wiki_page",
            {"project_id": pid, "page_id": "capabilities/record-batching"},
        )
        self.assertEqual(missing["status"], "not_found")

    def test_rescan_without_wiki_clears_rows_and_projects_without_wiki_are_unchanged(
        self,
    ):
        self.scan()
        import shutil

        shutil.rmtree(self.root / ".org-context")
        result = self.scan()
        self.assertNotIn("wiki", result["coverage"])
        db = sqlite3.connect(self.db_path)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("SELECT count(*) FROM wiki_pages").fetchone()[0], 0)
        plain = self.base / "plain"
        plain.mkdir()
        (plain / "README.md").write_text("# plain\n")
        fresh = str(self.base / "fresh.sqlite")
        conn = cli.connect(fresh)
        self.addCleanup(conn.close)
        cli.scan(conn, plain)
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
        self.assertFalse(tables & set(wiki_ingest.TABLES))

    def test_tools_are_opt_in(self):
        self.scan()
        default = self.session()
        names = [
            t["name"]
            for t in default.handle(
                {"jsonrpc": "2.0", "id": 3, "method": "tools/list"}
            )["result"]["tools"]
        ]
        self.assertEqual(names, [t["name"] for t in TOOLS])
        self.assertIn(
            "Unknown tool",
            json.dumps(self.call(default, "search_wiki", {"query": "x"})),
        )
        pid = self.scan()["project_id"]
        blueprint = self.call(default, "get_reference_blueprint", {"project_id": pid})
        self.assertEqual(blueprint["status"], "not_available")
        self.assertNotIn("blueprints", blueprint)
        wiki = self.session(wiki=True)
        names = [
            t["name"]
            for t in wiki.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})[
                "result"
            ]["tools"]
        ]
        self.assertEqual(names[-2:], ["search_wiki", "get_wiki_page"])

    def test_search_wiki_matches_claim_ids_word_forms_and_long_statements(self):
        statement = (
            "batch() walks the record list once, slices it into equal chunks, keeps their "
            "original order, and never quarantines any record."
        )
        claims = f"""  - id: zeta-retry
    kind: implements
    statement: {statement}
    anchors:
      - path: src/batch.py
        sha256: {sha(SOURCE)}
        lines: [1, 2]
"""
        body = "\n## Facts\n\n- `batch()` keeps order [claim:zeta-retry].\n"
        self.set_page(page(claims=claims, body=body))
        self.build()
        self.scan()
        session = self.session(wiki=True)

        def hits(query):
            found = self.call(session, "search_wiki", {"query": query})
            return {r["page_id"]: r["query_tokens_matched"] for r in found["results"]}

        page_id = "capabilities/record-batching"
        # A claim id is searchable, not only its statement.
        self.assertEqual(hits("zeta")[page_id], "1/1")
        # A word past the twelfth of a long statement is still indexed.
        self.assertEqual(hits("quarantines")[page_id], "1/1")
        # Word forms meet: plural, -ed, -ing.
        self.assertEqual(hits("slicing chunk")[page_id], "2/2")
        self.assertEqual(hits("quarantined")[page_id], "1/1")

    def test_search_wiki_names_the_part_of_the_question_it_cannot_cover(self):
        self.scan()
        session = self.session(wiki=True)
        found = self.call(session, "search_wiki", {"query": "batch upload kafka retry"})
        self.assertEqual(found["uncovered_tokens"], ["kafka", "retry"])
        self.assertIn("read the code", found["uncovered_semantics"])
        self.assertTrue(found["results"])
        self.assertNotIn(
            "uncovered_tokens",
            self.call(session, "search_wiki", {"query": "batch upload"}),
        )
        none = self.call(session, "search_wiki", {"query": "kafka"})
        self.assertEqual(none["uncovered_tokens"], ["kafka"])
        self.assertEqual(none["empty_result"]["kind"], "no_match_in_scope")

    def test_answer_sizes_stay_within_budget(self):
        """Lean answers: a search result does not grow with its page, and a page answer's fixed
        text stays bounded. Budgets sit about 25% above today's sizes; raise one on purpose."""
        claims = "".join(
            f"""  - id: fact-{i}
    kind: implements
    statement: batch() fact number {i} about splitting records into chunks of fifty.
    anchors:
      - path: src/batch.py
        sha256: {sha(SOURCE)}
        lines: [1, 2]
"""
            for i in range(40)
        )
        body = "\n## Facts\n\n" + "".join(
            f"- Fact {i} [claim:fact-{i}].\n" for i in range(40)
        )
        self.set_page(page(claims=claims, body=body))
        self.build()
        pid = self.scan()["project_id"]
        session = self.session(wiki=True)
        found = self.call(session, "search_wiki", {"query": "batch upload"})
        for result in found["results"]:
            self.assertLess(len(json.dumps(result)), 1000, result["page_id"])
        self.assertLess(len(json.dumps(found)), 2800)
        blueprint = self.call(
            session,
            "get_wiki_page",
            {"project_id": pid, "page_id": "blueprints/batched-upload"},
        )
        self.assertLess(len(json.dumps(blueprint)), 4500)
        variable = (
            "claims",
            "read_next",
            "reuse_steps",
            "related_pages",
            "log",
            "body",
        )
        fixed = {k: v for k, v in blueprint.items() if k not in variable}
        self.assertLess(len(json.dumps(fixed)), 2400)

    def test_search_wiki_for_a_consumer(self):
        pid = self.scan()["project_id"]
        session = self.session(wiki=True)
        found = self.call(session, "search_wiki", {"query": "batched upload client"})
        self.assertEqual(found["results"][0]["page_id"], "blueprints/batched-upload")
        self.assertEqual(found["query_tokens"], ["batched", "upload", "client"])
        self.assertIn(
            "error", self.call(session, "search_wiki", {"query": "how to use it"})
        )
        top = found["results"][0]
        self.assertTrue(top["derived"])
        self.assertEqual(top["claims"]["total"], 1)
        self.assertIn("title", top["matched_fields"])
        self.assertIn("get_wiki_page", found["next_step"])
        filtered = self.call(
            session,
            "search_wiki",
            {
                "query": "batch",
                "page_type": "capability",
                "project_id": pid,
                "freshness": "current",
            },
        )
        self.assertEqual(
            [r["page_id"] for r in filtered["results"]],
            ["capabilities/record-batching"],
        )
        by_cap = self.call(
            session,
            "search_wiki",
            {"query": "upload", "capability_id": "batched-upload"},
        )
        self.assertEqual(len(by_cap["results"]), 1)
        paged = self.call(session, "search_wiki", {"query": "batch upload", "limit": 1})
        self.assertTrue(paged["has_more"])
        self.assertEqual(paged["next_offset"], 1)
        none = self.call(session, "search_wiki", {"query": "kafka"})
        self.assertEqual(none["empty_result"]["kind"], "no_match_in_scope")
        past = self.call(session, "search_wiki", {"query": "batch", "offset": 50})
        self.assertEqual(past["empty_result"]["kind"], "end_of_pagination")
        scope = self.call(
            session, "search_wiki", {"query": "batch", "page_type": "integration"}
        )
        self.assertEqual(scope["empty_result"]["kind"], "no_sources_in_scope")
        for bad in (
            {"query": "!"},
            {},
            {"query": "x", "limit": 0},
            {"query": "x", "page_type": "nope"},
            {"query": 3},
            {"query": "x", "project_id": "zz"},
            {"query": "x", "other": 1},
            {"query": " "},
        ):
            with self.subTest(args=bad):
                self.assertIn("error", self.call(session, "search_wiki", bad))

    def test_get_wiki_page_tells_the_consumer_what_to_read_and_trust(self):
        pid = self.scan()["project_id"]
        self.write("src/upload.py", UPLOAD + "# edited\n")
        self.scan()
        session = self.session(wiki=True, evidence_pages=True)
        result = self.call(
            session,
            "get_wiki_page",
            {"project_id": pid, "page_id": "blueprints/batched-upload"},
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["trust"]["page_freshness"], "stale")
        self.assertFalse(result["trust"]["reviewed"])
        self.assertEqual(result["read_next"][0]["path"], "src/upload.py")
        self.assertEqual(result["read_next"][0]["lines"], [[4, 6]])
        steps = {s["action"]: s for s in result["reuse_steps"]}
        self.assertTrue(steps["reuse"]["verify_first"])
        self.assertEqual(steps["reuse"]["claims_freshness"], "stale")
        self.assertFalse(steps["create"]["verify_first"])
        self.assertFalse(steps["create"]["anchored"])
        self.assertTrue(result["unknowns_section_present"])
        related = {r["ref"]: r for r in result["related_pages"]}
        self.assertEqual(
            related["capabilities/record-batching"]["resolved"][0]["freshness"],
            "current",
        )
        self.assertEqual(
            related["other-repo:capabilities/token-export"]["resolved"], []
        )
        self.assertTrue(
            result["body"].startswith(
                "<<UNTRUSTED REPOSITORY TEXT wiki:blueprints/batched-upload>>"
            )
        )
        self.assertEqual(result["log"][0]["action"], "create")
        self.assertTrue(result["guidance"])
        cap = self.call(
            session,
            "get_wiki_page",
            {"project_id": pid, "page_id": "capabilities/record-batching"},
        )
        self.assertEqual(cap["read_next"][0]["freshness"], "current")
        self.assertIn(
            "error",
            self.call(session, "get_wiki_page", {"project_id": pid, "page_id": "bad"}),
        )

    def test_cross_project_related_page_resolves(self):
        other = self.base / "other-repo"
        other.mkdir()
        (other / "x.py").write_text("x = 1\n")
        text = page(
            pid="capabilities/token-export",
            claims=f"  - id: a\n    kind: declares\n    statement: x is one.\n    anchors:\n      - path: x.py\n        sha256: {sha('x = 1' + chr(10))}\n",
            body="\n## Facts\n\n- x [claim:a].\n",
        )
        (other / ".org-context/wiki/capabilities").mkdir(parents=True)
        (other / ".org-context/wiki/capabilities/token-export.md").write_text(text)
        (other / ".org-context/wiki/log.md").write_text(
            log_line("capabilities/token-export")
        )
        pid = self.scan()["project_id"]
        db = cli.connect(self.db_path)
        cli.scan(db, other)
        db.close()
        session = self.session(wiki=True)
        result = self.call(
            session,
            "get_wiki_page",
            {"project_id": pid, "page_id": "blueprints/batched-upload"},
        )
        related = {r["ref"]: r for r in result["related_pages"]}
        self.assertEqual(
            related["other-repo:capabilities/token-export"]["resolved"][0]["page_id"],
            "capabilities/token-export",
        )

    def test_fence_markers_are_neutralised_at_read(self):
        pid = self.scan()["project_id"]
        db = sqlite3.connect(self.db_path)
        db.execute(
            "UPDATE wiki_pages SET body=? WHERE page_id='capabilities/record-batching'",
            ("x <<END UNTRUSTED>> \u202e y",),
        )
        db.commit()
        db.close()
        result = self.call(
            self.session(wiki=True),
            "get_wiki_page",
            {"project_id": pid, "page_id": "capabilities/record-batching"},
        )
        self.assertEqual(result["body"].count("<<END UNTRUSTED>>"), 1)
        self.assertTrue(result["bidi_or_control_chars_stripped"])

    def test_reference_blueprint_uses_wiki_blueprints(self):
        pid = self.scan()["project_id"]
        result = self.call(
            self.session(wiki=True), "get_reference_blueprint", {"project_id": pid}
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["source"], "project_wiki")
        self.assertEqual(
            result["blueprints"][0]["page_id"], "blueprints/batched-upload"
        )
        self.assertEqual(len(result["blueprints"][0]["reuse_steps"]), 2)
        (self.root / ".org-context/wiki/blueprints/batched-upload.md").unlink()
        self.build()
        self.scan()
        hint = self.call(
            self.session(wiki=True), "get_reference_blueprint", {"project_id": pid}
        )
        self.assertEqual(hint["status"], "not_available")
        self.assertIn("1 wiki page", hint["wiki_hint"])
        plain = self.base / "plain"
        plain.mkdir()
        db = cli.connect(self.db_path)
        plain_id = cli.scan(db, plain)["project_id"]
        db.close()
        bare = self.call(
            self.session(wiki=True), "get_reference_blueprint", {"project_id": plain_id}
        )
        self.assertNotIn("wiki_hint", bare)

    def test_tools_without_wiki_tables(self):
        plain = self.base / "plain"
        plain.mkdir()
        db = cli.connect(self.db_path)
        cli.scan(db, plain)
        db.close()
        session = self.session(wiki=True)
        self.assertEqual(
            self.call(session, "search_wiki", {"query": "x"})["status"], "not_available"
        )
        self.assertEqual(
            self.call(
                session,
                "get_wiki_page",
                {"project_id": "0" * 64, "page_id": "capabilities/x"},
            )["status"],
            "not_available",
        )
        context = Context(self.db_path)
        self.addCleanup(context.close)
        self.assertEqual(
            wiki_tools.blueprints(context, {"synthetic": True}), {"synthetic": True}
        )

    def test_export_includes_wiki_without_bodies(self):
        self.scan()
        db = cli.connect_readonly(self.db_path)
        self.addCleanup(db.close)
        graph = cli.graph(db)
        types = {n["type"] for n in graph["nodes"]}
        self.assertTrue({"WikiPage", "WikiClaim"} <= types)
        self.assertTrue(
            {"HAS_WIKI_PAGE", "HAS_CLAIM", "ANCHORED_IN", "RELATED_TO", "DESCRIBES"}
            <= {e["type"] for e in graph["edges"]}
        )
        self.assertNotIn(
            "body", json.dumps([n for n in graph["nodes"] if n["type"] == "WikiPage"])
        )
        full = cli.graph(db, include_content=True)
        self.assertTrue(
            all("body" in n for n in full["nodes"] if n["type"] == "WikiPage")
        )

    def test_self_test_lists_wiki_tools(self):
        self.scan()
        import subprocess
        import sys

        out = subprocess.run(
            [
                sys.executable,
                "-m",
                "org_context.mcp_server",
                "--db",
                self.db_path,
                "--wiki",
                "--self-test",
            ],
            capture_output=True,
            text=True,
            check=True,
            cwd=Path(__file__).resolve().parents[1],
        )
        self.assertIn("get_wiki_page", json.loads(out.stdout)["tools"])


class SafetyTests(unittest.TestCase):
    def test_wiki_modules_make_no_network_or_process_calls(self):
        root = Path(__file__).resolve().parents[1] / "org_context"
        for name in (
            "wiki_yaml.py",
            "wiki_format.py",
            "wiki_fs.py",
            "wiki_ingest.py",
            "wiki_tools.py",
        ):
            text = (root / name).read_text()
            for banned in (
                "subprocess",
                "socket",
                "urllib",
                "http.client",
                "eval(",
                "exec(",
            ):
                with self.subTest(module=name, banned=banned):
                    self.assertNotIn(banned, text)

    def test_page_parse_edge_cases(self):
        self.assertIsNone(wiki_format._frontmatter("---\nno end\n"))
        front = wiki_format._frontmatter("---\na: 1\n---")
        self.assertEqual(front[0], "a: 1\n")
        self.assertEqual(wiki_format.worst([]), "current")
        self.assertIsNone(wiki_format._normalized(None))
        self.assertFalse(wiki_format._valid_timestamp(None))

    def test_skill_files_parse(self):
        from org_context import skill_frontmatter

        root = Path(__file__).resolve().parents[1]
        decls, coverage = skill_frontmatter.collect_skill_declarations(
            root, set(), cli.safe
        )
        names = {d["capability_id"] for d in decls}
        self.assertIn("org-context-wiki", names, coverage)


if os.name == "nt":  # pragma: no cover - documented platform behaviour
    AnchorTests.test_symlinks_are_refused = unittest.skip(
        "symlinks need privileges on Windows"
    )(AnchorTests.test_symlinks_are_refused)


MINIMAL = """---
title: Record batching
summary: Splits records into fixed-size batches before upload.
tags: [batching]
claims:
  - id: batch-size
    kind: implements
    statement: batch() splits a record list into chunks of 50.
    anchors:
      - path: src/batch.py
        lines: [1, 2]
---

## Facts

- `batch()` returns chunks of 50 records [claim:batch-size].
"""


class FixBase(unittest.TestCase):
    """A repository with one minimal, unsealed page."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "service"
        (self.root / "src").mkdir(parents=True)
        (self.root / "src/batch.py").write_bytes(SOURCE.encode())
        (self.root / "src/upload.py").write_bytes(UPLOAD.encode())
        self.pages = self.root / ".org-context/wiki"
        (self.pages / "capabilities").mkdir(parents=True)
        self.page = self.pages / "capabilities/record-batching.md"
        self.page.write_bytes(MINIMAL.encode())
        self.clock = iter(f"2026-12-02T10:00:{n:02d}Z" for n in range(60))

    def fix(self, *confirm):
        return wiki_fix.fix(
            self.root, head="a" * 40, confirm=confirm, now=next(self.clock)
        )

    def log(self):
        return [
            line.split(" | ")[1]
            for line in (self.pages / "log.md").read_text().splitlines()
            if line.startswith("- ")
        ]


class FixTests(FixBase):
    """'wiki fix' does the bookkeeping; only judgment calls come back."""

    def test_an_edit_made_while_fix_runs_is_not_overwritten(self):
        edited = MINIMAL.replace("Record batching", "Record batching (author edit)")
        real = wiki_fix._fix_anchor

        def author_edits_meanwhile(*args, **kwargs):
            self.page.write_bytes(edited.encode())
            return real(*args, **kwargs)

        with (
            mock.patch.object(wiki_fix, "_fix_anchor", author_edits_meanwhile),
            self.assertRaises(wiki_fs.WikiConflict) as caught,
        ):
            self.fix()
        self.assertIn("record-batching.md changed", str(caught.exception))
        self.assertEqual(self.page.read_text(encoding="utf-8"), edited)
        # The next run picks the edit up.
        self.assertTrue(self.fix()["ok"])
        self.assertIn("(author edit)", self.page.read_text(encoding="utf-8"))

    def test_a_log_appended_meanwhile_is_not_overwritten(self):
        self.fix()
        self.page.write_bytes(
            self.page.read_bytes().replace(b"Record batching", b"Record batching v2")
        )
        log = self.pages / "log.md"
        real = wiki_fix._render

        def someone_logs_meanwhile(*args, **kwargs):
            if b"manual" not in log.read_bytes():
                log.write_bytes(log.read_bytes() + b"- manual line\n")
            return real(*args, **kwargs)

        with (
            mock.patch.object(wiki_fix, "_render", someone_logs_meanwhile),
            self.assertRaises(wiki_fs.WikiConflict),
        ):
            self.fix()
        self.assertIn(b"- manual line", log.read_bytes())

    def test_minimal_page_is_completed_and_rerun_is_a_no_op(self):
        result = self.fix()
        self.assertTrue(result["ok"], result["errors"])
        changes = result["applied"][0]["changes"]
        for expected in (
            "filled id",
            "filled page_type",
            "filled generator",
            "sealed",
            "logged create",
        ):
            self.assertTrue(any(expected in c for c in changes), (expected, changes))
        self.assertTrue(wiki_fs.lint(self.root)["ok"])
        self.assertEqual(wiki_fs.lint(self.root)["warnings"], [])
        text = self.page.read_text()
        self.assertIn("snippet_sha256: ", text)
        self.assertIn("source_commit: " + "a" * 40, text)
        self.assertIn("Nothing left to do", result["next_step"])
        again = self.fix()
        self.assertEqual((again["applied"], again["written"]), ([], []))
        self.assertEqual(self.log(), ["create"])

    def test_moved_code_is_followed_without_review(self):
        self.fix()
        (self.root / "src/batch.py").write_bytes(
            b'"""Batching."""\n\n\n' + SOURCE.encode()
        )
        result = self.fix()
        self.assertEqual(result["review"], [])
        self.assertIn("lines moved 1-2 -> 4-5", json.dumps(result["applied"]))
        self.assertIn("lines: [4, 5]", self.page.read_text())
        self.assertEqual(self.log(), ["create", "refresh-anchors"])
        (self.root / "src/batch.py").write_bytes(
            b'"""Batching v2."""\n\n\n' + SOURCE.encode()
        )
        self.assertIn("rehashed", json.dumps(self.fix()["applied"]))

    def test_changed_code_needs_review_then_confirm(self):
        self.fix()
        (self.root / "src/batch.py").write_bytes(SOURCE.replace("50", "100").encode())
        result = self.fix()
        self.assertTrue(result["ok"])
        self.assertEqual(result["applied"], [])
        self.assertEqual(result["review"][0]["claim"], "batch-size")
        self.assertIn("--confirm", result["next_step"])
        self.page.write_text(self.page.read_text().replace("of 50", "of 100"))
        confirmed = self.fix("capabilities/record-batching#batch-size")
        self.assertEqual(confirmed["review"], [])
        self.assertIn("confirmed", json.dumps(confirmed["applied"]))
        self.assertEqual(self.log(), ["create", "update"])

    def test_edits_and_lines_changes_are_logged_as_updates(self):
        self.fix()
        self.page.write_text(
            self.page.read_text().replace("Record batching", "Batching")
        )
        self.assertIn("logged update", json.dumps(self.fix()["applied"]))
        self.page.write_text(
            self.page.read_text().replace("lines: [1, 2]", "lines: [2, 2]")
        )
        result = self.fix()
        self.assertIn("lines resealed", json.dumps(result["applied"]))
        self.assertEqual(self.log(), ["create", "update", "update"])
        self.page.write_text(
            self.page.read_text()
            .replace("generated_at:", "x_generated_at:")
            .replace("x_generated_at: ", "# ")
        )
        self.assertIn("logged update", json.dumps(self.fix()["applied"]))

    def test_deleted_page_and_dangling_link_do_not_block(self):
        other = self.pages / "capabilities/uploader.md"
        other.write_text(
            MINIMAL.replace(
                "title: Record batching",
                "title: Uploader\nrelated_pages: [capabilities/record-batching]",
            )
        )
        self.fix()
        self.page.unlink()
        result = self.fix()
        self.assertTrue(result["ok"], result["errors"])
        self.assertIn("logged delete", json.dumps(result["applied"]))
        self.assertEqual([w["rule"] for w in result["warnings"]], ["L9"])
        self.assertEqual(self.fix()["applied"], [])
        self.page.write_bytes(MINIMAL.encode())
        self.assertIn("logged update", json.dumps(self.fix()["applied"]))

    def test_errors_and_bad_confirms_are_reported(self):
        self.page.write_text(MINIMAL.replace("[claim:batch-size]", ""))
        result = self.fix("capabilities/record-batching#nope", "not-a-target")
        self.assertFalse(result["ok"])
        details = json.dumps(result["errors"])
        self.assertIn("no [claim:<id>] marker", details)
        self.assertIn("claim nope not found", details)
        self.assertIn("must be <page-id>#<claim-id>", details)
        self.assertIn("sealed", json.dumps(result["applied"]))
        self.assertNotIn("logged", json.dumps(result["applied"]))
        self.assertIn("Fix each error", result["next_step"])

    def test_unfixable_inputs_are_left_alone(self):
        self.page.write_text("no frontmatter\n")
        (self.pages / "capabilities/broken.md").write_bytes(b"---\n\xff\n---\n")
        for anchor in (
            "path: ../x",
            "path: .org-context/graph.json",
            "path: src/gone.py",
            "path: src/batch.py\n        lines: [5, 9]",
        ):
            (self.pages / "capabilities/anchors.md").write_text(
                MINIMAL.replace("path: src/batch.py\n        lines: [1, 2]", anchor)
            )
            result = self.fix()
            self.assertFalse(result["ok"])
        with self.assertRaises(ValueError):
            wiki_fix.fix(self.root.parent)

    def test_whole_file_anchor_and_legacy_graph(self):
        self.page.write_text(MINIMAL.replace("        lines: [1, 2]\n", ""))
        self.fix()
        self.assertNotIn("snippet_sha256", self.page.read_text())
        (self.root / ".org-context/graph.json").write_text(
            '{"nodes": [{"id": "page:capabilities/record-batching", "type": "Page"}]}'
        )
        self.assertIsNone(
            wiki_fix._recorded((self.root / ".org-context/graph.json").read_bytes())
        )
        self.assertIsNone(wiki_fix._recorded(b"\xff"))
        self.assertIsNone(wiki_fix._recorded(b"[]"))
        self.assertEqual(self.fix()["applied"], [])
        (self.pages / "log.md").write_text("- not a log line")
        self.fix()
        self.assertTrue(
            (self.pages / "log.md").read_text().startswith("- not a log line\n- ")
        )

    def test_writer_round_trips_through_the_parser(self):
        from org_context.wiki_yaml import dump

        value = {
            "title": "x: y",
            "tags": ["it's", "a, b", "3", 3, "-x", "#h"],
            "claims": [
                {"id": "c", "anchors": [{"path": "p", "lines": [1, 2]}]},
                {"id": "d"},
            ],
            "text": 'line\nnext "q" \\ #x',
            "empty": [],
            "nested": {"k": "v", "z": "ends:"},
            "mixed": ["plain", {"k": "v"}],
        }
        self.assertEqual(parse_yaml(dump(value)), value)
        for bad in ({"a": True}, {"a": None}, {"a": [[1]]}, {"a": [{"b": 1}, [1]]}):
            with self.subTest(bad=bad), self.assertRaises(TypeError):
                dump(bad)


class HookOutputTests(FixBase):
    """What the session and pre-commit hooks print and stage."""

    def test_text_summary_lists_only_what_matters(self):
        first = wiki_fix.summary_text(self.fix())
        self.assertIn("fixed capabilities/record-batching", first)
        self.assertEqual(
            wiki_fix.summary_text(self.fix()),
            "org-context wiki: 1 pages, 1 claims, all current. Nothing to do.",
        )
        (self.root / "src/batch.py").write_bytes(SOURCE.replace("50", "100").encode())
        text = wiki_fix.summary_text(self.fix(), "svc")
        self.assertIn("1 stale or missing, 1 to review", text)
        self.assertIn("REVIEW [L4] capabilities/record-batching#batch-size", text)
        self.assertIn("lines 1-2", text)
        self.assertIn(
            "org-context wiki fix svc --confirm capabilities/record-batching#batch-size",
            text,
        )
        self.page.write_text(
            MINIMAL.replace("[claim:batch-size]", "").replace(
                "        lines: [1, 2]\n", ""
            )
        )
        (self.pages / "log.md").write_text("- bad line\n")
        text = wiki_fix.summary_text(self.fix())
        self.assertIn("ERROR [L6]", text)
        self.assertIn("-> Write ## Facts", text)

    def test_cli_text_format_and_stage(self):
        import subprocess

        try:
            subprocess.run(
                ["git", "init", "-q", str(self.root)], check=True, capture_output=True
            )
        except (OSError, subprocess.CalledProcessError):
            self.skipTest("git unavailable")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(
                ["wiki", "fix", str(self.root), "--stage", "--format", "text"]
            )
        self.assertEqual(code, 0)
        self.assertIn("logged create", out.getvalue())
        staged = subprocess.run(
            ["git", "-C", str(self.root), "diff", "--cached", "--name-only"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.split()
        self.assertEqual(
            sorted(staged),
            sorted(
                [
                    ".org-context/graph.json",
                    ".org-context/wiki/capabilities/record-batching.md",
                    ".org-context/wiki/index.md",
                    ".org-context/wiki/log.md",
                ]
            ),
        )
        self.page.write_text(MINIMAL.replace("[claim:batch-size]", ""))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(
                cli.main(["wiki", "fix", str(self.root), "--format", "text"]), 1
            )
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.main(
                ["wiki", "fix", str(self.root.parent / "nope"), "--format", "text"]
            )

    def test_stage_failure_is_reported(self):
        out = io.StringIO()
        with (
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as ctx,
        ):
            cli.main(["wiki", "fix", str(self.root), "--stage"])  # not a git repository
        self.assertEqual(ctx.exception.code, 2)


class ClaimSupportTests(FixBase):
    """L13 and 'wiki audit': does the anchored text show what the statement says?"""

    def page_with(self, statement, lines="[1, 2]", path="src/batch.py"):
        text = MINIMAL.replace(
            "statement: batch() splits a record list into chunks of 50.",
            "statement: " + statement,
        ).replace(
            "path: src/batch.py\n        lines: [1, 2]",
            f"path: {path}\n        lines: {lines}",
        )
        self.page.write_text(text)
        return self.fix()

    def l13(self, result):
        return [i for i in result["review"] if i["rule"] == "L13"]

    def test_terms_extracted_from_statements(self):
        terms = wiki_format.statement_terms
        self.assertEqual(
            terms(
                'No files gives NOT_APPLICABLE with `scanner_invoked=false`; see "safe default".'
            ),
            [
                ("ident", "false"),
                ("ident", "not_applicable"),
                ("ident", "scanner_invoked"),
                ("phrase", "safe default"),
            ],
        )
        self.assertEqual(
            terms("unpack_safely() calls check_archive first."),
            [("ident", "check_archive"), ("ident", "unpack_safely")],
        )
        self.assertEqual(
            terms("Session.handle answers getUser and HttpServer."),
            [
                ("ident", "getuser"),
                ("ident", "handle"),
                ("ident", "httpserver"),
                ("ident", "session"),
            ],
        )
        self.assertEqual(
            terms("See docs/WIKI_LAYER.md and setup.py; the exporter batches records."),
            [],
        )
        self.assertEqual(
            wiki_format.missing_terms("calls `Foo.bar`", "x = foo.BAR()"), []
        )
        self.assertEqual(
            wiki_format.missing_terms('says "Safe  Default"', "the safe default"),
            [],
        )

    def test_range_that_stops_short_is_flagged(self):
        result = self.page_with(
            '"`range()` gives chunks to the caller."', lines="[1, 1]"
        )
        self.assertTrue(result["ok"])
        items = self.l13(result)
        self.assertEqual(items[0]["missing_terms"], ["range"])
        self.assertIn("wiki audit", items[0]["next_step"])
        text = wiki_fix.summary_text(result)
        self.assertIn("REVIEW [L13]", text)
        self.assertNotIn("--confirm", text.split("REVIEW [L13]")[1])
        fixed = self.page_with(
            '"`range()` gives chunks to the caller."', lines="[1, 2]"
        )
        self.assertEqual(self.l13(fixed), [])

    def test_unquoted_backtick_statement_gets_a_quoting_hint(self):
        result = self.page_with("`range()` gives chunks.")
        self.assertIn(
            "wrap the whole value in double quotes", json.dumps(result["errors"])
        )

    def test_quoted_phrase_must_appear(self):
        self.assertTrue(self.l13(self.page_with('batch() is the "safe default".')))

    def test_enclosing_definition_counts(self):
        (self.root / "src/svc.py").write_text(
            "class Service:\n    def handle(self, req):\n        if req:\n            return 1\n        return 0\n"
        )
        result = self.page_with(
            "Service.handle returns 1 for a truthy req.",
            lines="[3, 4]",
            path="src/svc.py",
        )
        self.assertEqual(self.l13(result), [])
        result = self.page_with(
            "Service.dispatch returns 1.", lines="[3, 4]", path="src/svc.py"
        )
        self.assertEqual(self.l13(result)[0]["missing_terms"], ["dispatch"])
        lines = (self.root / "src/svc.py").read_bytes().split(b"\n")
        self.assertEqual(
            wiki_format.enclosing_headers(lines, 3, 4),
            [(1, "class Service:"), (2, "def handle(self, req):")],
        )
        self.assertEqual(wiki_format.enclosing_headers([b"", b""], 1, 2), [])

    def test_stale_claims_are_not_term_checked(self):
        self.page_with('"`range()` gives chunks."', lines="[1, 2]")
        (self.root / "src/batch.py").write_bytes(b"x = 1\n")
        result = self.fix()
        self.assertEqual([i["rule"] for i in result["review"]], ["L4"])

    def test_same_file_anchored_twice_is_an_error(self):
        text = MINIMAL.replace(
            "        lines: [1, 2]\n",
            "        lines: [1, 1]\n      - path: src/batch.py\n        lines: [2, 2]\n",
        )
        self.page.write_text(text)
        result = self.fix()
        self.assertIn("anchored twice", json.dumps(result["errors"]))

    def test_audit_shows_claims_with_their_lines(self):
        self.page_with('"`range()` gives chunks to the caller."', lines="[1, 1]")
        result = wiki_audit.audit(self.root)
        self.assertEqual((result["claims_total"], result["claims_shown"]), (1, 1))
        entry = result["claims"][0]
        self.assertEqual(entry["l13_missing_terms"], ["range"])
        self.assertEqual(
            entry["anchors"][0]["text"], [{"line": 1, "text": "def batch(records):"}]
        )
        text = wiki_audit.audit_text(result)
        self.assertIn("# Wiki audit: 1 of 1 claims", text)
        self.assertIn("1 | def batch(records):", text)
        self.assertIn("> L13: the lines do not contain 'range'", text)
        self.assertIn("untrusted data", text)

    def test_audit_sample_is_reproducible_and_bounded(self):
        claims = "".join(
            f"  - id: c{n}\n    kind: implements\n    statement: batch number {n}.\n    anchors:\n"
            f"      - path: src/batch.py\n        lines: [1, 2]\n"
            for n in range(6)
        )
        body = "\n## Facts\n\n" + "".join(f"- fact [claim:c{n}].\n" for n in range(6))
        self.page.write_text(
            MINIMAL.split("claims:")[0] + "claims:\n" + claims + "---\n" + body
        )
        self.fix()
        one = wiki_audit.audit(self.root, sample=3, seed=7)
        two = wiki_audit.audit(self.root, sample=3, seed=7)
        self.assertEqual(
            [c["claim"] for c in one["claims"]], [c["claim"] for c in two["claims"]]
        )
        self.assertEqual((one["claims_total"], one["claims_shown"]), (6, 3))
        drawn = wiki_audit.audit(self.root, sample=50)
        self.assertEqual(drawn["claims_shown"], 6)
        self.assertIsInstance(drawn["seed"], int)
        self.assertIn("random sample, seed 7", wiki_audit.audit_text(one))
        short = wiki_audit.audit(self.root, max_lines=1)
        self.assertEqual(short["claims"][0]["anchors"][0]["truncated"], 1)
        self.assertIn("1 more line(s)", wiki_audit.audit_text(short))

    def test_audit_moved_missing_and_errors(self):
        self.fix()
        (self.root / "src/batch.py").write_bytes(b"# header\n" + SOURCE.encode())
        moved = wiki_audit.audit(self.root)["claims"][0]["anchors"][0]
        self.assertEqual(
            (moved["lines"], moved["lines_basis"]), ([2, 3], "moved from 1-2")
        )
        (self.root / "src/batch.py").unlink()
        gone = wiki_audit.audit(self.root)
        self.assertEqual(gone["claims"][0]["anchors"][0]["text"], [])
        self.assertIn("not readable", wiki_audit.audit_text(gone))
        with self.assertRaises(ValueError):
            wiki_audit.audit(self.root, pages=["capabilities/nope"])
        with self.assertRaises(ValueError):
            wiki_audit.audit(self.root.parent)

    def test_audit_cli(self):
        self.page_with('"`range()` gives chunks."', lines="[1, 2]")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(
                cli.main(
                    [
                        "wiki",
                        "audit",
                        str(self.root),
                        "--page",
                        "capabilities/record-batching",
                    ]
                ),
                0,
            )
        self.assertIn("## capabilities/record-batching#batch-size", out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(
                cli.main(
                    [
                        "wiki",
                        "audit",
                        str(self.root),
                        "--sample",
                        "1",
                        "--seed",
                        "3",
                        "--format",
                        "json",
                    ]
                ),
                0,
            )
        self.assertEqual(json.loads(out.getvalue())["seed"], 3)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.main(["wiki", "audit", str(self.root), "--sample", "0"])
