# Version constants and compatibility

## Centralised version definitions

All version-like constants live in `org_context/__init__.py`:

| Constant                   | Type | Current | Purpose                                |
|----------------------------|------|---------|----------------------------------------|
| `__version__`              | str  | 0.1.0   | Package version (PEP 440)              |
| `GRAPH_SCHEMA_VERSION`     | str  | 0.1     | Schema version in graph export output  |
| `DEPENDENCY_SCHEMA_VERSION`| int  | 1       | SQLite `user_version` after migration  |

## Compatibility policy

- **`__version__`**: follows semver. While it is 0.x, a breaking change bumps the minor
  version (see "MCP tool contract" below); from 1.0, the major version.
- **`GRAPH_SCHEMA_VERSION`**: bumped when the graph export shape changes in a
  way that existing consumers cannot ignore.
- **`DEPENDENCY_SCHEMA_VERSION`**: an integer stored as `PRAGMA user_version`.
  `_migrate_dependency_specs` upgrades from 0 to the current version inside the
  scan transaction. If the stored version is higher than the running code
  supports, the scan raises `ValueError`.

## Other versioned formats

| What | Where | Current | Changes when |
|------|-------|---------|--------------|
| MCP protocol | `VERSION` in `mcp_server.py` | 2025-03-26 | the server adopts a newer MCP protocol revision |
| Project wiki graph | `schema_version` in `.org-context/graph.json` | org-context-wiki-graph/1 | the wiki graph's shape changes |
| Capability manifest | `schema_version` in `org-context.manifest.json` | 1 | the manifest format changes |

The `wiki_*` tables are created on demand and replaced per project on every rescan, so they carry
no version of their own and did not change `PRAGMA user_version`.

## MCP tool contract

Agents depend on the tool names and input schemas the server lists, and on the fields its results
carry. `tests/test_mcp_contract.py` pins every tool's name and `inputSchema` (default and opt-in
tools alike) against `tests/fixtures/mcp_tool_contract.json`, so any change fails CI until the file
is regenerated on purpose. Whoever regenerates it classifies the change in `CHANGELOG.md`:

- **Additive** (no consumer has to change): a new tool, especially behind a flag; a new optional
  input; a looser bound on an input; a new field in a result; a new value of a result field that
  documented consumers already treat as open (`empty_result.detail`, coverage reasons).
- **Breaking** (a consumer may fail or misread): removing or renaming a tool, an input or a result
  field; a tighter bound on an input (a smaller `limit` maximum); a new required input; a changed
  type or meaning of a field; a changed identifier format (as `capability_id` became
  `<plugin>:<name>` for a plugin's skills and agents); a tool moving from the default set to a flag.

While the package is 0.x, a breaking change bumps the minor version at the next release and is
listed under a "Breaking" heading in `CHANGELOG.md`, with what a consumer must do (usually: rescan,
or read a renamed field). Where it costs little, the old field stays alongside the new one for one
minor release. Opt-in tools are only ever appended after the default set
(`test_default_tool_set_is_a_prefix_of_the_full_one`).

## Concurrent access to one inventory

Measured with one or two processes rescanning a root in a loop and three processes reading through
the MCP session at the same time, about 20 s per run:

- Readers never failed and never saw a mix of two scans: one `project_card` reads one snapshot.
- A scan takes the write lock when its transaction starts (`BEGIN IMMEDIATE`), so a second scan of
  the same inventory waits for the first (up to the 5 s busy timeout) instead of failing. Before this,
  two concurrent scans deadlocked on the lock upgrade and about one in seven failed with
  "database is locked" (always rolled back whole). `tests/test_concurrent_scans.py` covers it.
- Not covered: a single scan transaction longer than the busy timeout, network file systems, and
  a reader holding a snapshot open across many calls.

## error_type in MCP catch-all (M-07)

The catch-all handler in `mcp_server.py` deliberately includes `error_type`
(the exception class name, e.g. `"RuntimeError"`) in the tool result. This is
intentional: it exposes only the class name, never the message or traceback,
and helps clients distinguish transient failures from bugs without leaking
repository content through error messages.
