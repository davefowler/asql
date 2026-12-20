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
