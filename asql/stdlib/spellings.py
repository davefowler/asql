"""How ASQL prints sqlglot nodes back as ASQL, where the default would mislead.

ASQL's `month(x)` truncates, so sqlglot's extraction nodes must not print as
`MONTH(x)`, and a truncation prints as the unit function that was written.
The printers themselves are in `asql/dialect/generator.py`.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp

from asql.core import Plugin
from asql.core.provenance import origin_of
from asql.dialect.generator import (
    EXTRACTION_SPELLINGS,
    extraction_sql,
    no_spelling,
    paren_sql,
    trunc_sql,
)
from asql.functions import ALIAS_FUNC_META, is_extreme, is_matches

plugin = Plugin("asql.spellings")

# `month of year d`, or EXTRACT(MONTH FROM ...) for anything but a column.
for _node in EXTRACTION_SPELLINGS:
    if _node is not exp.Week:
        plugin.spelling(_node)(extraction_sql)


@plugin.spelling(exp.Week)
def _week_sql(node: exp.Expr, generator: t.Any) -> str:
    """MySQL's `WEEK(d, mode)`: mode 3 is the ISO week, which is `week of
    year d`; without a mode it is that database's week, as its EXTRACT is;
    any other mode is a numbering ASQL has no spelling for."""
    mode = node.args.get("mode")
    if mode is None:
        return extraction_sql(node, generator)
    if isinstance(mode, exp.Literal) and mode.name == "3":
        return extraction_sql(exp.WeekOfYear(this=node.this), generator)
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


# `a contains b`, for a match written with the operator: the query has the
# parentheses that needs. One written as a call, or read from SQL, prints as
# the call it is.
def _text_match_sql(node: exp.Expr, generator: t.Any) -> str | None:
    origin = origin_of(node, "infix")
    if origin is None:
        return None
    text, value = node.this, node.expression
    if origin.name.startswith("i"):
        text, value = text.this, value.this
    return f"{generator.sql(text)} {origin.name} {generator.sql(value)}"


for _match in (exp.Contains, exp.StartsWith, exp.EndsWith):
    plugin.spelling(_match)(_text_match_sql)


# `max(a, b)` ignores NULL; a GREATEST is the database's, and prints as one.
def _extreme_sql(node: exp.Expr, generator: t.Any) -> str | None:
    if not is_extreme(node):
        return None
    values = ", ".join(generator.sql(value) for value in (node.this, *node.expressions))
    return f"{node.meta[ALIAS_FUNC_META]}({values})"


plugin.spelling(exp.Greatest)(_extreme_sql)
plugin.spelling(exp.Least)(_extreme_sql)


# `a matches b` is a match anywhere; a REGEXP_LIKE is the database's.
@plugin.spelling(exp.RegexpLike)
def _matches_sql(node: exp.Expr, generator: t.Any) -> str | None:
    if not is_matches(node):
        return None
    return f"{generator.sql(node.this)} matches {generator.sql(node.expression)}"


@plugin.spelling(exp.Extract)
def _extract_sql(node: exp.Expr, generator: t.Any) -> str | None:
    """`EXTRACT(WEEK(MONDAY) FROM d)` (BigQuery) has no ASQL: ASQL's
    `week(monday)` is a truncation of a column."""
    if isinstance(node.this, exp.Var):
        return None
    raise no_spelling(
        f"EXTRACT of {node.this.sql(dialect='bigquery')}, a part that takes an argument",
        "Write `week of year d` for the ISO 8601 week.",
        node=node,
    )


@plugin.spelling(exp.MonthsBetween)
def _months_between_sql(node: exp.Expr, generator: t.Any) -> str:
    """SQL's MONTHS_BETWEEN has a fraction (Oracle, Snowflake, Spark); the
    name in ASQL is the whole months, so it is not printed as that."""
    raise no_spelling(
        "MONTHS_BETWEEN, a number of months with a fraction",
        "Write `months_between(end, start)` for the whole months elapsed.",
        node=node,
    )
