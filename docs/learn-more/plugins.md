# Extending ASQL

ASQL's own features are registered through a small set of hooks, and the same
hooks are open to you. A **plugin** is a named bundle of registrations:

```python
import asql
from sqlglot import exp

mine = asql.Plugin("mine")
mine.macro("safe_divide(a, b)", "a / nullif(b, 0)")

asql.transpile("from t select safe_divide(x, y) as r", plugins=[mine])
# ['SELECT (x / NULLIF(y, 0)) AS r FROM t']
```

For one file, a [`def`](../syntax/definitions.md) in the query does the same
with no Python. Reach for a plugin when the definitions should apply to every
query a program compiles, or when they need logic.

`ASQL.with_plugins([mine])` returns the dialect class to use with `sqlglot`
directly (SQL → ASQL, the visual editor JSON).

## Naming a plugin

Wherever a list of plugins is accepted, an entry can be a `Plugin` object or
a name:

| Name | Is |
|---|---|
| `macros.asql` | A file of `def` statements |
| `acme_asql.finance:plugin` | A `Plugin` object, or a function returning one, in an importable module |
| `finance` | A plugin an installed package advertises |

A package advertises a plugin through an entry point in its `pyproject.toml`:

```toml
[project.entry-points."asql.plugins"]
finance = "acme_asql.finance:plugin"
```

`asql.plugins.available()` lists the advertised names. Nothing is loaded just
because it is installed: a plugin applies only where it is named, in
`plugins=[...]` or under `plugins:` in `asql.config.yaml`:

```python
config = asql.ASQLConfig.load()
asql.transpile(
    query,
    plugins=config.load_plugins(),
    write=config.dialect,
    **config.compile_kwargs(),
)
```

`compile_kwargs()` is the file's `compile:` section: ASQL's own settings and
the ones the plugins declare, each checked against its declaration.

```yaml
# asql.config.yaml
dialect: postgres
plugins:
  - acme_asql.finance:plugin
compile:
  week_start: sunday
  fiscal_year_start: 7        # declared by the plugin
```

A key that nothing declares is an error that names it (`unknown setting
compile.fiscal_yaer_start`), as is a value the setting refuses. The `asql`
command reads the same file: see [Command Line](../integrating.md).

A plugin can also carry `def` statements itself, in any of the three shapes:

```python
mine.define('''
    def margin(revenue, cost) = (revenue - cost) / nullif(revenue, 0)
    def paid() = where status = "paid"
''')
```

## The hooks

| Hook | Adds | Example |
|---|---|---|
| `function`, `macro` | A name that expands to an expression | `pct(a, b)` |
| `step` | A pipeline keyword | `top 5 by revenue` |
| `operator` | Word syntax between or before operands | `x within range [1, 9]` |
| `rewrite`, `check` | A pass over the parsed query | add a default `limit` |
| `setting` | An option, settable with `SET` | `SET pct_scale = 1` |
| `diagnostic` | An error or warning with a code and a fix | `WARN-ACME-NO-LIMIT` |
| `spelling` | How a node type prints back as ASQL | `root(x)` for `SQRT(x)` |
| `syntax`, `table` | Escape hatches into the parser | `50 percent` |

