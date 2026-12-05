"""'org-context wiki fix': do every mechanical wiki chore, return only what needs judgment.

Mechanical, and therefore automatic:
  * seal new anchors (sha256 and snippet_sha256 from the current file);
  * follow anchored lines that moved or whose file changed elsewhere (the snippet hash proves
    the anchored text is byte-identical, so nothing is re-asserted);
  * fill id, page_type, generator, generated_at and source_commit;
  * append log.md entries for created, updated, refreshed and deleted pages;
  * rebuild index.md and graph.json.

Judgment, and therefore returned as work: authoring errors (with a fix hint per rule) and
claims whose anchored code really changed. A claim is re-sealed only through --confirm,
after someone has re-read the code.
"""

import json
from datetime import UTC, datetime

from . import wiki_format as wf
from . import wiki_fs
from .validation import validate_relpath
from .wiki_yaml import YamlSubsetError, dump
from .wiki_yaml import parse as parse_yaml

KEY_ORDER = (
    "id",
    "title",
    "page_type",
    "summary",
    "tags",
    "related_pages",
    "capability_ids",
    "source_commit",
    "generated_at",
    "generator",
    "reuse_steps",
    "claims",
)
CLAIM_ORDER = ("id", "kind", "statement", "anchors")
ANCHOR_ORDER = ("path", "lines", "sha256", "snippet_sha256")
STEP_ORDER = ("action", "step", "claims")


def _ordered(mapping, order):
    out = {k: mapping[k] for k in order if k in mapping}
    out.update({k: v for k, v in mapping.items() if k not in order})
    return out


def _canonical(meta):
    meta = _ordered(meta, KEY_ORDER)
    if isinstance(meta.get("claims"), list):
        claims = []
        for claim in meta["claims"]:
            if isinstance(claim, dict):
                claim = _ordered(claim, CLAIM_ORDER)
                if isinstance(claim.get("anchors"), list):
                    claim["anchors"] = [
                        _ordered(a, ANCHOR_ORDER) if isinstance(a, dict) else a
                        for a in claim["anchors"]
                    ]
            claims.append(claim)
        meta["claims"] = claims
    if isinstance(meta.get("reuse_steps"), list):
        meta["reuse_steps"] = [
            _ordered(s, STEP_ORDER) if isinstance(s, dict) else s
            for s in meta["reuse_steps"]
        ]
    return meta


def _recorded(graph_raw):
    """page id -> content digest from the last build, or None when there is no usable record."""
    try:
        graph = json.loads(graph_raw.decode("utf-8")) if graph_raw else None
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(graph, dict) or not isinstance(graph.get("nodes"), list):
        return None
    pages = {
        n["id"][len("page:") :]: n.get("content_sha256")
        for n in graph["nodes"]
        if isinstance(n, dict)
        and n.get("type") == "Page"
        and isinstance(n.get("id"), str)
    }
    if pages and not all(pages.values()):
        return None  # written before digests existed
    return pages


def _valid_lines(lines, line_count):
    return (
        isinstance(lines, list)
        and len(lines) == 2
        and all(type(n) is int for n in lines)
        and 1 <= lines[0] <= lines[1] <= line_count
    )


def _fix_anchor(anchor, hasher, confirm):
    """Apply the mechanical anchor update, if any. Returns a short description or None."""
    try:
        path = validate_relpath(anchor.get("path"), "anchor path", ValueError)
    except ValueError:
        return None
    if path == wf.CONTEXT_DIR or path.startswith(wf.CONTEXT_DIR + "/"):
        return None
    status, sha, line_count = hasher(path)
    if status != "ok":
        return None
    lines = anchor.get("lines")
    if lines is not None and not _valid_lines(lines, line_count):
        return None
    now = (
        wf.snippet_digest(hasher.lines(path)[lines[0] - 1 : lines[1]])
        if lines
        else None
    )
    if "sha256" not in anchor or confirm:
        anchor["sha256"] = sha
        if now:
            anchor["snippet_sha256"] = now
        else:
            anchor.pop("snippet_sha256", None)
        return f"{path}: confirmed" if confirm else f"{path}: sealed"
    if anchor["sha256"] == sha:
        if now and anchor.get("snippet_sha256") != now:
            added = "snippet_sha256" not in anchor
            anchor["snippet_sha256"] = now
            return f"{path}: snippet hash added" if added else f"{path}: lines resealed"
        return None
    snippet = anchor.get("snippet_sha256")
    if not (snippet and lines):
        return None
    found = wf.locate(hasher.lines(path), lines[0], lines[1] - lines[0] + 1, snippet)
    if found is None:
        return None  # the anchored text changed: a review item, never automatic
    anchor["sha256"] = sha
    if found != lines:
        anchor["lines"] = found
        return f"{path}: lines moved {lines[0]}-{lines[1]} -> {found[0]}-{found[1]}"
    return f"{path}: file changed elsewhere, anchor rehashed"


