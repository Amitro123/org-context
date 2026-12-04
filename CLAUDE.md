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
- When a change adds a skill pattern, an MCP tool or a CI job, say so in the README in the same
  PR; `tests/test_docs_match_code.py` fails until it does, and on any tool count that is not a real
  one.
- A new `find_capabilities` source is one row in `org_context/capability_sources.py`;
  `tests/test_capability_sources.py` fails until the scan, docs, `inventory_status` and the
  `evidence_kind` enum agree with it.
- A new parser, or a new input to one, gets a seed in `tests/test_fuzz_entry_points.py`. Before a
  parser PR, run it deep once: `ORG_CONTEXT_FUZZ_ITERATIONS=20000`.

## Measuring

Before trusting a zero (no inconsistencies, no failures, no findings), show the check can fail: run
it once on a case built to trigger it (a positive control), and make sure the starting state already
satisfies what the check tests. Record the positive control next to the result in the PR
description.

## Dependencies and CI

Before pinning dependencies or changing a CI job, read the matrix it runs (Python versions, OS) and
check each pin against every entry (`Requires-Python` on PyPI, or install in a venv of the oldest
version). A pin taken from the local interpreter can exclude a version CI still tests.

## Pull requests

When new work arrives while this session's only branch has an open PR, say so and ask: add it to
that PR, or wait for the merge. Work done meanwhile is committed on a local branch and pushed only
after the merge.

## Public repository

Examples in tests and docs are synthetic (see CONTRIBUTING.md, "Examples and fixtures").

## The project wiki

This repository keeps its own context wiki in `.org-context/`. A SessionStart hook and the git
pre-commit hook run `org-context wiki fix`; follow `skills/org-context-wiki/SKILL.md` for review
items, and `wiki audit` after changing a page. Never edit hashes, `log.md`, `index.md` or
`graph.json` by hand.
