# Architecture

ASQL is a [sqlglot](https://sqlglot.com) dialect plus a set of passes over
sqlglot's AST. This page describes how the pieces fit, for people changing
ASQL itself. To add to the language from outside, see
[Extending ASQL](learn-more/plugins.md).

## The path of a query

```
ASQL text
  → tokenizer            asql/dialect/tokenizer.py
  → pipeline parser      asql/dialect/parser.py       builds a sqlglot AST
  → parse-stage passes   asql/stdlib/passes.py        no target dialect yet
  → compile-stage passes asql/stdlib/passes.py        target dialect known
  → sqlglot generator                                 SQL for the target
```

`asql.transpile()` (`asql/transpile.py`) runs the whole path. The first three
stages are also what `sqlglot.parse(..., read="asql")` runs, so SQL → ASQL and
the visual editor see the parse-stage passes too.

## Core and standard library

The code is in two layers.

**`asql/core/`** is the framework. It knows no ASQL syntax.

| Module | Holds |
|---|---|
| `hooks.py` | The records a plugin registers: `FunctionDef`, `StepDef`, `OperatorDef`, `PassDef`, `SpellingDef`, and the escape hatches `SyntaxDef` and `TableDef` |
| `settings.py` | `Setting`: a declared option and its validation |
| `plugin.py` | `Plugin` (a bundle of registrations) and `Registry` (an ordered, conflict-checked set of plugins) |
| `context.py` | `Context`: settings, schema, target and scratch state for one statement |
| `passes.py` | Ordering passes by their `after` / `before` constraints, and running them |
| `macros.py` | Template functions: `def` and `plugin.macro` |
| `provenance.py` | `Origin`: what the user wrote, recorded on the node it expanded to |

**`asql/stdlib/`** is the language, registered through those hooks.

| Module | Registers |
|---|---|
| `settings.py` | Every setting, once |
| `functions.py` | The functions ASQL adds (`days_since`, `running_sum`, `bucket`, ...) |
| `pipeline.py` | The clauses SQL has, in FROM-first order (`where`, `select`, `order by`, `stash`, ...) |
| `grouping.py`, `joins.py` | The two larger clauses `pipeline.py` registers: `group by` with its aggregate block, and the joins with their symbols |
| `steps.py` | The sugar steps (`extend`, `per`, `sample`, `deduplicate`, ...) |
| `operators.py` | Word operators (`contains`, `starts with`, `day of week`) |
| `syntax.py` | Token-shaped expression syntax (`a ? b : c`, `7 days ago`, `when`, slices), as layers on parser methods |
| `spellings.py` | How node types print back as ASQL |
| `passes.py` | Which AST passes run, in which stage and order, for which targets |
| `rewrites/` | The pass implementations, one module per feature |
| `targets/` | Passes that exist for one target dialect |

`asql.stdlib.REGISTRY` is the registry the `ASQL` dialect is built from. A
user's plugins extend it: `ASQL.with_plugins([...])` builds a dialect subclass
whose parser tables come from the extended registry.

## The parser

`ASQLParser` subclasses sqlglot's parser. What it keeps for itself is the
pipeline skeleton:

- starting a query at `from`, and telling where one step ends and the next
  begins;
- staging: closing the query so far into a CTE when the next step has to read
  its output (`_apply_pipeline_transform`, `_build_pipe_cte`);
- the payload readers a step uses to take its part of the token stream
  (`parse_step_expression`, `parse_within`);
- `def` and `SET` statements;
- the dispatchers that consult the registry at each precedence level.

`asql/dialect/staging.py` holds what the parser and the steps share: the
stage markers on a query, the CTE helpers and the list and condition readers.
A stage closes over the tables it read: when a statement is parsed,
`repoint_stage_references` points a later `orders.amount` at the stage's
column `amount`, and raises when the stage does not output it.
The clauses themselves (`where`, `select`, `group by`, the joins, `stash`)
are steps in `asql/stdlib/`, like the sugar steps.

Everything looked up by name comes from the registry: functions, steps, word
operators. A step is a function of `(parser, query)`; the sugar steps live in
`asql/stdlib/steps.py` as such functions. Expression syntax shaped by tokens
(`#`, `@2024-01-15`, `a ? b : c`, `== null`, `7 days ago`, `x + 7 days`,
slices, `when`) is layered onto the parser's methods from
`asql/stdlib/syntax.py`. `_bind`, at the bottom of `parser.py`, is the one
place the registry is read into the parser.

`def` statements and `SET` statements are consumed by the parser as they are
read. Neither produces SQL. An expression- or source-shaped `def` is parsed
once and expanded on the AST at each call; a step-shaped `def` is kept as
tokens and spliced into the pipeline where it is used
(`asql/core/macros.py`). Definitions a plugin carries (`plugin.define`, a
`.asql` file) are in force at the start of every parse. A body can read
differently under different settings (`7 days ago`), so they are parsed for
the dialect instance that runs the query and again after a `SET`; a
`plugin.macro` body is parsed at each call.

## Plugins and editors

`asql/plugins.py` resolves a plugin name (a `.asql` file, `module:attribute`
or an `asql.plugins` entry point). `asql/editor.py` reads the registry into
the word lists the playground's highlighter and the docs site's load
(`asql-vocabulary.js`; the highlighters themselves list no word) and into
the VS Code extension's grammar; `just vocabulary` regenerates the
checked-in copies and a test fails when one is stale. The words no
registration names are kept once, in `asql/editor.py` (`GRAMMAR_WORDS`). `asql/ui_schema.py` builds the visual
editor's metadata the same way: `ui-metadata.json` is generated by
`just ui-metadata` from the registry (functions with their category and
arguments, steps, word operators) and `ui-overlay.json`, the hand-written
part the registry does not hold (SQL's own functions and operators, join
kinds, data types, each step's form layout). `just generate` regenerates
every committed file that follows the registry, the typed side of the
settings objects included (`asql/_settings_fields.py`, written by
`asql/settings_fields.py`). `asql/testing/plugins.py` is
`check_plugin`, the contracts below applied to a plugin's example queries.

## Passes

A pass is `fn(ast, ctx) -> ast`. The implementations are in
`asql/stdlib/rewrites/` and `asql/stdlib/targets/`;
`asql/stdlib/passes.py` is the one place that says which run and in what
order. Dependencies between passes are written as `after=` / `before=` on the
registration, so an ordering that would break one fails when the registry is
built.

## Printing ASQL back

- `asql/dialect/generator.py` prints a sqlglot AST as ASQL text
  (`sqlglot.transpile(sql, write="asql")`).
- `asql/visual_dialect/generator.py` prints it as the Visual ASQL JSON, and
  `asql/json_schema.py` turns that JSON back into ASQL text. The pair must be
  lossless; `tests/test_visual_roundtrip.py` is the contract.

Sugar is parsed straight to its expansion, so the written form is recorded on
the expansion as an `Origin` (`asql/core/provenance.py`) for these printers to
spell back. A node type that needs its own ASQL spelling gets one through the
`spelling` hook.

## Tests that guard the whole path

| Test | Guards |
|---|---|
| `tests/test_visual_roundtrip.py` | ASQL → JSON → ASQL keeps a query's meaning, on three dialects |
| `tests/test_baseline.py` | Compiler output for the round-trip corpus against a recorded baseline. A difference is to be assessed, not assumed wrong |
| `tests/test_docs_examples.py`, `tests/test_docs_execute.py` | Every runnable docs example compiles and executes |
| `tests/test_schema_sync.py`, `tests/test_ui_metadata_generated.py` | The editor metadata covers what the registry registers, and the committed file is what the registry gives |
| `tests/test_settings_registry.py` | The settings objects and the config file read names, defaults and validation from the registered settings |
