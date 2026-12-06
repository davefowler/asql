"""What a target dialect cannot express."""

from asql.stdlib.diagnostics import plugin

TARGET_UNSUPPORTED = plugin.diagnostic(
    "ERR-TARGET-UNSUPPORTED",
    title="The target dialect cannot express part of the query",
    message="{target} cannot express part of this query: {feature}",
    fix=(
        "Rewrite that part with constructs {target} has, or compile for a "
        "dialect that supports it."
    ),
    doc=(
        "The query parsed and every rewrite applied, and the SQL generator for "
        "the target dialect then met a construct the dialect has no syntax "
        "for. The alternative would be SQL without that part, which runs and "
        "answers a different question, so ASQL stops. The message quotes the "
        "generator's description of the construct."
    ),
)

TARGET_NO_DATE_SPINE = plugin.diagnostic(
    "ERR-TARGET-NO-DATE-SPINE",
    title="The target dialect cannot generate a date spine",
    message=("A date spine needs a series generator, which {target} does not have"),
    fix=(
        "Join a calendar table instead, or spine a column whose values exist "
        "in the data (`spine by region`)."
    ),
    doc=(
        "`spine by month(created_at)` builds the list of every month in range "
        "with the database's series generator (`generate_series`, "
        "`GENERATE_DATE_ARRAY`, ...). Dialects without one would need a "
        "recursive query or a numbers table that ASQL does not assume exists."
    ),
)

TARGET_NO_COMPREHENSION = plugin.diagnostic(
    "ERR-TARGET-NO-COMPREHENSION",
    title="The target dialect cannot express a list comprehension",
    message=(
        "{target} cannot express the list comprehension `[{written}]`: it has "
        "neither array functions that take a lambda nor an array subquery over "
        "UNNEST"
    ),
    fix=(
        "Unnest the array into rows in a query of its own and aggregate them "
        "back, or compute the list before loading."
    ),
    doc=(
        "`[x * 2 for x in xs]` compiles to `list_transform` / `transform` with "
        "a lambda where the dialect has them, and to an `ARRAY(SELECT ... FROM "
        "UNNEST(...))` subquery elsewhere. MySQL, SQLite, Redshift and T-SQL "
        "have neither form."
    ),
)

TARGET_NO_ARG_MAX = plugin.diagnostic(
    "ERR-TARGET-NO-ARG-MAX",
    title="The target dialect has no arg_max / arg_min",
    message=(
        "{target} has no {function}(): `first(x order by k)` inside an "
        "aggregate block cannot be compiled for it"
    ),
    fix=(
        "Use a window (`first(x order by k) over g`) or a correlated subquery instead."
    ),
    doc=(
        "`first(x order by k)` and `last(...)` in an aggregate block are "
        "`ARG_MIN` / `ARG_MAX`: the value of one column on the row where "
        "another is smallest or largest. Dialects without the function and "
        "without an ordered `ARRAY_AGG` to take the first element of have no "
        "aggregate that does this."
    ),
)

TARGET_STAR_NEEDS_SCHEMA = plugin.diagnostic(
    "ERR-TARGET-STAR-NEEDS-SCHEMA",
    title="`except` / `rename` / `replace` on a dialect without `* EXCLUDE`",
    message=(
        "Column operators ('except', 'rename', 'replace') require a schema on "
        "{target}, which cannot exclude columns from `*`"
    ),
    fix="Pass `schema=`, or list the columns in `select`.",
    doc=(
        "DuckDB, BigQuery and Snowflake can write `* EXCEPT (password)`. For "
        "the other dialects ASQL expands `*` to the remaining columns, and it "
        "can only do that when the schema lists the table's columns."
    ),
)

TARGET_CALENDAR_INTERVAL_TYPE_UNKNOWN = plugin.diagnostic(
    "ERR-TARGET-CALENDAR-INTERVAL-TYPE-UNKNOWN",
    title="Month or year arithmetic on a value of unknown type on BigQuery",
    message=(
        "Can't compile month/year arithmetic on BigQuery for `{operand}`: its "
        "type is unknown, and BigQuery handles TIMESTAMP and DATE differently"
    ),
    fix=(
        "Declare the column's type in the schema, or cast it "
        "(`{operand}::DATE`, `{operand}::TIMESTAMP`)."
    ),
    doc=(
        "BigQuery adds a month or a year to a DATE or DATETIME but not to a "
        "TIMESTAMP, which ASQL converts to DATETIME for the arithmetic and "
        "back. Which form to write depends on the operand's type, and a wrong "
        "guess is a query BigQuery rejects."
    ),
)

TARGET_NO_TRY_CAST = plugin.diagnostic(
    "ERR-TARGET-NO-TRY-CAST",
    title="The target dialect has no cast that returns NULL on failure",
    message="{target} has no try_cast{why}",
    fix=(
        "Write a plain cast (`{cast}`) where the input is clean, or test the "
        "value first (`{test} ? {cast} : null`{kept})."
    ),
    doc=(
        "`try_cast(x as type)` is NULL for a value that does not convert. "
        "DuckDB, BigQuery (`SAFE_CAST`), Snowflake and Redshift have such a "
        "cast; PostgreSQL, MySQL and SQLite do not. A plain `CAST` fails on "
        "the rows `try_cast` is there for (on SQLite it returns 0, or the "
        "number the text starts with), so the compiler does not pick it."
    ),
)
