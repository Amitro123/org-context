# Optional capability manifest and read-only discovery

Status: bounded MVP for task-oriented capability and responsibility discovery.
`org-context` remains a local, read-only discovery tool — it never validates
ground truth, runs Security/Eval gates, resolves symbols statically, or grants
approval/publication authority.

## 1. Section 5 Manual Discovery Pilot (2026-11-25)

Before implementing the manifest scanner, a read-only three-question pilot was
run on the approved local governance monorepo (`Security-review-skills`, branch
`feat/trusted-eval-execution`, HEAD `c8e024e0a5b080e8701bc7d2f4499dc879679c3b`,
dirty working tree; zero files modified in that repository).

### Baseline vs explicit capability map

Two scan roots were scanned with the existing `org-context` CLI:
- `Security-review-skills` (`git_root_relation: repository_root`)
- `Security-review-skills/modules/evaluation` (`git_root_relation: subdirectory`, `git_relative_prefix: modules/evaluation`)

| Question | Existing `org-context` baseline | Reviewed local capability map |
| --- | --- | --- |
| Q1: Where is ground-truth validation implemented? | `0` relevant source paths (only root manifests/workflows/READMEs indexed) | `modules/evaluation/core/ground_truth.py` (`classify_ground_truth`, `independent_review`, `plausible_repair_rejected`) + submission gate `packages/application/skill_review/application/trusted_eval.py` (`accepted_ground_truth`) |
| Q2: Which component determines whether Eval evidence can enter an approval process? | `0` relevant source paths | Outer governance decision: `packages/domain/skill_review/domain/enterprise_decision.py` (`decide_enterprise_review`, `_binding_gap`), orchestrated by `enterprise_review.py` & `trusted_eval.py`; inner readiness contract: `modules/evaluation/core/enterprise_readiness.py` (`assess_enterprise_readiness`). Neither grants human `APPROVED`/published status. |
| Q3: Which source files should an agent read before changing those behaviors? | `0/6` source files discoverable via inventory | All `6` verified source files + `docs/enterprise-skill-review-orchestration.md` returned directly |

**Pilot conclusion:** The baseline could not answer any of the three
responsibility questions (`0/6` entry points), whereas a small explicit manifest
mapped all `6` locally verified entry points with explicit boundaries and zero
runtime/approval claims. This justified implementing the bounded optional
manifest MVP below. (This single-repo pilot justifies the MVP; it does not
establish general agent productivity gains.)

## 2. Optional manifest contract (`org-context.manifest.json`)

Place an optional `org-context.manifest.json` at the scan root. Repositories
without this file retain their exact existing behavior.

Synthetic example (placeholders only):

```json
{
  "schema_version": 1,
  "component": "example-evaluation-component",
  "role": "evaluation",
  "capabilities": [
    {
      "id": "ground-truth-validation",
      "summary": "Locate the implementation that checks evaluation ground truth",
      "responsibility": "Validate ground-truth inputs used by evaluation",
      "entrypoints": [
        {
          "path": "src/example/ground_truth.py",
          "symbol": "validate_ground_truth"
        }
      ],
      "references": ["docs/example-evaluation-contract.md"],
      "out_of_scope": ["Authorize publication", "Prove deployed runtime state"]
    }
  ]
}
```

### Validation bounds and safety

- `schema_version`: must be integer `1`.
- `component` (`1..128` chars), `role` (`1..64` chars), `capabilities` (`1..32` items, unique lowercase slug `id`).
- Per capability: `summary` (`1..240`), `responsibility` (`1..400`), `entrypoints` (`1..20`), `references` (`0..20`), `out_of_scope` (`0..10`, each `1..200`).
- All `path` values must be relative POSIX paths inside the scan root; absolute paths, `..`, backslashes, and symlinks escaping the root are rejected.
- Any invalid manifest fails that root scan cleanly with a content-free error and preserves the previous snapshot. A manifest over 256 KB is invalid in the same way (it is never skipped, so it cannot silently replace the stored capabilities with nothing). Removing the manifest file clears the root's capabilities.
- Paths keep their exact identity: a path with leading or trailing whitespace is rejected, never trimmed to a different file. Display text (`summary`, `responsibility`) is still trimmed.
- Referenced local files are checked strictly within the scan root for existence and optional SHA256 (when `<= 256 KB`), producing `observed_local_file`, `observed_local_file_over_size_limit`, `missing_file`, or `not_a_file`. Referenced file bodies are **never** stored or returned. Each referenced file is read at most once per scan, shared with the main scanner (a file the main scan already read, or reads later, is not opened or charged again), and the bytes read count once against the same 2 MB scan aggregate as the main scan; exceeding it fails the root scan and preserves the previous snapshot.
- Declared `symbol` values always report `symbol_status: "declared_only_not_resolved"`.

