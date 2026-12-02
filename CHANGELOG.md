# Changelog

All notable changes to this project will be documented in this file.

## [Unreleased]

### Added
- Agent-maintained project wiki in `.org-context/`: claim-anchored pages, `log.md`,
  generated `index.md` and `graph.json`; see `docs/WIKI_LAYER.md`
- `org-context wiki fix|lint|anchor|build`; `fix` does all the bookkeeping and returns only
  authoring errors and review items (`--confirm`, `--format text`, `--stage`)
- Scan ingestion of wiki pages with per-claim freshness and snippet-based relocation
- Opt-in MCP tools behind `--wiki`: `search_wiki`, `get_wiki_page`; wiki blueprints in
  `get_reference_blueprint`
- `org-context-wiki` skill, SessionStart hook and `.githooks/pre-commit`; `wiki lint` in CI
- Structurally fenced untrusted evidence content (H-01)
- Seeded fuzz/property tests for parser internals (H-02)
- `ruff check` and coverage enforcement in CI (H-03)
- `py.typed` marker for PEP 561 compliance (M-05)
- Truncation recording in scan coverage payload (M-01)
- Root validation before database creation on scan (M-02)
- Centralised version constants (M-03)
- Counter-suffixed SAVEPOINT names for re-entrant snapshots (M-06)
- Community files: SECURITY.md, CONTRIBUTING.md, CHANGELOG.md, dependabot.yml, CODEOWNERS

### Changed
- Consolidated `MAX_BYTES` / `MAX_CONTENT_BYTES` into `limits.py` (M-04)
- Pinned ruff and mypy in dev extras (L-06)
- Import ordering and shared text_utils module (L-04)

### Fixed
- `org-context scan /does-not-exist` no longer leaves a schema-only sqlite file (M-02)
- Hoisted `set(present)` out of comprehension (L-01)
- Oversized files no longer cached before budget checks (L-02)
- WHERE predicate passed explicitly instead of SQL splitting (L-03)
