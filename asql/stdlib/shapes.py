"""The kinds of step operand (`asql.core.shapes`) that are ASQL syntax."""

from __future__ import annotations

import typing as t

from sqlglot import exp
from sqlglot.tokens import TokenType

from asql.core import shapes
from asql.stdlib.diagnostics import syntax as dx


def sort_columns(p: t.Any) -> list[exp.Ordered]:
    """The ordering of a ranking step: `-col`, `col desc`, and more of them
    after commas (`first by -order_date, -id`)."""
    ordering: list[exp.Ordered] = []
    while True:
        dashed = descending = bool(p._match(TokenType.DASH))
        column = p._parse_column()
        if column is None:
            p.raise_coded(
                dx.MISSING_EXPRESSION,
                what="a column to order by",
                after="`,`" if ordering else "by",
            )
        word = p._curr
        if p._match(TokenType.DESC) or p._match(TokenType.ASC):
            if dashed:
                # `-col desc`: descending said twice, or `-(col desc)`.
                raise p.coded_error(
                    dx.ORDER_DIRECTION_TWICE,
                    token=word,
                    column=column.sql(dialect="asql"),
                    word=word.text.lower(),
                )
            descending = word.token_type == TokenType.DESC
        ordering.append(exp.Ordered(this=column, desc=descending))
        if not p._match(TokenType.COMMA):
            return ordering


def _column_names(p: t.Any) -> list[exp.Expr] | None:
    """`a, b`, or `(a, b)` as SQL has it: column names and nothing else."""
    wrapped = p._match(TokenType.L_PAREN)
    columns = p._parse_csv(p._parse_column)
    if wrapped:
        p._match_r_paren()
    # Anything but a column name would be left out of the list, and the
    # query would compile with the column still there.
    if not columns or not all(isinstance(c, exp.Column) and c.name for c in columns):
        return None
    return t.cast("list[exp.Expr]", columns)


# `where <condition:condition>`: up to where the next step starts
shapes.kind("condition", lambda p: p.parse_step_expression(), "a condition")
# `extend <columns:expressions>`: amount * 2 as double, tax
shapes.kind(
    "expressions", lambda p: p._parse_expression(), "an expression", several=True
)
# `explode <array:term> as tag`: an expression that takes no `as` of its own
shapes.kind("term", lambda p: p._parse_unary(), "an expression")
# `number by <ordering:sortcolumns>`: -amount, id
shapes.kind("sortcolumns", sort_columns, "a column to order by", many=True)
# `except <columns:names>`: a, b
shapes.kind("names", _column_names, "one or more column names", is_name=True, many=True)


def _whole(p: t.Any) -> exp.Expr | None:
    token = p._curr
    if (
        token is None
        or token.token_type != TokenType.NUMBER
        or not token.text.isdigit()
    ):
        return None
    p._advance()
    return exp.Literal.number(token.text)


# `recurse(manager_id, <depth:whole>)`: a count
shapes.kind("whole", _whole, "a whole number", is_number=True)
