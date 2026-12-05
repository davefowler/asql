"""SQL → ASQL: SQL the ASQL generator has no way to write.

The generator never prints a query without a clause it cannot spell; it
raises one of these, naming the clause. `{clause}` is what was found in the
SQL, `{advice}` what to write in its place.
"""

from asql.stdlib.diagnostics import plugin

_MESSAGE = "Cannot write this SQL as ASQL: there is no ASQL spelling for {clause}"

NO_ASQL_SPELLING = plugin.diagnostic(
    "ERR-NO-ASQL-SPELLING",
    title="SQL that ASQL cannot spell",
    message=_MESSAGE,
    fix="{advice}",
    doc=(
        "Converting SQL to ASQL met a clause ASQL has no syntax for: a "
        "locking clause, `ORDER SIBLINGS BY`, `ORDER BY ... WITH FILL`, the "
        "SEARCH or CYCLE clause of a recursive CTE, a join option. Dropping "
        "it would change what the query returns, so the conversion stops. "
        "Where ASQL has another way to get the same rows the fix names it; "
        "otherwise the query stays in SQL, which ASQL also reads."
    ),
)

SQL_JOIN_USING = plugin.diagnostic(
    "ERR-SQL-JOIN-USING",
    title="JOIN ... USING that ASQL cannot write as ON",
    message=_MESSAGE,
    fix="{advice}",
    doc=(
        "ASQL joins are written with ON. `a JOIN b USING (id)` is rewritten "
        "to `on a.id = b.id` when it is the first join of a SELECT. After "
        "another join, USING does not say which earlier table the column "
        "comes from, and under FULL JOIN the merged column is neither "
        "side's, so the rewrite would be a guess. `SELECT *` over USING "
        "returns the merged column once and over ON once per table, so "
        "that too is refused: list the columns."
    ),
)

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

SQL_SAFE_FUNCTION = plugin.diagnostic(
    "ERR-SQL-SAFE-FUNCTION",
    title="A TRY_ or SAFE function",
    message=_MESSAGE,
    fix="{advice}",
    doc=(
        "`TRY_TO_NUMBER(x)` and BigQuery's `SAFE.` prefix return NULL where "
        "the plain function raises. ASQL would print the plain function, "
        "and the converted query would fail on the rows the original "
        "tolerated. `TRY_CAST` is the one such form ASQL writes."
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
