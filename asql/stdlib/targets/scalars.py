"""Values that databases compute differently, written so each gives ASQL's.

- `max(a, b)` / `greatest(a, b)` (and `min` / `least`) ignore NULL: the
  largest of the values there are, NULL when there is none.
- `x::INT` of a number with a fraction rounds to the nearest integer.
- `text matches pattern` is true when the pattern is found anywhere in the
  text.
- `name[-2:]` and `name[:2]` are RIGHT and LEFT, which SQLite and Oracle
  lack.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp

from asql.core.targets import TargetTable

# -- greatest / least ----------------------------------------------------------

# Where sqlglot writes a GREATEST that ignores NULL: PostgreSQL's and DuckDB's
# own do, and it spells one for SQLite and Snowflake. Anywhere else each
# argument falls back to the others, which is right whichever rule the
# target's GREATEST follows, so a target needs no entry to be given it.
_IGNORES_NULL = frozenset({"duckdb", "postgres", "sqlite", "snowflake"})


def ignore_null_extremes(ast: exp.Expr, target: str) -> exp.Expr:
    """`GREATEST(a, b)` as `GREATEST(COALESCE(a, b), COALESCE(b, a))` where
    the target's own may give NULL for a NULL argument."""
    if target in _IGNORES_NULL:
        return ast
    for node in ast.find_all(exp.Greatest, exp.Least):
        values = [node.this, *node.expressions]
        if len(values) < 2 or not node.args.get("ignore_nulls"):
            continue
        covered = [
            exp.Coalesce(
                this=value.copy(),
                expressions=[other.copy() for other in values[at + 1 :] + values[:at]],
            )
            for at, value in enumerate(values)
        ]
        node.set("this", covered[0])
        node.set("expressions", covered[1:])
    return ast


# -- casts to an integer -------------------------------------------------------

# Whether a cast of a number with a fraction to an integer type rounds to
# the nearest (2.7 → 3), by each database's reference; the others drop the
# fraction (2.7 → 2). DuckDB, PostgreSQL and SQLite are executed in the tests.
_CAST_ROUNDS = TargetTable(
    "A cast to an integer",
    {
        (
            "duckdb",
            "postgres",
            "redshift",
            "snowflake",
            "bigquery",
            "mysql",
            "oracle",
            "trino",
            "presto",
            "athena",
        ): True,
        ("sqlite", "tsql", "clickhouse", "spark", "databricks"): False,
    },
    otherwise="say how the fraction goes, which needs no entry: "
    "`round(x)::INT`, `floor(x)::INT`",
)

_TEXT_TYPES = exp.DataType.TEXT_TYPES


def _is_whole_or_text(value: exp.Expr) -> bool:
    """A value the cast has no fraction to decide about: one that says how
    its fraction went (`round(x)::INT`), a count, a condition, text."""
    value = value.unnest()
    if isinstance(value, exp.Literal):
        return value.is_string or value.is_int
    if isinstance(value, (exp.Cast, exp.TryCast)):
        return value.to.is_type(*_TEXT_TYPES, *exp.DataType.INTEGER_TYPES)
    return isinstance(
        value,
        (
            exp.Round,
            exp.Floor,
            exp.Ceil,
            exp.Trunc,
            exp.Count,
            exp.Length,
            exp.Predicate,
            exp.Connector,
            exp.Not,
            exp.Boolean,
            exp.Null,
        ),
    )


def round_integer_casts(ast: exp.Expr, target: str) -> exp.Expr:
    """`x::INT` as `CAST(ROUND(x) AS INT)` where the target's cast would
    drop the fraction."""
    for node in list(ast.find_all(exp.Cast)):
        if type(node) is not exp.Cast or not node.to.is_type(
            *exp.DataType.INTEGER_TYPES
        ):
            continue
        if _is_whole_or_text(node.this) or _CAST_ROUNDS.of(target, node):
            continue
        # SQL Server's ROUND takes the number of decimals.
        decimals = exp.Literal.number(0) if target == "tsql" else None
        node.set("this", exp.Round(this=node.this.copy(), decimals=decimals))
    return ast


# -- matches -------------------------------------------------------------------


def _as_written(node: exp.RegexpLike) -> exp.Expr:
    return node


def _snowflake_search(node: exp.RegexpLike) -> exp.Expr:
    """REGEXP_LIKE there matches the whole text, as if the pattern stood
    between `^` and `$`; REGEXP_INSTR is the position of a match anywhere."""
    args = [node.this.copy(), node.expression.copy()]
    flag = node.args.get("flag")
    if flag is not None:
        # position, occurrence, option, then the parameters
        args += [exp.Literal.number(1), exp.Literal.number(1), exp.Literal.number(0)]
        args.append(flag.copy())
    found = exp.Anonymous(this="REGEXP_INSTR", expressions=args)
    return exp.paren(exp.GT(this=found, expression=exp.Literal.number(0)))


# How each target says "the pattern is found somewhere in the text". The
# regular expression itself is the target's flavor.
_SEARCH: TargetTable[t.Callable[[exp.RegexpLike], exp.Expr]] = TargetTable(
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
        written = _SEARCH.of(target, node)(node)
        if written is not node:
            written.comments = node.comments
            if node is ast:
                ast = written
            else:
                node.replace(written)
    return ast


# -- left / right --------------------------------------------------------------

# The targets with no LEFT and RIGHT that sqlglot prints them for all the
# same. Their SUBSTR counts a negative start from the end of the text.
_NO_LEFT_RIGHT = frozenset({"sqlite", "oracle"})


def write_left_and_right(ast: exp.Expr, target: str) -> exp.Expr:
    """`LEFT(x, n)` as `SUBSTRING(x, 1, n)` and `RIGHT(x, n)` as
    `SUBSTRING(x, -n)`, where the target has neither."""
    if target not in _NO_LEFT_RIGHT:
        return ast
    for node in list(ast.find_all(exp.Left, exp.Right)):
        text, count = node.this.copy(), node.expression.copy()
        written: exp.Expr
        if isinstance(node, exp.Left):
            written = exp.Substring(
                this=text, start=exp.Literal.number(1), length=count
            )
        elif isinstance(count, exp.Literal) and count.is_int and int(count.this) > 0:
            written = exp.Substring(this=text, start=exp.Neg(this=count))
        else:
            # A count of 0 is no characters, and `-0` would be all of them:
            # from the position the last `count` characters start at.
            start = exp.Add(
                this=exp.Sub(this=exp.Length(this=text.copy()), expression=count),
                expression=exp.Literal.number(1),
            )
            first = exp.Greatest(
                this=start, expressions=[exp.Literal.number(1)], ignore_nulls=False
            )
            written = exp.Substring(this=text, start=first)
        written.comments = node.comments
        if node is ast:
            ast = written
        else:
            node.replace(written)
    return ast
