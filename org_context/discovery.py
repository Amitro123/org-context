"""Read-only discovery/comparison over declared inventory, not runtime topology."""

import itertools
import json
import re
import threading
from contextlib import contextmanager
from typing import Any

from . import empty_results
from .ci_installs import normalize
from .limits import MAX_OFFSET

# Single source of truth for scanned project IDs (sha256 hex) used by schemas and validators.
PROJECT_ID_PATTERN = r"[0-9a-f]{64}"
PROJECT_ID_RE = re.compile(PROJECT_ID_PATTERN)


def dependency_where(technology, eco=None):
    """Exact declared-name predicate shared by the MCP tool and the CLI search."""
    sql = "((d.ecosystem='python' AND d.name=?) OR (d.ecosystem='npm' AND d.name=?))"
    params = [normalize(technology), technology.lower()]
    if eco:
        sql += " AND d.ecosystem=?"
        params.append(eco)
    return sql, params


PAGING = {
    "offset": {"type": "integer", "minimum": 0, "maximum": MAX_OFFSET},
    "limit": {"type": "integer", "minimum": 1, "maximum": 50},
}
DISCOVERY_TOOLS = [
    {
        "name": "list_projects",
        "description": "Discover scanned project IDs, names, local scan roots and snapshot versions. Entries are scan roots, not necessarily distinct repositories.",
        "inputSchema": {
            "type": "object",
            "properties": PAGING,
            "additionalProperties": False,
        },
    },
    {
        "name": "shared_dependencies",
        "description": "Compare package declarations across scanned projects, with evidence and specification differences. Differences do not establish installed-version conflicts. With a single scan root the result is always empty (single_scan_root: true); that is expected. An empty page carries empty_result: kind is no_sources_in_scope (nothing of this kind is mapped in the query scope), no_match_in_scope (such declarations exist but none matched) or end_of_pagination (matches exist; the offset is past the last), with scope and source counts. None of them means the thing is absent or unused.",
        "inputSchema": {
            "type": "object",
            "properties": {
                **PAGING,
                "ecosystem": {"type": "string", "enum": ["python", "npm"]},
                "project_ids": {
                    "type": "array",
                    "minItems": 2,
                    "maxItems": 10,
                    "uniqueItems": True,
                    "items": {
                        "type": "string",
                        "pattern": "^" + PROJECT_ID_PATTERN + "$",
                    },
                },
            },
            "additionalProperties": False,
        },
    },
]
NAMES = {"list_projects", "shared_dependencies", "find_projects_using"}
SNAPSHOT_LIMITS = {
    "freshness": "unknown",
    "identity": "local scan-root ID; moves or different machines can change it",
    "coverage_scope": "explicit scanned roots and supported declarations only",
    "not_verified": [
        "working-tree freshness",
        "remote state",
        "runtime state",
        "authorization",
    ],
}
DISCOVERY_LIMITS = {
    **SNAPSHOT_LIMITS,
    "unsupported_for_dependency_discovery": [
        "lockfiles",
        "nested package and workspace discovery",
        "requirements and dependency-group include expansion",
        "environment-marker evaluation",
        "Poetry tables",
    ],
    "coverage_details": "Use project_card for recorded parser limits, omissions, and unsupported structures. No match does not prove absence.",
}

MATCHING = (
    "exact declared package name, case-insensitive; for python - _ . are equivalent. "
    "Not a product family, prefix or substring search: azure-monitor does not match azure-monitor-ingestion"
)


