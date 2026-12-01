"""H-02: Seeded fuzz and property tests for parser internals.

Uses stdlib random with fixed seeds (no new runtime deps). Asserts invariants
only: no unexpected exceptions, never emits a name absent from the input,
bounded output length. Includes a round-trip differential over generated run:
blocks against the existing PyYAML oracle.
"""

import os
import random
import string
import unittest
from collections import Counter

from org_context.ci_installs import ci_install_declarations
from org_context.skill_frontmatter import _split_entries, FIELDS
from org_context.workflow_refs import _scalar


class ScalarFuzzTests(unittest.TestCase):
    """Property tests for workflow_refs._scalar."""

    SEEDS = range(100)

    def _random_value(self, r):
        length = r.randint(0, 200)
        chars = string.printable + "\"'#{}[]|>:- \t\n"
        return "".join(r.choice(chars) for _ in range(length))

    def test_no_exceptions_on_random_input(self):
        for seed in self.SEEDS:
            r = random.Random(seed)
            value = self._random_value(r)
            result = _scalar(value)
            self.assertIsInstance(result, str, f"seed={seed}")

    def test_output_bounded_by_input(self):
        for seed in self.SEEDS:
            r = random.Random(seed)
            value = self._random_value(r)
            result = _scalar(value)
            self.assertLessEqual(len(result), len(value) + 1, f"seed={seed}")

    def test_empty_input_gives_empty_result(self):
        for s in ("", "  ", "  # comment", "# comment"):
            self.assertEqual(_scalar(s), "")


class SplitEntriesFuzzTests(unittest.TestCase):
    """Property tests for skill_frontmatter._split_entries."""

    SEEDS = range(50)

    def _random_lines(self, r):
        lines = []
        for _ in range(r.randint(1, 30)):
            indent = " " * r.randint(0, 4)
            key = r.choice(list(FIELDS) + ["extra_key", "another"])
            value = "".join(
                r.choice(string.ascii_letters + " :.\"'|>-")
                for _ in range(r.randint(0, 60))
            )
            lines.append(f"{indent}{key}: {value}")
        return lines

    def test_no_unexpected_exceptions(self):
        for seed in self.SEEDS:
            r = random.Random(seed)
            lines = self._random_lines(r)
            try:
                result = _split_entries(lines)
                self.assertIsInstance(result, dict, f"seed={seed}")
                for key in result:
                    self.assertIn(key, FIELDS, f"seed={seed}")
            except ValueError:
                pass  # malformed_frontmatter is expected

    def test_returned_keys_are_known_fields(self):
        for seed in self.SEEDS:
            r = random.Random(seed)
            lines = self._random_lines(r)
            try:
                result = _split_entries(lines)
                for key in result:
                    self.assertIn(key, FIELDS, f"seed={seed}")
            except ValueError:
                pass


class CiInstallFuzzTests(unittest.TestCase):
    """Property tests for ci_installs.ci_install_declarations."""

    SEEDS = range(50)
    PIP_PACKAGES = [
        "requests",
        "flask",
        "django",
        "numpy",
        "pandas",
        "boto3",
    ]
    NPM_PACKAGES = ["react", "express", "lodash", "typescript", "webpack"]

    def _random_workflow(self, r):
        lines = ["jobs:", "  build:", "    steps:"]
        for _ in range(r.randint(1, 8)):
            cmd = r.choice(["pip install", "npm install", "echo", "ls"])
            if cmd == "pip install":
                pkgs = " ".join(r.sample(self.PIP_PACKAGES, r.randint(1, 3)))
                lines.append(f"      - run: {cmd} {pkgs}")
            elif cmd == "npm install":
                pkgs = " ".join(r.sample(self.NPM_PACKAGES, r.randint(1, 3)))
                lines.append(f"      - run: {cmd} {pkgs}")
            else:
                val = "".join(
                    r.choice(string.ascii_letters + " ${}|&;#")
                    for _ in range(r.randint(0, 50))
                )
                lines.append(f"      - run: {cmd} {val}")
        return "\n".join(lines)

    def test_no_unexpected_exceptions(self):
        for seed in self.SEEDS:
            r = random.Random(seed)
            text = self._random_workflow(r)
            notes = Counter()
            result = ci_install_declarations(text, "github", "ci:test", notes)
            self.assertIsInstance(result, list, f"seed={seed}")

    def test_names_come_from_input(self):
        all_known = set(p.lower() for p in self.PIP_PACKAGES + self.NPM_PACKAGES)
        for seed in self.SEEDS:
            r = random.Random(seed)
            text = self._random_workflow(r)
            notes = Counter()
            result = ci_install_declarations(text, "github", "ci:test", notes)
            for eco, name, spec, scope in result:
                self.assertIn(
                    name,
                    all_known,
                    f"seed={seed}: emitted '{name}' not in input set",
                )

    def test_bounded_output(self):
        for seed in self.SEEDS:
            r = random.Random(seed)
            text = self._random_workflow(r)
            notes = Counter()
            result = ci_install_declarations(text, "github", "ci:test", notes)
            self.assertLessEqual(len(result), 50, f"seed={seed}")


REQUIRE_ORACLE = os.environ.get("ORG_CONTEXT_REQUIRE_ORACLE") == "1"
try:
    import yaml
except ImportError:
    yaml = None  # type: ignore[assignment]


@unittest.skipUnless(
    yaml is not None or not REQUIRE_ORACLE,
    "PyYAML oracle required (ORG_CONTEXT_REQUIRE_ORACLE=1)",
)
class CiInstallDifferentialTests(unittest.TestCase):
    """Round-trip differential: generated run: blocks against PyYAML oracle."""

    SEEDS = range(30)
    PACKAGES = [
        "requests",
        "flask",
        "numpy",
        "boto3",
        "express",
        "lodash",
    ]

    def _make_workflow(self, r):
        """Generate a valid GitHub Actions workflow with pip install run: blocks."""
        lines = ["jobs:", "  build:", "    steps:"]
        expected_packages = []
        for _ in range(r.randint(1, 5)):
            pkgs = r.sample(self.PACKAGES, r.randint(1, 3))
            cmd = "pip install " + " ".join(pkgs)
            expected_packages.extend(pkgs)
            style = r.choice(["inline", "literal", "folded"])
            if style == "inline":
                lines.append(f"      - run: {cmd}")
            elif style == "literal":
                lines.append("      - run: |")
                lines.append(f"          {cmd}")
            else:
                lines.append("      - run: >")
                lines.append(f"          {cmd}")
        return "\n".join(lines), expected_packages

    def test_differential_against_yaml_oracle(self):
        if yaml is None:
            self.skipTest("PyYAML not installed")
        for seed in self.SEEDS:
            r = random.Random(seed)
            text, expected = self._make_workflow(r)
            doc = yaml.safe_load(text)
            oracle_commands = []
            for step in doc.get("jobs", {}).get("build", {}).get("steps", []):
                if isinstance(step, dict) and "run" in step:
                    oracle_commands.append(step["run"])

            notes = Counter()
            result = ci_install_declarations(text, "github", "ci:test", notes)
            extracted_names = [name for _, name, _, _ in result]
            oracle_names = []
            for cmd in oracle_commands:
                parts = cmd.strip().split()
                if len(parts) >= 3 and parts[:2] == ["pip", "install"]:
                    oracle_names.extend(
                        p.lower().replace("_", "-").replace(".", "-") for p in parts[2:]
                    )
            self.assertEqual(
                extracted_names,
                oracle_names,
                f"seed={seed}\ntext:\n{text}",
            )


if __name__ == "__main__":
    unittest.main()
