"""Structured explanation of an empty discovery page.

An empty page can mean three different things, and callers must not treat them alike:

* ``no_sources_in_scope``: the inventory holds no mapped declarations of the kind the tool searches
  within the query scope, so nothing could match (a coverage gap);
* ``no_match_in_scope``: such declarations exist in scope, but none matched the query;
* ``end_of_pagination``: matches exist, but the requested offset is at or past the last one.

The explanation is derived from counts over the same read snapshot as the result. It describes what
the inventory covers, never the repositories or runtime.
"""

NO_SOURCES = "no_sources_in_scope"
NO_MATCH = "no_match_in_scope"
END_OF_PAGES = "end_of_pagination"
KINDS = (NO_SOURCES, NO_MATCH, END_OF_PAGES)

_MEANING = {
    NO_SOURCES: (
        "The inventory has no mapped declarations of the kind this tool searches within the "
        "query scope, so nothing could match. This is a coverage gap, not a finding about "
        "the repositories."
    ),
    NO_MATCH: (
        "Declarations of the kind this tool searches exist within the query scope, but none "
        "matched the query. This says nothing about sources the inventory does not cover."
    ),
    END_OF_PAGES: (
        "Matches exist, but the requested offset is at or past the last one. There is "
        "nothing more to page through."
    ),
}
_NEXT = {
    NO_SOURCES: "Check the scope arguments, scan or rescan the relevant roots, or inspect approved local files directly.",
    NO_MATCH: "Retry with the exact declared name, check coverage and omissions on project_card, or inspect approved local files directly.",
    END_OF_PAGES: "Use offset 0, or the next_offset of the previous page, to read the matches.",
}


def explain(kind, tool, scope, sources, detail=None, **extra):
    """Build the ``empty_result`` object; ``scope`` and ``sources`` are plain counts and names."""
    if kind not in KINDS:
        raise ValueError("unknown empty-result kind")
    out = {
        "kind": kind,
        "tool": tool,
        "meaning": _MEANING[kind],
        "next_step": _NEXT[kind],
        "scope": scope,
        "sources_in_scope": sources,
        "does_not_mean": "that the technology, capability or configuration is absent, unused or not deployed",
    }
    if detail:
        out["detail"] = detail
    out.update(extra)
    return out
