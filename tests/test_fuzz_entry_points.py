"""Seeded fuzz of every parser's public entry point, with the contract each one promises.

Review rounds kept finding one parser edge case at a time (an inline comment, a quoted key, a bidi
character, a non-UTF-8 path). This runs whole families of them: valid seeds mutated by text edits
(tokens that matter to YAML, JSON, TOML and shells, control and bidi characters, deep nesting) and,
for JSON inputs, by structural edits (a value replaced by another type, an oversized or hostile
string, a key dropped or added), so mutations reach past the JSON decoder.

Invariants: a parser raises only its documented error, and what it accepts is bounded and clean.
Stdlib only, fixed seeds, so a failure names a reproducible seed. ORG_CONTEXT_FUZZ_ITERATIONS
(default 300 per target) runs more; CI uses the default.
"""

import json
import os
import random
import tempfile
import unicodedata
import unittest
from collections import Counter
from pathlib import Path

from org_context import (
    ci_surface,
    cli,
    extension_manifest,
    hook_config,
    mcp_config,
    project_summary,
    readme_refs,
    skill_frontmatter,
    wiki_yaml,
)
from org_context.capabilities import parse_capability_manifest
from org_context.ci_installs import ci_install_declarations
from org_context.validation import CAP_ID
from org_context.workflow_refs import pipeline_metadata

ITERATIONS = int(os.environ.get("ORG_CONTEXT_FUZZ_ITERATIONS", "300"))
TOKENS = (
    '"', "'", "#", ":", ": ", "- ", "|", ">", "|-", ">+2", "{", "}", "[", "]", ",", "&a", "*a",
    "!!str", "\t", "\r", "\r\n", "\n", "\n  ", "\x00", "\ufeff", "\u202e", "\u2028", "\\",
    "\\u0000", "---", "...", "${{ x }}", "$(y)", "==", ">=", "@", ";", "a" * 300, "[" * 60,
    '{"a":' * 40, "1e999", "null", "true", "-r other.txt", "--index-url http://x.invalid",
    "git+https://x.invalid", "uses: ", "template: ", "  - script: pip install a", "\u00e9",
    "\u540d",
)  # fmt: skip
HOSTILE_VALUES = (
    None, True, 0, -1, 2**70, 1.5, "", " ", "a" * 5000, "x\u202ey", "x\x00y", "x\u2028y",
    "__MSG_x__", "../x", "/abs", "C:\\x", "a/../../b", [], [None], [1, "a"], {}, {"a": 1},
    ["a"] * 500,
)  # fmt: skip
SEEDS = {
    "frontmatter": (
        "---\nname: alpha\ndescription: |\n  Does a thing\n  well\n"
        "when_to_use: \"when 'x'\"\n---\nBody\n"
    ),
    "extension": {
        "manifest_version": 3,
        "name": "Alpha Tool",
        "description": "Does x",
        "permissions": ["tabs", "storage"],
        "host_permissions": ["<all_urls>"],
        "content_scripts": [{"matches": ["https://a.invalid/*"]}],
    },
    "wiki_yaml": (
        "title: Alpha\ntags: [a, b]\nclaims:\n  - id: c1\n    anchor:\n"
        "      path: src/a.py\n      lines: 1-3\n"
    ),
    "requirements": (
        "fastapi==1.0\nuvicorn[standard]>=0.2 ; python_version>'3'\n-r dev.txt\nhttpx\n"
        "rich==13.0 \\\n    --hash=sha256:00ff \\\n    --hash=sha256:11ee  # pinned\n"
    ),
    "pyproject": (
        "[project]\nname = 'alpha'\ndependencies = ['a>=1', 'b', '#c', '']\n"
        "[project.optional-dependencies]\nx = ['c']\n"
        "[dependency-groups]\ndev = ['d', {include-group = 'x'}]\n"
    ),
    "package": {
        "name": "alpha",
        "dependencies": {"a": "^1"},
        "devDependencies": {"b": "2"},
        "workspaces": ["p/*"],
    },
    "workflow": (
        "on: push\njobs:\n  t:\n    runs-on: x\n    steps:\n      - uses: actions/checkout@v4\n"
        '      - "uses": actions/cache@v4\n      - {uses: actions/setup-node@v4}\n'
        "      - run: |\n          pip install a==1 b\n          npm i -g c\n"
    ),
    "pipeline": (
        "trigger: none\nresources:\n  repositories:\n    - repository: t\n"
        "      name: org/templates\nsteps:\n  - template: build.yml@t\n  - script: pip install a\n"
        "  - ${{ if eq(1, 1) }}:\n    - script: pip install b\n"
        "  - task: CmdLine@2\n    inputs:\n      script: pip install c\n"
        "  - powershell: pip install d\n"
    ),
    "readme": (
        '# T\n[a](docs/a.md#x) ![b](img/b.png "t") [c](https://x.invalid)\n'
        "```sh\ncd demo && python run.py\nnode ./tool.mjs; bash x.sh\ncd ..\n```\n"
        "Run `python3 go.py` and `py -3 w.py`.\n"
    ),
    "readme_summary": (
        "---\ntitle: t\n---\n# 🤖 Sample Tool\n[![b](https://x.invalid/b.svg)](https://x.invalid)\n"
        "<p align=center><img src=a.png></p>\n> A *sample* tool that reads [PDF](d.md) files.\n\n"
        "## Features\n- **Fast** parsing\n| a | b |\n```py\nprint(1)\n```\nSetext\n===\n"
    ),
    "pyproject_description": (
        '[project]\nname = "sample"\ndescription = "A sample tool for PDF files"\n'
    ),
    "package_description": {
        "name": "sample",
        "description": "A sample tool",
        "version": "1.0.0",
    },
    "hooks": {
        "permissions": {"allow": ["Bash(ls)"]},
        "hooks": {
            "PostToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [
                        {
                            "type": "command",
                            "command": 'python3 "$CLAUDE_PROJECT_DIR/.claude/h/a.py" --x',
                            "timeout": 30,
                        }
                    ],
                }
            ],
            "Stop": [{"hooks": [{"type": "prompt", "prompt": "p"}]}],
        },
    },
    "mcp": {
        "mcpServers": {
            "files": {
                "command": "npx",
                "args": ["-y", "@scope/files-mcp", "./srv/run.py"],
                "env": {"TOKEN": "x"},
            },
            "remote": {"type": "http", "url": "https://mcp.example.invalid/v1?k=1"},
            "bad": {"args": ["x"]},
        }
    },
    "manifest": {
        "schema_version": 1,
        "component": "c",
        "role": "r",
        "capabilities": [
            {
                "id": "a",
                "summary": "s",
                "responsibility": "r",
                "entrypoints": [{"path": "README.md", "symbol": "x"}],
                "references": ["README.md"],
                "out_of_scope": ["x"],
            }
        ],
    },
}


