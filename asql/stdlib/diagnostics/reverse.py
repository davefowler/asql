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

STEP_NOT_WRITTEN = plugin.diagnostic(
    "ERR-STEP-NOT-WRITTEN",
    title="A step that does not say how it is written back",
    message="Cannot write the step `{step}` back: {why}",
    fix=(
        "In the query: put `{step}` in a stage of its own (`stash as "
        "<name>` before it and a new `from <name>`, and the same after it "
        "when a later step adds to what it wrote), and call no `def` in "
        "it. In the plugin: give the step a `print` hook where it is "
        "registered (`plugin.step(..., print=...)`), which writes it from "
        "the query as it stands."
    ),
    doc=(
        "Printing a query as ASQL, or as the visual editor's JSON, writes "
        "each step the way its registration says. A step registered without "
        "a `print` hook is written as the text it was parsed from, and that "
        "holds only while the text says all the step did. It does not when "
        "the step added to a clause another step wrote, when a later step "
        "changed what it built, when the step came out of a `def` or calls "
        "one in its operands (the text without the `def` says something "
        "else; a call to a plugin's `def` whose body is the one step is "
        "written as the call), or when it closed the stage before it and "
        "its text cannot be put where that stage ends. What is written is "
        "also read again and compared with the query: a step that changed "
        "a clause another step wrote on the spot, or added a CTE, leaves "
        "text that reads as another query. Writing the step's text all the "
        "same would print a query that reads differently, so the conversion "
        "stops."
    ),
)

STEP_PRINT_HOOK = plugin.diagnostic(
    "ERR-STEP-PRINT-HOOK",
    title="A step's print hook that does not write the step",
    message="Cannot write the query back with the step `{step}`: {why}",
    fix=(
        "In the plugin: make the `print` hook of `{step}` write the clause "
        "as it stands in the query (every condition of a WHERE, not only "
        "its own), and return None where the clause is not the step's. In "
        "the query: put `{step}` in a stage of its own (`stash as <name>` "
        "before it and a new `from <name>`)."
    ),
    doc=(
        "A query written as ASQL, or as the visual editor's JSON, is read "
        "again before it is returned, and has to read as the query that was "
        "written. With a plugin's step in it, it did not: the step's `print` "
        "hook wrote text that parses to something else or returned no text "
        "at all, or a step changed a clause another step wrote in a way no "
        "hook writes. The text would be another query, so the conversion "
        "stops."
    ),
)

STEP_NOT_VERIFIED = plugin.diagnostic(
    "ERR-STEP-NOT-VERIFIED",
    title="A plugin step whose text could not be checked",
    message=(
        "The query with the step `{step}` cannot be checked to read back "
        "as itself: {why}"
    ),
    fix=(
        "Write the query without the step, as the clauses it stands for, "
        "or keep it in SQL and do not write it as ASQL. Nothing here says the "
        "step's `print` hook is wrong: what the query holds beside the step "
        "has no ASQL the step's text could be compared with."
    ),
    doc=(
        "A query a plugin's step ran for is read again after it is written, "
        "and where it does not read back as itself the text with the step "
        "is compared with the same query written as plain clauses. Here "
        "that second text could not be read (a DISTINCT ON, for one, has no "
        "plain clause), or it reads as another query than the one written, "
        "so nothing says whether the step is written right. The text is "
        "not handed over unchecked."
    ),
)
