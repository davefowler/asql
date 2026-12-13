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

The code is in three layers, and each imports only the ones before it:

```
asql/core/      the plugin framework
   ↑
asql/dialect/   the skeleton: tokenizer, pipeline parser, staging, writers
   ↑
asql/stdlib/    the language, registered through the framework's hooks
```

`asql/dialect/` imports nothing from `asql/stdlib/`. The standard library
builds its registry and installs it in the skeleton, where
`asql/stdlib/__init__.py` ends (`asql.dialect.dialect.install`); `import asql`
imports both, so the dialect always has its language.

Every module directly under `asql/` is in a layer too, the lowest first:

| Layer | Modules |
|---|---|
| base | `expressions`, `inflection`, `date_differences`, `dialect_features` |
| framework | `core/`, `_settings_fields`, `errors`, `plugins`, `schema`, `semantic`, `column_tracking` |
| skeleton | `dialect/`, `functions` |
| language | `stdlib/` |
| visual | `json_schema`, `visual_dialect/` |
| api | `config`, `transpile`, `asql/__init__.py` |
| tools | `cli`, `editor`, `ui_schema`, `settings_fields`, `skills/`, `playground/`, `testing/` |

`tests/test_layering.py` reads every import (at the top of a module, inside
a function or under `TYPE_CHECKING`) and fails on one that points up a
layer, and on any group of modules that import each other, however far
round. What is left of either is listed in that file by name
(`KNOWN_UPWARD`, `KNOWN_CYCLES`) and is to be removed, not added to.

The settings objects (`CompileSettings`, `StyleConfig`) are part of the
framework (`asql/core/settings.py`): a mapping of name to value over a
registry's declarations. `asql/config.py` is the config file only.

**`asql/core/`** is the framework. It knows no ASQL syntax.

| Module | Holds |
|---|---|
| `hooks.py` | The records a plugin registers: `FunctionDef`, `StepDef`, `OperatorDef`, `PassDef`, `SpellingDef`, and the escape hatches `SyntaxDef` and `TableDef` |
| `settings.py` | `Setting`: a declared option and its validation; `CompileSettings` and `StyleConfig`, the settings of a group as an object |
| `plugin.py` | `Plugin` (a bundle of registrations) and `Registry` (an ordered, conflict-checked set of plugins) |
| `context.py` | `Context`: settings, schema, target and scratch state for one statement |
| `passes.py` | Ordering passes by their `after` / `before` constraints, and running them |
| `checked.py` | `Hook`: how a registration is named in an error, and the one way a hook's function is called: what it returns is checked, and an exception that is not ASQL's or sqlglot's is reported as the plugin's (`ERR-PLUGIN-HOOK-RESULT`, `ERR-PLUGIN-HOOK-RAISED`); from a hook of ASQL's own (`asql.*`) it is raised as it is, a fault in ASQL |
| `macros.py` | Template functions: `def` and `plugin.macro` |
| `provenance.py` | `Origin`: what the user wrote, recorded on the node it expanded to. `Written`, `Pipeline`, `StepOrigin`: a statement's text and its steps in order, kept beside the tree for the writers |
| `steps.py` | `Stage`: one `SELECT` as the slots its steps filled, in the order of SQL's clauses, for the writers. Records what each step filled after it runs, and finds the step that writes a slot |
| `shapes.py` | `Shape`: a step described once (`"<n:number> by <key:ordering>"`), read, printed and kept in the JSON from that |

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
| `writing/` | How each step prints as ASQL and goes into and out of the visual JSON: the `print`, `to_json`, `from_json` and `recognise` hooks its registration carries |
| `rewrites/` | The pass implementations, one module per feature |
| `targets/` | Passes that exist for one target dialect |

`asql.stdlib.REGISTRY` is the registry the `ASQL` dialect is built from. A
user's plugins extend it: `ASQL.with_plugins([...])` builds a dialect subclass
whose parser tables come from the extended registry.

