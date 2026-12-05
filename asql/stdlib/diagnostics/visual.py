"""Visual ASQL: the JSON form of a query, read and written."""

from asql.stdlib.diagnostics import plugin

JSON_NO_PIPELINE = plugin.diagnostic(
    "ERR-JSON-NO-PIPELINE",
    title="Visual JSON with no pipeline",
    message="The visual JSON has no pipeline: it is {found}",
    # No literal braces in these: the templates are printed in the reference.
    fix=(
        "Pass one pipeline object, with a `from` and a list of `transforms`, "
        "or a list of such objects, one per statement."
    ),
    doc=(
        "Visual ASQL JSON is a pipeline object, or a list of pipeline "
        "objects for a query of several statements. An empty list holds "
        "nothing to compile. (An empty object is a pipeline without a "
        "source: `ERR-JSON-NO-SOURCE`.)"
    ),
)

JSON_NO_SOURCE = plugin.diagnostic(
    "ERR-JSON-NO-SOURCE",
    title="A pipeline in the visual JSON without a source",
    message="A pipeline in the visual JSON has no source: {found}",
    fix=(
        "Set `from.table` to the table's name; a source the form cannot "
        "model goes in `from.raw` as ASQL text."
    ),
    doc=(
        "Every pipeline starts from a table, a subquery or a stashed CTE. "
        "The `from` object of this one names none."
    ),
)

JSON_UNKNOWN_TYPE = plugin.diagnostic(
    "ERR-JSON-UNKNOWN-TYPE",
    title="An unknown node type in the visual JSON",
    message="Unknown {kind} type {type} in visual JSON",
    fix=(
        "Use a {kind} type the visual schema lists, or carry text the form "
        'cannot model in a node of type "raw", with the text under "asql".'
    ),
    doc=(
        "Each transform and each expression in the visual JSON has a "
        "`type` that says how to print it as ASQL. A type this version does "
        "not know is refused: skipping the node would drop part of the "
        "query. A `raw` node carries ASQL text as it is."
    ),
)

STAR_MODIFIER = plugin.diagnostic(
    "ERR-STAR-MODIFIER",
    title="`* REPLACE` or `* RENAME` in SQL read into the visual form",
    message=(
        "`* {modifier} (...)` has no ASQL spelling that keeps the column where it was"
    ),
    fix="List the columns in the select, or use the `replace` or `rename` step.",
    doc=(
        "SQL's `SELECT * REPLACE (expr AS a)` changes column `a` in place. "
        "ASQL reads `replace` and `rename` after a star as steps of their "
        "own, which without a schema put the column last, so the text would "
        "not mean what the SQL did."
    ),
)
