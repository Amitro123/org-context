"""Agent-written project wiki: page format, lint rules, and deterministic index/graph builders.

Pure functions only. File access is done by ``wiki_fs`` and handed in as bytes or a hasher, so the
same rules run in ``wiki lint`` (author side) and during ``scan`` (consumer side).

Every factual statement in a page is a claim anchored to a repository file by path and SHA-256.
Page text is agent-derived and untrusted; nothing here treats it as instructions.
"""

import hashlib
import json
import re
import unicodedata
from datetime import datetime
from typing import Any

from .validation import SCOPED_CAP_ID, validate_relpath
from .wiki_yaml import YamlSubsetError
from .wiki_yaml import parse as parse_yaml

CONTEXT_DIR = ".org-context"
WIKI_DIR = CONTEXT_DIR + "/wiki"
GRAPH_FILE = CONTEXT_DIR + "/graph.json"
INDEX_FILE = WIKI_DIR + "/index.md"
LOG_FILE = WIKI_DIR + "/log.md"
GRAPH_SCHEMA = "org-context-wiki-graph/1"
GENERATOR_HINT = "org-context-wiki@1"

PAGE_TYPES = {
    "blueprint": "blueprints",
    "capability": "capabilities",
    "component": "components",
    "integration": "integrations",
}
PAGE_DIRS = {v: k for k, v in PAGE_TYPES.items()}
CLAIM_KINDS = (
    "declares",
    "implements",
    "configures",
    "depends_on",
    "documents",
    "invokes",
)
REUSE_ACTIONS = ("reuse", "adapt", "create", "verify", "approval_required")
SECTIONS = ("Summary", "Facts", "How to reuse", "Unknowns")
LOG_ACTIONS = ("create", "update", "refresh-anchors", "delete")

MAX_PAGE_BYTES = 32_768
MAX_PAGES = 200
MAX_CLAIMS = 50
MAX_ANCHORS = 10
MAX_REUSE_STEPS = 20
MAX_LIST = 30
MAX_LOG_BYTES = 512_000
MAX_ANCHOR_FILE_BYTES = 4_000_000
MAX_ANCHOR_FILES = 1_000
MAX_ANCHOR_TOTAL_BYTES = 64_000_000
MAX_FRONTMATTER_LINES = 600

PAGE_ID = re.compile(
    r"^(blueprints|capabilities|components|integrations)/[a-z0-9][a-z0-9-]{0,79}$"
)
EXTERNAL_PAGE = re.compile(
    r"^([A-Za-z0-9._-]{1,100}):((?:blueprints|capabilities|components|integrations)/[a-z0-9][a-z0-9-]{0,79})$"
)
CLAIM_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
COMMIT = re.compile(r"^[0-9a-f]{40,64}$")
GENERATOR = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}@[0-9]{1,6}$")
TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
TAG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._/+-]{0,39}$")
MARKER = re.compile(r"\[claim:([^\]\s]{1,60})\]")
HEADING = re.compile(r"^#{1,6}(?:\s|$)")
FENCE = re.compile(r"^\s*(```|~~~)")
ABSENCE = re.compile(
    r"\b(not used|unused|does not exist|doesn't exist|do not exist|not deployed|"
    r"no longer used|is absent|are absent|not present)\b",
    re.IGNORECASE,
)
FENCE_MARKERS = ("<<UNTRUSTED", "<<END UNTRUSTED")
LOG_LINE = re.compile(
    r"^- (\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z) \| ("
    + "|".join(re.escape(a) for a in LOG_ACTIONS)
    + r") \| (\S+) \| (\S+) \| (\S+)$"
)
_BIDI = frozenset(
    [
        0x200B,
        0x200C,
        0x200D,
        0x200E,
        0x200F,
        *range(0x202A, 0x202F),
        0x2060,
        *range(0x2066, 0x206A),
        0xFEFF,
    ]
)

# Keys 'wiki fix' fills in, so an author never writes them by hand.
FIXABLE_KEYS = frozenset(
    ["id", "page_type", "source_commit", "generated_at", "generator"]
)
FRONTMATTER_KEYS = {
    "id": True,
    "title": True,
    "page_type": True,
    "summary": True,
    "claims": True,
    "source_commit": True,
    "generated_at": True,
    "generator": True,
    "tags": False,
    "related_pages": False,
    "capability_ids": False,
    "reuse_steps": False,
}

