# org-context

Evidence-backed organizational context for coding and investigation agents.

## Vision

Connect repositories, services, APIs, pipelines, infrastructure and operational
evidence so agents know what exists, where it runs, how to integrate and how to
verify changes. Three target scenarios remain: adapting a reference implementation
(ClaudeMetrics to OpenRouter), building a new organizational feature, and
investigating a failed pipeline. These are future workflows, not implemented
Azure integrations. See [Product design](docs/PRODUCT_DESIGN.md) and [Roadmap](ROADMAP.md).

The graph provides context; authorized tools retrieve live evidence; an external
harness controls approvals and execution. Reduced iterations remain a hypothesis.

## End-to-end architecture

```mermaid
flowchart LR
    A["Approved local roots<br/>(repos & monorepo subdirs)"] --> B["Bounded scanner CLI<br/>(org_context.cli scan)"]
    subgraph EXTRACT["Bounded local extraction (no network, no code execution)"]
        B --> B1["Packages<br/>(pyproject, requirements, package.json)"]
        B --> B2["CI refs<br/>(GitHub Actions & Azure Pipelines)"]
        B --> B3["Capabilities<br/>(org-context.manifest.json, skill/agent<br/>frontmatter, plugin.json,<br/>extension manifest.json)"]
        B --> B4["Git & docs metadata<br/>(HEAD, git_root_relation, SHA256)"]
        B --> B5["Project wiki (if present)<br/>(.org-context/wiki: claim-anchored pages,<br/>freshness checked against files)"]
    end
    B1 & B2 & B3 & B4 & B5 --> C[("Local SQLite snapshot<br/>(projects, evidence, dependencies,<br/>capabilities, scan_coverage, wiki_*)")]
    C --> D["Read-only stdio MCP server<br/>(org_context.mcp_server)"]
    subgraph MCP["7 default metadata-only tools (+ opt-in read_evidence)"]
        D --> T0["inventory_status<br/>(call first: ready, rescan_recommended)"]
        D --> T1["list_projects / project_card<br/>(single-snapshot, paged evidence)"]
        D --> T2["find_projects_using / shared_dependencies"]
        D --> T3["find_capabilities / get_reference_blueprint"]
        D -.->|"--wiki"| T4["search_wiki / get_wiki_page<br/>(trust, read_next, reuse_steps)"]
    end
    T0 & T1 & T2 & T3 & T4 --> E["Coding agent<br/>(Cursor / Claude / IDE)<br/>+ discovery & wiki skills"]
    E -.->|"writes pages after mapping;<br/>wiki fix (hooks) keeps them current"| W[".org-context/wiki<br/>in each project"]
    W -.-> A
```

## Implemented local pilot

The scanner now feeds a read-only stdio MCP server directly through SQLite.
No hand-written synthetic fixture is required for real scanned projects. The current
map describes scan-root declarations and evidence, not verified service topology.

Python 3.11+, no new runtime dependencies. From the checkout:

```sh
python -m unittest discover -s tests -v
python -m org_context.cli --db inventory.sqlite scan /path/to/project
python -m org_context.cli --db inventory.sqlite list
python -m org_context.mcp_server --db inventory.sqlite
```

`scan` prints a compact per-project summary (counts, `declarations_omitted`,
`evidence_by_kind`, `git_root_relation`/`git_relative_prefix`) by default; pass `--verbose`
for the full per-file detail (coverage, checked/skipped paths, omitted declarations) that earlier
versions always printed. The database and MCP tool responses are unaffected either way. `list
--counts` adds each project's `evidence_count`, `dependency_count`, `capability_count` and
`rescan_recommended` to the id/name/root/commit/scan-time `list` always shows.

For `org-context`, optionally install in a virtual environment with
`python -m pip install -e .`. Installation may fetch build tooling; scanning and
serving make no network requests. Existing `show`, `search` and `export` commands
remain available. Select `--db` before the CLI subcommand.

A `-r requirements.txt` install in CI is counted as `ci_install_requirements_file`
(the file is installed there, an expansion that is not followed); it does not mean
packages are missing, since the scanned `requirements.txt` already declares them.

