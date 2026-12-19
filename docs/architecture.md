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
| base | `expressions`, `inflection`, `units`, `date_differences`, `dialect_features` |
| framework | `core/`, `_settings_fields`, `errors`, `plugins`, `schema`, `semantic`, `column_tracking` |
| skeleton | `dialect/`, `functions` |
| language | `stdlib/` |
| visual | `json_schema`, `visual_dialect/` |
| api | `config`, `transpile`, `asql/__init__.py` |
| tools | `cli`, `__main__`, `editor`, `ui_schema`, `settings_fields`, `skills/`, `playground/`, `testing/` |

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
| `provenance.py` | `Origin`: what the user wrote, recorded on the node it expanded to; `StepOrigin`: the step that filled a part of a `SELECT` |
| `steps.py` | `Stage`: one `SELECT` as the slots its steps filled, in the order of SQL's clauses, for the writers. Records a `StepOrigin` after each step runs, and finds the step that writes a slot |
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
`asql/stdlib/syntax.py`. `bind`, at the bottom of `parser.py`, is the one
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

None of the three knows a step. Each is a dispatcher over the registry: a
`SELECT` is read as a `Stage` (`asql/core/steps.py`), and every filled slot
of it is written by the step registered for it, through that step's `print`
or `to_json` hook; a transform is read back by the step whose `json` type it
has. The hooks of ASQL's own steps are in `asql/stdlib/writing/`, attached
where the steps are registered (`pipeline.py`, `steps.py`).

The parser merges steps into one `SELECT`, so which step wrote a slot is
recorded when the step runs: `_apply_pipeline_transform` compares the slots
before and after and leaves a `StepOrigin` on what the step filled. A writer
asks the origin's step first, then the steps whose `recognise` hook claims
the node (how `explode` is found in SQL that never was ASQL), then the slot's
owner (`where`, `select`, ...). A clause two steps wrote is neither's: the
origin says which slots held something before its step (`shared`), and the
owner writes those whole. A step with no hook is written as its recorded
text while that text is all it did, and is `ERR-STEP-NOT-WRITTEN`
otherwise; one that closed the stage before it is written where that stage
ends (`stage_continued`), the two SELECTs as one pipeline.

A step is written as itself only where its text builds the same SELECT
again: `extend` not beside an ORDER BY or LIMIT (it closes its stage),
`per ... first by` not beside a projection, `except` / `rename` / `replace`
only for a projection that is one of them. Everything else is the clause it
is.

Those checks are what a hook can see; the guarantee is that a writer reads
what it wrote (`asql/dialect/reads_back.py`):

- **What is read again.** A statement where a step is written by anything
  but the clause that owns its part of the SELECT (a sugar step, a join by
  its word or operator), or that a plugin's step ran for (the parser notes
  those on the statement), is parsed again. A statement of plain clauses is
  not.
- **What is right.** A text that reads as the tree being written: equal as
  parsed, or printing the same, or compiling to the same SQL (a `*` over a
  join counts as the `t.*, u.*` ASQL compiles it to, an unnamed column as
  the name ASQL gives it).
- **What a spelling owes otherwise.** The plain clauses of the same tree:
  the text with the spelling has to compile to the same SQL as the text with
  every step written as the clause that owns its part. A spelling never
  changes what the plain form would have meant; it does not promise the
  plain form is the query. What the plain clauses themselves get wrong
  (`= NULL`, a `??` under an operator) is the plain writer's, the same with
  and without the spelling, and neither refuses the query nor changes the
  text.
- **A spelling of the language that fails** (it compiles to something else,
  or does not parse) is written as its clauses, with no error; where those
  do not compile either they are written all the same and fail when read, as
  they would with no spellings.
- **A plugin's step that fails** (it compiles to something else) is refused:
  `ERR-STEP-NOT-WRITTEN` without a `print` hook, `ERR-STEP-PRINT-HOOK` with
  one. A step that ran and is nowhere in the text is refused whenever the
  text is not the tree. Where the step's text cannot be held to anything
  (its plain clauses do not compile, or read as another query too), the
  error is `ERR-STEP-NOT-VERIFIED`, which does not call the hook wrong.
- **Other errors.** Where a writer has no text at all for something, its
  own error leaves as it is. Only a text that does not parse or compile
  counts as a mismatch; any other exception raised while reading back is a
  defect and leaves as itself.

The module docstring has these rules as a table, and
`tests/test_reads_back_decisions.py` a test per row.
`tests/test_asql_output_keeps_meaning.py` holds every writer to the same on
every query the repo has, and `tests/test_plugin_steps_written_back.py` on
steps that make each small change there is to a SELECT. `recurse` is the one
step with no hook: it builds a recursive CTE, which is printed as the query
it is.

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
