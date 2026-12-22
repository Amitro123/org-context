# Changelog

All notable changes to this project will be documented in this file.

## [Unreleased]

### Breaking
- `org_context.cli scan`'s default stdout is now a compact per-project summary (counts,
  `declarations_omitted`, `evidence_by_kind`, `git_root_relation`/`git_relative_prefix`)
  instead of the full per-file coverage detail; a script that parses the previous full shape
  needs `--verbose`, which reproduces it exactly. The database and MCP tool responses are
  unchanged. Found in a pilot where a scan of a single near-empty repository already printed
  over 250 lines of JSON, mostly fixed-shape semantics text that repeats on every scan

### Added
- `org_context.cli list --counts` adds each project's evidence, dependency and capability counts
  and `rescan_recommended`. `docs/CURSOR_MCP.md` gained a "What is indexed" section (which file
  paths produce each `find_capabilities` role) and the tool count per server flag.
- `inventory_status` and `list_projects` report `db_file` (additive): the database's own file
  name, not its path, alongside each project's `project_id`, `scan_root` and `commit`, so an agent
  can tell apart two workspaces that register an MCP server under the same name against two
  different databases. Found in a pilot where nothing distinguished which inventory a same-named
  server registration was actually answering from
- `find_capabilities` accepts a role-only query (additive): `query` is no longer required when
  `role` is given, returning every declared capability of that role instead of needing a dummy
  query token; `query`'s pinned `inputSchema` drops `minLength: 1`, and the schema's unconditional
  `required: [query]` is dropped entirely rather than replaced with a top-level `anyOf`, which some
  clients reject on a tool's `inputSchema` root. "query required unless role is given" is enforced
  at runtime (`ValueError`) instead. Behaviour is unchanged when `query` is given, with or without
  `role`. Found in a pilot where listing every capability of one role needed an unrelated dummy
  query word
- CI workflows and pipelines as capabilities (additive): each `.github/workflows/*.yml` and
  `azure-pipelines*.yml` at the scanned root becomes a `role: ci-workflow`,
  `declared_ci_workflow` capability (`ci.<file>`) listing its trigger events, job and step names,
  actions, tasks, container images, the program each command starts and local paths it names.
  Arguments, `env`, `with`, `inputs`, `if` values and URLs are never stored. Coverage
  `ci_workflows`; `inventory_status` recommends a rescan for older scans. Found in a pilot where a
  monorepo's security scan and evaluation gate ran only in CI, and `security` found nothing
- MCP server configurations as capabilities (additive): `.mcp.json`, `plugins/*/.mcp.json`,
  `.cursor/mcp.json` and `.vscode/mcp.json` servers become `role: mcp-server`,
  `declared_mcp_config` capabilities with transport, program, launcher package, script paths and
  URL host; other arguments, `env` and `headers` are not stored. Coverage `mcp_servers`, evidence
  kind `mcp_config` (a new `evidence_kind` value, so the pinned contract gains one enum entry);
  `inventory_status` recommends a rescan for older scans
- `find_capabilities` `dependency_matches` (additive): when the full matches fit on one page, up to
  five declared packages whose name is a query word or has it as a part, ranked by projects, each
  with the `find_projects_using` call to run. Found in a value test where "MCP server" found
  nothing although a project declared the `mcp` package
- What a project says it is, as a capability (additive): one `role: project`, `project-summary`
  capability (`declared_project_summary`, evidence kind `project_summary`, coverage
  `project_summary`) from the root `pyproject.toml` or `package.json` description, plus the README's
  top-level title and opening prose with the new opt-in `scan --index-readme-summary` (README bodies
  stay withheld from default sessions otherwise). Found in a value test where a Telegram bot, a
  LinkedIn post generator and a PDF pipeline had no capability to match
- Marketplace plugins (additive): a plugin that a root `marketplace.json` lists with a relative
  `source` such as `"./plugin"` is indexed from `<source>/.claude-plugin/plugin.json`; it was listed
  by name only. Skip reasons `marketplace_source_not_local` and `marketplace_source_unreadable`
- Claude Code hooks as capabilities (additive): `.claude/settings.json`, `hooks/hooks.json` and
  `plugins/*/hooks/hooks.json` hooks become `role: hook`, `declared_hook_config` capabilities with
  event, matcher, type and script paths (checked for existence, not read); the rest of each command
  is not stored. Coverage `hooks`, evidence kind `hook_config` (a new `evidence_kind` value);
  `inventory_status` recommends a rescan for older scans. Found in a pilot where a repository built
  on one skill and one hook showed no capabilities
