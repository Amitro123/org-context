"""Tests for indexing Claude Code skill/agent frontmatter as declared capabilities."""

import hashlib
import json
import os
import sqlite3
import tempfile
from pathlib import Path
from unittest import TestCase, mock

from org_context import cli
from org_context import skill_frontmatter as sf
from org_context.capabilities import find_capabilities
from org_context.inventory_context import Context
from org_context.mcp_server import Session
from org_context.skill_frontmatter import FrontmatterError, parse_frontmatter


def _init_session(ctx):
    session = Session(ctx)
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


def _call_tool(session, name, arguments, rid=2):
    return session.handle(
        {
            "jsonrpc": "2.0",
            "id": rid,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
    )["result"]


def _sample_manifest(cap_id="ground-truth-validation"):
    return {
        "schema_version": 1,
        "component": "example-eval",
        "role": "evaluation",
        "capabilities": [
            {
                "id": cap_id,
                "summary": "Locate the implementation that checks evaluation ground truth",
                "responsibility": "Validate ground-truth inputs used by evaluation",
                "entrypoints": [
                    {
                        "path": "src/example/ground_truth.py",
                        "symbol": "validate_ground_truth",
                    }
                ],
            }
        ],
    }


def _skill(name, description, when_to_use=None, body="Body text.\n"):
    lines = ["---", f"name: {name}", f"description: {description}"]
    if when_to_use is not None:
        lines.append(f"when_to_use: {when_to_use}")
    lines.append("---")
    return "\n".join(lines) + "\n" + body


class ParseFrontmatterTests(TestCase):
    def parse(self, text):
        data = text.encode("utf-8") if isinstance(text, str) else text
        return parse_frontmatter(data)

    def reason(self, text):
        with self.assertRaises(FrontmatterError) as cm:
            self.parse(text)
        return cm.exception.reason

    def test_plain_scalar_and_comment(self):
        out = self.parse(
            "---\nname: alpha # comment\ndescription: Does a: thing\n---\nbody"
        )
        self.assertEqual(out["name"], "alpha")
        self.assertEqual(out["description"], "Does a: thing")
        self.assertEqual(out["when_to_use"], "")

    def test_multiline_plain(self):
        out = self.parse(
            "---\nname: a\ndescription: first line\n  second   line\n   third\n---\n"
        )
        self.assertEqual(out["description"], "first line second line third")

    def test_double_quoted(self):
        out = self.parse(
            '---\nname: a\ndescription: "Say \\"hi\\" caf\\u00e9 and é"\n---\n'
        )
        self.assertEqual(out["description"], 'Say "hi" café and é')

    def test_double_quoted_multiline(self):
        out = self.parse('---\nname: a\ndescription: "one\n  two"\n---\n')
        self.assertEqual(out["description"], "one two")

    def test_single_quoted(self):
        out = self.parse("---\nname: a\ndescription: 'it''s fine'\n---\n")
        self.assertEqual(out["description"], "it's fine")

    def test_block_scalars(self):
        out = self.parse(
            "---\nname: a\ndescription: >-\n  folded\n  text\nwhen_to_use: |\n  line one\n  line two\n---\n"
        )
        self.assertEqual(out["description"], "folded text")
        self.assertEqual(out["when_to_use"], "line one line two")
        out = self.parse("---\nname: a\ndescription: |-\n  kept\n\n  more\n---\n")
        self.assertEqual(out["description"], "kept more")

    def test_crlf_and_bom(self):
        out = self.parse(
            b"\xef\xbb\xbf---\r\nname: a\r\ndescription: crlf text\r\n---\r\nbody"
        )
        self.assertEqual(out["description"], "crlf text")
        self.assertEqual(
            out["frontmatter_sha256"],
            hashlib.sha256(
                b"\xef\xbb\xbf---\r\nname: a\r\ndescription: crlf text\r\n---\r\n"
            ).hexdigest(),
        )

    def test_ignored_nested_metadata_and_other_keys(self):
        out = self.parse(
            "---\nname: a\nmetadata:\n  author: x\n  tags: [a, b]\n  nested: {k: v}\n"
            "allowed-tools: Read, Grep\n# comment\n\ndescription: d\n---\n"
        )
        self.assertEqual(
            out,
            {
                "name": "a",
                "description": "d",
                "when_to_use": "",
                "frontmatter_sha256": out["frontmatter_sha256"],
            },
        )

    def test_closing_dots(self):
        self.assertEqual(self.parse("---\nname: a\ndescription: d\n...\n")["name"], "a")

    def test_never_returns_body(self):
        out = self.parse("---\nname: a\ndescription: d\n---\nBODY_SECRET_SENTINEL\n")
        self.assertNotIn("BODY_SECRET_SENTINEL", json.dumps(out))

    def test_body_not_decoded(self):
        out = self.parse(b"---\nname: a\ndescription: d\n---\n\xff\xfe invalid utf8")
        self.assertEqual(out["name"], "a")

    def test_skip_reasons(self):
        cases = {
            "no frontmatter here\n": "no_frontmatter",
            "": "no_frontmatter",
            "---\nname: a\ndescription: d\n": "malformed_frontmatter",
            "---\nname: a\ndescription: {a: b}\n---\n": "malformed_frontmatter",
            "---\nname: a\ndescription: [a]\n---\n": "malformed_frontmatter",
            '---\nname: a\ndescription: "unterminated\n---\n': "malformed_frontmatter",
            '---\nname: a\ndescription: "bad \\x escape"\n---\n': "malformed_frontmatter",
            "---\nname: a\ndescription: 'open\n---\n": "malformed_frontmatter",
            "---\nname: a\ndescription: |2\n  x\n---\n": "malformed_frontmatter",
            "---\nname: a\nname: b\ndescription: d\n---\n": "malformed_frontmatter",
            "---\nname: a\n\tdescription: d\n---\n": "malformed_frontmatter",
            "---\nnot a key line\n---\n": "malformed_frontmatter",
            "---\ndescription: d\n---\n": "missing_name",
            "---\nname: Bad Name\ndescription: d\n---\n": "invalid_name",
            "---\nname: a\n---\n": "missing_description",
            "---\nname: a\ndescription:\n---\n": "missing_description",
            "---\nname: a\ndescription: " + "x" * 1025 + "\n---\n": "field_too_long",
            "---\nname: a\ndescription: d\nwhen_to_use: "
            + "x" * 1025
            + "\n---\n": "field_too_long",
            "---\nname: a\ndescription: evil \u202e text\n---\n": "invalid_field",
            '---\nname: a\ndescription: "ctl \\u0001"\n---\n': "invalid_field",
            '---\nname: a\ndescription: "a \\ud800 b"\n---\n': "malformed_frontmatter",
            '---\nname: a\ndescription: "pair \\ud83d\\ude00"\n---\n': "malformed_frontmatter",
            "---\nname: a\ndescription: safe\u200bskill\n---\n": "invalid_field",
            "---\nname: a\ndescription: hid\U000e0041den\n---\n": "invalid_field",
            "---\nname: a\ndescription: soft\u00adhyphen\n---\n": "invalid_field",
            "---\nname: a\ndescription: x\u2060y\n---\n": "invalid_field",
            "---\nname: a\ndescription: x\ufeffy\n---\n": "invalid_field",
            "---\nname: a\ndescription: line\u2028break\n---\n": "invalid_field",
            "---\nname: a\ndescription: d\nwhen_to_use: para\u2029break\n---\n": "invalid_field",
        }
        for text, expected in cases.items():
            with self.subTest(text=text[:60]):
                self.assertEqual(self.reason(text), expected)
        self.assertEqual(
            self.reason(b"---\nname: a\ndescription: \xff\n---\n"),
            "malformed_frontmatter",
        )

    def test_exactly_1024_ok(self):
        self.assertEqual(
            len(
                self.parse("---\nname: a\ndescription: " + "x" * 1024 + "\n---\n")[
                    "description"
                ]
            ),
            1024,
        )

    def test_size_and_line_limits(self):
        big = b"---\nname: a\ndescription: d\n" + (b"# " + b"p" * 1000 + b"\n") * 30
        self.assertEqual(
            self.reason(big[: sf.FRONTMATTER_MAX_BYTES + 1]), "frontmatter_too_large"
        )
        many = "---\nname: a\ndescription: d\n" + "# c\n" * 200 + "---\n"
        self.assertEqual(self.reason(many), "frontmatter_too_large")
        ok = "---\nname: a\ndescription: d\n" + "# c\n" * 198 + "---\n"
        self.assertEqual(self.parse(ok)["name"], "a")


class SkillScanTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.db_path = self.base / "inventory.sqlite"
        self.db = cli.connect(self.db_path)
        self.addCleanup(self.db.close)
        self.root = self.base / "market"
        self.root.mkdir()

    def _write(self, rel, text, root=None):
        p = (root or self.root).joinpath(*rel.split("/"))
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, bytes):
            p.write_bytes(text)
        else:
            p.write_text(text, encoding="utf-8", newline="\n")
        return p

    def _ctx(self):
        ctx = Context(self.db_path)
        self.addCleanup(ctx.close)
        return ctx

    def _find(self, args):
        return find_capabilities(self._ctx(), args)

    def _fixture(self):
        self._write(
            "plugins/alpha/skills/redactor/SKILL.md",
            _skill(
                "redactor",
                "Lints for private data before publishing",
                when_to_use="Use before pushing zanzibar content",
            ),
        )
        self._write(
            "skills/reviewer/SKILL.md",
            _skill("reviewer", "Reviews pull requests carefully"),
        )
        self._write(
            "agents/triage.md", _skill("triage", "Sorts incoming issues by severity")
        )

    def test_skills_found_with_source_and_component(self):  # AC 1
        self._fixture()
        res = cli.scan(self.db, self.root)
        self.assertEqual(res["capability_count"], 3)
        out = self._find({"query": "private data"})
        self.assertEqual(len(out["results"]), 1)
        item = out["results"][0]
        self.assertEqual(item["capability_id"], "alpha:redactor")
        self.assertEqual(item["role"], "skill")
        self.assertEqual(item["component"], "alpha")
        self.assertEqual(item["declaration_source"], "declared_skill_frontmatter")
        self.assertEqual(
            item["entrypoints"][0]["path"], "plugins/alpha/skills/redactor/SKILL.md"
        )
        self.assertEqual(
            item["entrypoints"][0]["path_status"],
            "observed_local_file_frontmatter_only",
        )
        self.assertIsNone(item["entrypoints"][0]["file_sha256"])
        self.assertEqual(item["manifest_evidence"]["kind"], "skill_frontmatter")
        self.assertTrue(
            item["declaration_semantics"]
        )  # caveat present; wording is not pinned
        out = self._find({"query": "pull requests"})
        self.assertEqual([r["capability_id"] for r in out["results"]], ["reviewer"])
        self.assertEqual(
            out["results"][0]["entrypoints"][0]["path"], "skills/reviewer/SKILL.md"
        )
        self.assertEqual(out["results"][0]["component"], self.root.name)
        self.assertTrue(self._find({"query": "nonexistent_xyz"})["unknowns"])

    def test_agent_role_filter(self):  # AC 2
        self._fixture()
        cli.scan(self.db, self.root)
        out = self._find({"query": "severity"})
        self.assertEqual(out["results"][0]["role"], "agent")
        self.assertEqual(out["results"][0]["component"], self.root.name)
        out = self._find({"query": "s", "role": "agent"})
        self.assertEqual([r["capability_id"] for r in out["results"]], ["triage"])
        out = self._find({"query": "s", "role": "skill"})
        self.assertEqual(
            sorted(r["capability_id"] for r in out["results"]),
            ["alpha:redactor", "reviewer"],
        )

    def test_when_to_use_searchable(self):  # AC 3
        self._fixture()
        cli.scan(self.db, self.root)
        out = self._find({"query": "zanzibar"})
        self.assertEqual(
            [r["capability_id"] for r in out["results"]], ["alpha:redactor"]
        )
        self.assertEqual(
            out["results"][0]["responsibility"], "Use before pushing zanzibar content"
        )
        out = self._find({"query": "pull requests"})
        self.assertEqual(out["results"][0]["responsibility"], "")

    def test_malformed_files_skipped_and_counted(self):  # AC 4
        self._fixture()
        bad = {
            "skills/nofm/SKILL.md": ("no frontmatter\n", "no_frontmatter"),
            "skills/empty/SKILL.md": ("", "no_frontmatter"),
            "skills/unclosed/SKILL.md": (
                "---\nname: unclosed\ndescription: d\n",
                "malformed_frontmatter",
            ),
            "skills/flow/SKILL.md": (
                "---\nname: flow\ndescription: {a: b}\n---\n",
                "malformed_frontmatter",
            ),
            "skills/noname/SKILL.md": ("---\ndescription: d\n---\n", "missing_name"),
            "skills/badname/SKILL.md": (
                "---\nname: Bad Name\ndescription: d\n---\n",
                "invalid_name",
            ),
            "skills/nodesc/SKILL.md": (
                "---\nname: nodesc\n---\n",
                "missing_description",
            ),
            "skills/long/SKILL.md": (
                "---\nname: long\ndescription: " + "x" * 1025 + "\n---\n",
                "field_too_long",
            ),
            "skills/bidi/SKILL.md": (
                "---\nname: bidi\ndescription: a\u202eb\n---\n",
                "invalid_field",
            ),
        }
        for rel, (text, _) in bad.items():
            self._write(rel, text)
        res = cli.scan(self.db, self.root)
        cov = res["coverage"]["skill_frontmatter"]
        self.assertEqual(cov["indexed"], 3)
        self.assertEqual(res["capability_count"], 3)
        listed = {s["path"]: s["reason"] for s in cov["skipped"]}
        for rel, (_, reason) in bad.items():
            self.assertEqual(listed[rel], reason, rel)
        self.assertEqual(cov["skipped_count"], len(bad))
        self.assertEqual(
            cov["skipped_by_reason"],
            {
                "field_too_long": 1,
                "invalid_field": 1,
                "invalid_name": 1,
                "malformed_frontmatter": 2,
                "missing_description": 1,
                "missing_name": 1,
                "no_frontmatter": 2,
            },
        )
        for s in cov["skipped"]:
            self.assertEqual(set(s), {"path", "reason"})
        # Skill skips do not leak into the main coverage skipped list.
        self.assertEqual(res["coverage"]["skipped"], [])

    def test_non_utf8_path_is_invalid_path_and_scan_succeeds(self):  # AC 4, 8
        if os.name != "posix":
            self.skipTest("needs raw-byte file names")
        self._fixture()
        body = _skill("oddname", "A skill in a folder whose name is not UTF-8").encode(
            "utf-8"
        )
        for raw in (
            b"skills/bad\xffname/SKILL.md",
            b"plugins/bad\xffplug/skills/x/SKILL.md",
        ):
            target = os.fsencode(self.root) + b"/" + raw
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as fh:
                fh.write(body)
        try:
            res = cli.scan(self.db, self.root)
        except UnicodeEncodeError:  # pragma: no cover - the regression this guards
            self.fail("a non-UTF-8 skill path made the scan raise")
        cov = res["coverage"]["skill_frontmatter"]
        self.assertEqual(cov["indexed"], 3)
        self.assertEqual(res["capability_count"], 3)
        self.assertEqual(cov["skipped_by_reason"].get("invalid_path"), 2)
        for s in cov["skipped"]:
            s["path"].encode("utf-8")
        json.dumps(res, ensure_ascii=False).encode("utf-8")

    def test_bidi_path_is_invalid_path(self):  # AC 4
        self._fixture()
        self._write(
            "skills/\u202etxt.evil/SKILL.md",
            _skill("evil", "A skill in a folder with a bidi override"),
        )
        res = cli.scan(self.db, self.root)
        cov = res["coverage"]["skill_frontmatter"]
        self.assertEqual(cov["skipped_by_reason"].get("invalid_path"), 1)

    def test_surrogate_escape_never_fails_scan(self):  # AC 4
        self._fixture()
        self._write(
            "skills/sur/SKILL.md", '---\nname: sur\ndescription: "a \\ud800 b"\n---\n'
        )
        res = cli.scan(self.db, self.root)
        cov = res["coverage"]["skill_frontmatter"]
        self.assertEqual(cov["indexed"], 3)
        self.assertEqual(
            {s["path"]: s["reason"] for s in cov["skipped"]},
            {"skills/sur/SKILL.md": "malformed_frontmatter"},
        )

    def test_byte_bound_and_file_limit(self):  # AC 5
        self._write(
            "skills/huge/SKILL.md",
            "---\nname: huge\ndescription: d\n"
            + ("# " + "p" * 1000 + "\n") * 40
            + "---\n",
        )
        for i in range(70):
            self._write(
                f"skills/s{i:03d}/SKILL.md", _skill(f"s{i:03d}", f"skill number {i}")
            )
        reads = {}
        real_read = os.read
        real_open = sf.safe_io.open_regular
        opened = []

        def spy_read(fd, n):
            data = real_read(fd, n)
            if fd in reads:
                reads[fd] += len(data)
            return data

        def spy_open(root, rel):
            fd, info = real_open(root, rel)
            if rel.endswith("SKILL.md"):
                opened.append(rel)
                reads[fd] = 0
            return fd, info

        def spy_close(fd):
            if fd in reads:
                total_by_file.append(reads.pop(fd))
            return real_close(fd)

        total_by_file = []
        real_close = os.close

        with (
            mock.patch.object(sf.os, "read", spy_read),
            mock.patch.object(sf.safe_io, "open_regular", spy_open),
            mock.patch.object(sf.os, "close", spy_close),
        ):
            res = cli.scan(self.db, self.root)
        cov = res["coverage"]["skill_frontmatter"]
        self.assertEqual(len(opened), 64)
        self.assertEqual(len(total_by_file), 64)
        self.assertEqual(
            max(total_by_file), sf.FRONTMATTER_MAX_BYTES + 1
        )  # the huge file hit the cap
        self.assertLessEqual(max(total_by_file), sf.FRONTMATTER_MAX_BYTES + 1)
        listed = {s["path"]: s["reason"] for s in cov["skipped"]}
        self.assertEqual(listed["skills/huge/SKILL.md"], "frontmatter_too_large")
        self.assertEqual(cov["candidates_found"], 71)
        self.assertEqual(cov["indexed"], 63)
        self.assertEqual(
            cov["skipped_by_reason"], {"file_limit": 7, "frontmatter_too_large": 1}
        )

    def test_seventy_valid_skills(self):  # AC 5
        for i in range(70):
            self._write(
                f"skills/s{i:03d}/SKILL.md", _skill(f"s{i:03d}", f"skill number {i}")
            )
        cov = cli.scan(self.db, self.root)["coverage"]["skill_frontmatter"]
        self.assertEqual(cov["indexed"], 64)
        self.assertEqual(cov["skipped_count"], 6)
        self.assertEqual(cov["skipped_by_reason"], {"file_limit": 6})
        self.assertFalse(cov["truncated"])

    def test_candidate_cap_truncates(self):
        with mock.patch.object(sf, "MAX_SKILL_CANDIDATES", 5):
            for i in range(8):
                self._write(f"skills/s{i}/SKILL.md", _skill(f"s{i}", "d"))
            cov = cli.scan(self.db, self.root)["coverage"]["skill_frontmatter"]
        self.assertTrue(cov["truncated"])
        self.assertEqual(cov["candidates_found"], 5)

    def test_bodies_never_stored(self):  # AC 6
        text = _skill(
            "secretive",
            "Keeps secrets safe",
            body="BODY_SECRET_SENTINEL\nmore BODY_SECRET_SENTINEL\n",
        )
        path = self._write("skills/secretive/SKILL.md", text)
        res = cli.scan(self.db, self.root)
        self.assertNotIn("BODY_SECRET_SENTINEL", json.dumps(res))
        raw = sqlite3.connect(self.db_path)
        self.addCleanup(raw.close)
        for table in ("evidence", "capabilities", "scan_coverage"):
            cols = [r[1] for r in raw.execute(f"PRAGMA table_info({table})")]
            for col in cols:
                hit = raw.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE CAST({col} AS TEXT) LIKE '%BODY_SECRET_SENTINEL%'"
                ).fetchone()[0]
                self.assertEqual(hit, 0, f"{table}.{col}")
        content, sha = raw.execute(
            "SELECT content, sha256 FROM evidence WHERE kind='skill_frontmatter'"
        ).fetchone()
        self.assertIsNone(content)
        block = path.read_bytes()[: path.read_bytes().index(b"---\n", 4) + 4]
        self.assertEqual(sha, hashlib.sha256(block).hexdigest())
        ctx = self._ctx()
        card = ctx.call(
            "project_card",
            {"project_id": res["project_id"], "evidence_kind": "skill_frontmatter"},
            include_content=True,
        )
        self.assertNotIn("BODY_SECRET_SENTINEL", json.dumps(card))
        session = _init_session(ctx)
        found = _call_tool(session, "find_capabilities", {"query": "secrets"})[
            "content"
        ][0]["text"]
        self.assertIn("secretive", found)
        self.assertNotIn("BODY_SECRET_SENTINEL", found)

    def test_symlinks_skipped_and_not_opened(self):  # AC 8
        outside = self.base / "outside"
        self._write("SKILL.md", _skill("outsider", "outside dir skill"), root=outside)
        secret = self._write("secret.md", _skill("secretlink", "symlinked file"))
        (self.root / "skills").mkdir()
        (self.root / "skills" / "evil").symlink_to(outside, target_is_directory=True)
        (self.root / "skills" / "x").mkdir()
        (self.root / "skills" / "x" / "SKILL.md").symlink_to(
            Path("..") / ".." / "secret.md"
        )
        opened = []
        real_open = os.open
        # The files behind the symlinks, by identity: path strings say nothing when opens are
        # relative to a directory descriptor.
        targets = {
            (st.st_dev, st.st_ino)
            for st in (os.stat(secret), os.stat(outside / "SKILL.md"))
        }

        def spy_open(path, *a, **k):
            fd = real_open(path, *a, **k)
            info = os.fstat(fd)
            if (info.st_dev, info.st_ino) in targets:
                opened.append(str(path))
            return fd

        with mock.patch.object(sf.os, "open", spy_open):
            res = cli.scan(self.db, self.root)
        cov = res["coverage"]["skill_frontmatter"]
        listed = {s["path"]: s["reason"] for s in cov["skipped"]}
        self.assertEqual(
            listed, {"skills/evil/SKILL.md": "symlink", "skills/x/SKILL.md": "symlink"}
        )
        self.assertEqual(opened, [])
        self.assertNotIn(str(secret), opened)
        self.assertEqual(cov["indexed"], 0)

    def test_duplicates(self):  # AC 9
        self._write(
            "org-context.manifest.json", json.dumps(_sample_manifest(cap_id="reviewer"))
        )
        self._write("src/example/ground_truth.py", "x = 1\n")
        self._write("skills/reviewer/SKILL.md", _skill("reviewer", "skill reviewer"))
        # Two plugins may each ship a `dup`: Claude Code names them a:dup and b:dup.
        self._write("plugins/b/skills/dup/SKILL.md", _skill("dup", "second by path"))
        self._write("plugins/a/skills/dup/SKILL.md", _skill("dup", "first by path"))
        # Two bare root ids still collide; the first by path wins.
        self._write(".claude/agents/solo.md", _skill("solo", "first by path"))
        self._write("agents/solo.md", _skill("solo", "second by path"))
        res = cli.scan(self.db, self.root)
        cov = res["coverage"]["skill_frontmatter"]
        self.assertEqual(res["capability_count"], 4)
        listed = {s["path"]: s["reason"] for s in cov["skipped"]}
        self.assertEqual(
            listed,
            {
                "skills/reviewer/SKILL.md": "duplicate_capability_id",
                "agents/solo.md": "duplicate_capability_id",
            },
        )
        out = self._find({"query": "reviewer"})
        self.assertEqual(len(out["results"]), 1)
        self.assertEqual(out["results"][0]["declaration_source"], "capability_manifest")
        out = self._find({"query": "dup"})
        self.assertEqual(
            sorted((r["capability_id"], r["summary"]) for r in out["results"]),
            [("a:dup", "first by path"), ("b:dup", "second by path")],
        )
        out = self._find({"query": "solo"})
        self.assertEqual(out["results"][0]["summary"], "first by path")

    def test_repo_without_skills_unchanged(self):  # AC 10
        self._write("README.md", "plain repo")
        self._write(
            "pyproject.toml", '[project]\nname="x"\ndependencies=["requests>=2"]\n'
        )
        self._write("org-context.manifest.json", json.dumps(_sample_manifest()))
        self._write("src/example/ground_truth.py", "x = 1\n")
        res = cli.scan(self.db, self.root)
        cov = res["coverage"]
        self.assertEqual(cov["patterns_checked"], list(cli.PATTERNS))
        self.assertEqual(
            cov["checked"], ["README.md", "org-context.manifest.json", "pyproject.toml"]
        )
        # The manifest's capability and the project-summary from the declared name "x".
        self.assertEqual(res["capability_count"], 2)
        self.assertEqual(res["evidence_count"], 4)
        self.assertEqual(res["dependency_count"], 1)
        skill = cov["skill_frontmatter"]
        self.assertEqual(skill["indexed"], 0)
        self.assertEqual(skill["skipped"], [])
        self.assertEqual(skill["candidates_found"], 0)
        self.assertEqual(
            skill["patterns_checked"],
            [
                "skills/*/SKILL.md",
                "plugins/*/skills/*/SKILL.md",
                "agents/*.md",
                "plugins/*/agents/*.md",
                ".claude/skills/*/SKILL.md",
                ".claude/agents/*.md",
            ],
        )
        self.assertEqual(skill["fields_read"], ["name", "description", "when_to_use"])
        out = self._find({"query": "ground truth"})
        self.assertEqual(out["results"][0]["declaration_source"], "capability_manifest")
        self.assertIn(
            "manifest_declaration", out["results"][0]["declaration_semantics"]
        )

    def test_invalid_manifest_still_fails_root(self):  # AC 11
        self._write("skills/reviewer/SKILL.md", _skill("reviewer", "Reviews code"))
        first = cli.scan(self.db, self.root)
        self.assertEqual(first["capability_count"], 1)
        self._write("skills/other/SKILL.md", _skill("other", "Another"))
        self._write("org-context.manifest.json", "{not json")
        with self.assertRaises(ValueError):
            cli.scan(self.db, self.root)
        ids = [r[0] for r in self.db.execute("SELECT capability_id FROM capabilities")]
        self.assertEqual(ids, ["reviewer"])

    def test_rescan_removes_deleted_skill(self):  # AC 12
        self._fixture()
        cli.scan(self.db, self.root)
        (self.root / "skills" / "reviewer" / "SKILL.md").unlink()
        cli.scan(self.db, self.root)
        self.assertEqual(self._find({"query": "pull requests"})["results"], [])
        paths = [
            r[0]
            for r in self.db.execute(
                "SELECT path FROM evidence WHERE kind='skill_frontmatter'"
            )
        ]
        self.assertNotIn("skills/reviewer/SKILL.md", paths)
        ids = sorted(
            r[0] for r in self.db.execute("SELECT capability_id FROM capabilities")
        )
        self.assertEqual(ids, ["alpha:redactor", "triage"])

    def test_project_card_evidence_kind(self):  # AC 13
        self._fixture()
        pid = cli.scan(self.db, self.root)["project_id"]
        card = self._ctx().call(
            "project_card", {"project_id": pid, "evidence_kind": "skill_frontmatter"}
        )
        paths = [e["path"] for e in card["evidence"]]
        self.assertEqual(
            paths,
            [
                "agents/triage.md",
                "plugins/alpha/skills/redactor/SKILL.md",
                "skills/reviewer/SKILL.md",
            ],
        )
        for e in card["evidence"]:
            self.assertFalse(e["has_retained_body"])
            self.assertEqual(e["kind"], "skill_frontmatter")
            self.assertEqual(e["support_status"], "source_declaration")

    def test_mcp_card_schema_accepts_kind(self):  # AC 13
        self._fixture()
        pid = cli.scan(self.db, self.root)["project_id"]
        session = _init_session(self._ctx())
        res = _call_tool(
            session,
            "project_card",
            {"project_id": pid, "evidence_kind": "skill_frontmatter"},
        )
        self.assertFalse(res["isError"])
        self.assertIn("skills/reviewer/SKILL.md", res["content"][0]["text"])


