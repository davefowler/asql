"""Values that databases compute differently, written so each gives ASQL's.

Each pass here writes one of ASQL's own nodes (`asql/expressions.py`) as a
target's SQL. The SQL function of the same family is sqlglot's node, which
these do not read: it is the database's own and is written as it stands.

- `max(a, b)` and `min(a, b)` ignore NULL: the largest of the values there
  are, NULL when there is none. `GREATEST(a, b)` is the target's GREATEST.
- `text matches pattern` is true when the pattern is found anywhere in the
  text. `REGEXP_LIKE(text, pattern)` is the target's REGEXP_LIKE.
- `name[:2]` and `name[-2:]` are the first and the last characters, which
  are LEFT and RIGHT where a target has them.
- `round(x)` takes its number of decimals on SQL Server.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp

from asql import expressions as own
from asql.core.targets import TargetTable
from asql.stdlib.targets import written

# -- max(a, b) / min(a, b) -----------------------------------------------------

Written = t.Callable[[exp.Expr], exp.Expr]


def _sql_function(node: exp.Expr) -> type[exp.Func]:
    return exp.Greatest if isinstance(node, own.Largest) else exp.Least


def _ignoring_null(node: exp.Expr) -> exp.Expr:
    """A GREATEST that says it ignores NULL, which sqlglot writes for the
    targets below: the bare function on PostgreSQL and DuckDB, whose own
    does; GREATEST_IGNORE_NULLS on Snowflake; `MAX(COALESCE(a, b),
    COALESCE(b, a))` on SQLite, whose two-argument MAX is NULL for a NULL."""
    return _sql_function(node)(
        this=node.this.copy(),
        expressions=[value.copy() for value in node.expressions],
        ignore_nulls=True,
    )


def _each_falls_back(node: exp.Expr) -> exp.Expr:
    """`GREATEST(COALESCE(a, b), COALESCE(b, a))`: right whichever rule the
    target's GREATEST follows for a NULL argument, so it is asked for as the
    target's own (where sqlglot has a spelling that ignores NULL, Trino's
    `ARRAY_MAX(ARRAY_EXCEPT(...))`, it would wrap these in it)."""
    values = [node.this, *node.expressions]
    covered = [
        exp.Coalesce(
            this=value.copy(),
            expressions=[other.copy() for other in values[at + 1 :] + values[:at]],
        )
        for at, value in enumerate(values)
    ]
    return _sql_function(node)(
        this=covered[0], expressions=covered[1:], ignore_nulls=False
    )


EXTREMES: TargetTable[Written] = TargetTable(
    "`max` and `min` of several values",
    {("duckdb", "postgres", "sqlite", "snowflake"): _ignoring_null},
    standard=_each_falls_back,
)


def write_extremes(ast: exp.Expr, target: str) -> exp.Expr:
    """`max(a, b)` as a GREATEST that ignores NULL on `target`."""

    def step(ast: exp.Expr, node: exp.Expr) -> exp.Expr:
        whole = EXTREMES.of(target, node)(node)
        return written.put(ast, node, whole, EXTREMES.what, target)

    return written.each(ast, (own.Largest, own.Smallest), step)


def write_round_decimals(ast: exp.Expr) -> exp.Expr:
    """`ROUND(x)` as `ROUND(x, 0)`: SQL Server's takes two arguments."""
    for node in ast.find_all(exp.Round):
        if node.args.get("decimals") is None:
            node.set("decimals", exp.Literal.number(0))
    return ast


# -- matches -------------------------------------------------------------------


def _regexp_like(node: exp.Expr) -> exp.Expr:
    return exp.RegexpLike(this=node.this.copy(), expression=node.expression.copy())


def _mysql_search(node: exp.Expr) -> exp.Expr:
    """REGEXP_LIKE there follows the collation of its arguments, which
    ignores case by default; the match type `c` is "case-sensitive
    matching" (MySQL Reference Manual, "Regular Expressions", REGEXP_LIKE)."""
    found = _regexp_like(node)
    found.set("flag", exp.Literal.string("c"))
    return found


