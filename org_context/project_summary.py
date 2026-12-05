"""What a project says it is: the README's opening prose and the package description.

Most repositories declare no skill, plugin, hook or manifest, so find_capabilities had nothing to
match for them: a Telegram bot or a PDF pipeline was invisible. This source indexes one capability
per project from text the scan already reads: the README's top-level title and opening prose, and the
``description`` and ``name`` of a root pyproject.toml or package.json (a search for a project by its
own name found nothing when its description did not repeat it). It is the author's self-description, the
weakest evidence find_capabilities carries: not a declaration of an interface, not verified.
README text is read only when the scan opts in (``scan --index-readme-summary``), because default
MCP sessions withhold README bodies. Matching stays lexical. Badges, images, HTML, tables, headings
and code blocks are skipped.
"""

from __future__ import annotations

import json
import re
import tomllib
import unicodedata

from . import skill_frontmatter as sf

ROLE = "project"
COMPONENT = "project"
CAPABILITY_ID = "project-summary"
DECLARATION_SOURCE = "declared_project_summary"
EVIDENCE_KIND = "project_summary"
EVIDENCE_METHOD = "bounded_lexical_extraction"
MAX_LINES = 150
MAX_PROSE = 600
MAX_TITLE = 160
MAX_DESCRIPTION = 300
SKIP_REASONS = ("no_text", "duplicate_capability_id")

_FENCE = re.compile(r"^\s{0,3}(```|~~~)")
_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_SETEXT = re.compile(r"^\s{0,3}(=+|-+)\s*$")
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_REF_LINK = re.compile(r"\[([^\]]*)\]\[[^\]]*\]")
_TAG = re.compile(r"<[^>]{0,500}>")
_MARKUP = re.compile(r"[*_`]+")
_LEAD = re.compile(r"^\s*(?:>\s*)+|^\s*(?:[-*+]|\d{1,3}[.)])\s+")
_RULE = re.compile(r"^\s{0,3}([-*_])(\s*\1){2,}\s*$")


def _clean(text, limit):
    text = "".join(
        " "
        if unicodedata.category(c) in sf._REJECTED_CATEGORIES or ord(c) in sf._BIDI
        else c
        for c in str(text)
    )
    text = sf._WS.sub(" ", text).strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def _inline(line):
    line = _IMAGE.sub(" ", line)
    line = _LINK.sub(r"\1", line)
    line = _REF_LINK.sub(r"\1", line)
    line = _TAG.sub(" ", line)
    line = _LEAD.sub("", line)
    return _MARKUP.sub("", line).strip()


def from_readme(text):
    """(title, prose) from the opening of a README; either may be empty."""
    lines = str(text).splitlines()[:MAX_LINES]
    if lines and lines[0].strip() == "---":  # YAML frontmatter
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                lines = lines[i + 1 :]
                break
    title = ""
    prose: list[str] = []
    size = 0
    fenced = False
    for i, line in enumerate(lines):
        if _FENCE.match(line):
            fenced = not fenced
            continue
        if fenced or not line.strip() or line.lstrip().startswith("|"):
            continue
        if _RULE.match(line):
            continue
        heading = _HEADING.match(line)
        if heading or (
            i + 1 < len(lines) and line.strip() and _SETEXT.match(lines[i + 1])
        ):
            top = (
                len(heading.group(1)) == 1
                if heading
                else lines[i + 1].strip().startswith("=")
            )
            if top and not title and not prose:
                title = _clean(
                    _inline(heading.group(2) if heading else line), MAX_TITLE
                )
            continue
        if _SETEXT.match(line):
            continue
        words = _inline(line)
        if len(re.findall(r"\w{2,}", words)) < 2:  # a badge row or stray symbol
            continue
        prose.append(words)
        size += len(words) + 1
        if size >= MAX_PROSE:
            break
    return title, _clean(" ".join(prose), MAX_PROSE)


def package_description(name, text):
    """The description a root pyproject.toml or package.json declares, or ''."""
    value = None
    if name == "pyproject.toml":
        project = tomllib.loads(text).get("project")
        value = project.get("description") if isinstance(project, dict) else None
    elif name == "package.json":
        doc = json.loads(text)
        value = doc.get("description") if isinstance(doc, dict) else None
    return _clean(value, MAX_DESCRIPTION) if isinstance(value, str) else ""


def declaration(readme, description, taken_ids, readme_opt_in=False, names=()):
    """One capability from (path, text) of the README, (path, description) and the declared
    package names ({"name", "path", ...} from the root manifests); coverage too.

    ``readme`` is None unless the scan opted in (``scan --index-readme-summary``): README text is
    withheld from default MCP sessions, so it is indexed only when whoever builds the inventory
    chooses to make its opening searchable.
    """
    title, prose = from_readme(readme[1]) if readme else ("", "")
    desc_path, desc = description if description else ("", "")
    coverage = {
        "semantics": DECLARATION_SOURCE
        + "; README top-level title and opening prose, and the package description; "
        "the author's self-description, not verified",
        "readme_opt_in": readme_opt_in,
        "readme": readme[0] if readme else None,
        "package_description_from": desc_path or None,
        "package_names_from": sorted({n["path"] for n in names}),
        "limits": {
            "readme_lines": MAX_LINES,
            "prose_chars": MAX_PROSE,
            "description_chars": MAX_DESCRIPTION,
        },
        "indexed": 0,
        "skipped": None,
    }
    if not (title or prose or desc or names):
        coverage["skipped"] = "no_text" if (readme or description) else None
        return None, coverage
    if CAPABILITY_ID in taken_ids:
        coverage["skipped"] = "duplicate_capability_id"
        return None, coverage
    parts = []
    if prose:
        parts.append(f"README ({readme[0]}): {prose}")
    if desc:
        parts.append(f"Package description ({desc_path}): {desc}")
    for n in names:
        parts.append(f"Package name ({n['path']}): {n['name']}")
    coverage["indexed"] = 1
    paths = list(
        dict.fromkeys(
            p
            for p in ((readme or ("",))[0], desc_path, *(n["path"] for n in names))
            if p
        )
    )
    return {
        "paths": paths,
        "component": COMPONENT,
        "role": ROLE,
        "capability_id": CAPABILITY_ID,
        "summary": title
        or _clean(desc or prose or ", ".join(n["name"] for n in names), MAX_TITLE),
        "responsibility": " ".join(parts) or title,
    }, coverage
