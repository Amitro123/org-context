"""Claude Code hooks as capabilities (.claude/settings.json, plugin hooks/hooks.json).

Found in a pilot: a repository whose behaviour was one skill and one PostToolUse hook showed zero
capabilities, because hooks have no SKILL.md. Names here are synthetic.
"""

import json
import tempfile
import unittest
from pathlib import Path

from org_context import cli, hook_config
from org_context.capabilities import find_capabilities
from org_context.inventory_context import Context


def hooks(event, command, matcher=None, kind="command"):
    group = {"hooks": [{"type": kind, "command": command}]}
    if matcher:
        group["matcher"] = matcher
    return {event: [group]}


class HookConfigTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "sample"
        self.root.mkdir()

    def write(self, files):
        for rel, content in files.items():
            path = self.root.joinpath(*rel.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            text = content if isinstance(content, str) else json.dumps(content)
            path.write_text(text, encoding="utf-8")

    def scan(self):
        db = cli.connect(self.base / "inv.sqlite")
        try:
            return cli.scan(db, self.root)["coverage"]["hooks"]
        finally:
            db.close()

    def find(self, query):
        context = Context(self.base / "inv.sqlite")
        self.addCleanup(context.close)
        return find_capabilities(context, {"query": query})["results"]

    def test_project_and_plugin_hooks_become_capabilities(self):
        secret = "sk-test-not-a-real-token"
        self.write(
            {
                ".claude/settings.json": {
                    "permissions": {"allow": ["Bash(ls)"]},
                    "hooks": hooks(
                        "PostToolUse",
                        f'TOKEN={secret} python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/on_revert.py" --x',
                        "Bash",
                    ),
                },
                ".claude/hooks/on_revert.py": "print()",
                "plugins/gauge/hooks/hooks.json": {
                    "modules": ["./r.tsx"],
                    "hooks": {
                        **hooks(
                            "SessionStart",
                            'sh "${CLAUDE_PLUGIN_ROOT}/bin/run.sh" brief.py',
                            "startup",
                        ),
                        **hooks("Stop", 'node "${CLAUDE_PLUGIN_ROOT}/gone.mjs"'),
                    },
                },
                "plugins/gauge/bin/run.sh": "x",
            }
        )
        cov = self.scan()
        self.assertEqual((cov["indexed"], cov["skipped"]), (3, []))
        hits = {h["capability_id"]: h for h in self.find("hook")}
        self.assertEqual(
            sorted(hits),
            [
                "gauge:hook.sessionstart.brief",
                "gauge:hook.stop.gone",
                "hook.posttooluse.on_revert",
            ],
        )
        project = hits["hook.posttooluse.on_revert"]
        self.assertEqual(project["role"], "hook")
        self.assertEqual(project["declaration_source"], "declared_hook_config")
        self.assertEqual(
            project["summary"],
            "Claude Code PostToolUse hook (matcher Bash): runs .claude/hooks/on_revert.py",
        )
        statuses = {
            e["path"]: e["path_status"] for h in hits.values() for e in h["entrypoints"]
        }
        self.assertEqual(
            statuses[".claude/hooks/on_revert.py"], "observed_local_file_not_read"
        )
        self.assertEqual(
            statuses["plugins/gauge/bin/run.sh"], "observed_local_file_not_read"
        )
        self.assertEqual(statuses["brief.py"], "declared_only_not_resolved")
        self.assertEqual(statuses["plugins/gauge/gone.mjs"], "missing_file")
        # The rest of a command is never stored or searchable.
        self.assertEqual(self.find("sk-test-not-a-real-token"), [])
        self.assertNotIn(secret, json.dumps(hits))

    def test_files_without_hooks_are_counted_and_bad_ones_skipped(self):
        self.write(
            {
                ".claude/settings.json": {"permissions": {}},
                "hooks/hooks.json": "{not json",
                "plugins/a/hooks/hooks.json": {"hooks": {"Bad Event": []}},
                "plugins/b/hooks/hooks.json": {"hooks": {"Stop": [{"hooks": "x"}]}},
                "plugins/c/hooks/hooks.json": {
                    "hooks": {"Stop": [{"hooks": [{"type": "x"}]}] * 65}
                },
            }
        )
        cov = self.scan()
        self.assertEqual(cov["files_without_hooks"], 1)
        self.assertEqual(
            {s["path"]: s["reason"] for s in cov["skipped"]},
            {
                "hooks/hooks.json": "malformed_json",
                "plugins/a/hooks/hooks.json": "invalid_structure",
                "plugins/b/hooks/hooks.json": "invalid_structure",
                "plugins/c/hooks/hooks.json": "hook_limit",
            },
        )
        self.assertTrue(
            set(s["reason"] for s in cov["skipped"]) <= set(hook_config.SKIP_REASONS)
        )

    def test_same_event_and_script_get_distinct_ids(self):
        self.write(
            {
                ".claude/settings.json": {
                    "hooks": {
                        "Stop": [
                            {
                                "hooks": [
                                    {"type": "command", "command": "python a/run.py"}
                                ]
                            },
                            {
                                "hooks": [
                                    {"type": "command", "command": "python b/run.py"}
                                ]
                            },
                            {"hooks": [{"type": "prompt", "prompt": "check"}]},
                        ]
                    }
                }
            }
        )
        self.scan()
        ids = sorted(h["capability_id"] for h in self.find("stop"))
        self.assertEqual(ids, ["hook.stop.prompt", "hook.stop.run", "hook.stop.run-2"])

    def test_settings_local_is_not_read(self):
        self.write(
            {".claude/settings.local.json": {"hooks": hooks("Stop", "python x.py")}}
        )
        cov = self.scan()
        self.assertEqual((cov["candidates_found"], cov["indexed"]), (0, 0))
        self.assertIn(".claude/settings.local.json", cov["not_read"])


if __name__ == "__main__":
    unittest.main()
