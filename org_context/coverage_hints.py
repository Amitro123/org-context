"""Static coverage hints: what workflow evidence does NOT tell, and where to look next.

Nothing here is a scan result or an analysis of deployment, OpenTelemetry or infrastructure. The
hints are fixed text, plus a bounded lexical list of path-looking words found in workflow files.
"""

import os
import re
from typing import Any

BODY_SEMANTICS = "lexical_references_only"
# What is never extracted from a workflow or pipeline body.
NOT_EXTRACTED = (
    "deploy steps (for example az containerapp, kubectl, docker build/push)",
    "script bodies other than the supported CI package installs",
    "infrastructure-as-code paths and contents (Bicep, Terraform, ARM)",
    "collector, OpenTelemetry and container configuration contents",
    "triggers, conditions, permissions, environments and run results",
)
WORKFLOW_BODY_NOTE = (
    "Empty workflow_declarations.references means no template or repository reference was "
    "declared in a supported position. It does not mean the pipeline does not deploy, build "
    "images or validate configuration: deploy steps are not classified."
)
# Suggestions only: these paths were not scanned, so nothing may be concluded from their absence.
SUGGESTED_PATH_PATTERNS = (
    "collector/**/*.yaml",
    "collector/**/*.yml",
    "**/otel*.yaml",
    "infra/**/*.bicep",
    "**/*.bicep",
    "**/Dockerfile*",
)
SUGGESTION_SEMANTICS = (
    "suggestions only, NOT scan results: these path patterns were not scanned or indexed, and a "
    "file matching one may or may not exist. Inspect approved local files directly; do not "
    "conclude that a configuration, collector or infrastructure does not exist from this inventory."
)
MENTION_SEMANTICS = (
    "non-authoritative lexical path-looking words found in the workflow text; not execution, "
    "deployment, IaC or configuration analysis, and the files were not read or verified"
)
MAX_MENTIONS = 20
_PATH = r"(?<![\w./:@$%{}-])(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+"
_BICEP = re.compile(_PATH + r"\.bicep(?:param)?(?![\w/-])")
_DOCKERFILE = re.compile(
    r"(?<![\w./:@$%{}-])(?:[A-Za-z0-9_.-]+/)*Dockerfile[A-Za-z0-9_.-]*(?![\w/-])"
)
_YAML = re.compile(_PATH + r"\.ya?ml(?![\w/-])")
_COLLECTOR_PARTS = re.compile(
    r"(?:^|/)(?:collector|otel|otelcol)[A-Za-z0-9_.-]*(?:/|$)|(?:^|/)(?:otel|otelcol|collector)[A-Za-z0-9_.-]*\.ya?ml$",
    re.IGNORECASE,
)


def path_mentions(text):
    """Return (mentions, over_limit): bounded, distinct, path-looking words of known families."""
    found: list[Any] = []
    seen: set[Any] = set()
    over = 0
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or len(line) > 4096:
            continue
        candidates = []
        candidates += [("bicep", m.group()) for m in _BICEP.finditer(line)]
        candidates += [("dockerfile", m.group()) for m in _DOCKERFILE.finditer(line)]
        candidates += [
            ("collector_config", m.group())
            for m in _YAML.finditer(line)
            if _COLLECTOR_PARTS.search(m.group())
        ]
        for kind, path in sorted(candidates, key=lambda c: line.find(c[1])):
            if len(path) > 200 or ".." in path.split("/") or path in seen:
                continue
            seen.add(path)
            if len(found) >= MAX_MENTIONS:
                over += 1
            else:
                found.append({"path": path, "kind": kind})
    return found, over


def workflow_body(path_mentions_record):
    """Per-evidence block explaining what a workflow entry does not say."""
    body = {
        "body_semantics": BODY_SEMANTICS,
        "deploy_steps_not_classified": True,
        "not_extracted": list(NOT_EXTRACTED),
        "note": WORKFLOW_BODY_NOTE,
    }
    if path_mentions_record is None:
        body["path_mentions"] = "unknown; rescan required"
    else:
        body["path_mentions"] = path_mentions_record.get("path_mentions", [])
        body["path_mentions_over_limit"] = path_mentions_record.get("over_limit", 0)
        body["path_mentions_semantics"] = MENTION_SEMANTICS
    return body


DECLARED_NOTE = (
    "A capability manifest or skill frontmatter is indexed for this root, but it only declares labels "
    "and entry-point paths (observed as paths and hashes). Files it does not list, and the contents "
    "of the files it does list, are still not indexed: collector, OpenTelemetry and IaC "
    "configuration is never parsed."
)


def suggestions(declarations_indexed=False):
    out: dict[str, Any] = {
        "patterns": list(SUGGESTED_PATH_PATTERNS),
        "semantics": SUGGESTION_SEMANTICS,
    }
    out["capability_declarations_indexed"] = bool(declarations_indexed)
    if declarations_indexed:
        out["note"] = DECLARED_NOTE
    return out


# --- Nested package roots: a monorepo's packages are not discovered, so suggest them. ---------

PACKAGE_MANIFESTS = ("pyproject.toml", "package.json", "requirements.txt")
SKIPPED_DIRS = frozenset(
    ["node_modules", "venv", ".venv", "vendor", "dist", "build", "site-packages"]
)
# Every folder is searched down to MAX_DEPTH levels, breadth first. Only conventional containers
# (packages/, apps/, services/, libs/) were searched below the first level, so a monorepo laid out
# as modules/<name> or samples/<group>/<name> got no suggestion at all.
MAX_DEPTH = 4
MAX_DIRS_LISTED = 2000
MAX_SUGGESTED_ROOTS = 20
NESTED_ROOTS_SEMANTICS = (
    "suggestions, not scan results: folders below this root that hold a package manifest. Nested "
    "packages are not discovered; scan each one you need as its own root (scan <root>/<path>)."
)


def _child_dirs(path, budget):
    try:
        entries = sorted(os.scandir(path), key=lambda e: e.name)
    except OSError:
        return []
    out = []
    for entry in entries:
        if budget[0] <= 0:
            break
        budget[0] -= 1
        if (
            entry.name.startswith(".")
            or entry.name in SKIPPED_DIRS
            or entry.is_symlink()
        ):
            continue
        if entry.is_dir(follow_symlinks=False):
            out.append(entry)
    return out


def nested_package_roots(root):
    """Folders up to MAX_DEPTH levels below root that hold a package manifest, shallowest first.
    Bounded; symlinks and hidden or vendored folders are never entered."""
    budget = [MAX_DIRS_LISTED]
    found = []
    level = _child_dirs(root, budget)
    depth = 1
    while level:
        below = []
        for entry in level:
            if any(
                os.path.isfile(os.path.join(entry.path, m))
                and not os.path.islink(os.path.join(entry.path, m))
                for m in PACKAGE_MANIFESTS
            ):
                found.append(os.path.relpath(entry.path, root).replace(os.sep, "/"))
            if depth < MAX_DEPTH:
                below += _child_dirs(entry.path, budget)
        level = below
        depth += 1
    return {
        "semantics": NESTED_ROOTS_SEMANTICS,
        "paths": found[:MAX_SUGGESTED_ROOTS],
        "max_depth": MAX_DEPTH,
        "truncated": len(found) > MAX_SUGGESTED_ROOTS or budget[0] <= 0,
    }
