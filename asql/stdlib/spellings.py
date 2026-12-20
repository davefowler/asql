"""How ASQL prints sqlglot nodes back as ASQL, where the default would mislead.

ASQL's `month(x)` truncates, so sqlglot's extraction nodes must not print as
`MONTH(x)`, and a truncation prints as the unit function that was written.
The printers themselves are in `asql/dialect/generator.py`.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp

from asql import expressions as own
from asql.core import Plugin
from asql.dialect.diagnostics import SQL_SAFE_FUNCTION
from asql.dialect.generator import (
    EXTRACTION_SPELLINGS,
    extraction_sql,
    no_spelling,
    paren_sql,
    trunc_sql,
)

plugin = Plugin("asql.spellings")

# `month of year d`, or EXTRACT(MONTH FROM ...) for anything but a column.
for _node in EXTRACTION_SPELLINGS:
    if _node not in (exp.Week, exp.WeekOfYear):
        plugin.spelling(_node)(extraction_sql)


def _part_sql(node: type[own.DatePart], operand: exp.Expr, generator: t.Any) -> str:
    """`week of year d` for a column, the call form for anything else."""
    if isinstance(operand, exp.Column):
        return f"{node.spelling} {generator.sql(operand)}"
    return f"{node.sql_name().lower()}({generator.sql(operand)})"


def _date_part_sql(node: exp.Expr, generator: t.Any) -> str:
    assert isinstance(node, own.DatePart)
    return _part_sql(type(node), node.this, generator)


for _part in own.DatePart.__subclasses__():
    plugin.spelling(_part)(_date_part_sql)


@plugin.spelling(exp.WeekOfYear)
def _week_of_year_sql(node: exp.Expr, generator: t.Any) -> str:
    """WEEKOFYEAR is the ISO week on the databases that have it (MySQL,
    Spark, DuckDB), which is what ASQL spells."""
    return _part_sql(own.WeekOfYear, node.this, generator)


@plugin.spelling(exp.Week)
def _week_sql(node: exp.Expr, generator: t.Any) -> str:
    """MySQL's `WEEK(d, mode)`: mode 3 is the ISO week, which is `week of
    year d`; without a mode it is that database's week, as its EXTRACT is;
    any other mode is a numbering ASQL has no spelling for."""
    mode = node.args.get("mode")
    if mode is None:
        return f"EXTRACT(WEEK FROM {generator.sql(node.this)})"
    if isinstance(mode, exp.Literal) and mode.name == "3":
        return _part_sql(own.WeekOfYear, node.this, generator)
    raise no_spelling(
        f"WEEK with the mode {mode.sql(dialect='mysql')}",
        "Write `week of year d` for the ISO 8601 week (mode 3), or keep "
        "this query in SQL.",
        node=node,
    )


# `month(d)`, `week_monday(d)`, ... for DATE_TRUNC.
plugin.spelling(exp.DateTrunc)(trunc_sql)
plugin.spelling(exp.TimestampTrunc)(trunc_sql)

# A Sunday-start week is a parenthesized shift; it prints as the function.
plugin.spelling(exp.Paren)(paren_sql)


# -- ASQL's own nodes, as they are written -------------------------------------

_MATCH_WORDS: dict[type[exp.Expr], str] = {
    own.TextContains: "contains",
    own.TextStartsWith: "starts with",
    own.TextEndsWith: "ends with",
}


def _text_match_sql(node: exp.Expr, generator: t.Any) -> str:
    """`a contains b`; `a icontains b` when both sides are lowered, which
    is what it means."""
    text, value, word = node.this, node.expression, _MATCH_WORDS[type(node)]
    if isinstance(text, exp.Lower) and isinstance(value, exp.Lower):
        text, value, word = text.this, value.this, f"i{word}"
    return f"{generator.sql(text)} {word} {generator.sql(value)}"


for _match in _MATCH_WORDS:
    plugin.spelling(_match)(_text_match_sql)


@plugin.spelling(own.Matches)
def _matches_sql(node: exp.Expr, generator: t.Any) -> str:
    return f"{generator.sql(node.this)} matches {generator.sql(node.expression)}"


def _extreme_sql(node: exp.Expr, generator: t.Any) -> str:
    values = ", ".join(generator.sql(value) for value in (node.this, *node.expressions))
    return f"{'max' if isinstance(node, own.Largest) else 'min'}({values})"


plugin.spelling(own.Largest)(_extreme_sql)
plugin.spelling(own.Smallest)(_extreme_sql)


@plugin.spelling(exp.Bracket)
def _subscript_sql(node: exp.Expr, generator: t.Any) -> str | None:
    """`a[1]` read from a database that counts from one is `a[0]`: sqlglot
    records the base it was written in (`source_offset`) and moves the index
    only under an operand it knows to be an array, so say it is a position."""
    if node.args.get("safe"):
        raise no_spelling(
            "BigQuery's SAFE_OFFSET / SAFE_ORDINAL, a subscript that is NULL "
            "past the end of the array",
            "Keep this query in SQL, or test the length first: ASQL's `a[0]` "
            "is BigQuery's `a[OFFSET(0)]`, which raises there.",
            SQL_SAFE_FUNCTION,
            node,
        )
    base = node.args.get("source_offset")
    index = node.expressions[0] if len(node.expressions) == 1 else None
    if not base or node.args.get("offset") is not None:
        return None
    if not (isinstance(index, exp.Literal) and index.is_int):
        return None
    if index.to_py() < base:
        # No element of an array that counts from `base`: NULL there, or
        # PostgreSQL's first element of a JSON array. ASQL's `[0]` is the
        # first element of an array, which is neither.
        raise no_spelling(
            f"the subscript [{index.name}] of a database whose arrays count "
            f"from {base}",
            "Keep this query in SQL. For an element of a JSON array write "
            f"`j -> {index.name}`; for the first element of an array, "
            f"`a[{base}]` in the SQL, which is ASQL's `a[0]`.",
            node=node,
        )
    positional = node.copy()
    positional.set("offset", base)
    return t.cast(str, generator.bracket_sql(positional))


def _unwrapped(node: exp.Expr) -> exp.Expr:
    return _unwrapped(node.this) if isinstance(node, exp.Paren) else node


def _is_whole(node: exp.Expr) -> bool:
    node = _unwrapped(node)
    return node.is_int or (
        isinstance(node, exp.Cast) and node.is_type(*exp.DataType.INTEGER_TYPES)
    )


def _is_fraction(node: exp.Expr) -> bool:
    node = _unwrapped(node)
    return (
        (isinstance(node, exp.Literal) and node.is_number and not node.is_int)
        or (isinstance(node, exp.Cast) and node.is_type(*exp.DataType.REAL_TYPES))
        # Seconds, with their fraction: never an integer.
        or (isinstance(node, exp.Extract) and node.name.upper() == "EPOCH")
    )


@plugin.spelling(exp.Div)
def _division_sql(node: exp.Expr, generator: t.Any) -> str | None:
    """SQL's `/` from a database where two integers divide to an integer
    (PostgreSQL, SQLite, SQL Server, Trino: sqlglot's `typed`). ASQL's `/`
    never truncates, so it is that division only beside an operand that is
    visibly a fraction; between two that are visibly whole it is `div`; and
    where the SQL does not say, the query would mean something else."""
    if not node.args.get("typed"):
        return None
    left, right = node.this, node.expression
    if _is_fraction(left) or _is_fraction(right):
        return None
    if _is_whole(left) and _is_whole(right):
        if node.args.get("safe"):
            right = exp.Nullif(this=right.copy(), expression=exp.Literal.number(0))
        return t.cast(
            str, generator.sql(exp.IntDiv(this=left.copy(), expression=right))
        )
    written = node.sql()
    raise no_spelling(
        f"`{written}`, a division that is whole when both operands are "
        "integers and a fraction otherwise: ASQL's `/` is always a fraction",
        "Say which in the SQL: cast an operand for a fraction "
        f"(`CAST({left.sql()} AS DOUBLE PRECISION) / {right.sql()}`, or a "
        "literal with a decimal point), or cast both to an integer type for "
        "whole division, which ASQL writes `a div b`.",
        node=node,
    )


@plugin.spelling(own.FirstCharacters)
def _first_characters_sql(node: exp.Expr, generator: t.Any) -> str:
    return f"{generator.sql(node.this)}[:{generator.sql(node.expression)}]"


@plugin.spelling(own.LastCharacters)
def _last_characters_sql(node: exp.Expr, generator: t.Any) -> str:
    return f"{generator.sql(node.this)}[-{generator.sql(node.expression)}:]"


@plugin.spelling(exp.Extract)
def _extract_sql(node: exp.Expr, generator: t.Any) -> str | None:
    """`EXTRACT(WEEK(MONDAY) FROM d)` (BigQuery): a part that takes an
    argument, which the ASQL text would drop. A name or a string for the
    part is printed as any EXTRACT is."""
    if not isinstance(node.this, exp.WeekStart):
        return None
    raise no_spelling(
        f"EXTRACT of {node.this.sql(dialect='bigquery')}, a part that takes an argument",
        "Keep this query in SQL: ASQL's `week of year d` is the ISO 8601 "
        "week, which starts on Monday and is numbered otherwise.",
        node=node,
    )


def _several_of_an_aggregate_sql(node: exp.Expr, generator: t.Any) -> str | None:
    """DuckDB's `MAX(x, n)`, the n largest of a column: in ASQL two
    arguments are the larger of two values."""
    if not node.args.get("count") and not node.expressions:
        return None
    name = "MAX" if isinstance(node, exp.Max) else "MIN"
    raise no_spelling(
        f"{name} with a second argument, an aggregate of several rows",
        "Keep this query in SQL: ASQL's two-argument "
        f"`{name.lower()}` compares values of one row.",
        node=node,
    )


plugin.spelling(exp.Max)(_several_of_an_aggregate_sql)
plugin.spelling(exp.Min)(_several_of_an_aggregate_sql)


@plugin.spelling(exp.MonthsBetween)
def _months_between_sql(node: exp.Expr, generator: t.Any) -> str:
    """SQL's MONTHS_BETWEEN has a fraction (Oracle, Snowflake, Spark); the
    name in ASQL is the whole months, so it is not printed as that."""
    raise no_spelling(
        "MONTHS_BETWEEN, a number of months with a fraction",
        "Write `months_between(end, start)` for the whole months elapsed.",
        node=node,
    )
