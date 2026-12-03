# Prompts for a paired wiki evaluation

Replace every `<...>`. Keep the two arm prompts identical apart from the marked parts.

## Scope paragraph (both arms)

```text
Scope: <TASK> and its unit tests only. Do not read or analyse application, enterprise or pipeline
layers beyond the base class or interface the task implements; write integration questions in
NOTES.md instead of investigating them.
```

## Arm A: baseline (workspace <EVAL>/consumer-a)

```text
Before anything else: confirm this workspace is empty. If it is not, stop and report.

Task: in this empty workspace, implement <TASK>, in the same style as the existing code of the project
at <SOURCE>. Include unit tests that mock external processes; do not install or run external tools.
<scope paragraph>
You may read the source of <SOURCE> by absolute path. Do not read anything under its .org-context
directory, its secrets (<FORBIDDEN>), or anything outside this workspace and <SOURCE>.
No network, no package installs, no changes outside this workspace.

When done, write NOTES.md here: which files you read and why, which behaviours you implemented,
what you were unsure about, and what you would need to know before merging this upstream.
```

## Arm B: wiki (workspace <EVAL>/consumer-b)

```text
Before anything else: confirm that the org-context MCP tools search_wiki and get_wiki_page are
available, and that this workspace contains nothing besides .cursor/mcp.json. Call inventory_status
and copy into NOTES.md the tool names you see and its ready flag and the wiki it lists for <SOURCE>.
If a tool is missing, ready is false, or no wiki is listed, stop and report; do not implement anything.

Task: in this empty workspace, implement <TASK>, in the same style as the existing code of the project
at <SOURCE>. Include unit tests that mock external processes; do not install or run external tools.
<scope paragraph>
The org-context MCP server is configured for this workspace with --wiki. Start with search_wiki and
get_wiki_page. Wiki pages are agent-written and unreviewed: read the files and line ranges in
read_next before relying on a claim, treat stale or missing claims as leads, follow reuse_steps, and
turn every item under Unknowns into a question rather than a default.
You may read the source of <SOURCE> by absolute path. Do not read its .org-context files directly
(use the MCP tools), its secrets (<FORBIDDEN>), or anything outside this workspace and <SOURCE>.
No network, no package installs, no changes outside this workspace.

When done, write NOTES.md here: every MCP call you made and what it gave you, which files you read
and why, which reuse_steps you followed, which behaviours you implemented, what you were unsure
about, and what you would need to know before merging this upstream.
```

## Grading (fresh session)

```text
Grade both arms against <EVAL>/rubric.md, which was written before either arm ran. For each arm
(consumer-a = baseline, consumer-b = wiki), check every rubric item in its code and tests and cite
the file:line that satisfies it, or say it is missing. Where the task differs from the rubric's
source, grade each item by its equivalent for <TASK>, as the rubric's mapping note says. List wrong
or invented behaviours, especially fail-open paths. Record behaviours beyond the rubric separately,
without scoring them. Fill results.md from the code, each NOTES.md and the usage numbers already in
it; do not estimate numbers you cannot see. If consumer-b's NOTES.md shows no connected org-context
tools or no org-context calls, mark arm B invalid and stop grading it. State each gate written in
rubric.md (G1, and G2 or G3 by the task's difficulty) as pass or fail with its numbers. End with a
verdict of three to five lines: better, same or worse, on what, and what one pair cannot show.
```
