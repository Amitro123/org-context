"""Optional bounded capability manifest parsing and read-only discovery."""

import hashlib
import json
import re
from typing import Any

from . import capability_sources, coverage_hints, empty_results, safe_io
from .discovery import PROJECT_ID_PATTERN, PROJECT_ID_RE, SNAPSHOT_LIMITS, snapshot
from .limits import MAX_OFFSET
from .validation import CAP_ID, require_text, validate_relpath

MANIFEST_FILENAME = "org-context.manifest.json"
SCHEMA_VERSION = 1
MAX_CAPABILITIES = 32
MAX_ENTRYPOINTS = 20
MAX_REFERENCES = 20
MAX_OUT_OF_SCOPE = 10
_PROJECT_ID = PROJECT_ID_RE
_ROOT_KEYS = {"schema_version", "component", "role", "capabilities"}
_CAP_KEYS = {
    "id",
    "summary",
    "responsibility",
    "entrypoints",
    "references",
    "out_of_scope",
}
_ENTRY_KEYS = {"path", "symbol"}
CAPABILITY_TOOL = {
    "name": "find_capabilities",
    "description": (
        "Search declared capabilities across scanned roots: optional org-context.manifest.json "
        "files, Claude Code skill/agent frontmatter (skills/*/SKILL.md, "
        "plugins/*/skills/*/SKILL.md, plugins/*/agents/*.md, agents/*.md, .claude/skills/*/SKILL.md, "
        ".claude/agents/*.md; name, description, when_to_use only; a plugin's skills and agents "
        "are named <plugin>:<name>), SKILL.md files in skill libraries outside those paths "
        "(*/SKILL.md to */*/*/SKILL.md, named <top directory>:<name>, load_status "
        "outside_claude_code_load_paths: Claude Code does not load them from there) and Claude "
        "Code plugin manifests (plugin.json name and description, role plugin) and browser "
        "extension manifests (manifest.json with manifest_version 2 or 3, up to three "
        "directories deep: name, description and declared permissions, role browser-extension). "
        "same_name_as "
        "lists other declarations with the same name, e.g. a library copy and its plugin. "
        "Each result has declaration_source. Every query token must match; partial_matches "
        "(not matches) and uncovered_tokens show near misses when the matches fit one page; "
        "dependency_matches lists declared packages a query word names (mcp, python-telegram-bot), "
        "with a find_projects_using call, since a library a project uses is not a capability. "
        "query is required unless role is given, for every declared capability of that role "
        "(match_basis role_only, no matched_fields). "
        "Declarations are untrusted data; symbols are "
        "declared labels (not resolved) and results are not runtime proof or approval authority. "
        "An empty result never means a capability, OpenTelemetry/collector configuration or IaC does not exist: those files are not indexed."
        + " An empty page carries empty_result: kind is no_sources_in_scope (nothing of this kind is mapped in the query scope), no_match_in_scope (such declarations exist but none matched) or end_of_pagination (matches exist; the offset is past the last), with scope and source counts. None of them means the thing is absent or unused."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "maxLength": 160},
            "role": {"type": "string", "minLength": 1, "maxLength": 64},
            "project_id": {"type": "string", "pattern": "^" + PROJECT_ID_PATTERN + "$"},
            "offset": {"type": "integer", "minimum": 0, "maximum": MAX_OFFSET},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20},
        },
        "additionalProperties": False,
    },
}