def _snowflake_search(node: exp.Expr) -> exp.Expr:
    """REGEXP_LIKE there matches the whole text, as if the pattern stood
    between `^` and `$`; REGEXP_INSTR is the position of a match anywhere."""
    found = exp.func("REGEXP_INSTR", node.this.copy(), node.expression.copy())
    return exp.GT(this=found, expression=exp.Literal.number(0))


# How each target says "the pattern is found somewhere in the text". The
# regular expression itself is the target's flavor.
SEARCH: TargetTable[Written] = TargetTable(
    "`matches`",
    {
        (
            # regexp_matches, `~`, REGEXP_CONTAINS, REGEXP_LIKE, match, RLIKE:
            # each is true for a match of part of the text.
            "duckdb",
            "postgres",
            "redshift",
            "bigquery",
            "oracle",
            "clickhouse",
            "trino",
            "presto",
            "athena",
            "spark",
            "databricks",
            # `a REGEXP b` calls a function the application registers.
            "sqlite",
            # SQL Server 2025's REGEXP_LIKE; earlier versions have none.
            "tsql",
        ): _regexp_like,
        "snowflake": _snowflake_search,
        "mysql": _mysql_search,
    },
)


def search_with_regular_expressions(ast: exp.Expr, target: str) -> exp.Expr:
    """Each `matches` as the target's test for a match anywhere in the text."""

    def step(ast: exp.Expr, node: exp.Expr) -> exp.Expr:
        found = SEARCH.of(target, node)(node)
        return written.put(ast, node, found, SEARCH.what, target)

    return written.each(ast, (own.Matches,), step)


# -- text[:n] / text[-n:] ------------------------------------------------------


def _left_and_right(node: exp.Expr) -> exp.Expr:
    """LEFT and RIGHT, the same on every database that has them."""
    function = exp.Left if isinstance(node, own.FirstCharacters) else exp.Right
    return function(this=node.this.copy(), expression=node.expression.copy())


def _substring(node: exp.Expr) -> exp.Expr:
    """`SUBSTR(x, 1, n)` for the first `n` characters, and for the last
    `SUBSTR(x, MAX(LENGTH(x) - n + 1, 1))`: from the position they start
    at, and from the first where the text is shorter than `n`.

    A negative start is not used, though both have one. SQLite's counts
    from the end and stops at the start of the text (sqlite.org,
    lang_corefunc, substr); Oracle's returns NULL when it would start
    before the text (Oracle SQL Language Reference, SUBSTR), so `'a'[-2:]`
    would be NULL there and not `'a'`. The form here asks neither.

    Edge inputs. A count of 0 gives a start past the end: the empty text on
    SQLite; NULL on Oracle, whose empty text is NULL. A NULL text or count
    is NULL on both. Oracle's LENGTH of an empty text is NULL, as the text
    is."""
    text, count = node.this.copy(), node.expression.copy()
    if isinstance(node, own.FirstCharacters):
        return exp.Substring(this=text, start=exp.Literal.number(1), length=count)
    start = exp.Add(
        this=exp.Sub(this=exp.Length(this=text.copy()), expression=count),
        expression=exp.Literal.number(1),
    )
    first = exp.Greatest(
        this=start, expressions=[exp.Literal.number(1)], ignore_nulls=False
    )
    return exp.Substring(this=text, start=first)


# The targets with no LEFT and RIGHT. Trino (Presto, Athena) has neither:
# sqlglot writes RIGHT as SUBSTR from LENGTH(s) - (n - 1), which is before
# the text when it is shorter than n, and a start of 0 or less is not the
# start of the text there (Trino documentation, "String functions", substr:
# positions start with 1, a negative one counts from the end).
SLICES: TargetTable[Written] = TargetTable(
    "The first and the last characters",
    {("sqlite", "oracle", "trino", "presto", "athena"): _substring},
    standard=_left_and_right,
)


def write_first_and_last_characters(ast: exp.Expr, target: str) -> exp.Expr:
    """`text[:n]` and `text[-n:]` as LEFT and RIGHT, or SUBSTR where the
    target has neither."""

    def step(ast: exp.Expr, node: exp.Expr) -> exp.Expr:
        shorter = SLICES.of(target, node)(node)
        return written.put(ast, node, shorter, SLICES.what, target)

    return written.each(ast, (own.FirstCharacters, own.LastCharacters), step)