# Rule id -> (what it checks, how an agent fixes it). Reports carry the entries for rules that fired.
RULES = {
    "L1": (
        "page structure: frontmatter parses, required keys, enums, id matches path",
        "Fix the frontmatter; the 'detail' names the key and line. id must equal the path under .org-context/wiki without .md.",
    ),
    "L2": (
        "claims: unique ids, kind, statement length, 1..10 anchors each",
        "Each claim needs id, kind, statement (<=300 chars) and anchors with path and lines; 'org-context wiki fix' fills the hashes.",
    ),
    "L3": (
        "anchor path: relative, inside the root, not under .org-context/, not a symlink, file exists",
        "Anchor a real repository file. If the file was moved or deleted, re-read where the code went and update or delete the claim.",
    ),
    "L4": (
        "anchored content is unchanged (moved lines are refreshed by 'wiki fix')",
        "Re-read the anchored lines. If the claim still holds, run 'org-context wiki fix <root> --confirm <page-id>#<claim-id>'; otherwise edit or delete the claim and run 'wiki fix'.",
    ),
    "L5": (
        "anchor lines lie within the file and match snippet_sha256",
        "Correct 'lines' (1-based, inclusive), then run 'org-context wiki fix <root>' to reseal the anchor.",
    ),
    "L6": (
        "body claim markers: every ## Facts bullet carries [claim:<id>] and every marker exists",
        "Write ## Facts as '- sentence [claim:id]' bullets; move unanchored text to ## Unknowns.",
    ),
    "L7": (
        "body sections and size limits",
        "Use only ## Summary, ## Facts, ## How to reuse, ## Unknowns, in that order; keep the page under 32 KiB.",
    ),
    "L8": (
        "no absence claims",
        "Absence is never a fact. State what was observed, or put the open question under ## Unknowns.",
    ),
    "L9": (
        "related_pages resolve",
        "Link only existing page ids, or '<project-name>:<page-id>' for another project.",
    ),
    "L10": (
        "log.md format and coverage",
        "Run 'org-context wiki fix <root>'. It appends log entries for changed pages.",
    ),
    "L11": (
        "index.md and graph.json are up to date",
        "Run 'org-context wiki fix <root>'.",
    ),
    "L12": (
        "no control characters or MCP fence markers",
        "Remove bidi/zero-width/control characters and any '<<UNTRUSTED' or '<<END UNTRUSTED' text.",
    ),
    "L13": (
        "code-like terms and quoted phrases of a statement occur in its anchored lines",
        (
            "Read the anchored lines. Extend 'lines' to cover the code the statement names, or "
            "reword the statement so it names only what the lines show, then run 'org-context "
            "wiki fix'. Only backticked, snake_case, CamelCase, UPPER_CASE, name() and "
            "double-quoted terms are checked; counts and paraphrases still need a reader "
            "('org-context wiki audit')."
        ),
    ),
}
# Rules that make a page unusable. Anchor freshness (L3 file state, L4, L5) is a status at scan time.
STRUCTURAL_RULES = frozenset(["L1", "L2", "L6", "L7", "L8", "L12"])


def issue(rule, page, detail, *, level="error"):
    return {"rule": rule, "page": page, "detail": detail, "level": level}


def review(rule, page, claim, anchor, detail):
    """A claim whose anchored code changed: only a reader can say whether it still holds."""
    return {
        **issue(rule, page, detail, level="review"),
        "claim": claim["id"],
        "statement": claim["statement"],
        "path": anchor["path"],
        "lines_when_written": anchor["lines"],
        "next_step": (
            "Re-read the anchored code. If the claim still holds: "
            f"org-context wiki fix <root> --confirm {page}#{claim['id']}. "
            "Otherwise edit or delete the claim, then run org-context wiki fix <root>."
        ),
    }


def _hidden_characters(text):
    for ch in text:
        cp = ord(ch)
        if cp in _BIDI:
            return True
        if unicodedata.category(ch) in ("Cc", "Cf", "Cs") and ch not in "\n\t\r":
            return True
    return False


def _text(value, label, max_len, page, issues, rule="L1", *, required=True):
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > max_len:
        issues.append(
            issue(rule, page, f"{label} must be text of 1..{max_len} characters")
        )
        return None
    return value.strip()


def _string_list(value, label, page, issues, pattern=None, *, max_items=MAX_LIST):
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > max_items:
        issues.append(
            issue("L1", page, f"{label} must be a list of at most {max_items} items")
        )
        return []
    out = []
    for item in value:
        if not isinstance(item, str) or (pattern and not pattern.fullmatch(item)):
            issues.append(
                issue("L1", page, f"{label} has an invalid item: {str(item)[:80]!r}")
            )
            continue
        if item not in out:
            out.append(item)
    return out


