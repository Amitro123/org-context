"""Accounting invariant: every declaration a generator writes is a stored row or a counted note.

Most fixes in this project's history were one more input form that a hand-written parser dropped
without a trace. A per-form test only covers the forms someone thought of; this one generates
mixed forms with known ground truth and fails on any declaration that disappears silently.
Synthetic inputs; seeds are fixed, ORG_CONTEXT_FUZZ_ITERATIONS raises the count.
"""

import json
import os
import random
import unittest
from collections import Counter
from pathlib import Path

from org_context import ci_surface, cli, mcp_config
from org_context.ci_installs import ci_install_declarations

ITERATIONS = max(300, int(os.environ.get("ORG_CONTEXT_FUZZ_ITERATIONS", "300")))


def _requirement(r, name):
    """One requirement in a random form pip accepts: (lines, stored) where stored is the
    expected row, or None when the form is counted in notes instead."""
    form = r.choice(
        ["plain", "pin", "extras", "hash", "comment", "directive", "marker", "url"]
    )
    if form == "plain":
        return [name], True
    if form == "pin":
        return [f"{name}==1.{r.randint(0, 9)}"], True
    if form == "extras":
        return [f"{name}[x]>=2"], True
    if form == "hash":
        return [
            f"{name}==1.0 \\",
            "    --hash=sha256:00aa \\",
            "    --hash=sha256:11bb",
        ], True
    if form == "comment":
        return [f"{name}<3  # pinned"], True
    if form == "directive":
        return [f"-e ./{name}"], False
    if form == "marker":
        return [f"{name}; python_version>'3'"], False
    return [f"{name} @ https://example.invalid/{name}.whl"], False


def _azure_step(r, pkg, ind):
    form = r.choice(
        ["script", "bash", "pwsh", "powershell", "task", "block", "quoted", "comment"]
    )
    if form == "task":
        return [
            f"{ind}- task: CmdLine@2",
            f"{ind}  inputs:",
            f"{ind}    script: pip install {pkg}",
        ]
    if form == "block":
        return [f"{ind}- script: |", f"{ind}    echo hi", f"{ind}    pip install {pkg}"]
    if form == "quoted":
        return [f'{ind}- script: "pip install {pkg}"']
    if form == "comment":
        return [f"{ind}# note", f"{ind}- script: pip install {pkg}  # why"]
    return [f"{ind}- {form}: pip install {pkg}"]


def _azure(r, pkgs):
    context = r.choice(["steps", "jobs", "stages", "deployment"])
    lines, ind = {
        "steps": (["steps:"], ""),
        "jobs": (["jobs:", "- job: a", "  steps:"], "  "),
        "stages": (
            ["stages:", "- stage: s", "  jobs:", "  - job: a", "    steps:"],
            "    ",
        ),
        "deployment": (
            ["jobs:", "- deployment: d", "  strategy:", "    runOnce:", "      deploy:"]
            + ["        steps:"],
            "        ",
        ),
    }[context]
    for pkg in pkgs:
        step = _azure_step(r, pkg, ind)
        wrapper = r.choice(
            [None, "${{ if eq(1, 1) }}", "${{ each x in parameters.l }}", "${{ else }}"]
        )
        if wrapper:
            step = [f"{ind}- {wrapper}:"] + ["  " + line for line in step]
        lines += step
    return "\n".join(lines) + "\n"


def _github(r, pkgs):
    lines = ["on: push", "jobs:", "  t:"]
    if r.random() < 0.5:
        lines += ["    strategy:", "      matrix:", "        py: ['3.11', '3.12']"]
    if r.random() < 0.3:
        lines += ["    container: python:3.12"]
    lines.append("    steps:")
    for pkg in pkgs:
        form = r.choice(["inline", "literal", "folded", "named", "if", "shell"])
        if form == "inline":
            lines.append(f"      - run: pip install {pkg}")
        elif form == "literal":
            lines += [
                "      - run: |",
                "          echo a",
                f"          pip install {pkg}",
            ]
        elif form == "folded":
            lines += ["      - run: >-", f"          pip install {pkg}"]
        elif form == "named":
            lines += ["      - name: deps", f"        run: pip install {pkg}"]
        elif form == "if":
            lines += ["      - if: always()", f"        run: pip install {pkg}"]
        else:
            lines += [
                "      - shell: bash",
                f"        run: python -m pip install {pkg}",
            ]
    return "\n".join(lines) + "\n"


