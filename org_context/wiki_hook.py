"""PostToolUse hook: when an agent reads a file, name the wiki claims anchored in it.

Agents reach for Read and Grep before any MCP tool, so the wiki is shown where they already look.
The hook reads only the repository's own `.org-context/graph.json` and the file that was read; it
needs no inventory, writes nothing, and prints nothing (exit 0) whenever it has nothing to add or
anything goes wrong. Its output is a self-labelled block, capped in size, so the agent can tell it
apart from the file's content.
"""

import hashlib
import json
import os
import re
import sys
from pathlib import Path

from . import safe_io
from .limits import MAX_CONTENT_BYTES
from .wiki_format import GRAPH_FILE

MAX_STDIN_BYTES = 1_000_000
MAX_GRAPH_BYTES = 4_000_000
MAX_CLAIMS_SHOWN = 6
MAX_STATEMENT_CHARS = 160
MAX_CONTEXT_CHARS = 1_500
OPEN = "⟦org-context wiki⟧"
CLOSE = "⟦/org-context wiki⟧"
HEADER = (
    "(added by a hook, NOT part of the file; agent-written claims, not reviewed: "
    "verify against the lines before relying on them)"
)
_CONTROL = re.compile(r"[\x00-\x1f\x7f​-‏‪-‮⁦-⁩]")


def _clean(text, limit):
    text = _CONTROL.sub(" ", str(text)).strip()
    text = text.replace(OPEN, "").replace(CLOSE, "")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _line_range(lines):
    """A claim's anchor lines as two ints, or None when graph.json holds anything else."""
    if not (isinstance(lines, list) and len(lines) == 2):
        return None
    if not all(isinstance(n, int) and not isinstance(n, bool) for n in lines):
        return None
    return int(lines[0]), int(lines[1])


def _relative(root, file_path):
    """The read file as a POSIX path relative to root, or None when it lies outside."""
    path = Path(file_path)
    if not path.is_absolute():
        path = root / path
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except (OSError, ValueError):
        return None


def _read_range(tool_input):
    """The line range a Read asked for, or None for the whole file."""
    offset, limit = tool_input.get("offset"), tool_input.get("limit")
    if not isinstance(offset, int) and not isinstance(limit, int):
        return None
    start = offset if isinstance(offset, int) and offset > 0 else 1
    end = start + limit - 1 if isinstance(limit, int) and limit > 0 else None
    return start, end


def _overlaps(lines, wanted):
    if wanted is None:
        return True
    start, end = wanted
    return lines[1] >= start and (end is None or lines[0] <= end)


def claims_for(root, relative, wanted=None):
    """Claims anchored in `relative`, grouped by page, with whether the file is unchanged."""
    try:
        data, _ = safe_io.read_bounded(root, GRAPH_FILE, MAX_GRAPH_BYTES)
    except OSError:  # no wiki here, or a link where graph.json should be
        return None
    if data is None:
        return None
    graph = json.loads(data.decode("utf-8"))
    nodes = {n["id"]: n for n in graph.get("nodes", []) if isinstance(n, dict)}
    page_of = {
        e["target"]: e["source"][len("page:") :]
        for e in graph.get("edges", [])
        if e.get("type") == "HAS_CLAIM"
    }
    target = "file:" + relative
    anchors = [
        e
        for e in graph.get("edges", [])
        if e.get("type") == "ANCHORED_IN" and e.get("target") == target
    ]
    if not anchors:
        return None
    try:
        raw, _ = safe_io.read_bounded(root, relative, MAX_CONTENT_BYTES)
    except OSError:
        raw = None
    current = raw is not None and all(
        e.get("sha256") == hashlib.sha256(raw).hexdigest() for e in anchors
    )
    claims = []
    ranged = [(_line_range(e.get("lines")), e) for e in anchors]
    for lines, e in sorted(
        ((lines, e) for lines, e in ranged if lines is not None), key=lambda p: p[0]
    ):
        # Line numbers only mean something while the file is the one the claims were sealed on.
        if current and not _overlaps(lines, wanted):
            continue
        claim = nodes.get(e["source"], {})
        claims.append(
            {
                "page": page_of.get(e["source"], "?"),
                "claim": e["source"].split("#", 1)[-1],
                "statement": claim.get("statement", ""),
                "lines": list(lines),
            }
        )
    if not claims:
        return None
    return {"path": relative, "file_unchanged": current, "claims": claims}


def render(found):
    # Every field below comes from graph.json or the read path, both of which the repository
    # controls: each one is cleaned so none can add a line to the block or close it early.
    claims = []
    for c in found["claims"]:
        lines = _line_range(c.get("lines"))
        if lines is None:
            continue
        claims.append(
            {
                "page": _clean(c["page"], MAX_STATEMENT_CHARS),
                "claim": _clean(c["claim"], MAX_STATEMENT_CHARS),
                "statement": _clean(c["statement"], MAX_STATEMENT_CHARS),
                "lines": lines,
            }
        )
    path = _clean(found["path"], MAX_STATEMENT_CHARS)
    pages = sorted({c["page"] for c in claims})
    state = (
        "file unchanged since the claims were sealed"
        if found["file_unchanged"]
        else "the file changed since the claims were sealed: lines may have moved; "
        "`org-context wiki fix` relocates or flags them"
    )
    out = [
        OPEN + " " + HEADER,
        (f"  {path} backs {len(claims)} claim(s) on {len(pages)} page(s) ({state}):"),
    ]
    for c in claims[:MAX_CLAIMS_SHOWN]:
        out.append(
            f"  - {c['page']}#{c['claim']} (lines {c['lines'][0]}-{c['lines'][1]}): "
            + c["statement"]
        )
    if len(claims) > MAX_CLAIMS_SHOWN:
        out.append(f"  … +{len(claims) - MAX_CLAIMS_SHOWN} more")
    out.append(
        "  Pages: "
        + ", ".join(".org-context/wiki/" + p + ".md" for p in pages[:4])
        + (" …" if len(pages) > 4 else "")
    )
    out.append(CLOSE)
    text = "\n".join(out)
    if len(text) > MAX_CONTEXT_CHARS:
        text = text[: MAX_CONTEXT_CHARS - len(CLOSE) - 3] + "…\n" + CLOSE
    return text


def run(stdin_bytes, project_dir=None):
    """The hook's stdout for one PostToolUse event, or "" for nothing to add."""
    event = json.loads(stdin_bytes.decode("utf-8"))
    if not isinstance(event, dict) or event.get("tool_name") != "Read":
        return ""
    tool_input = event.get("tool_input")
    if not isinstance(tool_input, dict) or not isinstance(
        tool_input.get("file_path"), str
    ):
        return ""
    base = project_dir or event.get("cwd")
    if not isinstance(base, str) or not base:
        return ""
    root = Path(base)
    relative = _relative(root, tool_input["file_path"])
    if relative is None or relative.startswith(".org-context/"):
        return ""
    found = claims_for(root, relative, _read_range(tool_input))
    if not found:
        return ""
    return json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "PostToolUse",
                "additionalContext": render(found),
            }
        },
        ensure_ascii=False,
    )


def main():
    """Fail silent: a hook must never break or slow down the tool call it follows."""
    try:
        data = sys.stdin.buffer.read(MAX_STDIN_BYTES + 1)
        if len(data) > MAX_STDIN_BYTES:
            return 0
        out = run(data, os.environ.get("CLAUDE_PROJECT_DIR"))
    except Exception:  # noqa: BLE001 - any failure means "nothing to add"
        return 0
    if out:
        sys.stdout.write(out + "\n")
    return 0