def _confirm_targets(confirm):
    targets: dict[str, set[str]] = {}
    errors: list[str] = []
    for item in confirm:
        page, sep, claim = item.partition("#")
        if (
            not sep
            or not wf.PAGE_ID.fullmatch(page)
            or not wf.CLAIM_ID.fullmatch(claim)
        ):
            errors.append(item)
            continue
        targets.setdefault(page, set()).add(claim)
    return targets, errors


def fix(root, *, head="unknown", confirm=(), now=None):
    snapshot = wiki_fs.load(root)
    if not snapshot["exists"]:
        raise ValueError("No .org-context/wiki directory under the root")
    now = now or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    hasher = wiki_fs.Hasher(root)
    recorded = _recorded(snapshot["graph"])
    entries, _ = wf.parse_log(snapshot["log"])
    latest = {}
    for entry in entries:
        latest[entry["page"]] = entry
    targets, bad_confirms = _confirm_targets(confirm)
    unmatched = {(p, c) for p, claims in targets.items() for c in claims}
    applied, log_lines, written = [], [], []
    for pid, raw in snapshot["pages"]:
        try:
            text = raw.decode("utf-8").replace("\r\n", "\n")
            split = wf._frontmatter(text)
            meta = parse_yaml(split[0], first_line=2) if split else None
        except (UnicodeDecodeError, YamlSubsetError):
            meta = None
        if not isinstance(meta, dict):
            continue  # lint reports why; nothing mechanical can be done
        original = json.dumps(meta, sort_keys=True)
        body = split[1]
        changes = []
        for key, value in (
            ("id", pid),
            ("page_type", wf.PAGE_DIRS[pid.split("/", 1)[0]]),
            ("generator", wf.GENERATOR_HINT),
        ):
            if key not in meta:
                meta[key] = value
                changes.append(f"filled {key}")
        moved = confirmed = False
        claims = meta.get("claims")
        for claim in claims if isinstance(claims, list) else []:
            if not isinstance(claim, dict) or not isinstance(
                claim.get("anchors"), list
            ):
                continue
            wanted = claim.get("id") in targets.get(pid, ())
            if wanted:
                unmatched.discard((pid, claim.get("id")))
            for anchor in claim["anchors"]:
                if not isinstance(anchor, dict):
                    continue
                change = _fix_anchor(anchor, hasher, wanted)
                if change:
                    changes.append(f"claim {claim.get('id')}: {change}")
                    moved = moved or "moved" in change or "rehashed" in change
                    confirmed = confirmed or wanted
        stamps = {k: meta.get(k) for k in ("generated_at", "source_commit")}
        meta.setdefault("generated_at", now)
        meta.setdefault("source_commit", head)
        page, _ = wf.parse_page(pid, _render(meta, body).encode("utf-8"))
        action = None
        if page is not None:
            last = latest.get(pid)
            digest = wf.content_digest(page)
            if last is None or last["action"] == "delete":
                action = "create" if last is None else "update"
            elif (
                recorded is not None and recorded.get(pid) != digest
            ) or None in stamps.values():
                action = "update"
            elif moved or confirmed:
                action = "refresh-anchors"
            elif last["at"] < str(stamps["generated_at"] or ""):
                action = "update"
        if action:
            meta["generated_at"], meta["source_commit"] = now, head
            log_lines.append(
                f"- {now} | {action} | {pid} | {meta['generator']} | {head}"
            )
            changes.append(f"logged {action}")
        else:
            for key, value in stamps.items():
                if value is None:
                    meta.pop(key)
                else:
                    meta[key] = value
        if json.dumps(meta, sort_keys=True) != original:
            wiki_fs._write_unchanged(
                root, f"{wf.WIKI_DIR}/{pid}.md", _render(meta, body), raw
            )
            written.append(f"{wf.WIKI_DIR}/{pid}.md")
        if changes:
            applied.append({"page": pid, "changes": changes})
    present = {pid for pid, _ in snapshot["pages"]}
    known = set(latest) | set(recorded or ())
    for pid in sorted(known - present):
        last = latest.get(pid)
        if last is None or last["action"] != "delete":
            log_lines.append(f"- {now} | delete | {pid} | {wf.GENERATOR_HINT} | {head}")
            applied.append({"page": pid, "changes": ["logged delete"]})
    unlogged = 0
    if log_lines:
        if snapshot["log"] is not None and len(snapshot["log"]) > wf.MAX_LOG_BYTES:
            # load() read only the first MAX_LOG_BYTES; appending to that prefix would cut the
            # log, and comparing it with the whole file reported a conflict on every run.
            unlogged = len(log_lines)
        else:
            _append_log(root, snapshot["log"], log_lines)
            written.append(wf.LOG_FILE)
    written += _rebuild(root)
    result = wiki_fs.lint(root)
    errors = list(result["errors"])
    if unlogged:
        errors.append(
            wf.issue(
                "L10",
                None,
                f"log.md is larger than {wf.MAX_LOG_BYTES} bytes, so {unlogged} log entries "
                "from this run were not appended; move older entries out of log.md and run "
                "'wiki fix' again",
            )
        )
    for item in bad_confirms:
        errors.append(
            wf.issue("L2", None, f"--confirm {item!r} must be <page-id>#<claim-id>")
        )
    for page_id, claim_id in sorted(unmatched):
        errors.append(wf.issue("L2", page_id, f"--confirm: claim {claim_id} not found"))
    return {
        **result,
        "ok": not errors,
        "errors": errors,
        "applied": applied,
        "written": written,
        "next_step": _next_step(errors, result["review"]),
    }


