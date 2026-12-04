# Contributing

Contributions are welcome. Please open an issue before large changes.

## Development

```sh
pip install -e '.[dev]'
python -m ruff format --check org_context tests
python -m ruff check org_context tests
python -m mypy org_context --ignore-missing-imports
ORG_CONTEXT_REQUIRE_ORACLE=1 python -m coverage run -m unittest discover -s tests -v
python -m coverage report --fail-under=95
python -m org_context.cli wiki lint .
```

These are the `unittest` CI job's commands. CI also renders the mermaid diagrams, audits the
pinned dev tools, build backend and build frontend, and builds and installs the package (see the README,
"Continuous integration"). GitHub Actions are pinned to commit SHAs with the version in a comment;
Dependabot proposes the updates.

## Style

- Format with `ruff format`
- Lint with `ruff check`
- Type-check with `mypy`
- All tests must pass before submitting a PR

## Examples and fixtures

This repository is public. Examples in tests, fixtures and docs are synthetic: never copy
identifiers, paths, phrases or excerpts from a scanned or piloted project into it, even to
reproduce a bug that a pilot found. Rewrite the case with invented names that keep its shape
(a snake_case flag one line past the range, a quoted word), and keep real pilot material local.
