# ASQL Implementation Status

**Last Updated**: December 2024
**Test Status**: ✅ 434 tests passing
**Implementation Phase**: Core Complete

## ✅ Fully Implemented Features

### Core Pipeline Operators
- **FROM** - Query source specification
- **SELECT** - Column selection and expressions
- **WHERE** - Row filtering with all operators
- **GROUP BY** - Aggregation with block syntax `group by col ( aggregations )`
- **ORDER BY / SORT** - Sorting with `-` prefix for descending
- **LIMIT / TAKE** - Row limiting
- **JOIN** - Inner, left, right, outer joins with `on` conditions

### Expressions & Operators
- **Comparison**: `=` (preferred), `==` (also works), `!=`, `<>`, `<`, `>`, `<=`, `>=`
- **NULL checks**: `is null`, `is not null`
- **Logical**: `and`, `or`, `not`
- **Membership**: `in`, `not in`
- **Arithmetic**: `+`, `-`, `*`, `/`, `%`
- **COALESCE**: `??` operator (`name ?? "Unknown"`)
- **Type casting**: `::` operator (`created_at::DATE`)

### Aggregation Functions
- `#` shorthand for `COUNT(*)`
- `sum()`, `avg()`, `count()`, `min()`, `max()`
- Natural language: `total`, `average` as aliases

### Date & Time Functions
- **Date literals**: `@2024-01-01`
- **Relative dates**: `7 days ago`, `3 months from now`
- **Date arithmetic**: `order_date + 7 days`
- **Date truncation**: `year()`, `month()`, `week()`, `day()`, `hour()`, `quarter()`
- **Date extraction**: `day_of_week()`, `week_of_year()`, `month_of_year()`
- **Time since/until**: `days_since_created_at`, `months_until_due_date`
- **Date spine**: `date_spine(start, end, grain)` for generating date sequences

### Window Functions
- **per command**: `per customer_id first by -order_date` (deduplication)
- **Ranking**: `per group rank by col`, `per group dense rank by col`
- **Row numbering**: `per group number by col`, `number by col`
- **QUALIFY**: Filter window function results
- **DISTINCT ON**: PostgreSQL-style deduplication
- **prior() / next()**: `LAG`/`LEAD` simplified
- **Running aggregates**: `running_sum()`, `running_avg()`, `running_count()`
- **Rolling aggregates**: `rolling_sum(col, n)`, `rolling_avg(col, n)`
- **first() / last()**: `first(col order by x)`
- **arg_max() / arg_min()**: ClickHouse-style aggregates

### CTEs
- **stash as**: `... stash as cte_name` for mid-pipeline CTEs

### Compile Settings
- **SET**: `SET dialect = 'postgres'`, `SET week_start = 'sunday'`, etc.
- **Fanout protection**: on by default; rewrites supported aggregating joins (grouped or not) when schema metadata is available — pre-aggregates many-side tables, collapses join-as-filter many sides to `SELECT DISTINCT <fk>`, and re-aggregates reverse-direction (`FROM many JOIN one`) selects through an inner `GROUP BY` join-key stage; a provable fan-out it cannot rewrite, next to an aggregate it would inflate, is a compilation error

### Utility Functions
- **safe_divide()**: Returns NULL on divide-by-zero
- **key()**: Surrogate key generation

### Dialect Support
- PostgreSQL
- MySQL
- BigQuery
- Snowflake
- Redshift
- SQLite
- DuckDB
- ANSI SQL (default)

### Architecture
- **Pre-parser**: Structural transformations (FROM-first, aggregate blocks, etc.)
- **ASQL Dialect**: SQLGlot dialect for expression parsing
- **Compiler**: Full ASQL → SQL transpilation
- **Reverse Compiler**: SQL → ASQL translation

---

## ❌ Not Yet Implemented (Planned in Spec)

These features are documented as future/planned work in `docs/spec_future.md` (or marked “Not implemented yet” in `docs/spec.md`):

### String Matching (Section 4.5) ✅ Implemented
- `contains "pattern"` ✅
- `icontains "pattern"` ✅
- `starts with "pattern"` ✅
- `istarts with "pattern"` ✅
- `ends with "pattern"` ✅
- `iends with "pattern"` ✅
- `matches "pattern"` ✅ (LIKE syntax, not regex)

**See**: `docs/spec.md` section 4.5 for full documentation.

