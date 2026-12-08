"""SQL → ASQL: SQL the ASQL generator has no way to write.

The generator never prints a query without a clause it cannot spell; it
raises one of these, naming the clause. `{clause}` is what was found in the
SQL, `{advice}` what to write in its place.
"""

# The skeleton's own (`asql/dialect/diagnostics.py`), under this module's
# name too: the steps here raise some of them, and a code of this kind is
# looked for here.
from asql.dialect.diagnostics import (
    NO_ASQL_SPELLING as NO_ASQL_SPELLING,
    NO_SPELLING_MESSAGE as NO_SPELLING_MESSAGE,
    SQL_JOIN_USING as SQL_JOIN_USING,
    SQL_SAFE_FUNCTION as SQL_SAFE_FUNCTION,
    STEP_NOT_VERIFIED as STEP_NOT_VERIFIED,
    STEP_NOT_WRITTEN as STEP_NOT_WRITTEN,
    STEP_PRINT_HOOK as STEP_PRINT_HOOK,
)
from asql.stdlib.diagnostics import plugin

_MESSAGE = NO_SPELLING_MESSAGE

SQL_JOIN_KIND = plugin.diagnostic(
    "ERR-SQL-JOIN-KIND",
    title="A kind of join ASQL does not have",
    message=_MESSAGE,
    fix="{advice}",
    doc=(
        "ASQL has inner, left, right, full and cross joins. SEMI and ANTI "
        "joins, and joins with a method (ASOF, NATURAL, POSITIONAL), have no "
        "ASQL word. A semi or anti join is a filter on a subquery; the "
        "others need their matching rule written as an ON condition."
    ),
)

SQL_GROUPING_SETS = plugin.diagnostic(
    "ERR-SQL-GROUPING-SETS",
    title="ROLLUP, CUBE or GROUPING SETS",
    message=_MESSAGE,
    fix="Write one query per grouping level and combine them with `union all`.",
    doc=(
        "`group by` in ASQL groups at one level. ROLLUP, CUBE, GROUPING SETS "
        "and WITH TOTALS return several levels of grouping in one result, "
        "which an aggregate block cannot express."
    ),
)

SQL_DISTINCT_ON = plugin.diagnostic(
    "ERR-SQL-DISTINCT-ON",
    title="A DISTINCT ON that is not one row-per-key step",
    message=_MESSAGE,
    fix="{advice}",
    doc=(
        "`SELECT DISTINCT ON (keys) ... ORDER BY keys, tie_break` becomes "
        "`per keys first by tie_break` when its keys and ordering all read "
        "the source rows, or all read the projection. One that mixes the "
        "two, names a column by position, or is combined with QUALIFY has "
        "no single place in a pipeline."
    ),
)

SQL_LIMIT_VARIANT = plugin.diagnostic(
    "ERR-SQL-LIMIT-VARIANT",
    title="A LIMIT that is not a row count",
    message=_MESSAGE,
    fix="{advice}",
    doc=(
        "`limit` in ASQL takes a number of rows. `LIMIT 10 PERCENT`, `FETCH "
        "FIRST 5 ROWS WITH TIES` and ClickHouse's `LIMIT n BY key` keep a "
        "set of rows that depends on the data; ASQL says those with "
        "`sample`, a rank filter, or `per ... number by`."
    ),
)

SQL_ALL_SHORTHAND = plugin.diagnostic(
    "ERR-SQL-ALL-SHORTHAND",
    title="GROUP BY ALL or ORDER BY ALL that cannot be spelled out",
    message=_MESSAGE,
    fix="{advice}",
    doc=(
        "`GROUP BY ALL` and `ORDER BY ALL` stand for the columns of the "
        "SELECT list, and ASQL writes those columns out. It cannot when the "
        "list has `*`, a window function or an unnamed column: the columns "
        "are not known from the query text."
    ),
)
