# Version constants and compatibility

## Centralised version definitions

All version-like constants live in `org_context/__init__.py`:

| Constant                   | Type | Current | Purpose                                |
|----------------------------|------|---------|----------------------------------------|
| `__version__`              | str  | 0.1.0   | Package version (PEP 440)              |
| `GRAPH_SCHEMA_VERSION`     | str  | 0.1     | Schema version in graph export output  |
| `DEPENDENCY_SCHEMA_VERSION`| int  | 1       | SQLite `user_version` after migration  |

## Compatibility policy

- **`__version__`**: follows semver. Breaking changes bump the major version.
- **`GRAPH_SCHEMA_VERSION`**: bumped when the graph export shape changes in a
  way that existing consumers cannot ignore.
- **`DEPENDENCY_SCHEMA_VERSION`**: an integer stored as `PRAGMA user_version`.
  `_migrate_dependency_specs` upgrades from 0 to the current version inside the
  scan transaction. If the stored version is higher than the running code
  supports, the scan raises `ValueError`.

## error_type in MCP catch-all (M-07)

The catch-all handler in `mcp_server.py` deliberately includes `error_type`
(the exception class name, e.g. `"RuntimeError"`) in the tool result. This is
intentional: it exposes only the class name, never the message or traceback,
and helps clients distinguish transient failures from bugs without leaking
repository content through error messages.
