---
description: "The ASQL language specification: every feature the compiler implements, with examples the test suite compiles, and a list of what is planned."
---

# ASQL: Analytic SQL — Language Specification

The reference for the ASQL language: every step, operator and function, with
the SQL it compiles to.

**Version:** 0.3.0

This page describes what the compiler of that version does. Every `asql`
example on it is compiled by `tests/test_spec_examples.py`, and all but the
marked ones are run on DuckDB. What the language is meant to have and the
compiler does not is under a **Planned / not implemented** heading at the end
of its section, and all of it is listed in [section 23](#23-planned-not-implemented).

---

## 1. Overview

ASQL (Analytic SQL, pronounced "Ask-el") is a modern, pipeline-based query language designed specifically for analytical workloads. It transpiles cleanly to standard SQL (via SQLGlot) and aims to be more human-readable, less verbose, and better suited for analytics than traditional SQL.

**Key Philosophy**: ASQL should feel like asking a natural question, not writing cryptic code. It reads like natural language while maintaining the power and precision of SQL.

### Design Philosophy

- **Natural language feel**: Queries read like questions you'd ask a colleague
- **Convention over configuration**: ASQL assumes good modeling standards and makes smart inferences based on conventions. If you follow standards (like dbt's naming conventions), ASQL works seamlessly. Everything is configurable, but we have strong opinions.
- **Pipeline semantics**: Every query is a sequence of tabular transformations
- **Familiarity over novelty**: Keeps SQL's nouns and functions, simplifies verbs and ordering
- **Standards-based inference**: Smart behaviors are convention-driven, not magical. We assume standardized naming (e.g., `user_id` for a key to `users`), proper foreign keys, and good modeling practices.
- **Readable and composable**: Short, expressive, indentation-based pipelines
- **Portable**: Transpiles to specific SQL dialects via SQLGlot, with the same result rows on each
- **Inspectable**: Every ASQL query can show its generated SQL

---

## 2. Core Syntax

### 2.1 Basic Query Structure

Every ASQL query starts with a data source. Transformations can be chained using indentation (preferred) or optional pipeline operators (`|`):

**Indentation-based (preferred, cleaner):**
```asql
from users
  where status = "active"
  group by country ( # as total_users )
  order by -total_users
```

**Pipeline operator (optional, explicit):**
```asql
from users
| where status = "active"
| group by country ( # as total_users )
| order by -total_users
```

Both styles are equivalent. Choose based on preference or context.

**Pros of indentation-based:**
- ✅ Cleaner, more natural reading flow
- ✅ Less visual clutter
- ✅ Feels more like natural language
- ✅ Easier to write (no need to type `|`)

**Pros of pipeline operator (`|`):**
- ✅ Makes data flow explicit and visible
- ✅ Familiar to users of PRQL, PowerShell, Unix pipes
- ✅ Easier to parse visually in complex queries
- ✅ Can help with debugging (see exactly where each transformation happens)

Both are supported. Indentation-based is the default and recommended style; the pipe operator is there for those who prefer explicit flow markers or are coming from other pipeline-based languages.

### 2.2 Entry Point: `from`

The `from` clause specifies the starting table:

```asql
from users
from sales
from opportunities
```

A column can name its table: `users.name`.

### Planned / not implemented (section 2)

**Planned: a singular table name.** `user.name` for a column of `users` is
not resolved; the name is written to the SQL as it stands, and the database
refuses it.

<!-- spec: planned singular-table-name -->
```asql
from users
  select user.name
```

---

## 3. Pipeline Operators

Each step reads the result of the one before it, one step to a line or after a pipe (`|`):

| Operator | Meaning | SQL Equivalent | Example |
|----------|---------|----------------|---------|
| `where` | Filter rows | `WHERE` | `where status = "active"` |
| `group by` | Group and aggregate | `GROUP BY` | `group by country ( # as total_users )` |
| `&`, `&?`, `?&`, `*` | Join datasets | `JOIN` | `& owners on owner_id = owners.id` |
| `select` | Choose final columns | `SELECT` | `select country, users, avg_age` |
| `order by` | Sort rows | `ORDER BY` | `order by -users` (descending) |
| `limit` | Limit rows | `LIMIT` | `limit 10` |
| `stash as` | Define reusable CTE | `WITH ... AS` | `stash as active_users` |

Each step has one word. Another language's word for one, written in its
place, is refused with ASQL's (`ERR-FOREIGN-STEP`): `filter` (`where`);
`derive`, `mutate`, `with_columns` (`extend`); `take`, `head`, `top`
(`limit`); `sort`, `arrange` (`order by`); `aggregate`, `summarize`,
`summarise` (`group by keys ( aggregates )`); `distinct` with columns
(`select distinct`, or `deduplicate by`). None of them is reserved: a table
or a column of that name is read as the name.

The steps SQL has no clause for are in sections 5.7 (`per`), 6.4 (`spine
by`) and 13 (`except`, `rename`, `replace`, `deduplicate`, `pivot`,
`unpivot`, `explode`); `sample` is in [Sampling](syntax/sampling.md), and
[Keywords](reference/keywords.md) lists every step the compiler has, `extend`
among them.

### Planned / not implemented (section 3)

**Planned: `project`** as another word for `select`. Today it is
`ERR-UNKNOWN-STEP`.

<!-- spec: planned project -->
```asql
from users
  project name, email
```

---

## 4. Expressions & Operators

**What ASQL spells means the same on every database; SQL is the database's own.** `a contains b`, `text matches pattern`, `max(a, b)`, `week of year d`, `days_between(end, start)` are ASQL's, and each compiles to whatever SQL gives its one meaning on the target. A SQL function or clause written in a query (`CONTAINS(a, b)`, `REGEXP_LIKE(text, pattern)`, `EXTRACT(WEEK FROM d)`, `LEFT(s, 2)`, `x::INT`, `LIKE`) is SQL: no rule of ASQL's is applied to it, it is written for the target exactly as sqlglot writes that function there, and it means what the database says. The same holds for SQL read into ASQL (`asql.transpile(sql, read="snowflake", write="asql")`): what it says is written as the SQL function it was, never as an ASQL spelling that means something else.

### 4.1 Comparison Operators

- `=` - equals (also accepts `==`)
- `!=` - not equals
- `<`, `>`, `<=`, `>=` - comparison
- `is`, `is not` - null checks (`x is null`, `x is not true`). Before any other value `is` is `=` and `is not` is `!=`: `status is not "deleted"` is SQL's `<>`, which is not true for a row whose `status` is null, on every database
- `in`, `not in` - membership

**Note**: Both `=` and `==` work for equality. `=` is preferred as it's standard SQL, but `==` is accepted for those coming from programming languages.

### 4.2 Logical Operators

- `and`, `or`, `not` - logical operations
- `&&` - alternative syntax for `and`

**Note**: Use the `or` keyword for logical OR (not `||`). The `??` operator is used for COALESCE (see Section 4.6).

### 4.3 Arithmetic Operators

- `+`, `-`, `*`, `/` - standard arithmetic
- `%` - modulo
- `div` - integer division, truncated toward zero: `23 div 12` is `1`, `-7 div 2` is `-3`

### 4.4 String & Date Literals

- Strings: `"active"` or `'active'`; both quotes make a string
- Dates: `@2025-01-10`, `@2025-11-10`
- Numbers: `42`, `3.14`

> **Note**: A double-quoted word is a string in ASQL, not an identifier as in standard SQL. A column or table name that needs quoting (a space, a reserved word) goes in backticks: `` `order date` ``. It is written to the SQL in the target's own identifier quotes.

```asql
from users
  where status = "active" and country = 'US'
  select `name`, "name" as a_string
```

### 4.5 String Matching Operators

ASQL provides intuitive string matching operators that are more readable than SQL's `LIKE` syntax.

**What they mean, on every database:** the value is text, not a pattern. `name contains '_'` is true where the name has an underscore in it, `code starts with '50%'` where it begins with those four characters; `%`, `_` and `\` in the value are themselves, whether the value is a literal or a column (`a contains b`). `contains`, `starts with` and `ends with` compare in the case written; the `i` forms lower both sides first. A NULL on either side gives NULL.

#### Case-Sensitive Operators

**Contains (substring match):**
```asql
from users where email contains "@gmail.com"
from users where name contains "John"
```

**Starts with (prefix match):**
```asql
from users where email starts with "admin"
from users where domain starts with "https://"
```

**Ends with (suffix match):**
```asql
from users where email ends with ".com"
from users where domain ends with ".io"
```

#### Case-Insensitive Operators

For case-insensitive matching, use the `i` prefix:

**Case-insensitive contains:**
```asql
from users where email icontains "gmail"
from users where name icontains "john"
```

**Case-insensitive starts with:**
```asql
from users where domain istarts with "https://"
from users where name istarts with "john"
```

**Case-insensitive ends with:**
```asql
from users where domain iends with ".IO"
from users where email iends with ".com"
```

#### Pattern Matching

The `matches` operator takes a regular expression. For a `LIKE` pattern with `%` and `_` wildcards, use `like`:

```asql
from users where email matches "@gmail\.com$"
from users where phone like "555-___-____"
```

**Note**: `matches` is true when the pattern is found anywhere in the text; anchor it (`^...$`) to match the whole. The regular expression is passed to the target database, so its flavor is the target's (`REGEXP_MATCHES` on DuckDB, `~` on PostgreSQL, `REGEXP_CONTAINS` on BigQuery). Snowflake's `REGEXP_LIKE` matches the whole text, so `matches` is `REGEXP_INSTR(text, pattern) > 0` there. MySQL's `REGEXP_LIKE` follows the column's collation, which ignores case by default, so `matches` is `REGEXP_LIKE(text, pattern, 'c')` there: case counts, as on the other databases. A `REGEXP_LIKE(text, pattern)` written as SQL is the database's function: on Snowflake it matches the whole text.

#### SQL Equivalents

| ASQL | SQL | Notes |
|------|-----|-------|
| `name contains "pat"` | `name LIKE '%pat%'` | |
| `name contains "50%"` | `name LIKE '%50!%%' ESCAPE '!'` | `%`, `_` and `!` in the text are escaped |
| `name contains other` | `STRPOS(name, other) > 0` | a column or expression is found by position |
| `name starts with "pat"` | `name LIKE 'pat%'` | by position: `STRPOS(name, other) = 1` |
| `name ends with "pat"` | `name LIKE '%pat'` | by position: the last `LENGTH(other)` characters |
| `name icontains "pat"` | `LOWER(name) LIKE LOWER('%pat%')` | the same on every database |
| `name matches "^pat"` | `REGEXP_MATCHES(name, '^pat')` (DuckDB), `name ~ '^pat'` (PostgreSQL) | a regular expression, found anywhere in the text |

Where a database's `LIKE` does not mean this, it gets other SQL for the same answer:

- **SQLite**'s `LIKE` ignores case: every form is written by position (`INSTR(name, 'pat') > 0`).
- **BigQuery** and **ClickHouse** have no `ESCAPE` clause: a text with `%`, `_` or `\\` in it is found with `STRPOS` / `position`, `STARTS_WITH` and `ENDS_WITH`.
- **MySQL** compares text by the column's collation, which ignores case by default: the value is cast to `BINARY`, so the bytes are compared. (Text in a character set other than the connection's is then compared byte for byte.)
- **SQL Server**, **Oracle**, **Snowflake**, **Redshift**, **Trino** (Presto, Athena) and **Spark** (Databricks) match a column with `LIKE` too, its wildcards escaped where it is evaluated (`name LIKE '%' + REPLACE(REPLACE(other, '!', '!!'), '%', '!%') ... + '%' ESCAPE '!'`): SQL Server's `CHARINDEX` finds no empty text and its `LEN` drops trailing spaces, and Oracle's empty text is NULL, so their position functions would disagree with the literal form; for the others, `LIKE`, `REPLACE` and `||` are defined for every input, where a position function's answer for an empty text is each vendor's.
- **SQL Server** also compares by the column's collation, and ASQL does not override it: under a case-insensitive collation, `contains` ignores case there. This is the one target on which the case rule is not held.

`like` and `ilike` are SQL's own: the pattern is passed to the database, wildcards, escapes and case rule included (SQLite's and MySQL's `LIKE` ignore case). A dialect not listed in `asql/stdlib/targets/text_match.py` gets the SQL standard's forms, `LIKE ... ESCAPE` and its position function: the case rule is then the standard's, which holds where the database's default collation compares case.

A text or column that is known not to be text is cast to it: `zip contains 94` is `STRPOS(zip, CAST(94 AS TEXT)) > 0`, and a column the schema types as a number is cast the same way. `contains(a, b)`, `starts_with(a, b)` and `ends_with(a, b)` are SQL's functions, not forms of the operators: they are the database's own (DuckDB's `contains` also searches a list), and a database without one refuses the query.

SQL read from a database keeps its meaning: a regular expression function (`REGEXP_LIKE`, `RLIKE`, `~`) is written `REGEXP_LIKE(text, pattern)`, the database's own, not `matches`.

#### Usage Examples

**With logical operators:**
```asql
from users
  where email contains "@gmail.com" and status = "active"
  where name starts with "John" or name starts with "Jane"
```

**With function calls:**
```asql
from users where upper(name) contains "JOHN"
from users where (email ?? "") contains "@"
```

**With dotted column names:**
```asql
from users where users.email contains "@gmail.com"
```

**Design Decision**: Use `icontains` / `istarts with` / `iends with` instead of `contains ... ignore case` - analysts will prefer this syntax as it's more explicit and readable.

### 4.6 COALESCE Operator (`??`)

ASQL uses the `??` operator for COALESCE (nullish coalescing), providing a cleaner syntax than the function call.

**Syntax:**
<!-- spec: expressions from products -->
```asql
-- Operator form (preferred)
sale_price ?? price

-- Chained (multiple fallbacks)
sale_price ?? price ?? msrp ?? 0

-- Function form (also accepted)
coalesce(sale_price, price)
```

**Examples:**
```asql
-- Handle NULL values
from users select name ?? "Unknown" as display_name

-- Multiple fallbacks
from products select price ?? sale_price ?? 0 as final_price

-- In WHERE clauses
from users where not (is_active ?? false)

-- With boolean logic
from orders where (status ?? "pending") = "completed"
```

**Why `??` for COALESCE?**
- JavaScript uses `??` for nullish coalescing (not `||`)
- `||` in SQL is string concatenation in most dialects - avoids confusion
- More concise than `coalesce()` function calls
- Chains naturally: `a ?? b ?? c` reads as "a, or if null b, or if null c"

**Precedence:**
`??` binds tighter than the comparison operators (`=`, `!=`, `<`, ...) and the logical ones (`and`, `or`, `not`), and looser than arithmetic: `a ?? b = c` is `COALESCE(a, b) = c`, and `a ?? b + 1` is `COALESCE(a, b + 1)`. Use parentheses for clarity in complex expressions.

### 4.7 Conditional Expressions

ASQL provides two syntaxes for conditional expressions: ternary (`? :`) for simple binary conditions, and `when` for multi-branch conditions. Both replace SQL's verbose `CASE` statement with cleaner, more natural syntax.

#### 4.7.1 Ternary Conditional (`? :`)

For simple binary conditions, ASQL supports a concise ternary syntax:

**Syntax:** `condition ? true_value : false_value`

**Examples:**
```asql
from orders
  select
    amount > 1000 ? "high" : "low" as tier,
    status = "active" ? 1 : 0 as is_active

-- With expressions
from leads
  select
    status = "converted" ? "won" : "open" as outcome,
    (score ?? 0) > 80 ? "pass" : "fail" as result
```

**When to use ternary vs `when`:**
- Use ternary (`? :`) for simple binary conditions: `condition ? value_if_true : value_if_false`
- Use `when` for multi-branch conditions or when readability benefits from the explicit structure

**Compiles to:** `CASE WHEN condition THEN true_value ELSE false_value END`

#### 4.7.2 Multi-Branch Conditionals (`when`)

For multi-branch conditions, ASQL uses `when` expressions with **comma-separated branches**:

**Basic syntax with `is` for equality:**
```asql
from users
  select
    name,
    when status
      is "active" then "Active User",
      is "pending" then "Pending",
      otherwise "Unknown"
    as status_label
```

**Inline form (single line):**
<!-- spec: expression from users -->
```asql
when status is "active" then 1, is "pending" then 0, otherwise -1
```

**Comparison operators:**
<!-- spec: expression from users -->
```asql
when age
  < 4 then "infant",
  < 12 then "child",
  < 18 then "teen",
  otherwise "adult"
```

**Inequality with `is not`:**
<!-- spec: expression from users -->
```asql
when status is not "deleted" then 1, otherwise 0
```

**Multiple values with `in`:**
<!-- spec: expression from users -->
```asql
when status
  in ("active", "pending") then "open",
  in ("completed", "shipped") then "done",
  otherwise "unknown"
```

**Searched when (complex conditions):**
<!-- spec: expression from users -->
```asql
when
  age < 18 and country = "US" then "US Minor",
  age < 18 then "Minor",
  otherwise "Adult"
```

**Complex business logic:**
```asql
from opportunities
  select
    when
      stage = "closed_won" then "Won",
      stage = "closed_lost" then "Lost",
      probability >= 50 and lower(status) in ("open", "pending") then "Pipeline",
      otherwise "Other"
    as outcome
```

**In aggregations:**
```asql
from orders
  group by customer_id
  select
    customer_id,
    sum(when status is "completed" then 1, otherwise 0) as completed_count,
    sum(when status is "returned" then amount, otherwise 0) as returned_value
```

**Branch separators:** Branches are separated by commas. The trailing comma before `otherwise`/`else` is optional.

**Operators supported:**
- `is` / `=` - equality
- `is not` / `!=` - inequality (SQL's `<>`: a null value is not "not equal", so its row takes a later branch)
- `<`, `>`, `<=`, `>=` - comparisons
- `in (values)` - multiple value match

**Default clause:** Both `else` and `otherwise` are supported (they are aliases).

All forms compile to standard SQL `CASE WHEN ... THEN ... ELSE ... END`.

### 4.8 Type Casting (`::`)

ASQL uses PostgreSQL-style double colon (`::`) syntax for type casting, which is more concise and readable than SQL's `CAST(... AS ...)` syntax.

**Syntax:** `expression::type_name`

**Examples:**
```asql
-- Cast to timestamp
from orders
  select order_date::TIMESTAMP as ordered_at

-- Cast to date
from events
  select created_at::DATE as date_day

-- Cast to integer
from products
  select price::INT as price_int

-- Cast to string
from users
  select id::VARCHAR as user_id_str

-- Cast in WHERE clauses
from orders
  where created_at::DATE = @2024-01-01
```

**A cast is the database's own.** `x::INT` is `CAST(x AS INT)`, and for a number with a fraction each database follows its own rule: PostgreSQL, DuckDB, Snowflake, BigQuery, MySQL and Oracle round (`2.7::INT` is 3), SQLite, SQL Server, ClickHouse and Spark drop the fraction (2). To get one answer everywhere, say what happens to the fraction before the cast:

```asql
from products
  select
    round(price)::INT as nearest,    -- 2.7 → 3, -2.7 → -3
    floor(price)::INT as down,       -- 2.7 → 2, -2.7 → -3
    trunc(price)::INT as toward_zero,-- 2.7 → 2, -2.7 → -2
    ceil(price)::INT as up           -- 2.7 → 3, -2.7 → -2
```

Each of the four compiles for every target (`ROUND(x, 0)` on SQL Server, whose `ROUND` takes its number of decimals; `TRUNCATE(x, 0)` on MySQL; `ROUND(x, 0, 1)` for `trunc` on SQL Server). Not held equal: a half of a binary floating-point number (`round(2.5::DOUBLE)` is 2 on some databases and 3 on others; a decimal's half goes away from zero everywhere), and how text is converted.

**Precedence:**
The `::` operator has high precedence (same as function calls), so it binds tightly:
- `amount::INT * 2` → `(amount::INT) * 2` ✅
- `sum(amount)::FLOAT` → `(sum(amount))::FLOAT` ✅

**Reverse Translation:**
When converting SQL to ASQL, `CAST(... AS ...)` expressions are automatically converted to `::` syntax:
- SQL: `CAST(order_date AS TIMESTAMP)` → ASQL: `order_date::TIMESTAMP`
- SQL: `CAST(created_at AS DATE)` → ASQL: `created_at::DATE`

**Supported Types:**
All standard SQL types are supported, including:
- Numeric: `INT`, `INTEGER`, `BIGINT`, `FLOAT`, `DOUBLE`, `DECIMAL`, `NUMERIC`
- String: `VARCHAR`, `CHAR`, `TEXT`, `STRING`
- Date/Time: `DATE`, `TIMESTAMP`, `TIMESTAMP_NTZ`, `TIME`
- Boolean: `BOOLEAN`, `BOOL`
- And dialect-specific types (e.g., Snowflake's `NUMBER`, BigQuery's `INT64`)

### 4.9 Comments

ASQL uses SQL-standard comment syntax:

- Single-line: `-- this is a comment`
- Multi-line: `/* this is a multi-line comment */`

**Note**: We use `--` instead of `#` because:
- It's the SQL standard (familiar to SQL users)
- `#` is reserved for count aggregation syntax (see Section 5.2)
- Better compatibility with SQL tooling and editors

#### Comment Settings

ASQL provides two settings to control comments in the generated SQL:

**`passthrough_comments`** (default: `true`): Controls whether source ASQL comments are preserved in the generated SQL. Set to `false` to strip all source comments:

```asql
SET passthrough_comments = false;
-- This comment will not appear in output
from users limit 10
```

**`include_transpilation_comments`** (default: `true`): ASQL adds a comment where it generated SQL the query does not spell out, such as the CTE a spine reads its periods from (`/* Date spine for month(order_date) - ensures all months in range appear */`). Set it to `false` to leave them out:

```asql
SET include_transpilation_comments = false;
from orders
  where order_date >= @2024-01-01 and order_date < @2024-02-01
  spine by month(order_date) ( sum(amount) as revenue )
```

**`fanout_protection`** (default: `true`): When schema metadata proves a one-to-many join, ASQL rewrites supported grouped queries so metrics aggregate at their home grain - this is the language default, not an opt-in. Disable it per query when the fanned-out result is intentional:

```asql
SET fanout_protection = false;
from orders & order_items on orders.id = order_items.order_id
  group by orders.status ( sum(orders.amount) as joined_amount )
```

This works best when the grouped step aggregates columns that belong to a single table.
If an aggregate expression mixes columns from both sides of a join, compute that row-level
expression in an earlier pipe step and aggregate the derived column later.

When ASQL can prove from the schema that a join would inflate an aggregate
and cannot rewrite the query (it groups or filters by many-side columns, say),
compilation fails with an error that names the aggregate and the join; the
ways out are in the message: restructure the query, use an aggregate that
repeated rows cannot change (`min`, `max`, `count(distinct ...)`), or
`SET fanout_protection = false` to keep the joined-row result. The same
applies to an unqualified column whose table the schema does not decide. A
bare `COUNT(*)` next to a multiplying join gets an `ASQL fanout warning`
transpilation comment (visible when `include_transpilation_comments` is on).

### 4.10 String Functions

ASQL provides clean string manipulation functions.

#### String Concatenation

Use `concat()` for joining strings:

```asql
from users
  select concat(city, ", ", country) as place
```

For concatenating values across rows in a GROUP BY, use `string_agg()`:

```asql
from products
  group by category (
    string_agg(name, ", ") as products
  )
```

**Note**: `string_agg()` is the standard name used in PostgreSQL, SQL Server, and DuckDB. ASQL compiles to the appropriate dialect (e.g., `GROUP_CONCAT` for MySQL, `LISTAGG` for Snowflake).

#### Substring with Slice Syntax

ASQL supports Python-style slice syntax for extracting substrings:

```asql
from users
  select
    email[1:5] as email_prefix,        -- characters 1-5
    email[1:] as from_start,           -- from position 1 to end
    email[-5:] as last_five,           -- last 5 characters
    email[3:8] as middle_part          -- characters 3-8
```

**Slice syntax:**
- `string[start:end]` - characters from start to end (1-indexed)
- `string[start:]` - from start to end of string
- `string[:end]` - from beginning to end position
- `string[-n:]` - last n characters

`email[-5:]` is `RIGHT(email, 5)` and `email[:5]` is `LEFT(email, 5)`; SQLite, Oracle and Trino (Presto, Athena), which have neither, get `SUBSTR`, from a start that is never before the text, so a text shorter than the count is the whole text there too. `left(s, n)` and `right(s, n)` written as functions are SQL's and the database's own.

An array subscript with an integer literal counts from zero on every target: `a[0]` is the first element (`a[1]` on DuckDB and PostgreSQL, `a[OFFSET(0)]` on BigQuery), at every level of `a[0][1]`. A negative subscript (`a[-1]`) and a computed one (`a[i]`) are passed to the database as written and mean what its own subscript means; a text key (`m['k']`) is a key. Slices, above, count from one.

The traditional `substring()` function is also supported:
<!-- spec: expressions from users -->
```asql
substring(email, 1, 5) as email_prefix
```

#### String Replacement

Use `replace()` for string substitution:

```asql
from products
  select replace(description, "old", "new") as updated_desc
```

#### String Functions Reference

| Function | Description | Example |
|----------|-------------|---------|
| `concat(a, b, ...)` | Concatenate strings | `concat(first, " ", last)` |
| `string_agg(col, sep)` | Aggregate strings with separator | `string_agg(name, ", ")` |
| `string[start:end]` | Slice substring | `email[1:5]` |
| `substring(str, pos, len)` | Extract substring | `substring(email, 1, 5)` |
| `replace(str, old, new)` | Replace occurrences | `replace(text, "a", "b")` |
| `lower(str)` | Convert to lowercase | `lower(name)` |
| `upper(str)` | Convert to uppercase | `upper(code)` |
| `trim(str)` | Remove whitespace | `trim(input)` |
| `length(str)` | String length | `length(name)` |

### 4.11 Comparison Functions

#### Multi-Value Min/Max

Use `min()` and `max()` with multiple arguments to find the smallest or largest value:

```asql
from products
  select
    max(price, sale_price, msrp) as highest_price,
    min(created_at, updated_at) as earliest_date
```

With one argument, `max(x)` and `min(x)` are the aggregates.

**NULL is ignored**, as the aggregates ignore it: `max(5, NULL)` is 5, and the result is NULL only when every argument is. That is the rule of PostgreSQL's and DuckDB's `GREATEST`. MySQL's, BigQuery's, Snowflake's and Oracle's give NULL when any argument is, so on every other target each argument falls back to the others, `GREATEST(COALESCE(a, b), COALESCE(b, a))` (Snowflake: `GREATEST_IGNORE_NULLS`; SQLite: its two-argument `MAX`). For NULL when any argument is missing, write the test: `a is null or b is null ? null : max(a, b)`.

`greatest()` and `least()` are SQL's functions, written for the target as sqlglot writes them and with no rule of ASQL's: MySQL's, BigQuery's and Oracle's `GREATEST` gives NULL for a NULL argument where PostgreSQL's ignores it. Write `max` and `min` for the same answer everywhere.

An argument that is not the same each time it is evaluated (`max(random(), a)`, a subquery) is refused on the targets where each argument is written twice (`ERR-TARGET-EVALUATES-TWICE`): compute it in an earlier step.


### 4.12 NULL Handling

#### NULLIF Alternative

Instead of SQL's `NULLIF()` function, use ASQL's `when` expression (or SQL `NULLIF()` directly).

```asql
from transactions
  select
    when
      amount = 0 then null
      otherwise amount
    as safe_amount
```

This is clearer than `nullif(amount, 0)` for some readers, but either is valid.

**Note**: You can also use SQL `NULLIF()` directly if you prefer:
```sql
SELECT NULLIF(amount, 0) AS safe_amount
```


### 4.13 Function Shorthand (Underscore/Space Principle)

ASQL supports shorthand/normalization rules that make queries read more naturally.

- **Natural-language aggregate calls** (space + optional `of`) are normalized to function calls:

<!-- spec: expressions from orders -->
```asql
sum amount        -- → sum(amount)
sum of amount     -- → sum(amount)
avg amount        -- → avg(amount)
```

- **The date parts** are written with spaces or with underscores:

<!-- spec: expressions from orders -->
```asql
day of week created_at     -- → day_of_week(created_at)
week of year created_at    -- → week_of_year(created_at)
month created_at           -- → month(created_at)
```

- **Date “since/until” patterns** are supported as special forms:

<!-- spec: expressions from orders -->
```asql
-- All three syntaxes work:
days_since(created_at)     -- Function call (recommended)
days since created_at      -- Space notation
days_since_created_at      -- Underscore alias

days_until(estimated_delivery)   -- whole days from now to the date
```

#### Underscore shorthand

A function's name and its one column can be joined by an underscore. For an
aggregate this holds in a grouped stage only; in a `select` or `extend` with
no `group by`, `sum_amount` is the column of that name, as `total_amount` and
`min_price` are in many tables, and so is a name that is a key of the group
(`group by status, total_amount`). A date part is read anywhere:

```asql
from orders group by status (sum_amount)   -- → sum(amount)
from orders select month_created_at        -- → month(created_at)
```

With a schema that shows the table has `amount` and no `sum_amount`, the
name outside a group is refused, and the fix is the call:

<!-- spec: error ERR-SHORTHAND-OUTSIDE-GROUP -->
```asql
from orders select sum_amount
```

### Planned / not implemented (section 4)

**Planned: `string agg` with a space.** Only the date parts and the
aggregates above take the space form. `string agg(name, ", ")` is
`ERR-UNCLOSED` inside a `group by` block; write `string_agg(name, ", ")`.

<!-- spec: planned string-agg-with-a-space -->
```asql
from products
  group by category ( string agg(name, ", ") as products )
```

---

## 5. Aggregations

### 5.1 Standard Aggregates

Aggregates are used within `group by` blocks. ASQL uses `as` syntax (like SQL) for aliasing:

```asql
from sales
  group by region (
    sum(amount) as revenue,
    count(distinct customer_id) as customers,
    avg(amount) as avg_order,
    max(amount) as max_order,
    min(amount) as min_order
  )
```

**Auto-Aliasing**:

ASQL automatically generates meaningful column names when functions are used without explicit `AS` aliases. This solves SQL's problem of unusable default names like `count`, `f0_`, or `SUM(amount)`.

| Aggregate Form | With `as` Alias | Auto-Generated Alias (No `as`) |
|----------------|----------------|--------------------------------|
| `sum(amount)` | `sum(amount) as revenue` → column: `revenue` | `sum_amount` |
| `avg(price)` | `avg(price) as avg_price` → column: `avg_price` | `avg_price` |
| `count(*)` / `#` | `# as total` → column: `total` | `num` |
| `count(email)` | `count(email) as emails` → column: `emails` | `num_email` |
| `count(distinct user_id)` | `count(distinct user_id) as unique_users` → column: `unique_users` | `num_user_id` |
| `month(created_at)` | `month(created_at) as month` → column: `month` | `month_created_at` |
| `round(amount, 2)` | `round(amount, 2) as rounded` → column: `rounded` | `round_amount` |

**Pattern rules**:
- A function of a column: `func(col)` → `func_col`; of several arguments, the name comes from one column of them (`round(amount, 2)` → `round_amount`)
- `count` is `num`: `count(*)` → `num`, `count(email)` → `num_email`
- An expression that is not a function call (`amount + 1`) and a window function (`row_number() over (...)`) get no name: give them one with `as`

**Explicit aliases always win**: If you provide an `as` alias, it overrides the auto-generated name. A later step reads the column by the name it got, so name with `as` what you refer to again.

**Configuration**: Auto-aliasing is configurable via `asql.config.yaml` or `SET` statements (`alias_template`, `alias_prefixes`, `alias_templates`; section 11.1). See the [Auto-Aliasing Reference](reference/auto-aliasing.md) for the template system.

**Default return behavior**: If no `select` clause is specified, the query returns all grouping columns followed by all aggregations in the order they're listed.

### 5.2 Count Aggregation (`#`, `##`, `uniq`)

The `#` symbol is a shortcut for counting. Use `##` (double hash) or `uniq()` for distinct counts.

<!-- spec: expressions from orders -->
```asql
-- Basic count syntaxes
#                    -- COUNT(*)
#*                   -- COUNT(*) (explicit)
#amount              -- COUNT(amount)
# amount             -- COUNT(amount) (with space)
#(amount)            -- COUNT(amount) (with parens)

-- Distinct count syntaxes (double hash or uniq)
##user_id            -- COUNT(DISTINCT user_id)
## user_id           -- COUNT(DISTINCT user_id) (with space)
#(distinct user_id)  -- COUNT(DISTINCT user_id) (explicit)
uniq(user_id)        -- COUNT(DISTINCT user_id)
uniq user_id         -- COUNT(DISTINCT user_id) (space notation)
```

In a `select`:

```asql
from orders
  select #, ##user_id as unique_customers
  -- Returns: COUNT(*) AS num, COUNT(DISTINCT user_id) AS unique_customers
```

**Count shorthand reference**:
- `#` → `COUNT(*)` (row count)
- `#col` or `# col` → `COUNT(col)` (count non-null values)
- `#(col)` → `COUNT(col)` (explicit parens)
- `##col` or `## col` → `COUNT(DISTINCT col)` (distinct count)
- `#(distinct col)` → `COUNT(DISTINCT col)` (explicit)
- `uniq(col)` or `uniq col` → `COUNT(DISTINCT col)` (function form)

### 5.3 Sum & Total Aggregation

`sum` and `total` are interchangeable (both compile to `SUM()`):

<!-- spec: expressions from sales -->
```asql
-- Standard syntax
sum(amount) as revenue
total(amount) as revenue

-- Natural language syntax
Sum of amount as revenue
Total of amount as revenue
Sum amount as revenue
Total amount as revenue
```

In a `group by`:

```asql
from sales
  group by region (
    total amount as revenue
  )
```

### 5.4 Average Aggregation

Multiple natural language forms for averages:

<!-- spec: expressions from users -->
```asql
-- Standard syntax
avg(users.age) as avg_age
average(users.age) as avg_age

-- Natural language syntax
Avg users.age as avg_age
Average of users.age as avg_age
Average users.age as avg_age
Avg of users.age as avg_age

-- With expressions: the space form takes one column
Avg(users.age + 3) as adjusted_age        -- AVG(age + 3)
Average of users.age + 3 as average_plus  -- AVG(age) + 3
```

### 5.5 Natural Language Philosophy

ASQL encourages natural language expressions. Inside a `select` or a `group by` block, the `of` keyword can replace the parentheses of an aggregate:

```asql
from users
  group by country (
    # as total_users,
    average of age as avg_age,
    total of age as combined_age
  )
```

A whole query written as a question (`Sum of amount from sales`) is planned; see the end of this section.

### 5.6 Contextual Aggregates

When grouping, aggregates are computed per group:

```asql
from users
  group by country (
    count() as total_users,
    avg(age) as avg_age
  )
```

### 5.7 Window Functions

ASQL provides intuitive syntax for common window function patterns, making operations like deduplication, ranking, and running totals much cleaner than SQL.

#### The `per` Command (Pipeline Window Operations)

The `per` command creates a window context for operations on partitions:

**Syntax:**
```
per <partition_cols> <operation> by <order_cols> [as <alias>]
```

`number`, `rank` and `dense rank` also work without a partition (the whole table); `first` and `last` need `per`:
```
<operation> by <order_cols> [as <alias>]
```

**Available Operations:**

| Operation | What it does | Default alias | Row count |
|-----------|--------------|---------------|-----------|
| `first` | Keep first row per partition | (no column) | ↓ Reduces |
| `last` | Keep last row per partition | (no column) | ↓ Reduces |
| `number` | Add row number column | `row_num` | Same |
| `rank` | Add rank column | `rank` | Same |
| `dense rank` | Add dense rank column | `dense_rank` | Same |

**Examples:**
```asql
-- DEDUPLICATION: Keep most recent order per customer
from orders
  per customer_id first by -order_date

-- ADD ROW NUMBER: Number orders per customer (most recent = 1)
from orders
  per customer_id number by -order_date
-- Result: adds `row_num` column

-- ADD RANK: Rank employees by salary within department
from employees
  per department_id rank by -salary
-- Result: adds `rank` column

-- NO PARTITION: Number all rows
from events
  number by -timestamp
-- Result: adds `row_num` to all rows, ordered by timestamp desc
```

**Reading the syntax naturally:**
- `per customer_id first by -order_date` → "Per customer, get the first by order date descending"
- `per department_id rank by -salary` → "Per department, rank by salary descending"

#### first() / last() in GROUP BY

Use `first()` and `last()` as aggregates within GROUP BY to extract values:

```asql
from orders
  group by customer_id (
    first(order_id order by -order_date) as latest_order,
    last(order_id order by order_date) as first_order,
    # as total_orders
  )
```

**Comparison: `per ... first` vs `first()` in GROUP BY:**
- Use `per ... first` when you want the **whole row** (deduplication)
- Use `first()` in GROUP BY when you want **specific aggregated values**

#### arg_max() / arg_min() (ClickHouse-inspired)

Get the value of one column where another column is max/min:

```asql
from orders
  group by customer_id (
    arg_max(order_id, order_date) as latest_order_id,
    arg_min(order_id, order_date) as earliest_order_id
  )
```

In an aggregate block (or a SQL `SELECT` with a `GROUP BY`) they are
aggregates. Before `over (...)` they are a window: the value on every row of
the partition. With neither, the call is refused (`ERR-PICK-OUTSIDE-GROUP`).

<!-- spec: error ERR-PICK-OUTSIDE-GROUP -->
```asql
from orders
  select arg_max(order_id, order_date) as latest_order_id
```

#### prior() / next() (Simplified LAG/LEAD)

```asql
from sales
  order by sale_date
  select
    sale_date,
    revenue,
    prior(revenue) as prior_revenue,       -- LAG(revenue, 1)
    prior(revenue, 3) as three_sales_ago,
    next(revenue) as next_revenue          -- LEAD(revenue, 1)
```

#### Running Aggregates (Cumulative)

```asql
from transactions
  order by transaction_date
  select
    transaction_date,
    amount,
    running_sum(amount) as cumulative_amount,
    running_avg(amount) as avg_to_date,
    running_count(*) as transaction_number
```

#### Rolling Window Aggregates

Moving window with specified size:

```asql
from sales
  order by sale_date
  select
    sale_date,
    revenue,
    rolling_avg(revenue, 7) as seven_day_avg,
    rolling_sum(revenue, 30) as monthly_total
```

#### Window Functions Quick Reference

| Intent | ASQL Syntax |
|--------|-------------|
| Most recent row per group | `per group_col first by -date` |
| Oldest row per group | `per group_col first by date` |
| Add row numbers per group | `per group_col number by -date` |
| Add rank per group | `per group_col rank by -value` |
| Add dense rank per group | `per group_col dense rank by -value` |
| Get column value at max | `arg_max(col, sort_col)` |
| Previous row value | `prior(col)` |
| Next row value | `next(col)` |
| Cumulative sum | `running_sum(col)` |
| Cumulative average | `running_avg(col)` |
| 7-day moving average | `rolling_avg(col, 7)` |
| First value in group | `first(col order by ...)` |

### Planned / not implemented (section 5)

**Planned: auto-aliases that say more.** `count(distinct user_id)` is meant
to be `num_distinct_user_id`, `first(order_id order by ...)` to be
`first_order_id` and a bare `row_number()` to be `row_num`. Today the first
is `num_user_id` (the name `count(user_id)` gets too), the second is named
for the function it compiles to (`arg_max_order_id`) and the third has no
name, so a later step that reads the planned name is refused by the
database. Name these with `as`.

<!-- spec: planned auto-alias-names -->
```asql
from orders
  group by customer_id ( first(order_id order by -order_date) )
  select first_order_id
```

**Planned: a query written as a question.** `# of users`, `Sum of amount
from sales` and `Average of users.age by country` as whole queries or as the
count of a table are not parsed (`ERR-UNEXPECTED-TOKEN`). Write the `from`
first and the aggregate in a `select` or `group by`.

<!-- spec: planned count-of-table -->
```asql
from users
  select country, # of users as total_users
```

**Planned: `running amount`** as a shorthand for `running_sum(amount)`.
Today the two words are read as a column `running` named `amount`, and the
database refuses the column. Write `running_sum(amount)`.

<!-- spec: planned running-shorthand -->
```asql
from transactions
  order by transaction_date
  select transaction_date, running amount
```

**Planned: `first by` and `last by` without `per`** (the one first row of
the whole table). Today it is `ERR-SYNTAX`; write `order by ... limit 1`.

<!-- spec: planned first-without-per -->
```asql
from orders
  first by -order_date
```

---

## 6. Grouping

### 6.1 Basic Grouping

```asql
from users
  group by country ( # as total_users )
```

**Note**: The parentheses syntax for grouping aggregates is inspired by PRQL, which uses a similar block structure for clarity and readability.

### 6.2 Multiple Grouping Columns

```asql
from sales
  group by region, month(sale_date) (
    sum(amount) as revenue,
    count() as orders
  )
```

### 6.3 Natural Language Grouping

Not implemented; see the end of this section.

### 6.4 Spine (Gap-Filling)

Use `spine by` to ensure all expected dimension values appear in grouped results—even if they have no data. This prevents the common analytics bug where missing data creates gaps in charts and incorrect calculations.

#### `spine by` Syntax

```asql
-- All months from Jan-Jun will appear, even with zero revenue
from orders
  where order_date >= @2024-01-01 and order_date < @2024-07-01
  spine by month(order_date) (
    sum(amount) ?? 0 as revenue
  )
```

#### `spine()` in GROUP BY

Use `spine()` within a `group by` to spine only specific columns:

```asql
-- Spine dates but NOT regions (only regions with data appear)
from orders
  group by spine(month(order_date)), region (
    sum(amount) ?? 0 as revenue
  )
```

#### How It Works

- **Date truncations** (`month()`, `year()`, `week()`, etc.): ASQL infers the date range from your WHERE clause and fills all periods
- **Non-date columns**: Uses DISTINCT values from the source data
- **Cross-joins multiple columns**: All combinations of dimension values are guaranteed

#### When NOT to Use Spine

**Use regular `group by` instead of `spine by`** when you don't want gap-filling:
```asql
from orders
  group by month(order_date) ( sum(amount) as revenue )
```

**Filter the results** if you used spine but want to remove zeros:
```asql
from orders
  spine by month(order_date) ( sum(amount) as revenue )
  where revenue > 0
```

### Planned / not implemented (section 6)

**Planned: other words for `group by`** (`rollup by`, `bucket by`,
`aggregate by`). Today each is `ERR-SYNTAX`.

<!-- spec: planned group-by-synonyms -->
```asql
from users
  bucket by country ( # as total_users )
```

**Planned: natural language grouping**, a query that is one aggregate and
its keys (`Sum of revenue by region, month`, `Avg users.age by country`).
Today it is `ERR-SYNTAX`: a query starts with `from`.

<!-- spec: planned natural-language-grouping -->
```asql
Sum of revenue by region
```

**Planned: `rollup(...)` and `cube(...)` as grouping keys.** Refused today
(`ERR-NOT-IMPLEMENTED`). Write the query SELECT-first, where
`GROUP BY ROLLUP (...)` is SQL's own, or one `group by` per level.

<!-- spec: planned rollup-and-cube -->
```asql
from sales
  group by rollup(region, category) ( sum(amount) as revenue )
```

**Planned: explicit values with `guarantee()`**, to say exactly which values
a spine has. Refused today (`ERR-NOT-IMPLEMENTED`). Use the column itself
with `spine by`: it takes the distinct values the data has.

<!-- spec: planned guarantee -->
```asql
from orders
  spine by guarantee(status, ['pending', 'shipped', 'delivered', 'cancelled']) (
    # ?? 0 as order_count
  )
```

---

## 7. Joins & Relationships

ASQL uses symbolic operators for joins, making the join type visually clear. The `&` represents the join point, and `?` marks optional (nullable) sides.

### 7.1 Join Operators

| Operator | Join Type | SQL Equivalent | Meaning |
|----------|-----------|----------------|---------|
| `&` | INNER JOIN | `INNER JOIN` | Both sides must match |
| `&?` | LEFT JOIN | `LEFT JOIN` | Right side is optional (can be NULL) |
| `?&` | RIGHT JOIN | `RIGHT JOIN` | Left side is optional (can be NULL) |
| `?&?` | FULL OUTER JOIN | `FULL OUTER JOIN` | Both sides are optional |
| `*` | CROSS JOIN | `CROSS JOIN` | Cartesian product |

**Mnemonic**: "The `?` marks the side that might be NULL"

### 7.2 Basic Join Syntax

```asql
-- INNER JOIN: only matching rows
from opportunities & owners
  select opportunities.amount, owners.name

-- LEFT JOIN: all opportunities, owners may be NULL
from opportunities &? owners
  select opportunities.amount, owners.name

-- RIGHT JOIN: all owners, opportunities may be NULL
from opportunities ?& owners
  select opportunities.amount, owners.name

-- FULL OUTER JOIN: all rows from both sides
from opportunities ?&? owners
  select opportunities.amount, owners.name

-- CROSS JOIN: every combination
from opportunities * owners
  select opportunities.amount, owners.name
```

### 7.3 Table Aliasing

Use `as` to alias joined tables:

```asql
from opportunities &? users as owner
  select opportunities.amount, owner.name, owner.email
```

A join written without `on` takes its condition from the tables already in
the query, the nearest first. In `from a & b & c`, `c` joins `b` when the
schema relates them, by a relationship it declares or one it inferred from
the column names alike. Only when it does not are the earlier tables asked
(`a`); two of them related to `c` is an error (`ERR-JOIN-AMBIGUOUS-LEFT`),
not a choice. A relationship of an earlier table never replaces one of the
previous table. With `infer_join_keys` and nothing in the schema, the join
is on the column `<table>_id` of the nearest table that has one.

Two tables can have more than one relationship read off the column names:
`user_id`, `owner_user_id` and `created_by_user_id` all point at `users`.
Where the schema declares none between them and no role alias picks one
(below), the key named for the joined table alone is the join: `user_id`
(or `users_id`), whatever keys named for a role there are beside it. Two
keys named for the table alone (`data_id` and `datum_id`, both singulars of
`data`) are an error, `ERR-JOIN-AMBIGUOUS-RELATIONSHIP`. With no such key,
a single role key is the join, and several are the same error: which of
them comes first among the table's columns says nothing. The error offers
each key as `on <column>`.

An alias can say which role the table plays, and then names a key of its
own: `users as owner` joins on `opportunities.owner_id = owner.id`. On top
of the rule above:

1. A relationship in the schema on `owner_id` to `users`, or under the name
   `owner`, is used as it is, with no setting, from the nearest table that
   has one.
2. With `infer_join_keys`, the column `owner_id` is a guess from the name.
   It never replaces a relationship the schema declares for the join; it
   comes before one the schema only inferred. A schema that lists the
   columns of `opportunities` has to have the column, and must not say it
   refers to another table (`users as customer` does not join on a
   `customer_id` that points at `customers`). Without such a schema the
   alias is read as a role when it is a word of three letters or more,
   without digits, that does not shorten the table's name: `owner` and
   `manager` are, `u`, `usr`, `c` and `u2` are not.

The table's own name in the other number is never a role, under either
rule: `users as user`, `data as datum` and `person as people` name the
table, and `user_id` is its key by the rule above.

A table joined to itself (`from users & users as manager`) joins on the
role's column only, `users.manager_id = manager.id`; `user_id` there would
match each row with itself, so without a role column the join is refused.
The same holds for a table that is in the query already, wherever it is in
the chain: in `from orders & users & users as manager` the second `users`
is not joined on `orders.user_id`, which the first one took, but on
`manager_id`, asked of the nearest table that has it (`users`, then
`orders`).

### 7.4 Explicit Join Conditions

ASQL offers three levels of explicitness for join conditions:

#### Fully Inferred Joins

When tables follow FK naming conventions (`{table}_id`), ASQL can infer the join condition:

```asql
-- ASQL infers: orders.user_id = users.id
from orders & users
```

#### FK Column Shorthand

When a table has multiple FKs to the same target table, specify which FK column to use:

```asql
-- accounts has both owner_id and created_by_id pointing to users
from accounts &? users on owner_id
-- → FROM accounts LEFT JOIN users ON accounts.owner_id = users.id

-- Works in either direction
from users & accounts on owner_id
-- → FROM users JOIN accounts ON accounts.owner_id = users.id

-- With aliases
from accounts &? users as owner on owner_id
-- → FROM accounts LEFT JOIN users AS owner ON accounts.owner_id = owner.id
```

The FK column shorthand assumes:
- The FK column is on the "from" table (left side)
- The FK points to `id` on the target table

Which table has the column is known for a table, from the schema or its
name. A joined subquery has neither, so `& (from users) as u on user_id` is
refused (`ERR-JOIN-SUBQUERY-NEEDS-ON`): write the condition out, `on
orders.user_id = u.id`.

#### Fully Explicit Conditions

For non-standard relationships, specify the complete condition:

```asql
from opportunities &? owners on opportunities.owner_id = owners.id
  select opportunities.amount, owners.name

-- With alias
from opportunities &? users as owner on opportunities.owner_id = owner.id
  select opportunities.amount, owner.name

-- Complex conditions
from orders & users on orders.customer_id = users.id and users.is_active = true
```

### 7.5 Dot Notation for FK Traversal

Not implemented; see the end of this section.

### 7.6 Chained FK Traversal

Not implemented; see the end of this section.

### 7.7 Multiple FKs to Same Table

When a table has several keys to the same table, join it once per role, each under an alias:

```asql
from accounts
  &? users as owner on accounts.owner_id = owner.id
  &? users as creator on accounts.created_by_id = creator.id
  select owner.name as owner_name, creator.name as creator_name
```

### 7.8 Convention-Based Inference

A join written without `on` gets its condition from, in this order:

1. **A relationship the schema declares** between the two tables (section 7.10).
2. **The naming convention**: a column named for the joined table, `<table>_id`
   (`orders.user_id` for `users`), or for the alias it is joined under
   (`owner_id` for `users as owner`). It is used when the schema lists the
   column, or, with no schema, under the `infer_join_keys` setting.
3. **An error** that names the candidates when there are several, or none.

Section 7.3 has the rules in full.

### 7.9 Self-Joins (Hierarchies)

```asql
-- Employees and their managers
from employees &? employees as manager on employees.manager_id = manager.id
  select employees.name, manager.name as manager_name
```

### 7.10 Optional Model Metadata

While not required, you can define relationships explicitly for non-standard FK names:

```yaml
# asql_schema.yml
relationships:
  - from: opportunities.owner_id
    to: users.id
    alias: owner

  - from: accounts.primary_contact
    to: contacts.id  # Non-standard name, needs explicit mapping
```

**dbt Compatibility**: ASQL can read dbt's `schema.yml` files to infer relationships from `relationships` tests.

**Column uniqueness**: a column can be declared `unique: true` (a `primary_key`
is implicitly unique). A foreign-key column that is itself unique makes the
relationship 1:1, so fanout protection knows the join cannot multiply rows and
skips its rewrite entirely:

```yaml
tables:
  order_profiles:
    columns:
      - name: order_id
        unique: true   # 1:1 with orders - no fanout rewrite needed
```

### 7.11 Join Quick Reference

| SQL | ASQL Operator | ASQL with ON clause |
|-----|---------------|---------------------|
| `INNER JOIN` | `&` | `& users on ...` |
| `LEFT JOIN` | `&?` | `&? users on ...` |
| `RIGHT JOIN` | `?&` | `?& users on ...` |
| `FULL OUTER JOIN` | `?&?` | `?&? users on ...` |
| `CROSS JOIN` | `*` | `* users` |

| Feature | Syntax | Example |
|---------|--------|---------|
| Aliasing | `as` | `&? users as owner` |
| Explicit condition | `on` | `&? users on orders.user_id = users.id` |

**Key principles:**
1. **`?` marks the optional/nullable side**: Easy to remember
2. **Key inference via naming convention**: a `{table}_id` column joins its table without `on`
3. **No model file required**: with `infer_join_keys`, the convention works without a schema
4. **Explicit always works**: Full `on` clause syntax never fails

### Planned / not implemented (section 7)

**Planned: dot notation for foreign-key traversal** (sections 7.5, 7.6 and
the dotted forms of 7.7 and 7.9). A column named `{name}_id` is meant to let
`.{name}.` reach the row it refers to, with the join added for you:
`opportunities.owner.name` through `owner_id`, chained
(`order_items.order.user.name`), through a role key
(`accounts.manager.name` for `manager_user_id`) and to the same table
(`employees.manager.manager.name`), as a `LEFT JOIN` that is reused by every
reference. Today no join is added: the dotted name is written to the SQL as
it stands and the database refuses it (no error from the compiler). Write
the join.

<!-- spec: planned dot-traversal -->
```asql
from opportunities
  select
    opportunities.amount,
    opportunities.owner.name,
    opportunities.owner.email
```

<!-- spec: planned dot-traversal -->
```asql
from opportunities
  group by owner.name ( sum(amount) as total_pipeline )
```

---

## 8. Dates & Time

Dates are one of the most important features in analytics. ASQL provides a clean, intuitive, and portable date syntax that compiles to the right dialect-specific SQL.

### 8.1 Date Literals

ASQL uses the `@` prefix for date literals:

```asql
from users
  where signup_date >= @2024-01-01

from orders
  where order_date between @2024-01-01 and @2024-12-31
```

The `@` prefix distinguishes dates from strings and is clean and unambiguous.

### 8.2 Time Truncation Functions

ASQL provides simple time truncation functions for grouping and time series:

<!-- spec: expressions from orders -->
```asql
year(created_at)      -- Truncate to year start: 2025-01-01
month(created_at)     -- Truncate to month start: 2025-01-01
week(created_at)      -- Truncate to week start: 2025-01-06
day(created_at)       -- Truncate to day: 2025-01-15
hour(created_at)      -- Truncate to hour: 2025-01-15 14:00:00
quarter(created_at)   -- Truncate to quarter start
```

The space and underscore forms of section 4.13 work here too: `month created_at` and `month_created_at` are `month(created_at)`.

SQLite has no `DATE_TRUNC`; there a truncation is `DATE(x, 'start of month')` and its kin (`STRFTIME` for the units finer than a day), which give the same dates as text.

### 8.3 Date Part Extraction

Extracting date parts (day of week, week of year, etc.) uses natural language phrases:

<!-- spec: expressions from orders -->
```asql
day of week created_at        -- 0-6 (0 = Sunday, 6 = Saturday)
day of month created_at       -- 1-31 (which day of the month)
day of year created_at        -- 1-366 (which day of the year)
week of year created_at       -- 1-53 (the ISO 8601 week)
month of year created_at      -- 1-12 (which month)
quarter of year created_at    -- 1-4 (which quarter)
```

**Function equivalents** (same behavior):
<!-- spec: expressions from orders -->
```asql
day_of_week(created_at)
day_of_month(created_at)
day_of_year(created_at)
week_of_year(created_at)
month_of_year(created_at)
quarter_of_year(created_at)
```

**The same number on every database.** `week of year` (and `week_of_year(d)`) is the ISO 8601 week: weeks start on Monday and week 1 is the one with the year's first Thursday, so January 1 can be in week 52 or 53 and December 31 in week 1. It does not follow `week_start`, a database's own week numbering (MySQL's `WEEK()`, SQL Server's `DATEPART(week)` and BigQuery's `WEEK` count from Sunday) or a session setting (Snowflake's `WEEK_OF_YEAR_POLICY`): each target gets its ISO form (`EXTRACT(ISOWEEK ...)`, `WEEKISO`, `WEEKOFYEAR`, `DATEPART(ISO_WEEK, ...)`, `TO_CHAR(d, 'IW')`). `day of week` is 0 on Sunday whatever the session's first day is (SQL Server's `DATEFIRST`, Snowflake's `WEEK_START`, Oracle's territory). A dialect with no entry in `asql/stdlib/targets/date_parts.py` gets the SQL standard's `EXTRACT` for the fields the standard has (year, month, day, hour, minute, second) and is refused `week of year` and `day of week` (`ERR-TARGET-NOT-COVERED`), which every database numbers its own way. A quarter or a day of the year is the same number wherever a database has it, and is written as sqlglot writes that dialect's `EXTRACT`.

`EXTRACT(WEEK FROM d)` and `EXTRACT(DOW FROM d)` written as SQL are the database's own week and weekday numbers, passed as they stand. SQL read from a database is written the same way: its `EXTRACT(WEEK ...)`, `DATEPART(week, ...)` and `WEEK()` stay `EXTRACT(WEEK FROM d)`, and only a function that is the ISO week by name (`WEEKOFYEAR`) is written `week of year`. BigQuery's `EXTRACT(WEEK(MONDAY) FROM d)` has no ASQL spelling and is refused.

**Example usage:**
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

**Distinction from truncation:**
- `month(created_at)` → `2025-01-01` (truncated date, for time series)
- `month of year created_at` → `1` (integer, for "all Januaries")

### 8.4 Date Arithmetic

Adding or subtracting from dates uses clean inline syntax:

<!-- spec: expressions from orders -->
```asql
order_date + 7 days
order_date - 1 month
order_date + 2 weeks
created_at + 24 hours
updated_at - 90 minutes
```

**Singular/plural both work:**
<!-- spec: expressions from orders -->
```asql
order_date + 1 day           -- singular
order_date + 7 days          -- plural
```

**Compiles to** the target's own interval:
```sql
-- PostgreSQL, Snowflake, Redshift
order_date + INTERVAL '7 DAY'

-- DuckDB, BigQuery, MySQL
order_date + INTERVAL '7' DAY
```

### 8.5 Date Difference

The whole units between two dates, written as their difference:

<!-- spec: expressions from orders -->
```asql
days(shipped_date - order_date)      -- whole days from order_date to shipped_date
months(shipped_date - order_date)
years(shipped_date - order_date)
hours(shipped_date - order_date)
weeks(shipped_date - order_date)
```

Every unit has one: `seconds`, `minutes`, `hours`, `days`, `weeks`, `months`, `quarters`, `years`. The argument is one subtraction; anything else is `ERR-UNIT-OF-DIFFERENCE` (to truncate a date, the function is the singular: `day(d)`).

**Alternative syntax**, the later date first:
<!-- spec: expressions from orders -->
```asql
days_between(shipped_date, order_date)
months_between(shipped_date, order_date)
```

All of these are `datediff(end, start, unit)`: the whole units elapsed, the same count on every database (see [What they count](#what-they-count)). `months_between` is not SQL's `MONTHS_BETWEEN`, which has a fraction.

**Example:**
```asql
from orders
  select
    days(shipped_date - order_date) as fulfillment_days,
    months(now() - created_at) as months_since_created
```

### 8.6 Relative Dates (`ago` and `from now`)

**Past dates with `ago`:**
```asql
from users
  where last_login >= 7 days ago

from orders
  where created_at >= 30 days ago
  where created_at >= 1 month ago
  where created_at >= 3 hours ago
```

**Future dates with `from now`:**
```asql
from orders
  where estimated_delivery <= 3 days from now

from orders
  where estimated_delivery <= 1 hour from now
```

**Compiles to:**
```sql
-- PostgreSQL
WHERE last_login >= CURRENT_TIMESTAMP - INTERVAL '7 DAY'
WHERE estimated_delivery <= CURRENT_TIMESTAMP + INTERVAL '3 DAY'
```

The units are the ones every date function takes: seconds, minutes, hours, days, weeks, months, quarters and years (`asql/units.py`). A quarter is written as three months (`2 quarters ago` is `6 months ago`), which every database has an interval for. A number of quarters that is not whole months (`1.5 quarters ago`) is refused (`ERR-QUARTERS-NOT-WHOLE-MONTHS`): a part of a month is not the same length of time on every database.

### 8.7 Time Since/Until Patterns

ASQL provides three equivalent syntaxes for calculating time differences:

**Syntax variants (all equivalent):**
<!-- spec: expressions from orders -->
```asql
-- Function call syntax (recommended)
days_since(created_at)
months_until(estimated_delivery)

-- Space notation (natural language)
days since created_at
months until estimated_delivery

-- Underscore alias (compact)
days_since_created_at
months_until_estimated_delivery
```

**Available functions:**
| Since (time elapsed) | Until (time remaining) |
|---------------------|------------------------|
| `days_since(col)` | `days_until(col)` |
| `weeks_since(col)` | `weeks_until(col)` |
| `months_since(col)` | `months_until(col)` |
| `quarters_since(col)` | `quarters_until(col)` |
| `years_since(col)` | `years_until(col)` |
| `hours_since(col)` | `hours_until(col)` |
| `minutes_since(col)` | `minutes_until(col)` |
| `seconds_since(col)` | `seconds_until(col)` |

#### What they count

A date difference is the number of **whole units elapsed** from the earlier instant to the later one, and it is the same on DuckDB, PostgreSQL, Redshift, Snowflake, BigQuery, MySQL, SQLite, SQL Server, Oracle, ClickHouse, Trino (Presto, Athena), Spark and Databricks. For a dialect ASQL has no entry for, a date difference is refused (`ERR-TARGET-NOT-COVERED`): the SQL standard has none to fall back on, and a database's own `DATEDIFF` may count the unit boundaries crossed, as SQL Server's and ClickHouse's do. `months_since(d)` for January 31, evaluated on February 1, is 0, not 1: a month has not passed. December 31 to January 1 is 0 years, and 36 hours is 1 day. A difference in the other direction is negative and truncates toward zero (36 hours back is -1 day).

- Seconds, minutes, hours, days and weeks come from the elapsed time: a day is 24 hours, a week is 7 days.
- A month is complete once the later instant reaches the earlier one's day of the month and time of day. January 31 to February 29 is 0 months; to March 1 it is 1.
- Quarters are whole months divided by 3, and years whole months divided by 12: February 29, 2024 to February 28, 2025 is 11 months, 3 quarters and 0 years.

`datediff(end, start, unit)` is the same count between any two values (`datediff(shipped_at, ordered_at, day)`); `days_since(x)` is `datediff(now(), x, day)`. Each database gets the SQL that produces this count, which is not always its own `DATEDIFF`: DuckDB's, Snowflake's and Redshift's count the unit boundaries crossed (December 31 to January 1 is 1 year there). A database's own spelling written in ASQL means the same thing: `date_diff('day', s, e)` is the whole days from `s` to `e`, not DuckDB's count of midnights. For the boundaries crossed, take the difference of the truncated values: `datediff(month(e), month(s), month)`.

The unit goes last (`datediff(e, s, day)`) or first (`datediff('day', s, e)`), as a word or a string; a string may be any spelling (`'days'`, `'dd'`), a word is the unit's name or its plural and never an abbreviation, because `d` and `c` are also what columns are called: `datediff(e, s, d)` is refused (`ERR-DATEDIFF-NO-UNIT`), and `datediff(e, s, 'd')` is days. A call with three arguments needs one; `decade`, `century`, `millennium` and the sub-second units are accepted and left to the database's own date difference. When both the first and the last argument name a unit (`datediff(day, a, quarter)`, with columns called `day` and `quarter`), the call is refused (`ERR-DATEDIFF-TWO-UNITS`): write the unit as a string, or qualify the column (`t.day`).

Converting SQL to ASQL keeps the count of the database the SQL was written for. `asql.transpile(sql, read="snowflake", write="asql")` knows from each database's reference which of its functions count boundaries (the `DATEDIFF` of DuckDB, Snowflake, Redshift, SQL Server and ClickHouse, BigQuery's `DATE_DIFF` and `DATETIME_DIFF`, the two-argument `DATEDIFF` of MySQL and Databricks) and which count whole units (Databricks' three-argument `DATEDIFF`, BigQuery's `TIMESTAMP_DIFF`, MySQL's `TIMESTAMPDIFF`), and prints a boundary count as the difference of the truncated values. Weeks follow the source: SQL Server's start on Sunday (`week_sunday`), DuckDB's are the days crossed over seven. A function of a database it has no entry for (Trino's `date_diff`, for one) is refused with an error that gives both spellings, and so is a boundary count in weeks whose week start the SQL does not say (Snowflake, Redshift, ClickHouse).

A difference in months or years evaluates each value several times on most databases, so a subquery or a call that returns a new value each time (`random()`, `uuid()`, `clock_timestamp()`) is refused there with an error: compute it in an earlier step and take the difference of that column. Any other expression is repeated as written. Since each level multiplies the SQL, month or year differences inside one another's operands are refused past two deep, with the same advice.

Not guaranteed to be equal across databases: a remainder under one second, the session time zone a value with a zone (such as `now()`) is read in when the other side has none, and the integer type of the result.

**Example usage:**
```asql
from users
  select
    name,
    days_since(last_login),           -- Function call
    months since signup_date,          -- Space notation
    years_since_created_at as tenure   -- Underscore alias

from orders
  where days_until(estimated_delivery) < 7
  -- or: where days until estimated_delivery < 7
  -- or: where days_until_estimated_delivery < 7
```

The SQL is whatever gives the count described above on the target, which is rarely its `DATEDIFF`: on PostgreSQL `days_since(x)` is the elapsed seconds over 86400, truncated, and `months_since(x)` is read off `AGE(now, x)`.

### 8.8 Week Start Configuration

**Default**: ISO 8601 standard (Monday = day 1)

<!-- spec: expressions from orders -->
```asql
week(created_at)              -- Default: ISO (Monday start)
week_monday(created_at)       -- Explicit Monday start
week_sunday(created_at)       -- US-style Sunday start

day of week created_at        -- 0 = Sunday, 6 = Saturday (not affected by week start)
```

`SET week_start = 'sunday'` makes `week()` start on Sunday for the query.

**Rationale**: ISO 8601 is the international standard. Most analytics/business contexts expect Monday start.

### 8.9 Timezone Handling

Use cast-like syntax with `::` for timezone conversion:

<!-- spec: expressions from orders -->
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

Short codes name their region's zone (`PST` → `America/Los_Angeles`, daylight
saving included); any other zone needs its quoted IANA name. See
[Dates & Time](syntax/dates.md#timezone-handling) for every dialect's output.

**Compiles to** (PostgreSQL):
```sql
created_at AT TIME ZONE 'America/Los_Angeles'
```

SQLite has no time zones: a `::zone` is refused there (`ERR-TARGET-NO-TIME-ZONES`).

### 8.10 Time Bucketing (Grouping)

Time bucketing is simply grouping by a time function:

```asql
from users
  group by month(created_at) ( # as signups )

from sales
  group by week(sale_date) ( sum(amount) as revenue )
```

### 8.11 Date Functions Quick Reference

| Operation | ASQL Syntax | Example |
|-----------|-------------|---------|
| Date literal | `@YYYY-MM-DD` | `@2025-01-15` |
| Truncation | `unit(col)` | `month(created_at)` |
| Extraction | `unit of period col` | `day of week created_at` |
| Arithmetic | `date + N unit` | `order_date + 7 days` |
| Difference | `units(end - start)` | `days(end - start)` |
| Relative past | `N unit ago` | `7 days ago` |
| Relative future | `N unit from now` | `3 days from now` |
| Time since | `unit_since(col)` or `unit since col` | `days_since(created_at)` |
| Time until | `unit_until(col)` or `unit until col` | `days_until(due_date)` |
| Timezone | `col::TZ` | `created_at::PST` |
| Week (Sunday) | `week_sunday(col)` | `week_sunday(created_at)` |

### 8.12 Default Time Fields & Conventions

Not implemented; see below.

### Planned / not implemented (section 8)

**Planned: a default time field.** A table's `created_at` is meant to be its
primary time field, used when a query does not name one, with a
`default_time:` entry in the model metadata to override it. Today nothing
reads either: every date function is given its column.

---

## 9. Filtering

### 9.1 Basic Filters

ASQL uses `where` instead of `filter` because it's more intuitive - "where" clearly means "filter in" (keep rows that match), whereas "filter" is ambiguous (filter in or filter out?).

```asql
from users
  where status = "active"
  where age >= 18
```

### 9.2 Multiple Conditions

Multiple conditions can be written in several ways:

**Separate where clauses:**
```asql
from opportunities
  where status = "open"
  where probability >= 50
  where stage != "prospecting"
```

**Using `and` on same line:**
```asql
from opportunities
  where status = "open" and probability >= 50 and stage != "prospecting"
```

**Tabbed indentation (multi-line):**
```asql
from opportunities
  where status = "open"
    and probability >= 50
    and stage != "prospecting"
```

**Using `or` (with parentheses for grouping):**
```asql
from opportunities
  where (status = "open" or status = "pending")
    and probability >= 50
```

All of these compile to SQL `WHERE` clauses. The pipeline approach makes complex conditions easier to read than nested SQL.

### 9.3 Alternative Syntax: `if`

Not implemented; see below.

### Planned / not implemented (section 9)

**Planned: `&` between conditions as `and`.** `&` inside an expression is
SQL's bitwise operator, which binds tighter than a comparison, so
`a = 1 & b >= 2` is `a = (1 & b) >= 2`: a comparison of a comparison,
refused today (`ERR-COMPARISON-CHAIN`). Write `and` (or `&&`).

<!-- spec: planned ampersand-as-and -->
```asql
from opportunities
  where status = "open" & probability >= 50 & stage != "prospecting"
```

**Planned: `if` as another word for `where`**, so a query reads "total
pipeline by stage if status is open". Today it is `ERR-UNKNOWN-STEP`.

<!-- spec: planned if-as-where -->
```asql
from opportunities
  group by stage ( sum(amount) as total )
  if status = "open"
```

---

## 10. Ordering

### 10.1 Basic Ordering

The `order by` clause sorts rows by one or more columns:

```asql
from users order by name
from users order by -age
```

**Descending order**: Use the `-` prefix for descending order:
- `order by name` → ascending (A-Z)
- `order by -name` → descending (Z-A)

### 10.2 Ordering by Function Calls

You can order by function calls using the `-` prefix for descending order:

```asql
from users order by month(created_at)
from users order by -updated_at
from events order by -year(created_at), event_name
```

**Examples:**
- `order by updated_at` → Sort by updated_at ascending
- `order by -updated_at` → Sort by updated_at descending (newest first)
- `order by -year(created_at), event_name` → Sort by year descending, then name ascending

This syntax makes it easy to order by computed values like date functions.

**The order lasts through the steps after it.** The rows stay in the order
of the last `order by` until the order ends: at `group by`, `spine`, a
`select` with an aggregate, `sample`, `pivot`, `unpivot`, a `distinct` of
rows without the keys, a set operation, a query in parentheses (which is
read as a table) and a `stash as` that a later `from` reads. Another
`order by` sorts the rows again. So `order by x limit 3 where y > 1`
returns its rows in the order of `x`. Where a step has to read the rows so
far as a table (a step after a `limit`, a `where` on a computed column),
the order is kept when every key is a column those rows have: under its
own name, the name a `select` gave it (`select created_at as day`), or the
name of the column computed as the same expression (`order by upper(name)
select id, upper(name)`). When the rows no longer have a key and are read
in that order (the query returns them, or a `limit`, `offset`, `distinct
on` or window reads them), the query is refused (`ERR-ORDER-NOT-KEPT`),
and the fix is the query with the key kept.

<!-- spec: whole -->
```asql
from orders
  order by created_at
  select id, amount, created_at
  limit 10
  where amount > 100
```

A query in parentheses is a table, which has no order: `from (from t order
by x) select prior(id)` gives `prior` no order to read
(`ERR-WINDOW-NEEDS-ORDER`); write the `order by` after the parentheses.

An `order by` that ends before any step read the rows in it did nothing
(`from orders order by amount group by status (# as n)`). The compiler warns (`WARN-ORDER-HAS-NO-EFFECT`)
and says where to write it instead. A `limit`, an `offset`, a `distinct on`
or a window in between reads the rows in the order, and then nothing is
said; a second `order by` takes the place of the first without a warning.

### 10.3 Multiple Order Columns

Multiple order columns are separated by commas:

```asql
from users order by -age, name
from sales order by -revenue, region, -sale_date
```

The `-` prefix applies only to the column immediately following it.

---

## 11. Settings & CTEs

### 11.1 Compile settings (`SET`)

ASQL supports SQL-style `SET` statements for **compile settings** (not CTE variables). The settings a query can set:

- `week_start` (string) — `"monday"` (the default) or `"sunday"`
- `relative_date_type` (string) — `"timestamp"` (the default) or `"date"`: what `7 days ago` counts from
- `auto_spine` (boolean) — Fill gaps for grouped dates without `spine by`
- `infer_join_keys` (boolean) — Join on the `{table}_id` convention when no schema is given
- `fanout_protection` (boolean) — Pre-aggregate many-side tables in supported grouped joins
- `alias_template` (string), `alias_prefixes` and `alias_templates` (mappings) — How auto-aliases are named
- `ignore_diagnostics` (string) — Warning codes not to report, separated by commas
- `include_transpilation_comments` (boolean) — Add explanatory comments about transformations
- `passthrough_comments` (boolean) — Preserve source comments in output

A name that is not a setting is `ERR-UNKNOWN-SETTING`. The target dialect is not one of them: it is the `write=` argument of `asql.transpile` (`--dialect` on the command line).

Examples:

```asql
SET week_start = 'sunday';

from orders
  where status = "active"
  limit 10
```

```asql
-- Enable explanatory comments for debugging/learning
SET include_transpilation_comments = true;
-- Strip source comments from output
SET passthrough_comments = false;

from orders
  spine by month(order_date) ( sum(amount) as revenue )
```

A setting whose value is a mapping is set one entry at a time, by its path:

```asql
SET alias_prefixes.count = 'num';
SET alias_templates.count = '{prefix}';

from orders
  group by customer_id ( count(*), sum(amount) )
```

Each `SET` adds its entry to the ones given before. A part of the path may
be quoted (`SET alias_prefixes."sum" = 'total'`). `SET alias_prefixes = ...`
(the mapping given one value) and a path into a setting that has no entries
(`SET week_start.x = ...`) are errors.

### 11.2 CTEs via `stash as`

ASQL can create reusable CTEs using `stash as`. This keeps CTEs close to where they’re defined and used.

**Basic usage (at the end):**
<!-- spec: whole -->
```asql
from users
  where status = "active"
  group by country ( # as total_users )
  select country, total_users
  stash as revenue

from revenue
  order by -total_users
```

**Using `stash as` in the middle of a pipeline:**
```asql
from users
  where status = "active"
  stash as active_users
  group by country ( # as total_users )
  order by -total_users
```

When `stash as` appears in the middle, it stashes everything before it as a CTE, then continues with the pipeline.

A `from` that follows a stash, after a blank line, continues the same statement and can read it (the first example). A stash lasts to the end of its statement: after a `;` it is gone.

**Benefits of `stash as`:**
- ✅ **Proximity**: CTEs are defined where they're used, often right before they're referenced
- ✅ **Clear chaining**: You can see the data flow clearly at the end of pipelines
- ✅ **Reusability**: A later `from` of the same statement can read the stashed CTE, more than once
- ✅ **Natural flow**: Fits naturally into the pipe syntax
- ✅ **Better readability**: You end with the name and use it right after, so your eyes don't have to jump around

SQL's own `with name as (...)` in front of a query makes a CTE too:

<!-- spec: whole -->
```asql
with active as (from users where status = "active")
from active
  group by country ( # as total_users )
```

**Reserved names.** The compiler names the stages it closes `__tmp1`,
`__tmp2`, ..., and a column it adds to a stage on a target without
`QUALIFY` `_o`, `_o2`, .... It never takes a name the query writes, nor,
given a `schema=`, a column of a table the query reads. Without a schema it
cannot see a table column that only a `*` reads: don't give tables columns
named `__tmpN` or `_oN`.

### Planned / not implemented (section 11)

**Planned: `SET dialect`.** The target is meant to be settable from the
query. Today `SET dialect = '...'` is refused (`ERR-NOT-IMPLEMENTED`): the
target is the `write=` argument (`--to` on the command line). To read
another database's functions in the query, write `SET extend_dialect`.

<!-- spec: planned set-dialect -->
```asql
SET dialect = 'postgres';
from orders
  where created_at >= 7 days ago
```

**Planned: a stash read by a later statement.** A CTE stashed in one
statement is meant to be readable in the ones after its `;`. Today a later
statement that reads it is refused (`ERR-NOT-IMPLEMENTED`). Leave the `;`
out, so the `from` continues the statement.

<!-- spec: planned stash-across-statements -->
```asql
from sales
  group by region ( sum(amount) as revenue )
  stash as use_this_later
  order by -revenue
  limit 10;

from use_this_later
  where revenue > 1000
  select region, revenue
```

**Planned: `set name = <query>`**, a query kept under a name. Not parsed;
`stash as` is the way to name one.

---

## 12. Functions

A SQL function is called as in SQL (`sum(amount)`, `date_trunc(...)`,
`substring(...)`), beside ASQL's own functions and shorthands described
elsewhere in this document; [Functions](reference/functions.md) lists them.

`def` gives a name to an expression, with or without parameters. It is
expanded where the query is compiled and creates nothing in the database;
see [Definitions](syntax/definitions.md).

```asql
def safe_divide(a, b) = a / nullif(b, 0)

from orders
  group by region (
    sum(amount) as revenue,
    sum(discount) as discounts
  )
  extend safe_divide(discounts, revenue) as discount_rate
```

---

## 13. Data Transformation Operators

ASQL provides built-in operators that replace common dbt macro patterns, making queries cleaner and more portable.

### 13.1 Column Set Operators

These operators manipulate column sets without needing to list every column.

#### `except` - Exclude Columns

Exclude specific columns from the result:

```asql
-- Exclude sensitive columns
from users
  except email, phone, password_hash

-- After a join, exclude from specific tables
from users
  & orders on users.id = orders.user_id
  except users.password_hash, orders.payment_method
```

**Compiles to**: `SELECT * EXCLUDE (email, phone, password_hash) FROM users` where the target can leave columns out of `*` (DuckDB, Snowflake, BigQuery's `EXCEPT`). For the others (PostgreSQL, MySQL, SQLite, ...) the columns are listed from the schema; without a schema that is `ERR-TARGET-STAR-NEEDS-SCHEMA`. The same holds for `rename` and `replace`.

#### `rename` - Rename Columns

Rename columns inline:

```asql
from users
  rename name as user_name, email as contact_email

-- Rename with table prefix after join
from users
  & orders on users.id = orders.user_id
  rename users.name as user_name
```

**Compiles to** (DuckDB): `SELECT * EXCLUDE (name, email), name AS user_name, email AS contact_email FROM users`

#### `replace` - Replace Column Values

Replace column values with new expressions:

```asql
from users
  replace name with upper(name)

-- Chained replacements (comma-separated)
from employees
  replace name with upper(name), email with lower(email), salary with round(salary, 2)

-- Or separate statements
from users
  replace name with upper(name)
  replace email with lower(email)
```

**Compiles to** (DuckDB): `SELECT * EXCLUDE (name, email, salary), UPPER(name) AS name, LOWER(email) AS email, ROUND(salary, 2) AS salary FROM employees`

After a join, `*` is one `table.*` per table, and what a step or a SQL
star modifier names goes to the star of its table: `except users.ssn`,
`rename users.id as user_id`, `replace users.name with upper(users.name)`,
`select * rename (users.id as user_id)`. A column with no table is
`ERR-STAR-COLUMN-NEEDS-TABLE`, and so is `select * replace (... as name)`:
its name is an alias and cannot say a table, so write it on the table's
star, `select users.* replace (upper(name) as name), orders.*`, or as the
`replace` step.

#### Combining Column Operators

```asql
from users
  except password_hash, internal_notes
  rename email as contact_email
  replace name with upper(name)
```

After a join, name the table in the first of them (`rename users.id as
user_id`); a later step reads the result of the one before it, where
`users.id` is no longer a name (`ERR-CLOSED-STAGE-REFERENCE`).

### 13.2 Deduplicate

`deduplicate by ... order by ...` is syntax sugar for the existing window pattern `per ... first by ...`.

```asql
from events
  deduplicate by user_id, event_type
  order by -created_at
```

Notes:
- `order by` is required (it defines which row is kept)
- This rewrites to: `per user_id, event_type first by -created_at`

### 13.3 Pivot / Unpivot / Explode

#### `pivot` - Rows to Columns

Transform row values into columns.

**Static Pivot (Explicit Values)**

When you know the pivot values at compile time, specify them explicitly:

```asql
-- Pivot with explicit values
from sales
  pivot sum(amount) by category values ("Electronics", "Clothing", "Food")

-- Non-aggregate pivot (uses MAX)
from sales
  pivot amount by category values ("A", "B", "C")
```

Pivot is written with the target's `PIVOT`. A target that has none (PostgreSQL, MySQL, SQLite) is refused with `ERR-TARGET-NO-PIVOT`.

#### `unpivot` - Columns to Rows

Transform columns into rows:

```asql
from monthly_metrics
  unpivot jan, feb, mar, apr into month, value
```

**Compiles to**: the target's `UNPIVOT(value FOR month IN (jan, feb, mar, apr))` (DuckDB, Snowflake, BigQuery). A target that has none (PostgreSQL, MySQL, SQLite, Trino) is refused with `ERR-TARGET-UNSUPPORTED`.

#### `explode` - Array to Rows

Expand array-typed columns into multiple rows:

```asql
-- Explode array column
from posts
  explode tags as tag

-- Split string and explode
from posts
  explode split(title, ' ') as word
```

**Compiles to**:
- **PostgreSQL/DuckDB**: `CROSS JOIN UNNEST(tags) AS tag(tag)`
- **BigQuery**: `CROSS JOIN UNNEST(tags) AS tag`
- **Snowflake**: `CROSS JOIN TABLE(FLATTEN(INPUT => tags)) AS tag(seq, key, path, index, tag, this)`

This is the inverse of `array_agg()`.

### 13.4 Date Spine / Series

Not implemented; see the end of this section.

### 13.5 Union with Schema Alignment

Not implemented; see the end of this section.

### 13.6 Surrogate Keys

ASQL provides `key(col1, col2, ...)` to generate deterministic surrogate keys (inspired by dbt_utils).

```asql
from orders
  select key(user_id, order_id) as order_key
```

**Semantics**:
- Deterministic hashing with delimiter injection between values
- Consistent NULL handling (NULLs become empty strings before hashing)
- Type normalization (values are cast to strings before concatenation)

**Compiles to** (DuckDB):
`MD5(COALESCE(CAST(user_id AS TEXT), '') || '||' || COALESCE(CAST(order_id AS TEXT), ''))`

### 13.7 Operator Quick Reference

| Operator | Purpose | Example |
|----------|---------|---------|
| `except` | Exclude columns | `except email, phone` |
| `rename` | Rename columns | `rename id as user_id` |
| `replace` | Replace column values | `replace name with upper(name)` |
| `pivot ... by ... values` | Rows to columns | `pivot sum(amount) by category values ('A', 'B')` |
| `unpivot ... into` | Columns to rows | `unpivot jan, feb into month, value` |
| `explode ... as` | Array to rows | `explode tags as tag` |

### Planned / not implemented (section 13)

**Planned: a dynamic pivot**, whose columns are the values the data has.
Today `pivot` needs its `values (...)` list; without one it is refused
(`ERR-NOT-IMPLEMENTED`).

<!-- spec: planned dynamic-pivot -->
```asql
from sales
  pivot sum(amount) by category
```

**Planned: `unpivot` on every dialect**, written as a `UNION ALL` where the
target has no `UNPIVOT`. Today such a target is refused
(`ERR-TARGET-UNSUPPORTED` on PostgreSQL, MySQL, SQLite and Trino).

**Planned: `date_spine(...)` and `series(...)` as table sources** (section
13.4) and **`union(...)` with schema alignment** (section 13.5). Neither is
parsed; `docs/spec_future.md` in the repository has the designs.

---

## 14. Cohort Analysis

Cohort analysis groups users by a shared characteristic (usually when they "started") and tracks their behavior over time. In ASQL, cohort analysis is straightforward using computed columns and GROUP BY - no special syntax needed.

### 14.1 The Core Pattern

Cohort analysis in ASQL is just computed columns + GROUP BY:

```asql
from events
join users
group by
  month(users.signup_date) as cohort,
  months_between(events.event_date, users.signup_date) as period
(
  count(distinct events.user_id) as active
)
order by cohort, period
```

ASQL's **alias reuse** lets you reference `cohort` immediately after defining it. No CTEs needed.

### 14.2 Why This Works

Traditional SQL requires CTEs because you can't reference a computed column in the same SELECT:

```sql
-- This DOESN'T work in SQL:
SELECT
  DATE_TRUNC('month', signup_date) AS cohort,
  DATEDIFF(month, cohort, event_date) AS period  -- ERROR!
FROM ...
```

ASQL's alias reuse handles this automatically - each alias becomes available to subsequent expressions.

### 14.3 Key Components

- **Cohort**: When each entity "started" (signup month, first purchase month, etc.)
- **Period**: Time elapsed since their cohort start (0 = start, 1 = first period after, etc.)
- **Cohort size**: How many entities in each cohort (for retention %)

### 14.4 Examples

**User Retention by Signup Cohort:**
```asql
from events
join users
group by
  month(users.signup_date) as cohort,
  months_between(events.event_date, users.signup_date) as period
(
  count(distinct events.user_id) as active
)
order by cohort, period
```

**Revenue Cohort with LTV:**
```asql
from orders
join customers
group by
  month(customers.first_order_date) as cohort,
  months_between(orders.order_date, customers.first_order_date) as period
(
  sum(orders.total) as revenue,
  count(distinct orders.customer_id) as customers
)
select *,
  first_value(customers) over (partition by cohort order by period) as cohort_size,
  sum(revenue) over (partition by cohort order by period) / cohort_size as ltv
order by cohort, period
```

**Retention with Percentages:**
```asql
from events
join users
group by
  month(users.signup_date) as cohort,
  months_between(events.event_date, users.signup_date) as period
(
  count(distinct events.user_id) as active
)
select *,
  first_value(active) over (partition by cohort order by period) as cohort_size,
  round(active::numeric / cohort_size * 100, 1) as retention_pct
where period between 0 and 12
order by cohort, period
```

**Segmented Cohorts:**
```asql
from events
join users
group by
  users.channel,
  month(users.signup_date) as cohort,
  months_between(events.event_date, users.signup_date) as period
(
  count(distinct events.user_id) as active
)
order by channel, cohort, period
```

### 14.5 Period Functions

ASQL provides date difference functions for period calculation:

| Function | Returns |
|----------|---------|
| `months_between(later, earlier)` | Whole months from `earlier` to `later` |
| `weeks_between(later, earlier)` | Whole weeks |
| `days_between(later, earlier)` | Whole days |

Or use explicit arithmetic: `datediff('month', signup_date, event_date)`

### 14.6 Gap Filling with Spine

For complete cohort matrices (showing 0 for periods with no activity), use `spine by`:

```asql
from events
join users
spine by
  month(users.signup_date) as cohort,
  months_between(events.event_date, users.signup_date) as period
(
  count(distinct events.user_id) as active
)
order by cohort, period
```

### Planned / not implemented (section 14)

**Planned: a window over a group column**, `first(active) over cohort` and
`running_sum(revenue) over cohort`, for "within each cohort, in period
order". Today `first(` outside a `group by` block is `ERR-MISSING-KEYWORD`.
Write SQL's window, as the examples above do: `first_value(active) over
(partition by cohort order by period)`.

<!-- spec: planned window-over-a-group-column -->
```asql
from events
join users
group by
  month(users.signup_date) as cohort,
  months_between(events.event_date, users.signup_date) as period
(
  count(distinct events.user_id) as active
)
select *,
  first(active) over cohort as cohort_size
```

---

## 15. Models (Optional Metadata)

**Philosophy**: ASQL does not need a model format of its own. A schema comes from:
1. dbt's `schema.yml` files or `manifest.json` (`Schema.from_dbt(path)`)
2. An `asql_schema.yml` that lists tables and relationships (`Schema.from_yaml(path)`, section 7.10)
3. Naming conventions, where neither says how two tables relate

If relationships are defined in dbt's `schema.yml`:

```yaml
models:
  - name: opportunities
    columns:
      - name: owner_id
        tests:
          - relationships:
              to: ref('owners')
              field: id
```

Then a join of the two tables needs no `on`:

```asql
from opportunities & owners
  group by owners.name ( sum(amount) as total_pipeline )
```

### Planned / not implemented (section 15)

**Planned: a model format with `default_time` and `links`** (`model users:
default_time: created_at, links: ...`). Nothing reads it; relationships go
in the `relationships:` list of `asql_schema.yml` (section 7.10), and there
is no default time field (section 8.12).

---

## 16. Nested Results (Optional)

Not implemented.

### Planned / not implemented (section 16)

**Planned: nested result shapes** (EdgeQL-style `select { ... }`). Today the
braces are `ERR-SYNTAX`.

<!-- spec: planned nested-results -->
```asql
from customers
| select {
    name,
    orders = from orders
      | where orders.customer_id = customers.id
      | select amount, status
  }
```

---

## 17. Indentation & Multi-line Queries

### 17.1 Indentation Rules

Every line must return a new table. For multi-line operations, indent:

```asql
from users
  where status = "active"
  where age >= 18
  group by country ( count() as count )
```

### 17.2 Nested Selects

A query in parentheses is a table: in `from`, in a join, or as a value.

```asql
from (from users where status = "active") as active
  group by country ( # as total_users )
```

---

## 18. Capitalization & Naming

### 18.1 Names Are Written As They Stand

A table or column name is written to the SQL in the case the query has it:
`from Users select Name` is `SELECT Name FROM Users`. Whether that finds the
table `users` is the database's rule for unquoted names (most fold them to
one case; a quoted or case-sensitive database does not). ASQL's own words
(`from`, `select`, function names) are not case-sensitive.

### 18.2 Case Handling Strategy

Not implemented; see the end of this section.

### 18.3 Column Name Conflicts

After a join with no `select`, the result is each table's columns, as one
`table.*` per table, so two columns of the same name stay apart and can be
named with their table in later steps.

**Examples**:

```asql
-- Simple join: SELECT * expands to users.*, orders.*
from users & orders on users.id = orders.user_id
-- → SELECT users.*, orders.* FROM users JOIN orders ON users.id = orders.user_id

-- Multiple joins: Expands to all table.* columns
from orders
  & customers on orders.customer_id = customers.id
  & order_items on orders.id = order_items.order_id
-- → SELECT orders.*, customers.*, order_items.* FROM ...

-- With aliases: Uses alias names
from users &? orders as o on users.id = o.user_id
-- → SELECT users.*, o.* FROM users LEFT JOIN orders AS o ON users.id = o.user_id

-- Explicit SELECT: No expansion (uses your explicit columns)
from users & orders on users.id = orders.user_id
select users.name, orders.amount
-- → SELECT users.name, orders.amount FROM users JOIN orders ON users.id = orders.user_id
```

**When Expansion Happens**:
- ✅ `SELECT *` with joins → Expanded to `table.*` for each table
- ❌ `SELECT *` without joins → Kept as `SELECT *`
- ❌ Explicit `SELECT` columns → No expansion (uses your columns)

The columns keep their own names: both `id` columns are in the result. Give them names of their own where the result needs them:

```asql
from users & orders on users.id = orders.user_id
select users.id as user_id, orders.id as order_id
```

### 18.4 Why Case-Safe is Good

Not implemented; see below.

### Planned / not implemented (section 18)

**Planned: case-safe names.** A query is meant to be writable in any naming
style (`from Users select firstName, createdAt`) and resolved against the
schema without regard to case or to the style of the name (`firstName` for
`first_name`), with the SQL written in the database's own names. The case
for it: databases use snake_case, frontends camelCase, APIs PascalCase, and
matching them by hand is a common source of errors; the risk is a hidden
typo, or a database that has both `UserId` and `user_id`. Today names are
written as they stand (section 18.1), with or without a schema, and a name
the database does not have is refused by the database (no error from the
compiler).

<!-- spec: planned case-safe-names -->
```asql
from Users
  select firstName, createdAt, user_id
  where status = "active"
```

---

## 19. Examples

### Example 1: Simple Analytic Query

```asql
from sales
  where extract(year from sale_date) = 2025
  group by region ( sum(amount) as revenue )
  order by -revenue
```

**Generated SQL:**
<!-- spec: output -->
```sql
SELECT region, SUM(amount) AS revenue
FROM sales
WHERE EXTRACT(YEAR FROM sale_date) = 2025
GROUP BY region
ORDER BY revenue DESC
```

### Example 2: Joins & Conditions

```asql
from opportunities
  & owners
  where owners.is_active
  group by owners.name ( sum(amount) as total_pipeline )
  order by -total_pipeline
```

### Example 3: Time Series

```asql
from events
  group by week(created_at) (
    #(distinct user_id) as active_users
  )
```

### Example 4: Natural Language Aggregates

```asql
from sales
  group by region (
    total of amount as revenue,
    average of amount as avg_sale
  )
```

### Example 5: Variables and Reuse

<!-- spec: whole -->
```asql
from users
  where status = "premium"
  stash as premium_users

from premium_users
  group by country ( # as total_users )
```

### Example 6: Complex Pipeline

```asql
from opportunities
  where status = "open"
  & owners
  where owners.is_active
  where stage != "prospecting"
  group by owners.name ( sum(amount) as total_pipeline )
  order by -total_pipeline
  limit 10
```

### Example 7: Date Grouping

```asql
from users
  group by month(created_at) ( # as signups )
  select month_created_at, signups
```

### Example 8: A Definition

```asql
def tenure_years(d) = years(now() - d)

from users
  group by country ( avg(tenure_years(created_at)) as avg_tenure )
```

### Example 9: Natural Language with "of"

```asql
from sales
  group by region (
    total amount as revenue,
    #(distinct customer_id) as customers,
    average amount as avg_order
  )
```

**Note on "as" order**: Keep SQL's order - `expression as alias`. So `total amount as revenue` reads correctly: "total amount, aliased as revenue". The natural language function names like `total amount` make it sound like they're already aliases, but they're expressions that need aliasing. In group by blocks, always use `expression as alias` format: `sum(amount) as revenue`, `# as total_users`, etc.

---

## 20. Compilation & Transpilation

### 20.1 Compilation Process

1. **Parse**: the ASQL text becomes a SQLGlot syntax tree. There is no step before the parser that rewrites the text.
2. **Rewrite**: passes over the tree do what SQL has no clause for (join conditions, auto-aliases, spines, fanout protection) and what one target needs written differently.
3. **Generate**: SQLGlot writes the tree as SQL for the target dialect.

[Architecture](architecture.md) describes the layers.

### 20.2 Steps and Stages

Steps are folded into one `SELECT` as far as SQL's own clause order allows:

```asql
from users
  where status = "active"
  group by country ( count() as count )
```

Becomes:

<!-- spec: output -->
```sql
SELECT country, COUNT() AS count
FROM users
WHERE status = 'active'
GROUP BY country
```

A step that cannot be part of the `SELECT` built so far (a `where` on the result of a `group by`, a `select` after a `select`) closes it as a CTE named `__tmp1`, `__tmp2`, ..., and reads from that:

```asql
from users
  where status = "active"
  group by country ( # as total )
  where total > 10
```

Becomes:

<!-- spec: output -->
```sql
WITH __tmp1 AS (
  SELECT country, COUNT(*) AS total
  FROM users
  WHERE status = 'active'
  GROUP BY country
)
SELECT * FROM __tmp1 WHERE total > 10
```

### 20.3 Target Dialects

The dialects ASQL gives its own meaning on (the ones the date and text
functions have an entry for): DuckDB, PostgreSQL, Redshift, Snowflake,
BigQuery, MySQL, SQLite, SQL Server, Oracle, ClickHouse, Trino (Presto,
Athena), Spark and Databricks. Any other SQLGlot dialect can be named as the
target; what ASQL cannot say there is refused with an `ERR-TARGET-...` code.
[Dialect Limitations](dialect-limitations.md) lists what each target lacks.

---

## 21. Implementation Roadmap

There is no dated roadmap. What the language is meant to have and does not
is in [section 23](#23-planned-not-implemented); `CHANGELOG.md` in the
repository says what each version changed.

---

## 22. Design Decisions & Rationale

### 22.1 Why Remove SELECT?

Traditional SQL requires `SELECT` at the start, but the columns you need often aren't known until the end of the query. ASQL's pipeline approach lets you build up the query naturally, with `select` appearing only when needed.

### 22.2 Why Indentation-Based Syntax?

Indentation-based syntax (with optional pipe operators) is cleaner and more natural than requiring explicit operators. It reads like a conversation: "from users, filter active ones, group by country, count them." The pipe operator (`|`) is available for those who prefer explicit flow markers.

### 22.3 Why Natural Language?

ASQL is pronounced "Ask-el" - it should feel like asking a question. Natural language syntax (`sum of amount`, `average of age`, `7 days ago`) makes queries readable to non-technical stakeholders while maintaining precision.

### 22.4 Why Case-Safe?

Database conventions (snake_case) conflict with frontend conventions (camelCase). Case-safe names (planned, section 18) are meant to remove that friction.

### 22.5 Why Convention Over Configuration?

ASQL follows a "convention over configuration" philosophy (inspired by frameworks like Rails and dbt):

- **Assumes good modeling**: If you follow standards (standardized column names like `created_at`, proper FK naming like `user_id`), ASQL infers relationships and defaults automatically
- **Encourages best practices**: By making standard patterns easy and non-standard patterns explicit, ASQL encourages good modeling
- **Reduces boilerplate**: Most joins don't need a condition when conventions are followed
- **Configurable when needed**: Everything can be overridden, but defaults work for 80% of cases
- **dbt-friendly**: Works seamlessly with dbt projects that follow dbt's modeling standards

**Example**: If you have `accounts.user_id` and a `users` table, ASQL infers the join. If you have `accounts.ownerUserRef`, you write the `on` condition or declare the relationship in the schema (encouraging you to rename it to `owner_id`).

### 22.6 Why Not Replace SQL?

ASQL transpiles to SQL, ensuring compatibility with existing tools, databases, and knowledge. It's an evolution, not a revolution. Maybe one day different databases will adopt ASQL or move toward it, just as JavaScript moved toward CoffeeScript's ideas (async/await, arrow functions, etc.).

---

## 23. Planned / not implemented

Everything this page describes that the compiler does not do, with what a
query that uses it gets today. "Refused" is an error from the compiler with
that code; "passed through" means the compiler raises no error and writes
SQL that the database then refuses or reads differently, which is the worse
of the two. Each row with an example is checked by
`tests/test_spec_examples.py`, so a row leaves this table when its feature
arrives.

| Feature | Section | Today |
|---|---|---|
| A singular table name, `user.name` for `users.name` <!-- singular-table-name --> | 2.2 | Passed through; the database refuses the name |
| `project` for `select` <!-- project --> | 3 | Refused: `ERR-UNKNOWN-STEP` |
| `string agg(...)` with a space <!-- string-agg-with-a-space --> | 4.13 | Refused: `ERR-UNCLOSED` |
| Auto-aliases `num_distinct_<col>`, `first_<col>`, `row_num` <!-- auto-alias-names --> | 5.1 | Named `num_<col>`, `arg_max_<col>`, and not named |
| A query as a question, `# of users`, `Sum of amount from sales` <!-- count-of-table --> | 5.5 | Refused: `ERR-UNEXPECTED-TOKEN` |
| `running amount` for `running_sum(amount)` <!-- running-shorthand --> | 5.7 | Passed through as a column `running` named `amount` |
| `first by` / `last by` without `per` <!-- first-without-per --> | 5.7 | Refused: `ERR-SYNTAX` |
| `rollup by`, `bucket by`, `aggregate by` for `group by` <!-- group-by-synonyms --> | 6.1 | Refused: `ERR-SYNTAX` |
| Natural language grouping, `Sum of revenue by region` <!-- natural-language-grouping --> | 6.3 | Refused: `ERR-SYNTAX` |
| `rollup(...)` and `cube(...)` as grouping keys <!-- rollup-and-cube --> | 6 | Refused: `ERR-NOT-IMPLEMENTED` |
| `guarantee(column, [values])` in a spine <!-- guarantee --> | 6.4 | Refused: `ERR-NOT-IMPLEMENTED` |
| Dot notation for foreign-key traversal, `orders.user.name` <!-- dot-traversal --> | 7.5–7.9 | Passed through; no join is added and the database refuses the name |
| A default time field (`created_at`, or `default_time:`) | 8.12 | Nothing reads it |
| `&` between conditions as `and` <!-- ampersand-as-and --> | 9.2 | Refused: `ERR-COMPARISON-CHAIN` |
| `if` for `where` <!-- if-as-where --> | 9.3 | Refused: `ERR-UNKNOWN-STEP` |
| `SET dialect = '...'` <!-- set-dialect --> | 11.1 | Refused: `ERR-NOT-IMPLEMENTED` |
| A stash read by a statement after its `;` <!-- stash-across-statements --> | 11.2 | Refused: `ERR-NOT-IMPLEMENTED` |
| `set name = <query>` | 11.1 | Not parsed |
| A dynamic pivot (no `values` list) <!-- dynamic-pivot --> | 13.3 | Refused: `ERR-NOT-IMPLEMENTED` |
| `unpivot` on a target without `UNPIVOT` | 13.3 | Refused: `ERR-TARGET-UNSUPPORTED` |
| `date_spine(...)` and `series(...)` as table sources | 13.4 | Not parsed |
| `union(...)` with schema alignment | 13.5 | Not parsed |
| A window over a group column, `first(x) over cohort` <!-- window-over-a-group-column --> | 14.4 | Refused: `ERR-MISSING-KEYWORD` |
| A model format with `default_time` and `links` | 15 | Nothing reads it |
| Nested result shapes, `select { ... }` <!-- nested-results --> | 16 | Refused: `ERR-SYNTAX` |
| Case-safe names, `firstName` for `first_name` <!-- case-safe-names --> | 18 | Passed through as written |

Designs that never were part of this page are in `docs/spec_future.md` in the repository.

---

## 24. Major Benefits of ASQL

### 24.1 Reduced Need for CTEs and Nested Queries

Traditional SQL often requires CTEs or nested subqueries to break down complex logic. ASQL's pipeline approach eliminates most of this need:

**SQL (requires CTE):**
```sql
WITH filtered_users AS (
  SELECT * FROM users WHERE is_active
),
grouped AS (
  SELECT country, COUNT(*) as total
  FROM filtered_users
  GROUP BY country
)
SELECT * FROM grouped ORDER BY total DESC;
```

**ASQL (no CTE needed):**
```asql
from users
  where is_active
  -- cleaned users by country
  group by country ( # as total_users )
  order by -total_users
```

The comment marks where you might have created a CTE in SQL, but the pipeline continues naturally.

### 24.2 More Readable Column Names

Natural language syntax makes column names more readable without needing explicit aliases:

**SQL:**
```sql
SELECT country, COUNT(*) as total_users, AVG(age) as avg_age
```

**ASQL:**
```asql
from users
  group by country ( # as total_users, average of age )
```

The aggregate without an alias names its own column: `average of age` is `avg_age`.

### 24.3 Less Boilerplate

- No need to write `SELECT` at the start when you don't know what columns you need yet
- No need for join conditions when keys follow conventions
- No need for verbose date extraction functions

### 24.4 Better for Analytics

- Time functions that work consistently across databases
- Natural language aggregations that read like questions
- Pipeline flow that matches analytical thinking
- Convention-based defaults that reduce configuration

---

## Appendix A: Grammar Sketch (Informal)

A sketch of the steps this page describes, not the parser's grammar
([Keywords](reference/keywords.md) is generated from the compiler and lists
every step):

```
statement := setting* definition* query

setting    := 'set' name ('.' name)* '=' literal ';'
definition := 'def' name ('(' name_list ')')? '=' expression

query := from_clause step*

from_clause := 'from' source (join_op source ('as' name)? ('on' expression)?)*
source      := table_name | '(' query ')'
join_op     := '&' | '&?' | '?&' | '?&?' | '*' | 'join' | 'left join' | ...

step := '|'? ( 'where' expression
             | 'group' 'by' expression_list ('(' aggregate_list ')')?
             | 'spine' 'by' expression_list '(' aggregate_list ')'
             | join_op source ('as' name)? ('on' expression)?
             | 'select' column_list
             | 'order' 'by' ('-'? expression)+
             | 'limit' number
             | 'stash' 'as' name
             | sugar_step )          -- section 13, 'per', 'extend', 'sample'

aggregate := expression ('as' name)?
           | '#' | '#' column | '##' column | '#(' expression ')'
           | aggregate_func 'of'? column
```

---

## Appendix B: Comparison with Other Languages

| Feature | SQL | PRQL | Malloy | ASQL |
|---------|-----|------|--------|------|
| Pipe syntax | ❌ | ✅ | ✅ | ✅ |
| Model layer | ❌ | ❌ | ✅ | ✅ (optional) |
| Natural language | ❌ | ❌ | ✅ | ✅ |
| Smart joins | ❌ | ❌ | ✅ | ✅ |
| Time bucketing | Manual | Manual | ✅ | ✅ |
| Transpiles to SQL | N/A | ✅ | ✅ | ✅ |

---

## References & Inspiration

- **PRQL**: Pipeline structure, group by blocks
- **KQL**: Verb syntax (filter, project, summarize), pipeline operators
- **Malloy**: Model layer, measures/dimensions, time bucketing concept (ASQL uses simpler `month()`, `year()` functions rather than Malloy's `time_bucket()` function), default_time concept (planned)
- **EdgeQL**: Dot traversal for relationships, nested result shapes (both planned)
- **FunSQL**: Composable variables and reusable fragments
- **Google Pipe-SQL**: Compatibility mindset, additive approach
- **SQLGlot**: Transpilation engine and SQL parsing

---

**End of Specification**
