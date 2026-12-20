---
description: "How the ASQL compiler is built, for people changing it: the sqlglot dialect, the plugin registry, the AST passes and the visual editor's JSON."
---

# Architecture

ASQL is a [sqlglot](https://sqlglot.com) dialect plus a set of passes over
sqlglot's AST. This page describes how the pieces fit, for people changing
ASQL itself. To add to the language from outside, see
[Extending ASQL](learn-more/plugins.md).

## The path of a query

```
ASQL text
  → tokenizer            asql/dialect/tokenizer.py
  → pipeline parser      asql/dialect/parser.py       reads a pipeline: a source and steps
  → lowering             asql/dialect/lowering.py     makes the pipeline a sqlglot AST
  → parse-stage passes   asql/stdlib/passes.py        no target dialect yet
  → compile-stage passes asql/stdlib/passes.py        target dialect known
  → sqlglot generator                                 SQL for the target
```

`asql.transpile()` (`asql/transpile.py`) runs the whole path. The first four
stages are also what `sqlglot.parse(..., read="asql")` runs, so SQL → ASQL and
the visual editor see the parse-stage passes too.

## Parse, pipeline, lowering

What the parser makes of `from orders where amount > 10 limit 5` is not a
`SELECT`. It is a pipeline (`asql/core/pipeline.py`): the source, and the
steps in the order they were written, each with the operands it read.
SQL is what a pipeline is lowered to.

A step is declared once (`StepDef`, `plugin.step`):

- What its operands are. `shape="<n:number> by <key:ordering>"` says it for
  a step whose grammar is words and operands in a fixed order; the step is
  parsed, printed as ASQL and written into and read out of the visual JSON
  from that one line. A step with a grammar of its own gives `parse(parser)`,
  which returns its operands (a small record of sqlglot expressions:
  `Projection`, `Joined`, `Grouping`, one expression for a `where`) and builds
  no query, and `print(operands, w)`, which writes them back.
- `apply(lowering, query, operands)` writes the operands onto the `SELECT`
  being built.

The parser reads every step of a pipeline first. Then `Lowering.lower`
(`asql/dialect/lowering.py`) starts from a copy of the source and applies
the steps in order, with the whole pipeline in view. Lowering decides where
a `SELECT` ends and a stage begins: a step says which parts of a `SELECT`
it writes (`writes`), `STAGE_BEFORE` says what must not be there already,
and where it is, the query so far is closed into a CTE and the step reads
`select * from` that. Lowering names the stage (`__tmpN`), and keeps what it
knows about the `SELECT` being built in its own state (`Built`: a bare
`group by` that awaits its `select`, a `limit` that is no longer half of a
pair, a stage a `stash as` named), not in marks on the tree. Each step is
handed a copy of its operands, so the pipeline stays what was read while
the passes rewrite the tree.

`sqlglot.parse` still returns the `SELECT`: lowering runs inside the
dialect's parse, and the pipeline rides on the query it was lowered to
(`PIPELINE_META`). The statement also carries the hash of its tree as the
passes left it (`Written`); a writer uses the pipeline only while the hash
still matches, so a tree that was edited is never written from steps that
no longer describe it.

The order of the rows is decided in lowering too: the `ORDER BY` of the
`SELECT` being built is the order of the pipeline. When a stage is closed,
each key is mapped to the output column of the stage that holds it and
written on the `SELECT` that reads the stage (`staging.order_of_stage`,
`staging.read_from`). A key and a computed column are the same when they
are the same expression over the same input columns
(`staging._over_output` is the one place that decides it). A key no column
holds makes the order lost, which is refused (`ERR-ORDER-NOT-KEPT`) where
the rows are read in it: at the end of the statement, or by a `limit`, an
`offset`, a `distinct on` or a window that takes the query's order. The
fix it gives is the query edited (`asql.dialect.remedies`), offered only
when it compiles. No pass derives an order from the finished tree.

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
| base | `expressions`, `inflection`, `units`, `date_differences` |
| framework | `core/`, `_settings_fields`, `errors`, `plugins`, `schema`, `semantic`, `column_tracking`, `relations` |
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
| `pipeline.py` | `Pipeline`, `Step`: what the parser reads: a source and steps, each its registration and its operands |
| `provenance.py` | `Origin`: what the user wrote, recorded on the node it expanded to. `Written`: a statement's text and the hash of its tree |
| `steps.py` | `Stage`: one `SELECT` as the slots its clauses fill, in the order of SQL's clauses, for the writers; finds the step that writes a slot |
| `shapes.py` | `Shape`: a step's operands described once (`"<n:number> by <key:ordering>"`): its `parse` half, its printing and its JSON from that |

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
| `operands.py` | How the operands of the steps with a grammar of their own are printed (`print`) |
| `writing/` | How a step is found in a `SELECT` that was not read as ASQL: the `recognise` hooks |
| `rewrites/` | The pass implementations, one module per feature |
| `targets/` | Passes that exist for one target dialect |

`asql.stdlib.REGISTRY` is the registry the `ASQL` dialect is built from. A
user's plugins extend it: `ASQL.with_plugins([...])` builds a dialect subclass
whose parser tables come from the extended registry.

What is installed is a `Language` (`asql/dialect/language.py`): the registry,
and two functions of the standard library that the skeleton's own code
calls and that are no hook of a registration (the names auto-aliasing gives
a stage's columns, for the staging rules; the same written on a tree, for
the writers). The skeleton asks
for them through `language.installed()`.

The diagnostics the parser, the staging rules and the writers raise are
declared beside them, in `asql/dialect/diagnostics.py`; the standard library
registers them with its own (`asql/stdlib/diagnostics/skeleton.py`), so the
registry lists every code.

## The parser

`ASQLParser` subclasses sqlglot's parser. What it keeps for itself is the
pipeline skeleton:

- starting a query at `from`, telling where one step ends and the next
  begins, and reading each step into the pipeline (`_parse_steps`), which
  is then lowered;
- the payload readers a step's `parse` half uses to take its part of the
  token stream (`parse_step_expression`, `parse_within`);
- `def` and `SET` statements;
- the dispatchers that consult the registry at each precedence level.

`asql/dialect/staging.py` holds the rules lowering and the steps share:
`STAGE_BEFORE`, what the rows of a stage can be sorted by, and the list and
condition readers.
It also has `PipelineStage`, the `Stage` the writers walk: the slots in the
order a pipeline reads them where that is not SQL's (an `order by` written
before the projection).
A stage closes over the tables it read: when a statement is parsed,
`repoint_stage_references` points a later `orders.amount` at the stage's
column `amount`, and raises when the stage does not output it.
The clauses themselves (`where`, `select`, `group by`, the joins, `stash`)
are steps in `asql/stdlib/`, like the sugar steps.

