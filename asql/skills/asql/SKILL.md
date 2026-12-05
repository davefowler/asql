---
name: asql
description: >
  Write, fix or explain ASQL (Analytic SQL): SQL written as a FROM-first
  pipeline, which the `asql` command compiles to DuckDB, Postgres, BigQuery,
  Snowflake and other dialects. Read this before writing or editing any ASQL.
---
# ASQL

ASQL is SQL in pipeline order: `from` a table, then one step after another,
each reading the rows the step before it produced. `asql compile` turns it into
SQL for the target warehouse. What this page does not list is written as in
SQL: expressions, `case`, `in`, `over (...)`, subqueries, and every function
of the target dialect. A note like (postgres: `ERR-...`) marks what one
target refuses, and with which error.

## Shape

```asql
from orders
  where status = 'paid' and created_at > 90 days ago
  & customers on orders.customer_id = customers.id
  group by customers.region, month(orders.created_at) as month (
    sum(orders.amount) as revenue,
    # as orders
  )
  where revenue > 1000
  order by -revenue
  limit 20
```

- Steps can repeat, in any order; several `where` steps combine with AND.
- A step after `group by` reads the grouped rows: the second `where` above
  filters on `revenue`, with no HAVING and no subquery.
- Grouped aggregates go in the parentheses after the `group by` keys, not in
  `select`. A total over all rows is `select sum(amount) as total`.
- An aggregate without `as` gets a name: `sum(amount)` is `sum_amount`, `#` is
  `num`. Later steps use that name.

## Steps

| Step | What it does |
|---|---|
| `where` | Keep the rows where a condition holds; after `group by` it filters the grouped rows. |
| `select` | Choose the output columns; without it every column is kept. |
| `extend` | Add computed columns and keep the existing ones: `extend expr as name, ...`. |
| `except` | Drop the named columns and keep the rest. (postgres: `ERR-TARGET-STAR-NEEDS-SCHEMA`) |
| `rename` | Rename columns and keep the rest: `rename old as new, ...`. (postgres: `ERR-TARGET-STAR-NEEDS-SCHEMA`) |
| `replace` | Recompute a column in place and keep the rest: `replace col with expr, ...`. (postgres: `ERR-TARGET-STAR-NEEDS-SCHEMA`) |
| `distinct` | Drop duplicate rows. |
| `group by` | Aggregate: `group by key, ... ( aggregate, ... )`; the keys are output columns already. |
| `having` | Filter the groups of the `group by` it follows (a `where` there does the same). |
| `spine` | `spine by key ( aggregate, ... )`: a `group by` that fills gaps, so every period in the range gets a row. |
| `order by` | Sort the rows; `-col` sorts descending. |
| `limit` | Keep the first N rows. |
| `offset` | Skip the first N rows. |
| `sample` | Random rows: `sample 100` for a count, `sample 10%` for a share. |
| `join` | Inner join: `join t on condition`, or `& t on condition`; with a schema that relates the tables, `on` can be left out. |
| `left` | Left join, `left join t on ...` or `&? t on ...`: keeps unmatched left rows. |
| `right` | Right join, `right join t on ...` or `?& t on ...`: keeps unmatched right rows. |
| `full` | Full outer join, `full join t on ...` or `?&? t on ...`: keeps unmatched rows of both sides. |
| `cross` | Cross join, every pairing of rows: `cross join t`, or `* t`. |
| `per` | Within each group of rows: `per keys first by -col` keeps one row per group; `per keys number by col` (or `rank by`) numbers them. |
| `deduplicate` | Keep one row per key, the first by the ordering: `deduplicate by keys order by -col`. |
| `number` | Add a row number in the given order: `number by -col [as name]`. |
| `rank` | Add a rank, ties sharing a rank and leaving gaps: `rank by -col [as name]`. |
| `dense` | Add a rank with no gaps after ties: `dense rank by -col [as name]`. |
| `qualify` | Filter on the result of a window function. |
| `explode` | One row per element of an array column: `explode tags as tag`. |
| `stash` | `stash as name`: name the query so far as a CTE, to read it again later. |
| `recurse` | Walk a hierarchy down from the rows so far: `recurse(parent_key [, max_depth])`; adds a `_level` column. |

