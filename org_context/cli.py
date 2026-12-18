"""Bounded local repository inventory; source content is untrusted data."""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import tomllib
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import (
    DEPENDENCY_SCHEMA_VERSION,
    GRAPH_SCHEMA_VERSION,
    ci_surface,
    extension_manifest,
    hook_config,
    mcp_config,
    project_summary,
    readme_refs,
    safe_io,
    skill_frontmatter,
    wiki_audit,
    wiki_fix,
    wiki_fs,
    wiki_hook,
    wiki_ingest,
)
from .capabilities import MANIFEST_FILENAME, parse_capability_manifest
from .ci_installs import NPM_NAME, SPEC, ci_install_declarations, normalize
from .coverage_hints import nested_package_roots, path_mentions
from .discovery import dependency_where
from .inventory_status import rescan_reasons
from .limits import MAX_CONTENT_BYTES as MAX_BYTES
from .validation import validate_relpath
from .workflow_refs import pipeline_metadata

ALLOWED = (
    "README",
    "README.md",
    "README.rst",
    "README.txt",
    "pyproject.toml",
    "requirements.txt",
    "package.json",
    "CLAUDE.md",
    "CODEOWNERS",
    ".github/CODEOWNERS",
    "docs/CODEOWNERS",
    ".claude-plugin/plugin.json",
    ".claude-plugin/marketplace.json",
    MANIFEST_FILENAME,
)
PIPELINE_PATTERNS = (
    "azure-pipelines.yml",
    "azure-pipelines.yaml",
    "azure-pipelines-*.yml",
    "azure-pipelines-*.yaml",
)
PATTERNS = (
    "requirements-*.txt",
    ".github/workflows/*.yml",
    ".github/workflows/*.yaml",
    "plugins/*/.claude-plugin/plugin.json",
    "plugins/*/plugin.json",
    *PIPELINE_PATTERNS,
)
UNSUPPORTED = (
    "lockfiles",
    "nested package discovery",
    "workspace member discovery",
    "full YAML semantics",
    "CODEOWNERS matching semantics",
    "OpenAPI/IaC analysis",
    "requirements include expansion",
    "environment-marker evaluation",
    "dependency-group include expansion",
    "CI script execution and indirect installs",
)
MAX_FILES = 128
# One definition: connect() creates it for new databases, scan() for legacy ones.
CAPABILITIES_DDL = (
    "CREATE TABLE IF NOT EXISTS capabilities(project_id TEXT REFERENCES projects(id),"
    "component TEXT NOT NULL,role TEXT NOT NULL,capability_id TEXT NOT NULL,"
    "summary TEXT NOT NULL,responsibility TEXT NOT NULL,payload TEXT NOT NULL,"
    "evidence_id TEXT REFERENCES evidence(id),PRIMARY KEY(project_id,capability_id))"
)
SCAN_TOTAL_BYTES = 2_000_000
MAX_MANIFEST_TEXT = 1024
MAX_PLUGIN_NAMES = 200


