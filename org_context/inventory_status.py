"""inventory_status: can this inventory answer anything, and what would a rescan add?

An agent otherwise learns that an inventory is empty, old or partial only from an empty answer,
which it cannot tell apart from "nothing matches". This tool says it up front: what is indexed,
per project when it was scanned, which features its scan predates, and the wiki's claim freshness.
"""

import json
from typing import Any

from . import DEPENDENCY_SCHEMA_VERSION, mcp_config
from .discovery import PAGING, SNAPSHOT_LIMITS, paging, snapshot

NAME = "inventory_status"
TOOL = {
    "name": NAME,
    "description": "Call first in a session: what this inventory holds (projects, dependency "
    "declarations, capabilities, wiki pages and claim freshness), when each project was scanned, "
    "and which projects were scanned before a feature existed (rescan_recommended names the "
    "feature each missing field affects). ready is false when nothing is scanned. It reports the "
    "inventory, not the repositories: a project changed since its scan is not detected here.",
    "inputSchema": {
        "type": "object",
        "properties": PAGING,
        "additionalProperties": False,
    },
}
# Coverage fields a scan writes today, oldest first, and what an older scan without them lacks.
FEATURE_FIELDS = (
    ("git_root_relation", "monorepo subdirectory identity in project_card"),
    ("workflow_references_by_path", "workflow references in project_card"),
    ("plugin_manifests", "Claude Code plugins in find_capabilities"),
    ("declared_package_names", "provided_by in find_projects_using"),
    (
        "library_skill_files",
        "skills outside Claude Code load paths in find_capabilities",
    ),
    ("browser_extensions", "browser extensions in find_capabilities"),
    (
        "readme_path_references",
        "README links and commands to missing files in project_card",
    ),
    ("hooks", "Claude Code hooks in find_capabilities"),
    ("mcp_servers", "MCP server configurations in find_capabilities"),
    ("project_summary", "README and package descriptions in find_capabilities"),
    ("ci_workflows", "CI workflows and pipelines in find_capabilities"),
    (
        "npm_install_scripts_checked",
        "npm install-time scripts (postinstall and others) in partial_structures",
    ),
)
FRESHNESS = ("current", "stale", "missing", "unchecked")


def _count(context, table):
    if table not in context.tables:
        return None
    return context.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def rescan_reasons(payload):
    if payload is None:
        return [{"missing": "scan coverage", "affects": "every coverage statement"}]
    reasons = []
    version = payload.get("dependency_schema_version")
    if version != DEPENDENCY_SCHEMA_VERSION:
        reasons.append(
            {
                "missing": f"dependency schema {DEPENDENCY_SCHEMA_VERSION} (scan has {version})",
                "affects": "dependency specifiers and scopes",
            }
        )
    for field, affects in FEATURE_FIELDS:
        if field not in payload:
            reasons.append({"missing": field, "affects": affects})
    mcp = payload.get("mcp_servers")
    if isinstance(mcp, dict) and mcp.get("argument_rules") != mcp_config.ARGUMENT_RULES:
        reasons.append(
            {
                "missing": f"MCP argument rules {mcp_config.ARGUMENT_RULES}",
                "affects": "MCP server package and script names; a scan with older rules "
                "may hold an option's value in their place, and a rescan replaces it",
            }
        )
    nested = payload.get("nested_package_roots_suggested")
    if not (isinstance(nested, dict) and "max_depth" in nested):
        reasons.append(
            {
                "missing": "nested_package_roots_suggested.max_depth",
                "affects": "nested package folders suggested in coverage; older scans searched "
                "only one level (two inside packages/, apps/, services/, libs/)",
            }
        )
    summary = payload.get("project_summary")
    if isinstance(summary, dict) and "package_names_from" not in summary:
        reasons.append(
            {
                "missing": "project_summary.package_names_from",
                "affects": "find_capabilities by a project's declared package name",
            }
        )
    return reasons


def _wiki_by_project(context):
    if not {"wiki_pages", "wiki_claims"} <= context.tables:
        return {}
    out: dict[str, Any] = {}
    for row in context.db.execute(
        "SELECT project_id, COUNT(*) FROM wiki_pages GROUP BY project_id"
    ):
        out[row[0]] = {"pages": row[1], "claims": dict.fromkeys(FRESHNESS, 0)}
    for row in context.db.execute(
        "SELECT project_id, freshness, COUNT(*) FROM wiki_claims "
        "GROUP BY project_id, freshness"
    ):
        claims = out.setdefault(
            row[0], {"pages": 0, "claims": dict.fromkeys(FRESHNESS, 0)}
        )["claims"]
        claims[row[1]] = claims.get(row[1], 0) + row[2]
    return out


def status(context, args: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(args, dict) or set(args) - {"offset", "limit"}:
        raise ValueError("Unexpected arguments")
    offset, limit = paging(args)
    if "projects" not in context.tables:
        return {
            **SNAPSHOT_LIMITS,
            "status": "ok",
            "ready": False,
            "db_file": context.db_path.name,
            "totals": {"projects": 0},
            "projects": [],
            "has_more": False,
            "next_offset": None,
            "next_step": "Nothing is scanned: run `org-context scan <root>` for each project, "
            "then restart the server.",
        }
    with snapshot(context.db):
        totals = {
            "projects": _count(context, "projects"),
            "dependency_declarations": _count(context, "dependencies"),
            "capabilities": _count(context, "capabilities"),
            "wiki_pages": _count(context, "wiki_pages"),
        }
        coverage = "scan_coverage" in context.tables
        rows = context.db.execute(
            "SELECT p.id, p.name, p.root, p.commit_sha, p.scanned_at"
            + (", c.payload" if coverage else ", NULL AS payload")
            + " FROM projects p"
            + (" LEFT JOIN scan_coverage c ON c.project_id=p.id" if coverage else "")
            + " ORDER BY p.id LIMIT ? OFFSET ?",
            (limit + 1, offset),
        ).fetchall()
        wiki = _wiki_by_project(context)
    has_more = len(rows) > limit
    projects = []
    for row in rows[:limit]:
        try:
            payload = json.loads(row["payload"]) if row["payload"] else None
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            payload = None
        projects.append(
            {
                "project_id": row["id"],
                "name": row["name"],
                "scan_root": row["root"],
                "commit": row["commit_sha"],
                "scanned_at": row["scanned_at"],
                "rescan_recommended": rescan_reasons(payload),
                "wiki": wiki.get(row["id"]),
            }
        )
    ready = bool(totals["projects"])
    stale = [p["name"] for p in projects if p["rescan_recommended"]]
    return {
        **SNAPSHOT_LIMITS,
        "status": "ok",
        "ready": ready,
        "db_file": context.db_path.name,
        "totals": totals,
        "projects": projects,
        "has_more": has_more,
        "next_offset": offset + limit if has_more else None,
        "next_step": (
            "Rescan "
            + ", ".join(stale[:5])
            + (" …" if len(stale) > 5 else "")
            + " to gain the features listed in rescan_recommended; answers from the rest are "
            "as complete as this version gives."
            if stale
            else "Every listed project was scanned by this version; use list_projects, "
            "find_projects_using, find_capabilities or search_wiki."
        ),
    }