Workflow evidence is lexical only. An empty `workflow_declarations.references`
never means "no deploy": cards say `deploy_steps_classified: false` and
`workflow_body_semantics: lexical_references_only`, and list non-authoritative
`path_mentions` (Bicep, Dockerfile, collector YAML words found in the text).
Collector, OpenTelemetry and IaC files are not indexed; when workflows exist
without a capability manifest, `coverage.not_indexed_path_patterns_suggested`
offers suggestions (not scan results) for where to look, and an empty
`find_capabilities` result is a coverage limit, never proof that something does
not exist. `find_projects_using` matches the exact declared package name; when
nothing matches it can return `near_miss_hints` (suggestions, not matches). A page with
results can add `related_names`: other declared names containing the token (an npx binary and its
package often differ). GitHub Actions are not dependencies, so workflows that reference one
(`uses: owner/repo@ref`) come back in `workflow_action_matches`, matched on owner, repository or
both. A scan records `coverage.nested_package_roots_suggested`: folders up to four levels below the
root that hold a `pyproject.toml`, `package.json` or `requirements.txt`, to scan as their own roots
(an empty `paths` means none were found; `truncated` means the bounded search stopped early). A root inside a git repository is named `<repository>/<prefix>` (`mono/tools`, not
`tools`), so nested roots stay distinguishable across an organization; rescan to rename older
ones. `provided_by` names scanned projects whose root `pyproject.toml` or
`package.json` declares the searched package, so a dependency on an internal library points at
its source (by name only; rescan older inventories to fill it). With a
single scan root `shared_dependencies` is always empty (`single_scan_root: true`).
To check a client registration without the client, run the configured server
command with `--self-test`: it prints the tool names and exits 0
(see [safe Cursor setup](docs/CURSOR_MCP.md)).

Each `find_capabilities` result says where the query matched (`matched_fields`,
`matched_by_token`, and a `match_basis` of `declared_text`, `mixed` or
`paths_and_symbols_only`), so a hit that exists only because a path contains the
word can be told from one whose description says so. Every query token must match; when the
full matches fit on one page, `partial_matches` lists up to five capabilities whose declared text
has some of the tokens (labelled as not matches, with `missing_tokens`), ranked by tokens matched,
counting `matched_by_initials` (a declared "PR" for "pull request", or the reverse), and
`uncovered_tokens` names query words no capability in scope contains. `dependency_matches` lists
up to five declared packages whose name is a query word or has it as a part (`mcp`, or `telegram`
in `python-telegram-bot`), each with the `find_projects_using` call that lists the projects: a
library a project uses is a dependency, not a declared capability. Declaring capabilities with a
manifest does not index the files it names: the card keeps
`coverage.not_indexed_path_patterns_suggested` whenever workflow evidence exists
(with `capability_declarations_indexed` and a note when declarations exist).

An empty page from `find_projects_using`, `shared_dependencies` or
`find_capabilities` carries `empty_result`, which says why it is empty from counts
over the same read snapshot: `no_sources_in_scope` (nothing of that kind is mapped
in the query scope: no inventory, no declarations, no manifest or skill
frontmatter, a filter that excludes everything, or fewer than two roots to
compare), `no_match_in_scope` (such declarations exist but none matched) or
`end_of_pagination` (matches exist and the offset is past the last). It reports the
scope asked and the number of mapped sources in it, with a `detail` code and a next
step. None of the kinds means the thing is absent, unused or not deployed.