Everything looked up by name comes from the registry: functions, steps, word
operators. A step is its two halves; the sugar steps live in
`asql/stdlib/steps.py` as such pairs. Expression syntax shaped by tokens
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

Both writers do one thing: walk a pipeline's steps and write each from its
operands, through its registration (`definition.lines(operands, writer)`: the
shape, or the step's `print`). The ASQL writer gives the writer that prints
an operand as ASQL text; the JSON writer gives one that records each operand
under its name, so a transform is the step's `json` type and its operands as
ASQL text (`{"type": "where", "condition": "a > 1"}`), with an object for the
forms an editor shows in parts (`{expression, name}`,
`{expression, direction, nulls}`). `asql/json_schema.py` reads a transform
back with the same declaration, the fields standing where the operands
were. Expressions are printed by the ASQL generator and by nothing else. A
`stash as` ends one pipeline of the JSON and names it.

**A query read as ASQL is written from the pipeline the parser read**, while
the tree is still the one that was parsed (the hash in `Written` is compared
first). Nothing is parsed again, nothing is echoed, and a name the compiler
made up (`__tmp1`) is never printed.

**Any other tree is first read as steps.** SQL that never was ASQL, or a tree
that was edited: each `SELECT` is read as a `Stage` (`asql/core/steps.py`),
and each filled slot becomes a step with operands: first by the steps whose
`recognise` hook claims the node (how `explode` or `except a` is found in
SQL; ASQL's own are in `asql/stdlib/writing/`), then by the slot's owner
(`where`, `select`, ...). Those steps are written by the same walk. What no
step can hold is written verbatim (a `raw` pipeline in the JSON), never
dropped.

A plugin step's `print` is checked where it is called: what it returns must
be lines of text (`ERR-STEP-PRINT-HOOK`). That written text means the query
is held by the tests: `tests/test_asql_output_keeps_meaning.py` on every
query the repo has, `tests/execution/test_step_folding.py` on every pair of
steps, and `tests/test_plugin_steps_written_back.py` on steps that make each
small change there is to a SELECT.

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