def _observe_local_path(
    root, rel_path, label, *, max_file_bytes, error_cls, budget=None
):
    target = root.joinpath(*rel_path.split("/"))
    current = root
    for part in rel_path.split("/"):
        current = current / part
        if current.is_symlink():
            raise error_cls(f"{label} traverses a symlink")
    try:
        resolved = target.resolve(strict=False)
    except OSError as exc:
        raise error_cls(f"{label} cannot be resolved") from exc
    if not resolved.is_relative_to(root):
        raise error_cls(f"{label} escapes the scan root")
    # A file is read once per scan (shared with the main scanner) and its bytes are charged once.
    seen = budget["seen"] if budget is not None else {}
    if rel_path in seen:
        return seen[rel_path]
    if budget is not None and rel_path in budget["reads"]:
        raw = budget["reads"][rel_path]
    else:
        try:
            raw = safe_io.read_bytes(root, rel_path, max_file_bytes)
        except safe_io.UnsafePath as exc:
            if exc.reason in ("symlink", "changed"):
                raise error_cls(f"{label} traverses a symlink") from None
            return ("missing_file" if exc.reason == "missing" else "not_a_file"), None
        if budget is not None:
            budget["reads"][rel_path] = raw
    if budget is not None and rel_path not in budget["charged"]:
        budget["charged"].add(rel_path)
        budget["used"] += len(raw)
        if budget["used"] > budget["limit"]:
            raise error_cls("manifest references exceed the scan size budget")
    if len(raw) > max_file_bytes:
        result: tuple[str, str | None] = ("observed_local_file_over_size_limit", None)
    else:
        result = ("observed_local_file", hashlib.sha256(raw).hexdigest())
    seen[rel_path] = result
    return result


def parse_capability_manifest(
    root, text, *, max_file_bytes=256000, error_cls=ValueError, budget=None
):
    """Validate org-context.manifest.json and observe referenced local paths safely."""
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        raise error_cls("invalid JSON in capability manifest") from exc
    if not isinstance(doc, dict):
        raise error_cls("capability manifest must be a JSON object")
    unknown_root = set(doc) - _ROOT_KEYS
    if unknown_root:
        raise error_cls("capability manifest contains unsupported top-level fields")
    version = doc.get("schema_version")
    if type(version) is not int or version != SCHEMA_VERSION:
        raise error_cls("unsupported capability manifest schema_version")
    component = require_text(doc.get("component"), "component", 128, error_cls)
    role = require_text(doc.get("role"), "role", 64, error_cls)
    raw_caps = doc.get("capabilities")
    if not isinstance(raw_caps, list) or not 1 <= len(raw_caps) <= MAX_CAPABILITIES:
        raise error_cls(f"capabilities must be a list of 1..{MAX_CAPABILITIES} items")

    seen_ids = set()
    rows = []
    for item in raw_caps:
        if not isinstance(item, dict):
            raise error_cls("capability entry must be an object")
        if set(item) - _CAP_KEYS:
            raise error_cls("capability entry contains unsupported fields")
        cap_id = require_text(item.get("id"), "capability.id", 64, error_cls)
        if not CAP_ID.fullmatch(cap_id):
            raise error_cls("capability.id must match lowercase slug syntax")
        if cap_id in seen_ids:
            raise error_cls("duplicate capability.id in manifest")
        seen_ids.add(cap_id)
        summary = require_text(
            item.get("summary"), "capability.summary", 240, error_cls
        )
        responsibility = require_text(
            item.get("responsibility"), "capability.responsibility", 400, error_cls
        )

        raw_eps = item.get("entrypoints")
        if not isinstance(raw_eps, list) or not 1 <= len(raw_eps) <= MAX_ENTRYPOINTS:
            raise error_cls(
                f"capability.entrypoints must be a list of 1..{MAX_ENTRYPOINTS} items"
            )
        entrypoints = []
        for ep in raw_eps:
            if not isinstance(ep, dict) or set(ep) - _ENTRY_KEYS or "path" not in ep:
                raise error_cls(
                    "entrypoint must be an object with path and optional symbol"
                )
            rel_path = validate_relpath(ep["path"], "entrypoint.path", error_cls)
            path_status, file_sha = _observe_local_path(
                root,
                rel_path,
                "entrypoint.path",
                max_file_bytes=max_file_bytes,
                error_cls=error_cls,
                budget=budget,
            )
            symbol = None
            symbol_status = None
            if "symbol" in ep and ep["symbol"] is not None:
                symbol = require_text(ep["symbol"], "entrypoint.symbol", 128, error_cls)
                symbol_status = "declared_only_not_resolved"
            entrypoints.append(
                {
                    "path": rel_path,
                    "path_status": path_status,
                    "file_sha256": file_sha,
                    "symbol": symbol,
                    "symbol_status": symbol_status,
                }
            )

        raw_refs = item.get("references", [])
        if not isinstance(raw_refs, list) or len(raw_refs) > MAX_REFERENCES:
            raise error_cls(
                f"capability.references must be a list of 0..{MAX_REFERENCES} items"
            )
        references = []
        for ref_raw in raw_refs:
            rel_path = validate_relpath(ref_raw, "reference path", error_cls)
            path_status, file_sha = _observe_local_path(
                root,
                rel_path,
                "reference path",
                max_file_bytes=max_file_bytes,
                error_cls=error_cls,
                budget=budget,
            )
            references.append(
                {
                    "path": rel_path,
                    "path_status": path_status,
                    "file_sha256": file_sha,
                }
            )

        raw_oos = item.get("out_of_scope", [])
        if not isinstance(raw_oos, list) or len(raw_oos) > MAX_OUT_OF_SCOPE:
            raise error_cls(
                f"capability.out_of_scope must be a list of 0..{MAX_OUT_OF_SCOPE} items"
            )
        out_of_scope = [
            require_text(entry, "out_of_scope item", 200, error_cls)
            for entry in raw_oos
        ]

        payload = {
            "entrypoints": entrypoints,
            "references": references,
            "out_of_scope": out_of_scope,
        }
        rows.append(
            (
                component,
                role,
                cap_id,
                summary,
                responsibility,
                json.dumps(payload, ensure_ascii=True),
            )
        )
    return rows


