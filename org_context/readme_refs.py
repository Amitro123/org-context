"""Local files a root README points to that do not exist.

A README is how an agent learns to run a project, and a stale one sends it to a file that was
deleted (`python audit.py` after audit.py was removed). Lexical and bounded: relative Markdown links
and images, and interpreter commands inside code (`python x.py`, `node x.js`, `bash x.sh`). Only
existence is checked; no file is opened, and the README itself is already read by the scan.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any
from urllib.parse import unquote

from .validation import validate_relpath

SEMANTICS = (
    "lexical: relative Markdown links and images, and interpreter commands in code spans or "
    "blocks, checked for existence under the scan root only; a missing path may be generated, "
    "documented for another layout, or a placeholder, and links to directories count as present"
)
MAX_CHECKED = 64
MAX_LISTED = 20
_LINK = re.compile(r"!?\[[^\]\n]*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"\n]*\")?\s*\)")
_CODE = re.compile(r"```[^\n]*\n(.*?)```|`([^`\n]+)`", re.DOTALL)
_COMMAND = re.compile(
    r"(?:^|[\s;&|(])(?:python3?(?:\.\d+)?|py(?: -3(?:\.\d+)?)?|node|bash|sh|ruby|deno run|bun)"
    r"\s+((?:\./)?[A-Za-z0-9_][A-Za-z0-9_./-]*\.(?:py|js|mjs|cjs|ts|sh|rb))(?![\w./-])"
)
_CD = re.compile(r"^\s*cd\s+(\S+)\s*(?:#.*)?$")
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def _normal(raw):
    path = unquote(raw.split("#", 1)[0].split("?", 1)[0])
    while path.startswith("./"):
        path = path[2:]
    return path.rstrip("/")


def references(text):
    """(path, kind) pairs in document order, distinct, without anchors or queries."""
    found: list[tuple[str, str]] = []
    for m in _LINK.finditer(text):
        raw = m.group(1)
        if raw.startswith(("#", "/")) or _SCHEME.match(raw):
            continue
        found.append((_normal(raw), "link"))
    for m in _CODE.finditer(text):
        # A `cd dir` earlier in the block (or the line) moves where later commands run from.
        cwd: str | None = ""
        for line in (m.group(1) or m.group(2) or "").splitlines():
            for part in re.split(r"&&|;", line):
                cd = _CD.match(part)
                if cd and cwd is None:
                    continue
                if cd:
                    target = _normal(cd.group(1))
                    cwd = (
                        ""
                        if target in ("", ".")
                        else (f"{cwd}/{target}" if cwd else target)
                    )
                    if ".." in cwd.split("/") or cd.group(1).startswith(
                        ("/", "~", "$")
                    ):
                        cwd = None  # left the root or unknown: later commands are not checked
                    continue
                if cwd is None:
                    continue
                for c in _COMMAND.finditer(part):
                    path = _normal(c.group(1))
                    found.append((f"{cwd}/{path}" if cwd else path, "command"))
    seen: set[str] = set()
    out = []
    for path, kind in found:
        if path and path not in seen:
            seen.add(path)
            out.append((path, kind))
    return out


def missing(root, readme_text, is_safe):
    """Coverage block: README references to paths that do not exist under ``root``."""
    refs = references(readme_text)
    over = max(0, len(refs) - MAX_CHECKED)
    absent: list[dict[str, Any]] = []
    unchecked = 0
    for path, kind in refs[:MAX_CHECKED]:
        try:
            validate_relpath(path, "README reference", ValueError)
            if any(unicodedata.category(c) in ("Cc", "Cf") for c in path):
                raise ValueError
        except ValueError:
            unchecked += 1  # outside the root or not a plain relative path
            continue
        target = root.joinpath(*path.split("/"))
        if target.is_symlink() or (target.exists() and not is_safe(root, target)):
            unchecked += 1
            continue
        if not target.exists():
            absent.append({"path": path, "kind": kind})
    return {
        "semantics": SEMANTICS,
        "checked": min(len(refs), MAX_CHECKED) - unchecked,
        "not_checked": unchecked,
        "over_limit": over,
        "missing": absent[:MAX_LISTED],
        "missing_count": len(absent),
    }
