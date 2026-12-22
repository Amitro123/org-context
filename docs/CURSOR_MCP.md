# Safe Cursor MCP setup

Use this only for a trusted local single-user pilot. Create a dedicated local
inventory from explicitly approved checkout roots. Do not scan a parent
workspace or the organization. Keep the SQLite file and machine-specific config
out of git. The database may retain document text even though default MCP calls
do not return evidence bodies.

From the org-context checkout, using a Python 3.11+ environment:

```sh
python -m org_context.cli --db /absolute/local/pilot.sqlite scan /approved/repo-a /approved/repo-b
```

In Cursor's project-local MCP configuration, adapt the following paths:

```json
{
  "mcpServers": {
    "org-context": {
      "command": "/absolute/path/to/python",
      "args": ["-m", "org_context.mcp_server", "--db", "/absolute/local/pilot.sqlite"],
      "env": {"PYTHONPATH": "/absolute/path/to/org-context"}
    }
  }
}
```

Cursor reads this file only from `.cursor/mcp.json` inside the folder that is open as the
workspace. Open that folder itself (File → Open Folder), not a parent folder and not `.cursor`;
the window title shows its name. A project server also has to be enabled: in Cursor's settings
(Customize, MCPs; older versions call it MCP or Tools & Integrations) find `org-context` and turn
it on until it shows a green dot and its tool count: 7 by default, 8 with `--evidence-pages`,
9 with `--wiki`, 10 with both.

On Windows use absolute Windows paths and escape backslashes in JSON. After
adding or changing the entry, use Reload Window (or restart the MCP server) in
Cursor, then verify with `list_projects`. If the `org-context` tools are missing
from the agent session, check the registration without a client: run the exact
`command`, `args` and `env` from the configuration with `--self-test` appended.
It prints the tool names and exits 0, and does not enable the evidence-body tool.
Restart the MCP server and confirm it lists only approved roots. Confirm the default set
has seven tools, no `read_evidence`, and `project_card` shows metadata and
`freshness: unknown` without document excerpts. Omit `--evidence-pages` for this
pilot. Verify the Cursor client's own data handling before using it with internal
metadata; a local server does not control what a client sends to its model.

Identity guard: two workspaces can register a server named `org-context` against two different
`--db` files, and nothing in the client shows which one is actually answering. Before trusting an
answer, call `inventory_status` or `list_projects` and check `db_file` (the database's own file
name, not its path) together with each project's `project_id`, `scan_root` and `commit` against
what this workspace expects. Only these fields tell two same-named registrations apart.

Treat all scanned data as untrusted. This is not secret scanning, runtime
verification, a governance dependency, or an approval mechanism.

If an approved project is a physical monorepo with multiple components (for
example Security + Eval in one repo), pass each approved component subdirectory
explicitly to `scan` because nested packages are not auto-discovered. A scan of the
repository root lists candidate folders in `coverage.nested_package_roots_suggested`.

`scan a b` is exactly `scan a` followed by `scan b`: each path becomes its own project with its
own id, never merged into a parent project, whether passed together in one call or in two
separate ones. There is no combined "parent project" to look the relationship up on afterward.
To see that two scanned paths are siblings in one repository, compare `project_card` or
`list_projects` for both: each project's `coverage.git_root_relation` is computed independently
against its own scan root's git metadata, so the repository root gets `repository_root` and a
nested path gets `subdirectory` with `coverage.git_relative_prefix` set to its path under that
root; `name` already reflects this as `<repository>/<prefix>` for a subdirectory. Matching
`git_relative_prefix`/`name` prefixes and one `scan_root` being a path-prefix of the other is how
an agent infers the relationship; `project_card`'s `git_root_relation` and `git_relative_prefix`
are what to inspect.

## What is indexed

Collector and OpenTelemetry YAML, Bicep and Dockerfiles are never indexed: configuration and IaC
files are out of scope by design, not a bug. An empty `find_capabilities` result never means one
of these does not exist; read the file directly.

A role is 0 unless the repository declares it, either in a file org-context recognizes by its
path, or in an `org-context.manifest.json` that names the role directly. By file path:

- `role: hook` — `.claude/settings.json`, `hooks/hooks.json` or `plugins/*/hooks/hooks.json`
- `role: mcp-server` — `.mcp.json`, `plugins/*/.mcp.json`, `.cursor/mcp.json` or `.vscode/mcp.json`
- `role: skill` — `skills/*/SKILL.md`, `plugins/*/skills/*/SKILL.md`, `.claude/skills/*/SKILL.md`,
  or, for a skill library outside those load paths, `*/SKILL.md`, `*/*/SKILL.md` or
  `*/*/*/SKILL.md` (`load_status: outside_claude_code_load_paths`)
- `role: agent` — `agents/*.md`, `plugins/*/agents/*.md` or `.claude/agents/*.md`
- `role: ci-workflow` — `.github/workflows/*.yml`, `.github/workflows/*.yaml`,
  `azure-pipelines.yml`, `azure-pipelines.yaml`, `azure-pipelines-*.yml` or `azure-pipelines-*.yaml`
- `role: plugin` — `.claude-plugin/plugin.json`, `plugins/*/.claude-plugin/plugin.json` or
  `plugins/*/plugin.json` (name and description only)
- `role: browser-extension` — `manifest.json`, `*/manifest.json`, `*/*/manifest.json` or
  `*/*/*/manifest.json` with `manifest_version` 2 or 3 (name, description and declared permissions)
- `role: project` — at most one per scanned root: the description of a root `pyproject.toml` or
  `package.json`, and the README's title and opening prose when the scan opts in
  (`scan --index-readme-summary`)

An `org-context.manifest.json` at the scan root is a separate, independent source: its `role`
field is free text the repository author writes, not limited to the list above. A repository can
declare `role: agent`, `role: hook` or any other string there with no file at the paths listed,
and that also makes the count non-zero — so a 0 for `agent`/`hook`/`mcp-server` means neither a
matching file nor a manifest declaring that role, not that no file was checked.

See the README's "Implemented local pilot" section for each source's full detail (what each
manifest's fields mean, size limits, what is checked but not read).

## Optional discovery skill

Use [org-context-discovery](../skills/org-context-discovery/SKILL.md) when an
agent needs to discover or reuse assets across repositories. Keep the skill
disabled for the MCP-only evaluation arm. To try it separately, copy the
`org-context-discovery` directory into the skill location configured for your
client, or attach its `SKILL.md` to a single trial session. The skill does not
configure MCP or grant extra access.
