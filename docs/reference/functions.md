---
description: "Every function ASQL adds to those of the target dialect, generated from the compiler, with other spellings and an explanation of each family."
---

# Functions Reference

Complete reference of ASQL built-in functions.

## Every Function

The functions ASQL adds to those of the target dialect, which all work as
well. This table is generated from the compiler's registry, so it is the list
the installed version has; the sections after it explain each family. "Also
written" gives other names for a function and its paren-free forms, where `x`
is the argument (see [Function Shorthand](../concepts/shorthand.md)).

<!-- asql:functions -->

## Aggregate Functions

### count

Count rows or non-null values.

```asql
count(*)                    -- Count all rows
count(column)               -- Count non-null values
count(distinct column)      -- Count distinct values
--                           -- Shorthand for count(*)
#(column)                   -- Shorthand for count(column)
```

### sum

Sum numeric values.

```asql
sum(amount)                 -- Sum of amount
sum_amount                  -- Shorthand, in a group by (same as above)
total(amount)               -- Alias for sum
total amount                -- Natural language style
```

### avg / average

Calculate average.

```asql
avg(price)                  -- Average price
average(price)              -- Alias
avg_price                   -- Shorthand, in a group by
average of price            -- Natural language
```

### min / minimum

Find minimum value.

```asql
min(date)                   -- Earliest date
minimum(amount)             -- Smallest amount
min_created_at              -- Shorthand, in a group by
```

### max / maximum

Find maximum value.

```asql
max(amount)                 -- Largest amount
maximum(amount)             -- Alias
max_created_at              -- Shorthand, in a group by
```

---

## Date Truncation Functions

Truncate dates to a specific precision.

### year

```asql
year(created_at)            -- Truncate to year start: 2025-01-01
year_created_at             -- Shorthand
year of created_at          -- Natural language
```

### month

```asql
month(created_at)           -- Truncate to month start: 2025-03-01
```

### week

```asql
week(created_at)            -- Truncate to week start (Monday)
week_monday(created_at)     -- Explicit Monday start
week_sunday(created_at)     -- Sunday start
```

### day

```asql
day(created_at)             -- Truncate to day: 2025-03-15
```

### hour

```asql
hour(created_at)            -- Truncate to hour: 2025-03-15 14:00:00
```

### quarter

```asql
quarter(created_at)         -- Truncate to quarter start
```

---

## Date Part Extraction

Extract specific parts from dates (returns integers).

### day of week

```asql
day of week created_at      -- 0-6 (0 = Sunday, 6 = Saturday)
day_of_week(created_at)     -- Function style
```

### day of month

```asql
day of month created_at     -- 1-31
day_of_month(created_at)
```

### day of year

```asql
day of year created_at      -- 1-366
day_of_year(created_at)
```

### week of year

```asql
week of year created_at     -- 1-52
week_of_year(created_at)
```

### month of year

```asql
month of year created_at    -- 1-12
month_of_year(created_at)
```

### quarter of year

```asql
quarter of year created_at  -- 1-4
quarter_of_year(created_at)
```

---

## Date Difference Functions

Calculate time between dates.

### days

```asql
days(end_date - start_date)     -- Integer days between
days_between(end, start)        -- Alternative syntax
```

### weeks

```asql
weeks(end_date - start_date)    -- Integer weeks between
weeks_between(end, start)
```

### months

```asql
months(end_date - start_date)   -- Integer months between
months_between(end, start)
```

### years

```asql
years(end_date - start_date)    -- Integer years between
years_between(end, start)
```

### hours

```asql
hours(end_date - start_date)    -- Integer hours between
```

---

## Time Since/Until Functions

Calculate time elapsed since a date, or time remaining until a future date.

They count the whole units elapsed, truncated toward zero, on DuckDB, PostgreSQL, Redshift, Snowflake, BigQuery, MySQL and SQLite: January 31 to February 1 is 0 months, 36 hours is 1 day. See [Dates](../syntax/dates.md) for the rule. `datediff(end, start, unit)` is the same count between two values.

### days_since / days_until

```asql
-- Three equivalent syntaxes:
days_since(created_at)          -- Function call (recommended)
days since created_at           -- Space notation
days_since_created_at           -- Underscore alias

days_until(due_date)            -- Time remaining
days until due_date
days_until_due_date
```

### weeks_since / weeks_until

```asql
weeks_since(signup_date)
weeks since signup_date
weeks_since_signup_date

weeks_until(deadline)
weeks until deadline
```

### months_since / months_until

```asql
months_since(last_login)
months since last_login

months_until(renewal_date)
months until renewal_date
```

### years_since / years_until

```asql
years_since(birth_date)         -- Calculate age
years since birth_date

years_until(contract_end)
```

### hours_since / hours_until

