"""Bounded filesystem access for the project wiki: load pages, hash anchors, write generated files.

Reads stay inside the scan root's real path and never follow symlinks. The only writes are
``.org-context/wiki/index.md`` and ``.org-context/graph.json`` from ``build``.
"""

import hashlib
import os
import stat
from pathlib import Path

from . import wiki_format as wf
from .validation import validate_relpath

_CHUNK = 65_536


def _no_symlinks(root, relative):
    current = root
    for part in Path(relative).parts:
        current = current / part
        if current.is_symlink():
            return False
    return True


def resolve_root(supplied):
    path = Path(supplied).expanduser()
    if path.is_symlink():
        raise ValueError("Root symlinks are not accepted")
    root = path.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Root must be a directory")
    return root


def _read_small(path, limit):
    """Read a regular, non-symlink file up to limit+1 bytes, or return None."""
    try:
        info = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    with open(path, "rb") as handle:
        return handle.read(limit + 1)


def load(root):
    """Collect wiki files. Returns {"exists", "pages": [(id, bytes)], "log", "index", "graph", "issues"}."""
    snapshot = {
        "exists": False,
        "pages": [],
        "log": None,
        "index": None,
        "graph": None,
        "issues": [],
    }
    for relative in (wf.CONTEXT_DIR, wf.WIKI_DIR):
        target = root / relative
        if target.is_symlink():
            snapshot["issues"].append(
                wf.issue("L3", None, relative + " must not be a symlink")
            )
            return snapshot
        if not target.is_dir():
            return snapshot
    snapshot["exists"] = True
    wiki = root / wf.WIKI_DIR
    snapshot["log"] = _read_small(wiki / "log.md", wf.MAX_LOG_BYTES)
    snapshot["index"] = _read_small(wiki / "index.md", 2_000_000)
    if not (root / wf.GRAPH_FILE).is_symlink():
        snapshot["graph"] = _read_small(root / wf.GRAPH_FILE, 16_000_000)
    found = []
    for entry in sorted(os.scandir(wiki), key=lambda e: e.name):
        if entry.name in ("index.md", "log.md"):
            continue
        if entry.is_symlink():
            snapshot["issues"].append(
                wf.issue(
                    "L3",
                    None,
                    f"{wf.WIKI_DIR}/{entry.name} is a symlink and was skipped",
                )
            )
            continue
        if not entry.is_dir() or entry.name not in wf.PAGE_DIRS:
            snapshot["issues"].append(
                wf.issue(
                    "L7",
                    None,
                    f"{wf.WIKI_DIR}/{entry.name} is not a page directory and was ignored",
                    level="warning",
                )
            )
            continue
        for item in sorted(os.scandir(entry.path), key=lambda e: e.name):
            relative = f"{entry.name}/{item.name}"
            if item.is_symlink() or not item.is_file() or not item.name.endswith(".md"):
                snapshot["issues"].append(
                    wf.issue(
                        "L7",
                        None,
                        f"{wf.WIKI_DIR}/{relative} is not a page file and was ignored",
                        level="warning",
                    )
                )
                continue
            pid = relative[:-3]
            if not wf.PAGE_ID.fullmatch(pid):
                snapshot["issues"].append(
                    wf.issue(
                        "L1",
                        pid,
                        "page file name must be lowercase letters, digits and '-'",
                    )
                )
                continue
            found.append((pid, item.path))
    if len(found) > wf.MAX_PAGES:
        snapshot["issues"].append(
            wf.issue(
                "L7",
                None,
                f"more than {wf.MAX_PAGES} pages; only the first {wf.MAX_PAGES} by id were read",
            )
        )
        found = found[: wf.MAX_PAGES]
    for pid, path in found:
        raw = _read_small(path, wf.MAX_PAGE_BYTES)
        if raw is None:
            snapshot["issues"].append(wf.issue("L1", pid, "page could not be read"))
            continue
        snapshot["pages"].append((pid, raw))
    return snapshot