def _render(meta, body):
    return "---\n" + dump(_canonical(meta)) + "---\n" + body


def _append_log(root, raw, lines):
    current = raw.decode("utf-8", errors="replace").replace("\r\n", "\n") if raw else ""
    if not current.strip():
        current = "# Wiki log\n\n"
    elif not current.endswith("\n"):
        current += "\n"
    wiki_fs._write_unchanged(root, wf.LOG_FILE, current + "\n".join(lines) + "\n", raw)


def _rebuild(root):
    snapshot = wiki_fs.load(root)
    pages, _, _, _ = wf.check_wiki(snapshot, wiki_fs.Hasher(root))
    written = []
    for relative, text, current in (
        (wf.INDEX_FILE, wf.build_index(pages), snapshot["index"]),
        (wf.GRAPH_FILE, wf.build_graph(pages), snapshot["graph"]),
    ):
        if wf._normalized(current) != text:
            wiki_fs._write_unchanged(root, relative, text, current)
            written.append(relative)
    return written


def _next_step(errors, to_review):
    if errors:
        return "Fix each error (every rule has a fix hint), then run 'org-context wiki fix' again."
    if to_review:
        return (
            "Re-read the code behind each review item; confirm with --confirm <page-id>#<claim-id> "
            "or edit/delete the claim, then run 'org-context wiki fix' again."
        )
    return "Nothing left to do. Rescan the root so the MCP server serves the current pages."


def summary_text(result, root_label="."):
    """A short report for hooks and session context: only what changed or needs attention."""
    counts = result["anchors"]
    head = f"org-context wiki: {result['pages']} pages, {result['claims']} claims"
    lines = []
    for item in result["applied"]:
        lines.append(f"  fixed {item['page']}: " + "; ".join(item["changes"]))
    for err in result["errors"]:
        hint = RULE_HINTS.get(err["rule"], "")
        where = f"{err['page']}: " if err["page"] else ""
        lines.append(
            f"  ERROR [{err['rule']}] {where}{err['detail']}"
            + (f" -> {hint}" if hint else "")
        )
    for item in result["review"]:
        span = item["lines_when_written"]
        at = f" lines {span[0]}-{span[1]}" if span else ""
        target = f"{item['page']}#{item['claim']}"
        if item["rule"] == "L13":
            action = (
                f"Read: org-context wiki audit {root_label} --page {item['page']}; extend the "
                "lines or reword the statement"
            )
        else:
            action = (
                f"After re-reading: org-context wiki fix {root_label} --confirm {target} "
                "(or edit/delete the claim)"
            )
        lines.append(
            f'  REVIEW [{item["rule"]}] {target}: "{item["statement"]}" '
            f"({item['path']}{at}): {item['detail'].split(': ', 1)[-1]}. {action}"
        )
    stale = counts["stale"] + counts["missing"]
    state = "all current" if not stale else f"{stale} stale or missing"
    if result["review"]:
        state += f", {len(result['review'])} to review"
    if not lines:
        return f"{head}, {state}. Nothing to do."
    return "\n".join([f"{head}, {state}."] + lines)


RULE_HINTS = {rule: fix for rule, (_, fix) in wf.RULES.items()}
