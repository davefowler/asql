"""Grouping: `spine`, `group by` on a pivot, the keys a `select` leaves out,
and an aggregate shorthand with no group."""

from asql.stdlib.diagnostics import plugin

SPINE_UNITS_DO_NOT_NEST = plugin.diagnostic(
    "ERR-SPINE-UNITS-DO-NOT-NEST",
    title="Two spine keys truncate one column to units that do not nest",
    message=(
        "spine by {unit} and {fine_unit} of the same column: {fine_unit}s do "
        "not nest in {unit}s"
    ),
    fix="Spine by one unit and derive the other in the projection.",
    doc=(
        "Two spine keys over the same date column are filled from one series: "
        "the finer unit is generated and the coarser one is derived from it, "
        "as a month is from its days. A week can span two months or two "
        "years, so no single series of weeks gives each month its rows."
    ),
)

SPINE_UNIT_NOT_FILLED = plugin.diagnostic(
    "ERR-SPINE-UNIT",
    title="A spine by minutes or seconds is not filled",
    message=(
        "spine by {unit}: a spine fills the gaps of hours, days, weeks, "
        "months, quarters and years, not of {unit}s"
    ),
    fix=(
        "Spine by `hour(...)` or a coarser unit, or group by the {unit} "
        "without `spine` to get the {unit}s that have rows."
    ),
    doc=(
        "A date spine generates every period between the first and the "
        "last, so that a period without rows is in the result. The series "
        "is written for hours and the units above them; a spine by "
        "`minute(...)` or `second(...)` used to return only the periods "
        "that had rows, as the query without `spine` does, and is refused "
        "so that a missing minute is not read as filled."
    ),
)

SPINE_WITH_ROLLUP = plugin.diagnostic(
    "ERR-SPINE-WITH-ROLLUP",
    title="`spine` in a `group by` that also has ROLLUP or CUBE",
    message="spine cannot be combined with ROLLUP or CUBE in one `group by`",
    fix=(
        "Fill the gaps in one stage (`spine by ...`) and add the subtotals in the next."
    ),
    doc=(
        "A spine joins the grouped rows to the full list of key values so that "
        "missing combinations appear with zeros. ROLLUP and CUBE add subtotal "
        "rows whose keys are NULL, which the join to the spine would drop or "
        "duplicate."
    ),
)

SPINE_OUTSIDE_GROUP_BY = plugin.diagnostic(
    "ERR-SPINE-OUTSIDE-GROUP-BY",
    title="`spine(...)` used where it is not a grouping key",
    message=(
        "spine(...) marks a `group by` key to fill gaps for; it cannot be used "
        "anywhere else"
    ),
    fix=(
        "Write it as a grouping key, `group by spine(month(created_at)) (...)` "
        "or `spine by month(created_at) (...)`."
    ),
    doc=(
        "`spine(x)` is not a function with a value: it tells the grouping to "
        "emit a row for every value of `x`, including those with no data. In a "
        "`select`, a `where` or an aggregate there is no grouping for it to act "
        "on."
    ),
)

SPINE_NO_SOURCE = plugin.diagnostic(
    "ERR-SPINE-NO-SOURCE",
    title="`spine` in a query that reads no table",
    message="spine needs a source to read its values from, and the query has none",
    fix="Start the query with `from <table>`.",
    doc=(
        "The values a spine fills in come from the query's own source: the "
        "first and last date in it, or the distinct values of a column. A "
        "query without a FROM has nothing to read them from."
    ),
)

PIVOT_GROUP_KEY_NOT_COLUMN = plugin.diagnostic(
    "ERR-PIVOT-GROUP-KEY-NOT-COLUMN",
    title="`group by` after `pivot` has a key that is not a plain column",
    message="pivot ... group by only accepts plain key columns; got {keys}",
    fix=(
        "Compute the expression under a name in a step before the pivot, and "
        "group by that name."
    ),
    doc=(
        "A `group by` after a pivot names the columns that stay as rows; ASQL "
        "compiles it by selecting those columns into the pivot's source. An "
        "expression has no column in that source to select."
    ),
)

PIVOT_GROUP_WITH_AGGREGATES = plugin.diagnostic(
    "ERR-PIVOT-GROUP-WITH-AGGREGATES",
    title="`group by` after `pivot` has its own aggregates or select list",
    message=(
        "pivot ... group by cannot be combined with an aggregate block or "
        "select list; the pivot's aggregate already defines the values"
    ),
    fix=(
        "Write the keys alone, `pivot ... group by region`, and aggregate "
        "further in a following step."
    ),
    doc=(
        "In `pivot sum(amount) by status ... group by region` the pivot "
        "computes one value per region and status. A second set of aggregates "
        "on the same `group by` would have to be computed over the pivoted "
        "rows, which is a different query."
    ),
)

GROUP_KEY_NOT_SELECTED = plugin.diagnostic(
    "WARN-GROUP-KEY-NOT-SELECTED",
    title="A `select` after `group by` leaves a grouping key out",
    message=(
        "the rows are grouped by {keys}, and the `select` that follows does "
        "not return {keys}: no column says which group a row is"
    ),
    fix=(
        "Add {keys} to the `select`, or write the aggregates in a block "
        "after the keys in place of the `select`, which keeps every key: "
        "`group by country (count(*) as n)`. Leave the query as it is if "
        "the groups need no name."
    ),
    doc=(
        "`group by country (count(*) as n)` returns `country` and `n`: the "
        "keys of a `group by` with a block are columns already. Without a "
        "block the `select` that follows is the whole projection, as in SQL, "
        "so `from users group by country select count(*) as n` returns one "
        "count for each country and nothing that says which country a count "
        "is of. That is now and then what is wanted (the counts alone, to "
        "average them in the next step), so the query compiles as written. "
        "A key counts as returned when the `select` has it under any name, "
        "reads it in an expression, or has `*`. The warning is for rows the "
        "statement returns: its own, a branch of its union, and those a "
        "stage, a `from (...)` or a join passes on. Nothing is said where a "
        "later step folds the rows again (it groups or aggregates them, "
        "pivots them or keeps the `distinct` ones), nor of a grouped query "
        "inside `in (...)`, `exists (...)` or a scalar subquery."
    ),
)

SHORTHAND_OUTSIDE_GROUP = plugin.diagnostic(
    "ERR-SHORTHAND-OUTSIDE-GROUP",
    title="An aggregate's underscore shorthand in a `select` with no `group by`",
    message=(
        "`{name}` is not a column of what this step reads, and it is an "
        "aggregate only in a `group by`: write `{call}`"
    ),
    fix="Write `{call}` in place of `{name}`.",
    doc=(
        "`sum_amount` is `sum(amount)` in a grouped stage (`group by region "
        "(sum_amount)`), where a column that is not a key could not stand. "
        "In a `select` or `extend` with no `group by` a name is a column, "
        "whatever it starts with: `total_amount` and `min_price` are ordinary "
        "column names. So without a schema the name is passed to the database "
        "as written. With a schema that lists every table the step reads, "
        "ASQL can see that there is no such column and that its base "
        "(`amount`) is one, and says what to write for the aggregate over "
        "all rows: the call, `sum(amount)`, or the spaced form, `sum amount`. "
        "The fix keeps the column's name (`total(amount) as total_amount`), "
        "since the call alone is named `sum_amount`. A key of the group is "
        "a column too: `group by status, total_amount (# as n)` groups by "
        "the column `total_amount`."
    ),
)
