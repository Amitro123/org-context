"""Claude Code hooks as capabilities: `.claude/settings.json` and plugin `hooks/hooks.json`.

A hook is behaviour with no SKILL.md: a script that runs on an event. Only the structure is read:
event, matcher, hook type and the script paths in each command. A command's other text (arguments,
inline values that may be secrets) is never stored; scripts are checked for existence, not opened.
A separate bounded pass like skill frontmatter: an unusable file is skipped with a reason, never
failing the scan. `.claude/settings.local.json` is personal configuration and is not read.
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
import unicodedata
from typing import Any

from . import skill_frontmatter as sf
from .validation import validate_relpath

PATTERNS = (".claude/settings.json", "hooks/hooks.json", "plugins/*/hooks/hooks.json")
ROLE = "hook"
DECLARATION_SOURCE = "declared_hook_config"
EVIDENCE_KIND = "hook_config"
EVIDENCE_METHOD = "bounded_json_parser"
MAX_BYTES = 65536
MAX_FILES = 32
MAX_HOOKS_PER_FILE = 64
MAX_SKIPPED_LISTED = 64
SKIP_REASONS = (
    "invalid_path",
    "symlink",
    "not_a_file",
    "read_error",
    "too_large",
    "malformed_json",
    "no_hooks",
    "invalid_structure",
    "hook_limit",
    "file_limit",
)
_EVENT = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,39}$")
_SCRIPT = re.compile(r"\.(?:py|sh|bash|js|mjs|cjs|ts|tsx|rb|ps1)$")
_ROOT_VARS = re.compile(r"^(?:\$\{?(CLAUDE_PROJECT_DIR|CLAUDE_PLUGIN_ROOT)\}?)/")
_SLUG_GAP = re.compile(r"[^a-z0-9._-]+")


class _Skip(ValueError):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _clean(text, limit=200):
    text = sf._WS.sub(" ", str(text)).strip()
    if any(
        unicodedata.category(c) in sf._REJECTED_CATEGORIES or ord(c) in sf._BIDI
        for c in text
    ):
        raise _Skip("invalid_structure")
    return text[:limit]


def _scripts(command):
    """Script-looking tokens of a command, with their root variable (or None) stripped."""
    try:
        tokens = shlex.split(command, posix=True)
    except ValueError:
        tokens = command.split()
    out = []
    for tok in tokens:
        var = _ROOT_VARS.match(tok)
        path = tok[var.end() :] if var else tok
        if _SCRIPT.search(path) and "$" not in path and not path.startswith(("/", "~")):
            out.append((path[2:] if path.startswith("./") else path, var is not None))
    return out


def parse(data, base, root):
    """Hooks declared in one file. ``base`` is the directory paths resolve against (rel to root)."""
    if len(data) > MAX_BYTES:
        raise _Skip("too_large")
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise _Skip("malformed_json") from None
    hooks = doc.get("hooks") if isinstance(doc, dict) else None
    if hooks is None:
        raise _Skip("no_hooks")
    if not isinstance(hooks, dict):
        raise _Skip("invalid_structure")
    found: list[dict[str, Any]] = []
    for event, groups in hooks.items():
        if (
            not isinstance(event, str)
            or not _EVENT.match(event)
            or not isinstance(groups, list)
        ):
            raise _Skip("invalid_structure")
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                raise _Skip("invalid_structure")
            matcher = group.get("matcher")
            if matcher is not None and not isinstance(matcher, str):
                raise _Skip("invalid_structure")
            for hook in group["hooks"]:
                if not isinstance(hook, dict) or not isinstance(hook.get("type"), str):
                    raise _Skip("invalid_structure")
                if len(found) >= MAX_HOOKS_PER_FILE:
                    raise _Skip("hook_limit")
                command = hook.get("command")
                scripts = _scripts(command) if isinstance(command, str) else []
                found.append(
                    {
                        "event": event,
                        "matcher": _clean(matcher) if matcher else None,
                        "type": _clean(hook["type"], 40),
                        "scripts": [
                            _resolve(p, rooted, base, root) for p, rooted in scripts
                        ],
                    }
                )
    if not found:
        raise _Skip("no_hooks")
    return found


def _resolve(path, rooted, base, root):
    rel = f"{base}/{path}" if base else path
    try:
        validate_relpath(rel, "hook script", ValueError)
    except ValueError:
        return {"path": path, "path_status": "declared_only_not_resolved"}
    target = root.joinpath(*rel.split("/"))
    if target.is_symlink():
        return {"path": rel, "path_status": "declared_only_not_resolved"}
    if target.is_file():
        return {"path": rel, "path_status": "observed_local_file_not_read"}
    if rooted:
        return {"path": rel, "path_status": "missing_file"}
    # A bare path may be an argument resolved by another script: kept as written, not placed.
    return {"path": path, "path_status": "declared_only_not_resolved"}


def _component_and_base(root, rel):
    parts = rel.split("/")
    if parts[0] == "plugins":
        return parts[1], f"plugins/{parts[1]}"
    return root.name, ""


def _name(hook, taken):
    stem = ""
    if hook["scripts"]:
        stem = hook["scripts"][-1]["path"].rsplit("/", 1)[-1].rsplit(".", 1)[0]
    stem = _SLUG_GAP.sub("-", stem.lower()).strip("-._")[:40] or hook["type"].lower()
    base = f"hook.{hook['event'].lower()}.{stem}"
    name, n = base, 2
    while name in taken:
        name, n = f"{base}-{n}", n + 1
    return name


def collect(root, taken_ids, is_safe):
    """Hook declarations under ``root``. Returns (declarations, coverage)."""
    candidates = sorted(
        {
            p.relative_to(root).as_posix(): p
            for pat in PATTERNS
            for p in root.glob(pat)
        }.items()
    )
    taken = set(taken_ids)
    decls: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    skipped = []
    without_hooks = 0
    for index, (rel, path) in enumerate(candidates):
        try:
            if index >= MAX_FILES:
                raise _Skip("file_limit")
            try:
                validate_relpath(rel, "hook config path", ValueError)
            except ValueError:
                raise _Skip("invalid_path") from None
            try:
                if not is_safe(root, path):
                    raise _Skip("symlink")
                if not path.is_file():
                    raise _Skip("not_a_file")
                data = sf.read_prefix(root, rel, MAX_BYTES)
            except sf.FrontmatterError as exc:
                raise _Skip(exc.reason) from None
            except OSError:
                raise _Skip("read_error") from None
            component, base = _component_and_base(root, rel)
            hooks = parse(data, base, root)
        except _Skip as exc:
            if exc.reason == "no_hooks":
                without_hooks += (
                    1  # a settings file for other things: counted, not listed
                )
            else:
                skipped.append({"path": rel, "reason": exc.reason})
            continue
        sha = hashlib.sha256(data).hexdigest()
        files.append({"path": rel, "sha256": sha, "hooks": len(hooks)})
        prefix = f"{component}:" if base else ""
        for hook in hooks:
            cap_id = prefix + _name(
                hook, {t[len(prefix) :] for t in taken if t.startswith(prefix)}
            )
            taken.add(cap_id)
            where = f" (matcher {hook['matcher']})" if hook["matcher"] else ""
            runs = (
                ", ".join(s["path"] for s in hook["scripts"])
                or f"a {hook['type']} hook"
            )
            decls.append(
                {
                    "path": rel,
                    "sha256": sha,
                    "component": component,
                    "role": ROLE,
                    "capability_id": cap_id,
                    "summary": f"Claude Code {hook['event']} hook{where}: runs {runs}",
                    "responsibility": (
                        f"Declared in {rel}; event {hook['event']}, type {hook['type']}"
                        + (f", matcher {hook['matcher']}" if hook["matcher"] else "")
                        + ". The command's other text is not stored and the script was not read."
                    ),
                    "scripts": hook["scripts"],
                }
            )
    coverage = {
        "semantics": DECLARATION_SOURCE
        + "; event, matcher, type and script paths of each hook; commands not stored, scripts not read",
        "patterns_checked": list(PATTERNS),
        "not_read": [".claude/settings.local.json", "hooks inline in plugin.json"],
        "limits": {
            "max_bytes": MAX_BYTES,
            "max_files": MAX_FILES,
            "max_hooks_per_file": MAX_HOOKS_PER_FILE,
        },
        "candidates_found": len(candidates),
        "files_indexed": files,
        "indexed": len(decls),
        "files_without_hooks": without_hooks,
        "skipped": skipped[:MAX_SKIPPED_LISTED],
        "skipped_count": len(skipped),
    }
    return decls, coverage