What is installed is a `Language` (`asql/dialect/language.py`): the registry,
and three functions of the standard library that the skeleton's own code
calls and that are no hook of a registration (the names auto-aliasing gives
a stage's columns, for the staging rules; the same written on a tree, and a
tree with its carried orders written out, for the writers). The skeleton asks
for them through `language.installed()`.

The diagnostics the parser, the staging rules and the writers raise are
declared beside them, in `asql/dialect/diagnostics.py`; the standard library
registers them with its own (`asql/stdlib/diagnostics/skeleton.py`), so the
registry lists every code.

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
It also has `PipelineStage`, the `Stage` the writers walk: the slots in the
order a pipeline reads them where that is not SQL's (an `order by` written
before the projection).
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

**A query read as ASQL is written as it was read.** The parser folds the
steps of a pipeline into one `SELECT`, which no longer says what was
written, so it keeps that beside the tree (`asql/core/provenance.py`):

- on each statement, its text (`Written`), with the hash of the tree it was
  parsed to;
- on each pipeline, its steps in order (`Pipeline`): for each one its word,
  its text, and which clauses of which `SELECT` it filled (`StepOrigin`,
  which those clauses point back to).

The ASQL writer returns the statement's text, after the `SET` and `def`
lines it was read under. The JSON writer walks each pipeline's steps: a
step whose clauses are its alone is a transform, by its `to_json` hook; a
step that shares a clause with another (`where a` and a later `where b`
with a join between them), or has no hook, is a `raw` transform holding its
text. Where the steps cannot be laid out one after the other (a step
rebuilt the query, a set operation took a branch's `order by`), the
pipeline is the statement's text. Nothing is parsed again, and a name the
compiler made up (`__tmp1`) is never printed.

The record is used only while the tree is the one that was parsed: the hash
is compared first. A tree that was edited, a writer with a style of its own
(`ASQL(equality="double")`), and SQL that never was ASQL have no usable
record and are written from their clauses.

**Any other tree is written from its clauses.** A `SELECT` is read as a
`Stage` (`asql/core/steps.py`), and each filled slot is written by a step
registered for it, through its `print` or `to_json` hook: first the steps
whose `recognise` hook claims the node (how `explode` or `except a` is found
in SQL), then the slot's owner (`where`, `select`, ...). The hooks of ASQL's
own steps are in `asql/stdlib/writing/`. A transform is read back by the
step whose `json` type it has. Where a plugin's hook wrote a part, the text
is parsed again and compared with the tree (`asql/dialect/reads_back.py`),
and `ERR-STEP-PRINT-HOOK` is raised when it reads as another query; the
hooks of the language are held to the same by the tests instead:
`tests/test_asql_output_keeps_meaning.py` on every query the repo has,
`tests/execution/test_step_folding.py` on every pair of steps, and
`tests/test_plugin_steps_written_back.py` on steps that make each small
change there is to a SELECT.

Sugar inside an expression is parsed straight to its expansion, so the
written form is recorded on the expansion as an `Origin`
(`asql/core/provenance.py`) for these printers to spell back. A node type
that needs its own ASQL spelling gets one through the `spelling` hook.

## Tests that guard the whole path

| Test | Guards |
|---|---|
| `tests/test_visual_roundtrip.py` | ASQL → JSON → ASQL keeps a query's meaning, on three dialects |
| `tests/test_asql_output_keeps_meaning.py` | Every query of that corpus printed as ASQL, and its SQL read back as ASQL and through the JSON, compiles to the same query; what does not is listed with its reason |
| `tests/test_baseline.py` | Compiler output for the round-trip corpus against a recorded baseline. A difference is to be assessed, not assumed wrong |
| `tests/test_layering.py` | Every module is in a layer and imports nothing above it; no modules import each other |
| `tests/test_docs_examples.py`, `tests/test_docs_execute.py` | Every runnable docs example compiles and executes |
| `tests/test_schema_sync.py`, `tests/test_ui_metadata_generated.py` | The editor metadata covers what the registry registers, and the committed file is what the registry gives |
| `tests/test_settings_registry.py` | The settings objects and the config file read names, defaults and validation from the registered settings |