Hooks receive and return [sqlglot](https://sqlglot.com) expressions. Nothing a
hook does is text substitution.

### Functions

```python
@mine.function
def pct(num, den):
    return 100 * num / exp.Nullif(this=den, expression=exp.Literal.number(0))
```

Arguments arrive as expressions; the return value is the expansion. Parameters
with defaults are optional in the call, and a parameter named `ctx` receives
the [context](#the-context) instead of an argument.

`natural=True` also accepts the paren-free spellings every built-in aggregate
has: `half amount`, `half of amount` and `half_amount`.

A function cannot be named after a SQL keyword that starts no call (`show`,
`set`, `values`, `not`): the tokenizer reads the keyword before any function
is looked for. Such a name is refused when the plugins are loaded.

`mine.macro(signature, body)` is the template form: the body is ASQL, and it
is what `def` uses.

#### One function, several targets

A function runs in the parser, and the parser does not know what the query
will be compiled to: there `ctx.target` is `None`. For a function that is
spelled differently on some warehouse, give those targets a builder of their
own:

```python
def call(name, *args):
    return exp.Anonymous(this=name, expressions=list(args))

@mine.function(targets={
    "bigquery": lambda d: call("FORMAT_DATE", exp.Literal.string("%A"), d),
    ("postgres", "redshift"): lambda d: call("TO_CHAR", d, exp.Literal.string("Day")),
})
def weekday_name(d):
    return call("DAYNAME", d)
```

```text
weekday_name(d)     duckdb, snowflake, ...   DAYNAME(d)
                    bigquery                 FORMAT_DATE('%A', d)
                    postgres, redshift       TO_CHAR(d, 'Day')
```

A key is a dialect by any name `write=` takes (`"postgresql"` is
`"postgres"`), or a tuple of them; a name that is no dialect is a `ValueError`
when the plugin registers the function. The function itself is the expansion
for every target not named. A target's
builder takes the same arguments, and `ctx` if it asks for it, with
`ctx.target` set. `asql.transpile` applies it as the first step of the
compile stage, to the arguments as the parse-stage passes left them. The
tree the parser returns, and with it SQL to ASQL and the visual editor, has
the function's own expansion and the call as written, so a query round-trips
the same whatever it is compiled to next.

`targets=` is also accepted by `mine.builder` (the builders take the argument
list) and `mine.operator` (they take the operands). Not supported on
`mine.macro` or an in-query `def`, whose bodies are ASQL and the same for
every target.

Reach for it when no sqlglot node means the same thing on every target. Where
one does, build that node and let each target's generator spell it: ASQL's own
`day of week d` and `day_of_week(d)` are registered with no `targets=`, as
`exp.DayOfWeek(zero_based=True)`, which counts from 0 (Sunday) everywhere
(`DAYOFWEEK(d)` on DuckDB, `EXTRACT(DOW FROM d)` on PostgreSQL,
`(EXTRACT(DAYOFWEEK FROM d) - 1)` on BigQuery, whose own function counts
from 1).

#### Aggregates

A function that folds a group of rows into one value is an aggregate. One
whose expansion is a sqlglot aggregate (`exp.Sum`, `exp.Max`, any
`exp.AggFunc`, or an expression with one in it) is recognised by what it
returns, and so is a `def` or a macro whose body has an aggregate:

```python
@mine.function
def paid_total(amount, status):
    paid = exp.EQ(this=status, expression=exp.Literal.string("paid"))
    return exp.Sum(this=exp.If(this=paid, true=amount))
```

```asql
from orders group by region (paid_total(amount, status))
```

`aggregate=True` declares it, on `function`, `builder`, `macro` and
`function_parser`. Declare a function when

- it returns a node sqlglot does not know as an aggregate, such as
  `exp.Anonymous("MY_UDAF", ...)`: without the declaration
  `group by region (my_udaf(x))` reads as a call to a function named `region`;
- it is `natural=True` and should open a block in its paren-free spellings
  (`group by region (net amount)`): those are found by name, before anything
  is built;
- it should always be named after itself.

```python
@mine.function(aggregate=True, natural=True)
def net(amount):
    return exp.Anonymous(this="NET_OF_FEES", expressions=[amount])
```

An unaliased call is named as the built-in aggregates are, from the function
and its first argument: `net(amount)` is `net_amount`, which a later step can
read (`order by -net_amount`). The alias settings apply to the name as
written (`SET net_alias_template = '{prefix}'` names it `net`). A function
that is not declared is named this way only where its expansion has no name
of its own; `total(amount)`, which expands to `SUM(amount)`, stays
`sum_amount`.

ASQL's own aggregates are registered the same way, and
`Registry.aggregate_functions()` lists the declared names.

### Steps

```python
@mine.step("top", writes=("order", "limit"))
def top(p, query):                      # top 5 by revenue
    n = p.expect(p._parse_number(), "a number", after="top")
    p.expect_word("by", after=f"top {n.name}")
    key = p.expect(p._parse_column(), "a column", after="by")
    return query.order_by(exp.Ordered(this=key, desc=True), copy=False).limit(
        n, copy=False
    )
```

A step receives the parser, positioned after its keyword, and the `SELECT`
built so far. A step reads the rows of the step before it, and ASQL folds the
steps into one `SELECT` for as long as SQL's order of evaluation gives those
rows. `writes` says which parts of the `SELECT` the step writes, and ASQL
closes the query so far into a stage (`WITH __tmp1 AS (...)`) first when one
of them cannot be merged past what the `SELECT` already has:

| `writes` | the step | is staged first when the `SELECT` has |
|---|---|---|
| `"where"` | filters the rows so far | `group`, `having`, `qualify`, `projection`, `distinct_on`, `limit`, `offset` |
| `"joins"` | joins a table, or unnests a column | `source`, `group`, `having`, `qualify`, `projection`, `distinct`, `limit`, `offset` |
| `"group"` | groups the rows so far | `group`, `having`, `qualify`, `projection`, `distinct`, `order`, `limit`, `offset` |
| `"window"` | computes a window function over the rows so far | `group`, `having`, `qualify`, `projection`, `distinct`, `limit`, `offset` |
| `"projection"` | sets the output columns, each from one row | `group`, `having`, `qualify`, `projection`, `distinct` |
| `"having"` | filters the groups of the `group by` it follows | `qualify`, `limit`, `offset` |
| `"qualify"` | filters on windows the `SELECT` already computes | `qualify`, `distinct`, `limit`, `offset` |
| `"distinct"` | drops duplicate rows | `limit`, `offset` |
| `"order"` | sorts | `order`, `limit`, `offset` |
| `"limit"` | keeps rows | `limit`, `offset` |
| `"offset"` | skips rows | `limit`, `offset` |
| `"source"` | pivots or samples the `FROM` in place | `source`, `joins`, `where`, `group`, `having`, `qualify`, `projection`, `distinct`, `order`, `limit`, `offset` |

The names in the last column are the clauses of the `SELECT` so far (`joins`,
`where`, `group`, `having`, `qualify`, `distinct`, `order`, `limit`,
`offset`), with `projection` for any column list but a bare `*`, `distinct_on`
for a `DISTINCT ON (...)` and `source` for a `FROM` that is pivoted, unpivoted
or sampled in place. A keep-one-per-group
step (`per ... first by`, `deduplicate`) is a `qualify`.

A stage has no order, so when the query so far was sorted, the query that
reads the stage is given the ordering again (`order by x limit 3 where y > 1`
is still in the order of `x`). It stays through the steps after it until one
that writes `"group"`, `"order"` or `"source"` (`staging.ENDS_ORDER`), which
takes its place. A step never sees that ordering: the parser only notes on
the `SELECT` which stage it reads in order, and the `ORDER BY` (with a column
added to the stage when the rows no longer have a key by its name) is written
once the whole query is parsed. A step that returns another `SELECT` keeps
the order when that `SELECT` reads the query it was given as its `FROM`
(`select * from (query) as w`), unless it is a `SELECT DISTINCT` whose
columns do not hold the key. One that reads the query some other way
(joined beside another table, or `distinct` without the key) is refused
with `ERR-ORDER-NOT-KEPT`, since the `order by` before it would be lost.
One that does not read the query at all (`select 1 as one`) returns rows
that have no order to keep.

The table is `asql.dialect.staging.STAGE_BEFORE`; ASQL's own steps are
registered with it. `writes=()` is for a step that writes none of these or
closes the stage itself (`p.close_stage`, `p.stage_for`).

A step that declares no `writes` is given a stage of its own after any
step but a join or a `where`: whatever it adds to the `SELECT`, it reads the
rows so far, and after a join it can still name a column by its table
(`top 5 by orders.amount`), which a stage has no name for. The one thing
such a step must not do undeclared is rewrite the `FROM` in place: that is
`writes=("source",)`. Two older flags narrow the rule. `reads_output=False` says the step completes the `SELECT` it
follows (it is still staged after an `order by` or a `distinct`), and
`after_limit=True` that it may follow a `limit` or `offset`. Prefer
`writes`.

A step's keyword is reserved where a step can start, and a table may still
have a column of that name. Two more arguments say where the word is the
step; ASQL's own steps use them (`rank by`, `stash as`, `sample 10`):

```python
from sqlglot.tokens import TokenType

from asql.core import followed_by

@mine.step("score", guard=followed_by("BY"))        # score by points
def score(p, query): ...

def a_number_follows(p):
    return p._next is not None and p._next.token_type == TokenType.NUMBER

@mine.step("tail", starts_with=a_number_follows)    # tail 5
def tail(p, query): ...
```

- `guard` is asked wherever the word appears: where it says no, the word is a
  name. With the guard above `order by score` and `select id, score` read the
  column.
- `starts_with` is asked only where a column is as likely as the step, which
  is after a paren-free function: `max tail` is `max(tail)`, and
  `max size tail 5` the step. It takes the words that follow the keyword
  (`starts_with=("AS",)`) or a check. Without it a step is taken to start
  with an operand: a name, a number, a string, a parenthesis.

Both checks get the parser standing on the keyword and must not consume
anything.

#### The parser a step receives

`p` is ASQL's parser, a subclass of sqlglot's. Its underscore methods
(`p._parse_number()`, `p._match_text_seq("BY")`, `p._curr`) are sqlglot's and
are not a stable API across sqlglot releases. The names without an underscore
are ASQL's own, and are what the built-in steps are written with:

| Name | What it does |
|---|---|
| `p.expect(parsed, what, after=)` | `parsed`, or `ERR-MISSING-EXPRESSION` at the parser's position when it is `None` |
| `p.expect_word(*words, after=)` | consume the words, or `ERR-MISSING-KEYWORD` |
| `p.unexpected(expected)` | `ERR-UNEXPECTED-TOKEN` for the current token |
| `p.raise_coded(diagnostic, token=None, **fields)` | stop with a diagnostic the plugin [declared](#errors-and-warnings), at a token (default: the current one) |
| `p.coded_error(diagnostic, token=None, **fields)` | the same error, returned and not raised |
| `p.setting(name, default=None)` | a setting as it stands at this point of the query |
| `p.close_stage(query, name=None)` | close the query so far into a CTE (`__tmpN`, or `name`) and return `select * from` it |
| `p.pivots_as_steps()` | a context manager: a table parsed inside it leaves a following `pivot` / `unpivot` to start a step |
| `p.stage_for(query, *writes)` | the query, closed into a stage first if a step that writes those parts cannot be merged into it; for a step that learns what it writes while parsing |
| `p.step_end(stop_at_join=False)` | the token index where this step's text ends: the next step, a closing parenthesis, or the end |
| `p.parse_step_expression()` | one expression, up to the end of the step; anything left over is an error |
| `p.parse_step_projections()` | a comma-separated list of expressions with aliases, up to the end of the step |
| `p.parse_within(end, parse)` | run `parse()` with the tokens cut off at index `end` |
| `p.aggregate_block()` | a context manager for parsing the items of an aggregate block; `p.in_aggregate_block` is true inside it |
| `p.word_starts_step(i)` | whether the step word at token `i` starts its step there (its `guard` and `starts_with`) |
| `p.starts_join_step(i)` | whether the operator at token `i` (`&`, `*`) opens a join step |
| `p.parenthesis_ends_step(i)` | whether the parenthesis opened at token `i` is the last thing in the step |
| `p.apply_star_column_override(projections, columns=None)` | `select *, upper(name) as name`: make the `*` leave out what the list redefines |
| `p.advance_past_count_star()` | consume the `*` of `#*` |

Without `expect`, a step that goes on with the `None` sqlglot returns for a
part that is not there fails later, with a message about the SQL:
`top five by amount` was `ERR-SYNTAX: SQL cannot be None`, and is now

```text
error[ERR-MISSING-EXPRESSION]: Expected a number after `top`
```

at `five`.

#### How a step is written back

A query is also printed: as ASQL text (`write="asql"`) and as the visual
editor's JSON (`write="visual_asql"`), which is read back into ASQL. A step's
registration says how, in one of three ways.

**A shape.** A step that is words and operands in a fixed order is described
once, and parsed, printed and kept in the JSON from that description. The
function is called with the operands by name and only builds the query:

```python
@mine.step("top", shape="<n:number> by <key:ordering>", reads_output=False)
def top(p, query, n, key):              # top 5 by -revenue, id
    return query.order_by(*key, copy=False).limit(n, copy=False)
```

```python
asql.transpile("from orders top 5 by -revenue", write="asql", plugins=[mine])
# ['from orders\ntop 5 by -revenue']
```

In the JSON it is a transform of its own, `{"type": "top", "n": "5", "key":
["revenue DESC"]}`. An operand is `<name:kind>`, and a part in `[...]` is
optional and starts with a word (`[as <name:name>]`). A missing word or
operand is `ERR-MISSING-KEYWORD` or `ERR-MISSING-EXPRESSION` at its place.

| Kind | Reads | Example |
|---|---|---|
| `expression` | one expression | `amount * 2` |
| `expressions` | expressions, each with an optional alias | `amount * 2 as double, tax` |
| `column` | a column | `region` |
| `columns` | columns | `region, city` |
| `ordered` | a sort key | `-revenue` |
| `ordering` | sort keys | `-revenue, id` |
| `number` | a number | `5` |
| `name` | a name | `band` |

**Hooks.** A step that a shape cannot describe writes itself from the query
as it stands:

```python
def days(where):
    return where.find(exp.Interval).this.name

@mine.step(
    "recent",                           # recent 7
    recognise=lambda stage, where: stage.written_as("where", "recent"),
    print=lambda stage, where, w: f"recent {days(where)}",
    json="recent",
    to_json=lambda stage, where, g: {"type": "recent", "days": days(where)},
    from_json=lambda transform, r: f"recent {transform['days']}",
)
def recent(p, query):
    n = p.expect(p._parse_number(), "a number of days", after="recent")
    cutoff = exp.Interval(this=exp.Literal.string(n.name), unit=exp.var("DAY"))
    since = exp.Sub(this=exp.CurrentDate(), expression=cutoff)
    return query.where(exp.column("created_at") >= since, copy=False)
```

| Argument | What it is |
|---|---|
| `print(stage, node, w)` | the step as ASQL: a line, a list of lines, or `None` to leave the node to the next step that may have written it. `w.sql(x)` prints an expression |
| `to_json(stage, node, g)` | the step as a transform (a dict), several, or `None`. Without it a step with `print` is a `{"type": "raw", "asql": ...}` transform holding the printed text |
| `json`, `from_json(transform, r)` | the transform type the step reads back, and the ASQL text for one. Give both or neither. `raw` is taken: it is the transform that holds ASQL text |
| `slot` | the part of a `SELECT` the step writes when nothing says which step wrote it (SQL read as ASQL): `where`, `group`, `having`, `expressions`, `distinct`, `qualify`, `order`, `limit`, `offset`, `joins`, `sample`, `pivots`. One step owns a slot; a second step for it needs `recognise`. Any other name (`"wherre"`) is refused when the step is registered |
| `recognise(stage, node)` | whether `node` is this step's. `stage.written_as(slot, keyword)` says that the parser recorded that step there, and no other |

`node` is what fills the slot (the `Where`, the `Limit`; the `Select` itself
for the projection), and `stage` is the `SELECT` being written:
`stage.get(slot)` is another part of it, and `stage.take(slot)` says this
step writes that part too, so that no other step does (`deduplicate` takes
the `qualify` and the ordering it built).

The parser records which step filled which part of the query, so a step is
written by its own registration without marking anything itself. That record
is all that tells `recent 7` from the `where` it expands to; SQL read as ASQL
has none, and there a step is found only through `slot` and `recognise`.

A hook writes a clause that is all its step's. `where amount > 1 recent 7`
is one `WHERE` that two steps wrote: `stage.written_as("where", "recent")`
is false for it, the hooks of `recent` are not asked, and `where`, which
owns the slot, writes the clause whole. So a hook need not check what else
its clause holds, and cannot drop it.

**Neither.** A step with no hook and no shape is written as the text it was
parsed from, and as a `raw` transform in the JSON. A step that closes the
stage before it (`p.close_stage(query)`) and writes into the next is written
where that stage ends, the two as one pipeline. All that holds while the
text says all the step did. Writing the query raises `ERR-STEP-NOT-WRITTEN`
when it does not:

- the step added to a clause another step wrote (`order by region` then a
  step that adds a sort key);
- a later step changed part of what it built, and not all of it;
- it came out of a `def`, or its operands call a `def` of the query: the
  text without the `def` names a function nobody has;
- it closed the stage before it, and something else in its `SELECT` is
  written ahead of it (a join).

Where a later step takes a clause over entirely (`newest x` then
`order by y`), that step writes the clause, both keys in it. A step that is
the whole body of a `def` your plugin carries
(`plugin.define("def fresh() = newest created_at")`) is written as the call,
`fresh()`: whoever reads the query back with the plugin has the `def`.

**What is written is read again.** A step is a function from a query to a
query, and no record lists every way it can change one: it may edit a
clause another step wrote on the node that is there, add a CTE, return
another `SELECT`. So a query a plugin's step ran for is parsed again after
it is written, as ASQL or as the JSON, and compared with the query itself.
When they differ, the text with your step is held to the same query
written once more with every plugin step as the clauses it built (your
`newest created_at` as `order by -created_at`): the two have to compile to
the same SQL. What the plain clauses say differently from the query
elsewhere is the same in both and does not count against you. If the two
differ, a step is the reason: `ERR-STEP-NOT-WRITTEN` if one with no `print`
hook ran, `ERR-STEP-PRINT-HOOK` otherwise (the hook wrote text that reads
as something else). If the step's text cannot be held to anything (what
your step built has no plain clauses that read, as a DISTINCT ON, or they
read as another query too), the error is `ERR-STEP-NOT-VERIFIED`: the text
could not be checked, which is not to say the hook is wrong; write the
query without the step, or keep it in SQL. Where the writer has no text
at all for what your step built (a `* REPLACE` in the visual JSON), its
own error is raised instead. A `print` hook that returns an
empty text raises `ERR-STEP-PRINT-HOOK` too; `None` is how it leaves a node
to another step.
A spelling never changes what the plain form of the query would have
meant: where the two differ, the plain clauses are written, or the query is
refused. (What the plain clauses themselves say differently, a `= NULL`
read as a null test, is written as it is, with or without your step.) An
exception your step or
hook raises while the text is read again is not a mismatch: it reaches you
as it is.

In `from_json`, read a transform's fields through the reader: `r.text(x)`
for ASQL text (a number is its digits), `r.items(x)` for a list, `r.node(x)`
for an object, `r.flag(x)` for a switch, beside `r.name`, `r.alias` and
`r.expression`. A value of another kind is then `ERR-JSON-WRONG-VALUE`,
which names the field by its path (`[0].transforms[1].n`) and says what was
found, where a plain `str(x)` would write Python's rendering of it into the
query. Say what a value is when the step cannot do without it
(`r.text(x, "a number of rows", needed=True)`, `r.name(x, "a column")`,
`r.expression(x, "a condition")`): an empty one is then refused too, where
`if x:` would leave the step out for a `0`. `r.nothing(x)` is true for a
field that is absent or empty text, and `raise r.wrong(x, "what is read
there")` refuses a value by a rule of your own. Text, numbers, lists and
objects know where they are in the JSON; `null`, `true` and `false` do not,
so check such a field before you read the next one, or say where it is
(`r.wrong(x, "...", at=r.place(transform, "n"))`). Only these are reported as
the JSON being wrong: any other exception `from_json` raises (a `KeyError`
from a bug in it) leaves as itself. A transform of a step with a `shape` is
checked for you, operand by operand.

### Operators

```python
@mine.operator("within range")
def within_range(left, right):          # amount within range [1, 9]
    low, high = right.expressions
    return exp.Between(this=left, low=low, high=high)

@mine.operator("absolute", position="prefix")
def absolute(operand):                  # absolute delta
    return exp.Abs(this=operand)
```

Infix operators bind at comparison precedence. When two spellings share a
first word, the longer one is tried first. An operator cannot start with a SQL
keyword (`is`, `in`, `not`, ...): the tokenizer claims those before an
operator can match, so registering one is refused. So is a word the
tokenizer does not read as one token (`like-ish` is `like`, `-`, `ish`):
write an operator's words in letters, digits and underscores.

### Passes

```python
@mine.rewrite(after=["alias_reuse"])
def default_limit(ast, ctx):
    if isinstance(ast, exp.Select) and not ast.args.get("limit"):
        return ast.limit(1000)

@mine.check(stage="parse")
def no_select_star(ast, ctx):
    ...  # raise ASQLCompilationError to reject the query
```

A pass takes the statement and the context and returns the statement, or
`None` to leave it unchanged.

- `stage="parse"` passes run while parsing, with no target dialect; SQL → ASQL
  and the visual editor see their effect.
- `stage="compile"` passes (the default) run in `asql.transpile()` and know
  the target as `ctx.target`. `targets=["bigquery"]` limits a pass to some
  targets and `skip_targets=` leaves some out, named as `write=` names them;
  a name that is no dialect (`"bigquerry"`) is refused when the pass is
  registered.
- `after=` and `before=` order a pass against others of its stage by name.
  The built-in names are in `asql/stdlib/passes.py`. A cycle, an unknown name
  or a pass of the other stage (every parse-stage pass runs before any
  compile-stage one) is an error when the plugins are loaded.

### Settings

```python
mine.setting("pct_scale", 100)
mine.setting("rounding", "half_up", choices=("half_up", "half_even"))
```

A declared setting is accepted as a keyword argument
(`asql.transpile(q, plugins=[mine], pct_scale=1)`), inline
(`SET pct_scale = 1;`) and under `compile:` in `asql.config.yaml`, and read
with `ctx.get("pct_scale")`. A setting with
`choices` accepts only those; one with `boolean=True` only true or false; one
whose default is a number takes a number, also when set inline.

A setting whose value is a mapping can give each entry a name of its own with
`entry_suffix=`:

```python
mine.setting("labels", {}, entry_suffix="_label")
# SET tax_label = 'VAT'      is the entry `tax` of `labels`
# compile: {tax_label: VAT}  in asql.config.yaml, the same
```

The value of an entry set this way is text. ASQL's own `count_alias_prefix`
is the entry `count` of `alias_prefixes` by the same declaration. A key is
the entry of one setting: the one whose suffix is the longest the key ends
with (beside a plugin's `_prefix`, `count_alias_prefix` is still ASQL's and
`tax_prefix` is the plugin's). A suffix another setting already has is
refused when the plugins are loaded.

Settings objects merged before the plugins are known
(`base.merge_with(override)`) keep what each was given, and read the later
over the earlier. A mapping read from a settings object is what the object
means: an entry given as a key of its own (`count_alias_prefix`) is in
`settings.alias_prefixes` as `count`. A key that only a plugin not loaded
yet could claim is not shown in that plugin's mapping until the plugin is
known. What is done to the mapping is done to the setting as it is at that
moment, and nothing more:

- `settings.alias_prefixes["sum"] = "s"` (or `update`, `setdefault`, `|=`)
  sets that entry. Every other entry keeps its value, whether a key or the
  mapping gave it.
- `del settings.alias_prefixes["count"]` (or `pop`, `popitem`, `clear`)
  removes the entry however it was given, by the mapping, by
  `count_alias_prefix`, or both: it then has the default. Nothing given
  earlier for it comes back.
- `settings.alias_prefixes = {...}` is the whole mapping: no entry is left
  from a key given before.

A `count_alias_prefix` removed in one of these ways is still given to a
plugin that turns out to claim the key for a setting of its own.

For any other rule, give a validator. It raises `ValueError` with the reason,
which the user sees whichever way the value was given; it may return the
value to keep in place of the one given. It runs once for each value given,
and not for the default:

```python
def month_number(value):
    if not 1 <= value <= 12:
        raise ValueError("must be a month number, 1 to 12")

mine.setting("fiscal_year_start", 1, validate=month_number)
# SET fiscal_year_start = 99
# error[ERR-SETTING-VALUE]: Invalid value for fiscal_year_start: '99' - must be a month number, 1 to 12
```

### Errors and warnings

A plugin declares what it can say about a query, then says it from a hook:

```python
no_limit = mine.diagnostic(
    "WARN-ACME-NO-LIMIT",
    title="Query has no limit",
    message="The query reads all of {table}",
    fix="Add `limit 1000` as the last step.",
    doc="Unbounded queries are slow on the Acme warehouse, which bills per row read.",
)
banned = mine.diagnostic(
    "ERR-ACME-BANNED-TABLE",
    title="Table is not for analysis",
    message="{table} holds raw events and may not be queried directly",
    fix="Query {table}_daily instead.",
    doc="Raw event tables are unbounded; the daily rollups are the supported source.",
)

@mine.check()
def house_rules(ast, ctx):
    for table in ast.find_all(exp.Table):
        if table.name == "events":
            raise ASQLCompilationError.from_code(banned, node=table, table=table.name)
    table = ast.find(exp.Table)
    if isinstance(ast, exp.Select) and table and not ast.args.get("limit"):
        ctx.warn(no_limit, node=table, table=table.name)
```

- The code's prefix is its level: `ERR-` stops the compile, `WARN-` is
  returned with the SQL by `asql.compile()`. A warning must have a `fix`.
- `message` and `fix` are templates over the keyword arguments the hook
  passes. `node` gives the position in the query, when the parser recorded one.
- A code is claimed like any other registration: two plugins declaring the
  same one is an error when they are loaded, and `ctx.warn` refuses a code
  that was not declared (the pass that tried is reported,
  `ERR-PLUGIN-HOOK-RAISED`).
- A user silences a warning with `SET ignore_diagnostics = 'WARN-ACME-NO-LIMIT'`.
  Errors cannot be silenced.
- `Plugin("acme", docs_url="https://acme.example/asql/{level}s#{code}")` gives
  every code a "Docs" link to your own page; without it there is no link.
- `asql.core.diagnostics.render_reference(registry.diagnostics.values(),
  "warning")` gives the Markdown reference for a registry's codes, which is
  how ASQL's own [errors](../reference/errors.md) and
  [warnings](../reference/warnings.md) pages are made.

Write the message for someone who sees nothing else: say what is wrong using
the names from the query, and put what to write in the fix.

#### When a hook misbehaves

Every hook is called through one check (`asql/core/checked.py`), so a
mistake in a plugin is reported as the plugin's and not as something wrong
with the query:

```text
error[ERR-PLUGIN-HOOK-RESULT]: The step `top` of the plugin `acme` returned a Column, not a query (a sqlglot SELECT or set operation)
error[ERR-PLUGIN-HOOK-RAISED]: The function `pct` of the plugin `acme` raised ZeroDivisionError: division by zero
```

What each hook returns:

| Hook | Returns | `None` |
|---|---|---|
| a function (`plugin.function`), an operator, a target's builder | a sqlglot expression | refused: a `return` was left out |
| a raw builder (`plugin.builder`) | a sqlglot expression | the function has no reading for these arguments: `ERR-ARGUMENTS-REFUSED`, about the query |
| a function's own parser (`plugin.function_parser`) | a sqlglot expression | sqlglot's protocol: nothing was parsed |
| a step | a query: the `SELECT` it was given, another, or a set operation | refused. A word that is not always the step says so with `guard=`, before the step is called |
| a pass | a query when it was given one (any expression for a statement that is not a query) | the statement stays as it is |
| a syntax layer around a parser method that returns an expression | a sqlglot expression | nothing was read there, as the method itself says it |
| a spelling | text | the node is left to the spelling registered before it, or printed the default way |

Anything else is `ERR-PLUGIN-HOOK-RESULT`, with the plugin, the hook and what
it returned.

An exception a hook raises is `ERR-PLUGIN-HOOK-RAISED`, with the original as
its `__cause__`, unless it is one a hook raises on purpose:

- an ASQL error (`asql.errors.ASQLError` and its subclasses: your own code
  from `ASQLCompilationError.from_code(...)`, `p.raise_coded(...)`, a plain
  `ASQLCompilationError("...")`), which is how a hook refuses a query and is
  raised as it is;
- a sqlglot error: a step that reads its operands with `p._parse_...` lets
  the `ParseError` for a malformed operand through, and it is reported as the
  query's (`ERR-SYNTAX`);
- `ValueError` from a setting's `validate`, which is how it refuses a value.

So a hook never needs a `try` of its own to keep an exception from looking
like a crash of the compiler, and should not catch what it cannot handle.

ASQL's own hooks (the plugins named `asql` and `asql.*`) are called the same
way, and a fault in one is not a plugin's: the exception is raised as it is,
and `asql compile` reports an internal error (exit status 70, with where to
report it). Do not name a plugin of yours `asql.<something>`.

### Saying what a hook adds: `doc=` and `example=`

Every registration takes a line of description and a query that uses it:

```python
@mine.function(example="from orders select pct(tax, total) as tax_share")
def pct(num, den):
    """Share of a total, in percent."""
    ...

@mine.step("top", example="from orders top 5 by total")
def top(p, query):
    """The first N rows by a key, largest first."""
    ...

@mine.syntax("_parse_unary", example="from t select total 50 percent as half")
def percent(p, parse_next):
    """`N percent` after a number: `50 percent` is 0.5."""
    ...

@mine.spelling(exp.Sqrt, doc="`SQRT(x)` is printed `root(x)`.")
def root(node, gen): ...

mine.setting(
    "fiscal_year_start",
    1,
    doc="The month the fiscal year starts in, 1 to 12.",
    example="SET fiscal_year_start = 7",
)
```

`doc=` defaults to the first line of the function's docstring; `example=` is
one query that compiles with the plugin loaded (for a setting, how it is
set). They are accepted by `function`, `builder`, `macro`, `function_parser`,
`step`, `operator`, `syntax`, `spelling` and `setting`, and are what
`Registry.describe()` returns for editors and what the generated guide is
written from:

```bash
asql skill --plugin mine_plugin:mine
```

prints the language guide with a section for the plugins loaded: a table of
their functions, steps and operators, the syntax layers and spellings that
say something about themselves, every setting with its default, and their
`def` blocks. An agent, or a person, writing queries against the plugin reads
that page; a hook with no `doc` is one they cannot know about. A syntax layer
most of all: `_parse_unary` says nothing about what a query may now write.

A step that is only another spelling of one already listed (a symbol for a
word, as `&` is for `join`) says `listed=False`: it parses as before, and
`Registry.describe()`, the generated guide and the visual editor's list of
steps leave it out. Nothing is read off a step's name: every other step is
listed, whatever its keyword.

```python
@mine.step("only", writes=("where",), doc="Keep the rows a condition holds for.")
def only(p, query): ...

mine.step("keep", writes=("where",), listed=False)(only)
```

A visual editor lists functions by group, with their arguments. A function
says where it goes with `category=` (`"date"`, `"string"`, `"math"`,
`"window"`, `"aggregate"`, ...; without one it is listed under "plugin"),
`label=` (the name shown; default: the name with spaces), `args=` (default:
the parameter names) and `returns=`; an operator takes `category=` too:

```python
@mine.function(category="math", returns="number")
def pct(num, den):
    """Share of a total, in percent."""
    return 100 * num / den
```

`asql.ui_schema.get_schema(registry)` is that listing for a registry with
plugins in it: these registrations, over SQL's own functions and operators.
The playground loads no plugins; its editor shows the standard language.

## The context

| Member | What it is |
|---|---|
| `ctx.get(name, default)` | A setting's value |
| `ctx.schema` | The schema passed to `transpile`, if any |
| `ctx.target` | The output dialect name; `None` in parse-stage hooks |
| `ctx.now()` | The current moment, typed per `relative_date_type` |
| `ctx.warn(definition, node=None, **fields)` | Report a declared warning |
| `ctx.state` | A dict shared by the passes of one statement |

## Testing a plugin

`asql.testing.check_plugin` runs example queries through the contracts ASQL
holds itself to:

```python
from asql.testing import check_plugin

def test_my_plugin():
    check_plugin(
        mine,
        [
            "from orders top 5 by amount",
            "from orders where amount within range [1, 9]",
        ],
    )
```

For each example it checks that the query compiles for every target (DuckDB,
PostgreSQL, Snowflake and BigQuery unless `targets=` says otherwise), that the
SQL parses as that target's SQL, that compiling twice gives the same SQL, and
that the query keeps its meaning through the visual editor's JSON and back. A
failure raises `PluginCheckError` naming each example and what went wrong.

## Conflicts

Two plugins, or a plugin and the standard library, cannot register the same
function name, step keyword, operator spelling, pass name or setting, nor
two settings the same `entry_suffix`. The
error names both owners and is raised when the plugins are loaded, not when a
query happens to hit the clash.

A registration that could never run is refused the same way, when it is made
or when the plugins are loaded: a target or a `slot` that does not exist, an
operator word that is not one token, a function named after a keyword, a pass
ordered against one of the other stage.

### Spellings

```python
@mine.spelling(exp.Sqrt)
def root(node, gen):
    return f"root({gen.sql(node, 'this')})"
```

A spelling says how a node type is printed wherever ASQL text is written:
SQL → ASQL, and the text the visual editor's JSON carries. Return `None` to
leave a node alone. Several spellings may be registered for one node type
(ASQL has its own for `exp.Paren`, `exp.DateTrunc` and the date parts): the
last registered is asked first, one that returns `None` leaves the node to
the one before it, and when none answers the node is printed the default
way. Function calls and word operators need none;
see [Round trips](#round-trips).

### Escape hatches

For grammar that is not a function, a step or a word operator:

```python
from sqlglot.tokens import TokenType

@mine.syntax("_parse_unary")
def percent(p, parse_next):             # 50 percent  →  50 / 100
    this = parse_next()
    if this is not None and p._match_text_seq("PERCENT"):
        return exp.Paren(this=exp.Div(this=this, expression=exp.Literal.number(100)))
    return this

mine.table("PRIMARY_PARSERS", TokenType.HASH, lambda p, token: ...)
```

`syntax` layers a function around one of the parser's methods; `parse_next`
continues to the layer below and finally to sqlglot's own method. `table`
sets one entry of a parser lookup table. ASQL's own token-shaped syntax
(`a ? b : c`, `7 days ago`, `#`, slices) is registered this way, in
`asql/stdlib/syntax.py`. Both name sqlglot internals, which are not stable
across sqlglot releases.

## Round trips

The framework records how each function call and word operator was written on
the expression it expands to, for every plugin's as for the built-in ones.
The visual editor JSON therefore shows `safe_divide(amount, tax)` and
`amount within range ARRAY(1, 9)` (its arguments print as SQL), not their
expansions. To read that JSON back,
and to have spellings apply in it, use the dialects with the same plugins:
`ASQL.with_plugins([...])` and `VisualASQL.with_plugins([...])`.

A plugin's step is written back by its registration: its `shape`, its
`print` / `to_json` / `from_json` hooks, or the text it was parsed from (see
[How a step is written back](#how-a-step-is-written-back)).
`json_to_asql(json, registry)` takes the registry whose steps read the
transforms: `ASQL.with_plugins([...]).REGISTRY`. `asql.transpile(query,
write=..., plugins=[...])` writes with the plugins whatever names the output:
`"asql"`, `"asql, equality=double"`, `ASQL`, `VisualASQL()`.
