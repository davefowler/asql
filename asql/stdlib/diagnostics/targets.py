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

TARGET_NO_PIVOT = plugin.diagnostic(
    "ERR-TARGET-NO-PIVOT",
    title="The target dialect has no PIVOT",
    message="{target} has no PIVOT: `pivot` cannot be compiled for it",
    fix=(
        "Write one aggregate per value in a `group by` block, each over the "
        "rows of its value: `group by day (sum(case when region = 'east' "
        "then amount end) as east, sum(case when region = 'west' then "
        "amount end) as west)`."
    ),
    doc=(
        "`pivot sum(amount) by region values ('east', 'west')` compiles to "
        "the `PIVOT` clause of DuckDB, BigQuery and Snowflake. PostgreSQL, "
        "MySQL and SQLite have no such clause. What it computes is one "
        "aggregate per listed value, grouped by the remaining columns, and "
        "that can be written out on any dialect."
    ),
)

TARGET_INTERVAL_NEEDS_TYPE = plugin.diagnostic(
    "ERR-TARGET-INTERVAL-NEEDS-TYPE",
    title="An interval added to a value SQLite cannot tell is a date or a timestamp",
    message=(
        "{target} adds an interval with DATE() or DATETIME(), and the type "
        "of the value it is added to or subtracted from is not written: "
        "DATE() would drop the time of a timestamp"
    ),
    fix=(
        "Cast the value: `order_date::date + 7 days` for a date, "
        "`created_at::timestamp + 7 days` for a timestamp."
    ),
    doc=(
        "SQLite has no interval type. `d + 7 days` compiles to `DATE(d, '7 "
        "DAY')` when `d` is a date and to `DATETIME(d, '7 DAY')` when it is "
        "a timestamp; the first returns a date, so on a timestamp it would "
        "drop the time, and the second would add a time to a date. A column "
        "says neither, so the cast has to. An interval subtracted from "
        "`now()`, as in `created_at >= 7 days ago`, needs none."
    ),
)

