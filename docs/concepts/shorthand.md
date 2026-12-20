---
description: "The ASQL rule that makes sum(amount), sum amount and sum_amount the same call, where it applies, and when a name is read as a column instead."
---

# Function Shorthand

ASQL provides flexible syntax for function calls where **underscores and spaces are interchangeable**. This makes queries more natural to write and read.

## The Core Principle

In a `group by`, all of these are equivalent:

```asql
sum(amount)           -- explicit function call
sum_amount            -- underscore shorthand
sum amount            -- space shorthand
sum of amount         -- "of" style
```

All produce a column named `sum_amount`.

One rule sets the underscore form apart: `sum_amount` is `sum(amount)` only in a grouped stage (a `group by ... ( ... )` block, or the `select` of a `group by`); in a `select` or `extend` with no `group by` it is the column named `sum_amount`. Tables have columns called `total_amount` and `min_price`, and a name is never turned into an aggregate where a column could be meant. The call and the spaced form are the aggregate anywhere. A key of the group is a column too: `group by status, total_amount (# as n)` groups by the column `total_amount` (with SQL's `group by all`, a name is a key unless a schema shows it is no column).

```asql
from orders group by region (sum_amount)   -- SUM(amount) AS sum_amount
from orders select sum amount              -- SUM(amount) AS sum_amount
from orders select total_amount            -- the column total_amount
```

## Where It Applies

### Natural-language aggregate calls

Spaces (and optional `of`) are normalized to function calls:

```asql
sum amount        -- → sum(amount)
sum of amount     -- → sum(amount)
avg price         -- → avg(price)
```

### Certain multi-word functions

Certain multi-word function names can be written with spaces and normalize to underscored function names:

```asql
day of week created_at     -- → day_of_week(created_at)
week of year created_at    -- → week_of_year(created_at)
string agg(name, ', ')     -- → string_agg(name, ', ')
```

### Date “since/until” patterns

```asql
days_since_created_at   -- → DATEDIFF('day', created_at, CURRENT_TIMESTAMP)
days_until_due_date     -- → DATEDIFF('day', CURRENT_TIMESTAMP, due_date)
```

## Ambiguity Resolution

In a grouped stage, if a schema is given and it lists a column whose name matches a function pattern, the **column takes precedence**:

```asql
-- If the table has a column "sum_revenue":
group by region (sum_revenue)                    -- the column, not sum(revenue)

-- To force function interpretation:
group by region (sum(revenue) as sum_revenue)
```

Outside a group no schema is needed to decide: the underscore form of an aggregate is a column there. With a schema that shows there is no such column while its base is one (`select sum_amount` over a table with `amount` and no `sum_amount`), ASQL refuses the query with [`ERR-SHORTHAND-OUTSIDE-GROUP`](../reference/errors.md#err-shorthand-outside-group) and says to write `sum(amount)`.

## Extended Patterns

### Time Since/Until

```asql
days_since_created_at     -- → days(now() - created_at)
months_since_signup_date  -- → months(now() - signup_date)
days_until_due_date       -- → days(due_date - now())
```

### Running/Rolling

```asql
running_sum_amount        -- → running_sum(amount)
rolling_avg_revenue       -- → rolling_avg(revenue)
```

## Usage in Different Contexts

| Context | Applies? | Example |
|---------|----------|---------|
| Aggregate blocks, and the `select` of a `group by` | ✅ Yes | `group by region (sum_amount)` |
| `select` / `extend` with no `group by` | Dates only | `select month_created_at`; `sum_amount` is a column |
| GROUP BY | ✅ Yes | `group by month_created_at` |
| ORDER BY | ✅ Yes | `order by -sum_amount` |
| WHERE conditions | ✅ Yes | `where days_since_created_at > 30` |
| Column references | ❌ No | `created_at` stays as-is |
| Table names | ❌ No | `user_accounts` stays as-is |
| String literals | ❌ No | `"hello_world"` stays as-is |

## Style Guide

### When to Use Shorthand

Good for readability:
```asql-play
from sales
  group by region (
    sum_amount,
    avg_price,
    # as transactions     -- Count shorthand
  )
```

### When to Be Explicit

Complex expressions:
```asql-play
from sales
  group by region (
    sum(amount * quantity) as revenue,   -- Expression needs parens
    avg(price / 100) as avg_cents        -- Expression needs parens
  )
```

Multiple arguments:
```asql
primary_email ?? secondary_email ?? "unknown"
```

## Real-World Examples

### Natural Aggregation

```asql-play
from orders
  group by customer_id (
    total amount as total_spent,
    average amount as avg_order,
    # as order_count
  )
```

### Time Series

```asql-play
from users
  group by month_created_at (
    # as signups
  )
  order by month_created_at
```

### Analytics Dashboard

```asql-play
from sales
  where sale_date >= @2024-01-01 and sale_date < @2025-01-01
  group by region (
    sum_revenue,
    avg_price,
    #(distinct customer_id) as unique_customers
  )
```

## Summary

| Pattern | Expansion |
|---------|-----------|
| `func_col` | `func(col) as func_col` |
| `func col` | `func(col) as func_col` |
| `func of col` | `func(col) as func_col` |
| `unit_since_col` | `unit(now() - col)` |
| `unit_until_col` | `unit(col - now())` |

The goal: write queries that read like natural language while maintaining precision.

## Auto-Aliasing

ASQL automatically generates meaningful column names when functions are used without explicit `AS` aliases. This eliminates SQL's unusable defaults like `count`, `f0_`, or `SUM(amount)`.

```asql
from orders
  group by customer_id (
    sum_amount,              -- → column: sum_amount
    avg_price,               -- → column: avg_price
    #                        -- → column: num
    month(created_at)        -- → column: month_created_at
  )
order by -sum_amount         -- Reference auto-aliased column directly!
```

### How It Works

| Function | Auto-Generated Alias |
|----------|---------------------|
| `sum(amount)` | `sum_amount` |
| `avg(price)` | `avg_price` |
| `count(*)` / `#` | `num` |
| `# users` (entity count, schema required) | `num_user_id` |
| `month(created_at)` | `month_created_at` |
| `upper(name)` | `upper_name` |

### Declarative Continuity

The shorthand syntax and auto-aliasing work together: when you write `sum_amount`, it expands to `sum(amount)`, and the result column is named `sum_amount`. You can reference it by the same name in `ORDER BY`, `WHERE`, or subsequent queries.

See the [Auto-Aliasing Reference](../reference/auto-aliasing.md) for the complete mapping table and configuration options.

## Next Steps

- **[Aggregations](../syntax/aggregations.md)** — Using shorthand in GROUP BY
- **[Dates & Time](../syntax/dates.md)** — Date function shorthand
- **[Convention Over Configuration](conventions.md)** — The philosophy behind these choices
