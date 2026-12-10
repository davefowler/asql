"""Joins: finding the condition, and where a join may stand."""

from asql.stdlib.diagnostics import plugin

JOIN_SUBQUERY_NEEDS_ON = plugin.diagnostic(
    "ERR-JOIN-SUBQUERY-NEEDS-ON",
    title="A joined subquery has no condition",
    message=(
        "Cannot infer the join condition for a subquery: {why} (a condition "
        "names a column of each side, as in `{example}`)"
    ),
    fix="Write the condition, e.g. `{example}`.",
    doc=(
        "ASQL infers a join condition from the schema's relationships or from "
        "column names, and both are known per table. A subquery is not a table "
        "of the schema, so a join to one has to say how its rows match."
    ),
)

JOIN_SOURCE_NEEDS_ALIAS = plugin.diagnostic(
    "ERR-JOIN-SOURCE-NEEDS-ALIAS",
    title="Join to a FROM subquery that has no alias",
    message=(
        "Cannot infer the join condition for '{table}': the FROM subquery has no alias"
    ),
    fix=(
        "Alias it, e.g. `from (from orders ...) as o & {table} on ...`, or "
        "write the full condition."
    ),
    doc=(
        "A join without `on`, or with the `on <column>` shorthand, is completed "
        "from the tables already in the query. When the only one is a subquery "
        "without an alias there is no name to look up in the schema or to "
        "qualify the key with."
    ),
)

JOIN_AMBIGUOUS_LEFT = plugin.diagnostic(
    "ERR-JOIN-AMBIGUOUS-LEFT",
    title="A join could attach to more than one earlier table",
    message=(
        "Cannot tell which table '{table}' joins to: the schema relates it to "
        "more than one table already in the query, which allows {options}"
    ),
    fix="Write the condition you mean after '{table}': {options}.",
    doc=(
        "In `from a & b & c` the new table is joined to the previous one when "
        "the schema relates them, by a relationship it declares or one it "
        "inferred from the column names alike; a relationship of an earlier "
        "table never replaces it. When the previous table has none, the "
        "earlier tables are tried; if two of them qualify, ASQL does not pick "
        "one, because the two joins return different rows. A role alias "
        "with a column of its own (`& users as owner`, `owner_id`) says "
        "which when the schema declares a relationship on that column, or, "
        "with `infer_join_keys` on, when a table has it; without either the "
        "alias is only a name, and the condition has to be written."
    ),
)

JOIN_KEY_NOT_FOUND = plugin.diagnostic(
    "ERR-JOIN-KEY-NOT-FOUND",
    title="The `on <column>` shorthand names a key ASQL cannot place",
    message=(
        "Cannot expand `on {column}` to join '{left}' to '{right}': no schema "
        "relationship or column metadata identifies the key, and the column "
        "name does not match exactly one of the two tables"
    ),
    fix=(
        "Write the full condition, e.g. `on {left}.{column} = {right}.id`, "
        "provide a schema, or enable `infer_join_keys` "
        "(`SET infer_join_keys = true`) to use the `<table>_id` naming "
        "convention."
    ),
    doc=(
        "`& users on user_id` is short for an equality between a foreign key "
        "and the key it references. ASQL completes it from a relationship in "
        "the schema, from the tables' column lists, or, when "
        "`infer_join_keys` is on, from the `<table>_id` naming convention. "
        "This error means none of them says which column of the other table "
        "the key matches."
    ),
)

JOIN_NO_RELATIONSHIP = plugin.diagnostic(
    "ERR-JOIN-NO-RELATIONSHIP",
    title="A join has no condition and the schema has no relationship",
    message=(
        "Cannot infer how to join '{left}' to '{right}': no `on` clause, and no "
        "relationship between the tables in the schema ({reason})"
    ),
    fix=(
        "Add one, e.g. `join {right} on {example}`, or define the relationship "
        "in your schema.{setting} For a cartesian product use `* {right}`."
    ),
    doc=(
        "A join written without `on` takes its condition from a relationship "
        "declared in the schema. Guessing the key from column names is off by "
        "default, because a wrong guess compiles to a query that runs and "
        "returns the wrong rows. With `infer_join_keys` on, the key is "
        "`<table>_id` on the earlier table (`orders.user_id = users.id`), or "
        "`<alias>_id` when the joined table is given a name that says its "
        "role (`& users as owner` joins on `owner_id`). A schema that lists "
        "the earlier table's columns must have that column, and must not say "
        "it refers to another table; without one the name has to be a word "
        "that does not shorten the table's (`u`, `usr`, `u2` are not roles). "
        "A table joined to itself is joined on the role's column only. The "
        "message says which of these failed."
    ),
)