### Second source: Claude Code skill and agent frontmatter

Repositories that already describe their skills do not need a manifest. During `scan`, these
files (and only these) under the scan root are read:

| Pattern | Role | Component | `capability_id` |
|---|---|---|---|
| `skills/*/SKILL.md` | `skill` | scan root name | `name` |
| `plugins/*/skills/*/SKILL.md` | `skill` | the `<plugin>` directory name | `<plugin>:<name>` |
| `plugins/*/agents/*.md` | `agent` | the `<plugin>` directory name | `<plugin>:<name>` |
| `agents/*.md` | `agent` | scan root name | `name` |
| `.claude/skills/*/SKILL.md` | `skill` | scan root name | `name` |
| `.claude/agents/*.md` | `agent` | scan root name | `name` |
| `*/SKILL.md`, `*/*/SKILL.md`, `*/*/*/SKILL.md` (skill library, other paths) | `skill` | the top directory name | `<top directory>:<name>` |

The last row covers skill libraries: repositories that keep SKILL.md files where Claude Code does
not load them from, to copy them into projects or package them later. Such a skill gets
`load_status: outside_claude_code_load_paths` (every other skill or agent gets
`claude_code_load_path`), so an agent can tell a library copy from a skill in use. Hidden
directories and `node_modules`, `vendor`, `build`, `dist`, `site-packages` and `__pycache__` are
not libraries. Loaded paths are read first; library files share the same file limit after them.
`same_name_as` lists the other declarations with the same name, with `identical_frontmatter`
(`null` when the other is a plugin manifest or org-context manifest).

A plugin's skills and agents are scoped by the plugin directory, the way Claude Code names them
(`inspector:verifier`), so two plugins of one marketplace may each ship a `verifier`. Bare ids
(root, `.claude/`) still collide: the first by path is kept and the next is skipped as
`duplicate_capability_id`. An id an `org-context.manifest.json` declares always wins.

Only the YAML frontmatter block between the first two `---` lines is parsed (a bounded subset of
YAML, no dependency), and only three keys are kept: `name` (becomes `capability_id`, must match the
lowercase slug syntax `^[a-z0-9][a-z0-9._-]{0,63}$`), `description` (becomes `summary`, required,
`<= 1024` chars) and `when_to_use` (becomes `responsibility`, optional, `<= 1024` chars). Other keys
(`allowed-tools`, `model`, `metadata`, ...) are ignored. Values are whitespace-normalized to one line;
control characters and bidi controls are rejected, never truncated. Plain, single-quoted,
double-quoted and `|` / `>` block scalars are accepted; flow collections, anchors, tags and
indentation digits are not.

The skill body (everything after the closing `---`), its scripts and references are never decoded,
stored, hashed or returned. Each row's evidence has kind `skill_frontmatter`, method
`bounded_frontmatter_parser`, `content` NULL, and `sha256` over the bytes from the start of the file
through the closing delimiter line. The single entry point is the file itself with
`path_status: "observed_local_file_frontmatter_only"` and `file_sha256: null`.

