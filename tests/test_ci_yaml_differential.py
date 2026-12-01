"""Differential test: the lexical CI extractor against PyYAML's reading of generated workflows.

PyYAML is a test-time oracle only (never a runtime dependency; install the `dev` extra). The test is
skipped when it is missing, unless ORG_CONTEXT_REQUIRE_ORACLE=1, which turns the skip into a failure.
For every generated workflow the install commands the extractor finds must equal the ones found in a
canonical rewrite of the commands PyYAML resolves, and decoy data (names, env, with) never leaks in.
"""

import os
import random
import unittest
from collections import Counter

from org_context.ci_installs import ci_install_declarations

try:
    import yaml
except ImportError:  # pragma: no cover - depends on the environment
    yaml = None

SEEDS = range(400)


class OracleRequiredTest(unittest.TestCase):
    @unittest.skipUnless(
        os.environ.get("ORG_CONTEXT_REQUIRE_ORACLE") == "1",
        "set ORG_CONTEXT_REQUIRE_ORACLE=1 to require PyYAML",
    )
    def test_pyyaml_is_installed(self):
        self.assertIsNotNone(yaml, "PyYAML is required: pip install -e .[dev]")


def extract(text):
    return [
        (r[0], r[1], r[2])
        for r in ci_install_declarations(text, "github", "ci-install:x", Counter())
    ]


def canonical(commands):
    out = ["jobs:", "  t:", "    steps:"]
    for cmd in commands:
        out.append("    - run: |2")
        out.extend("        " + line for line in cmd.split("\n"))
    return "\n".join(out) + "\n"


class Gen:
    def __init__(self, seed):
        self.r = random.Random(seed)
        self.n = 0

    def pkg(self):
        self.n += 1
        return f"pkg{self.n}"

    def phantom(self):
        self.n += 1
        return f"phantom{self.n}"

    def command(self, ind):
        r, pad = self.r, " " * ind
        kind = r.choice(
            [
                "plain",
                "dq",
                "sq",
                "plain_multi",
                "lit",
                "lit_strip",
                "fold",
                "fold_strip",
                "fold_keep",
                "fold_ind",
                "lit_ind",
                "fold_blank",
                "comment",
            ]
        )
        a, b = self.pkg(), self.pkg()
        " " * 6 + "run:"  # the key sits at column 6 for "    - run:"
        if kind == "plain":
            return f" pip install {a}"
        if kind == "dq":
            return f' "pip install {a} && npm i {b}"'
        if kind == "sq":
            return f" 'pip install {a}'"
        if kind == "plain_multi":
            return f" pip install\n{pad}  {a}"
        if kind in ("lit", "lit_strip"):
            return " |{}\n{}  echo hi\n{}  pip install {}\n{}  npm i {}".format(
                "-" if kind == "lit_strip" else "",
                pad,
                pad,
                a,
                pad,
                b,
            )
        if kind in ("fold", "fold_strip", "fold_keep"):
            chomp = {"fold": "", "fold_strip": "-", "fold_keep": "+"}[kind]
            return f" >{chomp}\n{pad}  pip install\n{pad}  {a}\n{pad}\n{pad}  npm i {b}"
        if kind == "fold_ind":
            return f" >2\n{pad}    pip install {a}\n{pad}    {self.phantom()}"
        if kind == "lit_ind":
            return f" |2\n{pad}    pip install {a}\n{pad}    {b}"
        if kind == "fold_blank":
            return f" >-\n\n{pad}  pip install {a}\n\n{pad}  npm i {b}\n{pad}    indented {self.phantom()}"
        return f" pip install {a} # trailing comment pip install {self.phantom()}"

    def props(self):
        """Node properties for a decoy value; anchors are unique, as YAML requires."""
        self.n += 1
        return self.r.choice(["", f"&a{self.n} ", "!!str ", f"&b{self.n} !!str "])

    def decoys(self, ind, count):
        """Distinct decoy fields (one per YAML key), whose text must never become a command."""
        pad = " " * ind
        ph = self.phantom()
        options = [
            '{}name: {}"An example\n{}{}  run: pip install {}\n{}  end"\n'.format(
                pad,
                self.props(),
                pad,
                f"{pad}  filler\n" * self.r.choice([0, 0, 0, 3, 499, 500, 501]),
                ph,
                pad,
            ),
            f'{pad}with:\n{pad}  run: pip install {ph}\n{pad}  k: "a\n{pad}    script: pip install {self.phantom()}\n{pad}    b"\n',
            f"{pad}env:\n{pad}  run: pip install {ph}\n",
            f"{pad}if: ${{{{ always() }}}} # run: pip install {ph}\n",
            f'{pad}working-directory: "x"\n',
        ]
        if self.r.random() < 0.5:
            options[0] = (
                f"{pad}name: 'it''s\n{pad}  run: pip install {self.phantom()}\n{pad}  x'\n"
            )
        return self.r.sample(options, count)

    def workflow(self):
        r = self.r
        dash = r.choice([4, 6])
        out = ["name: gen", "on: push"]
        if r.random() < 0.5:
            out += ["env:", f"  run: pip install {self.phantom()}"]
        out += [
            "jobs:",
            "  t:",
            "    runs-on: ubuntu-latest",
            " " * (dash - 2) + "steps:" if dash == 6 else "    steps:",
        ]
        for _ in range(r.randint(1, 4)):
            step_pad = " " * dash
            key_col = dash + 2
            fields = self.decoys(key_col, r.randint(0, 3))
            cmd = self.command(key_col)
            run = (
                " " * key_col + "run:" + cmd + ("\n" if not cmd.endswith("\n") else "")
            )
            fields.insert(r.randint(0, len(fields)), run)
            first = fields[0]
            out.append(step_pad + "- " + first[key_col:].rstrip("\n"))
            for f in fields[1:]:
                out.append(f.rstrip("\n"))
        return "\n".join(out) + "\n"


@unittest.skipIf(yaml is None, "PyYAML is the test-time oracle")
class DifferentialTests(unittest.TestCase):
    def test_extractor_matches_the_yaml_reading(self):
        for seed in SEEDS:
            text = Gen(seed).workflow()
            doc = yaml.safe_load(text)
            commands = [
                s["run"]
                for s in doc["jobs"]["t"]["steps"]
                if isinstance(s.get("run"), str) and s["run"].strip()
            ]
            got = extract(text)
            self.assertEqual(got, extract(canonical(commands)), f"seed {seed}\n{text}")
            self.assertFalse(
                [g for g in got if g[1].startswith("phantom")],
                f"seed {seed}\n{text}",
            )


if __name__ == "__main__":
    unittest.main()
