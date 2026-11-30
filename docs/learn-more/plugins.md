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

## The hooks

| Hook | Adds | Example |
|---|---|---|
| `function`, `macro` | A name that expands to an expression | `pct(a, b)` |
| `step` | A pipeline keyword | `top 5 by revenue` |
| `operator` | Word syntax between or before operands | `x within range [1, 9]` |
| `rewrite`, `check` | A pass over the parsed query | add a default `limit` |
| `setting` | An option, settable with `SET` | `SET pct_scale = 1` |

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

`mine.macro(signature, body)` is the template form: the body is ASQL, and it
is what `def` uses.

### Steps

```python
@mine.step("top", reads_output=False)
def top(p, query):                      # top 5 by revenue
    n = p._parse_number()
    p._match_text_seq("BY")
    key = exp.Ordered(this=p._parse_column(), desc=True)
    return query.order_by(key, copy=False).limit(n, copy=False)
```

A step receives the parser, positioned after its keyword, and the `SELECT`
built so far. Two flags say how it is staged:

- `reads_output` (the default) means the step reads the previous step's rows
  as a table, the way `where` does. After a `group by` block the grouped query
  is closed into a CTE first. Set it to `False` for a step that completes the
  current `SELECT`, the way `order by` and `limit` do.
- `after_limit=True` lets the step attach to a `SELECT` that already has a
  `limit`.

Steps use sqlglot's parser methods directly, which are not a stable API across
sqlglot releases.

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
operator can match, so registering one is refused.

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
  targets.
- `after=` and `before=` order a pass against others by name. The built-in
  names are in `asql/stdlib/passes.py`. A cycle or an unknown name is an error
  when the plugins are loaded.

### Settings

```python
mine.setting("pct_scale", 100)
mine.setting("rounding", "half_up", choices=("half_up", "half_even"))
```

A declared setting is accepted as a keyword argument
(`asql.transpile(q, plugins=[mine], pct_scale=1)`) and inline
(`SET pct_scale = 1;`), validated against its choices or type, and read with
`ctx.get("pct_scale")`.

## The context

| Member | What it is |
|---|---|
| `ctx.get(name, default)` | A setting's value |
| `ctx.schema` | The schema passed to `transpile`, if any |
| `ctx.target` | The output dialect name; `None` in parse-stage hooks |
| `ctx.now()` | The current moment, typed per `relative_date_type` |
| `ctx.state` | A dict shared by the passes of one statement |

## Conflicts

Two plugins, or a plugin and the standard library, cannot register the same
function name, step keyword, operator spelling, pass name or setting. The
error names both owners and is raised when the plugins are loaded, not when a
query happens to hit the clash.

## Round trips

A function call made through `function`, `macro` or `def` is remembered on the
expression it expands to, so the visual editor JSON shows the call. A step or
operator from a plugin round-trips by meaning: the JSON shows what it expanded
to.
