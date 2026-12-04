---
name: paired-wiki-eval
description: "Runs a paired consumer evaluation of an org-context project wiki: the same build task in two fresh agent sessions, one without the wiki (baseline) and one with the --wiki MCP tools, graded against a rubric written before either arm runs. Hands back a filled results table (rubric items met, wrong or invented behaviours, files read, MCP calls, turns, time, tokens) and a short verdict that says what one pair can and cannot show."
when_to_use: "When a project has a context wiki and the user wants to know whether it helps an agent build something similar elsewhere: 'run the paired eval', 'test the wiki with and without MCP', 'baseline vs wiki arm', 'תריץ את הבדיקה עם ובלי ה-wiki', 'בדיקה אמיתית על הפרויקט'. Not for checking whether wiki claims are correct (that is 'org-context wiki audit')."
---

# Paired wiki evaluation

One task, two arms, one rubric fixed in advance. The only difference between the arms is the wiki. Every
arm runs in a fresh session in its own empty workspace.

## Before you start

Resolve each value and write it down; nothing below is guessed.

- `<SOURCE>`: the project that has the wiki, at a pinned commit: `git -C <SOURCE> rev-parse HEAD`, and
  `git -C <SOURCE> status --short` shows only `.org-context/` (untracked is fine).
- `<ORG_CONTEXT>`: the org-context checkout and its commit: `git -C <ORG_CONTEXT> rev-parse HEAD`.
- `<PY>`: the Python that runs it: `where python` (Windows) or `command -v python3`.
- `<EVAL>`: a new folder for this pair, outside both repositories.
- `<TASK>`: one build task a consumer project would plausibly ask for, close to a wiki blueprint but not a
  copy of an existing component (for example a new adapter in the style of the existing ones).
- `<DIFFICULTY>`: `easy` when the answer sits in one or two files a search finds by name; `hard` when it
  spans several files or depends on a guard or an ordering the code does not name. Decide it from the
  code before either arm runs. A wiki can cost more than it saves on easy tasks and still win on hard ones,
  so a verdict is per difficulty; a full evaluation runs at least one pair of each.
- The model: the same model for both arms; write its name down.
- Forbidden paths in `<SOURCE>`: secrets (`.env`), private corpora; list them for the prompts.

## Procedure

1. **Inventory.** From `<ORG_CONTEXT>`: `<PY> -m org_context.cli --db <EVAL>/inventory.sqlite scan <SOURCE>`.
   Done when `wiki_page_count` > 0 and `coverage.wiki.invalid_pages` is empty and no anchor is stale.
2. **Server check without a client.** `<PY> -m org_context.mcp_server --db <EVAL>/inventory.sqlite --wiki --self-test`.
   Done when the tool list includes `search_wiki` and `get_wiki_page`.
3. **Workspaces.** Create `<EVAL>/consumer-a` (no MCP config at all) and `<EVAL>/consumer-b` containing only
   `.cursor/mcp.json` with a top-level `mcpServers` key (template in `references/mcp.json`). Done when
   `consumer-a` is empty and `consumer-b` lists only `.cursor`.
4. **Rubric first.** In a fresh session, write `<EVAL>/rubric.md` from the source code only (never from
   `.org-context/`): 6-10 required behaviours, each with a `file:line`, plus the wrong (fail-open) ones.
   Add a note mapping each item to `<TASK>`'s equivalent where the task is a different tool. Under it,
   write the gates the verdict will be judged by, before any arm runs:
   - **G1, no regression:** arm B meets at least as many rubric items as arm A.
   - **G2, hard tasks:** arm B meets at least 15% more of the rubric (for N = 8, two more items).
   - **G3, easy tasks:** arm B's tokens are at most 1.10 x arm A's.
   Create `<EVAL>/results.md` with the empty table (see Output). Done when both files exist; the rubric
   and the gates are now frozen.
5. **Baseline arm.** Open `<EVAL>/consumer-a` as the workspace folder. Fresh session, the chosen model, the
   arm A prompt from `references/prompts.md`. Do not intervene. When it ends, copy turns, wall time and
   tokens from the client's usage view into `results.md` before anything else.
6. **Wiki arm.** Open `<EVAL>/consumer-b` itself as the workspace folder (not a parent, not `.cursor`).
   Enable the project server in the client's MCP settings until it shows `org-context` with 9 tools. In a
   throwaway session ask only "List the tools of the org-context MCP server." Then a fresh session with the
   arm B prompt, which begins with the preflight. Record the same numbers as in step 5, plus whether the
   tools were connected (the preflight's tool list) and how many org-context calls the arm made. An arm B
   with no connected tools, or zero org-context calls, is not a wiki result: mark the run invalid and
   repeat it; never grade it as "the wiki did not help".
7. **Grade.** Fresh session with the grading prompt. It cites `file:line` for each rubric item in both
   arms, lists wrong or invented behaviours, records behaviours beyond the rubric separately, and fills
   `results.md` without estimating numbers it cannot see.

## Rules

- Before trusting a zero (no wrong behaviours, no MCP calls), check that the grader could have seen
  one: the rubric lists the fail-open behaviours to look for, and `MCP calls` comes from NOTES.md
  and the client's log, not from the arm's own summary.
- `<SOURCE>` and `<ORG_CONTEXT>` are read-only; arms write only inside their own workspace.
- No network, no installs, no git config changes, no push, in every session.
- Never read secrets or the private corpora named in Before you start.
- Arm B gets wiki content only through MCP, never by reading `.org-context/` files.
- Both arm prompts are identical except for the wiki paragraph and the preflight; change one, change both.
- Nothing from `<SOURCE>` (identifiers, paths, phrases) goes into a public repository.

## Gotchas

- An arm finds files in its workspace → a previous session ran there → stop it, move the files to the arm they belong to (or to `<EVAL>/discarded-run`), restart from step 5 or 6.
- The wiki arm says the MCP tools are missing → the client opened a different folder or the project server is not enabled → open `consumer-b` itself, enable `org-context`, check for 9 tools, start a fresh session.
- `inventory_status` in arm B's preflight says `ready: false`, or lists no wiki for `<SOURCE>` → the server points at another inventory or the scan predates the wiki → fix the `--db` path or rescan, then restart the arm.
- `mcp.json` looks right but nothing loads → the server sits outside an `mcpServers` key, or `python` is not on the client's PATH → use the template; put the full `<PY>` path in `command`.
- An arm spends its budget on the surrounding application → the prompt did not bound the scope → keep the scope paragraph in both prompts; integration questions go to NOTES.md.
- Intervening mid-run "to save tokens" → the pair is no longer comparable → let it finish; discard the pair instead if it went off task.
- The rubric quotes the wiki → it favours arm B → write it from code only, in its own session, before either arm.
- One pair → an observation, not a result → say so in the verdict; repeat with a second task before claiming an effect.

## Output

`<EVAL>/results.md`:

| arm | difficulty | MCP connected | rubric met (x/N) | wrong or invented | beyond rubric | files read | MCP calls | turns | wall time | tokens | interventions | notes |
|---|---|---|---|---|---|---|---|---|---|---|---|---|

followed by each gate (G1, and G2 or G3 by difficulty) as pass or fail with its numbers, then a verdict of
three to five lines: better, same or worse, on which items or costs, and what one pair cannot show.

## Budget

Five sessions (rubric, preflight check, arm A, arm B, grading) and at most 3 user turns of setup before
the wiki arm starts. The run this skill comes from took about 7 setup turns and one discarded session
(approx, from the user's reports). Measure each run's turns and tokens per arm and keep them in
`<EVAL>/results.md`.
