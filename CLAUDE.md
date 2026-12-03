# CLAUDE.md

Guidance for coding agents working in this repository. CONTRIBUTING.md has the checks; this file has
what agents have tripped on.

## Checks

```sh
python -m ruff format --check org_context tests
python -m ruff check org_context tests
python -m mypy org_context --ignore-missing-imports
ORG_CONTEXT_REQUIRE_ORACLE=1 python -m unittest discover -s tests
python -m org_context.cli wiki lint .
```

CI runs the same matrix on Linux and Windows. Windows-only paths (`safe_io` without `dir_fd`, default
text encodings) are exercised on Linux by `tests/test_safe_io.py`'s fallback classes; open text files
with `encoding="utf-8"` in tests.

## Editing

- Run `ruff format` before composing a string-anchored edit, then re-read the lines: the formatter
  rewraps calls and literals, and an edit that matches the pre-format text fails.
- Prefer reading the exact lines and editing them over scripted find-and-replace on remembered text.

## Public repository

Examples in tests and docs are synthetic (see CONTRIBUTING.md, "Examples and fixtures").

## The project wiki

This repository keeps its own context wiki in `.org-context/`. A SessionStart hook and the git
pre-commit hook run `org-context wiki fix`; follow `skills/org-context-wiki/SKILL.md` for review
items, and `wiki audit` after changing a page. Never edit hashes, `log.md`, `index.md` or
`graph.json` by hand.
