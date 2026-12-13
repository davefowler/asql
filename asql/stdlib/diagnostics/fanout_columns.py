"""Fan-out: columns whose table decides which aggregates a join inflates."""

from asql.stdlib.diagnostics import plugin

FANOUT_COLUMN_UNDECIDED = plugin.diagnostic(
    "ERR-FANOUT-COLUMN-UNDECIDED",
    title="An unqualified column decides whether a join inflates an aggregate",
    message=(
        "Fanout: cannot tell which table `{column}` belongs to ({where}), and "
        "the join between {one} and {many} repeats {one} rows, so the answer "
        "decides which aggregates are inflated"
    ),
    fix=(
        "Please qualify it (`<table>.{column}`) or list the tables' columns in "
        "the schema. Write `SET fanout_protection = false;` before the query "
        "to keep the joined-row result."
    ),
    doc=(
        "The schema says the join repeats one table's rows, and the query has "
        "a SUM, COUNT or AVG. Whether that aggregate is inflated depends on "
        "which table its columns come from, and so does the rewrite that "
        "protects it. An unqualified name that the schema places in neither "
        "table, or in both, leaves that open, and ASQL does not guess."
    ),
)
