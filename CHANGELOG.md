# Changelog

All notable changes to ASQL will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- `ERR-SETTING-VALUE`: a `SET` with a value the setting does not take (`SET week_start = 'tuesday'`, an `ignore_diagnostics` naming an error or an undeclared code) is a coded syntax error with a position, where it was a bare `SettingError`. The same value passed as an argument to `asql.compile` still raises `SettingError`
- `asql.core.settings.SettingError` (a `ValueError`): a setting given a value it does not take, in `SET` or as an argument. `minimum(x)` and `maximum(x)` work as calls, like `total(x)` and `average(x)` (they compiled to an unknown `MINIMUM()` / `MAXIMUM()`)
- The skill and reference pages mark an example that DuckDB, PostgreSQL, BigQuery or Snowflake refuses with the target and the error code (`asql.skills.target_notes`); every registry example runs on DuckDB against the playground tables in the tests. `reference/keywords.md` has a generated table of every step (`<!-- asql:steps -->`)
- Reference pages follow the registry: the function table of `docs/reference/functions.md` and the word-operator tables of `docs/reference/operators.md` are generated at build time from each registration's `doc` and `example` (`<!-- asql:functions -->`, `<!-- asql:operators infix -->`; `asql.skills.reference_table()`), with the hand-written sections kept around them
- Docs site for AI agents: every page is also published as Markdown beside its HTML (`syntax/pipe.md`), with the generated parts filled in and ` ```asql-play ` fences as ` ```asql `; `llms-full.txt` holds every nav page in order; `docs/llms.txt` is the hand-written index, starting with the install command and the cheat sheet. A [Cheat Sheet](docs/reference/cheatsheet.md) page shows the generated core skill. Written by an MkDocs hook (`scripts/mkdocs_agent_markdown.py`), inside the normal docs build
- Docs: "Command Line" and "AI Agents" sections in [Integrating ASQL](docs/integrating.md)
- A skill for AI agents, generated from the registry and shipped in the package: `asql skill` prints the language on one page (about 2k tokens: pipeline shape, steps, operators, the shorthand rule, `def`, the CLI, how to read a diagnostic), `asql skill functions` every function with an example, `asql skill diagnostics` every error and warning code with its fix; `--plugin NAME` adds a plugin's functions, steps, operators, definitions and codes to the pages. `asql init skills [--dir DIR]` writes one short pointer skill (`.claude/skills/asql/SKILL.md`) that tells an agent to run `asql skill` first. The standard pages are committed under `asql/skills/asql/`; `just skills` regenerates them and a test fails when they are stale
- The `asql` command (also `python -m asql`): `asql compile [FILE|-] --to DIALECT [--schema FILE] [--plugin NAME]... [--pretty] [--json]` prints the SQL, with warnings on stderr in their text form; `asql check [FILE|-] --to DIALECT [--schema FILE] [--plugin NAME]... [--json]` prints `ok` and no SQL (it has no `--pretty`). `--json` always prints one object: `ok`, `diagnostics`, `sql` (`compile` only), and `error` with `diagnostic` when the error has a code. Exit status, for every command: 0 done, 1 the query does not compile, 2 the command could not run as given (unknown command, option, dialect, plugin or page; a query, schema or plugin file that cannot be read; a schema or plugin that cannot be loaded; a path that cannot be written), 70 a fault inside ASQL (one line asking for a report; `--debug` or `ASQL_DEBUG=1` adds the traceback). No input makes the command print a traceback, and with `--json` a mistyped option is answered with the JSON object too. An empty query (no statement) does not compile
- `example=` on function, step and operator registrations (`Plugin.function`, `builder`, `function_parser`, `macro`, `step`, `operator`): one runnable ASQL query. Every function, step and operator of the standard library now has a one-line `doc` and an `example`, and a test compiles each example
- Errors and warnings as data. `asql.compile()` returns a `CompileResult`: `.sql` (what `transpile()` returns) and `.diagnostics`, the warnings reported on the way. A `Diagnostic` has a code (`ERR-...` / `WARN-...`), a message, a fix, a position and a docs link; `.render()` and `.to_dict()` give the text and JSON forms. `plugin.diagnostic(code, title=, message=, fix=, doc=)` declares one, `ctx.warn(definition, node=, **fields)` reports a warning from any hook, and `ASQLCompilationError.from_code(definition, node=, **fields)` raises a coded error (`error.code`, `error.diagnostic`). `SET ignore_diagnostics = 'WARN-A, WARN-B'` silences warnings by code; errors cannot be silenced. The reference pages `reference/errors.md` and `reference/warnings.md` are generated from the registry. First codes: `ERR-FANOUT-UNPROTECTED`, `WARN-FANOUT-COUNT-STAR`, `WARN-RELATIVE-DATE-TYPE-UNKNOWN`
- An error raised inside a pass names the pass (`error.pass_name`)
- Parse errors have codes and positions. A parser method raises one with `p.raise_coded(DEFINITION, **fields)`: an `ASQLSyntaxError` whose `Diagnostic` has the line and column of the token the parser stands on. `ASQLSyntaxError` is also a `sqlglot.errors.ParseError` (code that catches `ParseError` keeps working, and sqlglot's backtracking still sees it), with sqlglot's `errors` list and the underlined query text as `error.context`. A parse error no site gave a code (sqlglot's own grammar) leaves `asql.compile()` / `transpile()` as `ERR-SYNTAX`, with the original message (sqlglot's class and token reprs taken out), its position, and the original error as `__cause__`. A tokenizer error is coded too: an unclosed quote is `ERR-UNCLOSED-QUOTE` at the quote left open, as an `ASQLTokenError` (an `ASQLSyntaxError` that is also a sqlglot `TokenError`); any other is `ERR-SYNTAX` without a position. A token or node that spans lines is placed where it starts. New codes: `ERR-SYNTAX`, `ERR-MISSING-EXPRESSION`, `ERR-MISSING-NAME`, `ERR-MISSING-KEYWORD`, `ERR-MISSING-NUMBER`, `ERR-MISSING-OPEN-PAREN`, `ERR-UNCLOSED`, `ERR-UNCLOSED-QUOTE`, `ERR-UNEXPECTED-TOKEN`, `ERR-TRAILING-COMMA`, `ERR-EMPTY-AGGREGATE-BLOCK`, `ERR-STEP-AFTER-LIMIT`, `ERR-HIVE-ORDERING`, `ERR-AGGREGATE-IN-GROUP-BY`, `ERR-PER-OPERATION`, `ERR-ORDERED-PICK-KEYS`, `ERR-INVALID-DATE-LITERAL`, `ERR-UNKNOWN-SETTING`, `ERR-SCHEMA-SET-INLINE`, `ERR-DEF-KEYWORD-PARAMETER`, `ERR-DEF-RESERVED-NAME`, `ERR-DEF-NAME-TAKEN`, `ERR-DEF-PARAMETERS`, `ERR-DEF-RECURSION`, `ERR-DEF-STEP-CYCLE`, `ERR-STEP-AFTER-BARE-GROUP`, `ERR-CLOSED-STAGE-REFERENCE`, `ERR-ARGUMENT-COUNT`, `ERR-ARGUMENT-EMPTY`, `ERR-ARGUMENTS-REFUSED`
- Playground `/api/compile` returns `diagnostics` with the SQL when there are warnings, and `diagnostic` beside `error` when the error has a code; the page shows warnings in a banner
- Playground: every endpoint that answers a query (`/api/reverse-compile`, `/api/normalize`, `/api/visual/parse`, `/api/visual/parse-sql`, `/api/visual/compile`, `/api/visual/transpile`) sends `diagnostic` beside `error`, a parse error without a code included (as `ERR-SYNTAX`); `/api/visual/transpile` returns the warnings as `diagnostics`; the error banner leads with the code, the line and column, and the fix
- `doc=` on function, step and operator registrations (default: the first line of the docstring). `asql.ui_schema.get_schema(registry)` lays the registry over `ui-metadata.json`, so a plugin's functions, steps and operators appear in the visual editor's metadata, and aliases and paren-free forms are no longer written in that file
- `asql.editor.vscode_grammar()`; `just vocabulary` regenerates the VS Code grammar along with the playground's word lists
- `def name(params) = expression` defines a function in the query file: `def safe_divide(a, b) = a / nullif(b, 0)`. A call expands at compile time on every target dialect, with arguments substituted on the AST (so `safe_divide(x + 1, y)` keeps `x + 1` as one operand). The body is ASQL and may use earlier definitions; a parenthesized pipeline as the body gives a parameterized source (`from big_orders(100)`). A body of pipeline steps defines a step, used as `name(args)` in a pipeline (`def latest_per(keys, k) = per keys first by k`). Visual ASQL JSON carries the definitions (`"definitions"`) and spells the calls
- `asql.testing.check_plugin(plugin, examples)` checks a plugin's example queries: they compile for every target, to SQL that target parses, deterministically, and keep their meaning through the visual JSON round trip
- Plugins by name: a `.asql` file of `def` statements, `module:attribute`, or an installed package's `asql.plugins` entry point, in `asql.transpile(plugins=[...])` and under `plugins:` in `asql.config.yaml` (`ASQLConfig.load_plugins()`); `plugin.define(...)` and `Plugin.from_file(...)` carry `def` statements in a plugin
- Docs: [Definitions (`def`)](docs/syntax/definitions.md) and [Extending ASQL](docs/learn-more/plugins.md); a `Definitions` playground example
- Plugins: `asql.Plugin` bundles functions (`@plugin.function`, `plugin.macro`), pipeline steps (`@plugin.step`), word operators (`@plugin.operator`), per-node ASQL spellings (`@plugin.spelling`), parser escape hatches (`@plugin.syntax`, `plugin.table`), AST passes (`@plugin.rewrite`, `@plugin.check`, ordered with `after=` / `before=`) and settings (`plugin.setting`); `asql.transpile(query, plugins=[...])`, `ASQL.with_plugins([...])` or `VisualASQL.with_plugins([...])` applies them. What a plugin's functions and operators expand to remembers how it was written, so the visual JSON spells it back. The language's own settings, functions, pipeline steps, operators, token-shaped syntax, spellings and passes are registered the same way (`asql/stdlib/`)

- SQL → ASQL errors have codes: `ERR-NO-ASQL-SPELLING` for a clause ASQL cannot write, with the clause and the advice as fields, and `ERR-SQL-JOIN-USING`, `ERR-SQL-JOIN-KIND`, `ERR-SQL-GROUPING-SETS`, `ERR-SQL-SAFE-FUNCTION`, `ERR-SQL-DISTINCT-ON`, `ERR-SQL-LIMIT-VARIANT`, `ERR-SQL-ALL-SHORTHAND` where the way out is particular to the clause; most carry the position of the clause in the SQL
- Visual ASQL JSON errors have codes: `ERR-JSON-NO-PIPELINE`, `ERR-JSON-NO-SOURCE`, `ERR-JSON-UNKNOWN-TYPE` reading the JSON, `ERR-STAR-MODIFIER` writing it from SQL

### Changed
- The text of a parse error (`str(error)`) is the rendered diagnostic, `error[ERR-...]: message` with `Fix:`, `At: line L, column C` and `Docs:` lines, in place of sqlglot's `message. Line L, Col: C.` and underlined query; `error.message` is the message alone. Some messages are reworded to one pattern (`Expected `=` after the parameter list of def f`, `Expected `(` after `paid``)
- `Registry.describe()` returns steps as `{"keyword", "doc", "example"}` and operators as `{"spelling", "doc", "example"}` (they were bare names), and each function carries its `example`
- BigQuery: `col >= 7 days ago` with a column of unknown type still compiles to a TIMESTAMP comparison, and now reports `WARN-RELATIVE-DATE-TYPE-UNKNOWN`, whose fix names the three ways to give the type
- The text of the unprotected fan-out error is now `error[ERR-FANOUT-UNPROTECTED]: ...` with `Fix:`, `At:` and `Docs:` lines; `error.message` is the message alone
- `order by <n>` where `n` is at or after `*` in the select list, in a query whose running/rolling window or `prior()`/`next()` takes its ordering from the query, raises `ERR-ORDER-POSITION-AFTER-STAR` instead of compiling to `OVER (ORDER BY *)` or reporting the wrong column; a metric over a join with `fanout_protection` off raises `ERR-METRIC-JOIN-NEEDS-FANOUT-PROTECTION`, whose fix names the setting; `bucket(x, start=..., end=..., width=...)` with a non-numeric value, or with `end` before `start`, raises `ERR-BUCKET-USAGE` instead of a Python `ValueError` / `IndexError`
- The compiler's errors have codes (47 more): joins (`ERR-JOIN-KEY-NOT-FOUND`, `ERR-JOIN-NO-RELATIONSHIP`, `ERR-JOIN-AMBIGUOUS-LEFT`, `ERR-JOIN-AMBIGUOUS-RELATIONSHIP`, `ERR-JOIN-SUBQUERY-NEEDS-ON`, `ERR-JOIN-SOURCE-NEEDS-ALIAS`, `ERR-JOIN-OUTER-AFTER-WHERE`, `ERR-STAR-COLUMN-NEEDS-TABLE`), queries over a semantic graph (`ERR-METRIC-*`, `ERR-RELATIONSHIP-*`, `ERR-ATTRIBUTE-*`), windows (`ERR-WINDOW-NEEDS-ORDER`, `ERR-WINDOW-ORDERED-BY-ITSELF`, `ERR-WINDOW-SPEC-CLASH`, `ERR-ORDER-POSITION-OUT-OF-RANGE`, `ERR-ROLLING-WINDOW-SIZE`), functions (`ERR-BUCKET-USAGE`, `ERR-BUCKET-LABEL-COUNT`, `ERR-NOW-ARGUMENTS`, `ERR-DATE-UNIT-COMPARED-WITH-NUMBER`, `ERR-ALIAS-NOT-REUSABLE`), grouping (`ERR-SPINE-*`, `ERR-PIVOT-GROUP-*`), steps (`ERR-RECURSE-*`, `ERR-COUNT-ENTITY-*`), target dialects (`ERR-TARGET-UNSUPPORTED` for what sqlglot's generator refuses, `ERR-TARGET-NO-DATE-SPINE`, `ERR-TARGET-NO-COMPREHENSION`, `ERR-TARGET-NO-ARG-MAX`, `ERR-TARGET-STAR-NEEDS-SCHEMA`, `ERR-TARGET-CALENDAR-INTERVAL-TYPE-UNKNOWN`) and `ERR-FANOUT-COLUMN-UNDECIDED`. The exception classes are unchanged; `str(error)` is now the rendered form, with what to write on the `Fix:` line instead of at the end of the message. A `bucket` usage error says which argument is wrong; the unknown-attribute error lists the available attributes in its fix
- A bare `COUNT(*)` beside a rewritten fan-out join is reported as `WARN-FANOUT-COUNT-STAR` as well as in the SQL comment
- Docs home page and README present `def` and plugins as a key feature ("Extend the Language")
- A fan-out the schema proves, that cannot be rewritten and would inflate an aggregate, is an `ASQLCompilationError` instead of an `ASQL fanout warning` comment; so is an unqualified column whose table cannot be decided there. `SET fanout_protection = false` restores the joined-row result
- SQL → ASQL raises `ASQLCompilationError` naming the clause for SQL that ASQL cannot express (NATURAL/SEMI/ANTI/ASOF joins, ROLLUP/CUBE/GROUPING SETS, WITH TIES, TRY_ functions other than TRY_CAST, FOR UPDATE) instead of printing the query without it; it prints `nulls first` / `nulls last` where the source dialect's NULL ordering differs from ASQL's, and a comma join as `cross join`
- When two auto-aliased columns of one select would get the same name, the argument's table joins it (`# users, # orders` gives `num_users_id`, `num_orders_id`)
- An unbounded date spine over a join spans the joined rows, not the first table's
- List comprehensions raise `ASQLDialectError` on targets with no equivalent (MySQL, SQLite, Redshift, T-SQL)
- `explode tags as tag` compiles to `UNNEST(tags) AS tag(tag)`; SQLite, which has no UNNEST, raises
- The visual generator raises on `* REPLACE (...)` / `* RENAME (...)` instead of emitting text ASQL cannot read
- Removed the playground's `/api/debug/examples-path` and `/api/detect-dialect` endpoints
- Removed code nothing reached: unused `Feature` members and `Context.supports`, the no-op half of `auto_qualify`, fallbacks for argument names sqlglot no longer uses, tokenizer entries that mapped words to the default token. Passes registered for one target no longer re-check the target inside
- With a schema, a query that has no `* except/rename/replace` is no longer rewritten on targets that cannot exclude columns (PostgreSQL, MySQL, ...): it used to come back with every column qualified and every `*` expanded, while DuckDB and BigQuery left it as written
- The pipeline clauses (`where`, `select`, `order by`, `distinct`, `stash`, `group by`, the joins) are implemented in `asql/stdlib/pipeline.py`, `grouping.py` and `joins.py` as step functions, like the sugar steps and a plugin's; `asql/dialect/parser.py` keeps the statement and pipeline skeleton, the payload readers and the dispatchers
- The playground highlighter's step, operator and function words are generated from the registry (`asql/playground/static/asql-vocabulary.js`, `just vocabulary`); `asql-mode.js` lists only grammar words and SQL built-ins. `asql.editor.vocabulary(registry)` gives the same lists for any plugin set, and `Registry.describe()` the full inventory
- `ui-metadata.json` marks the date-difference functions (`days_since`, ...) as having a paren-free form, which they always had; a test now holds its aliases and `natural_syntax` flags to the registry
- The AST pass modules moved: `asql.dialect.transforms.*` and most of `asql.compiler.*` are now `asql.stdlib.rewrites.*`; the target-specific ones (`date_parts`, `arg_max`, `sqlglot_schema_adapter`) are `asql.stdlib.targets.*`. The `asql.compiler` and `asql.dialect.transforms` packages, and the names `asql.compiler` re-exported, are gone
- Compiled SQL is deterministic: alias-reuse CTE names (`_alias0_0`, ...) are numbered per statement, where a process-wide counter used to give the same query a different name on each call
- `docs/architecture.md` is rewritten to describe the code as it is (core, standard library, pipeline parser, passes)

