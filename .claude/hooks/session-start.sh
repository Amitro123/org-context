#!/bin/bash
# SessionStart: keep the project's context wiki current without anyone asking.
#  1. Cloud sessions only: install the dev tools (ruff, mypy, coverage) once per change of
#     pyproject.toml or this script.
#  2. Cloud sessions: enable the repository's git pre-commit hook (.githooks), unless hooks are
#     already configured some other way. Elsewhere: print the command, change nothing.
#  3. Run 'org-context wiki fix' and print its short report: stdout becomes session context, so
#     the agent starts knowing which claims need review. Never fails the session.
# Steps 1 and 3 run this checkout's code; see docs/WIKI_LAYER.md, "Trust boundary".
set -euo pipefail

cd "${CLAUDE_PROJECT_DIR:-.}"

if [ "${CLAUDE_CODE_REMOTE:-}" = "true" ]; then
  pyhashes="$(python3 -I -c 'import sysconfig; print(sysconfig.get_path("purelib"))')/.session-start.sha256"
  if ! sha256sum --check --status "$pyhashes" 2>/dev/null; then
    rm -f "$pyhashes"
    python3 -m pip install --quiet --disable-pip-version-check -e '.[dev]' >&2
    sha256sum "$PWD/.claude/hooks/session-start.sh" "$PWD/pyproject.toml" > "$pyhashes" || rm -f "$pyhashes"
  fi
fi

# Changing git config is left to the developer on their own machine; a cloud session's
# container is discarded with its clone, so there it is enabled automatically.
if [ -d .git ] && [ -z "$(git config --get core.hooksPath || true)" ] \
  && [ ! -e .git/hooks/pre-commit ]; then
  if [ "${CLAUDE_CODE_REMOTE:-}" = "true" ]; then
    git config core.hooksPath .githooks
    echo "Enabled .githooks/pre-commit (wiki fix before each commit)."
  else
    echo "The wiki pre-commit hook is not enabled. To enable it: git config core.hooksPath .githooks"
  fi
fi

if [ -d .org-context/wiki ]; then
  python3 -m org_context.cli wiki fix . --format text || echo "(the wiki has authoring errors listed above; fix them, then run: python3 -m org_context.cli wiki fix .)"
fi