JOIN_AMBIGUOUS_RELATIONSHIP = plugin.diagnostic(
    "ERR-JOIN-AMBIGUOUS-RELATIONSHIP",
    title="Two tables are related in more than one way",
    message=(
        'Tables "{from_table}" and "{to_table}" are related several ways '
        "({names}), each a different join: {options}"
    ),
    fix=(
        "Say which key to follow: {options}. The condition can also be "
        "written in full, `on {from_table}.<key> = {to_table}.<key>`."
    ),
    doc=(
        "The schema declares several relationships between the same two "
        "tables, such as a buyer and a seller that both reference users. Each "
        "gives a different join, so ASQL asks which one is meant instead of "
        "taking the first.\n\n"
        "Relationships read off the column names (`Schema.infer_relationships`, "
        "which loading a schema from YAML or dbt runs) are weighed this way, "
        "where the schema declares none between the two tables and no role "
        "alias picks one: a key named for the joined table alone (`user_id`, "
        "or `users_id`, to `users`) is the join, whatever keys named for a "
        "role as well there are (`owner_user_id`). Two keys named for the "
        "table alone (`data_id` and `datum_id` to `data`, whose name has both "
        "singulars) are refused, and so are two or more keys that all name a "
        "role (`created_by_user_id` and `assigned_to_user_id`) with none for "
        "the table alone: which of them comes first among the table's "
        "columns is not a reason to join on it. `on <column>` says which, "
        "and so does an alias that is the role (`users as owner` joins on "
        "`owner_user_id`)."
    ),
)

JOIN_OUTER_AFTER_WHERE = plugin.diagnostic(
    "ERR-JOIN-OUTER-AFTER-WHERE",
    title="A right or full join follows a `where` that follows other joins",
    message=(
        "A {kind} join after a `where` that follows earlier joins is ambiguous: "
        "the filter would apply after the earlier joins, but a right/full join "
        "needs the filtered result first"
    ),
    fix=("Name the filtered result in its own stage with `stash as`, then join to it."),
    doc=(
        "A `where` before a right or full join filters the left side before "
        "the join, so that the rows the join adds for unmatched right-side "
        "rows are kept. With one table on the left ASQL moves the filter into "
        "a subquery. With joins already on the left there is no single source "
        "to move it into, and leaving it in the outer WHERE would drop the "
        "unmatched rows."
    ),
)

STAR_COLUMN_NEEDS_TABLE = plugin.diagnostic(
    "ERR-STAR-COLUMN-NEEDS-TABLE",
    title="`except`, `rename` or `replace` on `*` names no table in a query with joins",
    message=(
        "`{column}` in except/rename/replace {problem}: the joined tables are {tables}"
    ),
    fix=(
        "With a join, say which of {tables} the column belongs to: the steps "
        "`except <table>.{column}`, `rename <table>.{column} as <name>` and "
        "`replace <table>.{column} with <expression>`, or "
        "`* rename (<table>.{column} as <name>)` in a select. A REPLACE on a "
        "star goes on the star of its table: "
        "`<table>.* replace (<expression> as {column})`."
    ),
    doc=(
        "In a query with joins `*` expands to one `table.*` per table, and "
        "each column a star excludes or renames moves to the star of the "
        "table it is qualified with (`except users.password_hash`, "
        "`* rename (users.name as user_name)`). An unqualified name, or one "
        "qualified with a table that is not in the query, has no star to go "
        "to. A `* replace (... as a)` cannot say a table at all, as its name "
        "is an alias: write it on the table's star, or as the `replace` step "
        "with a qualified column."
    ),
)