def _anchors(value, page, claim_id, issues):
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_ANCHORS:
        issues.append(
            issue(
                "L2",
                page,
                f"claim {claim_id}: anchors must list 1..{MAX_ANCHORS} files",
            )
        )
        return []
    out: list[dict[str, Any]] = []
    for raw in value:
        if not isinstance(raw, dict) or set(raw) - {
            "path",
            "sha256",
            "lines",
            "snippet_sha256",
        }:
            issues.append(
                issue(
                    "L2",
                    page,
                    f"claim {claim_id}: an anchor takes path, sha256 and optional lines and snippet_sha256 only",
                )
            )
            continue
        try:
            path = validate_relpath(raw.get("path"), "anchor path", ValueError)
        except ValueError as exc:
            issues.append(issue("L3", page, f"claim {claim_id}: {exc}"))
            continue
        if path == CONTEXT_DIR or path.startswith(CONTEXT_DIR + "/"):
            issues.append(
                issue(
                    "L3",
                    page,
                    f"claim {claim_id}: anchors cannot point into {CONTEXT_DIR}/",
                )
            )
            continue
        sha = raw.get("sha256")
        if sha is None:
            issues.append(
                issue(
                    "L2",
                    page,
                    f"claim {claim_id}: anchor {path} is not sealed yet; run 'org-context wiki fix'",
                )
            )
            continue
        if not isinstance(sha, str) or not SHA256.fullmatch(sha):
            issues.append(
                issue(
                    "L2",
                    page,
                    f"claim {claim_id}: sha256 of {path} must be 64 lowercase hex characters",
                )
            )
            continue
        lines = raw.get("lines")
        if lines is not None and not (
            isinstance(lines, list)
            and len(lines) == 2
            and all(type(n) is int and n >= 1 for n in lines)
            and lines[0] <= lines[1]
        ):
            issues.append(
                issue(
                    "L2",
                    page,
                    f"claim {claim_id}: lines must be [start, end], 1-based, start <= end",
                )
            )
            continue
        snippet = raw.get("snippet_sha256")
        if snippet is not None and (
            lines is None
            or not isinstance(snippet, str)
            or not SHA256.fullmatch(snippet)
        ):
            issues.append(
                issue(
                    "L2",
                    page,
                    f"claim {claim_id}: snippet_sha256 needs lines and 64 lowercase hex characters",
                )
            )
            continue
        if any(a["path"] == path for a in out):
            issues.append(
                issue(
                    "L2",
                    page,
                    f"claim {claim_id}: {path} is anchored twice; use one range that covers "
                    "both, or split the claim in two",
                )
            )
            continue
        out.append(
            {"path": path, "sha256": sha, "lines": lines, "snippet_sha256": snippet}
        )
    return out


def _claims(value, page, issues):
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_CLAIMS:
        issues.append(issue("L2", page, f"claims must list 1..{MAX_CLAIMS} claims"))
        return []
    out = []
    seen = set()
    for raw in value:
        if not isinstance(raw, dict) or set(raw) - {
            "id",
            "kind",
            "statement",
            "anchors",
        }:
            issues.append(
                issue("L2", page, "a claim takes id, kind, statement and anchors only")
            )
            continue
        cid = raw.get("id")
        if not isinstance(cid, str) or not CLAIM_ID.fullmatch(cid):
            issues.append(issue("L2", page, f"invalid claim id {str(cid)[:60]!r}"))
            continue
        if cid in seen:
            issues.append(issue("L2", page, f"duplicate claim id {cid}"))
            continue
        seen.add(cid)
        kind = raw.get("kind")
        if kind not in CLAIM_KINDS:
            issues.append(
                issue(
                    "L2",
                    page,
                    f"claim {cid}: kind must be one of {', '.join(CLAIM_KINDS)}",
                )
            )
            continue
        statement = _text(
            raw.get("statement"), f"claim {cid} statement", 300, page, issues, "L2"
        )
        if statement is None:
            continue
        if ABSENCE.search(statement):
            issues.append(issue("L8", page, f"claim {cid} states an absence"))
        anchors = _anchors(raw.get("anchors"), page, cid, issues)
        if anchors:
            out.append(
                {"id": cid, "kind": kind, "statement": statement, "anchors": anchors}
            )
    return out


def _reuse_steps(value, claim_ids, page, issues):
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_REUSE_STEPS:
        issues.append(
            issue(
                "L1",
                page,
                f"reuse_steps must be a list of at most {MAX_REUSE_STEPS} steps",
            )
        )
        return []
    out = []
    for raw in value:
        if not isinstance(raw, dict) or set(raw) - {"action", "step", "claims"}:
            issues.append(
                issue(
                    "L1",
                    page,
                    "a reuse step takes action, step and optional claims only",
                )
            )
            continue
        if raw.get("action") not in REUSE_ACTIONS:
            issues.append(
                issue(
                    "L1",
                    page,
                    f"reuse step action must be one of {', '.join(REUSE_ACTIONS)}",
                )
            )
            continue
        step = _text(raw.get("step"), "reuse step", 300, page, issues)
        refs = _string_list(
            raw.get("claims"),
            "reuse step claims",
            page,
            issues,
            CLAIM_ID,
            max_items=MAX_ANCHORS,
        )
        for ref in refs:
            if ref not in claim_ids:
                issues.append(
                    issue("L6", page, f"reuse step cites unknown claim {ref}")
                )
        if step is not None:
            out.append({"action": raw["action"], "step": step, "claims": refs})
    return out


def _frontmatter(text):
    """Split '---' frontmatter from the body. Returns (frontmatter, body, body_first_line) or None."""
    if not text.startswith("---\n"):
        return None
    end = text.find("\n---\n", 3)
    if end == -1:
        if text.endswith("\n---"):
            end = len(text) - 4
        else:
            return None
    front = text[4 : end + 1]
    body = text[end + 5 :]
    return front, body, front.count("\n") + 3