def _tokenize(text):
    return [tok for tok in re.split(r"[^a-z0-9]+", text.lower()) if tok]


MAX_PARTIAL = 5
PARTIAL_SEMANTICS = (
    "not matches: capabilities whose declared text has some query tokens but not all, listed "
    "only when the full matches fit on one page. matched_by_initials marks missing tokens the "
    "declaration has as initials or spelled out (PR for pull request); they rank higher but are "
    "not a match. Read the summary, or query again with the words it uses."
)
UNCOVERED_SEMANTICS = (
    "query tokens found in no capability in scope (declared text, paths or symbols): not indexed, "
    "which is not the same as not present. For a CI workflow or pipeline this also covers a tool "
    "named only in a value (env, with/inputs, an if expression, a URL, or a command argument such "
    "as a curl/tar install or docker image tag), which is never stored; try another word for them, "
    "open the workflow file directly, or the declarations do not mention them"
)
MAX_DEPENDENCY_MATCHES = 5
DEPENDENCY_SEMANTICS = (
    "not capabilities: declared dependencies whose package name is a query word or has it as a "
    "hyphen, underscore or dot separated part (telegram in python-telegram-bot), listed only when "
    "the full matches fit on one page. A project that uses a library declares no capability for "
    "it; call find_projects_using with the technology to see which projects declare it and where."
)
_DESCRIPTION_FIELDS = (
    "capability_id",
    "component",
    "role",
    "summary",
    "responsibility",
)
_MATCH_SEMANTICS = (
    "Query tokens are matched as substrings of declared text, entry-point paths and symbols. "
    "matched_fields shows where each token was found: a match only in an entry-point path or symbol "
    "means the path or label contains the word, not that the capability is about it."
)


def _token_fields(query_tokens, row, payload):
    """Which fields each query token is found in; tokens found nowhere are left out."""
    fields = {name: row[name] for name in _DESCRIPTION_FIELDS}
    paths, symbols, refs = [], [], []
    for ep in payload.get("entrypoints", ()):
        paths.append(ep.get("path", ""))
        if ep.get("symbol"):
            symbols.append(ep["symbol"])
    for ref in payload.get("references", ()):
        refs.append(ref.get("path", ""))
    fields["entrypoint_path"] = " ".join(paths)
    fields["entrypoint_symbol"] = " ".join(symbols)
    fields["reference_path"] = " ".join(refs)
    by_token = {}
    for tok in query_tokens:
        found = []
        for name, value in fields.items():
            low = str(value).lower()
            if tok in low or tok in re.sub(r"[^a-z0-9]+", " ", low):
                found.append(name)
        if found:
            by_token[tok] = found
    return fields, by_token


