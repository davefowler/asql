---
description: "ASQL date syntax: @ date literals, truncation with month(d), relative dates such as 7 days ago, and date arithmetic that compiles for every dialect."
---

# Dates & Time

Dates are fundamental to analytics. ASQL provides a clean, intuitive, and portable date syntax that compiles to the right SQL for any dialect.

## Date Literals

Use the `@` prefix for date literals:

```asql
from users
  where signup_date >= @2024-01-01

from orders
  where order_date between @2024-01-01 and @2024-12-31
```

This compiles to `DATE '2024-01-01'` in SQL.

For timestamps, include the time:

```asql
@2024-01-15T10:30:00
```

## Time Truncation Functions

Truncate dates to a specific unit:

| Function | Result | Example Output |
|----------|--------|----------------|
| `year(date)` | Truncate to year start | `2025-01-01` |
| `month(date)` | Truncate to month start | `2025-01-01` |
| `week(date)` | Truncate to week start | `2025-01-06` |
| `day(date)` | Truncate to day | `2025-01-15` |
| `hour(date)` | Truncate to hour | `2025-01-15 14:00:00` |
| `quarter(date)` | Truncate to quarter start | `2025-01-01` |

```asql-play
from orders
  group by month(created_at) (
    sum(amount) as revenue
  )
```

### Natural Language Alternatives

All of these are equivalent:

```asql
year(created_at)       -- function style
year created_at        -- space style
year_created_at        -- underscore style
year of created_at     -- "of" style
```

## Date Part Extraction

Extract specific parts (returns integers, not dates):

| Expression | Returns | Example |
|------------|---------|---------|
| `day of week date` | 0-6 (0 = Sunday) | 3 (Wednesday) |
| `day of month date` | 1-31 | 15 |
| `day of year date` | 1-366 | 45 |
| `week of year date` | 1-52 | 12 |
| `month of year date` | 1-12 | 6 |
| `quarter of year date` | 1-4 | 2 |

!!! note "Numbering follows the database"
    Extraction compiles to the database's own function, so numbering can differ by dialect: `week of year` is the ISO week (1-53) on PostgreSQL and DuckDB, but BigQuery's `EXTRACT(WEEK)` counts Sunday-start weeks from 0, and Snowflake's follows its `WEEK_OF_YEAR_POLICY` setting. `day of week` is the exception: it is 0 (Sunday) to 6 (Saturday) on every dialect, with an offset where the database's own function counts from 1 (BigQuery, MySQL), `strftime('%w', ...)` on SQLite, and `DAYOFWEEKISO(date) % 7` on Snowflake, whose `DAYOFWEEK` changes with the session's `WEEK_START` parameter. Use `week(date)` truncation when you need weeks that line up across dialects. There is no `year of ...` extraction form; use `extract(year from date)`.

Comparing a truncating unit function with a number, such as `year(created_at) = 2024`, is a compile error because it compares a date with an integer. Write `extract(year from created_at) = 2024` or filter on a date range.

```asql
-- Weekend orders
from orders
  where day of week order_date in (0, 6)

-- Sales by day of week
from sales
  group by day of week sale_date (
    sum(amount) as revenue
  )
```

### Truncation vs Extraction

- **Truncation** (`month(date)`): Returns a date, for time series
- **Extraction** (`month of year date`): Returns an integer, for "all Januaries"

```asql
month(created_at)           -- → 2025-01-01 (date)
month of year created_at    -- → 1 (integer)
```

## Date Arithmetic

Add or subtract from dates using clean inline syntax:

```asql
order_date + 7 days
order_date - 1 month
order_date + 2 weeks
created_at + 24 hours
```

Singular and plural both work:

```asql
order_date + 1 day    -- singular
order_date + 7 days   -- plural
```

This compiles to dialect-appropriate SQL:

```sql
-- PostgreSQL, Snowflake, Redshift
order_date + INTERVAL '7 DAY'

-- BigQuery, MySQL, DuckDB, Databricks, Trino
order_date + INTERVAL '7' DAY
```

## Date Difference

Calculate the difference between dates:

```asql
days(end_date - start_date)      -- Integer days
months(end_date - start_date)    -- Integer months
years(end_date - start_date)     -- Integer years
hours(end_date - start_date)     -- Integer hours
weeks(end_date - start_date)     -- Integer weeks
```

Alternative function syntax:

```asql
days_between(end_date, start_date)      -- the later date first
months_between(end_date, start_date)
```

Example:

