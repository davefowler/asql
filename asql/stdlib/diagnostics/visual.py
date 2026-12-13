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

JSON_MISSING_OPERAND = plugin.diagnostic(
    "ERR-JSON-MISSING-OPERAND",
    title="A transform in the visual JSON lacks part of its step",
    message=(
        "The {type} transform in the visual JSON has no `{operand}`; the "
        "step is written `{step}`"
    ),
    fix="Give the transform `{operand}`, as text.",
    doc=(
        "A plugin's step registered with a `shape` is kept in the visual "
        "JSON as a transform that holds each operand of the step as text. "
        "One without an operand the step requires has no step to be read "
        "back as: writing the rest would print a step that does not parse, "
        "or another step."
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

JSON_WRONG_VALUE = plugin.diagnostic(
    "ERR-JSON-WRONG-VALUE",
    title="A value of the wrong kind in the visual JSON",
    message="{where} in the visual JSON holds {problem}",
    fix=(
        "Give the field a value of the kind the visual schema lists for it: "
        "text for a name or an expression, a list where there may be "
        'several, an object with a `type` for a node. A node of type "raw" '
        'carries ASQL text as it is, under "asql".'
    ),
    doc=(
        "Each field of the visual JSON is read as one kind of value: a "
        "name or an expression as text, the columns of a `select` as a "
        "list, a condition as text or as a node object. A number where a "
        "condition belongs, or a list where a name does, has no ASQL to be "
        "written as, and is refused where it is found. So is nothing (null, "
        "empty text) where a step needs a value: a `where` with no "
        "condition is not left out. The message names the field by its "
        "path from the top of the JSON (`[0].transforms[2].condition`: the "
        "first pipeline, its third transform)."
    ),
)
