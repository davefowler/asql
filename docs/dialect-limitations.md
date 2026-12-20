---
description: "The ASQL features that behave differently or are not supported on some SQL dialects, with the affected dialects and the known edge cases."
---

# ASQL Dialect Limitations

This document tracks features that have inconsistent behavior or limited support across SQL dialects.

---

## Features with Limited Dialect Support

### 1. Column Operators (`except`, `rename`, `replace`)

**Tracking**: [Issue #80](https://github.com/davefowler/asql/issues/80) - Schema-aware fallback planned

**Features**:
- `except col1, col2` - exclude columns from result
- `rename old as new` - rename columns
- `replace col with expr` - replace column values
- `select *, expr as col` - column override

```asql-play
from users
  except password_hash
  rename id as user_id
  replace name with upper(name)
```

**Compiles to**:
- BigQuery: `SELECT * EXCEPT(password, id, name), id AS user_id, upper(name) AS name FROM users` ✅
- Snowflake: `SELECT * EXCLUDE(...), ... FROM users` ✅
- DuckDB: `SELECT * EXCLUDE(...), ... FROM users` ✅
- PostgreSQL: ❌ **Not supported** - no `EXCEPT`/`EXCLUDE` syntax
- MySQL: ❌ **Not supported**
- SQLite: ❌ **Not supported**
- Redshift: ❌ **Not supported**

**Workaround for unsupported dialects**: List columns explicitly instead of using `*`.

---

### 2. `try_cast`

**Feature**: `try_cast(x as type)` returns NULL where a plain cast would fail.

```asql
from events
  select try_cast(value as int) as n
```

**Compiles to**:
- DuckDB: `TRY_CAST(value AS INT)` ✅
- BigQuery: `SAFE_CAST(value AS INT64)` ✅
- Redshift: `TRY_CAST(value AS INTEGER)` ✅
- Snowflake: `TRY_CAST(CAST(value AS VARCHAR) AS INT)` ✅ (Snowflake's `TRY_CAST` takes text only, so an argument that is not known to be text is cast to text first; a string literal, a `::text` cast or a concatenation is passed as written)
- PostgreSQL: ❌ **Not supported** - raises `ERR-TARGET-NO-TRY-CAST` (an `ASQLDialectError`)
- MySQL: ❌ **Not supported** - raises `ERR-TARGET-NO-TRY-CAST` (an `ASQLDialectError`)
- SQLite: ❌ **Not supported** - raises `ERR-TARGET-NO-TRY-CAST` (an `ASQLDialectError`)

These databases have no cast that returns NULL on failure. ASQL raises instead of compiling to `CAST`, which on PostgreSQL and MySQL would fail on the rows `try_cast` is there for, and on SQLite would turn them into 0 (`CAST('abc' AS INTEGER)` is 0 there, `CAST('12abc' AS INTEGER)` is 12).

**Workaround for unsupported dialects**: Use a plain cast (`value::int`) where the input is known to be clean, or test the value first (`value matches '^-?[0-9]+$' ? value::int : null`). On SQLite, whose stock build has no regular expressions, test an integer with `value::int::text = value ? value::int : null`, which keeps text that is exactly an integer. The error message says the same, with the cast as it was written.

---

## Features with Known Edge Cases

### 3. Spine with GROUPING SETS / ROLLUP / CUBE

**Feature**: ASQL's `spine by` adds gap-filling for date truncations in GROUP BY.

**Issue**: Spine may produce unexpected results with advanced grouping operations:

```asql
-- This may not work correctly
from sales
spine by rollup(year(date), month(date)) (
  sum(amount) ?? 0 as revenue
)
```

**Problem**:
- ROLLUP/CUBE produce NULL values with special meaning (subtotals, grand totals)
- Spine date range detection may not account for these NULL patterns
- The cross-join of spine values with ROLLUP patterns can produce invalid combinations

**Current behavior**: Spine attempts to handle ROLLUP/CUBE by including NULL in spines and filtering invalid patterns, but this is not fully tested with all edge cases.

**Workaround**: `rollup(...)` and `cube(...)` are not grouping keys of a
`group by` step (`ERR-NOT-IMPLEMENTED`). Write the query SELECT-first, where
SQL's own `GROUP BY` is read:

```asql
select year(date) as year, month(date) as month, sum(amount) as revenue
from sales
group by rollup (year(date), month(date))
```

---

## Dialect Feature Matrix

| Feature | BigQuery | Snowflake | DuckDB | PostgreSQL | MySQL | SQLite | Redshift |
|---------|----------|-----------|--------|------------|-------|--------|----------|
| Column operators (`except`, `rename`, `replace`) | ✅ | ✅ | ✅ | ❌ | ❌ | ❌ | ❌ |
| `try_cast` | ✅ | ✅ | ✅ | ❌ | ❌ | ❌ | ✅ |
| `fill_forward` / `fill_backward` | ✅ | ✅ | ✅ | ❌ `ERR-TARGET-NO-FILL` | ❌ | ❌ | ✅ |
| `explode` | ✅ | ✅ | ✅ | ✅ | ⚠️ | ❌ `ERR-TARGET-NO-EXPLODE` | ✅ |
| `spine by` (basic) | ✅ | ✅ | ✅ | ✅ | ✅ | ❌ | ✅ |
| `spine by` with ROLLUP/CUBE | ⚠️ | ⚠️ | ⚠️ | ⚠️ | ⚠️ | ❌ | ⚠️ |
| `generate_series` for spines | ✅ | ✅ | ✅ | ✅ | ❌ | ❌ | ✅ |
| Slice syntax `[1:5]` | 🐛 | 🐛 | ✅ | 🐛 | 🐛 | 🐛 | 🐛 |

Legend:
- ✅ Fully supported
- ⚠️ Partial support / edge cases
- ❌ Not supported
- 🐛 Bug - documented but broken (see Known Bugs section)

---

## Known Bugs (Documented but Broken)

These features are documented in the spec but have broken implementations for certain dialects.

### 4. Slice Syntax `[start:end]` 🐛

**Tracking**: [Issue #77](https://github.com/davefowler/asql/issues/77)

**Feature**: Python-style string/array slicing

```asql
from users
  select email[1:5] as prefix
```

**Current behavior**:

| Dialect | Output | Works? |
|---------|--------|--------|
| DuckDB | `email[1 : 5]` | ✅ Native support |
| PostgreSQL | `email[1 : 5]` | ❌ Invalid (Postgres uses `[]` for arrays only) |
| Snowflake | `email[GET_PATH(1, '5')]` | ❌ Completely wrong |
| BigQuery | `email[1 : 5]` | ❌ Invalid for strings |
| MySQL | `email[1 : 5]` | ❌ Invalid syntax |

**Fix planned**: Convert to `SUBSTRING()` in preparser, let SQLGlot handle dialect-specific output.

**Workaround**: Use `SUBSTRING()` directly:

```asql
from users
  select substring(email, 1, 5) as prefix
```

---

## Reporting Issues

If you encounter dialect-specific issues:

1. Note which dialect you're using
2. Provide the ASQL query
3. Show the generated SQL
4. Describe the expected vs actual behavior

Open an issue at: https://github.com/davefowler/asql/issues

---

## Future Improvements

- [ ] Add compile-time warnings for features not supported by target dialect - [Issue #81](https://github.com/davefowler/asql/issues/81)
- [ ] Implement column expansion fallback for dialects without `EXCEPT`/`EXCLUDE` - [Issue #80](https://github.com/davefowler/asql/issues/80)
- [ ] Add comprehensive ROLLUP/CUBE testing for spine
- [ ] Document all dialect-specific SQL generation differences
