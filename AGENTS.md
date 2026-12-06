# Working on asql

Conventions for anyone (human or agent) changing this repo. `CLAUDE.md`
points here; keep this file the single source of truth.

## Commands (all through `just`)

| Command | What it does |
|---|---|
| `just install` | `uv sync --all-extras --locked` + `npm ci` + the pre-commit hook (`.githooks/`) |
| `just test [args]` | pytest, excluding `slow` and `e2e` (`just test tests/test_x.py -k name`) |
| `just coverage [args]` | `just test` with a line-coverage report for `asql/` (what CI's `test` job runs) |
| `just e2e [args]` | Playwright tests of the playground in Chromium (`uv run --all-extras --locked playwright install chromium` once; `ASQL_E2E_CHROMIUM=/path/to/chrome` to use a browser you already have) |
| `just lint` | ruff check, ruff format check, mypy (strict), ESLint |
| `just fix` | ruff autofix + format |
| `just check` | `lint` then `test`: everything CI's `test` and `lint` jobs run, minus `smoke` |
| `just review [base]` | `check`, then the diff summary against `base` (default `main`) for a reviewer |
| `just smoke` | build the wheel, install it in a clean venv, transpile a query |
| `just serve` | playground on :8011 and docs on :8012 with reload |

CI (`.github/workflows/ci.yml`) runs `just coverage`, `just smoke`, `just lint`,
`just e2e`, the execution tests against PostgreSQL 16 (`postgres` job) and a
Docker build on every PR; `.github/workflows/docs.yml` builds the docs. A PR
is mergeable when all of them are green. Dependabot opens a grouped PR a week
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

- `asql/core/` is the plugin framework: `Plugin`, `Registry`, the hook records
  (`FunctionDef`, `StepDef`, `OperatorDef`, `PassDef`, `Setting`), `Context`
  and the pass runner. It knows no ASQL syntax.
- `asql/stdlib/` is the language, registered through those hooks:
  `settings.py`, `functions.py`, `pipeline.py` (the clauses SQL has, with
  `grouping.py` and `joins.py` for the two larger ones),
  `steps.py` (sugar steps), `operators.py` (word operators) and `passes.py`
  (which AST passes run, in what order, for which targets). A new function, step, operator, pass
  or setting is a registration here, not a new parser table.
- `asql/stdlib/rewrites/` holds the AST pass implementations, one module per
  feature (auto aliases, join inference, spine, alias reuse, fanout, ...);
  `asql/stdlib/targets/` holds the ones that exist for a single target
  dialect. `asql/stdlib/syntax.py` holds token-shaped expression syntax
  (`a ? b : c`, `7 days ago`, `when`, slices) as layers on parser methods,
  and `asql/stdlib/spellings.py` how nodes print back as ASQL.
- `asql/dialect/` is the sqlglot dialect: `tokenizer.py`, `parser.py` (the
  FROM-first pipeline skeleton and the dispatchers that consult the
  registry), `staging.py` (what the parser and the steps share),
  `generator.py` (SQL → ASQL).
- `asql/visual_dialect/generator.py` turns the AST into the Visual ASQL JSON;
  `asql/json_schema.py` turns that JSON back into ASQL text. The pair must be
  lossless: `tests/test_visual_roundtrip.py` is the contract.
- `asql/functions.py` holds the function builders. What the user wrote is
  recorded on the node it expanded to as an `Origin`
  (`asql/core/provenance.py`) for every function call and word operator;
  `ALIAS_FUNC_META`, `SAMPLE_META` and the other keys in `asql/functions.py`
  carry feature-specific details for particular passes.
- `asql/playground/` is the FastAPI playground; its examples
  (`examples/asql/*.json`) double as test corpora.
- `docs/` is the mkdocs site; `docs/spec.md` is the language reference and
  `docs/architecture.md` describes the layers above.

## How to make a change

1. **Write the test first and watch it fail.** Parser and compiler changes get
   a case in the matching `tests/test_*.py`; anything that affects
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
8. Docs: ` ```asql-play ` blocks must compile (the docs build runs them);
   use ` ```asql ` for snippets. Follow `docs/style_guide.md` in examples.

## Pull requests

- Keep one concern per PR; a parser bug found while doing something else is
  its own commit with its own test.
- The description says why, what changed, how it was verified, and what is
  still unsupported or deliberately out of scope. `.github/pull_request_template.md`
  has the headings.
- Review before merging: `just review`, then a `/code-review` pass (the
  `/review` project command runs both and fixes what it confirms).
- Merge with squash so `main` stays one commit per PR.