def _body(body, first_line, claim_ids, page, issues):
    """Validate sections and claim markers; return (sections present, cited claim ids)."""
    sections: list[str] = []
    current = None
    in_code = False
    bullets = []  # (line number, text) for ## Facts bullets
    cited = set()
    for offset, line in enumerate(body.split("\n")):
        number = first_line + offset
        if FENCE.match(line):
            if current == "Facts":
                issues.append(
                    issue(
                        "L6",
                        page,
                        f"line {number}: code blocks are not allowed in ## Facts",
                    )
                )
            in_code = not in_code
            continue
        for marker in MARKER.findall(line):
            if marker not in claim_ids:
                issues.append(
                    issue(
                        "L6",
                        page,
                        f"line {number}: unknown claim marker [claim:{marker}]",
                    )
                )
            else:
                cited.add(marker)
        if in_code:
            continue
        if HEADING.match(line):
            name = line[3:].strip() if line.startswith("## ") else None
            if name not in SECTIONS:
                issues.append(
                    issue(
                        "L7",
                        page,
                        f"line {number}: heading {line.strip()[:60]!r} is not an allowed section",
                    )
                )
                continue
            if name in sections or (
                sections and SECTIONS.index(name) < SECTIONS.index(sections[-1])
            ):
                issues.append(
                    issue(
                        "L7",
                        page,
                        f"line {number}: section ## {name} is repeated or out of order",
                    )
                )
                continue
            sections.append(name)
            current = name
            continue
        if not line.strip():
            continue
        if current is None:
            issues.append(
                issue("L7", page, f"line {number}: text before the first section")
            )
        elif current == "Facts":
            if re.match(r"^[-*] ", line):
                bullets.append([number, line])
            elif bullets and re.match(r"^\s{2,}\S", line):
                bullets[-1][1] += " " + line.strip()
            else:
                issues.append(
                    issue("L6", page, f"line {number}: ## Facts must be a bullet list")
                )
    if in_code:
        issues.append(issue("L7", page, "unterminated code block"))
    if "Facts" not in sections:
        issues.append(issue("L7", page, "missing ## Facts section"))
    for number, text in bullets:
        if not MARKER.search(text):
            issues.append(
                issue(
                    "L6",
                    page,
                    f"line {number}: Facts bullet has no [claim:<id>] marker",
                )
            )
        if ABSENCE.search(MARKER.sub("", text)):
            issues.append(
                issue("L8", page, f"line {number}: Facts bullet states an absence")
            )
    return sections, cited


def parse_page(page_path_id, raw):
    """Parse and structurally validate one page. Returns (page or None, issues).

    page_path_id is the id derived from the file path; raw is the file's bytes.
    """
    issues = []
    pid = page_path_id
    if len(raw) > MAX_PAGE_BYTES:
        return None, [issue("L7", pid, f"page is larger than {MAX_PAGE_BYTES} bytes")]
    try:
        text = raw.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError:
        return None, [issue("L1", pid, "page is not valid UTF-8")]
    if _hidden_characters(text):
        issues.append(
            issue("L12", pid, "page contains bidi, zero-width or control characters")
        )
    if any(m in text for m in FENCE_MARKERS):
        issues.append(issue("L12", pid, "page contains an MCP fence marker"))
    split = _frontmatter(text)
    if split is None:
        return None, issues + [
            issue(
                "L1",
                pid,
                "page must start with a '---' frontmatter block closed by '---'",
            )
        ]
    front, body, body_line = split
    if front.count("\n") > MAX_FRONTMATTER_LINES:
        return None, issues + [issue("L7", pid, "frontmatter is too long")]
    try:
        meta = parse_yaml(front, first_line=2)
    except YamlSubsetError as exc:
        return None, issues + [issue("L1", pid, "frontmatter " + str(exc))]
    for key, required in FRONTMATTER_KEYS.items():
        if required and key not in meta:
            hint = " (run 'org-context wiki fix')" if key in FIXABLE_KEYS else ""
            issues.append(issue("L1", pid, f"missing frontmatter key '{key}'{hint}"))
    for key in sorted(set(meta) - set(FRONTMATTER_KEYS)):
        issues.append(issue("L1", pid, f"unknown frontmatter key '{key}'"))
    if meta.get("id") != pid:
        issues.append(
            issue(
                "L1",
                pid,
                "id must equal the page path under .org-context/wiki without .md",
            )
        )
    page_type = meta.get("page_type")
    if page_type not in PAGE_TYPES:
        issues.append(
            issue("L1", pid, "page_type must be one of " + ", ".join(PAGE_TYPES))
        )
    elif PAGE_TYPES[page_type] != pid.split("/", 1)[0]:
        issues.append(
            issue(
                "L1", pid, f"a {page_type} page belongs under {PAGE_TYPES[page_type]}/"
            )
        )
    title = _text(meta.get("title"), "title", 120, pid, issues)
    summary = _text(meta.get("summary"), "summary", 400, pid, issues)
    if summary and ABSENCE.search(summary):
        issues.append(issue("L8", pid, "summary states an absence"))
    commit = meta.get("source_commit")
    if not isinstance(commit, str) or not (
        commit == "unknown" or COMMIT.fullmatch(commit)
    ):
        issues.append(
            issue("L1", pid, "source_commit must be a full commit hash or 'unknown'")
        )
    generated_at = meta.get("generated_at")
    if not _valid_timestamp(generated_at):
        issues.append(
            issue(
                "L1", pid, "generated_at must be a UTC time like 2026-01-31T12:00:00Z"
            )
        )
    generator = meta.get("generator")
    if not isinstance(generator, str) or not GENERATOR.fullmatch(generator):
        issues.append(issue("L1", pid, f"generator must look like {GENERATOR_HINT}"))
    tags = _string_list(meta.get("tags"), "tags", pid, issues, TAG, max_items=20)
    related = []
    for ref in _string_list(meta.get("related_pages"), "related_pages", pid, issues):
        if PAGE_ID.fullmatch(ref) or EXTERNAL_PAGE.fullmatch(ref):
            if ref != pid:
                related.append(ref)
        else:
            issues.append(
                issue(
                    "L9",
                    pid,
                    f"related page {ref[:80]!r} is not a page id or '<project>:<page-id>'",
                )
            )
    capability_ids = _string_list(
        meta.get("capability_ids"),
        "capability_ids",
        pid,
        issues,
        SCOPED_CAP_ID,
        max_items=20,
    )
    claims = _claims(meta.get("claims"), pid, issues)
    claim_ids = {c["id"] for c in claims}
    reuse_steps = _reuse_steps(meta.get("reuse_steps"), claim_ids, pid, issues)
    sections, cited = _body(body, body_line, claim_ids, pid, issues)
    if page_type == "blueprint":
        if not reuse_steps:
            issues.append(
                issue(
                    "L1", pid, "a blueprint page needs at least one reuse_steps entry"
                )
            )
        if "Unknowns" not in sections:
            issues.append(
                issue("L7", pid, "a blueprint page needs a ## Unknowns section")
            )
    for cid in sorted(claim_ids - cited):
        issues.append(
            issue("L6", pid, f"claim {cid} is not cited in the body", level="warning")
        )
    if any(i["level"] == "error" and i["rule"] in STRUCTURAL_RULES for i in issues):
        return None, issues
    return {
        "id": pid,
        "title": title,
        "page_type": page_type,
        "summary": summary,
        "tags": tags,
        "related_pages": related,
        "capability_ids": capability_ids,
        "source_commit": commit,
        "generated_at": generated_at,
        "generator": generator,
        "claims": claims,
        "reuse_steps": reuse_steps,
        "sections": sections,
        "body": body,
    }, issues


