"""Names the schema does not have."""

from asql.stdlib.diagnostics import plugin

UNKNOWN_TABLE = plugin.diagnostic(
    "ERR-UNKNOWN-TABLE",
    title="A table the schema does not have",
    message="The schema has no table `{table}`; the nearest it has is `{nearest}`",
    fix="Write `{nearest}`.",
    doc=(
        "The query was compiled with a schema, and reads a table that is "
        "not in it but is one or two letters from one that is: `from ordrs` "
        "beside a table `orders`, `from order` for `orders`. A table that "
        "is near no name of the schema is not reported: a schema need not "
        "list every table of the database."
    ),
)

UNKNOWN_COLUMN = plugin.diagnostic(
    "ERR-UNKNOWN-COLUMN",
    title="A column none of the tables read has",
    message="`{column}` is not a column of {tables}",
    fix="{remedy}",
    doc=(
        "The query was compiled with a schema that lists the columns of "
        "every table a SELECT reads, and none of them has this one. It is "
        "checked where that is certain: a SELECT that reads tables of the "
        "schema only (no CTE, subquery, pivot or unnested list), for a name "
        "that is not an alias of that SELECT. `orders.user.name`, a column "
        "reached through a foreign key, is one such name: join the table "
        "and write `users.name`."
    ),
)