```asql
from orders
  select
    days(shipped_date - order_date) as fulfillment_days,
    months(now() - customer_since) as customer_tenure_months
```

## Relative Dates

### Past Dates (`ago`)

```asql
from users
  where last_login >= 7 days ago

from orders
  where created_at >= 30 days ago
  where created_at >= 1 month ago
```

### Future Dates (`from now`)

```asql
from orders
  where estimated_delivery <= 3 days from now

from reminders
  where remind_at <= 1 hour from now
```

These compile to dialect-appropriate SQL using `CURRENT_TIMESTAMP` and intervals.

## Time Since/Until Functions

Calculate time elapsed since a date, or time remaining until a future date.

### Three Equivalent Syntaxes

All of these are equivalent:

```asql
-- Function call (recommended)
days_since(created_at)
months_until(due_date)

-- Space notation (natural language)
days since created_at
months until due_date

-- Underscore alias (compact)
days_since_created_at
months_until_due_date
```

### Available Functions

| Since (time elapsed) | Until (time remaining) |
|---------------------|------------------------|
| `days_since(col)` | `days_until(col)` |
| `weeks_since(col)` | `weeks_until(col)` |
| `months_since(col)` | `months_until(col)` |
| `years_since(col)` | `years_until(col)` |
| `hours_since(col)` | `hours_until(col)` |
| `minutes_since(col)` | `minutes_until(col)` |
| `seconds_since(col)` | `seconds_until(col)` |

### What they count

A date difference is the number of **whole units elapsed** from the earlier instant to the later one, and it is the same on DuckDB, PostgreSQL, Redshift, Snowflake, BigQuery, MySQL and SQLite. Any other target gets sqlglot's own date difference for that database, which is not held to this rule (SQL Server's and ClickHouse's count the unit boundaries crossed). `months_since(d)` for January 31, evaluated on February 1, is 0, not 1: a month has not passed. December 31 to January 1 is 0 years, and 36 hours is 1 day. A difference in the other direction is negative and truncates toward zero (36 hours back is -1 day).

- Seconds, minutes, hours, days and weeks come from the elapsed time: a day is 24 hours, a week is 7 days.
- A month is complete once the later instant reaches the earlier one's day of the month and time of day. January 31 to February 29 is 0 months; to March 1 it is 1.
- Quarters are whole months divided by 3, and years whole months divided by 12: February 29, 2024 to February 28, 2025 is 11 months, 3 quarters and 0 years.

`datediff(end, start, unit)` is the same count between any two values (`datediff(shipped_at, ordered_at, day)`); `days_since(x)` is `datediff(now(), x, day)`. Each database gets the SQL that produces this count, which is not always its own `DATEDIFF`: DuckDB's, Snowflake's and Redshift's count the unit boundaries crossed (December 31 to January 1 is 1 year there). A database's own spelling written in ASQL means the same thing: `date_diff('day', s, e)` is the whole days from `s` to `e`, not DuckDB's count of midnights. For the boundaries crossed, take the difference of the truncated values: `datediff(month(e), month(s), month)`.

The unit goes last (`datediff(e, s, day)`) or first (`datediff('day', s, e)`), as a word or a string; a string may be any spelling (`'days'`, `'dd'`), a word is the unit's name or its plural, in either place (an abbreviation is a string: `datediff(e, s, 'd')`; the bare word `d` is a column). A call with three arguments needs one. `quarter` is a whole unit like the others (whole months divided by 3); `decade`, `century`, `millennium` and the sub-second units are accepted and left to the database's own date difference. When both the first and the last argument name a unit (`datediff(day, a, quarter)`, with columns called `day` and `quarter`), the call is refused: write the unit as a string, or qualify the column (`t.day`).

Converting SQL to ASQL keeps the count of the database the SQL was written for. `asql.transpile(sql, read="snowflake", write="asql")` knows from each database's reference which of its functions count boundaries (the `DATEDIFF` of DuckDB, Snowflake, Redshift, SQL Server and ClickHouse, BigQuery's `DATE_DIFF` and `DATETIME_DIFF`, the two-argument `DATEDIFF` of MySQL and Databricks) and which count whole units (Databricks' three-argument `DATEDIFF`, BigQuery's `TIMESTAMP_DIFF`, MySQL's `TIMESTAMPDIFF`), and prints a boundary count as the difference of the truncated values. Weeks follow the source: SQL Server's start on Sunday (`week_sunday`), DuckDB's are the days crossed over seven. A function of a database it has no entry for (Trino's `date_diff`, for one) is refused with an error that gives both spellings, and so is a boundary count in weeks whose week start the SQL does not say (Snowflake, Redshift, ClickHouse).