def _valid_timestamp(value):
    if not isinstance(value, str) or not TIMESTAMP.fullmatch(value):
        return False
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return False
    return True


def snippet_digest(lines):
    """sha256 of anchored lines: line endings normalised, joined with newlines."""
    return hashlib.sha256(b"\n".join(lines)).hexdigest()


def locate(lines, start, length, digest):
    """Find a window of `length` lines hashing to digest, nearest to `start` (1-based)."""
    if length > len(lines):
        return None
    positions = sorted(
        range(len(lines) - length + 1), key=lambda i: (abs(i + 1 - start), i)
    )
    for i in positions:
        if snippet_digest(lines[i : i + length]) == digest:
            return [i + 1, i + length]
    return None


def _anchor_state(page, claim, anchor, hasher, issues):
    status, sha, line_count = hasher(anchor["path"])
    where = f"claim {claim['id']}: {anchor['path']}"
    lines = anchor["lines"]
    state = {"current_sha256": sha, "line_count": line_count, "current_lines": lines}
    if status in ("too_large", "budget_exceeded"):
        issues.append(
            issue(
                "L3",
                page,
                where + f" was not hashed ({status.replace('_', ' ')})",
                level="warning",
            )
        )
        return {**state, "freshness": "unchecked", "current_lines": None}
    if status != "ok":
        issues.append(
            review("L3", page, claim, anchor, where + f" is {status.replace('_', ' ')}")
        )
        return {**state, "freshness": "missing", "current_lines": None}
    if lines and lines[1] > line_count and sha == anchor["sha256"]:
        issues.append(issue("L5", page, where + f" has {line_count} lines"))
        return {**state, "freshness": "stale"}
    snippet = anchor["snippet_sha256"]
    if sha == anchor["sha256"]:
        if (
            snippet
            and snippet_digest(hasher.lines(anchor["path"])[lines[0] - 1 : lines[1]])
            != snippet
        ):
            issues.append(
                issue(
                    "L5",
                    page,
                    where
                    + " snippet_sha256 does not match the anchored lines; run 'org-context wiki fix' to reseal",
                )
            )
            # The two hashes disagree, so the seal proves nothing about these lines: a lead to
            # re-check, never current (a current claim's reuse step skips verification).
            return {**state, "freshness": "stale"}
        return {**state, "freshness": "current"}
    found = (
        locate(hasher.lines(anchor["path"]), lines[0], lines[1] - lines[0] + 1, snippet)
        if snippet
        else None
    )
    if found is None:
        issues.append(
            review(
                "L4",
                page,
                claim,
                anchor,
                where + " changed since the claim was written",
            )
        )
        return {**state, "freshness": "stale", "current_lines": None}
    moved = "" if found == lines else f", now at lines {found[0]}-{found[1]}"
    issues.append(
        issue(
            "L4",
            page,
            where
            + f" changed elsewhere; the anchored lines are unchanged{moved}. 'wiki fix' refreshes it.",
            level="warning",
        )
    )
    return {**state, "freshness": "current", "current_lines": found}


