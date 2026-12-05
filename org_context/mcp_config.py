"""MCP servers a repository configures: `.mcp.json`, plugin `.mcp.json`, Cursor and VS Code files.

A configured server is a capability the repository connects its agents to. Only the structure is
read: the server name, its transport, the command's program name, the package a launcher such as
npx or uvx runs, script paths in the arguments, and the host of a URL. Other arguments, `env`,
`headers` and URL paths or queries (where tokens live) are never stored; scripts are checked for
existence, not opened. Like hooks: an unusable file is skipped with a reason, an unusable server
entry is counted, and the scan never fails on them.
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
from collections import Counter
from typing import Any
from urllib.parse import urlsplit

from . import hook_config
from . import skill_frontmatter as sf
from .validation import validate_relpath

PATTERNS = (".mcp.json", "plugins/*/.mcp.json", ".cursor/mcp.json", ".vscode/mcp.json")
ROLE = "mcp-server"
DECLARATION_SOURCE = "declared_mcp_config"
EVIDENCE_KIND = "mcp_config"
EVIDENCE_METHOD = "bounded_json_parser"
MAX_BYTES = 65536
MAX_FILES = 16
MAX_SERVERS_PER_FILE = 64
MAX_SKIPPED_LISTED = 64
SKIP_REASONS = (
    "invalid_path",
    "symlink",
    "not_a_file",
    "read_error",
    "too_large",
    "malformed_json",
    "invalid_structure",
    "file_limit",
)
# Counted per server entry, never listed with its text.
SERVER_SKIP_REASONS = ("invalid_server", "server_limit")
TRANSPORTS = ("stdio", "http", "sse", "streamable-http")
LAUNCHERS = ("npx", "uvx", "pipx", "bunx", "pnpx")
_SLUG_GAP = re.compile(r"[^a-z0-9._-]+")
_PACKAGE = re.compile(r"^@?[A-Za-z0-9][A-Za-z0-9._/@-]{0,200}$")


class _Skip(ValueError):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _program(command):
    """The program a command runs, without its directory: ``python``, ``npx``."""
    name = command.replace("\\", "/").rsplit("/", 1)[-1]
    return name if re.fullmatch(r"[A-Za-z0-9._+-]{1,64}", name) else None


# Argument rules version, recorded in coverage: scans before rules 2 took the first non-option
# argument as the package and any argument with a script extension as a script, so the value of
# an option (--registry <url>, --token <x>.py) could be stored. inventory_status asks for a rescan.
ARGUMENT_RULES = 2
# Options known to take no value, per launcher or interpreter. Any other option may consume the
# next argument, so the walk stops there and nothing after it is stored.
_FLAGS = {
    "npx": {
        "-y",
        "--yes",
        "-q",
        "--quiet",
        "--no",
        "--no-install",
        "--ignore-existing",
    },
    "uvx": {
        "-q",
        "--quiet",
        "--offline",
        "--no-cache",
        "--isolated",
        "--refresh",
        "-n",
    },
    "bunx": {"-b", "--bun", "--silent"},
    "pipx": {"-q", "--quiet", "--no-cache", "--system-site-packages"},
    "python": {"-u", "-B", "-O", "-OO", "-I", "-E", "-s", "-S", "-q"},
    "node": {"--enable-source-maps", "--no-warnings", "--experimental-strip-types"},
    "shell": {"-e", "-x", "-u", "-eu", "-ex", "-l"},
    "uv": {"-q", "--quiet", "--frozen", "--locked", "--isolated", "--no-project"},
}
_FLAGS["pnpx"] = _FLAGS["npx"]
# Options whose value is the package itself.
_PACKAGE_OPTIONS = {
    "npx": {"-p", "--package"},
    "pnpx": {"-p", "--package"},
    "uvx": {"--from"},
    "pipx": {"--spec"},
}
_INTERPRETERS = {
    "node": "node",
    "bun": "node",
    "tsx": "node",
    "ts-node": "node",
    "bash": "shell",
    "sh": "shell",
    "zsh": "shell",
}


def _positional(args, flags, value_options=frozenset()):
    """(first positional argument, value of a package option), walking only known options.

    Returns (None, None) at the first option whose arity is unknown: its value may be the next
    argument, so neither it nor anything after it is taken.
    """
    i = 0
    while i < len(args):
        arg = args[i]
        if not arg.startswith("-") or arg == "-":
            return arg, None
        name, eq, value = arg.partition("=")
        if name in value_options:
            if eq:
                return None, value
            return None, (args[i + 1] if i + 1 < len(args) else None)
        if arg in flags:
            i += 1
            continue
        return None, None
    return None, None


def _package(program, args):
    """The package a launcher runs, when its syntax identifies it; else None."""
    if program not in LAUNCHERS:
        return None
    if program == "pipx":
        if not args or args[0] != "run":
            return None
        args = args[1:]
    positional, named = _positional(
        args, _FLAGS[program], frozenset(_PACKAGE_OPTIONS.get(program, ()))
    )
    package = named if named is not None else positional
    return package if package and _PACKAGE.fullmatch(package) else None


def _script(program, command, args):
    """The script a command runs: the command itself, or an interpreter's script argument."""
    own = hook_config._scripts(shlex.quote(command))
    if own:
        return own[0]
    if program is None:
        return None
    kind = "python" if re.fullmatch(r"python[0-9.]*", program) else None
    kind = kind or _INTERPRETERS.get(program)
    if program == "uv" and args[:1] == ["run"]:
        kind, args = "uv", args[1:]
    elif program in ("deno", "bun") and args[:1] == ["run"]:
        kind, args = "node", args[1:]
    if kind is None:
        return None
    positional, _ = _positional(args, _FLAGS[kind])
    if positional is None:
        return None
    found = hook_config._scripts(shlex.quote(positional))
    return found[0] if found else None


