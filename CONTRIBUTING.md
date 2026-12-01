# Contributing

Contributions are welcome. Please open an issue before large changes.

## Development

```sh
pip install -e '.[dev]'
python -m ruff format --check org_context tests
python -m ruff check org_context tests
python -m mypy org_context --ignore-missing-imports
ORG_CONTEXT_REQUIRE_ORACLE=1 python -m unittest discover -s tests -v
```

## Style

- Format with `ruff format`
- Lint with `ruff check`
- Type-check with `mypy`
- All tests must pass before submitting a PR
