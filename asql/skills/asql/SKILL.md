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
SQL: expressions, `case`, `in`, `over (...)`, and every function of the target
dialect. A note like (postgres: `ERR-...`) marks what one target refuses.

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
- Later steps read a key by its own name (`customers.region` is `region`) or
  its `as` name. An aggregate without `as` gets one: `sum(amount)` is
  `sum_amount`, `#` is `num`.
- A parenthesized pipeline goes wherever SQL takes a query: `where id in (from
  refunds select order_id)`, `& (from ...) as t on ...`. A table takes an
  alias: `from staff as s`.

## Steps

| Step | What it does |
|---|---|
| `where` | Keep the rows where a condition holds; after `group by` it filters the grouped rows. |
| `select` | Choose the output columns; without it every column is kept. |
| `extend` | Add computed columns and keep the existing ones: `extend expr as name, ...`. |
| `group by` | Aggregate: `group by key, ... ( aggregate, ... )`; the keys are output columns already. |
| `spine` | `spine by key ( aggregate, ... )`: a `group by` that fills gaps, so every period in the range gets a row. |
| `order by` | Sort the rows; `-col` sorts descending. |
| `limit` | Keep the first N rows; a second `limit` keeps rows of those. |
| `join` | Inner join: `join t on condition`, or `& t on condition`; with a schema that relates the tables, `on` can be left out. |
| `left` | Left join, `left join t on ...` or `&? t on ...`: keeps unmatched left rows. |
| `per` | Within each group of rows: `per keys first by -col, -id` keeps one row per group (the second column breaks ties); `per keys number by col` (or `rank by`) numbers them. (postgres: `ERR-TARGET-STAR-NEEDS-SCHEMA`) |
| `pivot` | Rows to columns, one per listed value: `pivot aggregate by col values ('a', 'b')`, then `group by` the columns that stay as rows. (postgres: `ERR-TARGET-NO-PIVOT`) |
| `stash` | `stash as name`: name the query so far as a CTE, to read it again later. |

Each with an example in `asql skill steps`: `distinct`, `except`, `rename`, `replace`, `having`, `qualify`, `offset`, `sample`, `right`, `full`, `cross`, `deduplicate`, `number`, `rank`, `dense`, `unpivot`, `explode`, `recurse`.

## Expressions

- `#` is `count(*)`, `# x` is `count(x)`, `## x` is `count(distinct x)`.
- `-col` in `order by`, `first by`, `rank by` means descending.
- Relative dates: `7 days ago`, `2 weeks from now`. A date literal: `@2025-01-31`.
- `cond ? a : b` and `when cond then a otherwise b` are CASE; `a ?? b` is
  COALESCE; `x::int` casts; `try_cast(x as int)` is NULL where `x` does not
  convert (an error on Postgres, MySQL and SQLite, which have no such cast).
- Both `'text'` and `"text"` are strings. Double quotes do not quote a name.
- Text tests (`matches` takes a regular expression; a leading `i` ignores
  case): `a contains b`, `a ends with b`, `a icontains b`, `a iends with b`, `a istarts with b`, `a matches b`, `a starts with b`.
- A number from a date: `day of month a`, `day of week a`, `day of year a`, `month of year a`, `quarter of year a`, `week of year a`.

## Functions

A one-argument ASQL function may be written without parentheses:
`sum(amount)` and `sum amount` are the same, and so is `sum_amount` in a
`group by`. In a `select` with no `group by`, `sum_amount` is the column of
that name. Write the call form; expect the others in queries you read.

What ASQL adds to the target's own functions (`asql skill functions`):

- Truncate a date to a period (gives a date): `year`, `quarter`, `month`, `week`, `day`, `hour`.
- Elapsed time, as a number: `days_since`, `days_until`, and the same for
  weeks, months, years, hours, minutes and seconds.
- Over ordered rows: `running_sum`, `running_avg`, `running_count`,
  `rolling_sum`, `rolling_avg` `(col, N)`, `prior`, `next`, `fill_forward`, `fill_backward`.
  They follow the `order by` step before them, which also orders the result.
- Pick a value by another column's order: `first(x order by k)`,
  `last(x order by k)`, `arg_max`, `arg_min` `(x, k)`.
- `uniq`, `bucket`, `key`, `slugify`, `now`.

## How to

Each with a worked example in `asql skill patterns`.

- Running total or change between periods: `group by month(d) as month
  (sum(x) as total)`, then `order by month`, then `extend running_sum(total)
  as so_far, total - prior(total) as change`.
- A row for every period, empty ones too: `spine by` in place of `group by`.
  The `where` bounds on the date set the range (without them: the first to
  the last date in the data). In an empty period `#` is 0 and every other
  aggregate is NULL: write `sum(x) ?? 0`.
- Rows to columns: `pivot sum(x) by col values ('a', 'b')`, then `group by`
  the columns to keep as rows.
- Rows with no match, or some match, in another table: `where not exists
  (from t where t.key = s.id)`, `where exists (...)`. `id not in (from t select
  key)` keeps no row once a `key` is NULL.
- Stack or subtract results: `union`, `union all`, `intersect`, `except`
  between two pipelines.
- Sums across a one-to-many join (fan-out): given a schema with the
  relationship, join and aggregate; ASQL aggregates each many side before
  its join, so no row counts twice, or stops with `ERR-FANOUT-UNPROTECTED`.
  Count a column (`# t.id`), not `#`.

## Definitions

```asql
def safe_divide(a, b) = a / nullif(b, 0)
def paid() = where status = 'paid'

from orders
  paid()
  group by region (sum(amount) as revenue, sum(cost) as cost)
  extend safe_divide(cost, revenue) as cost_rate
```

`def` lines come first and expand at compile time, on every dialect. The body
is an expression, one or more steps (called as a step, like `paid()`), or a
parenthesized pipeline (called as a source: `from big_orders(500)`).

## Compile and check

```text
asql check query.asql --to postgres      prints ok, or the error (exit 1)
asql compile query.asql --to postgres    prints the SQL
echo "from users limit 5" | asql compile - --to duckdb
```

`--schema schema.yml` gives the tables, columns and relationships (needed to
join without `on`). `--plugin NAME` loads definitions. `--json` prints one
object: `ok`, `diagnostics`, `sql`, `error`. Exit 1: the query is wrong; 2:
the command or a file is; 70: ASQL is. Run `asql check` on every query before
you show it.

```text
error[ERR-FANOUT-UNPROTECTED]: what is wrong, with the names from the query
  Fix: what to write instead
  At: line 3, column 31
```

`error[...]` means no SQL was produced; `warning[...]` comes with the SQL. Do
what the `Fix:` line says, then check again. `asql skill diagnostics` lists
every code.
