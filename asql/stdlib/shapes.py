"""The kinds of step operand (`asql.core.shapes`) that are ASQL syntax."""

from __future__ import annotations

import typing as t

from sqlglot import exp
from sqlglot.tokens import TokenType

from asql.core import shapes


def _aliased(p: t.Any) -> exp.Expr | None:
    """`expression [as name]`."""
    value = p._parse_assignment()
    if value is not None and p._match(TokenType.ALIAS):
        name = p.expect(p._parse_id_var(), "a name", after="as")
        return exp.Alias(this=value, alias=name)
    return t.cast("exp.Expr | None", value)


# `<columns:expressions>`: amount * 2 as double, tax
shapes.kind("expressions", _aliased, "one or more expressions", several=True)