- Skip reason `field_too_long` (additive) for a skill, agent, plugin or extension whose
  `description` or `when_to_use` is over 1024 characters; it was reported as `invalid_field`, which
  also means a control or bidi character. Found in a pilot on a skill with a 1212-character description
- `find_capabilities` `partial_matches` and `uncovered_tokens` (additive): when the full matches
  fit on one page, up to five capabilities matching some query tokens in declared text, ranked by
  tokens matched, with initials counted (`matched_by_initials`: `PR` for `pull request`, and the
  reverse). Found in a pilot where `review pull request` missed a skill described as reviewing a
  `PR`
- Scan coverage `readme_path_references` (additive): relative links and interpreter commands in
  the root README that point at files missing under the scan root, shown in `project_card`;
  `inventory_status` recommends a rescan for older scans. Found in a pilot where a README's
  documented entry point (`python audit.py`) and its LICENSE link had no file
- `org_context/capability_sources.py`: one table of `find_capabilities` sources (evidence kind,
  `declaration_source`, semantics, coverage key, rescan feature). `find_capabilities` and the
  `evidence_kind` enum read it; `tests/test_capability_sources.py` checks the scan, docs and
  `inventory_status` against it. Found a gap on its first run: the README did not name the
  `capability_manifest` declaration source (retro: adding a source meant editing eight places)
- `tests/test_fuzz_entry_points.py`: seeded fuzz of every parser's public entry point (skill
  frontmatter, extension manifests, wiki YAML, requirements, pyproject, package.json, GitHub and
  Azure workflows, capability manifests), with text and structural JSON mutations; each parser
  may raise only its documented error, and accepted output is bounded and free of control and
  bidi characters. `ORG_CONTEXT_FUZZ_ITERATIONS` runs deeper (retro: parser edge cases were found
  one per review round)
- CLAUDE.md: new sources go in the table, parsers get fuzz seeds, and pins are checked against
  the CI matrix (retro)
- Browser extensions: a `manifest.json` with `manifest_version` 2 or 3 (scan root to three
  directories deep; hidden and dependency directories skipped) becomes a capability with role
  `browser-extension`, `declaration_source: declared_extension_manifest`, the slugged `name` as
  `capability_id`, `description` as `summary`, and the declared permissions, host permissions and
  content-script matches in `responsibility`. A separate bounded pass: an unusable file is skipped
  with a reason in coverage `browser_extensions`, never failing the scan; other `manifest.json`
  files (web app manifests) are counted as `not_extension_manifests`. Evidence kind
  `extension_manifest` (a new `evidence_kind` enum value); `inventory_status` recommends a rescan
  for older scans. All additive. Found in a pilot on a repository whose Chrome extension was
  invisible to `find_capabilities`
- Skill libraries: SKILL.md files outside Claude Code load paths (`*/SKILL.md` to
  `*/*/*/SKILL.md`) are indexed as `<top directory>:<name>` with `load_status:
  outside_claude_code_load_paths`; loaded skills get `claude_code_load_path` and are read first.
  `find_capabilities` results add `load_status` and `same_name_as` (other declarations with the
  name, with `identical_frontmatter`). Coverage `library_skill_files`; `inventory_status`
  recommends a rescan for older scans. All additive. Found in a pilot on a skill-library
  repository, where 19 of 22 skills were invisible and an empty search looked like "no match"
