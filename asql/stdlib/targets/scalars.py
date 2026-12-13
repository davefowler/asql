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
from asql.stdlib.targets.date_diff import why_not_repeatable
from asql.stdlib.targets.date_parts import types_on_copy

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

Rounded = t.Callable[[exp.Expr, bool], exp.Expr]


def cast_rounds(operand: exp.Expr, floating: bool) -> exp.Expr:
    """The target's own cast rounds to the nearest."""
    return operand


def _round(operand: exp.Expr, floating: bool) -> exp.Expr:
    """ROUND returns an integer type for an integer argument (ClickHouse:
    "for integer arguments ... returns the same type"; Spark: the result
    type is the argument's for integral and decimal types), so a value that
    has no fraction passes through whole."""
    return exp.Round(this=operand)


def _tsql_round(operand: exp.Expr, floating: bool) -> exp.Expr:
    """ROUND(x, 0): SQL Server's takes the number of decimals, and returns
    the argument's type for int, bigint and decimal (Transact-SQL reference,
    ROUND, "Return types")."""
    return exp.Round(this=operand, decimals=exp.Literal.number(0))


def _sqlite_round(operand: exp.Expr, floating: bool) -> exp.Expr:
    """SQLite's ROUND gives a floating-point value whatever it is given, and
    an integer past 2^53 does not survive one: only a REAL is rounded. Text
    and integers go to the cast as they did."""
    rounded = exp.Round(this=operand)
    if floating or why_not_repeatable(operand) is not None:
        return rounded
    is_real = exp.EQ(
        this=exp.func("TYPEOF", operand.copy()), expression=exp.Literal.string("real")
    )
    return exp.Case().when(is_real, rounded).else_(operand.copy())


# How a number with a fraction is made whole before a cast to an integer
# type, where the cast itself would drop the fraction (2.7 → 2); the other
# targets' casts round to the nearest (2.7 → 3), by each database's
# reference. DuckDB, PostgreSQL and SQLite are executed in the tests. A
# target with no entry gets ROUND, which is right whichever way its cast
# goes.
CAST_ROUNDS: TargetTable[Rounded] = TargetTable(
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
        ): cast_rounds,
        "sqlite": _sqlite_round,
        ("tsql", "fabric"): _tsql_round,
        ("clickhouse", "spark", "databricks"): _round,
    },
    standard=_round,
)

_TEXT_TYPES = exp.DataType.TEXT_TYPES
_WHOLE_TYPES = (
    *_TEXT_TYPES,
    *exp.DataType.INTEGER_TYPES,
    exp.DataType.Type.BOOLEAN,
)
# A DECIMAL column of SQLite can hold an integer past 2^53; a floating-point
# value cannot hold one to lose.
_FLOATING_TYPES = exp.DataType.FLOAT_TYPES


def _is_whole_or_text(value: exp.Expr) -> bool:
    """A value the cast has no fraction to decide about: one that says how
    its fraction went (`round(x)::INT`), a count, a condition, text."""
    value = value.unnest()
    if isinstance(value, exp.Literal):
        return value.is_string or value.is_int
    if isinstance(value, (exp.Cast, exp.TryCast)):
        return value.to.is_type(*_WHOLE_TYPES)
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


def integer_casts(ast: exp.Expr, trying: bool = False) -> list[exp.Cast]:
    """The casts to an integer type of a value that may have a fraction;
    with `trying`, TRY_CAST too."""
    kinds = (exp.Cast, exp.TryCast) if trying else (exp.Cast,)
    return [
        node
        for node in ast.find_all(exp.Cast)
        if type(node) in kinds
        and node.to.is_type(*exp.DataType.INTEGER_TYPES)
        and not _is_whole_or_text(node.this)
    ]


def round_integer_casts(ast: exp.Expr, target: str, schema: t.Any = None) -> exp.Expr:
    """`x::INT` as `CAST(ROUND(x) AS INT)` where the target's cast would
    drop the fraction, and `x` can have one: a column the schema types as an
    integer or as text, or an expression that is one, is cast as it is."""
    casts = integer_casts(ast)
    if not casts:
        return ast
    rounded = CAST_ROUNDS.of(target)
    if rounded is cast_rounds:
        return ast
    # Typed as DuckDB types them, whose functions mean what ASQL's do: to
    # SQLite's annotator `random()` is its own integer RANDOM().
    types = types_on_copy(ast, [node.this for node in casts], schema, "duckdb")
    for node, kind in zip(casts, types, strict=True):
        if kind is not None and kind.is_type(*_WHOLE_TYPES):
            continue
        floating = kind is not None and kind.is_type(*_FLOATING_TYPES)
        node.set("this", rounded(node.this.copy(), floating))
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
