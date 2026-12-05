"""Fan-out: a join that repeats rows under an aggregate."""

from asql.stdlib.diagnostics import plugin

FANOUT_UNPROTECTED = plugin.diagnostic(
    "ERR-FANOUT-UNPROTECTED",
    title="A join would inflate an aggregate",
    message=(
        "Fanout: {aggregate} would count each {tables} row once per matching "
        "{many} row ({many}.{fk_column} references {one}), and the query cannot "
        "be rewritten to prevent it: {reason}"
    ),
    fix=(
        "{advice} Write `SET fanout_protection = false;` before the query to "
        "keep the joined-row result."
    ),
    doc=(
        "The schema says one row of a table matches many rows of the table it "
        "is joined to, so the join repeats the first table's rows, and a SUM, "
        "COUNT or AVG over them counts each one several times. ASQL normally "
        "rewrites such a query so the many side is aggregated before the join. "
        "This error means the rewrite does not apply to this query's shape, and "
        "compiling it as written would return a number that is too large. "
        "MIN, MAX and DISTINCT aggregates are not affected by repeated rows and "
        "never raise it."
    ),
)

FANOUT_COUNT_STAR = plugin.diagnostic(
    "WARN-FANOUT-COUNT-STAR",
    title="COUNT(*) beside a join that multiplies rows",
    message=(
        "COUNT(*) counts joined rows at the current grain, and this join can "
        "multiply rows"
    ),
    fix=(
        "Use COUNT(<table>.<column>) or COUNT(DISTINCT ...) to count entities; "
        "keep COUNT(*) if joined rows are what you mean to count."
    ),
    doc=(
        "`#` or `count(*)` in a query that joins a table to its many side "
        "counts the joined rows. ASQL protects the other aggregates in the "
        "query from the join, and that rewrite changes how many rows COUNT(*) "
        "sees, so the count may be neither the number of parent rows nor the "
        "number of child rows. Naming a column says which table's rows to count."
    ),
)
