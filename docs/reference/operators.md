---
description: "Every ASQL operator in one table per kind: comparison, logical, arithmetic, null handling, casts, joins, ordering and the count shorthand."
---

# Operators Reference

Complete reference of ASQL operators.

## Comparison Operators

| Operator | Description | Example |
|----------|-------------|---------|
| `=` | Equals | `where status = "active"` |
| `==` | Equals (alternative) | `where status == "active"` |
| `!=` | Not equals | `where status != "cancelled"` |
| `<` | Less than | `where age < 18` |
| `>` | Greater than | `where amount > 100` |
| `<=` | Less than or equal | `where age <= 65` |
| `>=` | Greater than or equal | `where amount >= 1000` |

Both `=` and `==` work for equality. Use whichever feels natural.

---

## Null Operators

| Operator | Description | Example |
|----------|-------------|---------|
| `is null` | Check if null | `where email is null` |
| `is not null` | Check if not null | `where phone is not null` |

---

## Membership Operators

| Operator | Description | Example |
|----------|-------------|---------|
| `in` | Value in list | `where status in ("a", "b")` |
| `not in` | Value not in list | `where country not in ("XX")` |

```asql
where status in ("pending", "active", "shipped")
where category not in ("archived", "deleted")
```

---

## Logical Operators

| Operator | Description | Example |
|----------|-------------|---------|
| `and` | Logical AND | `where a = 1 and b = 2` |
| `or` | Logical OR | `where a = 1 or a = 2` |
| `not` | Logical NOT | `where not is_deleted` |
| `&&` | Alternative AND | `where a = 1 && b = 2` |

Use parentheses for complex conditions:

```asql
where (status = "active" or status = "pending")
  and not is_deleted
```

---

## Arithmetic Operators

| Operator | Description | Example |
|----------|-------------|---------|
| `+` | Addition | `price + tax` |
| `-` | Subtraction | `total - discount` |
| `*` | Multiplication | `quantity * price` |
| `/` | Division | `total / count` |
| `%` | Modulo | `id % 100` |
| `div` | Integer division, truncated toward zero | `months div 12` |

---

## Nullish Coalescing Operator

| Operator | Description | Example |
|----------|-------------|---------|
| `??` | Null coalesce | `value ?? 0` |

Returns the left operand if not null, otherwise the right operand.

```asql
name ?? "Unknown"                           -- Single fallback
primary_phone ?? mobile_phone ?? "N/A"      -- Chained
(amount ?? 0) > 100                         -- In conditions
```

Compiles to `COALESCE()` in SQL.

---

## Type Cast Operator

| Operator | Description | Example |
|----------|-------------|---------|
| `::` | Type cast | `value::INTEGER` |

Standard cast (errors on failure):

```asql
value::INTEGER
timestamp::DATE
amount::DECIMAL(10,2)
```

Safe cast (returns NULL on failure) is the function `try_cast`. It compiles to `TRY_CAST` on DuckDB, Snowflake and Redshift and `SAFE_CAST` on BigQuery. PostgreSQL, MySQL and SQLite have no such cast, and `try_cast` raises `ERR-TARGET-NO-TRY-CAST` there (see [Dialect Limitations](../dialect-limitations.md)). A `?` suffix on the type is not implemented.

```asql
try_cast(value as INTEGER)        -- NULL if cast fails
try_cast(value as INTEGER) ?? 0   -- With default
```

Supported types:
- Numeric: `INT`, `INTEGER`, `BIGINT`, `FLOAT`, `DOUBLE`, `DECIMAL`, `NUMERIC`
- String: `VARCHAR`, `CHAR`, `TEXT`, `STRING`
- Date/Time: `DATE`, `TIMESTAMP`, `TIMESTAMP_NTZ`, `TIME`
- Boolean: `BOOLEAN`, `BOOL`

---

## Join Operators

| Operator | Join Type | SQL Equivalent |
|----------|-----------|----------------|
| `&` | Inner join | `INNER JOIN` |
| `&?` | Left join | `LEFT JOIN` |
| `?&` | Right join | `RIGHT JOIN` |
| `?&?` | Full outer join | `FULL OUTER JOIN` |
| `*` | Cross join | `CROSS JOIN` |

**Mnemonic**: `?` marks the side that might be NULL.

```asql
from orders & customers on orders.customer_id = customers.id     -- Inner
from orders &? customers on orders.customer_id = customers.id    -- Left
from orders ?& customers on orders.customer_id = customers.id    -- Right
from orders ?&? customers on orders.customer_id = customers.id   -- Full
from products * colors                                            -- Cross
```

---

## Order Operator