def _match_report(query_tokens, row, payload, token_fields=None):
    """Single match decision: None when any token is absent, else which fields each token hit."""
    fields, by_token = token_fields or _token_fields(query_tokens, row, payload)
    if len(by_token) < len(query_tokens):
        return None
    text_hits = sum(
        any(name in _DESCRIPTION_FIELDS for name in found)
        for found in by_token.values()
    )
    ordered = [name for name in fields if any(name in v for v in by_token.values())]
    if not query_tokens:
        basis = "role_only"
    elif text_hits == len(query_tokens):
        basis = "declared_text"
    elif text_hits == 0:
        basis = "paths_and_symbols_only"
    else:
        basis = "mixed"
    return {
        "matched_fields": ordered,
        "matched_by_token": by_token,
        "match_basis": basis,
    }


def _initials(tokens, missing, words):
    """Missing query tokens that the declared text has as initials, or spelled out.

    "pull request" against a declared "PR", or "pr" against a declared "pull request": a run of two
    or more consecutive words whose first letters spell the other side. Deterministic, no synonyms.
    """
    found = []
    i = 0
    while i < len(tokens):
        hit = None
        for j in range(len(tokens), i + 1, -1):
            run = tokens[i:j]
            if all(t in missing for t in run) and "".join(t[0] for t in run) in words:
                hit = {"initials": "".join(t[0] for t in run), "tokens": run}
                break
        if hit:
            found.append(hit)
            i += len(hit["tokens"])
            continue
        tok = tokens[i]
        if tok in missing and 2 <= len(tok) <= 6:
            for k in range(len(words) - len(tok) + 1):
                run = words[k : k + len(tok)]
                if "".join(w[0] for w in run) == tok:
                    found.append({"initials": tok, "tokens": [tok], "spelled_out": run})
                    break
        i += 1
    return found


def _keep_partial(kept, tokens, row, by_token):
    """Keep the MAX_PARTIAL capabilities that match the most query tokens in declared text."""
    declared = [
        tok
        for tok, found in by_token.items()
        if any(f in _DESCRIPTION_FIELDS for f in found)
    ]
    missing = [t for t in tokens if t not in declared]
    words = re.findall(
        r"[a-z0-9]+", " ".join(str(row[f]) for f in _DESCRIPTION_FIELDS).lower()
    )
    initials = _initials(tokens, set(missing), words)
    by_initials = sum(len(h["tokens"]) for h in initials)
    if not declared and not initials:
        return
    in_id = sum("capability_id" in by_token[tok] for tok in declared)
    item = {
        "project_id": row["project_id"],
        "project_name": row["project_name"],
        "capability_id": row["capability_id"],
        "role": row["role"],
        "summary": row["summary"],
        "matched_tokens": declared,
        "missing_tokens": missing,
    }
    if initials:
        item["matched_by_initials"] = initials
    kept.append(
        (
            (
                -(len(declared) + by_initials),
                -in_id,
                row["project_id"],
                row["capability_id"],
            ),
            item,
        )
    )
    kept.sort(key=lambda entry: entry[0])
    del kept[MAX_PARTIAL:]