def _mcp_server(r, i):
    """(entry, usable) for one MCP server in a random form."""
    form = r.choice(
        [
            "npx",
            "uvx",
            "script",
            "url",
            "typed",
            "env",
            "no-command",
            "bad-args",
            "scalar",
        ]
    )
    if form == "npx":
        return {"command": "npx", "args": ["-y", f"pkg{i}-mcp"]}, True
    if form == "uvx":
        return {"command": "uvx", "args": [f"pkg{i}"], "env": {"K": "v"}}, True
    if form == "script":
        return {"command": "python", "args": [f"srv/s{i}.py"]}, True
    if form == "url":
        return {"url": f"https://h{i}.example.invalid/mcp"}, True
    if form == "typed":
        return {"type": "sse", "url": f"https://h{i}.example.invalid/sse"}, True
    if form == "env":
        return {"command": "node", "args": ["x.js"], "env": {"A": "b"}}, True
    if form == "no-command":
        return {"args": ["x"]}, False
    if form == "bad-args":
        return {"command": "node", "args": "x"}, False
    return r.randint(0, 9), False


_VALUE_OPTIONS = ["--token", "--registry", "--config", "-c", "--with", "--index-url"]


def _hostile_args(r, i):
    """(command, args) mixing known flags, a package or script, and option values (SECRET_*)."""
    command = r.choice(["npx", "pnpx", "uvx", "bunx", "pipx", "python", "node", "uv"])
    head = {"pipx": ["run"], "uv": ["run"]}.get(command, [])
    target = f"srv/s{i}.py" if command in ("python", "uv") else f"pkg{i}"
    if command == "node":
        target = f"srv/s{i}.js"
    args = []
    for _ in range(r.randint(0, 2)):
        args.append(r.choice(["-y", "-q", "-u"]))
        if r.random() < 0.5:
            args += [
                r.choice(_VALUE_OPTIONS),
                f"SECRET_{i}{r.choice(['', '.py', '.js'])}",
            ]
    args.append(target)
    for _ in range(r.randint(0, 2)):
        args += [r.choice(_VALUE_OPTIONS), f"SECRET_{i}{r.choice(['', '.py', '.sh'])}"]
    return command, head + args


# Scripts npm runs on install, per npm's documented lifecycle; written out here, not read from the
# code under test.
_NPM_INSTALL = ("preinstall", "install", "postinstall", "prepare")


def _npm_scripts(r):
    """(scripts, expected install-script names) in a random mix of keys."""
    keys = list(_NPM_INSTALL) + [
        "test",
        "build",
        "start",
        "postbuild",
        "lint",
    ]
    chosen = r.sample(keys, r.randint(0, len(keys)))
    scripts = {k: f"echo {k}" for k in chosen}
    return scripts, {k for k in chosen if k in _NPM_INSTALL}


def _ci_workflow(r, flavor):
    """(text, job ids, step names) for a random workflow or pipeline; every value is SECRET_*."""
    jobs, steps, lines = [], [], []
    if flavor == "github":
        lines += ["on: push", "jobs:"]
        for j in range(r.randint(1, 6)):
            job = f"job{j}"
            jobs.append(job)
            lines += [f"  {job}:", "    runs-on: ubuntu-latest"]
            if r.random() < 0.5:
                lines += ["    env:", f"      K{j}: SECRET_ENV{j}"]
            lines.append("    steps:")
            for s in range(r.randint(0, 4)):
                name = f"Step {j}-{s}"
                steps.append(name)
                lines.append(f"      - name: {name}")
                form = r.choice(["run", "uses", "block"])
                if form == "run":
                    lines.append(f"        run: tool{s} --token SECRET_ARG{s}")
                elif form == "uses":
                    lines += [
                        "        uses: actions/checkout@v4",
                        "        with:",
                        f"          token: SECRET_WITH{s}",
                    ]
                else:
                    lines += [
                        "        run: |",
                        f"          A=SECRET_ASSIGN{s} tool{s}",
                        f"          tool{s} SECRET_POS{s}",
                    ]
    else:
        lines += ["stages:", "- stage: s", "  jobs:"]
        jobs.append("s")  # stage names are listed with the jobs
        for j in range(r.randint(1, 6)):
            job = f"job{j}"
            jobs.append(job)
            lines += [f"  - job: {job}", "    steps:"]
            for s in range(r.randint(0, 4)):
                name = f"Step {j}-{s}"
                steps.append(name)
                lines += [
                    f"    - script: tool{s} --key SECRET_ARG{s}",
                    f"      displayName: {name}",
                ]
    return "\n".join(lines) + "\n", jobs, steps


def _pyproject_entry(r, name):
    """(entry, stored) for one pyproject dependency string; a skipped form is a note (#69)."""
    form = r.choice(
        ["plain", "pin", "extras", "comment", "blank", "marker", "url", "directive"]
    )
    if form == "plain":
        return name, True
    if form == "pin":
        return f"{name}>=1.{r.randint(0, 9)}", True
    if form == "extras":
        return f"{name}[x]~=2.0", True
    if form == "comment":
        return f"#{name}", False
    if form == "blank":
        return r.choice(["", "  "]), False
    if form == "marker":
        return f"{name}; python_version>'3'", False
    if form == "directive":
        return f"-e ./{name}", False
    return f"{name} @ https://example.invalid/{name}.whl", False