class SourceFormatError(ValueError):
    """Safe, content-free error raised for malformed source declarations."""


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def connect(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    existing = {
        r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    db.executescript("""
    CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY,name TEXT,root TEXT UNIQUE,commit_sha TEXT,scanned_at TEXT);
    CREATE TABLE IF NOT EXISTS evidence(id TEXT PRIMARY KEY,project_id TEXT REFERENCES projects(id),path TEXT,sha256 TEXT,kind TEXT,method TEXT,content TEXT);
    CREATE TABLE IF NOT EXISTS dependencies(project_id TEXT REFERENCES projects(id),ecosystem TEXT,name TEXT,specification TEXT,scope TEXT,evidence_id TEXT REFERENCES evidence(id),UNIQUE(project_id,ecosystem,name,scope,evidence_id,specification));
    CREATE TABLE IF NOT EXISTS scan_coverage(project_id TEXT PRIMARY KEY REFERENCES projects(id),payload TEXT NOT NULL);
    """)
    if not existing:
        db.execute(CAPABILITIES_DDL)
    return db


def connect_readonly(path):
    """Open an existing inventory without creating or writing anything."""
    try:
        resolved = Path(path).expanduser().resolve(strict=True)
    except OSError:
        raise ValueError(
            "Inventory database not found: "
            + str(path)
            + " (run scan first or check --db)"
        ) from None
    if not resolved.is_file():
        raise ValueError("Inventory database is not a file: " + str(path))
    db = sqlite3.connect(resolved.as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    return db


def _migrate_dependency_specs(db):
    """Upgrade only the known legacy constraint, inside the scan transaction."""
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version > DEPENDENCY_SCHEMA_VERSION:
        raise ValueError("Unsupported inventory schema version")
    old_key = ("project_id", "ecosystem", "name", "scope", "evidence_id")
    new_key = old_key + ("specification",)
    indexes = db.execute("PRAGMA index_list(dependencies)").fetchall()
    keys = {
        tuple(
            r[0]
            for r in db.execute(
                "SELECT name FROM pragma_index_info(?) ORDER BY seqno", (idx[1],)
            )
        )
        for idx in indexes
        if idx[2]
    }
    if new_key not in keys or old_key in keys:
        columns = tuple(r[1] for r in db.execute("PRAGMA table_info(dependencies)"))
        if (
            keys != {old_key}
            or len(indexes) != 1
            or columns
            != (
                "project_id",
                "ecosystem",
                "name",
                "specification",
                "scope",
                "evidence_id",
            )
        ):
            raise ValueError("Unsupported dependency schema; scan into a new database")
        db.execute("""CREATE TABLE dependencies_spec_upgrade(
          project_id TEXT REFERENCES projects(id),ecosystem TEXT,name TEXT,specification TEXT,
          scope TEXT,evidence_id TEXT REFERENCES evidence(id),
          UNIQUE(project_id,ecosystem,name,scope,evidence_id,specification))""")
        db.execute(
            "INSERT INTO dependencies_spec_upgrade SELECT project_id,ecosystem,name,specification,scope,evidence_id FROM dependencies"
        )
        db.execute("DROP TABLE dependencies")
        db.execute("ALTER TABLE dependencies_spec_upgrade RENAME TO dependencies")
    db.execute(f"PRAGMA user_version={DEPENDENCY_SCHEMA_VERSION}")


def workflow_actions(text, notes):
    """Lexically list `uses:` values; unparsed values are counted, never stored."""
    actions = []
    # A block key: `uses:`, `"uses":` or `'uses' :`, as YAML allows.
    for match in re.finditer(
        r"""^\s*-?\s*(["']?)uses\1[ \t]*:[ \t]*(.*)$""", text, re.MULTILINE
    ):
        value = re.sub(r"\s+#.*$", "", match[2]).strip()
        quoted = re.fullmatch(r'(["\'])(.*)\1', value)
        if quoted:
            value = quoted[2].strip()
        if re.fullmatch(r"[A-Za-z0-9_./@-]+", value):
            actions.append(value)
        elif "${{" in value:
            notes["dynamic_action_reference"] += 1
        else:
            notes["unsupported_expression"] += 1
    # A flow mapping (`- {uses: x@v4}`) is not read; its `uses` key is counted, never lost.
    flow = len(re.findall(r"""[{,][ \t]*(["']?)uses\1[ \t]*:""", text))
    if flow:
        notes["unsupported_expression"] += flow
    return actions


def _git_env():
    """Environment for the two fixed git calls: no inherited GIT_DIR/GIT_WORK_TREE/GIT_CONFIG_* and no system config."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    return env


def commit(root):
    try:
        r = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--verify", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
            env=_git_env(),
        )
        value = r.stdout.strip()
        return value if re.fullmatch(r"[0-9a-f]{40,64}", value) else None
    except (OSError, subprocess.SubprocessError):
        return None


def git_root_info(root):
    try:
        r = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--show-prefix"],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
            env=_git_env(),
        )
        raw = r.stdout
        if raw.endswith("\r\n"):
            raw = raw[:-2]
        elif raw.endswith("\n"):
            raw = raw[:-1]
        if raw == "":
            return {"git_root_relation": "repository_root", "git_relative_prefix": ""}
        prefix = raw.removesuffix("/")
        if (
            prefix
            and len(prefix) <= 256
            and ".." not in prefix.split("/")
            and all(ord(c) >= 32 for c in prefix)
        ):
            return {"git_root_relation": "subdirectory", "git_relative_prefix": prefix}
        return {"git_root_relation": "subdirectory", "git_relative_prefix": None}
    except (OSError, subprocess.SubprocessError):
        return {"git_root_relation": "not_git_or_unknown", "git_relative_prefix": None}


def project_name(root, git_info):
    """The scan root's name; for a subdirectory of a git repository, `<repository>/<prefix>`.

    A nested root named only by its folder ("scripts", "api") is ambiguous across an
    organization; the repository folder name in front of the prefix says where it lives.
    """
    prefix = git_info.get("git_relative_prefix")
    if git_info.get("git_root_relation") != "subdirectory" or not prefix:
        return root.name
    depth = len(prefix.split("/"))
    if depth >= len(root.parts):
        return root.name
    return f"{root.parents[depth - 1].name}/{prefix}"


def spec_item(raw, scope, notes, *, blank_is_entry=False):
    """One requirement as a row, or None with the reason counted in ``notes``.

    A requirements.txt line has its comments stripped and may be blank; a pyproject list entry
    is a declaration either way, so a blank or comment-like one (``blank_is_entry``) is counted.
    """
    if not isinstance(raw, str):
        raise SourceFormatError("dependency entry is not text")
    value = raw.strip()
    if not value or value.startswith("#"):
        if blank_is_entry or value:
            notes["unsupported_expression"] += 1
        return None
    if value.startswith("-"):
        notes["directive"] += 1
        return None
    if any(x in value for x in ("://", "@", "/", "\\")):
        notes["direct_reference"] += 1
        return None
    if ";" in value:
        notes["environment_marker"] += 1
        return None
    m = SPEC.fullmatch(value)
    if not m:
        notes["unsupported_expression"] += 1
        return None
    return ("python", normalize(m[1]), (m[2] or "").strip(), scope)


_HASH_OPTION = re.compile(r"\s+--hash[=\s]\S+")


def _logical_requirement_lines(text):
    """Requirement lines as pip reads them: comments dropped, backslash continuations joined.

    A pip-compile --generate-hashes file writes ``name==1.0 \\`` and then ``--hash=...`` lines;
    read line by line, the package looked like a path (``\\``) and its hashes like directives,
    so every dependency of a hash-locked file was dropped with the wrong reason. Per-requirement
    ``--hash`` options are integrity data, not part of the specifier, and are removed.
    """
    pending = ""
    for line in text.splitlines():
        line = re.sub(r"(^|\s)#.*$", "", line)
        if line.rstrip().endswith("\\"):
            pending += line.rstrip()[:-1] + " "
            continue
        logical, pending = pending + line, ""
        yield _HASH_OPTION.sub("", logical)
    if pending:
        yield _HASH_OPTION.sub("", pending)


def _cap_priority(name):
    """Discovery-cap order: 0 is kept first, 2 is dropped first."""
    if name in ALLOWED or is_requirements(name):
        return 0
    if name.startswith(".github/workflows/") or (
        "/" not in name and name.startswith("azure-pipelines")
    ):
        return 2
    return 1


def is_requirements(name):
    return name == "requirements.txt" or (
        name.startswith("requirements-") and name.endswith(".txt") and "/" not in name
    )


def require_table(value, label):
    if not isinstance(value, dict):
        raise SourceFormatError(label + " must be a table/object")
    return value


def require_list(value, label):
    if not isinstance(value, list):
        raise SourceFormatError(label + " must be a list")
    return value


def parse_with_notes(
    name: str, text: str
) -> tuple[list[tuple[str, str, str, str]], Counter[str], list[dict[str, str]]]:
    notes: Counter[str] = Counter()
    structures: list[dict[str, str]] = []
    result: list[tuple[str, str, str, str]] = []
    if is_requirements(name):
        scope = (
            "runtime"
            if name == "requirements.txt"
            else "requirements:" + name[len("requirements-") : -4]
        )
        for line in _logical_requirement_lines(text):
            item = spec_item(line, scope, notes)
            if item:
                result.append(item)
    elif name == "pyproject.toml":
        doc = tomllib.loads(text)
        project = require_table(doc.get("project", {}), "project")
        for raw in require_list(
            project.get("dependencies", []), "project.dependencies"
        ):
            item = spec_item(raw, "runtime", notes, blank_is_entry=True)
            if item:
                result.append(item)
        for group, items in require_table(
            project.get("optional-dependencies", {}), "optional-dependencies"
        ).items():
            for raw in require_list(items, "optional dependency group"):
                item = spec_item(raw, "optional:" + group, notes, blank_is_entry=True)
                if item:
                    result.append(item)
        for group, items in sorted(
            require_table(doc.get("dependency-groups", {}), "dependency-groups").items()
        ):
            scope = "group:" + normalize(group)
            for raw in require_list(items, "dependency group"):
                if isinstance(raw, dict):
                    if set(raw) == {"include-group"}:
                        structures.append(
                            {
                                "structure": "dependency-group include",
                                "group": normalize(group),
                                "reason": "include-group entries are not expanded",
                            }
                        )
                    else:
                        notes["unsupported_expression"] += 1
                    continue
                item = spec_item(raw, scope, notes, blank_is_entry=True)
                if item:
                    result.append(item)
        dynamic = project.get("dynamic", [])
        for field in ("dependencies", "optional-dependencies"):
            if isinstance(dynamic, list) and field in dynamic:
                structures.append(
                    {
                        "structure": "dynamic " + field,
                        "reason": "declared by the build backend at build time, not extracted",
                    }
                )
        tool = doc.get("tool", {})
        if isinstance(tool, dict):
            if isinstance(tool.get("poetry"), dict):
                structures.append(
                    {
                        "structure": "tool.poetry",
                        "reason": "Poetry-specific dependency tables are not extracted",
                    }
                )
            uv = tool.get("uv")
            if isinstance(uv, dict) and "workspace" in uv:
                structures.append(
                    {
                        "structure": "uv workspace",
                        "reason": "workspace members are not discovered",
                    }
                )
    elif name == "package.json":
        doc = json.loads(text)
        if not isinstance(doc, dict):
            raise SourceFormatError("package.json must be an object")
        for scope in (
            "dependencies",
            "devDependencies",
            "peerDependencies",
            "optionalDependencies",
        ):
            for package, spec in require_table(doc.get(scope, {}), scope).items():
                if (
                    isinstance(spec, str)
                    and NPM_NAME.fullmatch(package)
                    and re.fullmatch(r"[A-Za-z0-9.*^~<>=|+ -]{0,160}", spec)
                ):
                    result.append(("npm", package.lower(), spec, scope))
                elif isinstance(spec, str) and (
                    "://" in spec
                    or spec.startswith(
                        ("file:", "link:", "git", "github:", "workspace:")
                    )
                ):
                    notes["direct_reference"] += 1
                else:
                    notes["unsupported_expression"] += 1
        structures.extend(_npm_install_scripts(doc.get("scripts")))
        if "workspaces" in doc:
            structures.append(
                {
                    "structure": "npm workspaces",
                    "reason": "workspace members are not discovered",
                }
            )
    elif name.startswith(".github/workflows/") and name.endswith((".yml", ".yaml")):
        result.extend(
            ci_install_declarations(text, "github", "ci-install:" + name, notes)
        )
    elif (
        "/" not in name
        and name.startswith("azure-pipelines")
        and name.endswith((".yml", ".yaml"))
    ):
        result.extend(
            ci_install_declarations(text, "azure", "ci-install:" + name, notes)
        )
    return result, notes, structures


# Scripts npm runs by itself when the package is installed (as a dependency, from git, or with a
# bare `npm install` in its directory). Their presence is reported; their commands are never stored,
# since they hold URLs and tokens as often as build steps.
NPM_INSTALL_SCRIPTS = ("preinstall", "install", "postinstall", "prepare")


def _npm_install_scripts(scripts):
    if scripts is None:
        return []
    if not isinstance(scripts, dict):
        return [
            {
                "structure": "npm scripts",
                "reason": "not an object; install-time scripts could not be checked",
            }
        ]
    return [
        {
            "structure": "npm install script: " + key,
            "reason": "runs on install; its command is not stored or analysed",
        }
        for key in NPM_INSTALL_SCRIPTS
        if key in scripts
    ]


def parse(name, text):
    return parse_with_notes(name, text)[0]


PYTHON_PACKAGE_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,98}[A-Za-z0-9])?")


def declared_package_name(name, text):
    """The package a root pyproject.toml or package.json says this project is, or None."""
    if name == "pyproject.toml":
        project = tomllib.loads(text).get("project")
        value = project.get("name") if isinstance(project, dict) else None
        if isinstance(value, str) and PYTHON_PACKAGE_NAME.fullmatch(value):
            return {"ecosystem": "python", "name": normalize(value), "path": name}
    elif name == "package.json":
        doc = json.loads(text)
        value = doc.get("name") if isinstance(doc, dict) else None
        if isinstance(value, str) and len(value) <= 214 and NPM_NAME.fullmatch(value):
            return {"ecosystem": "npm", "name": value.lower(), "path": name}
    return None


def safe(root, path):
    relative = path.relative_to(root)
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            return False
    return path.resolve().is_relative_to(root)


def _plugin_capabilities(root, pid, pending, caps):
    """One capability per Claude Code plugin manifest with a name and description.

    Runs after every org-context.manifest.json capability is known, so an explicit manifest ID
    always wins a collision, whatever the path order. Appends to ``caps``; returns coverage.
    """
    taken = {c[3] for c in caps}
    skipped = []
    indexed = 0
    for rel, doc, eid, sha in sorted(pending, key=lambda item: item[0]):
        try:
            decl = skill_frontmatter.plugin_declaration(root, rel, doc)
            if decl["capability_id"] in taken:
                raise skill_frontmatter.FrontmatterError("duplicate_capability_id")
        except skill_frontmatter.FrontmatterError as exc:
            skipped.append({"path": rel, "reason": exc.reason})
            continue
        taken.add(decl["capability_id"])
        indexed += 1
        payload = {
            "source": skill_frontmatter.PLUGIN_DECLARATION_SOURCE,
            "entrypoints": [
                {
                    "path": rel,
                    "path_status": "observed_local_file",
                    "file_sha256": sha,
                    "symbol": None,
                    "symbol_status": None,
                }
            ],
            "references": [],
            "out_of_scope": [],
        }
        caps.append(
            (
                pid,
                decl["component"],
                decl["role"],
                decl["capability_id"],
                decl["summary"],
                decl["responsibility"],
                json.dumps(payload, ensure_ascii=True),
                eid,
            )
        )
    return {
        "semantics": skill_frontmatter.PLUGIN_DECLARATION_SOURCE
        + "; name and description of plugin.json only",
        "candidates_found": len(pending),
        "indexed": indexed,
        "skipped": skipped,
    }


def _plugin_summary(path, doc, omitted):
    """name, version and description of a plugin.json, capped; every cut is counted.

    One function for both ways a plugin.json is reached (a scan pattern, or a marketplace
    ``source``): the marketplace path once truncated without recording it.
    """
    summary = {}
    wrong_type = sum(
        k in doc and not isinstance(doc[k], str)
        for k in ("name", "version", "description")
    )
    if wrong_type:
        omitted.append(
            {"path": path, "reason": "field_wrong_type", "count": wrong_type}
        )
    for k in ("name", "version", "description"):
        if isinstance(doc.get(k), str):
            summary[k] = doc[k][:MAX_MANIFEST_TEXT]
            if len(doc[k]) > MAX_MANIFEST_TEXT:
                omitted.append({"path": path, "reason": "field_truncated", "count": 1})
    return summary


def _marketplace_plugins(root, pid, sources, seen, records, checked, skipped, omitted):
    """plugin.json files a root marketplace.json points at with a relative ``source``.

    A marketplace can ship its plugin from any folder ("./plugin"), not only plugins/<name>/;
    without this the plugin was listed by name and never indexed. Paths outside the root, links
    and unreadable files are skipped with a reason, never failing the scan.
    """
    pending = []
    for source in dict.fromkeys(sources):
        rel = source.strip()
        rel = rel[2:] if rel.startswith("./") else rel
        rel = (rel.rstrip("/") + "/" if rel not in ("", ".") else "") + (
            ".claude-plugin/plugin.json"
        )
        if rel in seen:
            continue
        seen.add(rel)
        if not source.startswith("./"):
            skipped.append({"path": rel, "reason": "marketplace_source_not_local"})
            continue
        try:
            validate_relpath(rel, "marketplace plugin source", ValueError)
            raw = safe_io.read_bytes(root, rel, MAX_BYTES)
            if len(raw) > MAX_BYTES:
                raise ValueError("size_limit")
            doc = json.loads(raw.decode("utf-8"))
            if not isinstance(doc, dict):
                raise TypeError("not_an_object")
        except safe_io.UnsafePath as exc:
            if exc.reason in ("symlink", "changed"):
                skipped.append({"path": rel, "reason": "symlink"})
            continue
        except (OSError, ValueError, TypeError, RecursionError):
            skipped.append({"path": rel, "reason": "marketplace_source_unreadable"})
            continue
        sha = hashlib.sha256(raw).hexdigest()
        eid = digest(pid + ":" + rel + ":" + sha)
        summary = _plugin_summary(rel, doc, omitted)
        records.append(
            (
                eid,
                pid,
                rel,
                sha,
                "plugin_manifest",
                "structured_parser",
                json.dumps(summary, ensure_ascii=False),
            )
        )
        checked.append(rel)
        pending.append((rel, doc, eid, sha))
    return pending


def _ci_capabilities(root, pid, surfaces, caps, git_info):
    """One declared_ci_workflow capability per workflow or pipeline file; returns coverage."""
    taken = {c[3] for c in caps}
    # GitHub runs only the repository root's .github/workflows: a scan of a subdirectory sees
    # workflows that do not run there (left over from an imported repository, say).
    subdirectory = git_info.get("git_root_relation") == "subdirectory"
    truncated: dict[str, Any] = {}
    unidentified = 0
    indexed = 0
    for rel, eid, surface in surfaces:
        paths = [
            p for p in surface["paths"] if safe(root, root / p) and (root / p).exists()
        ]
        summary, responsibility, cut = ci_surface.describe(rel, surface, paths)
        stem = re.sub(r"[^A-Za-z0-9_.-]+", "-", rel.rsplit("/", 1)[-1])
        stem = re.sub(r"\.ya?ml$", "", stem) or "workflow"
        cap_id, n = "ci." + stem, 2
        while cap_id in taken:
            cap_id, n = f"ci.{stem}-{n}", n + 1
        taken.add(cap_id)
        github = rel.startswith(".github/workflows/")
        if github and subdirectory:
            responsibility = (
                "Not run by GitHub from this folder (only the repository root's "
                ".github/workflows runs). " + responsibility
            )
        payload = {
            "source": ci_surface.DECLARATION_SOURCE,
            "entrypoints": [
                {
                    "path": rel,
                    "path_status": "observed_local_file",
                    "file_sha256": None,
                    "symbol": None,
                    "symbol_status": None,
                }
            ],
            "references": [
                {"path": p, "path_status": "observed_local_file"} for p in paths
            ],
            "out_of_scope": [],
            "active_on_github": (not subdirectory) if github else None,
        }
        caps.append(
            (
                pid,
                ci_surface.COMPONENT,
                ci_surface.ROLE,
                cap_id,
                summary,
                responsibility,
                json.dumps(payload, ensure_ascii=True),
                eid,
            )
        )
        indexed += 1
        unidentified += surface["program_target_not_identified"]
        cut_fields = dict(surface["truncated"])
        if cut:
            cut_fields["responsibility"] = 1
        if cut_fields:
            truncated[rel] = cut_fields
    return {
        "semantics": ci_surface.DECLARATION_SOURCE
        + "; name, trigger events, job ids and names, step names, actions, tasks, container "
        "images, the program each command starts and local paths it names; values, arguments, "
        "env, with, inputs and if expressions are not stored; nothing is run",
        "extraction_rules": ci_surface.EXTRACTION_RULES,
        "limits": {
            **ci_surface.LIMITS,
            "responsibility": ci_surface.MAX_RESPONSIBILITY,
        },
        "indexed": indexed,
        "truncated": truncated,
        "program_target_not_identified": unidentified,
        "not_read": [
            (
                "workflows below the root (.github/workflows in subfolders), unless that "
                "folder is scanned as its own root"
            )
        ],
    }


def scan(
    db: sqlite3.Connection, supplied: str | Path, *, readme_summary: bool = False
) -> dict[str, Any]:
    path = Path(supplied).expanduser()
    if path.is_symlink():
        raise ValueError("Root symlinks are not accepted")
    root = path.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Root must be a directory")
    pid = digest(str(root))
    records: list[Any] = []
    deps: list[Any] = []
    caps: list[Any] = []
    skipped: list[dict[str, Any]] = []
    checked: list[str] = []
    missing: list[str] = []
    omitted: list[dict[str, Any]] = []
    structures: list[dict[str, Any]] = []
    workflow_refs: dict[str, Any] = {}
    plugin_pending: list[Any] = []
    declared_names: list[dict[str, str]] = []
    workflow_mentions: dict[str, Any] = {}
    ci_surfaces: list[tuple[str, str, dict[str, Any]]] = []
    readme: tuple[str, str] | None = None
    description: tuple[str, str] | None = None
    marketplace_sources: list[str] = []
    found = {root / n for n in ALLOWED}
    for pattern in PATTERNS:
        found.update(root.glob(pattern))
    # The cap counts only files that exist. Root manifests and dependency files are what a rescan
    # replaces the stored rows with, so they are kept first; plugin manifests next; workflows and
    # pipelines are the first to be dropped. Sorting by path alone put plugins/*/plugin.json before
    # pyproject.toml, and a root with many plugins lost its dependency files.
    present = sorted(
        (c for c in found if c.is_symlink() or c.exists()),
        key=lambda c: (_cap_priority(c.relative_to(root).as_posix()), str(c)),
    )
    present_set = set(present)
    candidates = [c for c in found if c not in present_set]
    if len(present) > MAX_FILES:
        for dropped in present[MAX_FILES:]:
            name = dropped.relative_to(root).as_posix()
            if name == MANIFEST_FILENAME:
                raise ValueError(
                    "Cannot process "
                    + name
                    + ": file discovery limit exceeded; narrow scan root"
                )
            skipped.append({"path": name, "reason": "discovery_limit"})
        present = present[:MAX_FILES]
    candidates = sorted(candidates + present, key=str)
    # One read/accounting mechanism for the main scan and manifest references: a file is read
    # once per scan and its bytes are charged once, whichever side reaches it first.
    budget: dict[str, Any] = {
        "used": 0,
        "limit": SCAN_TOTAL_BYTES,
        "seen": {},
        "reads": {},
        "charged": set(),
    }
    for source in candidates:
        name = source.relative_to(root).as_posix()
        raw = budget["reads"].get(name)
        if raw is None:
            # Opened component by component without following links: no check-then-open race.
            try:
                raw = safe_io.read_bytes(root, name, MAX_BYTES)
            except safe_io.UnsafePath as exc:
                if exc.reason in ("symlink", "changed"):
                    reason = (
                        "symlink" if exc.reason == "symlink" else "changed_during_read"
                    )
                    skipped.append({"path": name, "reason": reason})
                else:
                    missing.append(name)
                continue
            except OSError as exc:
                raise ValueError(
                    "Cannot process " + name + ": " + type(exc).__name__
                ) from None
        try:
            if len(raw) > MAX_BYTES:
                # An oversized manifest must not silently replace the stored capabilities with nothing.
                if name == MANIFEST_FILENAME:
                    raise SourceFormatError("manifest exceeds the size limit")
                skipped.append({"path": name, "reason": "size_limit"})
                continue
            budget["reads"][name] = raw
            if name not in budget["charged"]:
                if budget["used"] + len(raw) > SCAN_TOTAL_BYTES:
                    if name == MANIFEST_FILENAME:
                        raise SourceFormatError(
                            "manifest exceeds the remaining scan size budget"
                        )
                    skipped.append({"path": name, "reason": "scan_budget_exceeded"})
                    continue
                budget["charged"].add(name)
                budget["used"] += len(raw)
            text = raw.decode("utf-8")
            extracted, notes, parsed_structures = parse_with_notes(name, text)
            provided = declared_package_name(name, text)
            if provided:
                declared_names.append(provided)
            if description is None and name in ("pyproject.toml", "package.json"):
                said = project_summary.package_description(name, text)
                if said:
                    description = (name, said)
            sha = hashlib.sha256(raw).hexdigest()
            eid = digest(pid + ":" + name + ":" + sha)
            content = None
            kind = "manifest"
            method = "structured_parser"
            if name.endswith(("/plugin.json", "/marketplace.json")):
                doc = json.loads(text)
                if not isinstance(doc, dict):
                    raise SourceFormatError("plugin manifest must be an object")
                summary = _plugin_summary(name, doc, omitted)
                if "plugins" in doc:
                    if not isinstance(doc["plugins"], list):
                        raise SourceFormatError("plugins must be a list")
                    all_names = [
                        x["name"][:MAX_MANIFEST_TEXT]
                        for x in doc["plugins"]
                        if isinstance(x, dict) and isinstance(x.get("name"), str)
                    ]
                    summary["plugin_names"] = all_names[:MAX_PLUGIN_NAMES]
                    unreadable = len(doc["plugins"]) - len(all_names)
                    if unreadable:
                        # not an object, or no string name: listed nowhere, so counted
                        omitted.append(
                            {
                                "path": name,
                                "reason": "plugin_entry_unreadable",
                                "count": unreadable,
                            }
                        )
                    long_names = sum(
                        len(x["name"]) > MAX_MANIFEST_TEXT
                        for x in doc["plugins"]
                        if isinstance(x, dict) and isinstance(x.get("name"), str)
                    )
                    if long_names:
                        omitted.append(
                            {
                                "path": name,
                                "reason": "field_truncated",
                                "count": long_names,
                            }
                        )
                    if name == ".claude-plugin/marketplace.json":
                        marketplace_sources.extend(
                            x["source"]
                            for x in doc["plugins"][:MAX_PLUGIN_NAMES]
                            if isinstance(x, dict) and isinstance(x.get("source"), str)
                        )
                    if len(all_names) > MAX_PLUGIN_NAMES:
                        omitted.append(
                            {
                                "path": name,
                                "reason": "field_truncated",
                                "count": len(all_names) - MAX_PLUGIN_NAMES,
                            }
                        )
                content = json.dumps(summary, ensure_ascii=False)
                kind = "plugin_manifest"
                if name.endswith("plugin.json"):
                    plugin_pending.append((name, doc, eid, sha))
            elif name.startswith(".github/workflows/"):
                workflow_mentions[name] = path_mentions(text)
                actions = workflow_actions(text, notes)
                content = json.dumps(
                    {
                        "declared_action_references": actions,
                        "semantics": "lexical_only; no YAML validation or run-state check",
                    },
                    ensure_ascii=False,
                )
                kind = "workflow"
                method = "bounded_lexical_extraction"
                surface = ci_surface.extract(text, "github")
                if surface["unterminated_scalar"]:
                    notes["ci_surface_unterminated_scalar"] += surface[
                        "unterminated_scalar"
                    ]
                ci_surfaces.append((name, eid, surface))
            elif (
                "/" not in name
                and name.startswith("azure-pipelines")
                and name.endswith((".yml", ".yaml"))
            ):
                kind = "workflow"
                method = "bounded_lexical_extraction"
                workflow_refs[name] = pipeline_metadata(text)
                workflow_mentions[name] = path_mentions(text)
                surface = ci_surface.extract(text, "azure")
                if surface["unterminated_scalar"]:
                    notes["ci_surface_unterminated_scalar"] += surface[
                        "unterminated_scalar"
                    ]
                ci_surfaces.append((name, eid, surface))
            elif name == MANIFEST_FILENAME:
                caps.extend(
                    (pid, *c, eid)
                    for c in parse_capability_manifest(
                        root,
                        text,
                        max_file_bytes=MAX_BYTES,
                        error_cls=SourceFormatError,
                        budget=budget,
                    )
                )
                content = None
                kind = "capability_manifest"
                method = "structured_parser"
            elif (
                name.endswith("CODEOWNERS")
                or name == "CLAUDE.md"
                or name.startswith("README")
            ):
                content = text
                kind = "unverified_document"
                method = "reference_text"
                if name.startswith("README") and (readme is None or name < readme[0]):
                    readme = (name, text)
        except SourceFormatError as exc:
            raise ValueError("Cannot process " + name + ": " + str(exc)) from None
        except (
            OSError,
            ValueError,
            TypeError,
            AttributeError,
            KeyError,
            RecursionError,
        ) as exc:
            raise ValueError(
                "Cannot process " + name + ": " + type(exc).__name__
            ) from None
        records.append((eid, pid, name, sha, kind, method, content))
        checked.append(name)
        deps.extend((pid, *d, eid) for d in extracted)
        omitted.extend(
            {"path": name, "reason": reason, "count": count}
            for reason, count in sorted(notes.items())
        )
        structures.extend({"path": name, **item} for item in parsed_structures)
    plugin_pending.extend(
        _marketplace_plugins(
            root,
            pid,
            marketplace_sources,
            set(checked),
            records,
            checked,
            skipped,
            omitted,
        )
    )
    plugin_coverage = _plugin_capabilities(root, pid, plugin_pending, caps)
    ext_decls, extension_coverage = extension_manifest.collect(
        root, {c[3] for c in caps}, safe
    )
    for decl in ext_decls:
        eid = digest(pid + ":" + decl["path"] + ":" + decl["sha256"])
        records.append(
            (
                eid,
                pid,
                decl["path"],
                decl["sha256"],
                extension_manifest.EVIDENCE_KIND,
                extension_manifest.EVIDENCE_METHOD,
                None,
            )
        )
        checked.append(decl["path"])
        payload = {
            "source": extension_manifest.DECLARATION_SOURCE,
            "entrypoints": [
                {
                    "path": decl["path"],
                    "path_status": "observed_local_file",
                    "file_sha256": decl["sha256"],
                    "symbol": None,
                    "symbol_status": None,
                }
            ],
            "references": [],
            "out_of_scope": [],
        }
        caps.append(
            (
                pid,
                decl["component"],
                decl["role"],
                decl["capability_id"],
                decl["summary"],
                decl["responsibility"],
                json.dumps(payload, ensure_ascii=True),
                eid,
            )
        )
    hook_decls, hook_coverage = hook_config.collect(root, {c[3] for c in caps}, safe)
    mcp_decls, mcp_coverage = mcp_config.collect(
        root, {c[3] for c in caps} | {d["capability_id"] for d in hook_decls}, safe
    )
    # Hooks and MCP servers: one capability per declaration, one evidence row per config file,
    # and the script paths a declaration names (checked for existence, never read).
    for module, decls in ((hook_config, hook_decls), (mcp_config, mcp_decls)):
        config_evidence: dict[str, str] = {}
        for decl in decls:
            if decl["path"] not in config_evidence:
                config_evidence[decl["path"]] = digest(
                    pid + ":" + decl["path"] + ":" + decl["sha256"]
                )
                records.append(
                    (
                        config_evidence[decl["path"]],
                        pid,
                        decl["path"],
                        decl["sha256"],
                        module.EVIDENCE_KIND,
                        module.EVIDENCE_METHOD,
                        None,
                    )
                )
                checked.append(decl["path"])
            payload = {
                "source": module.DECLARATION_SOURCE,
                "entrypoints": [
                    {
                        "path": decl["path"],
                        "path_status": "observed_local_file",
                        "file_sha256": decl["sha256"],
                        "symbol": None,
                        "symbol_status": None,
                    },
                    *(
                        {
                            **s,
                            "file_sha256": None,
                            "symbol": None,
                            "symbol_status": None,
                        }
                        for s in decl["scripts"]
                    ),
                ],
                "references": [],
                "out_of_scope": [],
            }
            caps.append(
                (
                    pid,
                    decl["component"],
                    decl["role"],
                    decl["capability_id"],
                    decl["summary"],
                    decl["responsibility"],
                    json.dumps(payload, ensure_ascii=True),
                    config_evidence[decl["path"]],
                )
            )
    skill_decls, skill_coverage = skill_frontmatter.collect_skill_declarations(
        root, {c[3] for c in caps}, safe
    )
    # The same bare name declared twice (a library copy and the plugin it ships in, say): each
    # declaration names the others, and whether skill frontmatter is byte-identical.
    by_name: dict[str, list[tuple[str, str | None]]] = {}
    for cap in caps:
        by_name.setdefault(cap[3].rsplit(":", 1)[-1], []).append((cap[3], None))
    for decl in skill_decls:
        by_name.setdefault(decl["capability_id"].rsplit(":", 1)[-1], []).append(
            (decl["capability_id"], decl["frontmatter_sha256"])
        )
    for decl in skill_decls:
        sha = decl["frontmatter_sha256"]
        same_name = [
            {
                "capability_id": other,
                "identical_frontmatter": None
                if other_sha is None
                else other_sha == sha,
            }
            for other, other_sha in by_name[decl["capability_id"].rsplit(":", 1)[-1]]
            if other != decl["capability_id"]
        ]
        eid = digest(pid + ":" + decl["path"] + ":" + sha)
        records.append(
            (
                eid,
                pid,
                decl["path"],
                sha,
                skill_frontmatter.EVIDENCE_KIND,
                skill_frontmatter.EVIDENCE_METHOD,
                None,
            )
        )
        checked.append(decl["path"])
        payload = {
            "source": skill_frontmatter.DECLARATION_SOURCE,
            "entrypoints": [
                {
                    "path": decl["path"],
                    "path_status": "observed_local_file_frontmatter_only",
                    "file_sha256": None,
                    "symbol": None,
                    "symbol_status": None,
                }
            ],
            "references": [],
            "out_of_scope": [],
            "load_status": decl["load_status"],
            "same_name_as": same_name,
        }
        caps.append(
            (
                pid,
                decl["component"],
                decl["role"],
                decl["capability_id"],
                decl["summary"],
                decl["responsibility"],
                json.dumps(payload, ensure_ascii=True),
                eid,
            )
        )
    # README text is withheld from default MCP sessions; its opening becomes searchable only
    # when whoever builds the inventory opts in. The package description is declared metadata.
    summary_decl, summary_coverage = project_summary.declaration(
        readme if readme_summary else None,
        description,
        {c[3] for c in caps},
        readme_opt_in=readme_summary,
        names=declared_names,
    )
    if summary_decl:
        shas = [
            hashlib.sha256(budget["reads"][p]).hexdigest()
            for p in summary_decl["paths"]
        ]
        eid = digest(pid + ":" + project_summary.EVIDENCE_KIND + ":" + ":".join(shas))
        records.append(
            (
                eid,
                pid,
                summary_decl["paths"][0],
                shas[0],
                project_summary.EVIDENCE_KIND,
                project_summary.EVIDENCE_METHOD,
                None,
            )
        )
        payload = {
            "source": project_summary.DECLARATION_SOURCE,
            "entrypoints": [
                {
                    "path": p,
                    "path_status": "observed_local_file",
                    "file_sha256": s,
                    "symbol": None,
                    "symbol_status": None,
                }
                for p, s in zip(summary_decl["paths"], shas, strict=True)
            ],
            "references": [],
            "out_of_scope": [],
        }
        caps.append(
            (
                pid,
                summary_decl["component"],
                summary_decl["role"],
                summary_decl["capability_id"],
                summary_decl["summary"],
                summary_decl["responsibility"],
                json.dumps(payload, ensure_ascii=True),
                eid,
            )
        )
    declaration_count = len(deps)
    evidence_paths = {row[0]: row[2] for row in records}
    for declaration, count in Counter(deps).items():
        if count > 1:
            omitted.append(
                {
                    "path": evidence_paths[declaration[-1]],
                    "reason": "duplicate_declaration",
                    "count": count - 1,
                }
            )
    deps = list(dict.fromkeys(deps))
    git_info = git_root_info(root)
    name = project_name(root, git_info)
    ci_coverage = _ci_capabilities(root, pid, ci_surfaces, caps, git_info)
    coverage = {
        "dependency_schema_version": DEPENDENCY_SCHEMA_VERSION,
        **git_info,
        "checked": checked,
        "skipped": skipped,
        "absent_candidates": missing,
        "patterns_checked": list(PATTERNS),
        "omitted_declarations": omitted,
        "partial_structures": structures,
        "ci_workflows": ci_coverage,
        # Install-time npm scripts are reported in partial_structures; scans before this key
        # did not check them.
        "npm_install_scripts_checked": list(NPM_INSTALL_SCRIPTS),
        "unsupported": list(UNSUPPORTED),
        "not_checked": ["runtime state", "actual permissions", "remote freshness"],
        "workflow_references_by_path": workflow_refs,
        "workflow_path_mentions_by_path": {
            k: {"path_mentions": v[0], "over_limit": v[1]}
            for k, v in workflow_mentions.items()
        },
        "skill_frontmatter": skill_coverage,
        "library_skill_files": skill_coverage["library_candidates_found"],
        "plugin_manifests": plugin_coverage,
        "browser_extensions": extension_coverage,
        "hooks": hook_coverage,
        "mcp_servers": mcp_coverage,
        "project_summary": summary_coverage,
        "readme_path_references": {
            "readme": readme[0] if readme else None,
            **readme_refs.missing(root, readme[1] if readme else "", safe),
        },
        "declared_package_names": declared_names,
    }
    # Always recorded, so an empty list says the search ran and found none.
    coverage["nested_package_roots_suggested"] = nested_package_roots(root)
    wiki_rows, wiki_coverage = wiki_ingest.collect(root)
    if wiki_coverage is not None:
        coverage["wiki"] = wiki_coverage
    with db:
        if not db.in_transaction:
            # Take the write lock now: a concurrent scan of this inventory waits for it instead of
            # deadlocking on a later lock upgrade ("database is locked").
            db.execute("BEGIN IMMEDIATE")
        _migrate_dependency_specs(db)
        db.execute(CAPABILITIES_DDL)
        db.execute("DELETE FROM capabilities WHERE project_id=?", (pid,))
        db.execute("DELETE FROM dependencies WHERE project_id=?", (pid,))
        db.execute("DELETE FROM evidence WHERE project_id=?", (pid,))
        db.execute(
            "INSERT INTO projects VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,commit_sha=excluded.commit_sha,scanned_at=excluded.scanned_at",
            (
                pid,
                name,
                str(root),
                commit(root),
                datetime.now(UTC).isoformat(),
            ),
        )
        db.executemany("INSERT INTO evidence VALUES(?,?,?,?,?,?,?)", records)
        db.executemany("INSERT INTO dependencies VALUES(?,?,?,?,?,?)", deps)
        db.executemany("INSERT INTO capabilities VALUES(?,?,?,?,?,?,?,?)", caps)
        wiki_ingest.store(db, pid, wiki_rows)
        db.execute(
            "INSERT OR REPLACE INTO scan_coverage VALUES(?,?)",
            (pid, json.dumps(coverage)),
        )
    return {
        "project_id": pid,
        "name": name,
        "evidence_count": len(records),
        "dependency_count": len(deps),
        "declaration_count": declaration_count,
        "capability_count": len(caps),
        "wiki_page_count": len(wiki_rows["wiki_pages"]) if wiki_rows else 0,
        "skipped": skipped,
        "coverage": coverage,
    }


def summarize_scan_result(
    db: sqlite3.Connection, result: dict[str, Any]
) -> dict[str, Any]:
    """The compact scan summary `main()` prints by default: counts, not the full per-file detail."""
    coverage = result["coverage"]
    by_kind = dict(
        db.execute(
            "SELECT kind, COUNT(*) FROM evidence WHERE project_id=? GROUP BY kind",
            (result["project_id"],),
        )
    )
    return {
        "project_id": result["project_id"],
        "name": result["name"],
        "evidence_count": result["evidence_count"],
        "dependency_count": result["dependency_count"],
        "declaration_count": result["declaration_count"],
        "capability_count": result["capability_count"],
        "wiki_page_count": result["wiki_page_count"],
        "declarations_omitted": len(coverage["omitted_declarations"]),
        "evidence_by_kind": by_kind,
        "git_root_relation": coverage["git_root_relation"],
        "git_relative_prefix": coverage["git_relative_prefix"],
    }


def show(
    db: sqlite3.Connection,
    value: str,
    *,
    include_content: bool = True,
    limit: int | None = None,
    offset: int = 0,
) -> dict[str, Any]:
    """Project detail. The CLI passes include_content=False and a page size; library callers keep the full view."""
    rows = db.execute(
        "SELECT * FROM projects WHERE id=? OR name=?", (value, value)
    ).fetchall()
    if len(rows) != 1:
        raise ValueError("Missing or ambiguous project; use full ID from list")
    result = dict(rows[0])
    page = " LIMIT ? OFFSET ?" if limit is not None else ""
    extra = (limit, offset) if limit is not None else ()
    columns = "*" if include_content else "id,project_id,path,sha256,kind,method"
    result["evidence"] = [
        dict(r)
        for r in db.execute(
            "SELECT "
            + columns
            + " FROM evidence WHERE project_id=? ORDER BY path,id"
            + page,
            (result["id"], *extra),
        )
    ]
    result["dependencies"] = [
        dict(r)
        for r in db.execute(
            "SELECT * FROM dependencies WHERE project_id=? ORDER BY ecosystem,name,scope,evidence_id,specification"
            + page,
            (result["id"], *extra),
        )
    ]
    result["content_included"] = include_content
    has_coverage = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='scan_coverage'"
    ).fetchone()
    coverage = (
        db.execute(
            "SELECT payload FROM scan_coverage WHERE project_id=?", (result["id"],)
        ).fetchone()
        if has_coverage
        else None
    )
    result["scan_coverage"] = json.loads(coverage[0]) if coverage else None
    return result


def graph(db: sqlite3.Connection, *, include_content: bool = False) -> dict[str, Any]:
    nodes = [
        {"type": "Project", **dict(r)}
        for r in db.execute("SELECT * FROM projects ORDER BY id")
    ]
    edges = []
    seen = set()
    evidence_columns = "id,project_id,path,sha256,kind,method" + (
        ",content" if include_content else ""
    )
    for row in db.execute("SELECT " + evidence_columns + " FROM evidence ORDER BY id"):
        e = dict(row)
        nodes.append({"type": "Evidence", **e})
        edges.append(
            {"source": e["project_id"], "target": e["id"], "type": "HAS_EVIDENCE"}
        )
    for row in db.execute(
        "SELECT * FROM dependencies ORDER BY project_id,ecosystem,name,scope"
    ):
        d = dict(row)
        tid = d["ecosystem"] + ":" + d["name"]
        if tid not in seen:
            nodes.append(
                {
                    "id": tid,
                    "type": "Package",
                    "ecosystem": d["ecosystem"],
                    "name": d["name"],
                }
            )
            seen.add(tid)
        edges.append(
            {
                "source": d["project_id"],
                "target": tid,
                "type": "DECLARES_DEPENDENCY",
                "evidence_id": d["evidence_id"],
                "scope": d["scope"],
                "specification": d["specification"],
            }
        )
    nodes_extra, edges_extra = wiki_ingest.graph_items(
        db, include_content=include_content
    )
    nodes.extend(nodes_extra)
    edges.extend(edges_extra)
    return {"schema_version": GRAPH_SCHEMA_VERSION, "nodes": nodes, "edges": edges}


def _page(value):
    if not 1 <= value <= 1000:
        raise ValueError("--limit must be 1..1000")
    return value


def _offset(value):
    if value < 0:
        raise ValueError("--offset must be >= 0")
    return value


def stage(root, paths):
    """git add exactly the wiki files that 'wiki fix' wrote.

    The environment is inherited on purpose: inside a pre-commit hook git sets GIT_INDEX_FILE
    (for 'commit -a' or 'commit <paths>'), and the files must land in that index.
    """
    subprocess.run(
        ["git", "-C", str(root), "add", "--", *paths],
        check=True,
        capture_output=True,
        timeout=30,
    )


def wiki_main(parser, args):
    """Author-side wiki commands: no database, no network, writes only generated wiki files."""
    try:
        root = wiki_fs.resolve_root(args.root)
        if args.wiki_command == "anchor":
            result = wiki_fs.anchor(root, args.path, args.lines)
            result["commit"] = commit(root) or "unknown"
            code = 0
        elif args.wiki_command == "fix":
            result = wiki_fix.fix(
                root, head=commit(root) or "unknown", confirm=args.confirm
            )
            code = 0 if result["ok"] else 1
            if args.stage and result["written"]:
                stage(root, result["written"])
            if args.format == "text":
                print(wiki_fix.summary_text(result, args.root))
                return code
        elif args.wiki_command == "audit":
            if args.sample is not None and args.sample < 1:
                raise ValueError("--sample must be at least 1")
            result = wiki_audit.audit(
                root, pages=args.page, sample=args.sample, seed=args.seed
            )
            if args.format == "text":
                print(wiki_audit.audit_text(result), end="")
                return 0
            code = 0
        elif args.wiki_command == "lint":
            result = wiki_fs.lint(root)
            code = 0 if result["ok"] else 1
        else:
            result = wiki_fs.build(root)
            code = 0 if result["ok"] else 1
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(2, "Error: " + str(exc) + "\n")
    print(json.dumps(result, indent=2, ensure_ascii=True))
    return code


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db", default="org-context.sqlite")
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("scan")
    s.add_argument("paths", nargs="+")
    s.add_argument(
        "--index-readme-summary",
        action="store_true",
        help="Also index each README's top-level title and opening prose (up to 600 characters) "
        "for find_capabilities; that text is then visible to every MCP session, not only with "
        "--evidence-pages",
    )
    s.add_argument(
        "--verbose",
        action="store_true",
        help="Print full per-file scan detail (coverage, checked/skipped paths, omitted "
        "declarations) instead of the compact summary",
    )
    lp = sub.add_parser("list")
    lp.add_argument(
        "--counts",
        action="store_true",
        help="Add per-project evidence/dependency/capability counts and rescan_recommended",
    )
    s = sub.add_parser("show")
    s.add_argument("project")
    s.add_argument(
        "--content",
        action="store_true",
        help="Include retained source bodies; may expose sensitive text",
    )
    s.add_argument(
        "--limit",
        type=int,
        default=100,
        help="Max evidence rows and dependency rows per page (1..1000)",
    )
    s.add_argument("--offset", type=int, default=0)
    s = sub.add_parser("search")
    s.add_argument("--technology", required=True)
    s.add_argument("--ecosystem", choices=["python", "npm"])
    s.add_argument("--limit", type=int, default=50, help="Max rows (1..1000)")
    s.add_argument("--offset", type=int, default=0)
    s = sub.add_parser("export")
    s.add_argument(
        "--include-content",
        action="store_true",
        help="Include retained source bodies in this local export; may expose sensitive text",
    )
    s = sub.add_parser(
        "wiki",
        help="Validate and build an agent-written project wiki under <root>/.org-context",
    )
    wiki_sub = s.add_subparsers(dest="wiki_command", required=True)
    w = wiki_sub.add_parser(
        "anchor", help="Print the anchor (path, sha256, lines) for a claim"
    )
    w.add_argument("root")
    w.add_argument("path", help="Repository-relative POSIX path of the anchored file")
    w.add_argument("--lines", nargs=2, type=int, metavar=("START", "END"))
    w = wiki_sub.add_parser(
        "fix",
        help="Do every mechanical chore (hashes, moved lines, timestamps, log, index, graph); "
        "print only what needs judgment",
    )
    w.add_argument("root")
    w.add_argument(
        "--confirm",
        action="append",
        default=[],
        metavar="PAGE_ID#CLAIM_ID",
        help="Re-seal a reviewed claim at its current lines (repeatable)",
    )
    w.add_argument(
        "--format",
        choices=["json", "text"],
        default="json",
        help="text: a short report for hooks and agents",
    )
    w.add_argument(
        "--stage",
        action="store_true",
        help="git add the files fix wrote (for a pre-commit hook)",
    )
    w = wiki_sub.add_parser(
        "audit",
        help="Show each claim next to its anchored lines, for a reader to check (writes nothing)",
    )
    w.add_argument("root")
    w.add_argument("--page", action="append", default=[], metavar="PAGE_ID")
    w.add_argument("--sample", type=int, metavar="N", help="Random sample of N claims")
    w.add_argument("--seed", type=int, help="Seed for --sample (printed when omitted)")
    w.add_argument("--format", choices=["text", "json"], default="text")
    w = wiki_sub.add_parser(
        "lint", help="Check every wiki rule; exit 1 only on authoring errors"
    )
    w.add_argument("root")
    w = wiki_sub.add_parser(
        "build", help="Write index.md and graph.json; refuses on errors"
    )
    w.add_argument("root")
    wiki_sub.add_parser(
        "hook",
        help="Claude Code PostToolUse hook for Read: print the wiki claims anchored in the "
        "file read (event JSON on stdin; silent when there are none)",
    )
    args = p.parse_args(argv)
    if args.command == "wiki" and args.wiki_command == "hook":
        return wiki_hook.main()
    if args.command == "wiki":
        return wiki_main(p, args)
    db = None
    result: Any
    try:
        if args.command == "scan":
            for root_path in args.paths:
                rp = Path(root_path).expanduser()
                if rp.is_symlink():
                    raise ValueError("Root symlinks are not accepted")
                resolved = rp.resolve(strict=True)
                if not resolved.is_dir():
                    raise ValueError("Root must be a directory")
            db = connect(args.db)
            result = [
                scan(db, x, readme_summary=args.index_readme_summary)
                for x in args.paths
            ]
            if not args.verbose:
                result = [summarize_scan_result(db, r) for r in result]
        elif args.command == "list":
            db = connect_readonly(args.db)
            existing_tables = {
                r[0]
                for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            has_coverage = "scan_coverage" in existing_tables
            rows = db.execute(
                "SELECT p.id,p.name,p.root,p.commit_sha,p.scanned_at"
                + (", c.payload" if has_coverage else ", NULL AS payload")
                + " FROM projects p"
                + (
                    " LEFT JOIN scan_coverage c ON c.project_id=p.id"
                    if has_coverage
                    else ""
                )
                + " ORDER BY p.name,p.id"
            ).fetchall()
            result = []
            for row in rows:
                entry = {
                    "id": row["id"],
                    "name": row["name"],
                    "root": row["root"],
                    "commit_sha": row["commit_sha"],
                    "scanned_at": row["scanned_at"],
                }
                if args.counts:
                    try:
                        payload = json.loads(row["payload"]) if row["payload"] else None
                    except ValueError:
                        payload = None
                    if not isinstance(payload, dict):
                        payload = None
                    for key, table in (
                        ("evidence_count", "evidence"),
                        ("dependency_count", "dependencies"),
                        ("capability_count", "capabilities"),
                    ):
                        entry[key] = (
                            db.execute(
                                f"SELECT COUNT(*) FROM {table} WHERE project_id=?",
                                (row["id"],),
                            ).fetchone()[0]
                            if table in existing_tables
                            else 0
                        )
                    entry["rescan_recommended"] = rescan_reasons(payload)
                result.append(entry)
        elif args.command == "show":
            db = connect_readonly(args.db)
            result = show(
                db,
                args.project,
                include_content=args.content,
                limit=_page(args.limit),
                offset=_offset(args.offset),
            )
        elif args.command == "export":
            db = connect_readonly(args.db)
            result = graph(db, include_content=args.include_content)
        else:
            db = connect_readonly(args.db)
            where, params = dependency_where(args.technology, args.ecosystem)
            sql = (
                "SELECT p.name AS project_name,p.commit_sha,p.scanned_at,d.* FROM dependencies d JOIN projects p ON p.id=d.project_id WHERE "
                + where
                + " ORDER BY p.id,d.ecosystem,d.name,d.scope,d.evidence_id,d.specification LIMIT ? OFFSET ?"
            )
            result = [
                dict(r)
                for r in db.execute(
                    sql, params + [_page(args.limit), _offset(args.offset)]
                )
            ]
        print(json.dumps(result, indent=2, ensure_ascii=True))
        return 0
    except (OSError, ValueError, TypeError, AttributeError, sqlite3.Error) as exc:
        p.exit(2, "Error: " + str(exc) + "\n")
    finally:
        if db is not None:
            db.close()


if __name__ == "__main__":
    raise SystemExit(main())
