# Bounded CI workflow reference extraction

Status: current local-scanner behavior for conventional CI files. All extracted
references are **lexical declarations only** — never YAML validation, condition
evaluation, template expansion, execution status, deployment state, or approval.

## Scope and supported files

- **GitHub Actions:** `.github/workflows/*.yml` and `.github/workflows/*.yaml`
  - Extracts lexical `uses:` values into retained workflow summary content
    (withheld in default metadata-only MCP `project_card` unless `--evidence-pages`
    is explicitly enabled).
  - Dynamic `${{ ... }}` and unparsed values are counted in `scan_coverage`
    (`omitted_declarations`) without storing the raw text.
- **Azure Pipelines:** conventional root files `azure-pipelines.yml`,
  `azure-pipelines.yaml`, `azure-pipelines-*.yml`, and `azure-pipelines-*.yaml`
  - Extracts constrained `template:` and `resources.repositories` declarations
    into `scan_coverage` and surfaces up to `20` references per file on
    `project_card` under `evidence[].workflow_declarations` without exposing
    file bodies.
  - Nested pipeline files outside the scan root are not auto-discovered.

## CI install commands (`ci-install:<path>` dependencies)

`org_context/ci_installs.py` reads the shell text of GitHub Actions `run:` values
and Azure Pipelines `script:`, `bash:`, `pwsh:` and `powershell:` values (and
`inputs.script` of a CmdLine, Bash or PowerShell task) in the files above.
Nothing is executed, and shell or YAML is never evaluated (no variable
expansion, conditions or matrix).

- **Locating shell text:** only the command field of a real step counts:
  `jobs.<id>.steps[].run` for GitHub, and `steps[].script` / `bash` / `pwsh` /
  `powershell` or `steps[].inputs.script` of a `CmdLine`, `Bash` or `PowerShell` task below
  the known pipeline ancestors (`stages`, `jobs`, `strategy`, `deploy`, ...) for
  Azure. `env`, `with`, other `inputs`, `parameters`, `variables`, `defaults` and any
  other structure are data and never read; unknown structures do not inherit a
  step context. An inline value is one shell line (one level of quotes removed;
  an unclosed quote is `ci_install_unsupported`); a plain multi-line value is
  joined with spaces. In a literal block (`|`) every line is its own shell line.
  In a folded block (`>`, `>-`, `>+`) lines are joined with a space, and blank and
  more-indented lines keep their breaks, as YAML defines. A `run:` line inside a
  block body is shell text, not a new step. Explicit indentation indicators
  (`>2`, `|2`, with chomping) are honored, so more-indented lines stay separate
  lines. In every field, including ones that are never read, multi-line quoted
  scalars and flow collections (`[...]`, `{...}`) are consumed whole and their
  text is opaque data: a lookalike `run:` line inside them is never structure.
  The invariant is that structural parsing never resumes inside a scalar whose
  end has not been established: there is no line limit (the scan is linear in
  the already bounded file), so a long scalar cannot end early. Node properties
  (`&anchor`, `!tag`, `!!str`) before a value are skipped to find its real form,
  also when the value starts on the next line. Aliases are not expanded. A
  multi-line quoted command scalar is `ci_install_unsupported`. Keys containing
  spaces are parsed as keys (so they cannot break the structure), and a `steps:`
  list written in flow style (`steps: [{run: ...}]`) is not read: when it
  contains an install command it is counted as `ci_install_unsupported`. A quote
  or bracket that never closes before the end of the file (invalid YAML) skips
  the rest of the file, as nothing after it can be parsed safely; when
  that text looks like install commands it is counted as
  `ci_install_unterminated_scalar`. The declared CI surface (jobs, steps, actions)
  loses the same rest of the file, and counts it as `ci_surface_unterminated_scalar`
  whatever the text.