def _explain_projects_empty(context, technology, eco, offset, where, params):
    """Classify an empty find_projects_using page from counts over the same read snapshot."""
    with snapshot(context.db):
        total = context.db.execute(
            "SELECT COUNT(*) FROM dependencies d JOIN projects p ON p.id=d.project_id JOIN evidence e ON e.id=d.evidence_id WHERE "
            + where,
            params,
        ).fetchone()[0]
        projects = context.db.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
        scope_sql = "FROM dependencies" + (" WHERE ecosystem=?" if eco else "")
        scope_params = [eco] if eco else []
        declarations = context.db.execute(
            "SELECT COUNT(*) " + scope_sql, scope_params
        ).fetchone()[0]
        declaring = context.db.execute(
            "SELECT COUNT(DISTINCT project_id) " + scope_sql, scope_params
        ).fetchone()[0]
        files = context.db.execute(
            "SELECT COUNT(DISTINCT evidence_id) " + scope_sql, scope_params
        ).fetchone()[0]
        overall = context.db.execute("SELECT COUNT(*) FROM dependencies").fetchone()[0]
        ecosystems = [
            r[0]
            for r in context.db.execute(
                "SELECT DISTINCT ecosystem FROM dependencies ORDER BY ecosystem"
            )
        ]
    scope = {
        "technology": technology,
        "ecosystem": eco,
        "offset": offset,
        "projects_in_inventory": projects,
    }
    sources = {
        "dependency_declarations": declarations,
        "projects_with_declarations": declaring,
        "declaring_source_files": files,
        "ecosystems_declared": ecosystems,
    }
    if declarations == 0:
        detail = (
            "ecosystem_filter_excludes_all_declarations"
            if eco and overall > 0
            else "no_dependency_declarations_in_inventory"
        )
        return empty_results.explain(
            empty_results.NO_SOURCES,
            "find_projects_using",
            scope,
            sources,
            detail=detail,
        )
    if total == 0:
        return empty_results.explain(
            empty_results.NO_MATCH,
            "find_projects_using",
            scope,
            sources,
            detail="no_declared_package_name_equals_the_token",
        )
    return empty_results.explain(
        empty_results.END_OF_PAGES,
        "find_projects_using",
        scope,
        sources,
        total_matches=total,
    )


def _explain_shared_empty(context, eco, ids, offset, joins, condition, params, roots):
    """Classify an empty shared_dependencies page: too few roots, no declarations, none shared, or past the end."""
    with snapshot(context.db):
        in_scope = len(ids) if ids else roots
        declarations = context.db.execute(
            "SELECT COUNT(*)" + joins + "WHERE " + condition, params
        ).fetchone()[0]
        declaring = context.db.execute(
            "SELECT COUNT(DISTINCT d.project_id)" + joins + "WHERE " + condition, params
        ).fetchone()[0]
        total = context.db.execute(
            "SELECT COUNT(*) FROM (SELECT 1"
            + joins
            + "WHERE "
            + condition
            + " GROUP BY d.ecosystem,d.name HAVING COUNT(DISTINCT d.project_id)>=2)",
            params,
        ).fetchone()[0]
    scope = {
        "ecosystem": eco,
        "project_ids": ids,
        "offset": offset,
        "projects_in_scope": in_scope,
    }
    sources = {
        "dependency_declarations": declarations,
        "projects_with_declarations": declaring,
    }
    if in_scope < 2:
        return empty_results.explain(
            empty_results.NO_SOURCES,
            "shared_dependencies",
            scope,
            sources,
            detail="fewer_than_two_scan_roots_in_scope",
        )
    if declarations == 0:
        return empty_results.explain(
            empty_results.NO_SOURCES,
            "shared_dependencies",
            scope,
            sources,
            detail="no_dependency_declarations_in_scope",
        )
    if declaring < 2:
        return empty_results.explain(
            empty_results.NO_SOURCES,
            "shared_dependencies",
            scope,
            sources,
            detail="fewer_than_two_projects_with_declarations_in_scope",
        )
    if total == 0:
        return empty_results.explain(
            empty_results.NO_MATCH,
            "shared_dependencies",
            scope,
            sources,
            detail="no_package_declared_by_two_or_more_projects",
        )
    return empty_results.explain(
        empty_results.END_OF_PAGES,
        "shared_dependencies",
        scope,
        sources,
        total_matches=total,
    )


NEAR_MISS_SEMANTICS = "suggestions only, not matches: declared package names that contain the requested token; call again with an exact name"


def near_misses(context, token, eco):
    """Declared names that merely contain the requested token (bounded, names only)."""
    escaped = token.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    sql = "SELECT ecosystem,name,COUNT(DISTINCT project_id) AS project_count FROM dependencies WHERE name LIKE ? ESCAPE '\\'"
    params = ["%" + escaped + "%"]
    if eco:
        sql += " AND ecosystem=?"
        params.append(eco)
    rows = [
        dict(r)
        for r in context.db.execute(
            sql + " GROUP BY ecosystem,name ORDER BY name,ecosystem LIMIT 10", params
        )
    ]
    return {"semantics": NEAR_MISS_SEMANTICS, "names": rows}