def _uses_step(r, i):
    """(line, listed) for one `uses` step in a random form YAML accepts (#66)."""
    action = f"org{i}/act{i}@v{r.randint(1, 9)}"
    form = r.choice(
        ["block", "quoted-value", "dq-key", "sq-key", "spaced", "flow", "flow-later"]
    )
    if form == "block":
        return f"      - uses: {action}", True
    if form == "quoted-value":
        return f'      - uses: "{action}"', True
    if form == "dq-key":
        return f'      - "uses": {action}', True
    if form == "sq-key":
        return f"      - 'uses' : {action}", True
    if form == "spaced":
        return f"      - uses : {action}", True
    if form == "flow":
        return f"      - {{uses: {action}}}", False
    return f"      - {{name: s{i}, uses: {action}}}", False


def _plugin_entry(r, i):
    """(entry, listed) for one marketplace plugins[] entry (#65)."""
    form = r.choice(["named", "sourced", "no-name", "int-name", "scalar", "null"])
    if form == "named":
        return {"name": f"p{i}"}, True
    if form == "sourced":
        return {"name": f"p{i}", "source": f"./p{i}"}, True
    if form == "no-name":
        return {"source": f"./p{i}"}, False
    if form == "int-name":
        return {"name": i}, False
    if form == "scalar":
        return f"p{i}", False
    return None, False