class LibrarySkillTests(SkillScanTests):
    """SKILL.md files outside Claude Code load paths: a skill library. Synthetic fixtures."""

    def _library_fixture(self):
        loaded = _skill("redactor", "Lints for private data before publishing")
        self._write("plugins/alpha/skills/redactor/SKILL.md", loaded)
        self._write("library/redactor/SKILL.md", loaded)
        self._write(
            "library/ledger-audit/SKILL.md",
            _skill("ledger-audit", "Checks invoice ledgers against budgets"),
        )
        self._write("standalone/SKILL.md", _skill("standalone", "Guards a release"))
        self._write(
            "kits/group/nested/SKILL.md", _skill("nested", "Builds dashboard tiles")
        )

    def test_library_skills_are_found_and_marked(self):
        self._library_fixture()
        res = cli.scan(self.db, self.root)
        cov = res["coverage"]
        self.assertEqual(cov["library_skill_files"], 4)
        self.assertEqual(cov["skill_frontmatter"]["library_indexed"], 4)
        out = self._find({"query": "invoice ledgers"})
        (item,) = out["results"]
        self.assertEqual(item["capability_id"], "library:ledger-audit")
        self.assertEqual(item["component"], "library")
        self.assertEqual(item["role"], "skill")
        self.assertEqual(item["load_status"], "outside_claude_code_load_paths")
        self.assertEqual(item["declaration_source"], "declared_skill_frontmatter")
        for query, cap_id in (
            ("guards a release", "standalone:standalone"),
            ("dashboard tiles", "kits:nested"),
        ):
            (item,) = self._find({"query": query})["results"]
            self.assertEqual(item["capability_id"], cap_id)
            self.assertEqual(item["load_status"], "outside_claude_code_load_paths")

    def test_a_library_copy_names_the_loaded_skill_and_vice_versa(self):
        self._library_fixture()
        self._write(
            "skills/redactor/SKILL.md", _skill("redactor", "A different description")
        )
        cli.scan(self.db, self.root)
        by_id = {
            r["capability_id"]: r for r in self._find({"query": "redactor"})["results"]
        }
        self.assertEqual(
            by_id["alpha:redactor"]["load_status"], "claude_code_load_path"
        )
        self.assertEqual(
            sorted(
                (x["capability_id"], x["identical_frontmatter"])
                for x in by_id["library:redactor"]["same_name_as"]
            ),
            [("alpha:redactor", True), ("redactor", False)],
        )
        self.assertIn(
            {"capability_id": "library:redactor", "identical_frontmatter": True},
            by_id["alpha:redactor"]["same_name_as"],
        )

    def test_hidden_and_vendored_directories_are_not_libraries(self):
        for rel in (
            "node_modules/pkg/SKILL.md",
            ".cache/kit/SKILL.md",
            "kits/build/x/SKILL.md",
            "kits/.hidden/SKILL.md",
            "a/b/c/d/SKILL.md",  # deeper than the patterns
        ):
            self._write(rel, _skill("ignored", "Must not be indexed"))
        res = cli.scan(self.db, self.root)
        self.assertEqual(res["coverage"]["library_skill_files"], 0)
        self.assertEqual(res["capability_count"], 0)

    def test_loaded_skills_keep_their_place_ahead_of_a_large_library(self):
        for n in range(sf.MAX_SKILL_FILES):
            self._write(f"aaa-library/s{n:02d}/SKILL.md", _skill(f"s{n:02d}", "Lib"))
        self._write("skills/zeta/SKILL.md", _skill("zeta", "Loaded skill"))
        res = cli.scan(self.db, self.root)
        block = res["coverage"]["skill_frontmatter"]
        self.assertEqual(block["skipped_by_reason"], {"file_limit": 1})
        self.assertEqual(
            [r["capability_id"] for r in self._find({"query": "zeta"})["results"]],
            ["zeta"],
        )

    def test_a_library_directory_name_that_cannot_be_a_namespace_is_skipped(self):
        self._write("_drafts/x/SKILL.md", _skill("x", "Draft skill"))
        res = cli.scan(self.db, self.root)
        self.assertEqual(
            res["coverage"]["skill_frontmatter"]["skipped"],
            [{"path": "_drafts/x/SKILL.md", "reason": "invalid_path"}],
        )

    def test_other_sources_report_no_load_status(self):
        self._write("plugins/alpha/.claude-plugin/plugin.json", "{}")
        self._write(
            "plugins/alpha/.claude-plugin/plugin.json",
            json.dumps({"name": "alpha", "description": "Alpha tools"}),
        )
        cli.scan(self.db, self.root)
        (item,) = self._find({"query": "alpha tools"})["results"]
        self.assertIsNone(item["load_status"])
        self.assertEqual(item["same_name_as"], [])
