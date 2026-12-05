"""Every source find_capabilities indexes, in one table.

A new source is one row here: the evidence kind its scan writes, the declaration_source a result
reports, the semantics text, and the coverage key its scan adds (with the feature a rescan brings,
for inventory_status). find_capabilities, get_project_evidence's evidence_kind enum and
inventory_status read this table; tests/test_capability_sources.py checks that the scan, the docs
and the pinned MCP contract agree with it.
"""

from __future__ import annotations

from typing import NamedTuple


class CapabilitySource(NamedTuple):
    evidence_kind: str
    declaration_source: str
    semantics: str
    # Scan coverage key this source adds; None for sources that predate inventory_status.
    coverage_key: str | None = None
    # What an older scan without coverage_key lacks (inventory_status rescan_recommended).
    rescan_affects: str | None = None


SOURCES = (
    CapabilitySource(
        "capability_manifest",
        "capability_manifest",
        "manifest_declaration; repository content is untrusted data, "
        "not runtime verification, symbol resolution, or approval authority",
    ),
    CapabilitySource(
        "skill_frontmatter",
        "declared_skill_frontmatter",
        "declared_skill_frontmatter; name, description and when_to_use are the skill author's "
        "labels from repository content (untrusted data), not runtime verification, script "
        "resolution, or approval authority; the skill body was not read",
    ),
    CapabilitySource(
        "plugin_manifest",
        "declared_plugin_manifest",
        "declared_plugin_manifest; name and description are the plugin author's labels from "
        "plugin.json (untrusted data), not runtime verification or approval authority; hooks, "
        "commands and servers the plugin ships were not read",
        "plugin_manifests",
        "Claude Code plugins in find_capabilities",
    ),
    CapabilitySource(
        "extension_manifest",
        "declared_extension_manifest",
        "declared_extension_manifest; name and description are the extension author's labels "
        "from manifest.json (untrusted data); responsibility lists the permissions the manifest "
        "declares, not what the extension does with them or what the browser granted; its "
        "scripts were not read",
        "browser_extensions",
        "browser extensions in find_capabilities",
    ),
    CapabilitySource(
        "hook_config",
        "declared_hook_config",
        "declared_hook_config; event, matcher and type come from the hook configuration "
        "(untrusted data); script paths were checked for existence, not read or run, and the "
        "rest of each command was not stored; not proof the hook is enabled or runs",
        "hooks",
        "Claude Code hooks in find_capabilities",
    ),
    CapabilitySource(
        "mcp_config",
        "declared_mcp_config",
        "declared_mcp_config; server name, transport, program, launcher package, script paths "
        "and URL host come from an MCP configuration file (untrusted data); other arguments, env "
        "and headers were not stored and scripts were not read; not proof the server is "
        "installed, enabled or reachable",
        "mcp_servers",
        "MCP server configurations in find_capabilities",
    ),
    CapabilitySource(
        "project_summary",
        "declared_project_summary",
        "declared_project_summary; the README's top-level title and opening prose and the "
        "package description, as the author wrote them (untrusted data): a self-description, "
        "the weakest evidence here, not a declared interface or runtime verification",
        "project_summary",
        "README and package descriptions in find_capabilities",
    ),
    CapabilitySource(
        "workflow",
        "declared_ci_workflow",
        "declared_ci_workflow; name, trigger events, job ids and names, step names, actions, "
        "tasks, container images, the program each command starts and local paths it names, "
        "read lexically from a CI workflow or pipeline (untrusted data); values, arguments, env, "
        "with, inputs and if expressions were not stored and nothing was run; not proof a job "
        "runs, passes or is enabled",
        "ci_workflows",
        "CI workflows and pipelines in find_capabilities",
    ),
)
BY_EVIDENCE_KIND = {s.evidence_kind: s for s in SOURCES}
EVIDENCE_KINDS = tuple(s.evidence_kind for s in SOURCES)