def _host(url):
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    return host if host and re.fullmatch(r"[a-z0-9.-]{1,253}", host) else None


def _server(name, entry, base, root):
    """One server's stored structure, or None when the entry cannot be read as a server."""
    if not isinstance(entry, dict):
        return None
    try:
        label = hook_config._clean(name, 80)
    except hook_config._Skip:
        return None
    if not label:
        return None
    declared = entry.get("type", entry.get("transport"))
    command, url = entry.get("command"), entry.get("url")
    args = entry.get("args", [])
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        return None
    if isinstance(command, str) and command.strip():
        transport = declared if declared in TRANSPORTS else "stdio"
        program = _program(command)
        script = _script(program, command, args)
        package = _package(program, args)
        return {
            "name": label,
            "transport": transport,
            "program": program,
            "package": package,
            "host": None,
            "scripts": (
                [hook_config._resolve(script[0], script[1], base, root)]
                if script
                else []
            ),
            # A launcher whose package could not be identified from known syntax.
            "package_not_identified": program in LAUNCHERS and package is None,
        }
    if isinstance(url, str) and url.strip():
        transport = declared if declared in TRANSPORTS else "http"
        return {
            "name": label,
            "transport": transport,
            "program": None,
            "package": None,
            "host": _host(url),
            "scripts": [],
            "package_not_identified": False,
        }
    return None


def parse(data, base, root, notes):
    """Servers declared in one file; unusable entries are counted in ``notes``."""
    if len(data) > MAX_BYTES:
        raise _Skip("too_large")
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise _Skip("malformed_json") from None
    if not isinstance(doc, dict):
        raise _Skip("invalid_structure")
    servers = doc.get("mcpServers", doc.get("servers"))
    if servers is None:
        return []
    if not isinstance(servers, dict):
        raise _Skip("invalid_structure")
    found = []
    for index, (name, entry) in enumerate(servers.items()):
        if index >= MAX_SERVERS_PER_FILE:
            notes["server_limit"] += len(servers) - index
            break
        server = _server(name, entry, base, root)
        if server is None:
            notes["invalid_server"] += 1
        else:
            found.append(server)
    return found


def _component_and_base(root, rel):
    parts = rel.split("/")
    if parts[0] == "plugins":
        return parts[1], f"plugins/{parts[1]}"
    return root.name, ""


