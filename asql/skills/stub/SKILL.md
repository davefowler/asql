---
name: asql
description: >
  Use for any request to write, fix, explain or review an ASQL query (files
  ending in .asql, or SQL that starts with `from`). ASQL is Analytic SQL: a
  FROM-first pipeline language that the `asql` command compiles to DuckDB,
  Postgres, BigQuery, Snowflake and other SQL dialects. Read this before
  writing any ASQL.
---
# ASQL in this project

ASQL is SQL in pipeline order: `from orders where status = 'paid' group by
region (sum(amount) as revenue) order by -revenue`. It is not SQL with the
clauses moved; do not write it from memory.

Before your first ASQL query in a session, run `asql skill` and follow it. It
prints the language on one page for the installed version, with this
project's own functions if you pass its plugins (`asql skill --plugin NAME`).
If `asql` is missing: `uv tool install git+https://github.com/davefowler/asql`
(or `pip install` the same address).

Check every query before you show it: `asql check query.asql --to DIALECT`.
An error names what is wrong and has a `Fix:` line; do what it says.

More, only when the task needs it: `asql skill patterns` (worked examples:
running totals, a row for every period, pivot, subqueries, set operations,
sums across joins), `asql skill steps` and `asql skill functions` (each one
with an example), `asql skill diagnostics` (every error and warning code).