### Conditional Expressions (Section 4.7) ✅
- `when status is "active" then 1, otherwise 0` — comma-separated branches
- `when age < 18 then "minor", otherwise "adult"`
- Compiles to SQL `CASE WHEN ... THEN ... ELSE ... END`

### Natural Language Aggregates (Section 5.5)
- `# of Users by country` (inferred FROM)
- `Sum of revenue by region`

**Workaround**: Use explicit `from table group by col ( aggregations )`.

### Automatic Joins (Section 7.2)
- Arrow syntax: `from opportunities->owners`
- FK inference from schema
- Plural/singular handling

**Workaround**: Use explicit `join` with `on` condition.

### Column Operators (Section 13.1) ✅
- `except email, phone` - exclude columns ✅
- `rename id as user_id` - rename columns ✅
- `replace name with upper(name)` - replace column values ✅
- Column override via `select *, expr as col` ✅

**Dialect note**: Uses SQL's `EXCEPT`/`EXCLUDE` syntax (BigQuery, Snowflake, DuckDB). Other dialects will error at runtime.

### Deduplicate Operator (Section 13.2)
- `deduplicate by user_id order by -created_at`

**Workaround**: Use `per group first by -col` instead.

### ~~Pivot/Unpivot (Section 13.3)~~ ✅ Implemented!
- ✅ `pivot sum(amount) by category values ('A', 'B', 'C')` - static pivot with explicit values
- ✅ `pivot sum(amount) by category values (from sales select distinct category)` - dynamic pivot with subquery
- ✅ `unpivot jan, feb, mar into month, value` - columns to rows
- ✅ `explode tags as tag` - array to rows (not in spec yet, but implemented)

### Safe Cast (Section 13.7)
- `value::integer?` (NULL on cast failure) is not implemented; it does not parse

**Use instead**: `try_cast(value as integer)`, which returns NULL on cast failure. It compiles to the target's own form on DuckDB, BigQuery (`SAFE_CAST`), Snowflake and Redshift, and raises `ERR-TARGET-NO-TRY-CAST` on PostgreSQL, MySQL and SQLite, which have none; see [Dialect Limitations](dialect-limitations.md).

---

## Example Working Queries

```python
import asql

# Basic query
asql.transpile("from users", write="postgres")[0]
# → SELECT * FROM users

# Filtering with arithmetic
asql.transpile('from users where age + 5 >= 23', write="postgres")[0]
# → SELECT * FROM users WHERE age + 5 >= 23

# Aggregation with block syntax
asql.transpile("from users group by country ( # as total_users, avg(age) as avg_age )", write="postgres")[0]
# → SELECT country, COUNT(*) AS total_users, AVG(age) AS avg_age FROM users GROUP BY country

# JOIN (& for INNER, &? for LEFT, ?& for RIGHT, ?&? for FULL, * for CROSS)
asql.transpile("from orders & users on orders.user_id = users.id", write="postgres")[0]
# → SELECT * FROM orders JOIN users ON orders.user_id = users.id

# COALESCE with ??
asql.transpile('from users select name ?? "Unknown" as display_name', write="postgres")[0]
# → SELECT COALESCE(name, 'Unknown') AS display_name FROM users

# Type casting
asql.transpile("from users select created_at::DATE as signup_date", write="postgres")[0]
# → SELECT CAST(created_at AS DATE) AS signup_date FROM users

# Date literal and relative date
asql.transpile("from orders where order_date >= @2024-01-01", write="postgres")[0]
asql.transpile("from orders where created_at >= 7 days ago", write="postgres")[0]

# Window function with per command
asql.transpile("from orders per customer_id first by -order_date", write="postgres")[0]
# → Keeps most recent order per customer

# Running aggregate
asql.transpile("from transactions order by date select running_sum(amount) as cumulative", write="postgres")[0]

# CTE with stash as
asql.transpile('from users where status == "active" stash as active from active group by country ( # as total )', write="postgres")[0]
```

---

## Test Coverage

- **434 tests** across 21 test files
- Covers all implemented features
- Edge cases and error handling
- Dialect-specific SQL generation
- Real-world query patterns

## Dialect Limitations

Some ASQL features have limited support across SQL dialects. See [Dialect Limitations](dialect-limitations.md) for details on:

- Column override with `select *` (BigQuery, Snowflake, DuckDB only)
- `spine by` edge cases with ROLLUP/CUBE
- Dialect-specific SQL generation differences

## Next Steps

See `docs/spec_future.md` for planned features.
