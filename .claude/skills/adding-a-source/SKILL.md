---
name: adding-a-source
description: "Procedure for adding a find_capabilities source, a new parser, or a new input form to an existing parser in org-context (hooks, MCP configs, CI workflows, manifests, package files). Use before writing the parser code, not after a bug: it starts with what is stored and what must never be, then writes the leak, generator and fuzz tests first, then checks real-repository layouts. Skip for changes that read no new repository input (docs, MCP response shape, wiki tooling)."
---

# Adding a source or a parser

Most fixes in this repository's history were one of three things, each found after merge:

- an input form a hand-written parser lost without a trace (the `workflow_refs` and CI-install
  chains, the npm `postinstall` that was reported nowhere);
- a value stored where only a name belonged (an option's value stored as an MCP launcher's
  package, found by an external review);
- a real repository layout nobody had tried (packages under `modules/<x>`, a project found only by
  its own name, a security stack that lived only in CI).

Each step below closes one of those. Do them in order; step 1 is the one past PRs skipped.

## 1. Write what is stored, and what must never be, before any code

Make a table of every field the source will store, where each comes from, and its bound. Then a
second list: what the input holds that must never be stored (values, arguments, env, headers, with,
inputs, if expressions, URLs, command bodies, free text beyond a bound). Show both to the user and
get agreement before writing the parser. Open questions (one capability per file or per item,
whether free text is searchable) are decided here, with a recommendation.

## 2. A rule for every derived field: unsure means omitted and counted

For each field computed from input (a package from launcher arguments, an image from `docker run`,
a program from a command line), write the rule that decides it, and what happens when the rule
cannot decide:

- walk only syntax you know (known no-value flags); stop at anything else, since its value may
  follow;
- when unsure, store nothing and count it in coverage (`*_not_identified`), and say so in the row
  when it matters to a reader;
- a value is kept only when something outside the input vouches for it (a path is stored only if
  it exists in the repository).

## 3. Tests before the parser

Write these first and watch them fail:

1. **Values never stored or served.** A fixture with a distinct `SECRET_*` value in every place a
   value can sit (each field from the step-1 list, an assignment before a command, an argument
   after an unknown option, a value with a script extension, a URL, a path that does not exist).
   Assert none appears in a dump of `capabilities`, `evidence`, `scan_coverage` and `dependencies`,
   nor in `find_capabilities` and `project_card` responses. In the same test, assert the fields
   that should be stored are there (the positive control), in both places.
2. **A generator in `tests/test_no_silent_drop.py`.** Random mixes of the input forms with known
   ground truth: every declaration is a row or a counted note, and no `SECRET_*` value appears in
   the parser's output. Write the expected lists in the test, not read from the code under test.
3. **A fuzz seed in `tests/test_fuzz_entry_points.py`**, with the output bounds checked. Run it once
   deep: `ORG_CONTEXT_FUZZ_ITERATIONS=20000`.

## 4. Prove the tests can fail

- **Against main:** copy the new tests over `git archive origin/main` in the scratchpad and run
  them; the scan-level ones must fail there. Record which and how in the PR body.
- **Sabotage:** patch the function the test runs (not a constant the path may not read) to leak,
  e.g. also store the whole command, and confirm the leak test fails.

## 5. Real-repository layouts

Check the new source against layouts that already broke this project, and add a test where it
applies:

- packages below the root outside `packages/`, `apps/`, `services/`, `libs/` (`modules/<x>`,
  `samples/<group>/<x>`);
- CI below the root (`modules/x/.github/workflows`: GitHub does not run it) and pipelines at any path;
- sample and red-team folders whose declarations are not the product's;
- a root that is a git subdirectory (`git_root_relation: subdirectory`);
- names a user searches for (the project's own name, step names) versus words only a description
  holds;
- files with no manifest of their own, and lifecycle hooks (`postinstall`) that run on install.

## 6. Register it everywhere at once

- one row in `org_context/capability_sources.py` (evidence kind, declaration source, semantics,
  coverage key, rescan text); `tests/test_capability_sources.py` fails until the rest agree;
- a coverage block with counts, `truncated`, skips and a rules version, so `inventory_status` can
  recommend a rescan of inventories built with older rules;
- README, `docs/CAPABILITY_MANIFEST.md` and the declaration-source lists, and CHANGELOG;
- run `org-context wiki fix .` and `wiki audit` on the pages it touches before committing.

## 7. A value run

Build a synthetic repository shaped like the pilot that motivated the change and ask the agent's
question through `find_capabilities`: the motivating query must find the source's row, a nonsense
word must find nothing. After merge, ask the user to re-run the pilot on the real repository; the
real repository's content stays local.

## Done when

- the step-1 tables were agreed;
- every derived field has an "unsure" rule and a coverage count;
- leak, generator and fuzz tests exist, fail on main, and the leak test fails under sabotage;
- the layouts in step 5 were checked;
- the PR body records the positive and sabotage controls.