## Expressions

- `#` is `count(*)`, `# col` is `count(col)`, `## col` is `count(distinct col)`.
- `-col` in `order by`, `first by`, `rank by` means descending.
- Relative dates: `7 days ago`, `2 weeks from now`. A date literal: `@2025-01-31`.
- `cond ? a : b` and `when cond then a otherwise b` are CASE; `a ?? b` is
  COALESCE; `x::int` casts.
- Both `'text'` and `"text"` are strings. Double quotes do not quote a name.

| Operator | What it does |
|---|---|
| `a contains b` | The text contains the value (`LIKE '%value%'`). |
| `a ends with b` | The text ends with the value (`LIKE '%value'`). |
| `a icontains b` | `contains`, ignoring case. |
| `a iends with b` | `ends with`, ignoring case. |
| `a istarts with b` | `starts with`, ignoring case. |
| `a matches b` | The text matches a regular expression (not a LIKE pattern). |
| `a starts with b` | The text starts with the value (`LIKE 'value%'`). |
| `day of month a` | Day of month of a date, as a number. |
| `day of week a` | Day of week of a date, as a number. |
| `day of year a` | Day of year of a date, as a number. |
| `month of year a` | Month of year of a date, as a number. |
| `quarter of year a` | Quarter of year of a date, as a number. |
| `week of year a` | Week of year of a date, as a number. |

## Functions

The shorthand rule: a one-argument ASQL function may be written without
parentheses, the name joined to its argument by a space or an underscore.
`sum(amount)`, `sum amount` and `sum_amount` are the same; so are
`days_since(created_at)`, `days since created_at` and `days_since_created_at`.
Write the call form; expect the others in queries you read.

What ASQL adds to the target's own functions:

- Truncate a date to a period (gives a date): `year`, `quarter`, `month`, `week`, `day`, `hour`.
  `month of year d` and the other `... of ...` operators above give a number.
- Elapsed time, as a number: `days_since`, `days_until`, and the same for
  weeks, months, years, hours, minutes and seconds.
- Over ordered rows (put `order by` first): `running_sum`, `running_avg`, `running_count`,
  `rolling_sum`, `rolling_avg` `(col, N)`, `prior`, `next`, `fill_forward`, `fill_backward`.
- Pick a value by another column's order: `first(x order by k)`,
  `last(x order by k)`, `arg_max`, `arg_min` `(x, k)`.
- `uniq`, `bucket`, `key`, `slugify`, `now`.

Every function with an example: `asql skill functions`.

## Definitions

```asql
def safe_divide(a, b) = a / nullif(b, 0)
def paid() = where status = 'paid'

from orders
  paid()
  group by region (sum(amount) as revenue, sum(cost) as cost)
  extend safe_divide(cost, revenue) as cost_rate
```

`def` lines come first in the query. A definition expands at compile time, so
it works on every dialect and creates nothing in the warehouse.
The body is an expression, one or more steps (called as a step, like `paid()`),
or a parenthesized pipeline (called as a source: `from big_orders(500)`).

## Compile and check

```text
asql check query.asql --to postgres      prints ok, or the error (exit 1)
asql compile query.asql --to postgres    prints the SQL
echo "from users limit 5" | asql compile - --to duckdb
```

`--schema schema.yml` gives the tables, columns and relationships (needed to
join without `on`). `--plugin NAME` loads definitions. `--json` always prints
one object, a bad option included: `ok`, `diagnostics`, `sql` (`compile`
only), `error` on failure. Exit 1: the query is wrong; 2: the command or
a file is; 70: ASQL is. Run `asql check` on every query before you show it.

## Reading a diagnostic

```text
error[ERR-FANOUT-UNPROTECTED]: what is wrong, with the names from the query
  Fix: what to write instead
  At: line 3, column 31
  Docs: a link to the reference
```

`error[...]` means no SQL was produced; `warning[...]` comes with the SQL. Do
what the `Fix:` line says, then run `asql check` again. `asql skill
diagnostics` lists every code. A few errors have no code and are one plain
line.