TARGET_REGEXP_FLAGS = plugin.diagnostic(
    "ERR-TARGET-REGEXP-FLAGS",
    title="The target's REGEXP_REPLACE takes no flags argument",
    message=(
        "`regexp_replace(..., '{flags}')`: {target}'s REGEXP_REPLACE does not "
        "take flags as its fourth argument"
    ),
    fix=(
        "Say in the pattern what the flag would, which any regular "
        "expression reads: for `i`, both cases (`'[A-Za-z]+'`); for `s`, "
        "`[\\s\\S]` where `.` should match a newline. Where the engine's "
        "documentation has flags inside the pattern (BigQuery, MySQL 8, "
        "Spark, Databricks, Trino, ClickHouse), put them at its start: "
        "`'(?{flags})...'`."
    ),
    doc=(
        "A fourth argument of text is the flags on DuckDB and PostgreSQL. "
        "Other engines read that argument as the position to start at "
        "(Snowflake, MySQL, Oracle), take three arguments (BigQuery), or "
        "have no flags at all, so the same SQL fails there or runs without "
        "the flag. A pattern that spells out what the flag would say "
        "(`[A-Za-z]` for ignoring case) is read the same by all of their "
        "regular expressions. A flag at the start of the pattern (`(?i)` "
        "to ignore case, `(?s)` for a dot that matches a newline) is "
        "documented for DuckDB, PostgreSQL, BigQuery, MySQL 8, Spark, "
        "Databricks, Trino and ClickHouse. It is not for Snowflake, Oracle "
        "or Redshift, which take case-insensitivity only as a parameter "
        "after the position and occurrence: ASQL writes `(?i)` there as "
        "part of the pattern, unchanged, and what the engine makes of it "
        "has not been checked. `'g'` alone is not a flag: `regexp_replace` "
        "replaces every match on every target."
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
    title="A `*` that leaves a column out, on a dialect without `* EXCLUDE`",
    message=("{what} a schema on {target}, which cannot exclude columns from `*`"),
    fix="Pass `schema=`, or list the columns in `select`.",
    doc=(
        "DuckDB, BigQuery and Snowflake can write `* EXCEPT (password)`. For "
        "the other dialects ASQL expands `*` to the remaining columns, and it "
        "can only do that when the schema lists the table's columns. That "
        "is what `except`, `rename` and `replace` need there. So does a `*` "
        "after `per ... first by`, `deduplicate by`, `sample ... per` or "
        "`distinct on` on a dialect that has no `QUALIFY` or no `DISTINCT "
        "ON` (PostgreSQL, MySQL, SQLite): the rows are chosen by a row "
        "number computed in a column of a subquery, and `*` around it "
        "would return that column, one more than the same query returns "
        "on DuckDB. A `select` that names the columns, before or after the "
        "step, needs no schema."
    ),
)

TARGET_STAR_DUPLICATE_COLUMN = plugin.diagnostic(
    "ERR-TARGET-STAR-DUPLICATE-COLUMN",
    title="Two columns of one name under a `*` the dialect has to list",
    message=(
        "The rows of {step} have two columns named `{name}`; on {target} "
        "they are chosen by a row-number column in a subquery, whose "
        "columns can only be read by name"
    ),
    fix=(
        "Select the columns before the step, each under a name of its own "
        "(`select orders.id as order_id, customers.id as customer_id, ...`)."
    ),
    doc=(
        "A dialect without `QUALIFY` (PostgreSQL, MySQL, SQLite) computes "
        "the row number of `per ... first by`, `deduplicate by` and `sample "
        "... per` in a column of a subquery, and one without `DISTINCT ON` "
        "does the same for `distinct on`. The query around it lists the "
        "columns to return by name, so that the row number is not one of "
        "them. After a join, `*` can hold two columns of one name "
        "(`orders.id` and `customers.id`), and a name that means two columns "
        "cannot be read from the subquery."
    ),
)

TARGET_STAR_COLUMN_CASE = plugin.diagnostic(
    "ERR-TARGET-STAR-COLUMN-CASE",
    title="A quoted name differs by case from a column a `*` is listed as",
    message=(
        "The rows of {step} are chosen by a row-number column on {target}, so "
        "their `*` is written as its columns, one of them {listed}; the query "
        "also names {written}, which is another column on {target}"
    ),
    fix=(
        "If {written} is a column of that step's rows, name the columns in "
        "the step instead of `*`, {written} among them, or spell the column "
        "in the schema in the case the database has it. If it is another "
        "table's column or an alias, name the step's columns instead of `*` "
        "all the same: the list is then yours, and nothing is compared."
    ),
    doc=(
        "A dialect that reads an unquoted name in upper case (Oracle) has "
        '`"date"` and `"DATE"` as two columns. Where ASQL writes a `*` '
        "as its columns there, a column the step itself does not name is "
        "listed from the schema, and a schema's lower-case `date` cannot "
        "say which of the two the table has: it is taken as what an unquoted "
        'name reads, `"DATE"`. A quoted name elsewhere in the query that '
        "differs from it by case alone (a later step's `` `date` ``) would "
        "then name a column the list does not return, so the query is "
        "refused instead. ASQL does not work out whether that name refers to "
        "this column: the same name quoted for another table's column is "
        "refused too, and naming the columns in the step always compiles."
    ),
)

TARGET_ORDER_KEY_NEEDS_SCHEMA = plugin.diagnostic(
    "ERR-TARGET-ORDER-KEY-NEEDS-SCHEMA",
    title="An ordering carried through a stage on a dialect without `* EXCLUDE`",
    message=(
        "The rows are sorted by `{key}`, which the rows of the next step do "
        "not have under that name, so it is carried in a column of its own; "
        "{target} cannot leave that column out of `*` without a schema"
    ),
    fix=(
        "Pass `schema=`, or list the columns in a `select` before the step, "
        "or sort by a column the rows keep (`select ..., customers.name as "
        "customer order by customer`)."
    ),
    doc=(
        "A step that reads the rows so far as a table (a `where` after a "
        "`limit`, a window step after a `select`) reads them from a stage, "
        "and a stage has no order: the ordering is given again on the query "
        "that reads it. A key that is not a column of those rows (`order by "
        "customers.name` over a join's `*`, `order by x select -x as x`) is "
        "carried in a column added for it and left out of the result. With "
        "a `*` that takes `* EXCLUDE (...)` on DuckDB, BigQuery and "
        "Snowflake; for the other dialects ASQL has to list the remaining "
        "columns, and can only do that when the schema names them."
    ),
)

TARGET_DISTINCT_ON_ORDER = plugin.diagnostic(
    "ERR-TARGET-DISTINCT-ON-ORDER",
    title="A `distinct on` sorted by a key PostgreSQL cannot sort by again",
    message=(
        "The rows of `distinct on` are sorted by `{key}`, and PostgreSQL sorts "
        "them by the `on` keys first: the rows are sorted again after, by "
        "`{key}` read from the rows, where its name could be another column "
        "of theirs"
    ),
    fix=(
        "Select the key under a name of its own and sort by that (`select "
        "..., t.id as tid order by tid desc distinct on (g)`), or pass "
        "`schema=`."
    ),
    doc=(
        "PostgreSQL wants the `DISTINCT ON` expressions to lead the `ORDER "
        "BY`: `order by x distinct on (g)` is sorted by `g, x` there, which "
        "keeps the same row for each `g`, and a `SELECT` around it sorts the "
        "rows by `x`. That `SELECT` reads `x` from the rows by its name. Under "
        "a `*` whose columns are not known, a name that a named column of the "
        "rows has too (an alias that shadows the key), or a column of one "
        "table of a join, could be another column, and ASQL stops."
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

TARGET_DATEDIFF_REPEATS_OPERAND = plugin.diagnostic(
    "ERR-TARGET-DATEDIFF-REPEATS-OPERAND",
    title="A month or year difference of a value that cannot be written twice",
    message=(
        "A difference in {unit}s on {target} evaluates each value more than "
        "once, and `{written}` is {reason}"
    ),
    fix=(
        "Compute it in an earlier step (`select ..., {written} as x`) and "
        "take the difference of that column."
    ),
    doc=(
        "The whole months or years between two values are, on most targets, "
        "SQL that names each value several times. A subquery would run each "
        "time, and a volatile call (`random()`, `uuid()`) would give a "
        "different value each time, so the difference would be of values "
        "that never existed together. A column computed in an earlier step "
        "is one value."
    ),
)

TARGET_DATEDIFF_TOO_DEEP = plugin.diagnostic(
    "ERR-TARGET-DATEDIFF-TOO-DEEP",
    title="Month or year differences nested more than two deep",
    message=(
        "Differences in months or years inside one another, {depth} deep: "
        "on {target} each one writes its values several times, so the SQL "
        "multiplies at every level"
    ),
    fix=(
        "Compute the inner difference in an earlier step (`select ..., "
        "datediff(end, start, month) as x`) and use that column."
    ),
    doc=(
        "A month or year difference names each operand several times in the "
        "SQL of most targets. One inside the operand of another is written "
        "that many times over, and a third level again: the query grows "
        "some sevenfold per level. Two levels compile; past that the inner "
        "one has to be a column of an earlier step."
    ),
)

TARGET_NO_FILL = plugin.diagnostic(
    "ERR-TARGET-NO-FILL",
    title="The target dialect cannot skip NULLs in a window",
    message=(
        "{target} has no IGNORE NULLS in a window function, which `{written}` "
        "needs: it is the one value of `{value}` in each run of rows that "
        "`{runs}` numbers"
    ),
    fix=(
        "Number the runs in a step of their own, then take each run's value: "
        "`extend {runs} as run`, and in the next step `max({value}) over "
        "(partition by run)` in place of `{written}`. Where the function has "
        "a `partition by` of its own, its keys go before `run`."
    ),
    doc=(
        "`fill_forward(x)` is the last value of `x` that is not NULL, up to "
        "the current row: `LAST_VALUE(x IGNORE NULLS)` over the rows so far, "
        "and `fill_backward` is `FIRST_VALUE` over the rows that follow. "
        "PostgreSQL, MySQL and SQLite have no IGNORE NULLS, and without it "
        "the function returns the current row's own value, NULLs included. "
        "The same result takes two steps there: a running `count(x)` goes up "
        "by one at each value that is not NULL, so it numbers the runs a "
        "value fills, and the one value of a run is its `max`. Partition "
        "both windows alike to fill within groups."
    ),
)

TARGET_NO_EXPLODE = plugin.diagnostic(
    "ERR-TARGET-NO-EXPLODE",
    title="The target dialect has no arrays to turn into rows",
    message=(
        "{target} has no array type and no UNNEST: `explode` cannot be compiled for it"
    ),
    fix=(
        "Keep the elements as rows of a table of their own and join it: "
        "`from posts & post_tags on post_tags.post_id = posts.id`."
    ),
    doc=(
        "`explode tags as tag` gives one row per element of the array "
        "`tags`, which is `UNNEST` (or `FLATTEN`, `EXPLODE`) on the "
        "databases that have arrays. SQLite has none: a list there is text, "
        "or JSON that only `json_each` reads, with other columns than an "
        "unnested array has. Rows in a second table, joined, are the same "
        "data on every dialect."
    ),
)

RENAME_NAME_TAKEN = plugin.diagnostic(
    "ERR-RENAME-NAME-TAKEN",
    title="A column renamed to a name another column has",
    message=(
        "`rename {old} as {new}` would give two columns named `{new}`: "
        "{relation} has one too"
    ),
    fix=(
        "Leave the other one out first (`except {new} rename {old} as "
        "{new}`), or rename to a name that is free."
    ),
    doc=(
        "`rename a as b` returns every column, with `a` under the name `b`. "
        "Where the rows already have a column `b`, the result has two of "
        "that name: a database either refuses it or returns both, and "
        "nothing after it can say which `b` it means. The step refuses it "
        "where it knows the columns of the rows it is given, from the "
        "schema or from a step before that names them, and two renames to "
        "one name (`rename a as c, b as c`) with no schema at all. It "
        "compares the names as written: one spelled in another case is the "
        "database's to judge. A `select` that lists `*` with an expression "
        "of the same name is not a rename, and is compiled as written."
    ),
)

TARGET_UNPIVOT_NEEDS_COLUMNS = plugin.diagnostic(
    "ERR-TARGET-UNPIVOT-NEEDS-COLUMNS",
    title="An `unpivot` for a target without UNPIVOT, over rows whose columns are not known",
    message=(
        "{target} has no UNPIVOT. `unpivot {columns} into {name}, {value}` is "
        "written for it as a query that names every column of the rows it "
        "reads, and {reason}"
    ),
    fix=(
        "Give the schema, which lists the columns of each table. Or name "
        "the columns in a `select` before it: the ones to keep, and each "
        "unpivoted one with `as` and the name its rows get (`select id, jan "
        "as jan, feb as feb unpivot jan, feb into month, value`)."
    ),
    doc=(
        "Where the target has no `UNPIVOT`, the step is a join of the rows "
        "with the list of names. That query returns each column that is not "
        "unpivoted by name, and gives each row the name its column has in "
        "the database, as `UNPIVOT` does. ASQL writes it only where it knows "
        "both: from the schema for a table, or from a step before that "
        "names the columns, the unpivoted ones with `as` (a column a step "
        "only reads has the name the table gives it, which the query's "
        "spelling of it does not say). It does not know them with no "
        "schema, after a join that is followed by no `select`, or where two "
        "columns have one name. It refuses rather than write a `*` the "
        "target would reject, or rows named otherwise than on a target that "
        "has `UNPIVOT`."
    ),
)

UNPIVOT_NAME_TAKEN = plugin.diagnostic(
    "ERR-UNPIVOT-NAME-TAKEN",
    title="A column of `unpivot` named as another column is",
    message=(
        "`unpivot ... into` would give two columns named `{name}`: "
        "{relation} has one too"
    ),
    fix="Write another name for `{name}` after `into`.",
    doc=(
        "`unpivot jan, feb into month, value` returns the columns that are "
        "not unpivoted, with a `month` and a `value` beside them. Where the "
        "table already has a `value` that stays, the rows have two columns "
        "of that name, which a database refuses or returns both of. ASQL "
        "knows the columns from the schema, or from the steps before when "
        "they name them, and refuses on every target; two names are one "
        "column by the target's rule for identifiers."
    ),
)