def _explain_empty(context, scope, role, pid, total, offset):
    """Classify an empty find_capabilities page from counts over the same read snapshot."""
    where = " WHERE c.project_id=?" if pid else ""
    params = [pid] if pid else []
    with snapshot(context.db):
        projects = context.db.execute(
            "SELECT COUNT(*) FROM projects" + (" WHERE id=?" if pid else ""), params
        ).fetchone()[0]
        by_kind = {
            row[0]: row[1]
            for row in context.db.execute(
                "SELECT e.kind, COUNT(*) FROM capabilities c JOIN evidence e ON e.id=c.evidence_id"
                + where
                + " GROUP BY e.kind",
                params,
            )
        }
        roles = [
            r[0]
            for r in context.db.execute(
                "SELECT DISTINCT c.role FROM capabilities c"
                + where
                + " ORDER BY c.role LIMIT 10",
                params,
            )
        ]
        role_declared = (
            role is None
            or context.db.execute(
                "SELECT 1 FROM capabilities c"
                + (where + " AND" if where else " WHERE")
                + " LOWER(c.role)=? LIMIT 1",
                params + [role.strip().lower()],
            ).fetchone()
            is not None
        )
    declared = sum(by_kind.values())
    sources = {
        "projects_in_scope": projects,
        "declared_capabilities": declared,
        "by_declaration_source": {
            kind: by_kind.get(kind, 0) for kind in capability_sources.EVIDENCE_KINDS
        },
        "roles_declared": roles,
    }
    if projects == 0:
        detail = "project_id_not_in_inventory" if pid else "no_scanned_projects"
        return empty_results.explain(
            empty_results.NO_SOURCES, "find_capabilities", scope, sources, detail=detail
        )
    if declared == 0:
        return empty_results.explain(
            empty_results.NO_SOURCES,
            "find_capabilities",
            scope,
            sources,
            detail="no_capability_manifest_or_skill_frontmatter_indexed_in_scope",
            # The code predates plugin manifests and keeps its name (renaming it would break
            # consumers that key on it); this says what it covers now.
            detail_meaning=(
                "No capability is indexed in scope from any source: org-context.manifest.json, "
                "skill or agent frontmatter, a Claude Code plugin.json or a browser extension "
                "manifest.json. For capabilities in a "
                "repository with none of these, see its project wiki (search_wiki with --wiki)."
            ),
        )
    if total == 0:
        detail = "no_declared_capability_matches_the_query"
        if not role_declared:
            detail = "role_filter_matches_no_declared_capability_in_scope"
        return empty_results.explain(
            empty_results.NO_MATCH, "find_capabilities", scope, sources, detail=detail
        )
    return empty_results.explain(
        empty_results.END_OF_PAGES,
        "find_capabilities",
        scope,
        sources,
        total_matches=total,
    )