- CI `package builds and installs` job: sdist and wheel built, each installed into a clean venv
  and run (CLI, `mcp_server --self-test`) (code review #7)
- `tests/test_docs_match_code.py`: every skill pattern, MCP tool and CI job is named in the docs,
  and every stated tool count is a real one (retro R1)
- CLAUDE.md: "Measuring" (positive control before trusting a zero) and "Pull requests" (ask before
  adding work to an open PR) (retro R2, R6)
- MCP tool `inventory_status` (default set, additive): what the inventory holds, per-project scan
  time, `rescan_recommended` for scans that predate a feature, wiki claim freshness, `ready`
- `search_wiki` `uncovered_tokens`: query tokens no page in scope matches
- A test that bounds `search_wiki` and `get_wiki_page` answer sizes
- `paired-wiki-eval`: task difficulty, gates G1-G3 written before the arms run, and an arm B that ran
  without connected tools or org-context calls is invalid, not a result
- `org-context wiki hook`: a Claude Code PostToolUse hook for `Read` that names the wiki
  claims anchored in the file read, in a labelled, capped block; enabled in this repository
- `find_projects_using` `provided_by`: scanned projects whose root manifest declares the
  searched package name (scan coverage `declared_package_names`), both additive
- MCP tool contract pinned by `tests/test_mcp_contract.py`, with the additive/breaking policy in
  `docs/VERSIONING.md`
- CI `dependency audit (pip-audit)` job over the pinned dev extra (review F-8)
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

- `find_projects_using`: `related_names` (other declared names containing the token) and
  `workflow_action_matches` (GitHub Actions referenced by `uses:`), both additive
- Scan coverage `nested_package_roots_suggested`: package folders below a root, to scan as roots
- `ci_install_in_script` in `omitted_declarations`: installs inside a quoted script string are counted
- `find_capabilities` empty result: `detail_meaning` lists every capability source (the `detail`
  code is unchanged; renaming it would be breaking under docs/VERSIONING.md)

### Changed
- A scan root inside a git repository is named `<repository>/<prefix>` (e.g. `mono/tools`)
  instead of its folder name alone; repository roots keep their name. Ids are unchanged; a
  rescan renames older rows, and `show` takes the new name
- CI: the package job also runs `python -m org_context`; the pip-audit job also audits the build
  frontend (`.github/build-requirements.txt`, with its dependencies) (code review, packaging and
  audit follow-ups)
- docs/WIKI_LAYER.md, "Trust boundary": the SessionStart hook runs the checkout's code (`wiki fix`,
  and `pip install -e` in cloud sessions); kept for this repository, not for unread forks (code
  review #1)
- SessionStart hook sets `core.hooksPath` only in cloud sessions (`CLAUDE_CODE_REMOTE=true`); on a
  local machine it prints `git config core.hooksPath .githooks` and changes no git config (code
  review #2)
- CI supply chain (code review #1, #4, #8): actions pinned to commit SHAs; mermaid-cli installed
  with `npm ci` from `.github/mermaid/package-lock.json` instead of `npx -y`; build backend pinned
  to `setuptools==84.2.1` and included in the pip-audit job; Dependabot covers the npm lockfile
- CONTRIBUTING lists the exact CI commands, including the coverage threshold and `wiki lint`
  (code review #9)
- Dev tools are pinned exactly (`mypy==2.4.1`, `coverage==7.18.0`, `pyyaml==6.0.3`, `ruff`);
  Dependabot bumps them (review F-9)
- ruff enforces E402 (imports at the top); a mid-file import and a duplicated `capabilities` DDL were
  removed (review F-7)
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
- `find_capabilities` with a `role` and no query words labelled every result `match_basis:
  declared_text` with empty `matched_fields`, claiming a text match that never happened; those
  results now carry `match_basis: role_only` (#74).
- `find_capabilities` with a `role` and a query that has no letters or digits (`"--"`) returned
  every capability of the role as if it had matched; it is now rejected as it is without a role.
  An unknown argument is named in the error instead of being reported as a missing `query` (#74).
- The README, `docs/CAPABILITY_MANIFEST.md` and the discovery skill documented `query` as required
  for `find_capabilities`; it is optional when `role` is given. `docs/CURSOR_MCP.md` "What is
  indexed" now lists the `plugin`, `browser-extension` and `project` roles and every CI workflow
  path. `tests/test_docs_match_code.py` now checks every number in a tool-count sentence (not only
  the first, and across a line wrap), compares each documented tool signature with its
  `inputSchema`, and takes the roles it checks from `capability_sources` (#75).
- The Read hook (`org-context wiki hook`) cleans every field it renders, not only the claim's
  statement: the page id, claim id and read path from `graph.json` lose control characters and the
  block's markers, and anchor lines that are not two integers drop the claim, so a newline or the
  close marker in a committed `graph.json` can no longer add a line to the hook's block or close it
  early (#72)
- `export` (the graph) orders dependency edges by evidence and specification after project, ecosystem,
  name and scope, as the other dependency readers do, so two specs of one package come out in the
  same order on every export instead of whatever order the query plan gave ties (#71)
- npm install-time scripts are reported: a `package.json` `preinstall`, `install`, `postinstall` or
  `prepare` script is a `partial_structures` entry (`npm install script: <name>`); its command is
  never stored. Found in a pilot where a `postinstall` piping a download into a shell was reported
  nowhere. Coverage `npm_install_scripts_checked`; `inventory_status` recommends a rescan for
  older scans
- Nested package suggestions reach every folder: `coverage.nested_package_roots_suggested` searched
  one level below the root (two inside `packages/`, `apps/`, `services/`, `libs/`), so a monorepo
  laid out as `modules/<name>` or `samples/<group>/<name>` got no suggestion. It now searches every
  folder breadth first, down to four levels (`max_depth`), and is always recorded: an empty
  `paths` says none were found. Found in a pilot; `inventory_status` recommends a rescan for older
  scans
- `find_capabilities` finds a project by its declared package name: the `project-summary`
  capability now includes the `name` of a root `pyproject.toml` or `package.json`, and a project
  with a name but no description gets one. Found in a pilot where a project named for what it does
  was not found by that word, because only its description was searched. Coverage
  `project_summary.package_names_from`; `inventory_status` recommends a rescan for older scans
- MCP server configurations: an option's value could be stored as the launcher's package or as a
  script path (`npx --registry X pkg` stored `X`; any argument ending `.py` was a script). Package
  and scripts are now read only by each launcher's known syntax, an unidentified package is marked
  and counted (`launcher_package_not_identified`), and coverage records `argument_rules`.
  Inventories scanned with the earlier rules may hold such a value: `inventory_status` recommends a
  rescan, which replaces it. Reported in an external review
- A wiki anchor whose file hash matches but whose `snippet_sha256` does not match the anchored
  lines is `stale`, not `current` (it already failed lint L5); a reuse step on it now asks to
  verify first. Found in an external code review
- `find_capabilities` reads `dependency_matches` in the same read snapshot as `results`, so one
  response never mixes two scans
- `find_capabilities` near misses (`partial_matches`, `uncovered_tokens`, `dependency_matches`)
  are also given when the matches exactly fill the first page; they were dropped at `total ==
  limit` although `has_more` was false
- Azure Pipelines installs in `powershell:` steps and in `inputs.script` of a `CmdLine`,
  `Bash` or `PowerShell` task are read; both were dropped without a count (other tasks' inputs
  stay data). Found
  by a new accounting test (`tests/test_no_silent_drop.py`): generated requirements files and
  pipelines, where every declaration must become a stored row or a counted note
- Hash-locked requirements files (`pip-compile --generate-hashes`) are extracted: backslash
  continuations are joined and `--hash` options dropped; every package was skipped as a path
- `pyproject.toml` with `dynamic = ["dependencies"]` reports a `dynamic dependencies` structure
  instead of looking like a project with no dependencies
- The discovery cap keeps root manifests and dependency files first and drops workflows first; a
  root with more than 128 plugin manifests lost its `pyproject.toml` and `requirements.txt`
- Azure Pipelines steps inside `- ${{ if ... }}:` or `- ${{ each ... }}:` insertions are read for
  CI installs; they were dropped without a note
- A plugin reached through a marketplace `source`, and marketplace plugin names, count
  `field_truncated` when cut, like a directly scanned plugin manifest
- Fences cannot be forged from the label or the body: begin markers are escaped as well as end
  markers, and a path label is cleaned of line breaks, controls and `>>`. Project card excerpts
  (`--evidence-pages`) are fenced too, and `wiki` page bodies use the same fence
- `wiki fix` with a `log.md` over 512,000 bytes reports that this run's entries were not appended
  (L10) instead of a conflict on every run, and leaves the log untouched
- `project_card` dependencies and `shared_dependencies` results have a total order, so paging is
  stable when a name repeats across scopes or files
- MCP batch responses stay within the 1,000,000-character cap at every size: each item reserves
  room for its error envelope, so a near-full batch no longer overshoots (code review #5)
- `wiki fix` no longer overwrites a page, `log.md` or a generated file an author changed while it
  ran; it stops with "changed while 'wiki fix' was running" instead (code review #6)
- `safe_io` write fallback (platforms without `dir_fd`, i.e. Windows): parents are re-checked by
  identity after the temporary file is written and before the rename, so a parent swapped for a
  symlink or another directory is refused rather than written through. The window narrows to the
  rename itself; the docstring says it is not race-free (code review #3)
- `search_wiki` indexed only the first 12 words of each field, so a word late in a long claim
  statement never matched; it now indexes whole fields, searches claim ids, and folds common
  word endings
- Two scans of one inventory at the same time no longer fail with "database is locked": a scan
  takes the write lock when its transaction starts (`BEGIN IMMEDIATE`) and the other waits
- `find_capabilities` builds only the requested page and stops one match past it, so memory no
  longer grows with the inventory (review F-4)
- `search_wiki` reads every claim statement in one query instead of one per page (review F-5)
- `org-context scan /does-not-exist` no longer leaves a schema-only sqlite file (M-02)
- Hoisted `set(present)` out of comprehension (L-01)
- Oversized files no longer cached before budget checks (L-02)
- WHERE predicate passed explicitly instead of SQL splitting (L-03)
