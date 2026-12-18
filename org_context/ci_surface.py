"""What a CI workflow or pipeline declares, as text find_capabilities can match (declared_ci_workflow).

A security scan or an evaluation gate often exists only in CI: no package, skill or manifest names
it, so a search for "security" or "semgrep" found nothing. This reads, lexically and bounded, the
structure a workflow declares: its name, trigger events, job ids and names, step names, actions,
container images, shell tasks, the program each command line starts, and local paths it points at.

Nothing is executed or evaluated. Values are never stored: not env, with or inputs values, not if
expressions, secrets, URLs, nor any command argument except a container image or launcher package
read by known syntax. A command line contributes only its first word, and only when that word is a
plain program name (an assignment, a variable or an expression skips the whole command).
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from . import ci_installs as ci
from . import mcp_config
from .text_utils import BLOCK_SCALAR as _BLOCK_SCALAR
from .text_utils import scalar as _scalar

EXTRACTION_RULES = 1
DECLARATION_SOURCE = "declared_ci_workflow"
EVIDENCE_KIND = "workflow"
ROLE = "ci-workflow"
COMPONENT = "ci"
LIMITS = {
    "jobs": 50,
    "steps": 100,
    "actions": 50,
    "images": 20,
    "tasks": 50,
    "programs": 50,
    "paths": 20,
    "events": 20,
}
MAX_TEXT = 120
MAX_RESPONSIBILITY = 2000

_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")
_PROGRAM = re.compile(r"[A-Za-z][A-Za-z0-9._-]{0,63}")
_ACTION = re.compile(
    r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}(?:/[A-Za-z0-9_./-]{1,200})?"
)
_IMAGE = re.compile(
    r"[a-z0-9][a-z0-9._-]{0,127}(?::[0-9]{1,5})?(?:/[a-z0-9][a-z0-9._-]{0,127}){0,4}"
    r"(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?"
)
_PATH = re.compile(
    r"(?:\./)?[A-Za-z0-9_.][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_.][A-Za-z0-9_.-]*)*/?"
)
_TASK = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,99}@\d{1,4}")
# Shell words that say nothing about what a step does.
_BUILTINS = frozenset(
    [
        "echo",
        "printf",
        "cd",
        "pushd",
        "popd",
        "export",
        "set",
        "unset",
        "if",
        "then",
        "else",
        "elif",
        "fi",
        "for",
        "while",
        "until",
        "do",
        "done",
        "case",
        "esac",
        "in",
        "function",
        "return",
        "exit",
        "source",
        ".",
        "cat",
        "ls",
        "mkdir",
        "rm",
        "rmdir",
        "cp",
        "mv",
        "touch",
        "test",
        "[",
        "[[",
        "true",
        "false",
        "sleep",
        "shift",
        "read",
        "eval",
        "exec",
        "local",
        "declare",
        "wait",
        "trap",
        "chmod",
        "chown",
        "pwd",
        "env",
        "sudo",
        "time",
        "nohup",
        "command",
        "builtin",
        "xargs",
        "tee",
        "head",
        "tail",
        "grep",
        "sed",
        "awk",
        "tr",
        "cut",
        "sort",
        "uniq",
        "wc",
        "find",
        "basename",
        "dirname",
    ]
)
_WRAPPERS = frozenset({"sudo", "time", "nohup", "command", "exec"})
_DOCKER_FLAGS = frozenset(
    {
        "-d",
        "--detach",
        "--rm",
        "-i",
        "-t",
        "-it",
        "-ti",
        "--init",
        "--privileged",
        "-q",
        "--quiet",
    }
)
_GITHUB_EVENTS_LIST = re.compile(r"\[([A-Za-z_, \t]*)\]")
_AZURE_TOP_EVENTS = ("trigger", "pr", "schedules", "resources")


def _clean(text):
    text = ci._EXPRESSION.sub(" ", str(text))
    text = re.sub(r"\$\([^)]*\)", " ", text)
    text = "".join(c if c.isprintable() else " " for c in text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[: MAX_TEXT - 1].rstrip() + "…" if len(text) > MAX_TEXT else text


def _walk(text, lost=None):
    """Yield (tokens, scalar) for each mapping key: tokens are 'I' for a sequence item and
    'K:<key>' for a key, from the document root; scalar is the key's single-line value, or ''.

    An unterminated quoted or flow scalar (invalid YAML) hides the rest of the file; it is
    counted in ``lost["unterminated_scalar"]``, as ci_installs counts it, never lost silently."""
    if lost is None:
        lost = Counter()
    lines = text.splitlines()
    stack: list[Any] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if not line.strip() or line.lstrip().startswith("#") or len(line) > ci.MAX_LINE:
            continue
        dashes, key, kcol, value, rest = ci._parse_line(line)
        for d in dashes:
            while stack and (
                stack[-1][0] > d or (stack[-1][0] == d and stack[-1][1] == "I")
            ):
                stack.pop()
            stack.append((d, "I"))
        if key is None and dashes and ci._TEMPLATE_WRAPPER.fullmatch(rest):
            stack.pop()  # `- ${{ if ... }}:` is transparent, as in ci_installs
            continue
        if key is None:
            item = ci._without_properties(_scalar(rest))
            if dashes and _BLOCK_SCALAR.fullmatch(item):
                _, i = ci._consume_block(lines, i, dashes[-1])
            elif item[:1] in ('"', "'", "[", "{"):
                i, _, closed = ci._opaque_end(item, lines, i)
                if not closed:
                    lost["unterminated_scalar"] += 1
            elif dashes:
                yield [t for _, t in stack] + ["V"], item
            continue
        while stack and stack[-1][0] >= kcol:
            stack.pop()
        tokens = [t for _, t in stack] + ["K:" + key]
        stack.append((kcol, "K:" + key))
        scalar = ci._without_properties(_scalar(value or ""))
        if _BLOCK_SCALAR.fullmatch(scalar):
            _, i = ci._consume_block(lines, i, kcol)
            yield tokens, ""
            continue
        if scalar[:1] in ("'", '"') and len(scalar) >= 2 and scalar[-1] == scalar[0]:
            yield tokens, scalar[1:-1]
            continue
        if scalar[:1] in ("'", '"', "[", "{"):
            end, multiline, closed = ci._opaque_end(scalar, lines, i)
            if not closed:
                lost["unterminated_scalar"] += 1
            if multiline:
                i = end
                yield tokens, ""
                continue
        yield tokens, scalar


class _Surface:
    def __init__(self):
        self.lists: dict[str, list[str]] = {k: [] for k in LIMITS}
        self.name = ""
        self.truncated: Counter[str] = Counter()
        self.target_not_identified = 0

    def add(self, kind, value):
        if not value:
            return
        items = self.lists[kind]
        if value in items:
            return
        if len(items) >= LIMITS[kind]:
            self.truncated[kind] += 1
            return
        items.append(value)


def _key(tokens, n):
    return tokens[n][2:] if len(tokens) > n and tokens[n].startswith("K:") else None


def _github(tokens, scalar, out):
    top = _key(tokens, 0)
    if tokens == ["K:name"]:
        out.name = _clean(scalar)
    elif top == "on":
        if len(tokens) == 1 and scalar:
            listed = _GITHUB_EVENTS_LIST.fullmatch(scalar)
            for word in listed[1].split(",") if listed else [scalar]:
                if _NAME.fullmatch(word.strip()):
                    out.add("events", word.strip())
        elif len(tokens) == 2 and _key(tokens, 1):
            out.add("events", _key(tokens, 1))
        elif tokens == ["K:on", "I", "V"] and _NAME.fullmatch(scalar):
            out.add("events", scalar)
    elif top == "jobs" and len(tokens) >= 2:
        job = _key(tokens, 1)
        if job is None or not _NAME.fullmatch(job):
            return
        if len(tokens) == 2:
            out.add("jobs", job)
            return
        field = tokens[2:]
        if field == ["K:name"]:
            label = _clean(scalar)
            out.add("jobs", f"{job} ({label})" if label else job)
            out.lists["jobs"][:] = [j for j in out.lists["jobs"] if j != job]
        elif field == ["K:uses"]:
            _uses(scalar, out)
        elif field in (["K:container"], ["K:container", "K:image"]) or (
            len(field) == 3 and field[0] == "K:services" and field[2] == "K:image"
        ):
            _image(scalar, out)
        elif field in (["K:defaults", "K:run", "K:working-directory"],):
            _path(scalar, out)
        elif field[:2] == ["K:steps", "I"] and len(field) == 3:
            step = field[2]
            if step == "K:name":
                out.add("steps", _clean(scalar))
            elif step == "K:uses":
                _uses(scalar, out)
            elif step == "K:working-directory":
                _path(scalar, out)


def _azure(tokens, scalar, out):
    if tokens == ["K:name"]:
        if "$" not in scalar:
            out.name = _clean(scalar)
        return
    if len(tokens) == 1 and _key(tokens, 0) in ("trigger", "pr", "schedules"):
        out.add("events", _key(tokens, 0))
        return
    last = _key(tokens, len(tokens) - 1)
    in_item = len(tokens) >= 2 and tokens[-2] == "I"
    if in_item and last in ("stage", "job", "deployment") and _NAME.fullmatch(scalar):
        out.add("jobs", scalar)
    elif in_item and last == "displayName":
        kind = "steps" if len(tokens) >= 3 and tokens[-3] == "K:steps" else "jobs"
        out.add(kind, _clean(scalar))
    elif in_item and last == "task" and tokens[-3:-2] == ["K:steps"]:
        if _TASK.fullmatch(scalar):
            out.add("tasks", scalar)
    elif last == "template" and scalar:
        _path(scalar.split("@", 1)[0], out)
    elif last == "image" and "K:containers" in tokens:
        _image(scalar, out)
    elif last == "workingDirectory":
        _path(scalar, out)


def _uses(value, out):
    value = value.strip()
    if value.startswith("docker://"):
        _image(value[len("docker://") :], out)
    elif value.startswith("./"):
        _path(value, out)
    else:
        name = value.split("@", 1)[0]
        if _ACTION.fullmatch(name):
            out.add("actions", name)


def _image(value, out):
    value = value.strip()
    if value and "$" not in value and _IMAGE.fullmatch(value.split("@", 1)[0]):
        out.add("images", value.split("@", 1)[0])


def _path(value, out):
    value = value.strip()
    if value and "$" not in value and "://" not in value and _PATH.fullmatch(value):
        parts = [p for p in value.split("/") if p not in ("", ".")]
        if parts and ".." not in parts:
            out.add("paths", "/".join(parts))


def _program(tokens, out):
    """The program a command starts, by the rules in the module docstring."""
    while tokens and tokens[0] in _WRAPPERS:
        tokens = tokens[1:]
    if not tokens:
        return
    first = tokens[0]
    if "=" in first or "$" in first or "`" in first or "%" in first:
        return
    if "/" in first:
        if _PATH.fullmatch(first) and not first.startswith("/"):
            _path(first, out)
        first = first.rsplit("/", 1)[-1]
    if not _PROGRAM.fullmatch(first) or first in _BUILTINS:
        return
    out.add("programs", first)
    args = tokens[1:]
    if first == "docker" and args[:1] in (["run"], ["pull"]):
        image, _ = mcp_config._positional(args[1:], _DOCKER_FLAGS)
        if image and "$" not in image and _IMAGE.fullmatch(image):
            out.add("images", image)
        else:
            out.target_not_identified += 1
    elif first in mcp_config.LAUNCHERS:
        package = mcp_config._package(first, args)
        if package:
            out.add("programs", f"{first} {package}")
        else:
            out.target_not_identified += 1
    for arg in args:
        # A local path a command names: kept only if the scan finds it in the repository.
        if "/" in arg and not arg.startswith(("-", "/")) and _PATH.fullmatch(arg):
            _path(arg, out)


def extract(text, flavor):
    """The declared surface of one workflow (flavor "github") or pipeline ("azure")."""
    out = _Surface()
    handler = _github if flavor == "github" else _azure
    lost: Counter[str] = Counter()
    for tokens, scalar in _walk(text, lost):
        handler(tokens, scalar, out)
    for body in ci._script_bodies(text, flavor, Counter()):
        for line in ci.skip_heredocs(ci._logical_lines(body)):
            for segment in ci._segments(line):
                tokens, _ = ci._tokens(segment)
                _program(tokens, out)
    return {
        "name": out.name,
        **{k: list(v) for k, v in out.lists.items()},
        "truncated": dict(sorted(out.truncated.items())),
        "program_target_not_identified": out.target_not_identified,
        "unterminated_scalar": lost["unterminated_scalar"],
    }


# A workflow's own name or filename can say "security" while it runs no scanner at all (bootstrap,
# tests, lint): the name is the author's label, not verified against what the workflow invokes.
# Bounded, known tool names only; absence from this list is not evidence a tool is unused elsewhere.
_SECURITY_NAME_HINT = re.compile(
    r"secur|secret|vuln|sast|pentest|compliance", re.IGNORECASE
)
_KNOWN_SCANNER_TOOLS = frozenset(
    [
        "gitleaks",
        "semgrep",
        "trivy",
        "snyk",
        "bandit",
        "trufflehog",
        "codeql",
        "grype",
        "sonar",
        "sonarqube",
        "sonar-scanner",
        "checkov",
        "tfsec",
        "safety",
        "dependency-check",
        "nmap",
        "zap",
        "osv-scanner",
    ]
)
NO_SCANNER_NOTE = (
    "named security-related, but no recognized scanner tool is among the programs or images "
    "read here; this is what the workflow actually invokes, not what its name suggests"
)


def _security_name_but_no_scanner(name_hint, surface):
    if not name_hint or not _SECURITY_NAME_HINT.search(name_hint):
        return False
    haystack = " ".join(surface["programs"] + surface["images"]).lower()
    return not any(tool in haystack for tool in _KNOWN_SCANNER_TOOLS)


def describe(rel, surface, existing_paths):
    """(summary, responsibility, references) for a capability from extract()'s result."""
    summary = surface["name"] or rel.rsplit("/", 1)[-1]
    parts = []
    labels = (
        ("events", "on"),
        ("jobs", "jobs"),
        ("steps", "steps"),
        ("actions", "actions"),
        ("tasks", "tasks"),
        ("images", "images"),
        ("programs", "programs"),
    )
    for key, label in labels:
        if surface[key]:
            parts.append(f"{label}: " + ", ".join(surface[key]))
    if existing_paths:
        parts.append("paths: " + ", ".join(existing_paths))
    if (surface["programs"] or surface["images"]) and _security_name_but_no_scanner(
        f"{summary} {rel}", surface
    ):
        parts.append(NO_SCANNER_NOTE)
    responsibility = f"CI {rel}; " + "; ".join(parts) if parts else f"CI {rel}"
    truncated = False
    if len(responsibility) > MAX_RESPONSIBILITY:
        responsibility = responsibility[: MAX_RESPONSIBILITY - 1].rstrip() + "…"
        truncated = True
    return summary, responsibility, truncated