```asql
hours_since(event_time)
hours since event_time
```

### minutes_since / minutes_until

```asql
minutes_since(last_update)
minutes since last_update
```

### seconds_since / seconds_until

```asql
seconds_since(request_time)
seconds since request_time
```

---

## Window Functions

### prior

Access previous row value (LAG).

```asql
prior(revenue)              -- Previous row's revenue
prior(revenue, 3)           -- 3 rows back
```

### next

Access next row value (LEAD).

```asql
next(revenue)               -- Next row's revenue
next(revenue, 2)            -- 2 rows ahead
```

### running_sum

Cumulative sum from start.

```asql
running_sum(amount)         -- Cumulative total
running sum amount          -- Space style
```

### running_avg

Cumulative average from start.

```asql
running_avg(amount)         -- Average to date
```

### running_count

Cumulative count from start.

```asql
running_count(*)            -- Row number (effectively)
```

### rolling_avg

Moving average with window size.

```asql
rolling_avg(price, 7)       -- 7-day moving average
rolling_avg(price, 30)      -- 30-day moving average
```

### rolling_sum

Moving sum with window size.

```asql
rolling_sum(amount, 7)      -- 7-day rolling sum
```

### rolling_min

Moving minimum with window size.

```asql
rolling_min(price, 7)       -- 7-day rolling minimum
```

### rolling_max

Moving maximum with window size.

```asql
rolling_max(price, 7)       -- 7-day rolling maximum
```

### rolling_count

Moving count with window size.

```asql
rolling_count(events, 7)    -- 7-day rolling count
```

### first

Get first value with ordering.

```asql
first(order_id order by -order_date)    -- Latest order
first(order_id order by order_date)     -- Earliest order
```

### last

Get last value with ordering.

```asql
last(order_id order by order_date)      -- Latest order
```

### arg_max

Value where another column is maximum.

```asql
arg_max(order_id, order_date)           -- order_id at max order_date
```

### arg_min

Value where another column is minimum.

```asql
arg_min(order_id, order_date)           -- order_id at min order_date
```

### row_number

Standard SQL window function.

```asql
row_number() over (partition by customer_id order by -order_date)
```

### rank

Standard SQL window function.

```asql
rank() over (partition by department order by -salary)
```

### dense_rank

Standard SQL window function (no gaps).

```asql
dense_rank() over (partition by category order by -revenue)
```

---

## String Functions

### concat

Concatenate strings.

```asql
concat(first_name, " ", last_name)
```

### string_agg

Aggregate strings with separator.

```asql
string_agg(product_name, ", ")
```

### upper / lower

Change case.

```asql
upper(name)
lower(email)
```

### trim / ltrim / rtrim

Remove whitespace.

```asql
trim(input)
ltrim(input)
rtrim(input)
```

### length

String length.

```asql
length(name)
```

### substring

Extract substring.

```asql
substring(email, 1, 5)
email[1:5]                  -- Slice syntax
```

### replace

Replace text.

```asql
replace(text, "old", "new")
```

### slugify

Convert text to URL-safe slugs.

```asql
slugify(name)               -- "Hello World!" → "hello-world"
slugify(title) as slug      -- URL-friendly version
```

Converts to lowercase, replaces non-alphanumeric characters with hyphens, and trims leading/trailing hyphens.

---

## Null Handling Functions

### coalesce

Return first non-null value.

```asql
value ?? default            -- Operator form (preferred)
primary_email ?? secondary_email ?? "unknown"  -- Chained fallbacks

-- Function form (also accepted)
coalesce(primary_email, secondary_email, "unknown")
```

---

## Type Functions

### cast

Explicit type conversion.

```asql
value::INTEGER              -- Cast to integer
value::DATE                 -- Cast to date
value::TIMESTAMP            -- Cast to timestamp
try_cast(value as INTEGER)  -- Safe cast (NULL on failure)
```

---

## Binning Functions

### bucket

Discretize continuous values into labeled bins. Compiles to portable `CASE WHEN` expressions.

**Form 1: Explicit boundaries with labels**

```asql
bucket(score, [0, 60, 70, 80, 90, 100], ['F', 'D', 'C', 'B', 'A']) as grade
```

Creates bins:
- `[0, 60)` → 'F'
- `[60, 70)` → 'D'
- `[70, 80)` → 'C'
- `[80, 90)` → 'B'
- `[90, 100]` → 'A' (last bin includes upper bound)

**Form 2: Explicit boundaries with auto-labels**

```asql
bucket(amount, [0, 100, 500, 1000]) as tier
```

Auto-generates range labels: `'0-100'`, `'100-500'`, `'500-1000'`

**Form 3: Width-based bins**

```asql
bucket(value, start=0, end=100, width=10) as decile
```