def find_capabilities(context: Any, args: dict[str, Any]) -> dict[str, Any]:
    """Search declared capabilities within one consistent SQLite read snapshot."""
    if not isinstance(args, dict):
        raise TypeError("arguments must be an object")
    allowed = {"query", "role", "project_id", "offset", "limit"}
    unknown = sorted(set(args) - allowed, key=str)
    if unknown:
        raise ValueError(
            "unknown argument(s) "
            + ", ".join(repr(key) for key in unknown)
            + "; find_capabilities takes query, role, project_id, offset and limit"
        )
    role = args.get("role")
    if role is not None and (
        not isinstance(role, str) or not 1 <= len(role.strip()) <= 64
    ):
        raise ValueError("role must be 1..64 non-empty characters")
    query = args.get("query", "")
    if not isinstance(query, str) or len(query.strip()) > 160:
        raise ValueError("query must be at most 160 characters")
    if not query.strip() and role is None:
        raise ValueError(
            "query is required unless role is given; only role, project_id, offset, "
            "limit are optional"
        )
    pid = args.get("project_id")
    if pid is not None and (not isinstance(pid, str) or not _PROJECT_ID.fullmatch(pid)):
        raise ValueError("project_id must be a full 64-character scanned project ID")
    offset = args.get("offset", 0)
    limit = args.get("limit", 20)
    if (
        type(offset) is not int
        or not 0 <= offset <= MAX_OFFSET
        or type(limit) is not int
        or not 1 <= limit <= 20
    ):
        raise ValueError(f"offset must be 0..{MAX_OFFSET} and limit 1..20")

    base_meta = {
        **SNAPSHOT_LIMITS,
        "offset": offset,
        "limit": limit,
        "order": "project_id, capability_id",
        "match_semantics": _MATCH_SEMANTICS,
        "semantics": (
            "declared_capability_manifest and declared_skill_frontmatter; symbols are declared "
            "labels (not resolved), skill bodies are not read, and declarations are not runtime "
            "facts or approval authority"
        ),
    }
    scope = {"query": query, "role": role, "project_id": pid, "offset": offset}
    if not {"projects", "evidence"} <= context.tables:
        return {
            **base_meta,
            "results": [],
            "has_more": False,
            "next_offset": None,
            "unknowns": ["No scanned inventory is available"],
            "empty_result": empty_results.explain(
                empty_results.NO_SOURCES,
                "find_capabilities",
                scope,
                {"projects": 0, "declared_capabilities": 0},
                detail="no_scanned_inventory",
            ),
        }
    if "capabilities" not in context.tables:
        return {
            **base_meta,
            "results": [],
            "has_more": False,
            "next_offset": None,
            "unknowns": ["Legacy inventory has no capabilities table; rescan required"],
            "empty_result": empty_results.explain(
                empty_results.NO_SOURCES,
                "find_capabilities",
                scope,
                {"projects": 0, "declared_capabilities": 0},
                detail="legacy_inventory_without_capabilities_table_rescan_required",
            ),
        }

    tokens = _tokenize(query)
    if not tokens and (query.strip() or role is None):
        raise ValueError("query must contain at least one alphanumeric token")

    where = []
    params = []
    if role is not None:
        where.append("LOWER(c.role)=?")
        params.append(role.strip().lower())
    if pid is not None:
        where.append("c.project_id=?")
        params.append(pid)
    condition = (" WHERE " + " AND ".join(where)) if where else ""

    sql = (
        "SELECT c.project_id, p.name AS project_name, p.root AS scan_root, "
        "p.commit_sha, p.scanned_at, c.component, c.role, c.capability_id, "
        "c.summary, c.responsibility, c.payload, c.evidence_id, "
        "e.path AS manifest_path, e.sha256 AS manifest_sha256, e.kind AS manifest_kind "
        "FROM capabilities c "
        "JOIN projects p ON p.id=c.project_id "
        "JOIN evidence e ON e.id=c.evidence_id"
        + condition
        + " ORDER BY c.project_id, c.capability_id"
    )

    # Only the requested page is built: matches before the offset are counted, and one match
    # past the page answers has_more, then the scan stops. Memory is bounded by the page size,
    # whatever the inventory holds.
    page = []
    total = 0
    partial: list[Any] = []
    covered: set[str] = set()
    completed = True
    with snapshot(context.db):
        cov_by_pid = {}
        if "scan_coverage" in context.tables:
            for crow in context.db.execute(
                "SELECT project_id, payload FROM scan_coverage"
            ):
                cov_by_pid[crow["project_id"]] = json.loads(crow["payload"])
        for row in context.db.execute(sql, params):
            payload = json.loads(row["payload"])
            token_fields = _token_fields(tokens, row, payload)
            covered.update(token_fields[1])
            report = _match_report(tokens, row, payload, token_fields)
            if report is None:
                _keep_partial(partial, tokens, row, token_fields[1])
                continue
            total += 1
            if total > offset + limit:
                completed = False
                break  # one match past the page: has_more is known
            if total <= offset:
                continue
            cov = cov_by_pid.get(row["project_id"], {})
            source = capability_sources.BY_EVIDENCE_KIND.get(
                row["manifest_kind"], capability_sources.SOURCES[0]
            )
            page.append(
                {
                    "project_id": row["project_id"],
                    "project_name": row["project_name"],
                    "scan_root": row["scan_root"],
                    "git_root_relation": cov.get(
                        "git_root_relation", "unknown; rescan required"
                    ),
                    "git_relative_prefix": cov.get("git_relative_prefix"),
                    "snapshot": {
                        "commit": row["commit_sha"],
                        "scanned_at": row["scanned_at"],
                        "freshness": "unknown",
                    },
                    "component": row["component"],
                    "role": row["role"],
                    "capability_id": row["capability_id"],
                    "summary": row["summary"],
                    "responsibility": row["responsibility"],
                    "entrypoints": payload.get("entrypoints", []),
                    "references": payload.get("references", []),
                    "out_of_scope": payload.get("out_of_scope", []),
                    # Skill and agent frontmatter only; None elsewhere, and in scans before it.
                    "load_status": payload.get("load_status"),
                    "same_name_as": payload.get("same_name_as", []),
                    "manifest_evidence": {
                        "evidence_id": row["evidence_id"],
                        "path": row["manifest_path"],
                        "sha256": row["manifest_sha256"],
                        "kind": row["manifest_kind"],
                    },
                    **report,
                    "declaration_source": source.declaration_source,
                    "declaration_semantics": source.semantics,
                }
            )

        has_more = total > offset + limit
        empty = None
        if not page:
            # The loop never stopped early here, so total counts every match. Same SAVEPOINT as
            # the result set; the explainer's own snapshot nests inside it.
            empty = _explain_empty(context, scope, role, pid, total, offset)
        # Hints only when every capability in scope was examined: the loop ran to the end (it
        # breaks one match past the page), on the first page. total == limit qualifies.
        whole_scope_seen = completed and offset == 0
        # Read in the same snapshot as the results, so one response never mixes two scans.
        dependencies = (
            _dependency_matches(context, tokens, pid) if whole_scope_seen else {}
        )
    return {
        **base_meta,
        "results": page,
        "has_more": has_more,
        "next_offset": offset + limit if has_more else None,
        "unknowns": [
            (
                "No match does not prove a capability does not exist outside scanned roots with "
                "org-context.manifest.json, skill/agent frontmatter, plugin manifests or browser extension manifests"
            ),
            (
                "An empty result is a coverage limit, not evidence that a capability, OpenTelemetry or "
                "collector configuration, or infrastructure does not exist: configuration and IaC files "
                "(collector YAML, Bicep, Dockerfiles) are not indexed"
            ),
            (
                "A CI workflow or pipeline is read structurally only: env values, with/inputs values, "
                "if expressions, secrets, URLs, and command arguments (a tool name inside a curl/tar "
                "install, an env var name, a docker image tag) are not indexed by design, even when "
                "the workflow uses that tool. A query word absent from the result can still be true of "
                "the repository's CI; inspect the workflow file directly before concluding otherwise"
            ),
        ],
        **(
            {"not_indexed_path_patterns_suggested": coverage_hints.suggestions()}
            if not total
            else {}
        ),
        **({"empty_result": empty} if empty else {}),
        **_near_misses(tokens, covered, partial, whole_scope_seen),
        **dependencies,
    }


