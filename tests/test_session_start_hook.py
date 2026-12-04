"""SessionStart hook: git config is changed only in a cloud session, never on a local machine."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".claude" / "hooks" / "session-start.sh"
BASH = shutil.which("bash")
GIT = shutil.which("git")
# Stands in for python3 so the cloud path's dev-tool install does nothing.
FAKE_PYTHON = '#!/bin/sh\n[ "$1" = "-I" ] && echo "$FAKE_PURELIB"\nexit 0\n'


@unittest.skipIf(
    sys.platform == "win32" or not BASH or not GIT, "needs bash and git (POSIX)"
)
class SessionStartHookTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.repo = self.base / "repo"
        self.repo.mkdir()
        subprocess.run([GIT, "init", "-q", str(self.repo)], check=True)
        hooks = self.repo / ".claude" / "hooks"
        hooks.mkdir(parents=True)
        shutil.copy(SCRIPT, hooks / "session-start.sh")
        (self.repo / "pyproject.toml").write_text("", encoding="utf-8")
        bin_dir = self.base / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "python3"
        fake.write_text(FAKE_PYTHON, encoding="utf-8")
        fake.chmod(0o755)
        self.bin = bin_dir

    def run_hook(self, remote):
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("CLAUDE_CODE_REMOTE") and not k.startswith("GIT_")
        }
        env.update(
            CLAUDE_PROJECT_DIR=str(self.repo),
            PATH=f"{self.bin}{os.pathsep}{env.get('PATH', '')}",
            FAKE_PURELIB=str(self.base),
            HOME=str(self.base),
            GIT_CONFIG_NOSYSTEM="1",
        )
        if remote:
            env["CLAUDE_CODE_REMOTE"] = "true"
        out = subprocess.run(
            [BASH, str(self.repo / ".claude/hooks/session-start.sh")],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        return out.stdout

    def hooks_path(self):
        out = subprocess.run(
            [GIT, "-C", str(self.repo), "config", "--get", "core.hooksPath"],
            capture_output=True,
            text=True,
            check=False,  # exit 1 when unset
        )
        return out.stdout.strip() or None

    def test_local_machine_gets_the_command_not_a_config_change(self):
        out = self.run_hook(remote=False)
        self.assertIsNone(self.hooks_path())
        self.assertIn("git config core.hooksPath .githooks", out)

    def test_cloud_session_enables_the_hook(self):
        out = self.run_hook(remote=True)
        self.assertEqual(self.hooks_path(), ".githooks")
        self.assertIn("Enabled .githooks/pre-commit", out)

    def test_an_existing_hook_setup_is_left_alone(self):
        subprocess.run(
            [GIT, "-C", str(self.repo), "config", "core.hooksPath", "custom"],
            check=True,
        )
        for remote in (False, True):
            self.assertNotIn("hooksPath", self.run_hook(remote=remote))
            self.assertEqual(self.hooks_path(), "custom")


if __name__ == "__main__":
    unittest.main()
