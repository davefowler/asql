# ASQL steps

Every pipeline step. A step reads the rows the step before it produced; steps
repeat, in any order. A note like (postgres: `ERR-...`) marks an example one
target refuses, with the error.

## Rows

| Step | What it does | Example |
|---|---|---|
| `where` | Keep the rows where a condition holds; after `group by` it filters the grouped rows. | `from users where status = 'active' where age >= 18` |
| `distinct` | Drop duplicate rows. | `from events select user_id, event_type distinct` |
| `order by` | Sort the rows; `-col` sorts descending. | `from orders order by -amount, created_at` |
| `limit` | Keep the first N rows; a second `limit` keeps rows of those. | `from orders order by -amount limit 10` |
| `offset` | Skip the first N rows. | `from orders order by id limit 10 offset 20` |
| `sample` | Random rows: `sample 100` for a count, `sample 10%` for a share. | `from events sample 100` |
| `qualify` | Filter on the result of a window function. (postgres: `ERR-TARGET-STAR-NEEDS-SCHEMA`) | `from orders select *, row_number() over (partition by customer_id order by -created_at) as nth qualify nth = 1` |

## Columns

| Step | What it does | Example |
|---|---|---|
| `select` | Choose the output columns; without it every column is kept. | `from users select name, email` |
| `extend` | Add computed columns and keep the existing ones: `extend expr as name, ...`. | `from orders extend amount * 1.1 as amount_with_tax` |
| `except` | Drop the named columns and keep the rest. (postgres: `ERR-TARGET-STAR-NEEDS-SCHEMA`) | `from users except password_hash, internal_notes` |
| `rename` | Rename columns and keep the rest: `rename old as new, ...`. (postgres: `ERR-TARGET-STAR-NEEDS-SCHEMA`) | `from users rename id as user_id, name as full_name` |
| `replace` | Recompute a column in place and keep the rest: `replace col with expr, ...`. (postgres: `ERR-TARGET-STAR-NEEDS-SCHEMA`) | `from users replace email with lower(email)` |

## Grouping and reshaping

| Step | What it does | Example |
|---|---|---|
| `group by` | Aggregate: `group by key, ... ( aggregate, ... )`; the keys are output columns already. | `from orders group by region (sum(amount) as revenue, # as orders)` |
| `having` | Filter the groups of the `group by` it follows (a `where` there does the same). | `from orders group by region (sum(amount) as revenue) having revenue > 1000` |
| `spine` | `spine by key ( aggregate, ... )`: a `group by` that fills gaps, so every period in the range gets a row. | `from orders spine by month(created_at) (sum(amount) as revenue)` |
| `pivot` | Rows to columns, one per listed value: `pivot aggregate by col values ('a', 'b')`, then `group by` the columns that stay as rows. (postgres: `ERR-TARGET-UNSUPPORTED`) | `from sales pivot sum(amount) by channel values ('web', 'store') group by region` |
| `unpivot` | Columns to rows: `unpivot jan, feb into month, amount`. (postgres: `ERR-TARGET-UNSUPPORTED`) | `from quarterly_metrics unpivot q1, q2, q3, q4 into quarter, value` |
| `explode` | One row per element of an array column: `explode tags as tag`. | `from posts explode tags as tag` |

## Joins

| Step | What it does | Example |
|---|---|---|
| `join` | Inner join: `join t on condition`, or `& t on condition`; with a schema that relates the tables, `on` can be left out. | `from orders join customers on orders.customer_id = customers.id` |
| `left` | Left join, `left join t on ...` or `&? t on ...`: keeps unmatched left rows. | `from orders left join customers on orders.customer_id = customers.id` |
| `right` | Right join, `right join t on ...` or `?& t on ...`: keeps unmatched right rows. | `from orders right join customers on orders.customer_id = customers.id` |
| `full` | Full outer join, `full join t on ...` or `?&? t on ...`: keeps unmatched rows of both sides. | `from orders full join customers on orders.customer_id = customers.id` |
| `cross` | Cross join, every pairing of rows: `cross join t`, or `* t`. | `from users cross join products` |

## Ranking within groups

The ordering takes several columns and `desc`: `first by -created_at, -id`.

| Step | What it does | Example |
|---|---|---|
| `per` | Within each group of rows: `per keys first by -col, -id` keeps one row per group (the second column breaks ties); `per keys number by col` (or `rank by`) numbers them. (postgres: `ERR-TARGET-STAR-NEEDS-SCHEMA`) | `from orders per customer_id first by -created_at` |
| `deduplicate` | Keep one row per key, the first by the ordering: `deduplicate by keys order by -col`. (postgres: `ERR-TARGET-STAR-NEEDS-SCHEMA`) | `from events deduplicate by user_id, event_type order by -created_at` |
| `number` | Add a row number in the given order: `number by -col [as name]`. | `from orders number by -amount as position` |
| `rank` | Add a rank, ties sharing a rank and leaving gaps: `rank by -col [as name]`. | `from orders rank by -amount as amount_rank` |
| `dense` | Add a rank with no gaps after ties: `dense rank by -col [as name]`. | `from orders dense rank by -amount as amount_rank` |

## Naming and recursion

| Step | What it does | Example |
|---|---|---|
| `stash` | `stash as name`: name the query so far as a CTE, to read it again later. | `from users where is_active stash as active_users group by country (# as users)` |
| `recurse` | Walk a hierarchy down from the rows so far: `recurse(parent_key [, max_depth])`; adds a `_level` column. | `from employees where id = 1 recurse(manager_id)` |
