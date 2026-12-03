# Changelog

All notable changes to this project will be documented in this file.

## [Unreleased]

### Added
- Discovery of Claude Code plugin agents (`plugins/*/agents/*.md`), repo-local `.claude/skills/*/SKILL.md`
  and `.claude/agents/*.md`, and plugin manifests (`plugin.json` name and description, `role: plugin`,
  `declared_plugin_manifest`), so hook-only plugins are found by `find_capabilities`
- `paired-wiki-eval` skill: a with/without-wiki consumer evaluation with a frozen rubric and preflight checks
- `org-context wiki audit`: each claim next to its anchored lines, for a reader to check
- Lint rule L13: code-like terms and quoted phrases of a statement must occur in its anchored
  lines or an enclosing def/class line (a review item)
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
- A plugin's skills and agents get the id `<plugin>:<name>` (Claude Code's own form) instead of the bare
  name, so two plugins may ship the same name; existing inventories need a rescan
- mypy runs with `check_untyped_defs`; annotations added across the package (review F-1)
- All reads and writes of repository files go through `safe_io`: each path component is opened
  relative to its parent's descriptor with `O_NOFOLLOW`, and the kind is checked with `fstat` on
  the opened descriptor; platforms without `dir_fd` verify file identity after opening (review F-2)
- JSON-RPC batch responses are capped at 1,000,000 characters in total; requests past the cap
  get per-request errors and are not executed (review F-3)
- Consolidated `MAX_BYTES` / `MAX_CONTENT_BYTES` into `limits.py` (M-04)
- Pinned ruff and mypy in dev extras (L-06)
- Import ordering and shared text_utils module (L-04)

### Fixed
- `org-context scan /does-not-exist` no longer leaves a schema-only sqlite file (M-02)
- Hoisted `set(present)` out of comprehension (L-01)
- Oversized files no longer cached before budget checks (L-02)
- WHERE predicate passed explicitly instead of SQL splitting (L-03)