- **Shell lines:** comments dropped, `\` continuations joined (up to 20 lines),
  split on `&&`, `||`, `;`, `|`; leading `sudo` and `NAME=value` dropped.
- **Launchers:** `pip`, `python -m pip` and `py -m pip` (the Windows launcher, also
  with a version selector such as `py -3`, `py -3.11`, `py -3.11-64` or `py -V:3.11`)
  are the same command, and so are `python3`, `python3.11`, `pip3.11` and `.exe`
  names. A path-qualified launcher (`/usr/bin/python`, `C:\Python\python.exe`),
  `uv run`, `pipenv`, `poetry` and `conda` are intentionally not recognised and
  not counted. A `-r requirements.txt` install is recorded as
  `ci_install_requirements_file` for that workflow path: it says the file is
  installed there (an expansion that is not followed), not that packages are
  missing, because the scanned `requirements.txt` already declares them.
- **Recognized commands:** `pip install`, `pip3 install`, `python -m pip install`,
  `python3 -m pip install`, `pipx install`, `uv pip install`, `uv tool install`
  (ecosystem `python`, names normalized as for requirements), `npm i`,
  `npm install` (with or without `-g`/`--global`) and `npx <pkg>` (ecosystem
  `npm`, names lowercased; for `npx` only the package, never the command's
  arguments). Others (`poetry`, `yarn`, `pnpm`, `uvx`, `npm ci`, `npm add`, ...)
  are ignored.
- **Stored:** each static package as a dependency row with its specifier
  (`==8.3`, `1.2.3`) and scope `ci-install:<workflow relative path>`, linked to
  the workflow's evidence. Repeats in one file count as `duplicate_declaration`.
- **Counted, never stored** (in `omitted_declarations`): `ci_install_dynamic`
  (`$VAR`, `${{ }}`, `%VAR%`, backticks), `ci_install_requirements_file` (`-r`,
  `-c`), `ci_install_local_or_url` (URLs, paths, archives, `-e`, `git+`,
  `file:`), `ci_install_unterminated_scalar` (an unclosed quote or bracket hid install-looking text), `ci_install_unsupported` (unparsed arguments, unbalanced quotes, flow-style steps,
  markers, names over 100 or specifiers over 80 characters, logical lines over
  4096 characters), `ci_install_over_limit` (beyond 50 rows per file) and
  `ci_install_in_script` (an install inside a quoted script string, such as Python's
  `['pip', 'install', ...]` or `execSync('npm install ...')`; counted per line, packages not read).
  Values of known value-taking options (`--index-url`, `--registry`, `--target`,
  ...) are consumed and dropped, so credentials in them never reach the inventory.
- **Gaps:** indirect installs (scripts, `make`, `tox`, `nox`, `pre-commit`,
  Dockerfiles, `-r` files) are not followed; heredocs, PowerShell backtick
  continuation and flow-style YAML are not handled; an unknown value-taking
  option's value can be read as a package name if it looks like one.
- **Rescan:** inventories scanned before this extraction need a rescan to gain
  `ci-install:` rows; the schema is unchanged.

## Structural context rules (Azure Pipelines)

To avoid classifying arbitrary YAML data as pipeline includes, `workflow_refs.py`
tracks indentation, sequence-item boundaries, and parent mapping keys:

- **Supported `template:` contexts:**
  - `extends.template` (mapping property under `extends`).
  - List-item `- template:` under `stages`, `jobs`, `steps`, `variables`, or
    deployment `strategy` hooks (`runOnce`, `rolling`, `canary` -> `preDeploy`,
    `deploy`, `routeTraffic`, `postRouteTraffic`, `on` -> `success`/`failure`).
- **Quoted keys:** single- and double-quoted identifier keys (e.g. `'parameters':`,
  `"parameters":`, `"steps":`) are treated equivalently to unquoted keys.
- **Conditional wrappers:** `${{ if ... }}:`, `${{ elseif ... }}:`,
  `${{ else }}:`, and `${{ each ... }}:` are tracked as transparent structural
  wrappers. Static `template:` declarations inside them are reported if and only
  if the enclosing parent context is supported. Conditions are **not** evaluated
  and do not prove runtime execution.
- **Excluded subtrees:**
  - `parameters` object data (plain or quoted) is never classified as a template
    include, even when nested keys are named `steps`, `jobs`, `stages`, or
    `variables`, or contain `${{ if ... }}` blocks.
  - Any other non-conditional, non-identifier mapping key opening a nested block
    (e.g. `"custom object":`, `custom.dotted:`) marks its subtree as unsupported
    so nested entries cannot inherit a trusted ancestor context.
  - Block scalar bodies (`|`, `>`, `|-`, `>+`, etc.) are skipped.
  - List-style `template:` entries in excluded contexts, dynamic `${{ ... }}`
    template targets, invalid paths, and references beyond the 20-item cap are
    counted in `omitted_or_over_limit` without storing or exposing their values.

## Known gaps and unsupported syntax

This extractor is intentionally bounded and does **not** implement a full YAML
parser or Azure Pipelines evaluator:

- **Flow-style YAML** (`{...}`, `[...]`), **multi-line keys**, **anchors/aliases**
  (`&anchor`, `*alias`, `<<:`), and complex quoted keys with escape sequences are
  not expanded; unknown mapping blocks are conservatively treated as unsupported.
- **No template expansion or remote fetch:** referenced local or `@alias`
  templates are not opened, resolved, or validated.
- **No runtime or deployment semantics:** a declared `template:` or `uses:`
  reference does not establish that a pipeline ran, passed, or deployed.
- **Pagination for >20 evidence records:** when a scan root has more than 20
  evidence files, use `project_card` with `evidence_offset` / `evidence_limit`
  or filter directly with `evidence_kind: "workflow"` / `evidence_path` to
  retrieve workflow declarations beyond the first page.

## What workflow evidence does not say

`workflow_declarations.references` lists only `template:` and
`resources.repositories` declarations in supported positions. An empty list
does not mean the pipeline does not deploy, build images or validate
configuration. Cards state this explicitly, also for snapshots scanned before:
`coverage.workflow_body_semantics: lexical_references_only`,
`coverage.deploy_steps_classified: false`, and per workflow `workflow_body`
(`deploy_steps_not_classified: true`, `not_extracted`, `note`). Deploy steps
(`az containerapp`, `kubectl`, Docker build/push), IaC and collector contents,
triggers, permissions and run results are never extracted.

`workflow_body.path_mentions` (rescan to get it) is an optional, non-authoritative
list of up to 20 path-looking words of three families found anywhere in the
workflow text: `*.bicep`/`*.bicepparam`, `Dockerfile*` and collector/OpenTelemetry
YAML (`collector/...`, `otel*.yaml`). URLs, variable expansions, `..` paths and
comments are skipped, the files are never read, and a mention proves neither that
the file exists nor that anything ran. It is not IaC analysis.

When a root has workflow evidence, `coverage.not_indexed_path_patterns_suggested`
(with `capability_declarations_indexed: false`, or `true` plus a note when a
capability manifest or skill frontmatter is indexed, because declared labels and
entry-point paths do not index the files they name) lists where such
configuration usually lives (`collector/**/*.yaml`, `infra/**/*.bicep`,
`**/otel*.yaml`, ...). These are suggestions, not scan results, and nothing from
them is indexed or verified. `find_capabilities` returns the same suggestions
with an empty result, and its `unknowns` state that an empty result is a coverage
limit, not evidence that a capability or configuration does not exist.