def anchor_states(pages, hasher):
    """Compare every anchor with the current file. Returns (states, issues).

    states maps (page id, claim id, path) to {"freshness", "current_sha256", "line_count",
    "current_lines"}, where freshness is current | stale | missing | unchecked. An anchor whose
    file changed stays current when its snippet_sha256 still matches the anchored lines, at the
    same or a nearby position (current_lines says where). hasher(path) returns
    (status, sha256, line_count); hasher.lines(path) returns the file's normalised lines.
    """
    states = {}
    issues: list[dict] = []
    for page in pages:
        for claim in page["claims"]:
            for anchor in claim["anchors"]:
                states[(page["id"], claim["id"], anchor["path"])] = _anchor_state(
                    page["id"], claim, anchor, hasher, issues
                )
    return states, issues


FRESHNESS_ORDER = ("current", "unchecked", "stale", "missing")


def worst(values):
    return max(values, key=FRESHNESS_ORDER.index, default="current")


def link_issues(pages):
    ids = {p["id"] for p in pages}
    return [
        issue(
            "L9",
            page["id"],
            f"related page {ref} does not exist in this wiki",
            level="warning",
        )
        for page in pages
        for ref in page["related_pages"]
        if ":" not in ref and ref not in ids
    ]


def parse_log(raw):
    """Parse log.md. Returns (entries, issues)."""
    if raw is None:
        return [], [issue("L10", None, "missing .org-context/wiki/log.md")]
    if len(raw) > MAX_LOG_BYTES:
        return [], [issue("L10", None, f"log.md is larger than {MAX_LOG_BYTES} bytes")]
    try:
        text = raw.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError:
        return [], [issue("L10", None, "log.md is not valid UTF-8")]
    entries = []
    issues = []
    if _hidden_characters(text) or any(m in text for m in FENCE_MARKERS):
        issues.append(
            issue(
                "L12", None, "log.md contains control characters or an MCP fence marker"
            )
        )
    for number, line in enumerate(text.split("\n"), start=1):
        if not line.strip() or line == "# Wiki log":
            continue
        match = LOG_LINE.fullmatch(line)
        if (
            not match
            or not _valid_timestamp(match.group(1))
            or not PAGE_ID.fullmatch(match.group(3))
            or not GENERATOR.fullmatch(match.group(4))
            or not (match.group(5) == "unknown" or COMMIT.fullmatch(match.group(5)))
        ):
            issues.append(
                issue(
                    "L10", None, f"log.md line {number} does not match the log format"
                )
            )
            continue
        entries.append(
            {
                "at": match.group(1),
                "action": match.group(2),
                "page": match.group(3),
                "generator": match.group(4),
                "commit": match.group(5),
            }
        )
    return entries, issues


def log_issues(entries, pages, page_files):
    """Coverage rules: each page has an entry no older than its generated_at; deletes match files."""
    issues = []
    latest: dict[str, dict[str, str]] = {}
    for entry in entries:
        if entry["page"] not in latest or entry["at"] >= latest[entry["page"]]["at"]:
            latest[entry["page"]] = entry
    for page in pages:
        last = latest.get(page["id"])
        if last is None:
            issues.append(issue("L10", page["id"], "page has no log.md entry"))
        elif last["action"] == "delete":
            issues.append(
                issue(
                    "L10",
                    page["id"],
                    "page exists but its latest log entry is 'delete'",
                )
            )
        elif last["at"] < page["generated_at"]:
            issues.append(
                issue("L10", page["id"], "latest log entry is older than generated_at")
            )
    for pid, last in sorted(latest.items()):
        if pid not in page_files and last["action"] != "delete":
            issues.append(
                issue(
                    "L10",
                    pid,
                    "logged page does not exist and was not logged as deleted",
                    level="warning",
                )
            )
    return issues


def content_digest(page):
    """What the author wrote, minus bookkeeping 'wiki fix' maintains (time, commit, file hashes).

    Moving anchored code keeps the digest; editing text, claims or anchored lines changes it.
    """
    claims = [
        {
            "id": c["id"],
            "kind": c["kind"],
            "statement": c["statement"],
            "anchors": [
                [a["path"], a["lines"], a["snippet_sha256"] or a["sha256"]]
                for a in c["anchors"]
            ],
        }
        for c in page["claims"]
    ]
    for claim in claims:
        for anchor in claim["anchors"]:
            if anchor[1] is not None and anchor[2]:
                anchor[1] = None  # a snippet identifies the lines wherever they move
    payload = {
        k: page[k]
        for k in (
            "title",
            "page_type",
            "summary",
            "tags",
            "related_pages",
            "capability_ids",
            "reuse_steps",
            "body",
        )
    }
    payload["claims"] = claims
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def build_index(pages):
    lines = [
        "# Context wiki index",
        "",
        "Generated by `org-context wiki build`. Do not edit by hand.",
    ]
    for page_type in sorted(PAGE_TYPES):
        group = sorted(
            (p for p in pages if p["page_type"] == page_type), key=lambda p: p["id"]
        )
        if not group:
            continue
        lines += ["", "## " + PAGE_TYPES[page_type].capitalize(), ""]
        for p in group:
            lines.append(
                f"- [{p['title']}]({p['id']}.md) (`{p['id']}`): {p['summary']} Claims: {len(p['claims'])}."
            )
    return "\n".join(lines) + "\n"


