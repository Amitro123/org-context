"""Scan-time ingestion of a project's agent-written wiki into SQLite.

Structurally invalid pages are reported in coverage and never stored. Anchor freshness is computed
against the files at scan time; a stale page is kept and labelled, not dropped.
"""

import hashlib
import json

from . import wiki_format as wf
from . import wiki_fs

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS wiki_pages(
      project_id TEXT NOT NULL REFERENCES projects(id), page_id TEXT NOT NULL,
      page_type TEXT NOT NULL, title TEXT NOT NULL, summary TEXT NOT NULL,
      tags TEXT NOT NULL, related_pages TEXT NOT NULL, capability_ids TEXT NOT NULL,
      reuse_steps TEXT NOT NULL, sections TEXT NOT NULL, source_commit TEXT NOT NULL,
      generated_at TEXT NOT NULL, generator TEXT NOT NULL, body TEXT NOT NULL,
      page_sha256 TEXT NOT NULL, freshness TEXT NOT NULL,
      PRIMARY KEY(project_id, page_id))""",
    """CREATE TABLE IF NOT EXISTS wiki_claims(
      project_id TEXT NOT NULL REFERENCES projects(id), page_id TEXT NOT NULL,
      claim_id TEXT NOT NULL, kind TEXT NOT NULL, statement TEXT NOT NULL,
      freshness TEXT NOT NULL, PRIMARY KEY(project_id, page_id, claim_id))""",
    """CREATE TABLE IF NOT EXISTS wiki_anchors(
      project_id TEXT NOT NULL REFERENCES projects(id), page_id TEXT NOT NULL,
      claim_id TEXT NOT NULL, path TEXT NOT NULL, sha256 TEXT NOT NULL,
      line_start INTEGER, line_end INTEGER, current_sha256 TEXT, freshness TEXT NOT NULL,
      current_line_start INTEGER, current_line_end INTEGER,
      PRIMARY KEY(project_id, page_id, claim_id, path))""",
    """CREATE TABLE IF NOT EXISTS wiki_log(
      project_id TEXT NOT NULL REFERENCES projects(id), seq INTEGER NOT NULL,
      at TEXT NOT NULL, action TEXT NOT NULL, page_id TEXT NOT NULL,
      generator TEXT NOT NULL, commit_sha TEXT NOT NULL, PRIMARY KEY(project_id, seq))""",
)
TABLES = ("wiki_pages", "wiki_claims", "wiki_anchors", "wiki_log")
MAX_COVERAGE_ISSUES = 50
FRESHNESS_BASIS = "anchored file hashes compared with the working tree at scan time"


def collect(root):
    """Read and check the wiki under root. Returns (rows or None, coverage or None)."""
    snapshot = wiki_fs.load(root)
    if not snapshot["exists"] and not snapshot["issues"]:
        return None, None
    pages, states, entries, issues = wf.check_wiki(snapshot, wiki_fs.Hasher(root))
    valid = {p["id"] for p in pages}
    invalid: dict[str, set[str]] = {}
    for item in issues:
        if item["page"] and item["page"] not in valid and item["level"] == "error":
            invalid.setdefault(item["page"], set()).add(item["rule"])
    raw_by_id = dict(snapshot["pages"])
    page_rows, claim_rows, anchor_rows = [], [], []
    for page in pages:
        claim_freshness = []
        for claim in page["claims"]:
            values = []
            for anchor in claim["anchors"]:
                state = states[(page["id"], claim["id"], anchor["path"])]
                values.append(state["freshness"])
                lines = anchor["lines"] or [None, None]
                current = state["current_lines"] or [None, None]
                anchor_rows.append(
                    (
                        page["id"],
                        claim["id"],
                        anchor["path"],
                        anchor["sha256"],
                        lines[0],
                        lines[1],
                        state["current_sha256"],
                        state["freshness"],
                        current[0],
                        current[1],
                    )
                )
            claim_freshness.append(wf.worst(values))
            claim_rows.append(
                (
                    page["id"],
                    claim["id"],
                    claim["kind"],
                    claim["statement"],
                    claim_freshness[-1],
                )
            )
        page_rows.append(
            (
                page["id"],
                page["page_type"],
                page["title"],
                page["summary"],
                json.dumps(page["tags"]),
                json.dumps(page["related_pages"]),
                json.dumps(page["capability_ids"]),
                json.dumps(page["reuse_steps"]),
                json.dumps(page["sections"]),
                page["source_commit"],
                page["generated_at"],
                page["generator"],
                page["body"],
                hashlib.sha256(raw_by_id[page["id"]]).hexdigest(),
                wf.worst(claim_freshness),
            )
        )
    log_rows = [
        (seq, e["at"], e["action"], e["page"], e["generator"], e["commit"])
        for seq, e in enumerate(entries)
    ]
    counts = {k: 0 for k in wf.FRESHNESS_ORDER}
    for state in states.values():
        counts[state["freshness"]] += 1
    other = [
        {k: i[k] for k in ("rule", "page", "detail", "level")}
        for i in issues
        if not (i["page"] in invalid and i["rule"] in wf.STRUCTURAL_RULES)
    ]
    generated_current = (
        not wf.generated_issues(pages, snapshot["index"], snapshot["graph"])
        if snapshot["exists"]
        else False
    )
    coverage = {
        "wiki_dir": wf.WIKI_DIR,
        "pages_found": len(snapshot["pages"]),
        "pages_ingested": len(pages),
        "invalid_pages": [
            {"page": pid, "rules": sorted(rules)}
            for pid, rules in sorted(invalid.items())
        ],
        "anchors": counts,
        "freshness_basis": FRESHNESS_BASIS,
        "log_entries": len(entries),
        "index_and_graph_current": generated_current,
        "issues": other[:MAX_COVERAGE_ISSUES],
        "issues_truncated": max(0, len(other) - MAX_COVERAGE_ISSUES),
        "verification": "agent_derived; no human review",
    }
    rows = {
        "wiki_pages": page_rows,
        "wiki_claims": claim_rows,
        "wiki_anchors": anchor_rows,
        "wiki_log": log_rows,
    }
    return rows, coverage


def store(db, pid, rows):
    """Replace this project's wiki rows inside the caller's scan transaction."""
    existing = {
        r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if rows is None and not set(TABLES) & existing:
        return
    for statement in SCHEMA:
        db.execute(statement)
    for table in TABLES:
        db.execute("DELETE FROM " + table + " WHERE project_id=?", (pid,))
    if rows is None:
        return
    for table in TABLES:
        if rows[table]:
            width = len(rows[table][0]) + 1
            db.executemany(
                "INSERT INTO " + table + " VALUES(" + ",".join("?" * width) + ")",
                [(pid, *row) for row in rows[table]],
            )


def graph_items(db, *, include_content=False):
    """Wiki nodes and edges for the org-level export. Bodies only with include_content."""
    existing = {
        r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if not set(TABLES[:3]) <= existing:
        return [], []
    nodes, edges = [], []
    for row in db.execute("SELECT * FROM wiki_pages ORDER BY project_id, page_id"):
        page_node = "wiki:" + row["project_id"] + ":" + row["page_id"]
        node = {
            "id": page_node,
            "type": "WikiPage",
            "project_id": row["project_id"],
            "page_id": row["page_id"],
            "page_type": row["page_type"],
            "title": row["title"],
            "summary": row["summary"],
            "freshness": row["freshness"],
            "verification": "agent_derived",
        }
        if include_content:
            node["body"] = row["body"]
        nodes.append(node)
        edges.append(
            {"source": row["project_id"], "target": page_node, "type": "HAS_WIKI_PAGE"}
        )
        for ref in json.loads(row["related_pages"]):
            target = (
                "wiki-ref:" + ref
                if ":" in ref
                else "wiki:" + row["project_id"] + ":" + ref
            )
            edges.append(
                {
                    "source": page_node,
                    "target": target,
                    "type": "RELATED_TO",
                    "declared": True,
                }
            )
        for cap in json.loads(row["capability_ids"]):
            edges.append(
                {
                    "source": page_node,
                    "target": "capability:" + row["project_id"] + ":" + cap,
                    "type": "DESCRIBES",
                }
            )
    for row in db.execute(
        "SELECT * FROM wiki_claims ORDER BY project_id, page_id, claim_id"
    ):
        claim_node = (
            "wiki:" + row["project_id"] + ":" + row["page_id"] + "#" + row["claim_id"]
        )
        nodes.append(
            {
                "id": claim_node,
                "type": "WikiClaim",
                "kind": row["kind"],
                "statement": row["statement"],
                "freshness": row["freshness"],
            }
        )
        edges.append(
            {
                "source": "wiki:" + row["project_id"] + ":" + row["page_id"],
                "target": claim_node,
                "type": "HAS_CLAIM",
            }
        )
    for row in db.execute(
        "SELECT * FROM wiki_anchors ORDER BY project_id, page_id, claim_id, path"
    ):
        edges.append(
            {
                "source": "wiki:"
                + row["project_id"]
                + ":"
                + row["page_id"]
                + "#"
                + row["claim_id"],
                "target": "file:" + row["project_id"] + ":" + row["path"],
                "type": "ANCHORED_IN",
                "sha256": row["sha256"],
                "freshness": row["freshness"],
            }
        )
    return nodes, edges