| Operator | Description | Example |
|----------|-------------|---------|
| `-column` | Descending order | `order by -created_at` |

The `-` prefix indicates descending order:

```asql
order by name               -- Ascending (A-Z)
order by -name              -- Descending (Z-A)
order by -amount, name      -- Amount DESC, then name ASC
```

---

## Count Shorthand (`#`, `##`, `uniq`)

| Operator | Description | SQL Equivalent |
|----------|-------------|----------------|
| `#` | Count all rows | `COUNT(*)` |
| `#*` or `# *` | Explicit row count | `COUNT(*)` |
| `#col` or `# col` | Count column | `COUNT(col)` |
| `#(col)` | Count column (parens) | `COUNT(col)` |
| `##col` or `## col` | Distinct count | `COUNT(DISTINCT col)` |
| `#(distinct col)` | Explicit distinct | `COUNT(DISTINCT col)` |
| `uniq(col)` | Distinct count function | `COUNT(DISTINCT col)` |
| `uniq col` | Distinct (space notation) | `COUNT(DISTINCT col)` |

Use `#` for simple counts, `##` (double hash) or `uniq()` for distinct counts:

```asql
# as total_rows                    -- COUNT(*)
#email as with_email               -- COUNT(email)
##customer_id as unique_customers  -- COUNT(DISTINCT customer_id)
uniq(user_id) as unique_users      -- COUNT(DISTINCT user_id)
```

---

## String Matching Operators

ASQL provides intuitive string matching operators that are more readable than SQL's `LIKE` syntax.

This table is generated from the compiler's registry.

<!-- asql:operators infix -->

The value is text, not a pattern: `%` and `_` in it are those characters,
and the case counts. The case-insensitive operators lower both sides,
`LOWER(column) LIKE LOWER(pattern)`, on every dialect. See
[the spec](../spec.md#45-string-matching-operators) for the SQL each
database gets.

### Examples

**Case-sensitive operators:**
```asql
where email contains "@gmail.com"
where name starts with "John"
where filename ends with ".pdf"
```

**Case-insensitive operators:**
```asql
where email icontains "gmail"
where name istarts with "john"
where filename iends with ".pdf"
```

**Regular expressions:**
```asql
where email matches "@gmail\.com$"
where phone matches "^555-[0-9]{3}-[0-9]{4}$"
```

**With logical operators:**
```asql
where email contains "@gmail.com" and status == "active"
where name starts with "John" or name starts with "Jane"
```

**With function calls:**
```asql
where upper(name) contains "JOHN"
where (email ?? "") contains "@"
```

**Note**: `matches` takes a regular expression, not a LIKE pattern; for `%` and `_` wildcards write `like`.

---

## Date Operators

### Date Parts

Each gives a number; `month(d)` and the other [date truncation functions](functions.md#date-truncation-functions) give a date. This table is generated from the compiler's registry.

<!-- asql:operators prefix -->

### Date Literal

| Syntax | Description | Example |
|--------|-------------|---------|
| `@YYYY-MM-DD` | Date literal | `@2024-01-15` |
| `@YYYY-MM-DDTHH:MM:SS` | Timestamp | `@2024-01-15T10:30:00` |

```asql
where order_date >= @2024-01-01
where created_at < @2024-12-31T23:59:59
```

### Date Arithmetic

| Syntax | Description | Example |
|--------|-------------|---------|
| `date + N unit` | Add interval | `order_date + 7 days` |
| `date - N unit` | Subtract interval | `created_at - 1 month` |

```asql
order_date + 7 days
created_at - 2 weeks
due_date + 1 month
```

### Relative Dates

| Syntax | Description | Example |
|--------|-------------|---------|
| `N unit ago` | Past relative | `7 days ago` |
| `N unit from now` | Future relative | `3 days from now` |

```asql
where created_at >= 30 days ago
where due_date <= 7 days from now
```

---

## Operator Precedence

From highest to lowest:

1. `::` (type cast)
2. `*`, `/`, `%` (multiplication, division, modulo)
3. `+`, `-` (addition, subtraction)
4. `=`, `!=`, `<`, `>`, `<=`, `>=` (comparison)
5. `??` (nullish coalescing)
6. `not` (logical NOT)
7. `and`, `&&` (logical AND)
8. `or` (logical OR)

Use parentheses when precedence is unclear:

```asql
where (amount ?? 0) > 100
where (a = 1 or b = 2) and not c = 3
```

---

## See Also

- **[Functions Reference](functions.md)** — All functions
- **[Expressions](../syntax/expressions.md)** — Using operators in expressions
- **[Joins](../syntax/joins.md)** — Join operator details
