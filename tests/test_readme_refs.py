"""README references to local files that do not exist (scan coverage readme_path_references).

Found in a pilot: a README told readers to run `python audit.py` after audit.py had been deleted,
and linked a LICENSE the repository did not have. Names here are synthetic.
"""

import os
import tempfile
import unittest
from pathlib import Path

from org_context import cli, readme_refs
from org_context.inventory_context import Context

README = """# Sample

See [the guide](docs/guide.md#setup), [license](LICENSE) and ![logo](assets/logo.png "Logo").
External: [site](https://example.invalid/x), [mail](mailto:a@example.invalid), [top](#sample),
[root](/abs/path), [up](../outside.md), [dir](docs/).

```sh
python tool.py --help
python -m venv .venv
cd demo && node render.mjs
bash ./scripts/setup.sh
```

Run `python3 gone.py` or `py -3 also_gone.py`.

```sh
cd demo
python make.py
cd $HOME
python unknown.py
```
"""


class ReadmeRefsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "sample"
        for rel in ("docs/guide.md", "tool.py", "demo/render.mjs", "demo/make.py"):
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x", encoding="utf-8")

    def scan(self, readme=README, name="README.md"):
        (self.root / name).write_text(readme, encoding="utf-8")
        db_path = self.base / "inv.sqlite"
        db = cli.connect(db_path)
        try:
            return cli.scan(db, self.root)["coverage"]["readme_path_references"]
        finally:
            db.close()

    def test_missing_links_and_commands_are_listed(self):
        cov = self.scan()
        self.assertEqual(cov["readme"], "README.md")
        self.assertEqual(
            cov["missing"],
            [
                {"path": "LICENSE", "kind": "link"},
                {"path": "assets/logo.png", "kind": "link"},
                {"path": "demo/scripts/setup.sh", "kind": "command"},
                {"path": "gone.py", "kind": "command"},
                {"path": "also_gone.py", "kind": "command"},
            ],
        )
        self.assertEqual(cov["missing_count"], 5)
        # ../outside.md is not checked: it is outside the root.
        self.assertEqual(cov["not_checked"], 1)

    def test_cd_in_a_block_moves_where_commands_are_looked_up(self):
        refs = dict(readme_refs.references(README))
        self.assertIn("demo/render.mjs", refs)
        self.assertIn("demo/make.py", refs)
        self.assertNotIn("unknown.py", refs)
        self.assertNotIn("render.mjs", refs)

    def test_present_files_and_external_targets_are_not_missing(self):
        cov = self.scan("[a](tool.py) [b](https://example.invalid) `python tool.py`")
        self.assertEqual((cov["checked"], cov["missing"]), (1, []))

    def test_no_readme_still_writes_the_coverage_key(self):
        db_path = self.base / "inv.sqlite"
        db = cli.connect(db_path)
        try:
            cov = cli.scan(db, self.root)["coverage"]["readme_path_references"]
        finally:
            db.close()
        self.assertEqual((cov["readme"], cov["checked"], cov["missing"]), (None, 0, []))

    def test_limits(self):
        many = "\n".join(f"[f{i}](missing{i}.md)" for i in range(100))
        cov = self.scan(many)
        self.assertEqual(cov["over_limit"], 100 - readme_refs.MAX_CHECKED)
        self.assertEqual(len(cov["missing"]), readme_refs.MAX_LISTED)
        self.assertEqual(cov["missing_count"], readme_refs.MAX_CHECKED)

    @unittest.skipUnless(hasattr(os, "symlink"), "symlinks unavailable")
    def test_a_symlink_is_not_followed(self):
        outside = self.base / "outside.txt"
        outside.write_text("x", encoding="utf-8")
        try:
            (self.root / "link.txt").symlink_to(outside)
        except OSError:
            self.skipTest("symlinks not permitted")
        cov = self.scan("[l](link.txt)")
        self.assertEqual((cov["not_checked"], cov["missing"]), (1, []))

    def test_project_card_shows_it(self):
        self.scan()
        context = Context(self.base / "inv.sqlite")
        self.addCleanup(context.close)
        pid = context.db.execute("SELECT id FROM projects").fetchone()[0]
        card = context.call("project_card", {"project_id": pid})
        self.assertEqual(card["coverage"]["readme_path_references"]["missing_count"], 5)


if __name__ == "__main__":
    unittest.main()