RELATED_SEMANTICS = (
    "other declared names that contain the requested token; not matches. An npx binary and the "
    "package that provides it often differ (npx playwright runs @playwright/test)"
)
ACTION_SEMANTICS = (
    "GitHub Actions a workflow references (uses:), matched on the owner, the repository or "
    "owner/repository; a lexical reference, not proof the step runs"
)
MAX_ACTION_MATCHES = 20


def workflow_action_matches(context, token):
    """Workflows whose `uses:` references name the token as owner, repository or owner/repository."""
    if "evidence" not in context.tables:
        return []
    columns = {r[1] for r in context.db.execute("PRAGMA table_info(evidence)")}
    if not {"kind", "content"} <= columns:
        return []
    want = token.strip().lower()
    found = []
    query = (
        "SELECT p.id AS project_id, p.name AS project_name, e.path, e.content FROM evidence e "
        "JOIN projects p ON p.id=e.project_id WHERE e.kind='workflow' AND e.content IS NOT NULL "
        "ORDER BY p.id, e.path"
    )
    for row in context.db.execute(query):
        try:
            refs = json.loads(row["content"]).get("declared_action_references", [])
        except (ValueError, AttributeError):
            continue
        for ref in dict.fromkeys(r for r in refs if isinstance(r, str)):
            name = ref.split("@", 1)[0].lower()
            parts = name.split("/")
            if want in (name, "/".join(parts[:2]), *parts[:2]):
                found.append(
                    {
                        "project_id": row["project_id"],
                        "project_name": row["project_name"],
                        "path": row["path"],
                        "reference": ref,
                    }
                )
                if len(found) >= MAX_ACTION_MATCHES:
                    return found
    return found


PROVIDED_SEMANTICS = (
    "scanned projects whose root pyproject.toml or package.json declares this package name: the "
    "likely source of the dependency, matched by name only (a public package of the same name is "
    "not ruled out). Scans made before this field existed are not listed; rescan them"
)
MAX_PROVIDERS = 20


def provider_projects(context, technology, eco=None):
    """Projects in the inventory that publish the package `technology` names."""
    if "scan_coverage" not in context.tables:
        return []
    wanted = {("python", normalize(technology)), ("npm", technology.lower())}
    found = []
    query = (
        "SELECT p.id AS project_id, p.name AS project_name, p.root AS scan_root, c.payload "
        "FROM scan_coverage c JOIN projects p ON p.id=c.project_id "
        "WHERE c.payload LIKE '%\"declared_package_names\"%' ORDER BY p.id"
    )
    for row in context.db.execute(query):
        try:
            names = json.loads(row["payload"]).get("declared_package_names", [])
        except (ValueError, AttributeError):
            continue
        for item in names:
            if not isinstance(item, dict):
                continue
            key = (item.get("ecosystem"), item.get("name"))
            if key in wanted and (eco is None or key[0] == eco):
                found.append(
                    {
                        "project_id": row["project_id"],
                        "project_name": row["project_name"],
                        "scan_root": row["scan_root"],
                        "ecosystem": key[0],
                        "name": key[1],
                        "path": item.get("path"),
                    }
                )
                if len(found) >= MAX_PROVIDERS:
                    return found
    return found


_snapshot_ids = itertools.count(1)
_snapshot_lock = threading.Lock()


@contextmanager
def snapshot(db):
    with _snapshot_lock:
        seq = next(_snapshot_ids)
    name = f"org_context_discovery_{seq}"
    db.execute(f"SAVEPOINT {name}")
    try:
        yield
    except BaseException:
        db.execute(f"ROLLBACK TO {name}")
        db.execute(f"RELEASE {name}")
        raise
    else:
        db.execute(f"RELEASE {name}")


def paging(args, default_limit=20):
    offset = args.get("offset", 0)
    limit = args.get("limit", default_limit)
    if (
        type(offset) is not int
        or not 0 <= offset <= MAX_OFFSET
        or type(limit) is not int
        or not 1 <= limit <= 50
    ):
        raise ValueError(f"offset must be 0..{MAX_OFFSET} and limit 1..50")
    return offset, limit


