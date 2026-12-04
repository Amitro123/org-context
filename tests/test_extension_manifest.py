"""Browser extension manifests as capabilities: manifest.json with manifest_version 2 or 3.

Found on a repository whose Chrome extension, its side panel and its permissions were invisible to
find_capabilities: the manifest is not a skill, a plugin or an org-context manifest. Names here are
synthetic.
"""

import json
import tempfile
import unittest
from pathlib import Path

from org_context import cli, extension_manifest
from org_context.capabilities import find_capabilities
from org_context.inventory_context import Context


def manifest(**fields):
    doc = {
        "manifest_version": 3,
        "name": "Example Lens",
        "description": "Inspects pages",
    }
    doc.update(fields)
    return json.dumps({k: v for k, v in doc.items() if v is not None})


class ExtensionManifestTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "sample-repo"
        self.root.mkdir()
        self.db_path = self.base / "inventory.sqlite"

    def write(self, files):
        for rel, text in files.items():
            path = self.root.joinpath(*rel.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))

    def scan(self):
        db = cli.connect(self.db_path)
        try:
            return cli.scan(db, self.root)
        finally:
            db.close()

    def find(self, query, **extra):
        context = Context(self.db_path)
        self.addCleanup(context.close)
        return find_capabilities(context, {"query": query, **extra})

    def test_extension_is_a_capability_with_its_declared_permissions(self):
        self.write(
            {
                "extension/manifest.json": manifest(
                    permissions=["storage", "debugger", "storage", {"usbDevices": []}],
                    host_permissions=["<all_urls>"],
                    content_scripts=[
                        {"matches": ["https://example.invalid/*"], "js": ["c.js"]}
                    ],
                ),
                "extension/background.js": "secret_marker_in_script();",
            }
        )
        result = self.scan()
        coverage = result["coverage"]["browser_extensions"]
        self.assertEqual((coverage["candidates_found"], coverage["indexed"]), (1, 1))
        found = self.find("debugger", role="browser-extension")["results"]
        self.assertEqual(len(found), 1)
        hit = found[0]
        self.assertEqual(hit["capability_id"], "example-lens")
        self.assertEqual(hit["component"], "extension")
        self.assertEqual(hit["summary"], "Inspects pages")
        self.assertEqual(hit["declaration_source"], "declared_extension_manifest")
        self.assertEqual(hit["manifest_evidence"]["kind"], "extension_manifest")
        self.assertEqual(
            hit["responsibility"],
            'Browser extension "Example Lens", Manifest V3. Permissions: storage, debugger. '
            "Host permissions: <all_urls>. Content scripts match: https://example.invalid/*.",
        )
        entry = hit["entrypoints"][0]
        self.assertEqual(entry["path"], "extension/manifest.json")
        self.assertEqual(entry["path_status"], "observed_local_file")
        self.assertEqual(len(entry["file_sha256"]), 64)
        # Scripts are never read: a token only they contain matches nothing.
        self.assertEqual(self.find("secret_marker_in_script")["results"], [])

    def test_other_manifest_json_files_are_counted_not_indexed(self):
        self.write(
            {
                "public/manifest.json": json.dumps(
                    {"name": "Web App", "start_url": "/"}
                ),
                "app/manifest.json": manifest(manifest_version=4),
                "flagged/manifest.json": manifest(manifest_version=True),
                "list/manifest.json": "[]",
            }
        )
        coverage = self.scan()["coverage"]["browser_extensions"]
        self.assertEqual(coverage["not_extension_manifests"], 4)
        self.assertEqual((coverage["indexed"], coverage["skipped"]), (0, []))

    def test_unusable_manifests_are_skipped_with_a_reason_and_never_fail_the_scan(self):
        self.write(
            {
                "a/manifest.json": "{ // comment\n}",
                "b/manifest.json": manifest(name="__MSG_appName__"),
                "c/manifest.json": manifest(description=None),
                "d/manifest.json": manifest(name="עברית"),
                "e/manifest.json": manifest(description="bad‮text"),
                "f/manifest.json": manifest(name=None),
                "g/manifest.json": manifest(),
                "h/manifest.json": manifest(),
                "i/manifest.json": b"{" + b" " * extension_manifest.MAX_BYTES + b"}",
                "j/manifest.json": b"\xff\xfe",
                "k/manifest.json": manifest(permissions="storage"),
                "l/manifest.json": manifest(name="Long", description="x" * 1025),
            }
        )
        coverage = self.scan()["coverage"]["browser_extensions"]
        reasons = {s["path"]: s["reason"] for s in coverage["skipped"]}
        self.assertEqual(
            reasons,
            {
                "a/manifest.json": "malformed_json",
                "b/manifest.json": "localized_text",
                "c/manifest.json": "missing_description",
                "d/manifest.json": "invalid_name",
                "e/manifest.json": "invalid_field",
                "f/manifest.json": "missing_name",
                "h/manifest.json": "duplicate_capability_id",
                "i/manifest.json": "too_large",
                "j/manifest.json": "malformed_json",
                "k/manifest.json": "invalid_field",
                "l/manifest.json": "field_too_long",
            },
        )
        self.assertEqual(coverage["indexed"], 1)
        self.assertTrue(set(reasons.values()) <= set(extension_manifest.SKIP_REASONS))

    def test_dependency_and_hidden_directories_are_not_searched(self):
        self.write(
            {
                "node_modules/pkg/manifest.json": manifest(name="dep"),
                "dist/manifest.json": manifest(name="built"),
                ".cache/manifest.json": manifest(name="hidden"),
                "a/b/c/d/manifest.json": manifest(name="too-deep"),
                "a/b/c/manifest.json": manifest(name="deep-enough"),
            }
        )
        coverage = self.scan()["coverage"]["browser_extensions"]
        self.assertEqual(coverage["candidates_found"], 1)
        self.assertEqual(len(self.find("deep-enough")["results"]), 1)

    def test_declared_ids_win_and_skills_yield_to_an_extension(self):
        self.write(
            {
                "org-context.manifest.json": json.dumps(
                    {
                        "schema_version": 1,
                        "component": "sample",
                        "role": "service",
                        "capabilities": [
                            {
                                "id": "example-lens",
                                "summary": "Declared",
                                "responsibility": "Declared",
                                "entrypoints": [{"path": "README.md"}],
                            }
                        ],
                    }
                ),
                "README.md": "x",
                "ext/manifest.json": manifest(),
                "other/manifest.json": manifest(name="Other Tool"),
                "skills/other-tool/SKILL.md": "---\nname: other-tool\ndescription: d\n---\n",
            }
        )
        cov = self.scan()["coverage"]
        self.assertEqual(
            cov["browser_extensions"]["skipped"],
            [{"path": "ext/manifest.json", "reason": "duplicate_capability_id"}],
        )
        self.assertEqual(
            cov["skill_frontmatter"]["skipped"],
            [
                {
                    "path": "skills/other-tool/SKILL.md",
                    "reason": "duplicate_capability_id",
                }
            ],
        )

    def test_long_permission_lists_are_cut_with_a_count(self):
        perms = [f"perm{i:03d}" for i in range(300)]
        self.write({"x/manifest.json": manifest(permissions=perms)})
        self.scan()
        hit = self.find("perm000")["results"][0]
        self.assertLessEqual(
            len(hit["responsibility"]), extension_manifest.RESPONSIBILITY_MAX
        )
        self.assertRegex(hit["responsibility"], r"\(\+\d+ more\)\.$")

    def test_no_extension_leaves_scan_output_otherwise_unchanged(self):
        self.write({"README.md": "plain"})
        coverage = self.scan()["coverage"]["browser_extensions"]
        self.assertEqual((coverage["candidates_found"], coverage["indexed"]), (0, 0))


if __name__ == "__main__":
    unittest.main()