def _dependency_matches(context, tokens, pid):
    """Declared dependencies named by a query word: the evidence find_capabilities cannot see.

    A project that serves MCP through the mcp package, or a bot built on python-telegram-bot,
    declares no capability; its dependency is the declaration. Lexical, like the match itself.
    """
    if "dependencies" not in context.tables:
        return {}
    words = {t for t in tokens if len(t) >= 3}
    if not words:
        return {}
    where, params = "", []
    if pid is not None:
        where, params = " WHERE project_id=?", [pid]
    counts: dict[tuple[str, str], set[str]] = {}
    for row in context.db.execute(
        "SELECT DISTINCT ecosystem, name, project_id FROM dependencies" + where, params
    ):
        name = row["name"].lower()
        parts = set(re.split(r"[-_./@]+", name))
        hit = sorted(w for w in words if w == name or w in parts)
        if hit:
            counts.setdefault((row["ecosystem"], row["name"]), set()).add(
                row["project_id"]
            )
    if not counts:
        return {}
    ranked = sorted(counts.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    return {
        "dependency_matches": [
            {
                "ecosystem": eco,
                "name": name,
                "projects": len(projects),
                "next_call": {
                    "tool": "find_projects_using",
                    "arguments": {
                        "technology": name,
                        **({"ecosystem": eco} if eco in ("python", "npm") else {}),
                    },
                },
            }
            for (eco, name), projects in ranked[:MAX_DEPENDENCY_MATCHES]
        ],
        "dependency_matches_semantics": DEPENDENCY_SEMANTICS,
    }


def _near_misses(tokens, covered, partial, whole_scope_seen):
    """partial_matches and uncovered_tokens, only when every capability in scope was examined."""
    if not whole_scope_seen:
        return {}
    out: dict[str, Any] = {}
    if partial:
        out["partial_matches"] = [item for _, item in partial]
        out["partial_semantics"] = PARTIAL_SEMANTICS
    uncovered = [t for t in tokens if t not in covered]
    if uncovered:
        out["uncovered_tokens"] = uncovered
        out["uncovered_semantics"] = UNCOVERED_SEMANTICS
    return out
