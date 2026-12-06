"""QUALIFY on targets that do not have it.

sqlglot prints a SELECT with QUALIFY for such a target as a subquery that
computes the window and a filter outside it:

    SELECT * FROM (SELECT *, ROW_NUMBER() OVER (...) AS _w FROM t) AS _t
    WHERE _w = 1

and leaves the SELECT's ORDER BY, LIMIT and OFFSET inside the subquery. A
limit there keeps N rows before the filter drops most of them, so
`per customer first by -created_at limit 10` returned fewer rows than ten,
and not the right ones. Here they are moved to the outer query.
"""

from __future__ import annotations

from functools import lru_cache

import sqlglot
from sqlglot import exp, transforms

_PAGING = ("order", "limit", "offset")


@lru_cache(maxsize=64)
def has_qualify(target: str) -> bool:
    """Whether `target` prints QUALIFY as it is (asked of its generator)."""
    probe = sqlglot.parse_one("SELECT a FROM t QUALIFY a = 1", read="duckdb")
    try:
        return "QUALIFY" in probe.sql(dialect=target or None).upper()
    except (ValueError, sqlglot.errors.SqlglotError):
        return True  # an unknown target: leave the query to its generator


def _liftable(select: exp.Select, order: exp.Order) -> bool:
    """Whether `order` can be read against the subquery's output: every
    column it names is one the SELECT projects."""
    if select.is_star:
        return True
    projected = set(select.named_selects)
    return all(column.name in projected for column in order.find_all(exp.Column))


def lift_paging_out_of_qualify(ast: exp.Expr, target: str) -> exp.Expr:
    """Rewrite each `SELECT ... QUALIFY ... [ORDER BY] [LIMIT] [OFFSET]` as
    the subquery sqlglot would print, with the paging outside it."""
    if has_qualify(target):
        return ast
    for select in list(ast.find_all(exp.Select)):
        if not select.args.get("qualify"):
            continue
        order = select.args.get("order")
        moved = {
            key: select.args[key] for key in _PAGING if select.args.get(key) is not None
        }
        if order is not None and not _liftable(select, order):
            # Ordered by a column the projection drops: the ordering stays
            # where the column is, and the rows are cut after the filter.
            del moved["order"]
        if not (moved.keys() & {"limit", "offset"}) and "order" not in moved:
            continue
        for node in moved.values():
            node.pop()
        if "order" in moved:
            # The outer query reads the subquery's columns by name alone.
            for column in moved["order"].find_all(exp.Column):
                column.set("table", None)
        # The WITH belongs to the statement, not to the subquery.
        with_ = select.args.get("with_")
        if with_ is not None:
            with_.pop()
        holder = exp.Placeholder()
        root = select.parent is None
        if not root:
            select.replace(holder)
        outer = transforms.eliminate_qualify(select)
        for key, node in moved.items():
            outer.set(key, node)
        if with_ is not None:
            outer.set("with_", with_)
        if root:
            ast = outer
        else:
            holder.replace(outer)
    return ast
