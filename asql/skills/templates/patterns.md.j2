# ASQL patterns

Worked examples of what takes more than one step. Each compiles as it stands.

## A window over grouped rows

`running_sum`, `rolling_avg`, `prior`, `next` and the like take their order
from the `order by` step before them, also when that step orders the result
of a `group by`. The rows come back in that order.

```asql
from sales
  group by month(created_at) as month (sum(amount) as revenue)
  order by month
  extend
    running_sum(revenue) as revenue_so_far,
    revenue - prior(revenue) as change
```

- They work in `extend` and in `select`. `select month, running_sum(revenue)
  as so_far` followed by `order by month` is the same query.
- `prior(x)` is NULL on the first row. `prior(x, 12)` looks 12 rows back.
- One series per group: `running_sum(revenue) over (partition by region)`
  keeps the query's ordering and adds the partition.
- A name that is also a function (`month`, `year`, `day`) is fine as a column
  name.

## A row for every period (`spine by`)

`group by month(d)` has no row for a month without data. `spine by` has one.

```asql
from deals
  where status = 'won'
    and closed_at >= @2025-01-01 and closed_at < @2025-07-01
  spine by month(closed_at) as month (
    # as deals,
    sum(amount) ?? 0 as amount
  )
```

- The range is what the `where` says about the date: here January to June
  2025, six rows, whatever the data holds. Without bounds on the date it runs
  from the first to the last date in the data, so an empty month at either
  end is missing.
- The other filters (`status = 'won'`) still apply; they do not remove the
  empty periods.
- In an empty period `#` is 0. `sum`, `avg`, `min` and `max` are NULL there:
  `?? 0` where a zero is wanted.
- To fill one key and not another: `group by spine(month(closed_at)), region
  ( ... )`.

## Rows to columns (`pivot`)

```asql
from sales
  pivot sum(amount) by channel values ('web', 'store')
  group by region
```

- One row per `group by` key and one column per listed value. The columns
  are named value, underscore, aggregate name: `web_sum_amount`,
  `store_sum_amount`; with `pivot # by ...` they are `web_num`, `store_num`.
- A value with no rows gives NULL (0 for `#`). Rename or default in a later
  step: `select region, web_sum_amount ?? 0 as web`.
- `pivot` may follow joins and filters. After a join, name the columns
  without their table, or `select` the ones you need first.
- The reverse is `unpivot q1, q2 into quarter, value`.
- Counting by condition without reshaping: `count_if(cond)`, or
  `sum(cond ? 1 : 0)`.

## Subqueries: rows with or without a match

A parenthesized pipeline is a query wherever SQL takes one.

```asql
from users
  where id in (from deals where amount > 1000 select owner_id)
```

```asql
from users
  where not exists (from deals where deals.owner_id = users.id)
```

- `in (...)` keeps a row once however many matches it has; a join would
  repeat it.
- `not in (...)` keeps nothing when the subquery returns a NULL. Filter the
  NULLs out (`where owner_id is not null`) or use `not exists`.
- A pipeline joins like a table when it has an alias:

```asql
from users
  &? (from deals group by owner_id (sum(amount) as won)) as d
    on d.owner_id = users.id
  select users.name, d.won ?? 0 as won
```

- Or name it first with `stash` and start again with `from`:

```asql
from deals
  group by owner_id (sum(amount) as won)
  stash as totals

from users
  &? totals on totals.owner_id = users.id
  select users.name, totals.won ?? 0 as won
```

## Set operations

```asql
from leads select email
union
from users select email
```

- `union` drops duplicate rows, `union all` keeps them. `intersect` keeps the
  rows both sides have; `except` the rows of the first that the second does
  not have.
- The sides are matched by column position. A trailing `order by` or `limit`
  applies to the combined rows; parenthesize a side to give it its own.
- `except` followed by column names is the other `except`: the step that
  drops columns.

## A cast that may fail

`value::int` stops the query at the first text that is not a number.
`try_cast(value as int)` gives NULL for it, and `# try_cast(value as int)`
counts the values that convert.

```asql
from user_settings
  select user_id, try_cast(value as int) ?? 0 as value
```

It compiles to `TRY_CAST` on DuckDB, Snowflake and Redshift and `SAFE_CAST`
on BigQuery. Postgres, MySQL and SQLite have no such cast: there it is
`ERR-TARGET-NO-TRY-CAST`, whose fix gives the test to write before a plain
cast.

## Sums across a one-to-many join (fan-out)

A project has many tasks and many expenses. Joined, each project row repeats
once per task and expense, and a plain SQL `SUM(projects.budget)` counts it
that many times.

```asql
from projects
  &? tasks on tasks.project_id = projects.id
  &? expenses on expenses.project_id = projects.id
  group by projects.team (
    sum(projects.budget) as budget,
    sum(tasks.hours) ?? 0 as hours,
    sum(expenses.cost) ?? 0 as spent
  )
```

- Compiled with a schema (`--schema`) whose relationships say that
  `tasks.project_id` and `expenses.project_id` point at `projects.id`, this
  is right as written: ASQL aggregates each many side per project before its
  join. The same schema lets the `on` be left out (`&? tasks`).
- When the query's shape rules that rewrite out, the compile stops with
  `ERR-FANOUT-UNPROTECTED` and says what to aggregate first.
- `#` counts joined rows and gets `WARN-FANOUT-COUNT-STAR`. Count a column of
  the table you mean: `# tasks.id`, `## projects.id`.
- Without a schema, or without the relationship in it, ASQL cannot know which
  side repeats and compiles the joins as written. Then aggregate each many
  side in its own parenthesized pipeline and join the results, as under
  Subqueries above.