Limits (per scan root, separate from the main scan's file and byte limits, so they never fail it):

- at most `16384` bytes read per file (one extra byte to detect overflow) and `200` frontmatter lines;
- at most `256` candidate paths collected (`truncated: true` beyond that) and `64` files read.

A file that cannot be used is skipped, never failing the root scan. Skips are recorded in
`scan_coverage.skill_frontmatter` (`candidates_found`, `indexed`, `skipped` listing at most 64
`{path, reason}` entries, `skipped_count`, `skipped_by_reason`, `truncated`, `limits`). Skip reasons:
`invalid_path`, `symlink` (any symlink on the path; the target is not opened), `not_a_file`,
`read_error`, `no_frontmatter`, `malformed_frontmatter`, `frontmatter_too_large`, `missing_name`,
`invalid_name`, `missing_description`, `invalid_field` (a control or bidi character), `field_too_long` (`description` or `when_to_use` over 1024 characters), `duplicate_capability_id` (a manifest
capability with that id wins; otherwise the lexically first path wins), `file_limit`.

An invalid `org-context.manifest.json` still fails the whole root scan, skills included.

### Third source: Claude Code plugin manifests

A plugin's behaviour can live entirely in hooks, MCP servers or commands, with no SKILL.md.
Each `plugin.json` the scan already reads (`.claude-plugin/plugin.json`,
`plugins/*/.claude-plugin/plugin.json`, `plugins/*/plugin.json`) with a `name` and a `description`
becomes one capability: `role: plugin`, component the plugin directory (or the scan root name),
`capability_id` the manifest `name` (bare: it is the namespace of the plugin's own skills, so plugin
`auditor` and its agent `auditor:auditor` do not collide), `summary` the description, and
`declaration_source: declared_plugin_manifest`. The checks are those of skill frontmatter: a slug
`name`, a description of at most 1024 characters with no control or bidi characters. A manifest
without them is skipped and counted in `coverage.plugin_manifests` (`missing_name`, `invalid_name`,
`missing_description`, `invalid_field`, `field_too_long`, `duplicate_capability_id`). `marketplace.json` stays
evidence only. Hooks, commands and server code are not read.

### Fourth source: browser extension manifests

A browser extension (Chrome, Edge, Firefox WebExtensions) describes itself in `manifest.json`. These
files are read in a separate bounded pass, like skill frontmatter: `manifest.json`,
`*/manifest.json`, `*/*/manifest.json` and `*/*/*/manifest.json`, skipping hidden directories and
`node_modules`, `vendor`, `build`, `dist`, `site-packages` and `__pycache__` (a built copy in `dist`
is not a second extension). A file is an extension manifest when it is a strict-JSON object with an
integer `manifest_version` of 2 or 3; any other `manifest.json` (a web app manifest, say) is counted
in `not_extension_manifests` and not listed.

An extension with a `name` and a `description` becomes one capability:

| Field | From |
|---|---|
| `role` | `browser-extension` |
| `component` | the directory holding `manifest.json` (the scan root name at the root) |
| `capability_id` | `name`, lowercased, each run of other characters than `a-z0-9._-` turned into `-` (`Example Lens` → `example-lens`); must then match the slug syntax |
| `summary` | `description` (at most 1024 characters) |
| `responsibility` | `Browser extension "<name>", Manifest V<n>.` and the declared `permissions`, `optional_permissions`, `host_permissions` and `content_scripts[].matches`, de-duplicated, cut to 1024 characters with `(+N more)` |
| `declaration_source` | `declared_extension_manifest` |

The permission lists are what the manifest declares, not what the browser granted or what the
extension does with them. Non-string permission entries (MV2 objects) are left out. Scripts,
`_locales` and every other file are not read; a `__MSG_...__` name or description is skipped as
`localized_text`. The entry point is `manifest.json` itself, `path_status: observed_local_file`
with its `file_sha256`; evidence kind `extension_manifest`, method `bounded_json_parser`, `content`
NULL.

Limits (separate from the main scan's): `65536` bytes per file, `256` candidates, `64` files read.
Skip reasons in `coverage.browser_extensions`: `invalid_path`, `symlink`, `not_a_file`,
`read_error`, `too_large`, `malformed_json` (including JSON with comments, which Chrome accepts),
`missing_name`, `invalid_name`, `localized_text`, `missing_description`, `invalid_field`, `field_too_long`,
`duplicate_capability_id` (a manifest or plugin id wins; extensions are read before skill
frontmatter, so they win over a skill of the same id), `file_limit`.

### Fifth source: Claude Code hooks

Hooks are behaviour with no SKILL.md. A separate bounded pass reads `.claude/settings.json`,
`hooks/hooks.json` and `plugins/*/hooks/hooks.json` (strict JSON, at most 64 KB, 32 files and 64
hooks per file). Each hook under `hooks.<Event>[].hooks[]` becomes one capability:

| Field | From |
|---|---|
| `role` | `hook` |
| `component` | the plugin directory, or the scan root name |
| `capability_id` | `hook.<event>.<last script name>` (the hook type when no script), `-2`, `-3` on repeats; `<plugin>:` before it in a plugin |
| `summary` | `Claude Code <Event> hook (matcher <m>): runs <script paths>` |
| `declaration_source` | `declared_hook_config` |

Script paths are the command's tokens ending in a script extension. One under
`$CLAUDE_PROJECT_DIR` or `${CLAUDE_PLUGIN_ROOT}` resolves against the root or plugin directory:
`observed_local_file_not_read` when it exists, `missing_file` when not. A bare one may be an
argument another script resolves: `declared_only_not_resolved` unless it exists. No script is
opened or run, and the rest of each command (arguments, inline values) is never stored. The
configuration file is the first entry point, with its SHA-256; evidence kind `hook_config`.

A file with no `hooks` key is counted in `files_without_hooks`. Skip reasons in `coverage.hooks`:
`invalid_path`, `symlink`, `not_a_file`, `read_error`, `too_large`, `malformed_json`,
`invalid_structure`, `hook_limit`, `file_limit`. Not read: `.claude/settings.local.json`
(personal) and hooks inline in `plugin.json`. A declared hook is not proof that it is enabled.

### MCP server configurations

Read from `.mcp.json`, `plugins/*/.mcp.json`, `.cursor/mcp.json` and `.vscode/mcp.json` (strict
JSON, at most 64 KB, 16 files and 64 servers per file). Each entry under `mcpServers` (or
`servers`, the VS Code key) becomes one capability:

| Field | From |
|---|---|
| `role` | `mcp-server` |
| `component` | the plugin directory, or the scan root name |
| `capability_id` | `mcp.<server name>`, `-2`, `-3` on repeats; `<plugin>:` before it in a plugin |
| `summary` | `MCP server <name> (<transport>: <program> <package> <script paths>)`, or `(<transport> at <host>)` |
| `declaration_source` | `declared_mcp_config` |

Stored per server: the transport (`type`, else `stdio` for a `command` and `http` for a `url`), the
command's program name without its directory, the package a launcher runs (`npx`, `pnpx`, `bunx`,
`uvx`, `pipx run`) and script paths (resolved as for hooks, never opened), both read only by each
launcher's known syntax, and the host of a URL. The package is the value of a package option
(`npx -p`/`--package`, `uvx --from`, `pipx run --spec`) or the first positional argument after
options known to take no value; the arguments walk stops at any other option, since its value may
follow, and the server is then marked `package not identified from known launcher syntax` in its
`responsibility` and counted in `launcher_package_not_identified`. A script path is the command
itself, or the first positional argument of an interpreter (`python`, `node`, `bun`, `tsx`, `sh`,
`bash`, `uv run`, `deno run`, `bun run`) after known flags; an argument with a script extension
elsewhere is not taken as one. `argument_rules` records the rules' version: `inventory_status`
recommends a rescan for a scan made with older rules, which could store an option's value in place
of the package or a script. Other arguments, `env`, `headers` and URL
paths, queries and credentials are never stored. The configuration file is the first entry point,
with its SHA-256; evidence kind `mcp_config`.

Coverage `coverage.mcp_servers`: `files_without_servers` (no `mcpServers` or `servers` key, or
none usable), `servers_not_indexed` (`invalid_server`: neither a `command` nor a `url`, bad
`args`, or a name with control characters; `server_limit`), and skip reasons `invalid_path`,
`symlink`, `not_a_file`, `read_error`, `too_large`, `malformed_json`, `invalid_structure`,
`file_limit`. Not read: `mcpServers` inline in `plugin.json`, and user or global configuration. A
configured server is not proof it is installed, enabled or reachable.

### Sixth source: what a project says it is

Most repositories declare no skill, plugin, hook or manifest; find_capabilities had nothing to
match for them. One capability per project, `role: project`, `capability_id: project-summary`,
`declaration_source: declared_project_summary`, evidence kind `project_summary`:

- Always: the `description` of a root `pyproject.toml` (`[project]`) or `package.json`, up to 300
  characters. It is declared metadata, like a plugin's description.
- Always: the package `name` of a root `pyproject.toml` or `package.json`, as
  `Package name (<path>): <name>` in `responsibility` (and as `summary` when nothing else is
  declared), so a project is found by its own name: a project named for what it does was not found
  by that word when its description did not repeat it.
- Only with `scan --index-readme-summary`: the README's top-level title (`summary`) and up to 600
  characters of its opening prose (`responsibility`). Headings, badges, images, HTML tags, tables,
  rules and code blocks are skipped; list items and blockquotes are kept. Default MCP sessions
  withhold README bodies (`--evidence-pages` opts in), so indexing this opening is the inventory
  builder's choice: once indexed, every session can read and match it.

It is the author's self-description, the weakest evidence find_capabilities carries: not a declared
interface and not verified. A declared capability of the same id wins. Coverage
`coverage.project_summary` reports `readme_opt_in`, the files read (`package_names_from` for names), the limits and `skipped`
(`no_text`, `duplicate_capability_id`).

### Seventh source: CI workflows and pipelines

A security scan or an evaluation gate often exists only in CI. One capability per GitHub Actions
workflow (`.github/workflows/*.yml`) or Azure pipeline (`azure-pipelines*.yml`) at the scanned
root, `role: ci-workflow`, `component: ci`, `capability_id: ci.<file name>`,
`declaration_source: declared_ci_workflow`, on the existing `workflow` evidence row.

`summary` is the workflow's `name:` (else the file name). `responsibility` lists, bounded: trigger
events (`on:`; Azure `trigger`, `pr`, `schedules`), job ids and names (Azure stage, job and
deployment names and `displayName`), step names (`name:`, `displayName:`), actions (`uses:
owner/repo`, without the ref), Azure tasks (`Name@N`), container images (`container:`, `services`
images, `docker://`, Azure `resources.containers` images, and the image of `docker run`/`docker
pull` read after known flags only), the program each command line starts, and local paths it
names that exist in the repository (also in `references`). A program is the first word of a
command, only when it is a plain name: a command starting with an assignment (`TOKEN=x tool`), a
variable or an expression is skipped whole, and shell builtins are left out. For `npx`, `uvx`,
`bunx`, `pnpx` and `pipx run` the package is added when the launcher's known syntax identifies it,
else counted in `program_target_not_identified`.

Never stored: command arguments (except those images, packages and existing paths), `env`,
`with`, `inputs` and `if` values, secrets, URLs. Nothing is run. GitHub runs only the repository
root's `.github/workflows`: when the scanned root is a subdirectory, its GitHub workflows say so in
`responsibility` and carry `active_on_github: false`. Coverage `coverage.ci_workflows`: `indexed`,
`limits`, `truncated` (per file and field), `program_target_not_identified`, `extraction_rules`.

## 3. MCP tool: `find_capabilities`

`find_capabilities(query?, role?, project_id?, offset?, limit?)`:
- `query` is required unless `role` is given; a role alone lists every declared capability of that role (`match_basis: role_only`). A query with no letters or digits is rejected, with or without a role.
- Deterministic case-insensitive token matching over `capability_id`, `component`, `role`, `summary`, `responsibility`, and entrypoint/reference paths and symbols.
- Executes within one SQLite read snapshot (`SAVEPOINT`), ordered deterministically by `project_id, capability_id` (`limit` `1..20`, default `20`).
- Returns `manifest_evidence` (manifest path and SHA256, distinct from referenced `file_sha256`), `git_root_relation` / `git_relative_prefix` (preserving monorepo subdirectory identity), `snapshot`, `out_of_scope`, and explicit no-match coverage limits.
- Each result has `declaration_source`: `capability_manifest`, `declared_skill_frontmatter`, `declared_plugin_manifest`, `declared_extension_manifest`, `declared_hook_config`, `declared_mcp_config`, `declared_project_summary` or `declared_ci_workflow`. Skill rows keep the same shape (`manifest_evidence` points at the SKILL.md path with kind `skill_frontmatter`) and carry `declaration_semantics` stating that the labels are the skill author's untrusted data and that the body was not read. Filter with `role: "skill"` or `role: "agent"`.
- Legacy SQLite databases without the `capabilities` table still open and return `results: []` with `unknowns: ["Legacy inventory has no capabilities table; rescan required"]`.

### Where a query matched

Every `find_capabilities` result carries `matched_fields` (any of `capability_id`,
`component`, `role`, `summary`, `responsibility`, `entrypoint_path`,
`entrypoint_symbol`, `reference_path`), `matched_by_token` and `match_basis`:
`declared_text` when every token is in the id, component, role, summary or
responsibility; `paths_and_symbols_only` when no token is; `mixed` otherwise;
`role_only`, with no `matched_fields`, when a role is given without query words. Which
capabilities match is unchanged (tokens are substrings of declared text, paths and
symbols); the report only shows why, so a path-only hit is not read as a statement
about what the capability does.

### Near misses

Every token must still match. When the full matches fit on one page (the first page, no
`has_more`), the answer adds:

- `partial_matches`: up to five capabilities whose declared text (id, component, role, summary,
  responsibility; never paths alone) has some of the tokens, each with `matched_tokens` and
  `missing_tokens`. They are ranked by tokens matched, then tokens in the id. `matched_by_initials`
  marks missing tokens the declaration has as initials (`pull request` against a declared `PR`) or
  spelled out (`pr` against `pull request`); they count for the rank, not as a match.
  `partial_semantics` says they are not matches.
- `uncovered_tokens`: query tokens no capability in scope contains anywhere, with
  `uncovered_semantics`.