def build_graph(pages):
    nodes: dict[str, dict[str, Any]] = {}
    edges = []

    def node(nid, **attrs):
        nodes.setdefault(nid, {"id": nid, **attrs})

    ids = {p["id"] for p in pages}
    for p in sorted(pages, key=lambda p: p["id"]):
        page_node = "page:" + p["id"]
        node(
            page_node,
            type="Page",
            page_type=p["page_type"],
            title=p["title"],
            summary=p["summary"],
            tags=p["tags"],
            content_sha256=content_digest(p),
        )
        for claim in p["claims"]:
            claim_node = f"claim:{p['id']}#{claim['id']}"
            node(
                claim_node,
                type="Claim",
                kind=claim["kind"],
                statement=claim["statement"],
            )
            edges.append(
                {"source": page_node, "target": claim_node, "type": "HAS_CLAIM"}
            )
            for anchor in claim["anchors"]:
                node("file:" + anchor["path"], type="File", path=anchor["path"])
                edges.append(
                    {
                        "source": claim_node,
                        "target": "file:" + anchor["path"],
                        "type": "ANCHORED_IN",
                        "sha256": anchor["sha256"],
                        "lines": anchor["lines"],
                    }
                )
        for ref in p["related_pages"]:
            if ":" in ref:
                node("page:" + ref, type="ExternalPage")
            elif ref not in ids:
                continue
            edges.append(
                {
                    "source": page_node,
                    "target": "page:" + ref,
                    "type": "RELATED_TO",
                    "declared": True,
                }
            )
        for cap in p["capability_ids"]:
            node("capability:" + cap, type="Capability", capability_id=cap)
            edges.append(
                {
                    "source": page_node,
                    "target": "capability:" + cap,
                    "type": "DESCRIBES",
                }
            )
    edges.sort(key=lambda e: (e["source"], e["type"], e["target"]))
    graph = {
        "schema_version": GRAPH_SCHEMA,
        "semantics": "agent-derived wiki claims anchored to files by sha256; not reviewed",
        "nodes": [nodes[k] for k in sorted(nodes)],
        "edges": edges,
    }
    return json.dumps(graph, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _normalized(raw):
    if raw is None:
        return None
    try:
        return raw.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError:
        return None


def _mechanical(issues):
    """Bookkeeping drift that 'wiki fix' repairs: reported, never blocking."""
    return [
        {**i, "level": "warning"} if i["rule"] in ("L10", "L11") else i for i in issues
    ]


def generated_issues(pages, index_raw, graph_raw):
    return _mechanical(_generated_issues(pages, index_raw, graph_raw))


def _generated_issues(pages, index_raw, graph_raw):
    issues = []
    if _normalized(index_raw) != build_index(pages):
        issues.append(issue("L11", None, "index.md is missing or out of date"))
    if _normalized(graph_raw) != build_graph(pages):
        issues.append(issue("L11", None, "graph.json is missing or out of date"))
    return issues


# --- L13: does the anchored text contain what the statement names? -----------------------------

_CODE_SPAN = re.compile(r"`([^`]{1,120})`")
_QUOTED = re.compile(r"[\"\u201c]([^\"\u201c\u201d]{2,80})[\"\u201d]")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_DOTTED = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+\b")
_CALL = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\(")
_CODE_WORD = re.compile(
    r"\b(?:[a-z0-9]+_[A-Za-z0-9_]+|_[A-Za-z0-9_]+|[a-z]+[A-Z][A-Za-z0-9]*|"
    r"[A-Z][a-z0-9]+[A-Z][A-Za-z0-9]*|[A-Z][A-Z0-9]*_[A-Z0-9_]+)\b"
)
_NOT_FILES = re.compile(r"\.(?:py|md|json|ya?ml|toml|txt|sh|js|ts|cfg|ini)$")
_PATH = re.compile(r"\S*/\S*")


def statement_terms(statement):
    """Terms a statement names that the anchored lines should contain.

    Returns sorted (kind, value) pairs: ("ident", name) for code-like identifiers, ("phrase",
    text) for double-quoted phrases. Plain prose words, counts and paraphrases are not checked.
    """
    terms = set()
    rest = statement
    for span in _CODE_SPAN.findall(statement):
        rest = rest.replace("`" + span + "`", " ")
        for word in _IDENT.findall(span):
            if len(word) > 1:
                terms.add(("ident", word.lower()))
    for phrase in _QUOTED.findall(rest):
        rest = rest.replace(phrase, " ")
        terms.add(("phrase", " ".join(phrase.lower().split())))
    rest = _PATH.sub(
        " ", rest
    )  # file paths are locations, not code the lines must contain
    for dotted in _DOTTED.findall(rest):
        if not _NOT_FILES.search(dotted):
            for word in dotted.split("."):
                if len(word) > 1:
                    terms.add(("ident", word.lower()))
    for word in _CALL.findall(rest) + _CODE_WORD.findall(rest):
        terms.add(("ident", word.lower()))
    return sorted(terms)


def missing_terms(statement, text):
    """The statement_terms absent from text (identifiers and phrases compared case-insensitively)."""
    lowered = " ".join(text.lower().split())
    idents = {w.lower() for w in _IDENT.findall(text)}
    return [
        value
        for kind, value in statement_terms(statement)
        if (value not in idents if kind == "ident" else value not in lowered)
    ]


MAX_HEADER_SCAN = 400


def _indent(line):
    return len(line) - len(line.lstrip(b" \t"))


def enclosing_headers(lines, start, end):
    """Lines that open the blocks around lines start..end (1-based), found by indentation.

    For indented code these are the def/class/function lines a narrow range sits inside, so a
    statement may name the function or class without anchoring its whole body.
    """
    body = [ln for ln in lines[start - 1 : end] if ln.strip()]
    if not body:
        return []
    level = min(_indent(ln) for ln in body)
    headers = []
    for number in range(start - 1, max(0, start - 1 - MAX_HEADER_SCAN), -1):
        line = lines[number - 1]
        if line.strip() and _indent(line) < level:
            headers.append((number, line.decode("utf-8", errors="replace").strip()))
            level = _indent(line)
            if level == 0:
                break
    return headers[::-1]


def anchored_text(anchor, state, hasher, *, with_headers=False):
    """The current text an anchor points at (located lines when the code moved)."""
    lines = hasher.lines(anchor["path"])
    span = state.get("current_lines") or anchor["lines"]
    text = b"\n".join(lines[span[0] - 1 : span[1]] if span else lines).decode(
        "utf-8", errors="replace"
    )
    if with_headers and span:
        text += "\n" + "\n".join(h for _, h in enclosing_headers(lines, *span))
    return text


def term_issues(pages, states, hasher):
    """L13 review items: a current claim whose anchored lines lack a term the statement names."""
    issues = []
    for page in pages:
        for claim in page["claims"]:
            texts = []
            for anchor in claim["anchors"]:
                state = states[(page["id"], claim["id"], anchor["path"])]
                if state["freshness"] == "current":
                    texts.append(
                        anchored_text(anchor, state, hasher, with_headers=True)
                    )
            if not texts:
                continue  # stale or missing anchors are already review items
            absent = missing_terms(claim["statement"], "\n".join(texts))
            if absent:
                first = claim["anchors"][0]
                item = review(
                    "L13",
                    page["id"],
                    claim,
                    first,
                    f"claim {claim['id']}: the anchored lines do not contain "
                    + ", ".join(repr(a) for a in absent),
                )
                item["missing_terms"] = absent
                item["next_step"] = (
                    "Read the anchored lines (org-context wiki audit <root> --page "
                    f"{page['id']}). Extend 'lines' to the code the statement names, or reword "
                    "the statement; then run org-context wiki fix <root>."
                )
                issues.append(item)
    return issues


def check_wiki(snapshot, hasher):
    """Run every rule over a loaded wiki. Returns (valid pages, anchor states, issues)."""
    issues = list(snapshot["issues"])
    pages = []
    for pid, raw in snapshot["pages"]:
        page, page_issues = parse_page(pid, raw)
        issues += page_issues
        if page is not None:
            pages.append(page)
    states, anchor_problems = anchor_states(pages, hasher)
    issues += anchor_problems
    issues += term_issues(pages, states, hasher)
    issues += link_issues(pages)
    entries, log_problems = parse_log(snapshot["log"])
    issues += _mechanical(log_problems)
    issues += _mechanical(
        log_issues(entries, pages, {pid for pid, _ in snapshot["pages"]})
    )
    return pages, states, entries, issues


def report(pages, states, issues, *, include_generated=None):
    errors = [i for i in issues if i["level"] == "error"]
    to_review = [i for i in issues if i["level"] == "review"]
    warnings = [i for i in issues if i["level"] == "warning"]
    fired = sorted({i["rule"] for i in issues}, key=lambda r: int(r[1:]))
    counts = {k: 0 for k in FRESHNESS_ORDER}
    for state in states.values():
        counts[state["freshness"]] += 1
    out = {
        "ok": not errors,
        "pages": len(pages),
        "claims": sum(len(p["claims"]) for p in pages),
        "anchors": counts,
        "errors": errors,
        "review": to_review,
        "warnings": warnings,
        "rules": {r: {"checks": RULES[r][0], "fix": RULES[r][1]} for r in fired},
    }
    if include_generated is not None:
        out["generated_files_checked"] = include_generated
    return out