def mutate_text(r, text):
    for _ in range(r.randint(1, 6)):
        op, i = r.random(), r.randint(0, len(text))
        if op < 0.5:
            text = text[:i] + r.choice(TOKENS) + text[i:]
        elif op < 0.65:
            text = text[:i] + text[i + r.randint(1, 20) :]
        else:
            lines = text.split("\n")
            k = r.randrange(len(lines))
            lines.insert(k, lines[k])
            if op > 0.95:
                r.shuffle(lines)
            text = "\n".join(lines)
    return text


def _containers(node, out):
    if isinstance(node, (dict, list)):
        out.append(node)
        for child in node.values() if isinstance(node, dict) else node:
            _containers(child, out)
    return out


def hostile(r):
    # A fresh copy: one shared list inserted twice would make the document circular.
    return json.loads(json.dumps(r.choice(HOSTILE_VALUES)))


def mutate_json(r, doc):
    doc = json.loads(json.dumps(doc))
    for _ in range(r.randint(1, 4)):
        target = r.choice(_containers(doc, []))
        if isinstance(target, dict):
            if target and r.random() < 0.2:
                del target[r.choice(list(target))]
            elif r.random() < 0.15:
                target[r.choice(["extra", "name", "id", "path"])] = hostile(r)
            elif target:
                target[r.choice(list(target))] = hostile(r)
        elif target:
            target[r.randrange(len(target))] = hostile(r)
        else:
            target.append(hostile(r))
    text = json.dumps(doc, ensure_ascii=r.random() < 0.5)
    return mutate_text(r, text) if r.random() < 0.2 else text


def inputs(name):
    seed = SEEDS[name]
    for i in range(ITERATIONS):
        r = random.Random(f"{name}:{i}")
        yield (
            i,
            (mutate_json(r, seed) if isinstance(seed, dict) else mutate_text(r, seed)),
        )


def clean(value):
    return not any(
        unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp") for c in value
    )