Use the project ID returned by scan/list in `project_card`. `project_card`
reads project metadata, coverage, evidence, and dependencies within one SQLite
read snapshot; evidence metadata is deterministically ordered by `path, id`
(limit 1..20, default 20) and supports `evidence_offset`, `evidence_limit`,
`evidence_kind`, and `evidence_path` (`evidence_has_more` / `evidence_next_offset`,
with `snapshot.scanned_at` / `commit` available to detect rescans between pages).
The server also exposes
`inventory_status(offset?, limit?)`, which an agent should call first: what the inventory
holds, when each project was scanned, `rescan_recommended` for scans that predate a feature
(with the feature each missing field affects), and each wiki's claim freshness; `ready` is
false when nothing is scanned. Then
`find_projects_using(technology, ecosystem?, offset?, limit?)`,
`find_capabilities(query, role?, project_id?, offset?, limit?)` (backed by
optional root `org-context.manifest.json` files, Claude Code skill and agent
frontmatter (`name`, `description`, `when_to_use` only), plugin manifests and browser
extension manifests; see
[capability manifest](docs/CAPABILITY_MANIFEST.md); each result's `declaration_source` is
`capability_manifest`, `declared_skill_frontmatter`, `declared_plugin_manifest` or
`declared_extension_manifest`, `declared_hook_config`, `declared_mcp_config`, `declared_project_summary` or `declared_ci_workflow`), and `get_reference_blueprint`. `find_projects_using` pages declarations (limit 1..50,
default 50); follow `next_offset` while `has_more` is true.
The latter returns `not_available` for a real scanned project without a linked
blueprint; it does not invent one. With `--wiki`, it returns the project's wiki
blueprint pages when it has any. Synthetic reference import remains separate.
See [MCP setup and regression checklist](docs/MCP_DEMO.md).
For the experimental multi-repo pilot, see [safe Cursor setup](docs/CURSOR_MCP.md)
and the [paired evaluation protocol](docs/PILOT_EVAL.md) (see also [governance pilot findings](docs/GOVERNANCE_PILOT_FINDINGS.md)). The pilot is not a
Governance/Security/Eval gate or a production dependency.

## Project wiki (agent-maintained context)

At the end of mapping a project, an agent can leave a wiki in `<root>/.org-context/`. It
holds capability, component, integration and blueprint pages, in which every fact is a
claim anchored to a file by SHA-256, plus `log.md`, a generated `index.md` and `graph.json`.
No human reviews the pages. `org-context wiki fix` does all the bookkeeping (hashes, moved
code, timestamps, log, index, graph) and returns only authoring errors and claims whose code
changed. `wiki lint` runs in CI and fails only on authoring errors. Scanning ingests
valid pages and marks each claim `current`, `stale`, `missing` or `unchecked` against the
working tree. With `--wiki`, the MCP server adds `search_wiki` and `get_wiki_page`, so an
agent in another project can find a blueprint, see what to read, what to reuse and what is
unknown, and check how far to trust it. `search_wiki` also returns `uncovered_tokens`: the
words of the question that no page covers, so the agent knows which part to look for in the
code. In the authoring project itself, a Claude Code
`PostToolUse` hook (`org-context wiki hook`) names the claims anchored in each file the agent
reads, with no MCP call needed. See [project wiki layer](docs/WIKI_LAYER.md) and the
`org-context-wiki` skill. This repository's own wiki is in
[`.org-context/wiki`](.org-context/wiki/index.md).

```mermaid
flowchart LR
    subgraph P1["Project A (author)"]
        M["Agent maps the project"] --> PG["Writes pages:<br/>claims = path + lines"]
        PG --> FX["wiki fix<br/>(SessionStart & pre-commit hooks)"]
        FX -->|"seals hashes, follows moved code,<br/>log, index, graph"| WK[(".org-context/wiki<br/>+ graph.json")]
        FX -->|"code under a claim changed"| RV["review item<br/>re-read, then --confirm"]
        RV --> FX
    end
    WK --> SC["scan: freshness per claim<br/>(current / stale / missing)"]
    SC --> DB[("SQLite wiki_* tables")]
    DB --> MCP["MCP --wiki<br/>search_wiki / get_wiki_page"]
    subgraph P2["Project B (consumer)"]
        MCP --> C1["Agent reads read_next files,<br/>follows reuse_steps, resolves Unknowns"]
        C1 --> C2["Builds the capability,<br/>writes its own page linking back"]
    end
```

## Extraction and coverage

- Root README variants, CLAUDE.md, requirements.txt, root-level requirements-*.txt,
  pyproject.toml and package.json.
- CODEOWNERS at root, .github or docs: retained as reference text; ownership
  matching is NOT evaluated.