class Hasher:
    """Hash anchored files inside root, cached per path, bounded by size."""

    def __init__(
        self,
        root,
        max_bytes=wf.MAX_ANCHOR_FILE_BYTES,
        max_files=wf.MAX_ANCHOR_FILES,
        max_total=wf.MAX_ANCHOR_TOTAL_BYTES,
    ):
        self.root = root
        self.max_bytes = max_bytes
        self.max_files = max_files
        self.remaining = max_total
        self.cache = {}
        self.line_cache = {}

    def __call__(self, relative):
        if relative not in self.cache:
            self.cache[relative] = self._hash(relative)
        return self.cache[relative]

    def lines(self, relative):
        """The file's lines without line endings (CRLF normalised); empty unless hashed ok."""
        if relative not in self.line_cache:
            if self(relative)[0] != "ok":
                return []
            try:
                with open(self.root / relative, "rb") as handle:
                    data = handle.read(self.max_bytes + 1)
            except OSError:
                return []
            self.line_cache[relative] = [
                line[:-1] if line.endswith(b"\r") else line
                for line in data.split(b"\n")
            ]
            if data.endswith(b"\n"):
                self.line_cache[relative].pop()
        return self.line_cache[relative]

    def _hash(self, relative):
        path = self.root / relative
        if not _no_symlinks(self.root, relative):
            return "symlink", None, 0
        try:
            info = os.lstat(path)
        except OSError:
            return "missing", None, 0
        if not stat.S_ISREG(info.st_mode):
            return "missing", None, 0
        if info.st_size > self.max_bytes:
            return "too_large", None, 0
        if len(self.cache) >= self.max_files or info.st_size > self.remaining:
            return "budget_exceeded", None, 0
        self.remaining -= info.st_size
        digest = hashlib.sha256()
        lines = 0
        last = b""
        try:
            with open(path, "rb") as handle:
                while chunk := handle.read(_CHUNK):
                    digest.update(chunk)
                    lines += chunk.count(b"\n")
                    last = chunk
        except OSError:
            return "unreadable", None, 0
        if last and not last.endswith(b"\n"):
            lines += 1
        return "ok", digest.hexdigest(), lines


def anchor(root, relative, lines=None):
    """The anchor an agent pastes into a claim: path, sha256 and validated line range."""
    path = validate_relpath(relative, "path", ValueError)
    if path == wf.CONTEXT_DIR or path.startswith(wf.CONTEXT_DIR + "/"):
        raise ValueError("Anchors cannot point into " + wf.CONTEXT_DIR + "/")
    hasher = Hasher(root)
    status, sha, line_count = hasher(path)
    if status != "ok":
        raise ValueError(f"Cannot anchor {path}: {status.replace('_', ' ')}")
    snippet = None
    if lines is not None:
        start, end = lines
        if not 1 <= start <= end <= line_count:
            raise ValueError(f"lines must satisfy 1 <= start <= end <= {line_count}")
        lines = [start, end]
        snippet = wf.snippet_digest(hasher.lines(path)[start - 1 : end])
    return {
        "path": path,
        "sha256": sha,
        "lines": lines,
        "snippet_sha256": snippet,
        "line_count": line_count,
    }


def lint(root):
    snapshot = load(root)
    if not snapshot["exists"]:
        issues = snapshot["issues"] or [
            wf.issue("L1", None, "no .org-context/wiki directory under the root")
        ]
        return wf.report([], {}, issues)
    pages, states, _, issues = wf.check_wiki(snapshot, Hasher(root))
    issues += wf.generated_issues(pages, snapshot["index"], snapshot["graph"])
    return wf.report(pages, states, issues, include_generated=True)


def _write(root, relative, text):
    target = root / relative
    if not _no_symlinks(root, relative):
        raise ValueError(
            relative + " (or a parent directory) is a symlink; refusing to write"
        )
    temporary = target.with_name(target.name + ".tmp")
    with open(temporary, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    os.replace(temporary, target)


def build(root):
    """Write index.md and graph.json. Refuses when any rule other than L11 reports an error."""
    snapshot = load(root)
    if not snapshot["exists"]:
        raise ValueError("No .org-context/wiki directory under the root")
    pages, states, _, issues = wf.check_wiki(snapshot, Hasher(root))
    result = wf.report(pages, states, issues)
    if not result["ok"]:
        return {**result, "written": []}
    _write(root, wf.INDEX_FILE, wf.build_index(pages))
    _write(root, wf.GRAPH_FILE, wf.build_graph(pages))
    return {**result, "written": [wf.INDEX_FILE, wf.GRAPH_FILE]}
