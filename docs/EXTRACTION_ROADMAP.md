# Extraction roadmap: open items

This document tracks what is still open after the review rounds 7-9, and the
order in which to take it. It complements the product [ROADMAP](../ROADMAP.md),
which stays the source for phases and invariants. Nothing here is a commitment
to build; every item names what would close it. Numerical success thresholds
need an owner decision.

Legend: **Correctness** (a wrong assertion), **Coverage honesty** (a gap that is
not reported), **Hardening** (safe today, cheap to tighten), **Decision** (needs
an owner choice), **Evaluation** (needs measurement, not code).

## 1. Where things stand

Closed and covered by regression tests (round 7: R6-R10, round 8: R7/R9/R10
follow-ups, round 9: R9-A and R9-B, the last pending in PR #17):

- An oversized capability manifest fails the root scan and keeps the snapshot.
- Manifest-referenced files and the main scan share one read cache and one 2 MB
  budget; each file is read once.
- Manifest paths keep exact identity (edge whitespace is rejected).
- CI install extraction reads only real step command fields, keeps folded and
  literal scalar semantics (including explicit indentation indicators), and keeps
  multi-line quoted scalars, flow collections and values with node properties
  opaque until their end is established.
- Unreadable CI forms (flow-style `steps:`, unterminated scalars hiding installs)
  are counted in coverage.

No known open correctness finding remains at the time of writing. The items below
are gaps, decisions and measurements.

## 2. The parsing layer (Decision)

The CI extractor is a handwritten, indentation-based YAML subset plus a lexical
shell reader. Three consecutive review rounds found a new member of the same
family (data read as structure). The invariant now in force is: **scalar
contents stay opaque until the scalar's end is established; a resource limit is
not evidence that it ended.**

| Option | What it means | Main cost |
| --- | --- | --- |
| A. Keep the subset, widen the safety net | Keep the lexical extractor; extend the PyYAML differential test (Azure flavor, more command forms, more scalar styles) and run it on every change. | Gaps are found by generators, not by construction. |
| B. Handwritten tokenizer | Replace line-by-line matching with a real scanner (indentation, quotes, flow, block scalars, properties). | A few hundred lines and many tests; still owned code. |
| C. A maintained parser | Use a YAML library for workflow files. | The project has `dependencies = []`; a runtime dependency is a separate design decision (safe loading only, bounded size and depth, anchor/alias expansion limits, line mapping, error semantics). |

Recommendation: stay on A while the differential test keeps passing; move to B
or C only if it finds a new class of gap after its generators are widened. That
trigger needs an owner-approved threshold. Do not decide C implicitly by adding
an import.

Exit: a written decision, with the differential test as the evidence.

## 3. Known extraction gaps

| Gap | Kind | Today | Next step |
| --- | --- | --- | --- |
| Flow-style `steps: [...]` | Coverage honesty | Counted as `ci_install_unsupported` when it holds an install command | Parse it only if option B or C is chosen. |
| Multi-line quoted command scalars | Coverage honesty | Counted as `ci_install_unsupported` | Join the quoted lines with YAML folding rules. |
| Heredocs, PowerShell backtick continuation | Coverage honesty | Not handled, not reported | Detect and count as unsupported. |
| Unknown value-taking options | Correctness (limited) | The option's value can be read as a package name | Extend the option lists as they are observed; consider counting unknown `--opt value` pairs as unsupported. |
| Unrecognised commands (`uvx`, `npm add`, `npm ci`, `yarn`, `pnpm`, `py -m pip`, `poetry`) | Coverage | Ignored silently | Decide per command whether it is a declaration; report the rest. |
| `pip install --upgrade pip` and similar tooling rows | Noise | Stored as a `ci-install` dependency named `pip` | Filter or label bootstrap tools if it hides real tools in results. |
| Nested packages (for example `modules/evaluation/pyproject.toml`) | Coverage | Listed as unsupported; needs explicit roots | Optional bounded discovery of nested manifests. |
| CI script bodies, `make`/`tox`/`nox`, Dockerfiles, lockfiles | Out of scope | Not followed | Consider SBOM import instead of more parsers (product roadmap, phase 3). |
| Azure templates and `extends` | Coverage | Not expanded | Only if an evaluation shows it matters. |

## 4. Frontmatter and manifest items (mostly Hardening)

From the reviews of the skill/agent frontmatter indexer. None is a known wrong
assertion.

- **A column-0 list under an ignored key** (for example `tools:` followed by
  `- Read`) marks the whole skill or agent malformed. This is common in agent
  files, so it is the one item here likely to matter in practice. Fix: skip such
  items while the current key is ignored. Needs a spec change (3.3).
- **Comments inside a multi-line plain value** are kept as text; YAML ends the
  scalar at a whole-line comment.
- **Valid surrogate-pair escapes** (an emoji written as two `\u` escapes) are
  rejected instead of combined.
- **Manifest paths** only reject control characters; bidi and zero-width
  characters are rejected for skill paths and fields but not for manifest paths.
- **Check-then-open gap on parent directories.** Only the last path part is
  opened with `O_NOFOLLOW`. It needs a concurrent local attacker. Fix: open
  relative to a directory descriptor, or compare `fstat` with the earlier `lstat`.
- **Determinism above 256 candidates.** Collection stops in directory order and
  sorts afterwards, so which 64 skills are indexed can differ between machines.
  Fix: sort before capping, or report the cap in coverage.
- **`coverage['checked']`** lists skill paths while the spec says it keeps its
  old meaning. Settle which one is intended and fix the other.
- **Case-insensitive filesystems and `Path.glob` across Python versions** were not
  checked. Add a Windows/macOS test for `skill.md` versus `SKILL.md`.

## 5. Tests and checks

- Widen the differential test: Azure flavor, more recognised commands, quote
  escapes, CRLF line endings, tabs and a BOM (the reviews did not try them).
- Keep boundary tests for every size or count limit (below, at and above).
- Run the suite on the merged head, not only on the PR head.
- Keep the README and the docs in step with the supported subset whenever it
  changes.

## 6. Product evaluation (Evaluation)

The tool is fit for a controlled local discovery pilot. It is **not** evidence
that agents finish work faster, cheaper or more accurately; that needs
measurement. Follow [PILOT_EVAL](PILOT_EVAL.md):

1. Pick 5-10 representative tasks across several approved repositories.
2. Compare the same agent, model, revisions and inputs with ordinary tools
   alone, org-context, a symbol tool, and the combination. Use fresh sessions
   and control the order.
3. Measure correct source identification, false matches and unsupported claims,
   task success, elapsed time, tool calls, token use, and setup and
   map-maintenance cost. Include tasks with no matching capability and stale
   declarations.
4. If the combination helps, document the handoff first; add an adapter only for
   a specific repetitive handoff.

### Serena (experiment, not a commitment)

Run a separate local Serena MCP server next to org-context rather than embedding
it in scans. org-context answers which project, capability and source are
relevant, with provenance and coverage; Serena inspects symbols and references
inside the chosen local projects; the agent chooses tools and verifies. Serena
already supports several projects, so org-context's value has to be shown in
capability discovery, provenance and task routing, not in repository count.

Licensing, as reported by the round 9 review and to be re-verified against the
exact version before any reuse: the Serena v2 application is GPL-3.0-or-later,
the SolidLSP component is MIT and reusable separately. A separate MCP process is
an architecture choice, not a statement that obligations disappear.

If a local resolver is ever needed, start with symbol lookup and reference
lookup only, return explicit unsupported or ambiguous results, and record the
repository revision and worktree state apart from declarations. Evaluate reusing
SolidLSP before building a language-server layer. A small Python-only AST lookup
is not equivalent to cross-language references.

## 7. Suggested order

1. Merge PR #17 (R9-A, R9-B); re-run the suite on the merged head.
2. Settle the frontmatter list handling (section 4, first item) and sort before
   capping candidates.
3. Widen the differential test and report heredocs and unknown option pairs
   (section 3).
4. Run the pilot (section 6). Decide the parsing option (section 2) with its
   evidence.
5. Only then consider the Serena experiment or any new extraction source.

## 8. Boundaries

Local, read-only discovery; no script execution; no runtime-ground-truth claims;
no Security or Eval approval authority; no implicit approval to create
identities, change permissions or deploy. Declarations are not runtime facts. See
the invariants in the [ROADMAP](../ROADMAP.md).
