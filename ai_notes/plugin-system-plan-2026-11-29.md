# ASQL as a plugin framework: audit and plan

2026-11-29, updated 2026-11-30. Status: implemented on the branch
`plugin-core` (pull request davefowler/asql#34). Sections 1 to 9 are the plan
as written before the work; **section 10 is what was built and how it turned
out**, and is the part to read first.

Correction to the audit below: it was run on `railway-iac`, which was 13
commits behind `origin/main`. On current main the two `SET` bugs in section 4
and the regex post-pass (mechanism 9) were already fixed, and there were two
more passes (`over_shorthand`, `arg_max`). The work was done from current
main.

**Question.** If every addition ASQL makes on top of sqlglot were re-implemented
as a plugin, what hooks would the plugin system need, and is that even possible?

**Answer.** Yes for most of the language, no for its skeleton.

- **Four hook kinds carry behavior**: `function`, `step`, `operator`, `rewrite`.
- **Two are declarations** that the other four lean on: `setting` and `spelling`.
- **One escape hatch** (`syntax`) covers grammar that fits none of the above.
- **A small core stays non-pluggable**: FROM-first statement parsing, pipeline
  staging into CTEs, `group by` with its aggregate block, joins, `stash`.

The headline feature is a `def` statement in the `.asql` file itself:
`def safe_divide(a, b) = a / nullif(b, 0)`. It is a compile-time, portable
replacement for SQL's `CREATE FUNCTION` / `CREATE MACRO`. Python functions over
the sqlglot AST are the second form, for definitions that need logic. Not
Jinja, and not pandas (reasons in section 5).

The work is planned as a rewrite onto a new core, not a refactor in place
(section 8).

A spike confirmed the mechanism: a dialect subclass built at runtime from a
registration table added a Python function, a template macro and a new pipeline
step, and all three compiled to DuckDB and BigQuery through the existing
`asql.transpile()` with no changes to the repo (section 7).

---

## 1. What ASQL adds to sqlglot today

The audit found eleven distinct extension mechanisms. The count column is the
number of features that use each one.

| # | Mechanism | Where | Count | What uses it |
|---|---|---|---|---|
| 1 | Function name → AST builder | `Parser.FUNCTIONS`, `ASQL_FUNCTION_REGISTRY` in `asql/functions.py` | ~80 names in ~14 families | `days_since`, `running_sum`, `rolling_avg`, `fill_forward`, `month()`, `week()`, `total`, `prior`, `next`, `uniq` |
| 2 | Function with its own argument grammar | `Parser.FUNCTION_PARSERS` | 6 | `bucket(x, start=, end=, width=)`, `key`, `slugify`, `last`, `arg_max`, `arg_min` |
| 3 | Pipeline step keyword → query transform | `TRANSFORM_PARSERS` (`parser.py:795`) | 33 entries | 20 are core SQL clauses and joins; 13 are sugar: `extend`, `explode`, `except`, `rename`, `replace`, `sample`, `per`, `number`, `rank`, `dense rank`, `deduplicate`, `recurse`, `spine by` |
| 4 | Token-keyed expression parsers | `PRIMARY_PARSERS`, `PLACEHOLDER_PARSERS`, `COLUMN_OPERATORS`, `CONJUNCTION` | 4 | `#`, `@2024-01-15`, `::` with timezones, `&&` |
| 5 | Overridden precedence-level methods | `_parse_equality`, `_parse_comparison`, `_parse_assignment`, `_parse_unary`, `_parse_factor` | ~12 forms | `== null`, `contains` / `starts with` / `matches`, `a ? b : c`, `7 days ago`, `days since x`, `sum of amount`, `day of week x`, `x + 7 days` |
| 6 | Overridden structural methods | `_parse_statement`, `_parse_query`, `_parse_field`, `_parse_bracket`, `_parse_table`, `_parse_alias`, `_parse_pivot`, `parse_set_operation` | ~10 | FROM-first pipelines, `when` blocks, slices, list comprehensions, pivot/unpivot |
| 7 | Parse-stage AST passes (no target dialect) | `_apply_asql_transforms` (`parser.py:337`) | 10 | pivot group-by, week start, `days_since_created_at`, `# users`, auto-alias, FK shorthand, auto-qualify, two validations |
| 8 | Compile-stage AST passes (target dialect known) | `_apply_dialect_transforms` (`transpile.py:147`) | 12 | group-by alias strip, running-window order, metrics, fanout and its check, spine, four date-part fixes, alias reuse, `* except` expansion |
| 9 | Text post-processing | `_apply_text_transforms` | 1 | DuckDB list comprehension regex |
| 10 | AST → ASQL and AST → visual JSON | `ASQLGenerator`, `VisualASQLGenerator`, `json_schema.py` | 2 generators + 1 reader | style settings, `stash as`, join symbols, round trip |
| 11 | Settings | `SUPPORTED_SETTINGS`, `SETTING_DEFAULTS`, `normalize_setting`, `CompileSettings`, `KNOWN_COMPILE_SETTINGS` | 22 settings | declared in five places |

Supporting pieces that are not behavior but that plugins would need:

- **Provenance meta keys.** `ALIAS_FUNC_META`, `STRING_OP_META`, `SAMPLE_META`
  and `CALL_META` each record "what the user wrote" on a desugared node so the
  ASQL and visual generators can spell it back. Four keys, one idea.
- **Cross-pass state in meta.** `_GROUP_STAGE`, `_STASHED`, `fanout_rewritten`,
  `metric_joins`, `semantic_metric`.
- **Dialect capability matrix.** `dialect_features.py`, plus inline
  `if dialect != "bigquery"` checks in `compiler/date_parts.py` and
  `compiler/spine_helpers.py`.
- **One custom node.** `Spine` in `asql/expressions.py`.
- **Hand-maintained editor lists.** `ui-metadata.json`, `asql-mode.js`, the
  VS Code grammar. `tests/test_schema_sync.py` exists because these drift.

---

## 2. The hooks

### 2.1 `function`: a name that expands to an expression

This is the dbt-macro equivalent and the hook most users would ever touch.
It replaces mechanisms 1 and 2. It has two front ends that register the same
thing.

**In the file, with `def` (the primary form).**

```asql
def safe_divide(a, b) = a / nullif(b, 0)

from orders
group by region ( sum(amount) as revenue, sum(refunds) as refunds )
extend safe_divide(refunds, revenue) as refund_rate
```

The parser consumes the `def` statement and strips it from the output, as it
does `SET` today. Compared with SQL's own functions:

| | `def` in ASQL | `CREATE FUNCTION` / `CREATE MACRO` |
|---|---|---|
| Where it runs | Inlined at compile time | Created in the warehouse |
| Needs DDL rights | No | Yes (or a temp-function preamble) |
| Dialects | Every target | The one it was written for |
| Arguments | Substituted as expressions on the AST | Varies; text in dbt/Jinja |
| Shown in SQL → ASQL and the visual editor | As the call | As its expansion, or not at all |

Three shapes, shipped in this order:

| Shape | Example | Registers as |
|---|---|---|
| Expression | `def safe_divide(a, b) = a / nullif(b, 0)` | `function` |
| Table | `def recent_orders(n) = (from orders where created_at > n days ago)`, used as `from recent_orders(30)` | a parameterized `stash` |
| Step | `def dedupe(keys, o) = per keys first by o` | `step` (2.2), pattern form |

Scope: a `def` in a query file is local to that file. A shared file
(`macros.asql`, listed in `asql.config.yaml`) is loaded by the same registry
that loads Python plugins. Limits for the first version: no recursion, no
overloading by argument count, define before use.

Visual JSON needs a top-level `definitions` list so `def` survives the
ASQL → JSON → ASQL round trip.

**In Python, for definitions that need logic.**

```python
asql.macro("safe_divide(a, b)", "a / nullif(b, 0)")   # same as the def above

@asql.function
def pct(num, den):                       # AST in, AST out
    return 100 * num / exp.Nullif(this=den, expression=exp.Literal.number(0))

@asql.function(aliases=["days_since", "day_since"], natural="days since")
def days_since(col, ctx):                # ctx is optional, injected by name
    return exp.DateDiff(this=ctx.now(), expression=col, unit=exp.var("day"))
```

Use Python when the body depends on the target dialect, the schema or a
setting. The standard library's own functions are written this way.

**What one registration gives, in either form**, where today each is hand-wired:

| Derived behavior | Hand-wired today in |
|---|---|
| `name(args)` call, with keyword arguments | `FUNCTIONS` / `FUNCTION_PARSERS` |
| Provenance tag so SQL → ASQL prints the call, not its expansion | `_remember_calls` |
| Auto-alias name (`pct_refunds_revenue`) | `ALIAS_FUNC_META` + `auto_alias.py` |
| Paren-free spelling (`days since x`, `sum of amount`) | `_parse_unary` + `NATURAL_AGG_FUNCS` |
| Underscore spelling (`days_since_created_at`) | `underscore_shorthands.py` |
| Visual-editor function node, completions, highlighting | `ui-metadata.json`, `asql-mode.js` |

Arguments are substituted on the AST, not in text, so
`safe_divide(revenue + 1, refunds - 1)` cannot break precedence the way a
Jinja macro can. The spike verified this.

### 2.2 `step`: a pipeline keyword

Replaces the 13 sugar entries in mechanism 3.

```python
@asql.step("top", reads_grouped_output=True)
def top(p, query):                       # low level: p is the parser cursor
    n = p.number(); p.expect("by"); col = p.column()
    return query.order_by(exp.Ordered(this=col, desc=True)).limit(n)

asql.step_macro(                         # high level: sugar for other steps
    "deduplicate by {keys:columns} order by {order:ordered}",
    "per {keys} first by {order}",
)
```

The registration replaces four side tables that must currently be edited
together: `TRANSFORM_PARSERS`, `_STEPS_ON_GROUPED_OUTPUT` (does the step read a
grouped query's output, so it must be closed into a CTE first),
`_TRANSFORM_KEYWORDS` (not a table alias) and `trailing_keywords` in
`_find_trailing_stash_index`.

The pattern form (`{keys:columns}`) needs about six argument kinds: `columns`,
`expr`, `ordered`, `number`, `ident`, `aggregates`. Every existing sugar step
except `recurse` fits them. A step declared by pattern gets its ASQL and visual
JSON spelling for free; a low-level step must supply a `spelling` (2.6) or it
round-trips as a `raw` node.

### 2.3 `operator`: expression syntax that is not a function call

Replaces mechanisms 4 and 5. This is the hook with the most design risk.

```python
asql.operator("contains", level="comparison",
              build=lambda left, right: like(left, wrap("%", right, "%")))
asql.operator("#", position="prefix", build=count_shorthand)
asql.operator("{n:number} {unit:time_unit} ago", position="primary",
              build=lambda n, unit, ctx: ctx.now() - interval(n, unit))
asql.operator("?", level="assignment", then=":", build=ternary)
```

The core overrides each sqlglot precedence method (`_parse_unary`,
`_parse_factor`, `_parse_comparison`, `_parse_equality`, `_parse_assignment`)
exactly once, as a dispatcher over the registered table. The existing overrides
already have that shape (try a form, `_retreat` on failure, fall through to
`super()`), so this is a refactor of what exists and not a new parsing model.

Rules the dispatcher has to enforce, because two plugins can now collide:

- Longest token sequence wins at a given level.
- Two operators with the same tokens at the same level is a load-time error.
- An operator word that is also a column name stays a column unless followed
  by an operand (the `sql_keywords` guard in `_parse_asql_natural_agg_unary`
  generalized).

### 2.4 `rewrite`: an AST pass

Replaces mechanisms 7, 8 and 9: 23 passes.

```python
@asql.rewrite(stage="compile", node=Spine, after="fanout")
def spine(ast, ctx): ...

@asql.rewrite(stage="compile", dialects=["bigquery"], needs="schema")
def calendar_intervals(ast, ctx): ...

@asql.check(stage="parse")               # a rewrite that only raises
def reject_numeric_comparisons(ast, ctx): ...
```

Declared properties and what they replace:

| Property | Replaces |
|---|---|
| `stage="parse"` or `"compile"` | The split between `_apply_asql_transforms` and `_apply_dialect_transforms`. Parse-stage passes run for SQL → ASQL and the visual editor too; compile-stage passes see `ctx.target`. |
| `after=` / `before=` | The numbered comment order (0, 0.5, 0.75, 1, 2, 2.5, ...). Resolved by topological sort; a cycle is a load-time error. |
| `node=` | The `if not any(isinstance(n, Spine) ...)` guards at the top of most passes. |
| `dialects=` | `if dialect.lower() != "bigquery": return stmt` in `date_parts.py`. |
| `needs="schema"` | Passes that silently no-op without a schema. |

Name resolution (`days_since_created_at`, `# users`, metric names,
`relationship.attribute`) is a rewrite with `node=exp.Column`. It does not need
its own hook.

Mechanism 9, the regex over generated SQL, should not become a hook. It exists
because the parser lowers comprehensions to `ARRAY(SELECT ...)` and DuckDB wants
them back. Under this design that is a compile-stage rewrite with
`dialects=` excluding DuckDB, and the text pass is deleted.

### 2.5 `setting`: a declared option

```python
asql.setting("week_start", choices=["monday", "sunday"], default="monday")
```

One declaration replaces the five lists in mechanism 11, makes `SET x = y`
work for plugin settings, and gives `ctx.settings.week_start` a type.

### 2.6 `spelling`: AST back to ASQL text and visual JSON

Replaces the per-node parts of mechanism 10.

```python
@asql.spelling(exp.TableSample)
def sample(node, gen): return f"sample {gen.sql(node, 'size')}"
```

Most plugins never write one, because `function`, pattern `step` and `operator`
registrations derive it from provenance. That requires one change to the core:
collapse the four provenance meta keys into a single `asql_origin` record
(`{hook, name, args}`) that the framework writes, and have both generators
read it. AGENTS.md rule 4 sets the fallback: a construct with no spelling is
emitted as a `raw` node in visual JSON, never dropped.

### 2.7 `syntax`: the escape hatch

Middleware over a named sqlglot parser method, for grammar that fits nothing
above.

```python
@asql.syntax("_parse_bracket")
def slices(p, this, next): ...           # call next() to fall through
```

Needed for `when` blocks, slices and list comprehensions, pivot/unpivot. It is
tied to sqlglot's private method names, the same coupling `pyproject.toml`
already pins against (`sqlglot>=30.24.0,<31.0.0`). Document it as unstable
and keep third-party plugins off it.

### 2.8 The context object

Every hook can ask for `ctx` by parameter name:

| Member | Source today |
|---|---|
| `ctx.settings` | `dialect.settings` / `CompileSettings` |
| `ctx.schema` | `Schema`, including the semantic graph |
| `ctx.target` | target dialect name; `ctx.target.supports(Feature.X)` replaces `dialect_features.py` lookups and inline name checks |
| `ctx.now()` | the `relative_date_type` branch in `_parse_asql_relative_date_unary` and the `now` / date-diff builders |
| `ctx.parse(text)` | `sqlglot.parse_one(..., dialect="asql")` inside helpers |
| `ctx.fresh_name(prefix)` | `_get_unique_cte_prefix`, `__tmpN` |
| `ctx.state` | the cross-pass meta keys (`fanout_rewritten`, `metric_joins`) |
| `ctx.error(msg)` / `ctx.note(msg)` | `ASQLCompilationError`, transpilation comments |

---

## 3. Where every current feature lands

| Hook | Features that move to it | Share of the surface |
|---|---|---|
| `function` | All of mechanisms 1 and 2 (~14 families) | Largest by feature count, simplest by code |
| `step` | 13 of 33 pipeline entries | |
| `operator` | ~12 forms from mechanisms 4 and 5 | |
| `rewrite` / `check` | 23 passes from mechanisms 7, 8, 9 | Largest by code (`fanout.py`, `spine*.py`, `alias_reuse.py`, `metrics.py` are ~2,600 lines) |
| `setting` | 22 settings | |
| `spelling` | Per-node generator output | |
| `syntax` | `when`, slices, comprehensions, pivot | |
| **Core, not a plugin** | `_parse_statement`, `_parse_query`, transform-boundary detection, CTE staging (`_build_pipe_cte`, `_GROUP_STAGE`), `group by` with aggregate block, joins and join operators, `stash`, set operations, `select_sql` in the generator, the visual pipeline skeleton | Roughly 1,500 of `parser.py`'s 4,062 lines |

The core is what makes a string ASQL at all. The 20 core pipeline entries
(`where`, `select`, `order by`, joins, ...) would still be registered through
the `step` table internally, so there is one dispatch path, but they depend on
each other's staging rules and are not meaningfully removable.

---

## 4. How it would load

sqlglot reads its extension tables from class attributes, and its metaclasses
build tries from them when the class is created. So a plugin set becomes a
generated dialect subclass:

1. `asql.Registry` collects registrations from plugin modules.
2. `registry.dialect()` builds `Tokenizer`, `Parser` and `Generator`
   subclasses whose tables are the merged registrations, cached by the frozen
   set of plugins.
3. `asql.transpile(sql, plugins=[...])` or an `asql.config.yaml` `plugins:`
   list selects the set. Third-party packages advertise themselves through a
   Python entry point group (`asql.plugins`).
4. The built-in language is `asql.stdlib`, loaded by default: the same
   registrations as any plugin, with no private access.

Three things in the current code get in the way. All were reproduced against
the code as it is today, and the second and third are bugs regardless of
plugins:

- **Class-name dispatch.** `transpile()` decides "is this ASQL" by
  `class.__name__.lower() == "asql"`. A subclass with any other name is parsed
  as ASQL but skips every compile-stage pass:
  `from t select a + 1 as b, b + 1 as c` to Postgres comes out as a CTE chain
  with `ASQL()` and as invalid same-row alias reuse with a subclass.
  Fix: `isinstance`.
- **`SET` leaks on a reused instance.** After one call containing
  `SET week_start = 'sunday'`, a pre-built `ASQL()` stays on `sunday` for every
  later call, contrary to the `transpile()` docstring. (`read="asql"` does not
  leak; sqlglot builds a fresh instance per call.)
- **Inline `SET` of a compile-stage setting is ignored on the default path.**
  With `read="asql"`, `SET passthrough_comments = false;` still emits the
  comment; the same `SET` with `read=ASQL()` strips it. The compile stage reads
  settings from the string `"asql"`, not from the instance the parser mutated.

One change fixes the last two: `transpile()` builds its own per-call context,
copied from whatever dialect was passed, and both stages read from it.

---

## 5. Python functions, Jinja, or pandas

**Python functions over sqlglot AST, plus ASQL-text templates.** Recommended.

**Jinja: no, as the plugin mechanism.** It runs on text before the parser, so:

- It cannot see the schema, the target dialect or what an argument is.
- Argument substitution is textual, so precedence and quoting bugs are the
  macro author's problem.
- The expansion is invisible to the AST, which breaks the SQL → ASQL and visual
  round trip that `tests/test_visual_roundtrip.py` enforces.
- dbt already owns that layer, and `dbt-asql` runs after it. Jinja keeps
  working there for people who want it.

The one place Jinja already earns its place is alias-name templates in
`auto_alias.py`, which produce identifier strings and can stay.

**pandas: not in the compiler.** ASQL compiles a query to SQL and never holds
rows, so a compile-time hook has no DataFrame to work on. Two adjacent things
are real and could come later:

- `ctx.run_query(sql)` for compile-time introspection, the equivalent of dbt's
  `run_query` (a dynamic pivot's column list, a spine's date bounds). It needs
  a connection, which the compiler does not have today.
- Result hooks in the executor layer (`asql/testing/executors/`), which do
  receive data. That is a separate, smaller system and not part of the
  language.

---

## 6. Risks

| Risk | Why it matters | Mitigation |
|---|---|---|
| Round trip | Every plugin construct must survive ASQL → JSON → ASQL in three dialects. This is the hardest constraint on third-party plugins. | Derived spellings from `asql_origin`; `raw` fallback; a `asql.testing.check_plugin()` helper that runs the round-trip contract on a plugin's examples |
| Operator collisions | Two plugins can make the grammar ambiguous in ways neither can see | Load-time conflict errors; operators restricted to fixed precedence levels |
| Pass ordering | 23 passes have implicit order dependencies (metrics before fanout, relative dates before calendar intervals) | `after=` / `before=` made explicit during the port; the existing test suite is the oracle |
| sqlglot private API | The core and the `syntax` hatch subclass private methods | Already pinned to one minor range; keep plugins on the four stable hooks |
| Performance | Dialect class generation and a dispatcher at every precedence level | Cache classes per plugin set; dispatch by first-token lookup, as `_match_transform` does |
| Scope | A full port touches nearly every file | Phased, behavior-preserving, one hook per PR (section 8) |

---

## 7. Spike result

A throwaway script (not in the repo) built a parser subclass at runtime with
two functions and one step, then compiled:

```asql
from orders
group by region ( sum(amount) as revenue, sum(refunds) as refunds )
extend pct(refunds, revenue) as refund_pct, safe_divide(revenue + 1, refunds - 1) as ratio
top 5 by revenue
```

Observed, on both DuckDB and BigQuery:

- `pct` (Python form) expanded to `100 * refunds / NULLIF(revenue, 0)`.
- `safe_divide` (template form) expanded to
  `(revenue + 1) / NULLIF((refunds - 1), 0)`: arguments stayed grouped.
- `top 5 by revenue` became `ORDER BY revenue DESC LIMIT 5`, and the existing
  staging logic closed the grouped query into a CTE before `extend`.
- The macro node carried `asql_call = safe_divide`, so the existing generators
  would print the call back.

Not tested by the spike: operators, rewrite ordering, the visual JSON round
trip, settings, two plugin sets in one process.

---

## 8. How to build it: a new core, with features ported onto it

**Recommendation: write the framework from scratch, port the features, keep
the tests.** Not a refactor of `parser.py` in place, and not an empty repo.

### Why not either extreme

| Approach | Problem |
|---|---|
| Refactor in place | `parser.py` is 4,062 lines with the core and the sugar interleaved. Untangling it edit by edit keeps every accident of its current shape, and never produces the clean core that makes plugins possible. |
| Start from an empty repo | The behavior is specified by 1,633 tests, 219 compiled docs examples and the playground corpora, not by a document. Much of `parser.py` is edge cases those tests pinned down (trailing `where` after `group by`, `*` as cross join versus select-star, `?&?` versus a placeholder). A blank-page rewrite rediscovers each one by failing. |
| **New core, ported features** | The framework (registry, context, pipeline parser, pass runner) is new code with a designed shape. Each feature is then moved onto it as a standard-library plugin, with the existing tests as the acceptance check. Old modules shrink and are deleted. |

### Target layout

```
asql/
  core/
    registry.py     hook registrations; builds the dialect classes
    context.py      per-call settings, schema, target, state
    parser.py       pipeline skeleton + the step/operator dispatchers only
    passes.py       ordered pass runner (replaces the two hand-ordered lists)
    generator.py    FROM-first printing; reads asql_origin
    define.py       the `def` statement
  stdlib/           the language, written as plugins with no private access
    functions/      dates, windows, aggregates, bucket, strings
    steps/          columns, ranking, sample, spine, recurse
    operators/      count, dates, strings, ternary, null
    rewrites/       aliases, joins, fanout, spine, metrics
    targets/        bigquery.py, mysql.py, duckdb.py (per-dialect lowering)
  visual/           JSON generator and reader
```

`asql.transpile()` and the `ASQL` dialect keep their public signatures
throughout, so the dbt integration, playground and docs build do not move.

### Safety net, built before any rewrite

1. **Baseline snapshot.** Run every query in the corpora (playground examples,
   docs `asql-play` blocks, Fivetran examples, the inputs of the parametrized
   tests) through `main` for each target dialect and store the output. It
   records what the old code did. It is not a statement of what is correct:
   much of that behavior was never tested.
2. **Differential report.** Compare new output to the baseline by parsing both
   sides with sqlglot and comparing ASTs (AGENTS.md rule 2). Every difference
   is assessed on its merits and lands in one of three bins:

   | Verdict | Action |
   |---|---|
   | New output is wrong | Fix the new code |
   | Old output was wrong or worse | Keep the new behavior, update the baseline, add a test that pins it, note it in `CHANGELOG.md` under Fixed |
   | Both valid, different shape | Keep the simpler one; update the baseline |

   When porting a feature whose old behavior is broken, do not reproduce the
   bug to keep the diff empty. Port the intent, fix it, and record the
   difference.
3. **The existing suite.** It goes through the public API, so it runs against
   the new core without edits. A failing test gets the same assessment as a
   baseline difference: tests encode intent more reliably than the snapshot
   does, but a test that asserts broken output is changed, with the reason in
   the PR.

### Branching

A long-lived `plugin-core` integration branch off `main`, with one PR per step
into it, and `main` merged in regularly. It is a branch and not a series of PRs
to `main` because the middle states are awkward (two parsers present, features
half moved), even though each one passes the suite. The branch merges to `main`
once the old modules are gone. The three bug fixes in section 4 and the golden
baseline snapshot go to `main` first, since they stand on their own.

### Order of work

| Step | Work | Done when |
|---|---|---|
| 0 | On `main`: the three fixes in section 4; the baseline snapshot and differential report | Report is empty against `main` |
| 1 | `core/registry.py`, `core/context.py`, `setting`. One declaration per setting replaces the five lists | Suite green; `SET` works from the context |
| 2 | `function` hook and `def` (expression shape). Port `functions.py` and `FUNCTION_PARSERS` into `stdlib/functions/`. One `asql_origin` record replaces the four provenance keys | `def` works end to end, including visual round trip. Shippable on its own |
| 3 | `core/passes.py`. Port the 23 passes into `stdlib/rewrites/` and `stdlib/targets/` with explicit ordering; delete the text post-pass | `transpile.py` is the runner and nothing else |
| 4 | **The actual rewrite:** `core/parser.py` written fresh as the pipeline skeleton plus the `step` dispatcher. Port the 13 sugar steps into `stdlib/steps/`; add the table and step shapes of `def` | Old `dialect/parser.py` has no pipeline code left |
| 5 | `operator` dispatcher; port the ~12 expression forms; `syntax` hatch for `when`, slices, comprehensions, pivot | Old `dialect/parser.py` is deleted |
| 6 | `core/generator.py` and `visual/` read `asql_origin`; editor metadata generated from the registry | `ui-metadata.json` and the keyword lists in `asql-mode.js` are build outputs |
| 7 | Entry-point discovery, `asql.testing.check_plugin()`, docs, rewritten `docs/architecture.md` | Merge `plugin-core` to `main` |

Steps 1 to 3 move code that is already modular. Step 4 is where the from-scratch
writing happens, and it comes after the hooks around it are settled so the new
parser has a fixed interface to be written against.

### Cleanup this makes possible

Things the audit found that the rewrite removes, as opposed to preserves:

- Five places that list settings, and four provenance meta keys for one idea.
- The regex pass over generated SQL, and the no-op
  `_transform_list_comprehension` that documents it.
- The `select ... stash as x` path in `_parse_statement_unvalidated`, which
  scans ahead with `_find_trailing_stash_index` and re-parses a slice of the
  source text with `sqlglot.parse_one`.
- Spine helpers that build SQL strings per dialect and parse them back, instead
  of building AST.
- Dialect checks by string name scattered through the passes, and a capability
  matrix that lists `postgres` and `postgresql` separately.
- `COHORT` in two parser keyword lists with no entry in `TRANSFORM_PARSERS`,
  and 16 comment references to a preparser that no longer exists.
- `docs/architecture.md`, which describes `asql/parser.py`, `asql/pipeline.py`
  and a "no join inference" limitation, none of which match the code.
- Backward-compatibility re-exports in `asql/compiler/__init__.py`.

## 9. Open decisions

1. **Keyword.** `def` or `define`. `def` is assumed above; it has not been
   checked against column names in the corpora.
2. **Is `operator` public?** It could stay internal to `asql.stdlib`, which
   removes the collision risk at the cost of plugins not adding infix syntax.
3. **Where Python plugins are declared.** `asql.config.yaml`, a `use plugin;`
   statement in the query, or Python API only.
4. **New language changes.** Fixing broken behavior found during the port is
   in scope (section 8). Still open is whether to also make design changes
   that are not bug fixes, such as the items in `docs/spec_future.md`.

---

## 10. What was built, and whether it is better

### What exists now

| Hook | State | Where |
|---|---|---|
| `setting` | Done. 22 settings declared once | `asql/stdlib/settings.py` |
| `function`, `macro` | Done. 80 names registered | `asql/stdlib/functions.py` |
| `def` in a query file | Done, in all three shapes: expression, source, step | `asql/core/macros.py`, the parser |
| `rewrite` / `check` | Done. 12 parse-stage and 16 compile-stage passes, ordered by `after=` / `before=` | `asql/stdlib/passes.py`, `rewrites/`, `targets/` |
| `step` | Done. 19 SQL clauses and 13 sugar steps, all implemented as step functions | `asql/stdlib/pipeline.py`, `grouping.py`, `joins.py`, `steps.py` |
| `operator` | Done for word operators: 7 infix, 6 prefix | `asql/stdlib/operators.py` |
| `syntax`, `table` | Done. Every token-shaped form is a layer or a table entry | `asql/stdlib/syntax.py` |
| `spelling` | Done. Three built-in spellings registered | `asql/stdlib/spellings.py` |

Around the hooks:

- **Provenance.** One `Origin` record, written by the framework for every
  function call and word operator, replaces `CALL_META` and `STRING_OP_META`.
- **Loading.** Plugins by name: a `.asql` file of `def` statements,
  `module:attribute`, or an `asql.plugins` entry point; `plugins:` in
  `asql.config.yaml`; `plugin.define(...)` for `def` statements in a plugin.
- **Editors.** The playground's word lists and the VS Code grammar are
  generated from the registry. `ui_schema` lays the registry over the
  hand-written labels in `ui-metadata.json`, so aliases and paren-free forms
  are stated once and a plugin's registrations reach the visual editor.
- **Testing.** `asql.testing.check_plugin(plugin, examples)`.

### Measured

| | Before (`origin/main`) | After |
|---|---|---|
| Tests passing | 5,256 | 5,975 |
| `asql/dialect/parser.py` | 4,231 lines | 1,611 |
| `asql/transpile.py` | 504 lines | 221 |
| `asql/functions.py` | 706 lines | 486 |
| `asql/core/` (framework) | none | 1,469 lines |
| `asql/stdlib/` registrations, clauses, steps and syntax | none | 2,894 lines |
| `asql/stdlib/rewrites/`, `targets/` (moved passes) | 4,900 lines elsewhere | 4,736 lines |
| Net change in `asql/` | | +7,288 / −5,448 |

The package is about 1,850 lines larger. About 1,470 of that is the
framework; the rest is the new features (three shapes of `def`, plugin
loading, the editor vocabulary, the test helper).

### Places to edit to add one thing

| To add | Before | After |
|---|---|---|
| A setting | 5 lists | 1 declaration (plus a `CompileSettings` field if a pass takes it that way) |
| A function | A builder, a registry dict entry, sometimes a second dict and a parser method | 1 registration |
| A pipeline step | A parser method and up to 5 tables | 1 function and 1 registration carrying its staging flags |
| A pass | An import and a line in one of two hand-ordered functions | 1 registration with `after=` / `before=` |
| A word operator | A branch inside a parser method | 1 registration |
| Token-shaped syntax | A parser method override | 1 layer or table entry, in a module of its own |
| An editor keyword | A hand edit to `asql-mode.js` | Nothing: generated |

### Behavior that changed

Every difference from the recorded baseline was looked at. None was a
regression. These are the intended changes:

| Change | Kind |
|---|---|
| A subclass of `ASQL` gets the compile-stage passes | Bug fix |
| An inline `SET` governs how later statements are parsed (`SET relative_date_type = 'date'; ... 7 days ago` used to give `CURRENT_TIMESTAMP`) | Bug fix, found during the work |
| Alias-reuse CTE names are numbered per statement; the same query used to compile to different SQL on each call | Fix |
| `now` and `spine` added to `ui-metadata.json`; the date-difference functions marked as having a paren-free form | Gaps found by holding the metadata to the registry |
| `matches` with no pattern reports "Expected an expression after `matches`" | Message only |
| `asql.compiler.*` and `asql.dialect.transforms.*` are now `asql.stdlib.rewrites.*` / `asql.stdlib.targets.*`; the old packages are gone | Import paths, for anyone importing internals |

### Is it cleaner and more extensible?

**More extensible: yes, clearly.** Before, nothing could be added without
editing the package. Now a function, step, word operator, pass, setting,
spelling or piece of grammar can be added from outside; conflicts are caught
when plugins load; and the language's own features use the same door. `def`
gives query authors dbt-style macros with no Python and no warehouse objects.

**Cleaner: yes.**

- Settings have one source of truth.
- The compile pipeline is a declared, checked order, not two functions
  ordered by numbered comments.
- The parser is 2,229 lines, down from 4,231, and holds only the pipeline
  skeleton and the registry dispatchers. Each kind of sugar is in a module
  named for it.
- `transpile.py` is the entry point and nothing else.
- The editor's word lists cannot drift from the language.

**What it costs.**

- One more layer. Finding where `deduplicate` or the ternary is implemented
  means knowing to look in `asql/stdlib/`.
- Token-shaped syntax is layered onto parser methods at import time, so a
  stack trace through `_parse_unary` passes through wrappers.
- The package is larger.

### Where this differs from the plan in section 8

| Planned | Done instead | Why |
|---|---|---|
| Write `core/parser.py` fresh as a pipeline skeleton | The existing parser reduced to the skeleton by moving everything else out, the SQL clauses included (2,620 lines). `group by` keys and join conditions, which had hand-written parsers of their own, now go through the ordinary expression parser | The skeleton that remains (statements, `def`, the step loop, boundary lookahead, staging) is the existing code, tidied, in `asql/dialect/parser.py` |
| `stdlib/operators/` for all ~12 expression forms through one `operator` table | Word operators through the table; token-shaped forms through `syntax` layers | Token-shaped forms need lookahead that does not fit a table. They are still out of the parser and registered through a hook |
| One provenance record for everything | One record for function calls and operators. `ALIAS_FUNC_META`, `SAMPLE_META`, `OVER_META` and `COMPREHENSION_META` remain | Those four carry details particular passes need, not just "what was written" |
| Editor metadata fully generated | Word lists and the VS Code grammar generated; registry facts laid over `ui-metadata.json`, whose labels, descriptions and widgets stay hand-written | Registrations carry a one-line `doc`, which is what a plugin's entries show; the standard entries keep their fuller prose |
| A long-lived branch with one PR per step | One branch, one commit per step, one pull request | Simpler to review as ordered commits than as 20 stacked PRs |

### Not done

- Four feature-specific meta keys remain beside `Origin`. They were assessed
  and kept: they mark live nodes that later passes rewrite, where `Origin`
  keeps a copy of what was written at parse time.
- `arg_max`, `alias_reuse`, `column_operators` and `spine` still decide what
  to do by target name inside the function.
- The spine's series generators are per-dialect templates (with the user's
  expressions substituted as syntax trees, not text).

### Audit

After the port, four read-only audits went over the whole package
(`ai_notes/audit-2026-11-30.md`): 116 findings, most of them long-standing
behavior the rewrite carried over. 52 are fixed with regression tests, 12
partly, 52 are open and listed there with their status. The open ones that
give wrong results rather than errors are in alias reuse on targets without
lateral aliases (P2, P4, P5), fanout protection (P12 to P14), join inference
in chains and with aliases (P15, P16), `recurse` (L6), SQL → ASQL dropping
clauses it does not print (L7), and several visual round-trip cases (V5, V6,
V8 to V16).

### Known limits

- A plugin step, function parser or syntax layer calls sqlglot's private
  parser methods (`p._parse_column()`). That API can change between sqlglot
  releases.
- A word operator cannot start with a SQL keyword (`is`, `in`); the registry
  refuses it.
- A plugin's step round-trips through the visual JSON by meaning, not by
  spelling. Functions and operators round-trip as written.
- `def` has no default parameters, no overloading and no recursion. In a
  step-shaped `def`, a parameter replaces its name wherever it appears as a
  bare word in the body.
- A step-shaped `def` body ends at the next `from`, `with` or `def`, so a
  SELECT-first query cannot directly follow one.
- `just lint` fails on this machine because ESLint walks a stray, gitignored
  `venv/` directory. The same is true on `main`; ruff, mypy, ESLint on the
  playground sources and the tests were run separately and pass.
