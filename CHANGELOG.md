# Changelog

All notable changes to this project will be documented in this file.

## [Unreleased]

### Added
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
