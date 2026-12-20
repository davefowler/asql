"""Window functions: their ordering, their size, and `over`."""

from asql.stdlib.diagnostics import plugin

WINDOW_SPEC_CLASH = plugin.diagnostic(
    "ERR-WINDOW-SPEC-CLASH",
    title="`over` repeats a part the window already has",
    message="`{written}` sets {part} on a window that already has one",
    fix="Write a single `over (...)` with everything in it.",
    doc=(
        "`running_sum(x) over region` adds a partition to the window the "
        "function already is. When the function's own window and the `over` "
        "both give a partition, an ordering or a frame, ASQL does not choose "
        "between them."
    ),
)

NO_ORDER_BY = "the query has no `order by`"
NEEDS_AN_ORDER_BY = (
    "Add an `order by` step before or after the step that holds the function"
)
# A sorted query in parentheses: its order is not the order of what reads it.
ORDER_BY_IN_PARENTHESES = (
    "the `order by` in the parentheses sorts a query that is read as a "
    "table, which has no order"
)
ORDER_BY_MOVED = (
    "Move the `order by` to after the parentheses (`from (...) order by {key} ...`)"
)
ORDER_BY_REPEATED = (
    "Write the `order by` after the parentheses as well (`from (...) order by "
    "{key} ...`), and leave the one inside, which the query in the "
    "parentheses keeps its rows by"
)
KEEPING = ", keeping {columns} in the columns the query in the parentheses returns"
UNDER_ANOTHER_NAME = (
    "; another column the query in the parentheses returns has the name "
    "{columns}, so select the one it sorts by under a name of its own "
    "there and sort by that name"
)

WINDOW_NEEDS_ORDER = plugin.diagnostic(
    "ERR-WINDOW-NEEDS-ORDER",
    title="A running, rolling or prior/next window has no ordering",
    message="{function} needs an ordering, and {lacks}",
    # (NEEDS_AN_ORDER_BY, or for a sorted query in parentheses what to do
    # with its `order by`: ORDER_BY_MOVED, ORDER_BY_REPEATED.)
    fix="{remedy}, or write an explicit `over (order by ...)` on the function.",
    doc=(
        "A running total, a rolling average and `prior()` / `next()` depend on "
        "the order of the rows. ASQL takes it from the `order by` of the step "
        "the function is in, or of the rows that step reads (`group by ... "
        "order by month` and then `extend running_sum(revenue)`), unless the "
        "function has its own `over (order by ...)`. Without any of these the "
        "database may read the rows in any order, and the result would look "
        "plausible and change from run to run."
    ),
)

WINDOW_ORDERED_BY_ITSELF = plugin.diagnostic(
    "ERR-WINDOW-ORDERED-BY-ITSELF",
    title="The query is ordered by the running window that needs its order",
    message=(
        "`order by {order}` orders the query by the running window itself, so "
        "the window has no ordering to accumulate over"
    ),
    fix=(
        "Order by the column it accumulates over, or write an explicit "
        "`over (order by ...)` on the function."
    ),
    doc=(
        "A running or rolling window without `over (order by ...)` takes the "
        "query's `order by`. When that `order by` names the window's own "
        "column, by alias or by position, the window would have to be ordered "
        "by its own result."
    ),
)

ORDER_POSITION_AFTER_STAR = plugin.diagnostic(
    "ERR-ORDER-POSITION-AFTER-STAR",
    title="`order by <number>` counts across `*` where a window needs the ordering",
    message=(
        "`order by {position}` counts columns at or after `*` in the select "
        "list, and the columns `*` stands for are not known where {function} "
        "takes its ordering from the query"
    ),
    fix=(
        "Order by the column's name in place of {position}, or write an "
        "explicit `over (order by ...)` on the function."
    ),
    doc=(
        "A running or rolling window, `prior()` and `next()` without their "
        "own `over (order by ...)` are ordered by the expression the query's "
        "`order by` names. A position is looked up in the select list as "
        "written, and `*` there stands for however many columns the table "
        "has, so a position at or after it could be any of them, or the "
        "window itself."
    ),
)

ORDER_POSITION_OUT_OF_RANGE = plugin.diagnostic(
    "ERR-ORDER-POSITION-OUT-OF-RANGE",
    title="`order by <number>` names a column the query does not have",
    message=(
        "`order by {position}`: the query has no column {position}; it selects {count}"
    ),
    fix="Order by a position from 1 to {count}, or by the column's name.",
    doc=(
        "`order by 2` sorts by the second selected column. A window function "
        "that takes its ordering from the query needs the expression behind "
        "that position, and there is none when the number is larger than the "
        "select list."
    ),
)

ROLLING_WINDOW_SIZE = plugin.diagnostic(
    "ERR-ROLLING-WINDOW-SIZE",
    title="A rolling function's window size is not a positive whole number",
    message=(
        "a rolling function takes the window size as a whole number of rows, "
        "and was given {size}"
    ),
    fix=(
        "Write the number of rows, e.g. rolling_sum(amount, 7); for a total "
        "over all earlier rows use the running_ form."
    ),
    doc=(
        "`rolling_avg(amount, 7)` averages the current row and the six before "
        "it. The size becomes part of the window frame, which SQL only accepts "
        "as a literal count of rows: not a column, an expression, zero or a "
        "fraction."
    ),
)