Generates evenly-spaced bins: `'0-10'`, `'10-20'`, ..., `'90-100'`

#### Examples

```asql
-- Grade students by score
from students
  select name, score,
    bucket(score, [0, 60, 70, 80, 90, 100], ['F', 'D', 'C', 'B', 'A']) as grade

-- Segment customers by lifetime value
from customers
  select *,
    bucket(lifetime_value, [0, 100, 1000, 10000, 100000],
           ['bronze', 'silver', 'gold', 'platinum']) as tier

-- Age demographics with auto-labels
from users
  group by bucket(age, [0, 18, 30, 50, 65, 100]) (
    # as count
  )

-- Temperature ranges (supports negative values)
from readings
  select *,
    bucket(temp_celsius, [-40, -20, 0, 20, 40]) as temp_category

-- Percentile-style bins
from sales
  select *,
    bucket(amount, start=0, end=1000, width=100) as amount_bucket
```

#### Boundary Behavior

- **Left-inclusive**: Each bin includes its lower bound
- **Right-exclusive**: Each bin excludes its upper bound (except the last)
- **Last bin includes upper bound**: `[90, 100]` not `[90, 100)`
- **Out of range**: Values outside boundaries return `NULL`

---

## Gap-Filling Functions

### fill_forward

Propagate the last non-null value forward to fill gaps.

```asql
fill_forward(value)             -- Fill NULLs with previous value
```

Useful for time series where missing data should inherit the previous value.

```asql
from daily_prices
  order by date
  select date, fill_forward(price) as price
```

Compiles to: `LAST_VALUE(col) IGNORE NULLS OVER (ROWS UNBOUNDED PRECEDING)`

### fill_backward

Propagate the next non-null value backward to fill gaps.

```asql
fill_backward(value)            -- Fill NULLs with next value
```

```asql
from forecasts
  order by date
  select date, fill_backward(target) as target
```

Compiles to: `FIRST_VALUE(col) IGNORE NULLS OVER (ROWS CURRENT ROW TO UNBOUNDED FOLLOWING)`

PostgreSQL, MySQL and SQLite have no `IGNORE NULLS`; `fill_forward` and `fill_backward` are refused there (`ERR-TARGET-NO-FILL`). The same result takes two steps on those targets. A running count of the value, over the fill's own window, goes up by one at each value that is not NULL, so it numbers the runs of rows that take one value; each run's value is its maximum, over the fill's partition and that count.

`fill_forward(price) over (order by date)`:

```asql
from daily_prices
  extend count(price) over (order by date) as run
  select date, max(price) over (partition by run) as price
```

To fill backward, count over the ordering reversed: `desc` for each key, and `nulls first` where the fill has `nulls last` (and the other way round). To fill within groups, partition both windows alike. `fill_backward(price) over (partition by symbol order by date nulls last)`:

```asql
from daily_prices
  extend count(price) over (partition by symbol order by date desc nulls first) as run
  select symbol, date, max(price) over (partition by symbol, run) as price
```

---

## Special Functions

### key

Generate a deterministic surrogate key from one or more columns. Inspired by dbt_utils' `generate_surrogate_key`.

```asql
key(user_id, order_id) as order_key
key(source, record_id) as unique_id
```

The function:
- Concatenates column values with a separator
- Handles NULLs consistently (converts to empty string)
- Returns an MD5 hash of the concatenated values

```asql
-- Create stable keys for fact tables
from raw_events
  select *,
    key(user_id, event_type, timestamp) as event_key

-- Deduplicate by composite key
from staging_data
  group by key(source_system, record_id) (
    first(*)
  )
```

### guarantee *(Planned)*

> **Note:** `guarantee()` is a planned feature not yet implemented.

Specify explicit values for group by spine.

```asql
guarantee(status, ['pending', 'active', 'completed'])
```

---

## Function Aliases

| Natural Language | SQL Function |
|------------------|--------------|
| `total` | `SUM` |
| `average` | `AVG` |
| `maximum` | `MAX` |
| `minimum` | `MIN` |

## Auto-Generated Column Names

When functions are used without explicit `AS` aliases, ASQL automatically generates meaningful column names:

| Function | Auto-Alias |
|----------|-----------|
| `sum(amount)` | `sum_amount` |
| `avg(price)` | `avg_price` |
| `count(*)` / `#` | `num` |
| `month(created_at)` | `month_created_at` |
| `upper(name)` | `upper_name` |

See the [Auto-Aliasing Reference](auto-aliasing.md) for the complete mapping table and configuration.

## See Also

- **[Auto-Aliasing](auto-aliasing.md)** — Automatic column naming
- **[Operators Reference](operators.md)** — All operators
- **[Aggregations](../syntax/aggregations.md)** — Using aggregates
- **[Window Functions](../syntax/window-functions.md)** — Window function patterns
