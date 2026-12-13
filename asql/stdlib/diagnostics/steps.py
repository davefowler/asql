"""Pipeline steps: `recurse`, the `# name` count, and an `order by` before a `select`."""

from asql.stdlib.diagnostics import plugin

RECURSE_AFTER_STEP = plugin.diagnostic(
    "ERR-RECURSE-AFTER-STEP",
    title="`recurse` follows a step it cannot carry into the recursion",
    message=(
        "recurse walks one table from the rows a `where` picks; {problem} "
        "before it would be lost"
    ),
    fix=(
        "Either write {problem} after recurse "
        "(`from employees where id = 1 recurse(manager_id) ...`), or name the "
        "rows so far with `stash as` and recurse over that name."
    ),
    doc=(
        "`recurse` compiles to a recursive CTE: the rows the `where` picks, "
        "then the table read again for each level below them. A join, a "
        "`group by`, a `select` or an `order by` written before it applies to "
        "the starting rows only and has no place in the levels that follow, so "
        "ASQL refuses it instead of dropping it."
    ),
)

RECURSE_NEEDS_TABLE = plugin.diagnostic(
    "ERR-RECURSE-NEEDS-TABLE",
    title="`recurse` over something that is not a named table",
    message=(
        "recurse needs a table to walk, not a subquery, a sampled or a pivoted table"
    ),
    fix=(
        "Name it first with `stash as` "
        "(`from (...) stash as nodes from nodes where id = 1 recurse(parent_id)`)."
    ),
    doc=(
        "Each level of the recursion joins the table to the rows found so far, "
        "so the recursive CTE names the table more than once. A subquery, a "
        "sample or a pivot has no name to repeat, and repeating its text would "
        "evaluate it again with possibly different rows."
    ),
)

RECURSE_OVER_RECURSE = plugin.diagnostic(
    "ERR-RECURSE-OVER-RECURSE",
    title="`recurse` over the rows of another `recurse`",
    message=(
        "recurse adds a `_level` column, and the rows it would walk are those "
        "of a `recurse` already: they have one"
    ),
    fix=(
        "Give the first level another name, and the rows one, before walking "
        "again (`... recurse(parent_id) rename _level as depth stash as walked "
        "recurse(parent_id)`), or drop it the same way with `except _level`."
    ),
    doc=(
        "Each row a `recurse` returns says how many steps below a starting row "
        "it was found, in `_level`. A second `recurse` over those rows would "
        "write a second `_level` beside the first, which no database accepts "
        "in one table, and which of the two a later step means could not be "
        "told."
    ),
)

COUNT_ENTITY_UNKNOWN = plugin.diagnostic(
    "ERR-COUNT-ENTITY-UNKNOWN",
    title="`# name` names neither a column nor a table",
    message=(
        "Cannot resolve '# {name}': it is neither a column of the query tables "
        "({tables}) nor a schema table"
    ),
    fix="Use `#(col)` to count a column or `#(distinct col)` to count distinct values.",
    doc=(
        "`# orders` counts orders: the rows with an `orders` column when a "
        "table of the query has one, the distinct keys of the `orders` table "
        "otherwise. The schema lists every table of this query, and the name "
        "is in none of them and is not a table, so it is most likely a typo."
    ),
)

COUNT_ENTITY_AMBIGUOUS = plugin.diagnostic(
    "ERR-COUNT-ENTITY-AMBIGUOUS",
    title="`# table` could count more than one key",
    message="Ambiguous '# {entity}': {reason}",
    fix="Use `#(distinct <column>)` to name the key explicitly.",
    doc=(
        "`# users` counts distinct users by the column of the query that "
        "identifies one. When `users` is in the query under two aliases, or "
        "two columns reference it (a buyer and a seller), each gives a "
        "different count."
    ),
)

COUNT_ENTITY_NO_KEY = plugin.diagnostic(
    "ERR-COUNT-ENTITY-NO-KEY",
    title="`# table` has no key to count",
    message="Cannot resolve '# {entity}': {reason}",
    fix="Use `#(distinct <column>)` to name the key explicitly.",
    doc=(
        "`# users` counts distinct users by the table's primary key when the "
        "table is in the query, and otherwise by a column of the query that "
        "references it, found from the schema's relationships or the "
        "`<table>_id` naming convention. This error means the schema gives "
        "none of them."
    ),
)

ORDER_NAMES_OUTPUT = plugin.diagnostic(
    "ERR-ORDER-BEFORE-SELECT-NAMES-OUTPUT",
    title="An `order by` names a column that a later step defines",
    message=(
        "`order by {key}` is written before the step that defines `{key}`, "
        "and the rows it orders have no column `{key}`"
    ),
    fix=(
        "Move the `order by` after the `select` (or the step that names "
        "`{key}`): `... select ..., ... as {key} order by {key}`."
    ),
    doc=(
        "Steps run in the order they are written, so an `order by` orders "
        "the rows of the steps before it and its names are their columns. "
        "`from orders order by -total select region, amount * 2 as total` "
        "asks for an ordering by `total` before `total` exists. With a "
        "schema ASQL knows the table has no such column and says so."
    ),
)

ORDER_KEY_NEEDS_TABLE = plugin.diagnostic(
    "ERR-ORDER-KEY-NEEDS-TABLE",
    title="An `order by` before a `select` names a column of one of several tables",
    message=(
        "`order by {key}` is written before a step that names an output "
        "`{key}`, and the query reads {tables}: which table's `{key}` it "
        "orders by cannot be told"
    ),
    fix=(
        "Write the table before the column (`order by <table>.{key}`) to "
        "order by that table's column, or move the `order by` after the "
        "`select` to order by the output named `{key}`."
    ),
    doc=(
        "An `order by` written before a `select` orders by a column of the "
        "rows read, also when the select gives that name to another column. "
        "To keep the two apart in SQL the column is written with its table. "
        "With a join and no schema that says which table has the column, or "
        "with the column in more than one table, ASQL asks for the table."
    ),
)

ORDER_READS_INPUT_COLUMN = plugin.diagnostic(
    "WARN-ORDER-READS-INPUT-COLUMN",
    title="An `order by` before a `select` reads the input column, not the output of that name",
    message=(
        "`order by {key}` is written before the step that names an output "
        "`{key}`: the ordering reads the input column `{key}`, not the "
        "output named `{key}`"
    ),
    fix=(
        "Move the `order by` after the `select` to order by the output "
        "named `{key}`; leave it where it is to order by the input column."
    ),
    doc=(
        "`from orders order by created_at select id, amount as created_at` "
        "has two columns called `created_at`: the one the table has and the "
        "one the select makes. Steps run in the order written, so the "
        "ordering is by the table's. Without a schema ASQL cannot check that "
        "the table has such a column, and tells you which one it took."
    ),
)

RENAME_NAME_TAKEN = plugin.diagnostic(
    "ERR-RENAME-NAME-TAKEN",
    title="Two columns renamed to one name",
    message=(
        "`rename {old} as {new}` would give two columns named `{new}`: "
        "another rename of the step gives that name too"
    ),
    fix="Rename one of them to another name than `{new}`.",
    doc=(
        "`rename a as c, b as c` returns every column, with `a` and `b` "
        "both under the name `c`: a database either refuses it or returns "
        "both, and nothing after it can say which `c` it means. Whether "
        "two names are one is the target's rule for identifiers: `x` and "
        '`X` are one column on DuckDB and on PostgreSQL, `"x"` and `"X"` '
        "are two on PostgreSQL and Snowflake. A rename to a name that a column the "
        "step keeps already has is not checked: the step does not look up "
        "the columns of its rows."
    ),
)