class NoSilentDropTests(unittest.TestCase):
    def test_ci_every_job_and_step_is_listed_and_no_value_is(self):
        for seed in range(ITERATIONS):
            r = random.Random(seed)
            flavor = r.choice(["github", "azure"])
            text, jobs, steps = _ci_workflow(r, flavor)
            out = ci_surface.extract(text, flavor)
            with self.subTest(seed=seed, flavor=flavor):
                self.assertEqual(out["jobs"], jobs)
                self.assertEqual(out["steps"], steps)
                self.assertNotIn("SECRET", json.dumps(out))

    def test_pyproject_every_entry_is_a_row_or_a_note(self):
        for seed in range(ITERATIONS):
            r = random.Random(seed)
            entries, stored = [], []
            for i in range(r.randint(1, 8)):
                entry, kept = _pyproject_entry(r, f"pkg{i}")
                entries.append(entry)
                if kept:
                    stored.append(f"pkg{i}")
            text = "[project]\nname = 'x'\ndependencies = " + json.dumps(entries)
            rows, notes, _ = cli.parse_with_notes("pyproject.toml", text)
            with self.subTest(seed=seed, entries=entries):
                self.assertEqual([row[1] for row in rows], stored)
                self.assertEqual(len(rows) + sum(notes.values()), len(entries))

    def test_workflow_every_uses_step_is_listed_or_counted(self):
        for seed in range(ITERATIONS):
            r = random.Random(seed)
            lines, listed, count = ["on: push", "jobs:", "  t:", "    steps:"], 0, 0
            for i in range(r.randint(1, 6)):
                line, ok = _uses_step(r, i)
                lines.append(line)
                listed += ok
                count += 1
            notes = Counter()
            actions = cli.workflow_actions("\n".join(lines), notes)
            with self.subTest(seed=seed, text="\n".join(lines)):
                self.assertEqual(len(actions), listed)
                self.assertEqual(len(actions) + sum(notes.values()), count)

    def test_marketplace_every_plugin_entry_is_listed_or_counted(self):
        import tempfile

        for seed in range(min(ITERATIONS, 60)):  # each case is a full scan
            r = random.Random(seed)
            plugins, listed = [], 0
            for i in range(r.randint(0, 8)):
                entry, ok = _plugin_entry(r, i)
                plugins.append(entry)
                listed += ok
            doc = {"name": "m", "plugins": plugins}
            if r.random() < 0.3:
                doc["version"] = r.choice([1, ["1"], {"v": 1}, None])
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / ".claude-plugin" / "marketplace.json"
                path.parent.mkdir()
                path.write_text(json.dumps(doc), encoding="utf-8")
                db = cli.connect(":memory:")
                try:
                    result = cli.scan(db, tmp)
                    content = json.loads(
                        next(
                            e["content"]
                            for e in cli.show(db, result["project_id"])["evidence"]
                            if e["path"] == ".claude-plugin/marketplace.json"
                        )
                    )
                finally:
                    db.close()
            notes = {
                x["reason"]: x["count"]
                for x in result["coverage"]["omitted_declarations"]
                if x["path"] == ".claude-plugin/marketplace.json"
            }
            with self.subTest(seed=seed, doc=doc):
                self.assertEqual(len(content["plugin_names"]), listed)
                self.assertEqual(
                    notes.get("plugin_entry_unreadable", 0), len(plugins) - listed
                )
                self.assertEqual(
                    notes.get("field_wrong_type", 0), int("version" in doc)
                )

    def test_ci_an_unterminated_scalar_is_counted_when_it_hides_steps(self):
        for seed in range(ITERATIONS):
            r = random.Random(seed)
            flavor = r.choice(["github", "azure"])
            text, jobs, steps = _ci_workflow(r, flavor)
            lines = text.splitlines()
            at = r.randrange(len(lines))
            broken = r.choice(["'", '"', "[", "{"])
            lines.insert(at, lines[at].split(":", 1)[0] + ": " + broken + "oops")
            out = ci_surface.extract("\n".join(lines) + "\n", flavor)
            lost = [s for s in steps if s not in out["steps"]]
            lost += [j for j in jobs if j not in out["jobs"]]
            with self.subTest(seed=seed, flavor=flavor, at=at, broken=broken):
                if lost:
                    self.assertEqual(out["unterminated_scalar"], 1, lost)

    def test_npm_every_install_script_is_reported(self):
        for seed in range(ITERATIONS):
            r = random.Random(seed)
            scripts, expected = _npm_scripts(r)
            doc = {"name": "x", "scripts": scripts}
            if r.random() < 0.3:
                doc["dependencies"] = {"left-pad": "^1"}
            _, _, structures = cli.parse_with_notes("package.json", json.dumps(doc))
            reported = {
                s["structure"].removeprefix("npm install script: ") for s in structures
            }
            with self.subTest(seed=seed, scripts=sorted(scripts)):
                self.assertEqual(reported, expected)

    def test_mcp_option_values_are_never_a_package_or_script(self):
        for seed in range(ITERATIONS):
            r = random.Random(seed)
            servers = {}
            for i in range(r.randint(1, 5)):
                command, args = _hostile_args(r, i)
                servers[f"s{i}"] = {"command": command, "args": args}
            found = mcp_config.parse(
                json.dumps({"mcpServers": servers}).encode(), "", Path("."), Counter()
            )
            with self.subTest(seed=seed, servers=servers):
                self.assertNotIn("SECRET", json.dumps(found))
                self.assertEqual(len(found), len(servers))

    def test_requirements_every_entry_is_a_row_or_a_note(self):
        for seed in range(ITERATIONS):
            r = random.Random(seed)
            text, stored = [], []
            for i in range(r.randint(1, 8)):
                if r.random() < 0.2:
                    text.append(r.choice(["", "# heading", "   "]))
                lines, kept = _requirement(r, f"pkg{i}")
                text += lines
                if kept:
                    stored.append(f"pkg{i}")
            rows, notes, _ = cli.parse_with_notes("requirements.txt", "\n".join(text))
            with self.subTest(seed=seed, text="\n".join(text)):
                self.assertEqual([row[1] for row in rows], stored)
                self.assertEqual(len(rows) + sum(notes.values()), self._entries(text))

    @staticmethod
    def _entries(text):
        """Requirements written: one per line that starts a requirement (not a continuation)."""
        return sum(
            1
            for line in text
            if line.strip() and not line.lstrip().startswith(("#", "--hash"))
        )

    def _check_ci(self, flavor, build):
        for seed in range(ITERATIONS):
            r = random.Random(seed)
            pkgs = [f"pkg{i}" for i in range(r.randint(1, 4))]
            text = build(r, pkgs)
            notes = Counter()
            rows = ci_install_declarations(text, flavor, "ci-install:x", notes)
            found = {row[1] for row in rows}
            lost = [p for p in pkgs if p not in found]
            with self.subTest(seed=seed, text=text):
                self.assertLessEqual(len(lost), sum(notes.values()), lost)

    def test_mcp_every_server_is_a_capability_or_a_note(self):
        for seed in range(ITERATIONS):
            r = random.Random(seed)
            count = (
                r.randint(0, 6)
                if r.random() < 0.9
                else mcp_config.MAX_SERVERS_PER_FILE + 2
            )
            servers, usable = {}, 0
            for i in range(count):
                entry, ok = _mcp_server(r, i)
                servers[f"server-{i}"] = entry
                usable += ok
            key = r.choice(["mcpServers", "servers"])
            notes = Counter()
            found = mcp_config.parse(
                json.dumps({key: servers}).encode(), "", Path("."), notes
            )
            with self.subTest(seed=seed):
                self.assertEqual(len(found) + sum(notes.values()), count)
                if count <= mcp_config.MAX_SERVERS_PER_FILE:
                    self.assertEqual(len(found), usable)

    def test_azure_every_install_is_a_row_or_a_note(self):
        self._check_ci("azure", _azure)

    def test_github_every_install_is_a_row_or_a_note(self):
        self._check_ci("github", _github)


if __name__ == "__main__":
    unittest.main()