def _name(server, taken):
    stem = _SLUG_GAP.sub("-", server["name"].lower()).strip("-._")[:60] or "server"
    base = f"mcp.{stem}"
    name, n = base, 2
    while name in taken:
        name, n = f"{base}-{n}", n + 1
    return name


def _runs(server):
    if server["host"]:
        return f"{server['transport']} at {server['host']}"
    if server["transport"] in ("http", "sse", "streamable-http"):
        return server["transport"]
    what = [server["program"] or "a command"]
    if server["package"]:
        what.append(server["package"])
    what += [s["path"] for s in server["scripts"]]
    return f"{server['transport']}: " + " ".join(what)


def collect(root, taken_ids, is_safe):
    """MCP server declarations under ``root``. Returns (declarations, coverage)."""
    candidates = sorted(
        {
            p.relative_to(root).as_posix(): p
            for pat in PATTERNS
            for p in root.glob(pat)
        }.items()
    )
    taken = set(taken_ids)
    decls: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    skipped = []
    notes: Counter[str] = Counter()
    unidentified = 0
    without_servers = 0
    for index, (rel, path) in enumerate(candidates):
        try:
            if index >= MAX_FILES:
                raise _Skip("file_limit")
            try:
                validate_relpath(rel, "MCP config path", ValueError)
            except ValueError:
                raise _Skip("invalid_path") from None
            try:
                if not is_safe(root, path):
                    raise _Skip("symlink")
                if not path.is_file():
                    raise _Skip("not_a_file")
                data = sf.read_prefix(root, rel, MAX_BYTES)
            except sf.FrontmatterError as exc:
                raise _Skip(exc.reason) from None
            except OSError:
                raise _Skip("read_error") from None
            component, base = _component_and_base(root, rel)
            servers = parse(data, base, root, notes)
        except _Skip as exc:
            skipped.append({"path": rel, "reason": exc.reason})
            continue
        if not servers:
            without_servers += 1
            continue
        sha = hashlib.sha256(data).hexdigest()
        files.append({"path": rel, "sha256": sha, "servers": len(servers)})
        prefix = f"{component}:" if base else ""
        for server in servers:
            cap_id = prefix + _name(
                server, {t[len(prefix) :] for t in taken if t.startswith(prefix)}
            )
            taken.add(cap_id)
            facts = [f"transport {server['transport']}"]
            if server["program"]:
                facts.append(f"program {server['program']}")
            if server["package"]:
                facts.append(f"package {server['package']}")
            if server["package_not_identified"]:
                facts.append("package not identified from known launcher syntax")
                unidentified += 1
            if server["host"]:
                facts.append(f"host {server['host']}")
            decls.append(
                {
                    "path": rel,
                    "sha256": sha,
                    "component": component,
                    "role": ROLE,
                    "capability_id": cap_id,
                    "summary": f"MCP server {server['name']} ({_runs(server)})",
                    "responsibility": (
                        f"Configured in {rel}; "
                        + ", ".join(facts)
                        + ". Other arguments, env, headers and URL paths are not stored; "
                        "not proof the server is installed, enabled or reachable."
                    ),
                    "scripts": server["scripts"],
                }
            )
    coverage = {
        "semantics": DECLARATION_SOURCE
        + "; name, transport, program, launcher package, script paths and URL host of each "
        "configured server; other arguments, env and headers not stored, scripts not read",
        "patterns_checked": list(PATTERNS),
        "not_read": [
            "mcpServers inline in plugin.json",
            "user and global MCP configuration",
        ],
        "limits": {
            "max_bytes": MAX_BYTES,
            "max_files": MAX_FILES,
            "max_servers_per_file": MAX_SERVERS_PER_FILE,
        },
        "candidates_found": len(candidates),
        "files_indexed": files,
        "indexed": len(decls),
        "files_without_servers": without_servers,
        "servers_not_indexed": dict(sorted(notes.items())),
        "argument_rules": ARGUMENT_RULES,
        "launcher_package_not_identified": unidentified,
        "skipped": skipped[:MAX_SKIPPED_LISTED],
        "skipped_count": len(skipped),
    }
    return decls, coverage