- .github/workflows/*.yml and *.yaml: lexical `uses:` references, not full
  YAML semantics, triggers, permissions or execution status. Quoted values
  and quoted keys (`"uses":`) are read; dynamic `${{ }}` values, unparsed values and
  flow-style steps (`- {uses: x@v4}`) are counted in coverage, not stored.
- CI install commands: only the command field of a real step is read: GitHub
  `jobs.<id>.steps[].run` and Azure `steps[].script` / `bash` / `pwsh` /
  `powershell`, plus `inputs.script` of a `CmdLine`, `Bash` or `PowerShell` task
  (the long form of those shortcuts). `env`, `with`, other `inputs`, `parameters`, `defaults` and
  unknown structures are data and never read. The shell text is read lexically, never executed or evaluated, for
  `pip install`, `pip3 install`, `python -m pip install`, `python3 -m pip install`,
  `py -m pip install` (the Windows launcher, also `py -3.11`; path-qualified
  launchers are not recognised), `pipx install`, `uv pip install`, `uv tool install`, `npm i` / `npm install`
  (with or without `-g`) and `npx <pkg>` (the package only, never its
  arguments). Each static package is stored as a `python` or `npm` dependency
  with scope `ci-install:<workflow path>` and its version specifier, so
  `find_projects_using` finds it. Values of known value-taking options
  (`--index-url`, `--registry`, `--_authToken`, ...) are dropped. Folded (`>`),
  literal (`|`) and explicit-indentation (`>2`) block scalars keep their YAML
  meaning; multi-line quoted scalars, flow collections and values with node
  properties (`&anchor`, `!!str`) are consumed whole as opaque data, so text inside
  them is never read as a step. What cannot be read is counted in
  `omitted_declarations`, never stored: `ci_install_dynamic` (variables,
  `${{ }}`), `ci_install_local_or_url`, `ci_install_requirements_file` (`-r`/`-c`),
  `ci_install_unsupported` (unparsed arguments, multi-line quoted commands,
  flow-style `steps:`, lines over 4096 characters),
  `ci_install_unterminated_scalar` (an unclosed quote or bracket hid
  install-looking text), `ci_install_over_limit` (beyond 50 rows per file) and
  `ci_install_in_script` (a `pip`/`npm` install inside a quoted script string, such as
  `subprocess.check_call([..., 'pip', 'install', ...])`; its packages are not read). Scripts, `make`/`tox`/`pre-commit`, Dockerfiles and other package managers are
  not followed. Inventories scanned before this change need a rescan to gain
  `ci-install:` rows. See [bounded workflow extraction](docs/WORKFLOW_EXTRACTION.md).
- Claude Code skills and agents: `skills/*/SKILL.md`, `plugins/*/skills/*/SKILL.md`,
  `plugins/*/agents/*.md`, `agents/*.md`, `.claude/skills/*/SKILL.md` and
  `.claude/agents/*.md` frontmatter (`name`, `description`, `when_to_use`) is read
  within fixed byte, line and file limits and indexed as `declared_skill_frontmatter`
  capabilities; bodies are never read or stored. A plugin's skills and agents are named
  `<plugin>:<name>`, as Claude Code names them, so two plugins may ship the same name.
  Unusable files are skipped and counted in `coverage.skill_frontmatter`.
- Skill libraries: SKILL.md files outside those load paths (`*/SKILL.md`, `*/*/SKILL.md`,
  `*/*/*/SKILL.md`; hidden, `node_modules`, `vendor`, `build`, `dist` and `site-packages`
  directories excluded) are indexed the same way, named `<top directory>:<name>` and marked
  `load_status: outside_claude_code_load_paths`: Claude Code does not load them from there, so
  they are a library copy, not a skill in use. Loaded skills keep `claude_code_load_path` and
  are read first, so a large library never pushes them past the file limit. Every skill or
  agent lists `same_name_as`: other declarations with its name, and whether their frontmatter
  is byte-identical (a library copy and the plugin it ships in). Rescan to gain them
  (`inventory_status` names `library_skill_files`).
- Claude Code plugin manifests (`plugin.json`): a plugin with a `name` and
  `description` becomes a `role: plugin` capability (`declared_plugin_manifest`), so
  hook-only plugins, MCP servers and commands with no SKILL.md are found too. Skipped
  manifests are counted in `coverage.plugin_manifests`. Inventories scanned before this
  change need a rescan: plugin skill IDs changed to `<plugin>:<name>`. See the
  [capability manifest](docs/CAPABILITY_MANIFEST.md).
- Claude Code hooks: `.claude/settings.json`, `hooks/hooks.json` and
  `plugins/*/hooks/hooks.json`. Each hook becomes a `role: hook` capability
  (`declared_hook_config`) named `hook.<event>.<script>` (`<plugin>:hook...` in a plugin), with its
  event, matcher, type and the script paths in its command, checked for existence and not read.
  The rest of each command is never stored, so an inline value cannot leak into the inventory.
  `.claude/settings.local.json` is personal and not read. Skips are in `coverage.hooks`. Rescan to
  gain them (`inventory_status` names `hooks`).
- MCP server configurations: `.mcp.json`, `plugins/*/.mcp.json`, `.cursor/mcp.json` and
  `.vscode/mcp.json`. Each configured server becomes a `role: mcp-server` capability
  (`declared_mcp_config`) named `mcp.<server>`, with its transport, program, the package a launcher
  such as `npx` or `uvx` runs, script paths (checked for existence, not read) and a URL's host.
  Package and scripts are read only by each launcher's known syntax; a server whose package it
  cannot identify is marked so and counted. Other arguments, `env` and `headers` are never stored. Counts and skips are in
  `coverage.mcp_servers`; rescan to gain them (`inventory_status` names `mcp_servers`).
- What a project says it is: one `role: project` capability, `project-summary`
  (`declared_project_summary`), from the `description` and package `name` of a root
  `pyproject.toml` or `package.json`, so a repository with no skill, plugin or hook can still be found. README text
  (top-level title and up to 600 characters of opening prose; badges, images, HTML, tables and code
  skipped) is added only with `scan --index-readme-summary`: default MCP sessions withhold README
  bodies, and this opt-in makes that opening visible to every session. The weakest evidence here,
  the author's self-description. Coverage `coverage.project_summary` (`readme_opt_in`); rescan to
  gain it (`inventory_status` names `project_summary`).
- CI workflows and pipelines: each `.github/workflows/*.yml` and `azure-pipelines*.yml` becomes a
  `role: ci-workflow` capability (`declared_ci_workflow`) named `ci.<file>`, listing its trigger
  events, job and step names, actions, tasks, container images, the program each command starts
  and local paths it names, so a search for `security` or `semgrep` finds a scan that runs only
  in CI. Arguments, `env`, `with`, `inputs`, `if` values and URLs are never stored; a command that
  starts with an assignment or a variable is skipped. Coverage `coverage.ci_workflows`; rescan to
  gain it (`inventory_status` names `ci_workflows`).
- Marketplace plugins: a plugin a root `.claude-plugin/marketplace.json` lists with a relative
  `source` (`"./plugin"`) is read from `<source>/.claude-plugin/plugin.json` and indexed like any
  plugin. A `source` outside the root (`../x`) is skipped as `marketplace_source_not_local`, one
  that cannot be parsed as `marketplace_source_unreadable`; a missing one is not listed.
- Browser extension manifests: a `manifest.json` (`manifest.json` to `*/*/*/manifest.json`;
  hidden and dependency directories excluded) with `manifest_version` 2 or 3, a `name` and a
  `description` becomes a `role: browser-extension` capability
  (`declared_extension_manifest`): the slugged name is the `capability_id`, and
  `responsibility` lists the declared permissions, host permissions and content-script matches.
  Scripts are not read. Other `manifest.json` files (web app manifests) are counted, not
  indexed; unusable ones are skipped in `coverage.browser_extensions`, never failing the scan.
  Rescan to gain them (`inventory_status` names `browser_extensions`).
- README path references: relative Markdown links and images in the root README, and interpreter
  commands in its code (`python x.py`, `node x.mjs`, `bash x.sh`, after any `cd` in the same
  block), are checked for existence under the scan root. `coverage.readme_path_references` lists
  the missing ones (at most 20 of 64 checked), so a README that points at a deleted entry point
  shows in `project_card`. Lexical only; no referenced file is opened, and symlinks and paths
  outside the root are not checked. Rescan to gain it (`inventory_status` names
  `readme_path_references`).
- Conventional root `azure-pipelines.yml` / `.yaml` and `azure-pipelines-*`
  YAML files: bounded lexical `template:` and simple `resources.repositories`
  declarations only. No Azure/DevOps connection, template expansion, or run lookup.
  `project_card` exposes constrained references on workflow evidence (up to 20
  per file), without exposing evidence bodies; rescan old inventories for this
  metadata. Structural context rules exclude `parameters` object data and
  unsupported mapping subtrees (plain or quoted keys) while preserving static
  declarations inside `${{ if/elseif/else/each }}` blocks without evaluating
  conditions. See [bounded workflow extraction](docs/WORKFLOW_EXTRACTION.md) for
  supported contexts and known YAML gaps.
- .claude-plugin/plugin.json and marketplace.json, and
  plugins/*/.claude-plugin/plugin.json or plugins/*/plugin.json: selected string
  metadata and marketplace plugin names, not all plugin configuration (a
  `plugin.json` also yields a `role: plugin` capability, above). A `name`,
  `version` or `description` that is not a string is counted as `field_wrong_type`,
  and a `plugins[]` entry without a string name as `plugin_entry_unreadable`.

Package extraction supports simple Python/PEP 621, root requirements files,
PEP 735 `[dependency-groups]` and npm declarations. Requirements-file suffixes are
recorded as `requirements:<suffix>` and dependency groups as `group:<name>`; neither
is treated as runtime. Requirements files are read as pip reads them: backslash
continuations are joined and per-requirement `--hash` options dropped, so a
`pip-compile --generate-hashes` file is extracted. A `[project] dynamic` list naming
`dependencies` or `optional-dependencies` is reported as a structure, not extracted. Lockfiles and Poetry-specific tables are not extracted.
A snapshot records omitted declarations by file and reason (directives, direct
references, environment markers, dynamic action references or unsupported
expressions, a blank or `#` pyproject entry among them) without storing the
omitted text. It also reports detected structures that are not expanded:
dependency-group includes, uv/npm workspaces and Poetry tables. A `package.json` with an
install-time script (`preinstall`, `install`, `postinstall`, `prepare`) is reported as
`npm install script: <name>`, without its command. Requirement
includes, environment-marker evaluation and workspace member discovery are not
implemented; nested packages require explicit roots (a scan suggests them in
`nested_package_roots_suggested`). Legacy DBs can be read, but
need rescanning for coverage. A card for a database lacking the evidence or
dependencies table says so and requires a rescan.

A malformed or unreadable supported file fails that root with a content-free error
naming the relative path and failure class. The previous snapshot is retained.
This includes a capability manifest over 256 KB (it is never skipped) and
manifest-referenced files that exceed the scan budget: referenced files are read
once per scan, shared with the main scan, and count against the same 2 MB
aggregate. Manifest paths keep their exact identity: leading or trailing
whitespace is rejected, not trimmed.

Open work and known gaps are tracked in the [extraction roadmap](docs/EXTRACTION_ROADMAP.md).

Evidence hashes identify source bytes. Commit and `git_root_relation` / `git_relative_prefix` are obtained from Git even for a
subdirectory; HEAD does not describe dirty files or prove deployment. Scan time
is not remote freshness. Declarations are not runtime facts or approval.
Discovery reports `freshness: unknown` and coverage limits even when no rows
match. Project IDs identify resolved local scan roots, not stable repositories.

## Dependency storage upgrade

Distinct specification strings from the same file/scope are retained separately.
Identical normalized declarations are deduplicated explicitly and counted as
`duplicate_declaration` in coverage. `dependency_count` counts stored distinct
rows; `declaration_count` counts extracted entries before that deduplication.

After successful source parsing, scan atomically upgrades the known legacy
five-part dependency uniqueness key to include specification. Inventory schema
`PRAGMA user_version=1` tracks this storage change, not the package/API version.
MCP and the runner never migrate. Existing complete inventories can be read as-is;
legacy project cards warn that dependency-spec completeness is unverified.

Rescan ALL prior roots: an upgrade preserves surviving rows but cannot recover
specifications already discarded by the old unique key. Until each root is
rescanned, its snapshot can remain incomplete even when the DB schema is new.
A successfully rescanned root records `dependency_schema_version: 1` in coverage.
Unknown dependency layouts or future schema versions are rejected for writing;
use a new inventory file rather than forcing a migration. Failed upgrades roll
back schema/data changes; failed source parsing does not start the migration.

## Limits and safety

Trusted local single-user use only. No Azure/DevOps connectors, LLM, Serena,
cloud actions, shell tools or agent repair automation. A scan runs two fixed git rev-parse
commands that read local metadata of the repository containing the scan root, with
GIT_* variables dropped and the system git config disabled; the only other git call is
`git add` of the files `wiki fix --stage` wrote (the pre-commit hook). Scanned application
code is never executed. Root/descendant symlinks are rejected or skipped, and repository
files are opened component by component without following links (`safe_io`), so a path
cannot be swapped for a symlink between a check and the read. Per-file limit: 256 KB;
aggregate: 2 MB (manifest-referenced files count too); bounded discovery: 128 existing candidate files (workflows are dropped first; the manifest and dependency files are kept). Oversized files, files over the aggregate budget and files over the discovery cap are recorded in `skipped` coverage instead of aborting the scan (an oversized or over-budget capability manifest still fails the root scan);
parse errors preserve that root's old snapshot. Multi-root scans commit per root.

This is NOT a secret scanner or a sandbox against concurrent malicious file
changes. README/CLAUDE.md/CODEOWNERS text can contain sensitive information and
hostile instructions. Protect DBs/exports; treat retrieved content only as data.
No shared-service ACLs, encryption, history or tenant isolation exist. Project IDs
are derived from local absolute paths. No production-readiness guarantee.
Never gate compliance ingestion on graph, agent or GitHub availability.

Default MCP project cards expose evidence metadata, not retained document bodies.
`--evidence-pages` explicitly enables excerpts and the read_evidence tool. It is
not authorization, secret detection or redaction; paths and metadata can also be
sensitive. Default graph export omits bodies; local `export --include-content`
includes them explicitly. The local diagnostic CLI `show` omits retained bodies unless
`--content` is given and pages with `--limit`/`--offset`; `search` is paged the same way. Read commands open the database read-only and never create it. The separate synthetic blueprint tool still returns fixture claims.
Do not treat the MCP flag as a filesystem/DB access boundary.

The stdio server frames binary input by newline with the existing bounded line
and drain limits, then strictly decodes each frame as UTF-8. A malformed frame
gets -32700 without discarding the next valid bounded frame. Oversized frames
still get -32600 and hard-limit overflows close the connection. No replacement
characters are silently substituted. Text-only custom streams with decoding
failures close after an error because safe resynchronization is unavailable.

## Continuous integration

A GitHub Actions workflow runs `ruff format --check`, `ruff check`, mypy (with
`check_untyped_defs`), the unittest suite with coverage of at least 95%, and
`org-context wiki lint .` on Ubuntu and Windows with Python 3.11, 3.12 and 3.13 (the
`unittest` jobs). The `mermaid diagrams render` job renders every mermaid diagram in the
README and `docs/` with mermaid-cli installed from `.github/mermaid/package-lock.json`, the
`dependency audit (pip-audit)` job checks the pinned dev tools, build backend and build frontend
(with their dependencies) for known vulnerabilities, and the `package builds and installs` job
builds the sdist and wheel, installs each into a clean venv and runs the `org-context` command,
`python -m org_context` and `mcp_server --self-test` from it. Actions are pinned
to commit SHAs. A passing run
reports results for those combinations only; it is not a security review or a
production-readiness claim.
The workflow also installs PyYAML for one test only
(`tests/test_ci_yaml_differential.py`, which compares the CI extractor with
PyYAML on generated workflows). PyYAML is a test-time oracle, never a dependency;
the test is skipped when it is missing locally (`pip install -e .[dev]`), and CI sets
`ORG_CONTEXT_REQUIRE_ORACLE=1` so a missing PyYAML fails instead.

### Version numbers

Four versions are independent; none implies another.

| What | Where | Value | Changes when |
|---|---|---|---|
| Package | `org_context.__version__` (pyproject reads it) | 0.1.0 | a release is cut |
| SQLite inventory | `PRAGMA user_version` | 1 | the storage layout changes; unknown layouts are refused for writing |
| Export graph | `schema_version` in `export` | 0.1 | the exported node/edge shape changes |
| Capability manifest | `schema_version` in `org-context.manifest.json` | 1 | the manifest format changes |
| Project wiki graph | `schema_version` in `.org-context/graph.json` | org-context-wiki-graph/1 | the wiki graph's shape changes |

The `wiki_*` tables are created on demand by a scan that finds a wiki and replaced per
project on each rescan; they did not change `PRAGMA user_version`, and older readers ignore them.

Shared numeric caps live in `org_context/limits.py`.

Licensed under the MIT License; see `LICENSE`.
