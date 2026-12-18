"""Browser extension manifests (`manifest.json` with `manifest_version` 2 or 3) as capabilities.

A separate, bounded pass like skill frontmatter: a file that cannot be used is skipped with a reason,
never failing the root scan, and its reads do not count against the main scan's limits. Only
`name`, `description`, `version`, `manifest_version` and the declared permission lists are read;
scripts the extension ships are not.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from typing import Any

from . import skill_frontmatter as sf
from .validation import CAP_ID, validate_relpath

PATTERNS = (
    "manifest.json",
    "*/manifest.json",
    "*/*/manifest.json",
    "*/*/*/manifest.json",
)
ROLE = "browser-extension"
DECLARATION_SOURCE = "declared_extension_manifest"
EVIDENCE_KIND = "extension_manifest"
EVIDENCE_METHOD = "bounded_json_parser"
MAX_BYTES = 65536
MAX_CANDIDATES = 256
MAX_FILES = 64
MAX_SKIPPED_LISTED = 64
RESPONSIBILITY_MAX = 1024
FIELDS = (
    "name",
    "description",
    "manifest_version",
    "permissions",
    "optional_permissions",
    "host_permissions",
    "content_scripts[].matches",
)
SKIP_REASONS = (
    "invalid_path",
    "symlink",
    "not_a_file",
    "read_error",
    "too_large",
    "malformed_json",
    "not_an_extension",
    "missing_name",
    "invalid_name",
    "localized_text",
    "missing_description",
    "invalid_field",
    "field_too_long",
    "duplicate_capability_id",
    "file_limit",
    "candidate_limit",
)
_SLUG_GAP = re.compile(r"[^a-z0-9._-]+")
_LOCALIZED = re.compile(r"^__MSG_[A-Za-z0-9_@]+__$")


class _Skip(ValueError):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _text(value, missing):
    if not isinstance(value, str):
        raise _Skip(missing)
    try:
        value = sf._normalize(value)
    except sf.FrontmatterError:
        raise _Skip("invalid_field") from None
    if not value:
        raise _Skip(missing)
    if _LOCALIZED.fullmatch(value):
        # The text lives in _locales/<lang>/messages.json, which is not read.
        raise _Skip("localized_text")
    return value


def _strings(value):
    if value is None:
        return []
    if not isinstance(value, list):
        raise _Skip("invalid_field")
    out: list[str] = []
    for item in value:
        if not isinstance(item, str):
            # MV2 permissions may hold objects (e.g. usbDevices); they are not labels.
            continue
        try:
            item = sf._normalize(item)
        except sf.FrontmatterError:
            raise _Skip("invalid_field") from None
        if item and item not in out:
            out.append(item)
    return out


def _listing(label, items, room):
    """`label: a, b, c` within ``room`` characters, naming how many were left out."""
    if not items:
        return ""
    shown: list[str] = []
    for i, item in enumerate(items):
        more = len(items) - i - 1
        candidate = f"{label}: {', '.join(shown + [item])}" + (
            f" (+{more} more)" if more else ""
        )
        if len(candidate) > room:
            break
        shown.append(item)
    left = len(items) - len(shown)
    return f"{label}: {', '.join(shown)}" + (f" (+{left} more)" if left else "")


def parse(data):
    """The declaration fields of one manifest.json, or _Skip with a reason. Content-free errors."""
    if len(data) > MAX_BYTES:
        raise _Skip("too_large")
    if data.startswith(sf._BOM):
        data = data[len(sf._BOM) :]
    try:
        doc = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        # Chrome tolerates comments in manifest.json; strict JSON is all that is read here.
        raise _Skip("malformed_json") from None
    if not isinstance(doc, dict):
        raise _Skip("not_an_extension")
    version = doc.get("manifest_version")
    if type(version) is not int or version not in (2, 3):
        raise _Skip("not_an_extension")
    name = _text(doc.get("name"), "missing_name")
    slug = _SLUG_GAP.sub("-", name.lower()).strip("-._")
    if not CAP_ID.fullmatch(slug):
        raise _Skip("invalid_name")
    description = _text(doc.get("description"), "missing_description")
    if len(description) > sf.DESCRIPTION_MAX or len(name) > 200:
        raise _Skip("field_too_long")
    scripts = doc.get("content_scripts")
    if scripts is not None and not isinstance(scripts, list):
        raise _Skip("invalid_field")
    matches: list[str] = []
    for script in scripts or []:
        if isinstance(script, dict):
            matches.extend(
                m for m in _strings(script.get("matches")) if m not in matches
            )
    head = f'Browser extension "{name}", Manifest V{version}.'
    parts = [head]
    room = RESPONSIBILITY_MAX - len(head)
    for label, items in (
        ("Permissions", _strings(doc.get("permissions"))),
        ("Optional permissions", _strings(doc.get("optional_permissions"))),
        ("Host permissions", _strings(doc.get("host_permissions"))),
        ("Content scripts match", matches),
    ):
        text = _listing(label, items, room - 2)
        if text:
            parts.append(text + ".")
            room -= len(text) + 2
    return {
        "capability_id": slug,
        "summary": description,
        "responsibility": " ".join(parts),
    }


def _component(root, rel):
    parts = rel.split("/")
    return parts[-2] if len(parts) > 1 else root.name


def collect(root, taken_ids, is_safe):
    """Find extension manifests under ``root`` and parse them within fixed bounds.

    Returns (declarations, coverage). ``is_safe`` is ``cli.safe``.
    """
    # Every match first, then the cut in path order: cut in glob order, which manifests survived
    # depended on the file system's directory order, and the rest were not counted.
    found = sorted(
        (path.relative_to(root).as_posix(), path)
        for pattern in PATTERNS
        for path in root.glob(pattern)
    )
    found = [item for item in found if sf.library_candidate(item[0])]
    candidates: list[Any] = found[:MAX_CANDIDATES]
    truncated = len(found) > MAX_CANDIDATES
    taken = set(taken_ids)
    declarations = []
    skipped: list[dict[str, str]] = []
    not_extensions = 0
    for index, (rel, path) in enumerate(candidates):
        try:
            if index >= MAX_FILES:
                raise _Skip("file_limit")
            try:
                rel.encode("utf-8")
                validate_relpath(rel, "manifest path", ValueError)
                if any(unicodedata.category(c) in sf._REJECTED_CATEGORIES for c in rel):
                    raise ValueError
            except (ValueError, UnicodeEncodeError):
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
            decl = parse(data)
            if decl["capability_id"] in taken:
                raise _Skip("duplicate_capability_id")
        except _Skip as exc:
            if exc.reason == "not_an_extension":
                # A web app manifest or any other manifest.json: counted, not listed.
                not_extensions += 1
                continue
            safe_rel = rel.encode("utf-8", "backslashreplace").decode("utf-8")
            skipped.append({"path": safe_rel, "reason": exc.reason})
            continue
        taken.add(decl["capability_id"])
        declarations.append(
            {
                **decl,
                "path": rel,
                "role": ROLE,
                "component": _component(root, rel),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        )
    for rel, _ in found[MAX_CANDIDATES:]:
        safe_rel = rel.encode("utf-8", "backslashreplace").decode("utf-8")
        skipped.append({"path": safe_rel, "reason": "candidate_limit"})
    by_reason: dict[str, int] = {}
    for item in skipped:
        by_reason[item["reason"]] = by_reason.get(item["reason"], 0) + 1
    coverage = {
        "semantics": DECLARATION_SOURCE
        + "; name, description and declared permissions of manifest.json only, scripts not read",
        "patterns_checked": list(PATTERNS),
        "skipped_directories": sorted(sf.LIBRARY_SKIPPED_DIRS) + [".*"],
        "fields_read": list(FIELDS),
        "limits": {
            "max_bytes": MAX_BYTES,
            "max_files": MAX_FILES,
            "max_candidates": MAX_CANDIDATES,
        },
        "candidates_found": len(candidates),
        "indexed": len(declarations),
        "not_extension_manifests": not_extensions,
        "skipped": skipped[:MAX_SKIPPED_LISTED],
        "skipped_count": len(skipped),
        "skipped_by_reason": dict(sorted(by_reason.items())),
        "truncated": truncated,
    }
    return declarations, coverage
