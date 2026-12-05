# ASQL errors and warnings

```text
error[ERR-CODE]: what is wrong, with the names from the query
  Fix: what to write instead
  At: line 3, column 31
  Docs: https://analyticsql.com/reference/errors.html#err-code
```

An error stops the compile: there is no SQL. A warning comes with the SQL.
With `--json` the same content is data: `diagnostics` holds the warnings and
`diagnostic` the error, each with `code`, `message`, `fix` and `span`. In the
messages below, `{name}` stands for a name from the query.

Most errors have no code yet. Those are one-line messages ending in
`Line N, Col: M`; the message says what was expected at that place.

A warning can be silenced for one query with
`SET ignore_diagnostics = 'WARN-CODE';` as its first line. An error cannot.

## Errors

### ERR-FANOUT-UNPROTECTED

A join would inflate an aggregate. The schema says one row of a table matches many rows of the table it is joined to, so the join repeats the first table's rows, and a SUM, COUNT or AVG over them counts each one several times. ASQL normally rewrites such a query so the many side is aggregated before the join. This error means the rewrite does not apply to this query's shape, and compiling it as written would return a number that is too large. MIN, MAX and DISTINCT aggregates are not affected by repeated rows and never raise it.

- Message: Fanout: {aggregate} would count each {tables} row once per matching {many} row ({many}.{fk_column} references {one}), and the query cannot be rewritten to prevent it: {reason}
- Fix: {advice} Write `SET fanout_protection = false;` before the query to keep the joined-row result.

## Warnings

### WARN-FANOUT-COUNT-STAR

COUNT(*) beside a join that multiplies rows. `#` or `count(*)` in a query that joins a table to its many side counts the joined rows. ASQL protects the other aggregates in the query from the join, and that rewrite changes how many rows COUNT(*) sees, so the count may be neither the number of parent rows nor the number of child rows. Naming a column says which table's rows to count.

- Message: COUNT(*) counts joined rows at the current grain, and this join can multiply rows
- Fix: Use COUNT(<table>.<column>) or COUNT(DISTINCT ...) to count entities; keep COUNT(*) if joined rows are what you mean to count.

### WARN-RELATIVE-DATE-TYPE-UNKNOWN

Relative date compared with a column of unknown type on BigQuery. `7 days ago` compiles to CURRENT_TIMESTAMP minus an interval. Most databases compare that with a DATE column; BigQuery does not compare a DATE or DATETIME with a TIMESTAMP. When ASQL knows the column's type it counts from CURRENT_DATE or CURRENT_DATETIME instead. Without a type it assumes TIMESTAMP, which is right for TIMESTAMP columns and fails in BigQuery, with a type error, for the others.

- Message: {column} is compared with a relative date compiled as a TIMESTAMP, and the type of {column} is not known; BigQuery rejects the query if {column} is a DATE or DATETIME
- Fix: Pass a schema that gives the type of {column}, cast it ({column}::date), or write `SET relative_date_type = date;` before the query.