class EntryPointFuzzTests(unittest.TestCase):
    def run_target(self, name, call, allowed, check=None):
        accepted = 0
        for i, text in inputs(name):
            try:
                out = call(text)
            except allowed:
                continue
            except Exception as exc:  # noqa: BLE001 - the property under test: nothing else escapes
                self.fail(
                    f"{name} seed {i}: {type(exc).__name__} escaped; input {text[:200]!r}"
                )
            accepted += 1
            if check:
                check(out, f"{name} seed {i}")
        # Not every mutation may be rejected: then the deeper code was never reached.
        self.assertGreater(
            accepted, ITERATIONS // 50, f"{name}: mutations never got past parsing"
        )

    def test_skill_frontmatter(self):
        def check(out, where):
            for field in ("name", "description", "when_to_use"):
                value = out.get(field) or ""
                self.assertTrue(clean(value), where)
                self.assertLessEqual(
                    len(value), skill_frontmatter.DESCRIPTION_MAX, where
                )

        self.run_target(
            "frontmatter",
            lambda t: skill_frontmatter.parse_frontmatter(
                t.encode("utf-8", "surrogatepass")
            ),
            (skill_frontmatter.FrontmatterError,),
            check,
        )

    def test_extension_manifest(self):
        def check(out, where):
            self.assertTrue(CAP_ID.fullmatch(out["capability_id"]), where)
            self.assertLessEqual(
                len(out["summary"]), skill_frontmatter.DESCRIPTION_MAX, where
            )
            self.assertLessEqual(
                len(out["responsibility"]), extension_manifest.RESPONSIBILITY_MAX, where
            )
            self.assertTrue(
                clean(out["summary"]) and clean(out["responsibility"]), where
            )

        self.run_target(
            "extension",
            lambda t: extension_manifest.parse(t.encode("utf-8", "surrogatepass")),
            (extension_manifest._Skip,),
            check,
        )

    def test_wiki_yaml(self):
        self.run_target("wiki_yaml", wiki_yaml.parse, (wiki_yaml.YamlSubsetError,))

    def test_dependency_files(self):
        # The scan turns ValueError (JSON, TOML and SourceFormatError among them) into a
        # content-free failure of the root; anything else would be a parser bug.
        for name, path in (
            ("requirements", "requirements.txt"),
            ("pyproject", "pyproject.toml"),
            ("package", "package.json"),
        ):
            with self.subTest(name=name):
                self.run_target(
                    name, lambda t, p=path: cli.parse_with_notes(p, t), (ValueError,)
                )

    def test_workflows(self):
        def surface(t, flavor):
            out = ci_surface.extract(t, flavor)
            for key, limit in ci_surface.LIMITS.items():
                self.assertLessEqual(len(out[key]), limit)
            _, text, _ = ci_surface.describe("w.yml", out, out["paths"])
            self.assertLessEqual(len(text), ci_surface.MAX_RESPONSIBILITY)

        def github(t):
            surface(t, "github")
            cli.workflow_actions(t, Counter())
            ci_install_declarations(t, "github", "ci-install:w.yml", Counter())
            return cli.parse_with_notes(".github/workflows/w.yml", t)

        def azure(t):
            surface(t, "azure")
            ci_install_declarations(t, "azure", "ci-install:p.yml", Counter())
            return pipeline_metadata(t)

        self.run_target("workflow", github, (ValueError,))
        self.run_target("pipeline", azure, (ValueError,))

    def test_readme_references(self):
        def check(out, where):
            for path, kind in out:
                self.assertIn(kind, ("link", "command"), where)
                self.assertTrue(path and not path.startswith(("/", "#")), where)
                self.assertNotIn("#", path, where)

        self.run_target("readme", readme_refs.references, (), check)

    def test_project_summary(self):
        def check(out, where):
            title, prose = out
            self.assertTrue(clean(title) and clean(prose), where)
            self.assertLessEqual(len(title), project_summary.MAX_TITLE, where)
            self.assertLessEqual(len(prose), project_summary.MAX_PROSE, where)

        self.run_target("readme_summary", project_summary.from_readme, (), check)

    def test_package_description(self):
        def check(out, where):
            self.assertTrue(clean(out), where)
            self.assertLessEqual(len(out), project_summary.MAX_DESCRIPTION, where)

        for seed, name in (
            ("pyproject_description", "pyproject.toml"),
            ("package_description", "package.json"),
        ):
            self.run_target(
                seed,
                lambda t, n=name: project_summary.package_description(n, t),
                (ValueError, RecursionError),
                check,
            )

    def test_hook_config(self):
        def check(out, where):
            for hook in out:
                self.assertTrue(clean(hook["event"]) and clean(hook["type"]), where)
                for script in hook["scripts"]:
                    self.assertFalse(script["path"].startswith(("/", "~")), where)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            self.run_target(
                "hooks",
                lambda t: hook_config.parse(
                    t.encode("utf-8", "surrogatepass"), "", root
                ),
                (hook_config._Skip,),
                check,
            )

    def test_mcp_config(self):
        def check(out, where):
            for server in out:
                self.assertTrue(clean(server["name"]), where)
                self.assertIn(server["transport"], mcp_config.TRANSPORTS, where)
                for script in server["scripts"]:
                    self.assertFalse(script["path"].startswith(("/", "~")), where)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            self.run_target(
                "mcp",
                lambda t: mcp_config.parse(
                    t.encode("utf-8", "surrogatepass"), "", root, Counter()
                ),
                (mcp_config._Skip,),
                check,
            )

    def test_capability_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Resolved, as scan resolves its root: on Windows the temp path can be an 8.3 alias
            # (RUNNER~1), and every referenced file would then look outside the root.
            root = Path(tmp).resolve()
            (root / "README.md").write_text("x", encoding="utf-8")
            self.run_target(
                "manifest", lambda t: parse_capability_manifest(root, t), (ValueError,)
            )


if __name__ == "__main__":
    unittest.main()
