"""Dialect spellings of ARG_MAX / ARG_MIN (`first(x order by k)` in an aggregate block)."""

from __future__ import annotations

from sqlglot import exp

from asql.core.targets import has
from asql.errors import ASQLDialectError
from asql.stdlib.diagnostics.targets import TARGET_NO_ARG_MAX


def transform_arg_max_min(stmt: exp.Expr, dialect: str) -> exp.Expr:
    """Spell ARG_MAX / ARG_MIN for targets without a native form: an ordered
    ARRAY_AGG where there is one, an error naming the alternative where not.
    """
    name = dialect.lower()
    nodes = list(stmt.find_all(exp.ArgMax, exp.ArgMin))
    if not nodes or has(name, "arg_max"):
        return stmt
    if not has(name, "ordered_array_agg"):
        written = "arg_max" if isinstance(nodes[0], exp.ArgMax) else "arg_min"
        raise ASQLDialectError.from_code(
            TARGET_NO_ARG_MAX, node=nodes[0], target=dialect, function=written
        )
    for node in nodes:
        ordered = exp.Ordered(
            this=node.expression.copy(),
            desc=isinstance(node, exp.ArgMax),
            nulls_first=False,
        )
        agg = exp.ArrayAgg(this=exp.Order(this=node.this.copy(), expressions=[ordered]))
        # sqlglot indexes brackets from 0 and adds the dialect's base on output
        node.replace(
            exp.Bracket(this=exp.Paren(this=agg), expressions=[exp.Literal.number(0)])
        )
    return stmt