def call(context: Any, name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name not in NAMES or not isinstance(args, dict):
        raise ValueError("Invalid discovery call")
    allowed = (
        {"offset", "limit"}
        if name == "list_projects"
        else (
            {"technology", "ecosystem", "offset", "limit"}
            if name == "find_projects_using"
            else {"offset", "limit", "ecosystem", "project_ids"}
        )
    )
    if set(args) - allowed:
        raise ValueError("Unexpected arguments")
    if name == "find_projects_using":
        technology = args.get("technology")
        eco = args.get("ecosystem")
        offset, limit = paging(args, 50)
        if not isinstance(technology, str) or not 1 <= len(technology) <= 160:
            raise ValueError("technology must be 1..160 characters")
        if eco is not None and eco not in ("python", "npm"):
            raise ValueError("Unsupported ecosystem")
        if not {"projects", "dependencies", "evidence"} <= context.tables:
            return {
                **DISCOVERY_LIMITS,
                "results": [],
                "unknowns": ["No scanned inventory is available"],
                "empty_result": empty_results.explain(
                    empty_results.NO_SOURCES,
                    "find_projects_using",
                    {"technology": technology, "ecosystem": eco, "offset": offset},
                    {"projects": 0, "dependency_declarations": 0},
                    detail="no_scanned_inventory",
                ),
            }
        sql = "SELECT p.id AS project_id,p.name AS project_name,p.root AS scan_root,p.commit_sha,p.scanned_at,d.ecosystem,d.name,d.scope,d.specification,e.id AS evidence_id,e.path,e.sha256 FROM dependencies d JOIN projects p ON p.id=d.project_id JOIN evidence e ON e.id=d.evidence_id WHERE "
        where, params = dependency_where(technology, eco)
        sql += where
        with snapshot(
            context.db
        ):  # one read snapshot for the page and its empty-result explanation
            rows = [
                dict(r)
                for r in context.db.execute(
                    sql
                    + " ORDER BY p.id,d.ecosystem,d.name,d.scope,e.id,d.specification LIMIT ? OFFSET ?",
                    params + [limit + 1, offset],
                )
            ]
            has_more = len(rows) > limit
            result = {
                **DISCOVERY_LIMITS,
                "results": rows[:limit],
                "offset": offset,
                "truncated": has_more,
                "has_more": has_more,
                "next_offset": offset + limit if has_more else None,
                "semantics": "declared_dependency; not runtime usage",
                "matching": MATCHING,
                "unknowns": [
                    "No result does not prove absence outside scanned coverage"
                ],
            }
            if offset == 0:
                exact = {(r["ecosystem"], r["name"]) for r in rows}
                related = [
                    n
                    for n in near_misses(context, params[0], eco)["names"]
                    if (n["ecosystem"], n["name"]) not in exact
                ]
                if rows[:limit] and related:
                    result["related_names"] = {
                        "semantics": RELATED_SEMANTICS,
                        "names": related,
                    }
                providers = provider_projects(context, technology, eco)
                if providers:
                    result["provided_by"] = {
                        "semantics": PROVIDED_SEMANTICS,
                        "projects": providers,
                    }
                    if not rows:
                        result["unknowns"].append(
                            "No scanned project declares this dependency, but a scanned project "
                            "publishes a package of this name: see provided_by"
                        )
                actions = workflow_action_matches(context, technology)
                if actions:
                    result["workflow_action_matches"] = {
                        "semantics": ACTION_SEMANTICS,
                        "matches": actions,
                    }
                    if not rows:
                        result["unknowns"].append(
                            "No package declares this name, but workflows reference it as a GitHub "
                            "Action: see workflow_action_matches"
                        )
            if not rows[:limit]:
                result["unknowns"].append(
                    "Matching is exact on a declared package name, not on a product or technology family; an empty result does not mean the product is unused or absent"
                )
                if offset == 0:
                    result["near_miss_hints"] = near_misses(context, params[0], eco)
                result["empty_result"] = _explain_projects_empty(
                    context, technology, eco, offset, where, params
                )
        return result
    offset, limit = paging(args)
    if name == "list_projects":
        if "projects" not in context.tables:
            return {
                **SNAPSHOT_LIMITS,
                "db_file": context.db_path.name,
                "projects": [],
                "has_more": False,
                "next_offset": None,
                "unknowns": [
                    "No scanned inventory; synthetic references are not listed"
                ],
            }
        rows = [
            dict(r)
            for r in context.db.execute(
                "SELECT id AS project_id,name,root AS scan_root,commit_sha,scanned_at FROM projects ORDER BY id LIMIT ? OFFSET ?",
                (limit + 1, offset),
            )
        ]
        return {
            **SNAPSHOT_LIMITS,
            "db_file": context.db_path.name,
            "projects": rows[:limit],
            "offset": offset,
            "has_more": len(rows) > limit,
            "next_offset": offset + limit if len(rows) > limit else None,
            "unit": "scan_root, not necessarily distinct repository",
        }
    eco = args.get("ecosystem")
    ids = args.get("project_ids")
    if eco is not None and eco not in ("python", "npm"):
        raise ValueError("Unsupported ecosystem")
    if ids is not None and (
        not isinstance(ids, list)
        or not 2 <= len(ids) <= 10
        or not all(isinstance(x, str) and PROJECT_ID_RE.fullmatch(x) for x in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValueError("project_ids must contain 2..10 distinct full scanned IDs")
    if not {"projects", "dependencies", "evidence"} <= context.tables:
        return {
            **DISCOVERY_LIMITS,
            "groups": [],
            "has_more": False,
            "next_offset": None,
            "unknowns": ["No scanned inventory"],
            "empty_result": empty_results.explain(
                empty_results.NO_SOURCES,
                "shared_dependencies",
                {"ecosystem": eco, "project_ids": ids, "offset": offset},
                {"projects": 0, "dependency_declarations": 0},
                detail="no_scanned_inventory",
            ),
        }
    where = []
    params = []
    if eco:
        where.append("d.ecosystem=?")
        params.append(eco)
    if ids:
        where.append("d.project_id IN (" + ",".join("?" for _ in ids) + ")")
        params.extend(ids)
    condition = " AND ".join(where) or "1=1"
    joins = " FROM dependencies d JOIN projects p ON p.id=d.project_id JOIN evidence e ON e.id=d.evidence_id "
    with snapshot(context.db):
        if ids:
            found = {
                r[0]
                for r in context.db.execute(
                    "SELECT id FROM projects WHERE id IN ("
                    + ",".join("?" for _ in ids)
                    + ")",
                    ids,
                )
            }
            if found != set(ids):
                raise ValueError(
                    "Unknown project ID in comparison; discover IDs using list_projects"
                )
        groups = [
            dict(r)
            for r in context.db.execute(
                "SELECT d.ecosystem,d.name,COUNT(DISTINCT d.project_id) AS project_count,COUNT(DISTINCT d.specification) AS specification_count"
                + joins
                + "WHERE "
                + condition
                + " GROUP BY d.ecosystem,d.name HAVING COUNT(DISTINCT d.project_id)>=2 ORDER BY d.ecosystem,d.name LIMIT ? OFFSET ?",
                params + [limit + 1, offset],
            )
        ]
        shared: list[dict[str, Any]] = []
        for group in groups[:limit]:
            rows = [
                dict(r)
                for r in context.db.execute(
                    "SELECT p.id AS project_id,p.name AS project_name,p.root AS scan_root,p.commit_sha,p.scanned_at,d.scope,d.specification,e.id AS evidence_id,e.path,e.sha256"
                    + joins
                    + "WHERE "
                    + condition
                    + " AND d.ecosystem=? AND d.name=? ORDER BY p.id,d.scope,e.id,d.specification LIMIT 51",
                    params + [group["ecosystem"], group["name"]],
                )
            ]
            shared.append(
                {
                    **group,
                    "has_different_specifications": group["specification_count"] > 1,
                    "declarations": rows[:50],
                    "declarations_truncated": len(rows) > 50,
                }
            )
        # Root count and the empty-result explanation read the same snapshot as the groups.
        roots = context.db.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
        empty = (
            None
            if shared
            else _explain_shared_empty(
                context, eco, ids, offset, joins, condition, params, roots
            )
        )
    unknowns = [
        "Coverage depends on imported scans; no runtime or repository deduplication is performed"
    ]
    out = {
        **DISCOVERY_LIMITS,
        "groups": shared,
        "offset": offset,
        "has_more": len(groups) > limit,
        "next_offset": offset + limit if len(groups) > limit else None,
        "semantics": "At least two distinct scanned project IDs; duplicate declarations do not increase project_count. Specification differences are not installed versions or incompatibility.",
        "unknowns": unknowns,
    }
    out["scanned_project_count"] = roots
    if roots < 2:
        out["single_scan_root"] = True
        unknowns.append(
            "Only one scan root is in this inventory, so shared dependencies cannot exist; an empty groups list is expected, not a finding"
        )
    if empty is not None:
        out["empty_result"] = empty
    return out
