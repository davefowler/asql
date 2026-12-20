"""Dialect spellings of ARG_MAX / ARG_MIN (`first(x order by k)` in an aggregate block)."""

from __future__ import annotations

from sqlglot import exp
from sqlglot.dialects.dialect import Dialect

from asql.errors import ASQLDialectError
from asql.stdlib.diagnostics.targets import TARGET_NO_ARG_MAX
from asql.stdlib.grouping import pick_text

# sqlglot spells these natively (ARG_MAX, MAX_BY, argMax, ...).
_NATIVE = frozenset(
    {
        "duckdb",
        "snowflake",
        "bigquery",
        "clickhouse",
        "spark",
        "databricks",
        "trino",
        "presto",
    }
)
# No native form, but an ordered ARRAY_AGG exists.
_ARRAY_AGG = frozenset({"postgres", "redshift"})


def transform_arg_max_min(stmt: exp.Expr, dialect: str) -> exp.Expr:
    """Spell ARG_MAX / ARG_MIN for targets without a native form: an ordered
    ARRAY_AGG where there is one, an error naming the alternative where not.
    """
    name = dialect.lower()
    nodes = list(stmt.find_all(exp.ArgMax, exp.ArgMin))
    if not nodes or name in _NATIVE:
        return stmt
    if name not in _ARRAY_AGG:
        function = "arg_max" if isinstance(nodes[0], exp.ArgMax) else "arg_min"
        raise ASQLDialectError.from_code(
            TARGET_NO_ARG_MAX,
            node=nodes[0],
            target=dialect,
            function=function,
            written=pick_text(nodes[0]),
        )
    base = Dialect.get_or_raise(name).INDEX_OFFSET
    for node in nodes:
        ordered = exp.Ordered(
            this=node.expression.copy(),
            desc=isinstance(node, exp.ArgMax),
            nulls_first=False,
        )
        agg = exp.ArrayAgg(this=exp.Order(this=node.this.copy(), expressions=[ordered]))
        # The first element is at the target's own array base, and `offset`
        # says the index already counts from it: nothing is left for sqlglot
        # to shift, whether or not it can tell that the operand is an array.
        node.replace(
            exp.Bracket(
                this=exp.Paren(this=agg),
                expressions=[exp.Literal.number(base)],
                offset=base,
            )
        )
    return stmt
