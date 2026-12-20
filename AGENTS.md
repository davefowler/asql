# Working on asql

Conventions for anyone (human or agent) changing this repo. `CLAUDE.md`
points here; keep this file the single source of truth.

## Commands (all through `just`)

| Command | What it does |
|---|---|
| `just install` | `uv sync --all-extras --locked` + `npm ci` + the pre-commit hook (`.githooks/`) |
| `just test [args]` | pytest, excluding `slow` and `e2e` (`just test tests/test_x.py -k name`) |
| `just slow [args]` | the tests marked `slow`: the whole step-folding matrix, of which `just test` runs one case in eight (CI's `matrix` job) |
| `just coverage [args]` | `just test` with a line-coverage report for `asql/` (what CI's `test` job runs) |
| `just e2e [args]` | Playwright tests of the playground in Chromium (`uv run --all-extras --locked playwright install chromium` once; `ASQL_E2E_CHROMIUM=/path/to/chrome` to use a browser you already have; without a browser the run fails, `ASQL_E2E_SKIP_WITHOUT_BROWSER=1` skips) |
| `just lint` | ruff check, ruff format check, mypy (strict), ESLint |
| `just fix` | ruff autofix + format |
| `just check` | `lint` then `test`: everything CI's `test` and `lint` jobs run, minus `smoke` |
| `just review [base]` | `check`, then the diff summary against `base` (default `main`) for a reviewer |
| `just skills` | regenerate the committed skill pages (`asql/skills/asql/`) from the registry |
| `just generate` | regenerate every committed file that follows the registry: the editor word lists and VS Code grammar (`just vocabulary`), `asql/ui-metadata.json` (`just ui-metadata`), the settings objects' typed attributes (`just settings-fields`), the skill pages. A test fails when one is stale and names the recipe |
| `just evals [args]` | agent evals (`evals/README.md`); `--dry-run` runs the loop without a model |
| `just smoke` | build the wheel, install it in a clean venv, compile a query as a library and with the `asql` command, check the skill is packaged |
| `just pr-review <n> [--post]` | Independent review of PR `n` by a fresh agent; writes `.tmp/review/pr-<n>-<sha>.md`, `--post` comments it on the PR |
| `just serve` | playground on :8011 and docs on :8012 with reload |
| `just docs-build` | build the docs site into `./site` with `mkdocs build --strict`: a page outside the nav, or a link to a page or heading that does not exist, fails it (what `.github/workflows/docs.yml` runs) |

CI (`.github/workflows/ci.yml`) runs `just coverage`, `just smoke`, `just lint`,
`just slow`,
`just e2e`, the execution tests against PostgreSQL 16 (`postgres` job) and a
Docker build on every PR; `.github/workflows/docs.yml` builds the docs. A PR
is mergeable when all of them are green and its independent review says
APPROVED (see "Independent review"). Dependabot opens a grouped PR a week
per ecosystem (uv, npm, GitHub Actions).

`.github/workflows/sqlglot-latest.yml` runs `just test` every Monday on the
newest sqlglot release, past the pin in `pyproject.toml` (the looser pin and
the new lock stay in the job), and opens or updates an issue titled
"sqlglot <version> breaks asql" when it fails. `tests/test_sqlglot_signatures.py`
is the first thing to read in such a failure: it names an overridden sqlglot
method whose signature changed.

`tests/execution/` runs compiled SQL on every database it can reach: DuckDB
always, PostgreSQL when `ASQL_TEST_POSTGRES_URL` points at a server
(`postgresql://postgres:postgres@localhost:5432/postgres`); each executor
instance works in a schema of its own. `tests/test_docs_execute.py` runs every
docs ` ```asql-play ` block on DuckDB against empty playground tables; an
example that names a table or column the playground schema lacks is reported
as xfail (schema drift to clean up), anything else fails.

Don't call `pytest`, `ruff` or `mypy` directly in instructions or docs; the
recipes pin the locked environment (`uv run --all-extras --locked`).

## Where things live

- The three packages below import one way, `asql/core/` ← `asql/dialect/` ←
  `asql/stdlib/`, and every other module of `asql/` is in a named layer
  around them (`LAYERS` in `tests/test_layering.py`, which fails on an import
  that points up, also one inside a function or under `TYPE_CHECKING`, and
  on modules that import each other). A new top-level module goes in a layer
  there.
- `asql/core/` is the plugin framework: `Plugin`, `Registry`, the hook records
  (`FunctionDef`, `StepDef`, `OperatorDef`, `PassDef`, `Setting`), `Context`,
  the settings objects (`CompileSettings`, `StyleConfig`) and the pass runner. It knows no ASQL syntax.
- `asql/stdlib/` is the language, registered through those hooks:
  `settings.py`, `functions.py`, `pipeline.py` (the clauses SQL has, with
  `grouping.py` and `joins.py` for the two larger ones),
  `steps.py` (sugar steps), `operators.py` (word operators) and `passes.py`
  (which AST passes run, in what order, for which targets). A new function, step, operator, pass
  or setting is a registration here, not a new parser table. A step is two
  halves (`StepDef`): `parse(parser)` returns its operands and builds no
  query, `apply(lowering, query, operands)` writes them onto the SELECT
  when the pipeline is lowered.
- A step's operands are declared once, on its registration: `shape=` for
  words and operands in a fixed order, or `parse` with a `print(operands, w)`
  (`asql/stdlib/operands.py`). Printing as ASQL and the Visual ASQL JSON,
  both ways, follow from that. `asql/stdlib/writing/` holds the `recognise`
  hooks, which find a step in a `SELECT` read from SQL. The writers
  (`asql/dialect/generator.py`, `asql/visual_dialect/generator.py`,
  `asql/json_schema.py`) walk the steps and only dispatch on the registry: a
  new step is written back by its registration, not by a branch in them.
- `asql/stdlib/rewrites/` holds the AST pass implementations, one module per
  feature (auto aliases, join inference, spine, alias reuse, fanout, ...);
  `asql/stdlib/targets/` holds the ones that exist for a single target
  dialect. `asql/stdlib/syntax.py` holds token-shaped expression syntax
  (`a ? b : c`, `7 days ago`, `when`, slices) as layers on parser methods,
  and `asql/stdlib/spellings.py` how nodes print back as ASQL.
- `asql/dialect/` is the sqlglot dialect: `tokenizer.py`, `parser.py` (the
  FROM-first pipeline skeleton and the dispatchers that consult the
  registry; it reads a pipeline, `asql/core/pipeline.py`: a source and
  steps with their operands), `lowering.py` (the pipeline made into a
  SELECT: where a stage starts, what it is called, what is known of the
  SELECT being built), `staging.py` (the rules lowering and the steps share),
  `generator.py` (SQL → ASQL), `diagnostics.py` (the codes those raise) and
  `language.py` (the language installed in it: `asql/stdlib/__init__.py`
  builds the registry and calls `asql.dialect.dialect.install`; the skeleton
  never imports `asql.stdlib`). What the skeleton needs of the language is a
  registration it looks up or a field of `Language`, not an import.
- `asql/visual_dialect/generator.py` turns the AST into the Visual ASQL JSON;
  `asql/json_schema.py` turns that JSON back into ASQL text. The pair must be
  lossless: `tests/test_visual_roundtrip.py` is the contract.
- `asql/functions.py` holds the function builders. What the user wrote is
  recorded on the node it expanded to as an `Origin`
  (`asql/core/provenance.py`) for every function call and word operator;
  `ALIAS_FUNC_META`, `SAMPLE_META` and the other keys in `asql/functions.py`
  carry feature-specific details for particular passes.
- `asql/cli.py` is the `asql` command (`compile`, `check`, `skill`,
  `init skills`); `asql/skills/` renders the skill pages an AI agent reads.
- `asql/playground/` is the FastAPI playground; its examples
  (`asql/playground/examples/asql/*.json`) double as test corpora.
- `docs/` is the mkdocs site; `docs/spec.md` is the language reference and
  `docs/architecture.md` describes the layers above.

## Agent evals

`evals/` measures how well an agent writes ASQL from the skill, the `asql`
command and the error messages alone: scenarios (`evals/scenarios/*.yml`: a
task, a reference query, a known-good ASQL solution, tags) on a seeded DuckDB
dataset, a deterministic grader (compile, run, compare rows; no model
judges), and a runner that starts a fresh agent per scenario and records the
outcome, its `asql` calls, the diagnostic codes it was shown and its answers
to three exit questions. `evals/README.md` says how to run it, read a
summary and add a scenario.

- `tests/test_evals.py` is part of `just check` and calls no model: it grades
  every scenario's solution in-process and runs a handful of scenarios through
  the runner and the logged `asql` with a fake agent. `just evals --dry-run`
  does that for all of them and is not part of `just check`; run it after
  changing the runner. A real run (`just evals`) starts `claude -p` sessions,
  costs tokens, and is never part of CI.
- Change the skill templates (`asql/skills/templates/`) or a diagnostic's
  message because a run showed the problem, and rerun the same scenarios
  after: say in the PR what the numbers were before and after.
- A new language feature gets a scenario, with `requires` patterns that say
  what using the feature looks like. A scenario's `solution` must grade as
  correct and match them, so a compiler change that breaks one fails the tests.
- Results (`evals/results/`) are git-ignored and hold paths from the machine
  that ran them; do not commit them.

## How to make a change

1. **Write the test first and watch it fail.** Parser and compiler changes get
   a case in the matching `tests/test_*.py` (a test file is named after the
   feature it tests, never after the audit, review or PR that found the bug); anything that affects
   ASQL → JSON → ASQL gets a case in `tests/test_visual_roundtrip.py`
   (it checks all three dialects). Playground examples are also corpora, so a
   new syntax usually deserves an example.
2. Compare semantics, not strings, when a test checks generated SQL that may
   differ cosmetically: parse both sides with sqlglot and compare ASTs.
3. Prefer a registration in `asql/stdlib/` over a new parser method or table,
   and declarative tables (`dict` maps, `TRANSFORMS`) over `elif` chains when
   adding a node type.
4. Never drop a clause or substitute an operator silently. If a stage cannot
   represent something, emit it verbatim (`raw` nodes in the visual JSON) or
   raise `ASQLCompilationError` with a message that says what to write instead.
5. A change in compiler output shows up in `tests/test_baseline.py`. Decide
   whether the new output or the recorded one is right; when the new one is,
   regenerate with `ASQL_UPDATE_BASELINE=1 just test tests/test_baseline.py`
   and say why in the PR.
6. `just check` before pushing; `just fix` for formatting. mypy is strict:
   type new functions fully.
7. Add a line under `## [Unreleased]` in `CHANGELOG.md` (Added / Changed / Fixed).
8. Docs: ` ```asql-play ` blocks must compile and run
   (`tests/test_docs_examples.py`, `tests/test_docs_execute.py`); use
   ` ```asql ` for snippets. In `docs/spec.md` every ` ```asql ` block is
   checked (`tests/test_spec_examples.py`): what the compiler does not do
   goes under a "Planned / not implemented" heading, marked as planned.
   `just docs-build` is strict: a page outside the nav or a broken link
   fails it. Follow `docs/style_guide.md` in examples.

## Docs for agents

What an AI agent reads about ASQL is generated from the registry, so it
cannot drift from the compiler:

- Every stdlib function, step and operator carries `doc=` (one line) and
  `example=` (one runnable query) on its registration in `asql/stdlib/`.
  `tests/test_registry_docs.py` fails on an empty one and compiles each
  example.
- `asql/skills/templates/*.j2` hold the hand-written prose of the skill; the
  names, descriptions and examples in them come from the registry, and a name
  the registry no longer has fails the render. `just skills` writes the
  result to `asql/skills/asql/` (`SKILL.md`, `functions.md`, `steps.md`,
  `patterns.md`, `diagnostics.md`); commit it. `tests/test_skills.py` fails when the
  committed pages are stale, and when the core page leaves 1-2k tokens.
- `asql skill` prints the same pages for the live registry (`--plugin` adds a
  user's own functions); `asql init skills` installs `asql/skills/stub/SKILL.md`,
  a pointer that says to run `asql skill`. Install nothing larger: an agent
  reads everything installed into a project, and copies go stale.
- The docs site fills `<!-- asql:... -->` markers at build time
  (`docs/macros.py`): `asql:skill asql` (the cheat sheet), `asql:functions`,
  `asql:steps`, `asql:operators infix|prefix`,
  `asql:diagnostics error|warning`. A marker goes on a line of its own; one
  that is misspelt fails the build.
  `scripts/mkdocs_agent_markdown.py` publishes a `.md` twin of every page and
  `llms-full.txt`; `docs/llms.txt` is hand-written and its links are tested
  (`tests/test_llms_txt.py`).

When an agent gets ASQL wrong, the skill is the place to fix: a wrong or
missing fact about one function, step or operator is its `doc=` or
`example=`; a misunderstanding of the language is the template
(`asql/skills/templates/SKILL.md.j2`). Then `just skills`. Keep the core page
short: move detail to a second page before adding to it.

## Pull requests

- Keep one concern per PR; a parser bug found while doing something else is
  its own commit with its own test.
- The description says why, what changed, how it was verified, and what is
  still unsupported or deliberately out of scope. `.github/pull_request_template.md`
  has the headings.
- The author's own pass: `just review`, then a `/code-review` pass (the
  `/review` project command runs both and fixes what it confirms).
- **Every PR gets an independent review before it merges**: see below.
- Merge with squash so `main` stays one commit per PR.

## Independent review

A PR is reviewed by an agent that did not write it and has not seen it being
written. The author's own `/review` pass does not count: the same context
that produced a mistake tends to read past it.

- `just pr-review <number> --post` starts a fresh `claude -p` process in a
  clean checkout of the PR's head, with the rubric in
  `.claude/agents/reviewer.md` and the PR description as its only context. It
  has no edit tools and is told to change nothing; it can run Python and a
  named test, so it is not a sandbox for code you do not trust. The review is posted as a comment on the PR,
  with the head commit it read, and saved under `.tmp/review/`.
- Inside a Claude Code session the same rubric is the `reviewer` agent. Spawn
  it as a new agent with only the PR number and base; never give it your
  conclusions, a list of what you changed, or what to look for.
- Findings are CRITICAL, HIGH (both block), MEDIUM (said once, never blocks) or
  dropped; the rubric defines them. Each has `file:line`, the rule broken and
  an input with its wrong output. A finding without evidence is not one.
- The author fixes every CRITICAL and HIGH, each with a test, or answers on
  the PR why it is not a defect. Cheap MEDIUMs are fixed; the rest become an
  issue or are left.
- Re-review after a blocking fix: `just pr-review <number> --post` again, on
  the new head. APPROVED is final for that head; a later commit that only
  rebases, fixes a MEDIUM or edits docs does not need another round.
- A PR merges when CI is green and its latest independent review, on the
  current head or one that differs only as above, says APPROVED.
- The rubric is code: when a review misses something a later one or a user
  finds, add the rule to `.claude/agents/reviewer.md` in its own PR.