### Fixed
- `uniq(id, name)` compiled to `COUNT(DISTINCT id)`, dropping `name` without a word; `uniq` takes one column and anything else is `ERR-ARGUMENT-COUNT`
- `recurse(manager_id, 2.5)` raised a bare `ValueError`; a depth that is not a whole number is `ERR-MISSING-NUMBER`
- Docs build: `<!-- asql:steps extra -->` and `<!-- asql:functions infix -->` (a word after a marker that takes none) and `asql-play` fences written with `~~~` or four backticks fail the build, where they were accepted or skipped
- Docs build: a misspelt `<!-- asql:... -->` marker, or an ` ```asql-play ` fence with attributes (which was never compiled), fails the build with a message instead of being left out; `{% raw %}` no longer shows on the Integrating page
- Docs: `reference/operators.md` said `matches` takes a LIKE pattern; it takes a regular expression (the generated table now says what the compiler does)
- Fanout protection: unqualified columns are placed through the schema's column lists; aggregates inside expressions (`sum(a.x) / count(b.y)`), in HAVING and ORDER BY, selects with aggregates and no `group by`, `?&` / `?&?` joins and reverse-direction queries with HAVING / ORDER BY / LIMIT are protected; `SUM(DISTINCT ...)` and `FILTER` aggregates are no longer pre-aggregated per key
- Alias reuse on targets without lateral aliases: grouped selects (`sum(amount) as total, total / count(*) as avg`), union branches and subqueries, table-qualified columns, aliases named like a source column, and output aliases in HAVING and ORDER BY expressions (PostgreSQL rejects them)
- A later stage's reference to an auto-named column (`group by region (sum(amount)) select sum_amount`) is no longer expanded into a second call
- A join in a chain attaches to the table the schema says has the key, not always the previous join; join inference and `on <column>` work with aliased tables (`from orders as o & users as u`)
- `spine by` with a key or filter on a joined table produced SQL naming a table missing from the spine CTE
- With a schema, underscore shorthands (`sum_amount`) expand in queries with joins, CTEs and several stages
- List comprehensions compile to valid SQL on BigQuery, Snowflake, Spark, Databricks, Trino, Presto, Athena and ClickHouse
- BigQuery date typing follows schema types through `SELECT *` stages and CTEs
- A table-qualified column written after a stage (`... group by t.a (...) where t.a > 1`) reads the stage's column; it is an error when the stage does not output it or outputs it ambiguously
- `select ... limit 2 where ...`: a clause after the LIMIT or OFFSET of a SELECT-first query reads the limited rows instead of being moved ahead of the limit
- `recurse` keeps the table's schema and alias, earlier stages and stashed CTEs; a join, select, order by, distinct or dedupe before it is an error instead of being dropped. `WITH RECURSIVE` is kept through later stages, `stash` and set operations
- A step `def` can start with `rename`, `replace`, `number` or another step def; step defs that call each other in a circle raise instead of hanging. A source `def` joined without an alias is named after the definition (was `"".*`)
- `plugin.macro` / `plugin.define` bodies follow the settings of the query that uses them, not those of the first query; `plugin.table` entries survive chained `with_plugins`
- `select a, left(name, 2)` parses (a step word followed by `(` after a comma is a function call); a step after a CTE whose body is a SELECT no longer fails to parse; an `explode` step after `cross join unnest(...)` is no longer dropped
- SQL → ASQL no longer drops clauses: QUALIFY, DISTINCT ON, named WINDOWs, `* REPLACE`, null ordering, USING, WITH RECURSIVE, CTE column lists, MATERIALIZED, TRY_CAST, FETCH FIRST, GROUP BY ALL and ORDER BY ALL are printed as equivalent ASQL
- `day of week` compiles to `EXTRACT(DOW ...)` on PostgreSQL/Redshift and `EXTRACT(DAYOFWEEK ...)` on BigQuery instead of a nonexistent `DAY_OF_WEEK()`; `explode ... as name` keeps the name on BigQuery and names the element, not the row, on DuckDB and Snowflake
- Visual round trip keeps `# users`, `SET` statements (`settings` in the JSON), comments, `LIMIT n PERCENT`, `TRY_CAST`, `string_agg(x, sep order by k)`, two `explode` steps, identifier quoting (`$1`, unquoted keywords, quoted names), `WITH RECURSIVE` and a method-less `TABLESAMPLE`; `FETCH FIRST ... WITH TIES` no longer crashes it; a negated negative no longer prints `--`
- Playground: every statement of a multi-statement input is compiled, reverse-compiled and normalized; the settings form is generated from the settings registry (`ignore_aliases` default corrected); the visual endpoints use the schema and the page's settings; error text has no ANSI codes and internal errors return HTTP 500; three stored visual examples that read tables out of scope are regenerated
- `def`: a name SQL parses with its own grammar (`trim`, `cast`) and a keyword as a parameter name (`limit`, `left`) are refused when defined (the first was accepted and never used; the second was not substituted). A `plugin.macro` that calls itself raises instead of exhausting the stack
- The visual editor's JSON no longer rewrites the query when it is given a schema: `from users` used to come back as an explicit select of every column, with every reference qualified
- `select * except table.column` inside a CTE, a subquery or a union branch gets the same star expansion as at the top of a query
- `json_to_asql` raises on a transform or expression type it does not know, and on a pipeline with no source (it used to skip the first two and emit `from # Enter table name`, which is not ASQL). Branches for transform types no writer produces (`per`, `rank`, `cohort`, ...), which emitted text the parser rejects, are removed: such steps travel as `raw`
- Visual round trip: a chain of three or more set operations came back as separate statements, and `order by` / `limit` / `by name` on a set operation or a `stash` inside a branch were lost; a shape the JSON cannot model is carried as text
- The right side of a set operation is a full pipeline: `from t union all from u group by a (...)`, or with `extend`, `per`, a join, or a `where` after its `select`, used to fail or filter the wrong column. CTEs it stages join the `WITH` at the head of the query
- A SELECT-first query continued with `|` (`select a, b from t | extend ... | where ...`) is an ASQL pipeline. It used to go through sqlglot's BigQuery pipe reader, which lost the projection or failed on ASQL steps
- A construct the target cannot express raises `ASQLDialectError` instead of being dropped with a logged warning: `pivot` / `unpivot` on PostgreSQL, MySQL, SQLite and Trino and `sample N%` on MySQL, Redshift and SQLite used to compile to the query without them
- `asql.transpile(write=...)` gives the passes the dialect's name however the target is written: a settings string (`"bigquery, normalization_strategy=..."`), an instance, or a subclass used to skip or misroute the target-specific passes. `write="postgresql"` is PostgreSQL
- `asql.transpile(json, read="visual_asql")` reads Visual ASQL JSON (it was parsed as ASQL text); settings passed with a dialect instance as `read` apply; `plugins` or `schema` with a non-ASQL `read` raise instead of being ignored
- Plugins: a plugin named like a standard one could silently replace its functions; a plugin listed twice ran its passes twice; a registration made after the plugin's first use was ignored; a `TypeError` inside a plugin function was reported as "unexpected keyword argument 'dialect'"; keyword-only parameters counted as arguments
- Registrations that could never take effect raise when made: a multi-word step keyword, an unknown stage or position, `targets` on a parse-stage pass. `after="name"` means that one pass
- An inline `SET` of an unknown setting is an error (a typo used to be stored and ignored), a number set inline arrives as a number, and a setting choice containing an uppercase letter can be selected
- `group by` and `spine by` keys are read by the ordinary expression parser: `group by left(name, 2)`, `created_at::date`, `a + 1`, `bucket(total, [0, 50, 100]) as tier` are keys (a hand-written key parser used to reject or mangle them)
- A bare `group by a, b` with nothing after it selects the keys instead of emitting `SELECT * ... GROUP BY a, b`
- A date literal with a partial time (`@2024-01-15T10:30`) is that timestamp, not the date alone; an impossible date (`@2024-13-45`) is an error
- `` #`quoted name` `` and `#table.column` count that column (the first counted rows and took the name as an alias; the second failed); a bare `##` is an error
- An empty or partial payload is an error instead of a query without it: `having`, `qualify`, `extend`, `dense rank`, `per a first by`, `otherwise` or `:` with nothing after, `group by a ()`, a trailing comma in `extend` or an aggregate block, `offset` / `limit` / `order by` alone
- Builders raise instead of substituting: `rolling_sum(x)` without a whole-number window size was a running total; `bucket` with the wrong number of labels discarded them; `bucket(a)` reached the database as a `BUCKET` call; `first(x order by a, b)` in an aggregate block became a window function
- A step after `per ... first by` / `deduplicate` / `qualify` reads the rows the dedupe kept. `from t per a first by b where c = 1` used to filter first and dedupe second, because both landed on one SELECT; the deduped rows are now their own stage
- `sample` reads the rows of the query so far: `order by a sample 2` was the two smallest `a`, and `group by ... sample 10%` or a join followed by `sample 10%` sampled the base table
- `d - 7 days ago` compiles to `d - (now - 7 days)`, not `d - now - 7 days`
- `order by -a nulls first` keeps the explicit null ordering
- A grouped stage followed by another stage judged its `group by x as name` keys against the outer query, so `group by coalesce(status, 'x') as status (...) where ...` grouped by the input column and returned wrong counts
- Alias reuse on a target without lateral aliases applied `offset` before the `order by` and `distinct` before the computed columns
- Spine: a filter on another table's column of the same name no longer sets the spine's date range; `order by`, `having` and `qualify` that name a spined key read the spine; a date spine on MySQL, SQLite or SQL Server raises instead of emitting PostgreSQL's `generate_series`
- `week_created_at` and the other week shorthands follow `week_start`
- A symbolic join to a subquery with no `on` raises instead of compiling to a cartesian product
- `running_sum(x) ... order by 1` orders the window by the column the ordinal names, not by the constant 1
- `rename` and `replace` on a target that cannot exclude columns raise without a schema, as `except` did; they used to reach the database as written
- An `on` condition followed by another symbolic join is a full expression. It used to be read by a small parser of its own that knew only `=`, `and` and `or`, so `& b on a.id = b.id and b.amount > 5 & c on ...` (or `in (...)`, a function call, `not`) failed to parse. `a.flags & 1` in a condition is a bitwise AND, and a `*` on the same line multiplies, as in `where`
- A join after `where` accepts a backticked table name (`where ... & `my table` on ...`)
- The VS Code extension treated `#` as a comment (it is the count shorthand) and highlighted a short, outdated list of words; its grammar is now generated from the registry, and comments are `--` and `/* */`
- Spine CTEs are built as syntax trees instead of SQL text that was formatted and read back. That fixes: a schema-qualified source (`from analytics.orders spine by ...`) lost its schema inside the spine; a filter containing a quote dropped the spine on BigQuery; a subquery source dropped the spine on every dialect
- A spine that cannot be built is an error instead of a query without it: `spine` combined with `ROLLUP`/`CUBE`, and `spine(...)` anywhere but a `group by` key (it used to reach the database as a `SPINE()` call)
- A SELECT-first query followed by a step (`select ... stash as x`) is parsed in place instead of from a re-read slice of the text, so a `def`, an inline `SET` and plugins apply to it, and a fresh `from` may follow the `stash as`.
- An inline `SET` now governs how the statements after it are parsed, not only the passes run on them: `SET relative_date_type = 'date'; from t where d > 7 days ago` used to compile to `CURRENT_TIMESTAMP`
- `asql.transpile()` recognizes any `ASQL` subclass (instance or class) as ASQL; it used to compare the class name to `"asql"`, so a subclass was parsed as ASQL but skipped every compile-stage pass (alias reuse, spine, fanout, ...)

## [0.2.0] - 2026-11-04

### Added
- CI runs the Playwright playground tests (`just e2e`) and reports line coverage (`just coverage`); Dependabot keeps `uv.lock`, `package-lock.json` and the pinned Actions current; CONTRIBUTING lists the branch-protection checks and how a release is tagged
- Playground tables `employees`, `departments`, `issue_custom_fields`, `user_settings` and `monthly_metrics`, used by the docs' recursion, FK-shorthand, pivot and unpivot examples
- `just test <path>` runs only that path (the recipe used to run the whole suite as well); CI runs the execution tests against PostgreSQL 16 (`PostgresExecutor`, enabled by `ASQL_TEST_POSTGRES_URL`), executes every docs ` ```asql-play ` block on DuckDB (`tests/test_docs_execute.py`), and checks a corpus of malformed queries all raise (`tests/test_parse_strictness.py`)
- `tests/test_visual_roundtrip.py` also runs every ` ```asql-play ` block in the docs (217 queries) through the round trip, with the docs build's schema and settings
- Contributor setup: `AGENTS.md` (conventions, pointed to by `CLAUDE.md`), `just check` and `just review` recipes, a `/review` project command and a pull request template
- Visual ASQL round trips are lossless: `tests/test_visual_roundtrip.py` checks `asql.transpile(q)` against `asql.transpile(json_to_asql(visual(q)))` for DuckDB, PostgreSQL and Snowflake over the playground examples and the operator corpus
- Visual ASQL JSON keeps schema-qualified tables and table aliases, `distinct`, `extend`, `except`/`rename`/`replace`, `qualify`, `explode`, `sample` (`size`, `per`), `pivot`/`unpivot`, `like`/`ilike` (with `negate`), `matches`, `contains`/`starts with`/`ends with` as their own node types, `not_in`, `is not null`, `paren`, arithmetic and `||` binaries, `count(distinct x)`, computed dimensions and aggregates as `{"expression", "alias"}`, order-by expressions and `nulls`; anything else is an explicit `raw` node (expression, FROM source or whole pipeline) holding ASQL text that `json_to_asql` reproduces verbatim
- `json_to_asql` backtick-quotes identifiers that are not plain (`` `Last Name` ``, `` `my schema`.`my table` ``) in every name slot, parenthesizes binary children by precedence, and emits `like` as LIKE instead of a regex `matches`
- `stash as x` followed by a fresh `from` (the form documented in the spec) now parses: the new pipeline reads the stashed CTEs (`from a where x stash as a1` / `from b & a1 on ...`)
- Count inference: `# <table>` counts distinct entities (`from orders ( # users )` → `COUNT(DISTINCT user_id)`), with a schema, resolved from relationships or the `<singular>_id` convention (no inference without a schema)
- Versioning infrastructure with single source of truth in `pyproject.toml`
- CHANGELOG.md for tracking changes
- `fill_forward()` and `fill_backward()` window functions for NULL propagation in time series data
- Semantic graph support: `asql.semantic.load_graph()` reads a dbt-metrics `graph.yaml`; `Schema.from_graph()` feeds its grains and relationships into join inference and fanout protection, and queries can use bare metric names and `relationship.attribute` references

### Changed
- Requires sqlglot 30.24.0 or newer (was 30.0.0), the version CI tests against
- A join with no `on` now raises `ASQLResolutionError` when the schema declares several distinct explicit relationships between the two tables (for example buyer and seller both pointing at users), instead of silently using the first one

### Fixed
- The e2e harness starts the playground from the test interpreter (`asql.playground.app:app`) instead of a `venv/` that `just install` never creates, and its assertions match the current UI
- `prior()` / `next()` compile to `LAG` / `LEAD` with an `OVER` clause that takes the query's `order by` (they emitted a bare `LAG(x, 1)`, invalid everywhere); without an ordering they raise
- A non-aggregate pivot (`pivot value by setting_name …`) uses `MAX` as the spec says, so string values work (it used `SUM`)
- `spine by quarter(d) as quarter` keeps its alias outside the spine marker, so the aggregate block's projection is `quarter(d) AS quarter` and the Visual ASQL round trip holds
- Every docs ` ```asql-play ` example now runs against the playground schema: 42 examples named tables or columns it lacked (`date`, `month`, `product`, `monthly_data`, …) and are rewritten on existing columns, with explicit aliases where they sorted by a date part
- Fanout protection: a many-side join it skipped still gets the inflation warning (it was silenced along with the rewritten ones); a collapsed join no longer warns that it multiplies rows; stage-2 protection applies when a group key carries an alias (`group by orders.customer_id as cust`)
- `except email` followed by `select *, …` keeps the exclusion (the select replaced the projection and the `except` was silently dropped); like `rename`, it now closes the stage
- The alias-reuse CTE chain for non-DuckDB dialects no longer projects `SELECT *, *` nor re-selects every computed alias after `*` (duplicate output columns on PostgreSQL), and carries the star override (`select *, upper(name) as name`) on its base
- A strict `>` bound on a DATE-typed column starts the spine the next day; spine bounds read only the query's own `where`, never a subquery's
- `spine by year(d), month(d)` builds one spine at the finer grain and reads the year off it instead of cross-joining two spines (2 years × 5 months → 5 rows); units that do not nest (`week` with `month`) raise
- `spine by hour(ts)` is a timestamp series (it fell back to the distinct values, filling no gaps); a timestamp `<` bound ends the spine in the period before it
- A categorical spine counts the NULL group: `count(*)` counts a never-null row marker instead of the key column
- `@2024-01-03T06:00:00` is `CAST(… AS TIMESTAMP)` on PostgreSQL, which has no `TIMESTAMP()` function
- A `where` written before the first join qualifies its bare columns with the FROM table, so `from orders where status = "paid" & customers …` no longer fails as ambiguous when the joined table has the column too
- `select`, `group by` and `except` with nothing after them, `a ??` with no right side, `when … then` with no result and `… as` with no name raise instead of silently compiling to something else
- Docs examples that named columns the playground schema lacks (`ssn`, `salary`, `password`, `orders.date`, `orders.name`) and the cohort examples' ambiguous `count(distinct user_id)` after a join
- DuckDB list comprehensions are restored from the AST instead of a regex over the generated SQL, which corrupted `[x * 2 for x in numbers if abs(x) > 1]` (`IF ABS(x] > 1)`) and missed `[x for x in data.numbers]`
- A date spine without explicit WHERE bounds no longer degrades to the dates that already exist on BigQuery, Snowflake, MySQL, Spark, Trino and SQLite; the MIN/MAX bounds are scalar subqueries over the data and the series is built the same way as with explicit bounds
- Fanout protection no longer pre-aggregates a many-side table whose column a later join's ON clause needs (`orders → order_items → products` grouped by product failed with a binder error)
- Auto-aliasing no longer injects `AS` inside function arguments, IN lists or UNNEST (`concat(upper(first), " ", last)` compiled to `UPPER(first) AS upper_first || …`); only projections and pivot aggregates are named
- `first(x order by k)`, `last(...)` and `arg_max`/`arg_min` inside an aggregate block are aggregates (`ARG_MAX`/`ARG_MIN`, `MAX_BY` on Snowflake/BigQuery, an ordered `ARRAY_AGG` on Postgres/Redshift) instead of window functions in a GROUP BY query; dialects with none of these raise `ASQLDialectError`, which the docs render as a per-dialect note
- `except users.password_hash` / `rename users.id as user_id` after a join keep their qualifier on the matching `users.*` (the exclusions were silently dropped); an unqualified column with a join is an error naming the tables
- `when status is null then …` compiles to `IS NULL` (it was `= NULL`, always false), and the `when` base can be any expression (`when upper(status) is "A"`, `when a.b is "x"`)
- `spine by status (count(*))` compiled to an invalid alias-reuse chain on every dialect but DuckDB; the count now reads the source-qualified key
- `spine by month(x) as m` and `group by spine(month(x)) as m` lost the spine (the key alias was stripped before the spine transform ran); GROUP BY aliases are now stripped after it
- `running_sum(x) as rs … order by dbl` where `dbl` is a projection alias copied the alias into the window's ORDER BY (invalid); aliases are resolved to their expressions, and ordering by the running window itself is an error
- Inline `SET` statements (`SET include_transpilation_comments = false;`) were ignored by the compile stage when `transpile()` was called without keyword settings; `transpile()` now always runs with a dialect instance, and never mutates one a caller passes in (schema and `SET` no longer leak between calls)
- Underscore shorthand no longer re-aggregates a column an earlier stage produced (`group by country ( # as total_users ) select country, total_users` used to become `SUM(users)`); the spec's `stash as` example now compiles as written
- `select *, 1 as flag` over a table with unknown columns no longer emits `EXCLUDE (flag)` (an error on every engine, and unusable on Postgres without a schema); only an alias that overrides a column it reads (`upper(name) as name`) is excluded
- Steps after `limit`/`offset` read the limited rows (`limit 10 where x = 1` filtered the whole table before), and a step after a fixed projection reads that projection (`select a + 1 as c select c, 2 as d`, `select a, b extend a + b as c`, `select a + 1 as c where c > 1`)
- `spine by week(x)` with `week_start = sunday` joined the Sunday spine on Monday weeks, so every period came back empty; the join key now uses the same week start as the spine
- Same-row alias reuse on non-DuckDB dialects (`select row_number() over (...) as rn, rn * 2 as d`) applied the query's WHERE after the window instead of before it, and built a `SELECT * … GROUP BY` base for grouped queries; the base CTE now keeps WHERE, GROUP BY and HAVING
- A GROUP BY key alias that shadows a column it reads (`group by coalesce(region, 'unknown') as region`) grouped by the raw column; such keys now group by their expression
- The parser now raises on tokens it cannot place instead of dropping them (`from t where x = 1 foo bar` and `select a, , b` used to compile to a different query); `when … then y + 1, otherwise 0` keeps the full result expression and the `otherwise` branch; `when n < 10 then a, n < 100 then b` branches each carry their own condition; `rename`/`replace` directly after a `select` list parse
- `<window> over <col>` is read as `over (partition by <col>)` (`first(x order by y) over cohort`, `running_sum(v) over cohort`), as the cohort docs use it; a `WINDOW w AS (...)` clause still binds `over w`
- The playground image builds on Railway: the `Dockerfile` drops its custom `# syntax=` frontend and `RUN --mount` bind mounts, which Railway's builder rejects
- The playground compiles against its own tables and column types, so BigQuery month/year arithmetic on its timestamp columns and `except`/`rename`/`replace` on dialects without `EXCLUDE` compile instead of erroring
- On BigQuery, a relative date compared with a DATE or DATETIME column counts from `CURRENT_DATE` / `CURRENT_DATETIME()` (`d >= 7 days ago`, `d between 30 days ago and now()`), instead of failing with "DATE >= TIMESTAMP"
- BigQuery month/year arithmetic on a TIMESTAMP runs instead of failing at run time (`12 months ago`, `ts - 1 month`): it goes through DATETIME. DATE and DATETIME operands are unchanged, and a BigQuery operand of unknown type raises `ASQLDialectError` asking for its schema type or a cast
- A parenthesized pipeline whose `select` is not its first step now parses in every position (`a in (from u where b select a)`, `exists (...)`, scalar subqueries, derived tables, joined subqueries). SQL → ASQL output, which always writes nested queries in that order, round trips again
- Dates compile to working SQL on every dialect: `7 days ago`, `x + 1 month` and friends emit each warehouse's interval spelling (BigQuery, MySQL and Trino rejected the old `INTERVAL '7 days'`); `now()` is `CURRENT_TIMESTAMP` (BigQuery has no `NOW`); `x::"America/Los_Angeles"` and `x::PST` convert timezones per dialect instead of failing to parse or casting to a type named `PST`; `relative_date_type="date"` is honored instead of ignored
- The playground highlights ASQL again: the CodeMirror mode moved into the package (`asql/playground/static/asql-mode.js`) so the installed wheel and the Docker image serve it, and a missing static directory now fails at startup instead of silently 404ing
- Visual ASQL: ASQL-only functions (`days_since(x)`, `slugify(x)`, `running_sum(x)`, `bucket(...)`) keep their written call in the JSON and on the way back instead of their SQL expansion; SQL `date_trunc('month', x)` is no longer re-read as `month(x)` (which renamed its auto alias); reserved words used as names (`` `order` ``, `` `select` ``, `` `limit` ``) stay quoted; `select *, expr as alias` over a base table is kept verbatim instead of being re-read with an `EXCLUDE`
- A backticked name that spells a keyword (`` select `limit` ``) no longer ends the select list
- Join star expansion with a schema no longer emits `t.* AS "*"` on PostgreSQL
- The docs' reserved-word example used double quotes, which are string literals in ASQL; it now uses backticks
- Backticked names in `group by` keys and aggregate blocks (`` group by `my col` ( sum(`the amt`) as `Total Amt` ) ``) parse; quoted aliases keep their quotes (`AS "Total Amt"`), and the join star expansion quotes table names (`"other t".*`)
- `extend ... stash as foo` names the stage's own CTE instead of chaining `foo AS (SELECT * FROM __tmp1)`, and an auto CTE never reuses a name a `stash as __tmpN` already took
- `week(x)` as a group-by key no longer crashes PostgreSQL/Snowflake output (the key and its projection were one shared node, so the week start was resolved in only one of them)
- `from a where x = 1 union all from b` parses: `union`/`intersect` end a transform's payload
- `json_to_asql` string literals holding `"` are single-quoted (backslash escapes are not ASQL), `explode` keeps its alias, and `replace` uses `col with expr`
- `group by spine(month(x)), region (...)` now compiles like `spine by` (the `SPINE(...)` call no longer leaks into the SELECT list)
- Spine queries now actually fill gaps: the spine drives the query (`FROM spine LEFT JOIN source ON ... AND <where>`), spine keys are selected from the spine, `count(*)` counts source rows only, and a series starting mid-period no longer skips a period
- Underscore shorthands keep working with an explicit alias: `sum_amount as revenue` expands to `SUM(amount) AS revenue`
- A step after an aggregate block (`select *, ...`, `extend`, joins, window steps) now reads the block's output through a CTE instead of rewriting the grouped query and dropping its aggregates; `select *, new_col` over such a stage no longer excludes a column that does not exist
- `pivot ... group by key` groups the pivot by `key` (key columns are projected beside the pivot columns) instead of emitting an invalid outer `GROUP BY`; non-column keys raise a compile error
- Plain `group by k select ...` (no aggregate block) stays one grouped SELECT; only an aggregate block's output is closed into a CTE
- Spine fixes: `count(*)` rewrite is limited to the spined SELECT, bare key columns keep their output name, NULL categorical keys keep their rows, and `<`/`>` date bounds (including `@date` literals) are exclusive so half-open ranges add no phantom period
- After a bare `group by k`, only `select` may follow; `where`, joins, `extend` or another `group by` raise a compile error asking for an aggregate block or a select. A select before `group by` is closed into its own stage first
- Spine date bounds: strict `>` is no longer shifted (it dropped timestamp rows), and the exclusive upper bound is computed as a plain DATE literal so BigQuery's `GENERATE_DATE_ARRAY` accepts it; an unaliased key projection now reads from the spine
- `select *, col` after a block excludes only existing columns, and falls back to excluding every alias when the stage's columns are not all known
- `SELECT *` expansion for joins no longer picks up joins that live inside a CTE
- A join operator (`&`, `&?`, `?&`, `?&?`, `*`) after a `where` step is parsed as a join instead of bitwise AND / multiplication, which silently dropped the join. RIGHT/FULL joins filter the left table before joining.
- `join users` with no `on` and no schema relationship now raises an error instead of compiling to a cross join; `infer_join_keys` opts in to `{table}_id` convention inference (now also without a schema).
- `transpile(..., schema=<dict>)` and `ASQL(schema=<dict>)` convert the dict to a `Schema` once, instead of crashing in parse-stage transforms.
- Column-only join shorthand (`on user_id`) is no longer left as a bare `ON user_id`: without a schema it raises unless `infer_join_keys` is on, and the naming convention now picks the target by the column's prefix (`from users & orders on user_id` gives `orders.user_id = users.id`), raising when neither or both tables match.
- A RIGHT/FULL join after a `where` that follows earlier joins raises (name the filtered result with `stash as` first) instead of filtering the wrong rows; join inference and `on <col>` expansion also apply when the left side is the filtered subquery.
- **Output change:** `year()`, `quarter()`, `month()`, `week()`, `day()`, `hour()`, `minute()` and `second()` now truncate to the start of the unit (`DATE_TRUNC` / `TIMESTAMP_TRUNC`), as documented, instead of extracting an integer (`MONTH(x)` / `EXTRACT(MONTH FROM x)`), which merged the same month of different years. Use `month of year x` (and `day of month`, `day of year`, `week of year`, `quarter of year`) for integer extraction; these now parse.
- `week()` honors `week_start` (including `SET week_start`) on every dialect; `week_monday()` / `week_sunday()` pick a start explicitly. Sunday weeks compile at parse time to a portable shifted form (`DATE_TRUNC('WEEK', x + INTERVAL 1 DAY) - INTERVAL 1 DAY`), parenthesized so they stay one operand in arithmetic, so they are correct on every dialect and on plain `sqlglot.transpile` paths, not only `asql.transpile()`. `spine by week(...)` generates its spine with the same start day.
- SQL to ASQL (`write="asql"`) now prints sqlglot extraction nodes as extraction (`month of year x`, `day of month x`, `extract(year from x)`) and truncation nodes as `month(x)` / `week_monday(x)`, so converted queries keep their meaning.
- Settings with constrained values (`week_start`, `count`, ...) are lowercased on `SET` and validated when passed as `ASQL(...)` / `transpile()` keyword arguments; `week_start="tuesday"` raises.
- `day of year` extracts with `DAYOFYEAR` on BigQuery (it was `DOY`).
- **Breaking check:** comparing a truncating unit function with a number (`where year(created_at) = 2024`, `month(x) in (1, 2)`) now raises `ASQLCompilationError` instead of comparing a date with an integer. Use `extract(year from created_at) = 2024` or a date range. Docs examples were updated.

## [0.1.0] - 2025-01-XX

### Added
- Initial experimental release
- FROM-first pipe syntax
- Natural language aggregations (`sum amount`, `# users`)
- Date arithmetic (`7 days ago`, `30 days from now`)
- Date truncation functions (`year()`, `month()`, `week()`)
- Window function helpers (`per ... first by`, `prior()`, `next()`, `running_sum()`)
- Guaranteed groups (automatic gap-filling)
- Column operations (`except`, `rename`, `replace`)
- Sampling (`sample 100`, `sample 10%`, `sample 100 per category`)
- Pivot/Unpivot/Explode operations
- Multi-dialect output via SQLGlot
- VS Code extension with syntax highlighting
- MkDocs documentation site

### Supported Dialects
- PostgreSQL
- MySQL
- SQLite
- BigQuery
- Snowflake
- Redshift
- DuckDB
- Trino
- Spark SQL

[Unreleased]: https://github.com/davefowler/asql/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/davefowler/asql/releases/tag/v0.2.0
[0.1.0]: https://github.com/davefowler/asql/releases/tag/v0.1.0
