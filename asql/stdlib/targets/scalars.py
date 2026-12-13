"""Values that databases compute differently, written so each gives ASQL's.

What ASQL spells itself means one thing on every target; the SQL function
of the same family is the database's own and is written as it stands.

- `max(a, b)` and `min(a, b)` ignore NULL: the largest of the values there
  are, NULL when there is none. `GREATEST(a, b)` is the target's GREATEST.
- `text matches pattern` is true when the pattern is found anywhere in the
  text. `REGEXP_LIKE(text, pattern)` is the target's REGEXP_LIKE.
- `name[-2:]` and `name[:2]` are RIGHT and LEFT, which SQLite and Oracle
  lack, and `round(x)` takes its number of decimals on SQL Server.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp

from asql.core.targets import TargetTable
from asql.functions import is_extreme, is_matches
from asql.stdlib.targets import written

# -- max(a, b) / min(a, b) -----------------------------------------------------

Written = t.Callable[[exp.Expr], exp.Expr | None]


def _as_sqlglot_writes(node: exp.Expr) -> None:
    return None


def _each_falls_back(node: exp.Expr) -> exp.Expr:
    """`GREATEST(COALESCE(a, b), COALESCE(b, a))`: right whichever rule the
    target's GREATEST follows for a NULL argument."""
    values = [node.this, *node.expressions]
    covered = [
        exp.Coalesce(
            this=value.copy(),
            expressions=[other.copy() for other in values[at + 1 :] + values[:at]],
        )
        for at, value in enumerate(values)
    ]
    return type(node)(this=covered[0], expressions=covered[1:], ignore_nulls=True)


# Where sqlglot writes a GREATEST that ignores NULL from the node saying
# so: PostgreSQL's and DuckDB's own do, and it spells one for SQLite and
# Snowflake.
EXTREMES: TargetTable[Written] = TargetTable(
    "`max` and `min` of several values",
    {("duckdb", "postgres", "sqlite", "snowflake"): _as_sqlglot_writes},
    standard=_each_falls_back,
)


def write_extremes(ast: exp.Expr, target: str) -> exp.Expr:
    """`max(a, b)` as a GREATEST that ignores NULL on `target`. A GREATEST
    written as one is the target's function, whichever rule that follows."""
    # Innermost first: an operand is written before what holds it copies it.
    for node in reversed(list(ast.find_all(exp.Greatest, exp.Least))):
        if not is_extreme(node):
            # The bare function: sqlglot writes a CASE around DuckDB's,
            # which ignores NULL, for a node that says it does not.
            node.set("ignore_nulls", target == "duckdb")
        elif node.expressions:
            whole = EXTREMES.of(target, node)(node)
            if whole is not None:
                ast = written.put(ast, node, whole, EXTREMES.what, target)
    return ast


def write_round_decimals(ast: exp.Expr) -> exp.Expr:
    """`ROUND(x)` as `ROUND(x, 0)`: SQL Server's takes two arguments."""
    for node in ast.find_all(exp.Round):
        if node.args.get("decimals") is None:
            node.set("decimals", exp.Literal.number(0))
    return ast


# -- matches -------------------------------------------------------------------


def _as_written(node: exp.RegexpLike) -> exp.Expr:
    return node


def _snowflake_search(node: exp.RegexpLike) -> exp.Expr:
    """REGEXP_LIKE there matches the whole text, as if the pattern stood
    between `^` and `$`; REGEXP_INSTR is the position of a match anywhere."""
    found = exp.func("REGEXP_INSTR", node.this.copy(), node.expression.copy())
    return exp.paren(exp.GT(this=found, expression=exp.Literal.number(0)))


# How each target says "the pattern is found somewhere in the text". The
# regular expression itself is the target's flavor.
SEARCH: TargetTable[t.Callable[[exp.RegexpLike], exp.Expr]] = TargetTable(
    "`matches`",
    {
        (
            # regexp_matches, `~`, REGEXP_CONTAINS, REGEXP_LIKE, match, RLIKE:
            # each is true for a match of part of the text.
            "duckdb",
            "postgres",
            "redshift",
            "bigquery",
            "mysql",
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
        ): _as_written,
        "snowflake": _snowflake_search,
    },
)


def search_with_regular_expressions(ast: exp.Expr, target: str) -> exp.Expr:
    """Each `matches` as the target's test for a match anywhere in the text."""
    for node in list(ast.find_all(exp.RegexpLike)):
        if not is_matches(node):
            continue
        found = SEARCH.of(target, node)(node)
        if found is not node:
            ast = written.put(ast, node, found, "`matches`", target)
    return ast


# -- left / right --------------------------------------------------------------


def _substring(node: exp.Expr) -> exp.Expr:
    """`LEFT(x, n)` as `SUBSTRING(x, 1, n)` and `RIGHT(x, n)` as
    `SUBSTRING(x, -n)`: SUBSTR counts a negative start from the end."""
    text, count = node.this.copy(), node.expression.copy()
    if isinstance(node, exp.Left):
        return exp.Substring(this=text, start=exp.Literal.number(1), length=count)
    if isinstance(count, exp.Literal) and count.is_int and int(count.this) > 0:
        return exp.Substring(this=text, start=exp.Neg(this=count))
    # A count of 0 is no characters, and `-0` would be all of them: from the
    # position the last `count` characters start at.
    start = exp.Add(
        this=exp.Sub(this=exp.Length(this=text.copy()), expression=count),
        expression=exp.Literal.number(1),
    )
    first = exp.Greatest(
        this=start, expressions=[exp.Literal.number(1)], ignore_nulls=False
    )
    return exp.Substring(this=text, start=first)


# The targets with no LEFT and RIGHT that sqlglot prints them for all the
# same. The two functions are the same on every database that has them.
SLICES: TargetTable[Written] = TargetTable(
    "`LEFT` and `RIGHT`",
    {("sqlite", "oracle"): _substring},
    standard=_as_sqlglot_writes,
)


def write_left_and_right(ast: exp.Expr, target: str) -> exp.Expr:
    """`LEFT` and `RIGHT` where the target has neither."""
    for node in list(ast.find_all(exp.Left, exp.Right)):
        shorter = SLICES.of(target, node)(node)
        if shorter is not None:
            ast = written.put(ast, node, shorter, SLICES.what, target)
    return ast
