"""Shared by the pipeline parser and the steps registered on it.

A pipeline is built one step at a time onto a SELECT. These are the small
pieces of state and construction every step agrees on.
"""

from __future__ import annotations

import re

from sqlglot import exp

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

    PRQL pattern for cleanly building initial queries from FROM clauses.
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
