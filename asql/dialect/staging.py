"""Shared by the pipeline parser and the steps registered on it.

A pipeline is built one step at a time onto a SELECT. These are the small
pieces of state and construction every step agrees on.
"""

from __future__ import annotations

import re
import typing as t

from sqlglot import exp
from sqlglot.tokens import TokenType

from asql.expressions import Spine


def unwrap_spine(key: exp.Expr) -> exp.Expr:
    """The GROUP BY key without its spine() marker: `spine(x)` → x,
    `spine(x) as m` → `x as m`."""
    if isinstance(key, Spine):
        return key.this
    if isinstance(key, exp.Alias) and isinstance(key.this, Spine):
        return exp.Alias(this=key.this.this, alias=key.args["alias"])
    return key


def except_columns(names: set[tuple[str, str]]) -> list[exp.Column]:
    """EXCEPT list entries, qualified as written and in a stable order."""
    return [exp.column(name, table=table or None) for table, name in sorted(names)]


def is_plain_star_projection(query: exp.Query) -> bool:
    """True when the query still projects a bare `*`: no columns chosen and no
    column operator (`except`, `rename`, `replace`) applied to the star."""
    expressions = query.expressions
    if len(expressions) != 1 or not isinstance(expressions[0], exp.Star):
        return False
    star = expressions[0]
    return not any(star.args.get(k) for k in ("except_", "except", "replace", "rename"))


def select_all(table: exp.Expr) -> exp.Select:
    """Create SELECT * FROM table expression.

    Every pipeline starts as this.
    """
    return exp.select("*").from_(table, copy=False)


# query.meta key: "block" once an aggregate block fixed the grouped projection, "bare"
# for a `group by k` still awaiting its select, "selected" after that select.
GROUP_STAGE = "asql_group_stage"

# query.meta key set on the pass-through `SELECT * FROM name` that `stash as name`
# leaves behind, so a following top-level `from` can start a new pipeline over it.
STASHED = "asql_stashed"

# Names the pipe parser gives the stages it closes itself.
AUTO_CTE_RE = re.compile(r"__tmp\d+")


# Each dialect spells intervals differently; a structured unit lets sqlglot
# emit INTERVAL '7' DAY (BigQuery, MySQL, Trino) or INTERVAL '7 DAY' (Postgres).
def time_interval(number: str, unit: str) -> exp.Interval:
    return exp.Interval(
        this=exp.Literal.string(number), unit=exp.var(unit.upper().removesuffix("S"))
    )


def merged_with(*withs: exp.With) -> exp.With:
    """One WITH holding the CTEs of each, in order. It is RECURSIVE when one
    of them was: the keyword covers the whole list."""
    return exp.With(
        expressions=[cte for with_ in withs for cte in with_.expressions],
        recursive=any(with_.args.get("recursive") for with_ in withs) or None,
    )


def passthrough_cte_name(query: exp.Query) -> str | None:
    """Name of the CTE that `query` merely re-selects (`SELECT * FROM cte`), else None."""
    if not isinstance(query, exp.Select):
        return None
    if [type(e) for e in query.expressions] != [exp.Star]:
        return None
    clause_keys = (
        "joins",
        "where",
        "group",
        "having",
        "qualify",
        "order",
        "limit",
        "offset",
        "distinct",
        "laterals",
        "windows",
        "sample",
    )
    if any(query.args.get(key) for key in clause_keys):
        return None
    from_ = query.args.get("from_")
    with_ = query.args.get("with_")
    table = from_.this if from_ else None
    if (
        not isinstance(table, exp.Table)
        or table.alias
        or table.db
        or table.args.get("pivots")
        or table.args.get("sample")
        or not with_
        or not with_.expressions
    ):
        return None
    last_cte = with_.expressions[-1]
    if not isinstance(last_cte, exp.CTE) or last_cte.alias != table.name:
        return None
    return table.name


def pipe_cte_output_columns(query: exp.Query) -> set[str] | None:
    """Output column names when ``query`` selects from a pipeline CTE whose
    every projection is an alias or plain column; None when any is unknown
    (unaliased aggregates are named later, ``tbl.*``, set-operation bodies)."""
    from_ = query.args.get("from_")
    with_ = query.args.get("with_")
    if from_ is None or with_ is None or not isinstance(from_.this, exp.Table):
        return None
    for cte in with_.expressions:
        if cte.alias != from_.this.name:
            continue
        if not isinstance(cte.this, exp.Select):
            return None
        names: set[str] = set()
        for projection in cte.this.expressions:
            named_column = isinstance(projection, exp.Column) and not isinstance(
                projection.this, exp.Star
            )
            if not (isinstance(projection, exp.Alias) or named_column):
                return None
            names.add(projection.alias_or_name)
        return names
    return None


def expression_list(p: t.Any, after: str) -> list[exp.Expr]:
    """One or more comma-separated expressions; `after` names the step for
    the error. A trailing comma or an empty list is an error, not fewer items."""
    items = [item for item in p._parse_csv(p._parse_expression) if item is not None]
    if p._prev and p._prev.token_type == TokenType.COMMA:
        p.raise_error("Trailing comma: expected another expression")
    if not items:
        p.raise_error(f"Expected an expression after `{after}`")
    return items


def condition(p: t.Any, after: str) -> exp.Expr:
    """The condition of `having` / `qualify`; missing is an error."""
    parsed = p._parse_assignment()
    if parsed is None:
        p.raise_error(f"Expected a condition after `{after}`")
    return t.cast(exp.Expr, parsed)