A difference in months or years evaluates each value several times on most databases, so a subquery or a call that returns a new value each time (`random()`, `uuid()`, `clock_timestamp()`) is refused there with an error: compute it in an earlier step and take the difference of that column. Any other expression is repeated as written. Since each level multiplies the SQL, month or year differences inside one another's operands are refused past two deep, with the same advice.

Not guaranteed to be equal across databases: a remainder under one second, the session time zone a value with a zone (such as `now()`) is read in when the other side has none, and the integer type of the result.

### Examples

```asql
from users
  select
    name,
    days_since(last_login),           -- Function call
    months since signup_date,          -- Space notation
    years_since_birth_date as age      -- Underscore alias

from tasks
  where days_until(due_date) < 7
  -- or: where days until due_date < 7
  -- or: where days_until_due_date < 7
```

## Week Start Configuration

**Default**: ISO 8601 standard (Monday = day 1)

```asql
week(created_at)           -- Default: ISO (Monday start)
week_monday(created_at)    -- Explicit Monday start
week_sunday(created_at)    -- US-style Sunday start

day of week created_at     -- 0 = Sunday, 6 = Saturday (not affected by week start)
```

## Time Bucketing (Grouping)

Time bucketing is simply grouping by a time function:

```asql
from orders
  group by month(created_at) (
    sum(amount) as revenue
  )

from sessions
  group by week(start_time) (
    count(distinct user_id) as active_users
  )
```

## Timezone Handling

Use `::` syntax for timezone conversion:

```asql
-- Short timezone codes
created_at::PST
created_at::UTC
created_at::EST

-- Full IANA timezone names (quoted)
created_at::"America/Los_Angeles"
created_at::"Europe/London"

-- Chained with other operations
month(created_at::PST)
created_at::UTC + 7 days
```

A short code names its region's zone, daylight saving included: `PT`/`PST`/`PDT`
→ `America/Los_Angeles`, `MT`/`MST`/`MDT` → `America/Denver`, `CT`/`CST`/`CDT` →
`America/Chicago`, `ET`/`EST`/`EDT` → `America/New_York`, `UTC`/`GMT` → `UTC`.
Any other zone needs its quoted IANA name.

This compiles to each warehouse's conversion:

```sql
-- PostgreSQL, DuckDB
created_at AT TIME ZONE 'America/Los_Angeles'

-- BigQuery
TIMESTAMP(DATETIME(created_at, 'America/Los_Angeles'))

-- Snowflake, Redshift, Databricks
CONVERT_TIMEZONE('America/Los_Angeles', created_at)

-- MySQL (DATETIME values carry no zone, so they are read as UTC)
CONVERT_TZ(created_at, 'UTC', 'America/Los_Angeles')
```

## Quick Reference

| Operation | Syntax | Example |
|-----------|--------|---------|
| Date literal | `@YYYY-MM-DD` | `@2025-01-15` |
| Truncation | `unit(col)` | `month(created_at)` |
| Extraction | `unit of period col` | `day of week created_at` |
| Add/subtract | `date + N unit` | `order_date + 7 days` |
| Difference | `unit(date1 - date2)` | `days(end - start)` |
| Relative past | `N unit ago` | `7 days ago` |
| Relative future | `N unit from now` | `3 days from now` |
| Time since | `unit_since(col)` or `unit since col` | `days_since(created_at)` |
| Time until | `unit_until(col)` or `unit until col` | `days_until(due_date)` |
| Timezone | `col::TZ` | `created_at::PST` |

## Real-World Examples

### Daily Revenue for Last 30 Days

```asql-play
from orders
  where created_at >= 30 days ago
  group by day(created_at) (
    sum(amount) as revenue
  )
  order by day(created_at)
```

### Monthly User Signups

```asql-play
from users
  group by month(created_at) as month (
    # as signups
  )
  order by month
```

### Orders with Fulfillment Time

```asql
from orders
  where shipped_date is not null
  select
    id,
    order_date,
    shipped_date,
    days(shipped_date - order_date) as fulfillment_days
```

### Active Users Last Week

```asql-play
from users
  where last_login >= 7 days ago
  select name, email, days_since_last_login
```

## Next Steps

- **[Aggregations](aggregations.md)** — Grouping by date periods
- **[Guaranteed Groups](../concepts/guaranteed-groups.md)** — Gap-filling for time series
- **[Window Functions](window-functions.md)** — Prior/next for date comparisons
