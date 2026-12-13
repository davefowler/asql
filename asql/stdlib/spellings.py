"""How ASQL prints sqlglot nodes back as ASQL, where the default would mislead.

ASQL's `month(x)` truncates, so sqlglot's extraction nodes must not print as
`MONTH(x)`, and a truncation prints as the unit function that was written.
The printers themselves are in `asql/dialect/generator.py`.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp

from asql.core import Plugin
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
    plugin.spelling(_node)(extraction_sql)

# `month(d)`, `week_monday(d)`, ... for DATE_TRUNC.
plugin.spelling(exp.DateTrunc)(trunc_sql)
plugin.spelling(exp.TimestampTrunc)(trunc_sql)

# A Sunday-start week is a parenthesized shift; it prints as the function.
plugin.spelling(exp.Paren)(paren_sql)


# `a contains b`; `a icontains b` when both sides are lowered, which is what
# it means.
_TEXT_MATCHES: dict[type[exp.Expr], str] = {
    exp.Contains: "contains",
    exp.StartsWith: "starts with",
    exp.EndsWith: "ends with",
}
# Operands the operator form takes without parentheses.
_PLAIN_OPERANDS = (exp.Column, exp.Literal, exp.Func, exp.Paren)


def _text_match_sql(node: exp.Expr, generator: t.Any) -> str | None:
    text, value = node.this, node.expression
    insensitive = isinstance(text, exp.Lower) and isinstance(value, exp.Lower)
    if insensitive:
        text, value = text.this, value.this
    if not (
        isinstance(text, _PLAIN_OPERANDS) and isinstance(value, _PLAIN_OPERANDS)
    ) or node.args.get("json_scope"):
        return None  # the call form: `CONTAINS(a + b, c)`
    word = ("i" if insensitive else "") + _TEXT_MATCHES[type(node)]
    return f"{generator.sql(text)} {word} {generator.sql(value)}"


for _match in _TEXT_MATCHES:
    plugin.spelling(_match)(_text_match_sql)


@plugin.spelling(exp.MonthsBetween)
def _months_between_sql(node: exp.Expr, generator: t.Any) -> str:
    """SQL's MONTHS_BETWEEN has a fraction (Oracle, Snowflake, Spark); the
    name in ASQL is the whole months, so it is not printed as that."""
    raise no_spelling(
        "MONTHS_BETWEEN, a number of months with a fraction",
        "Write `months_between(end, start)` for the whole months elapsed.",
        node=node,
    )
