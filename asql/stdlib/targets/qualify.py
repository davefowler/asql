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
from sqlglot.helper import find_new_name

_PAGING = ("order", "limit", "offset")


@lru_cache(maxsize=64)
def has_qualify(target: str) -> bool:
    """Whether `target` prints QUALIFY as it is (asked of its generator)."""
    probe = sqlglot.parse_one("SELECT a FROM t QUALIFY a = 1", read="duckdb")
    try:
        return "QUALIFY" in probe.sql(dialect=target or None).upper()
    except (ValueError, sqlglot.errors.SqlglotError):
        return True  # an unknown target: leave the query to its generator


def _reads_output_by_name(select: exp.Select, key: exp.Expr) -> bool:
    """Whether `key`, an ORDER BY expression of `select`, means the same
    read against the subquery's output: every column in it is exactly one
    output column by its name alone.

    `customers.id` after a join is not: outside the subquery there is one
    relation, and `id` there is whichever table's comes first, or ambiguous.
    Nor is `orders.id` under `select amount as id`, where the name is taken.
    """
    joined = bool(select.args.get("joins"))
    source = select.args.get("from_")
    source_name = source.this.alias_or_name if source is not None else ""
    stars = [p for p in select.expressions if p.is_star]
    named = [p for p in select.expressions if not p.is_star]
    plain_star = len(stars) == 1 and isinstance(stars[0], exp.Star)
    if stars and not plain_star:
        return False  # `orders.*, customers.*`
    for column in key.find_all(exp.Column):
        matches = [p for p in named if p.alias_or_name == column.name]
        if len(matches) > 1:
            return False
        if column.table:
            if joined and not matches:
                return False  # under `*`, another table may have the name
            if matches:
                projected = matches[0].unalias()
                same = (
                    isinstance(projected, exp.Column)
                    and projected.name == column.name
                    and projected.table in ("", column.table)
                    and (projected.table or not joined)
                )
                if not same:
                    return False
            elif not stars or column.table != source_name:
                return False
        elif not matches and not stars:
            return False  # a column the projection drops
    return True


def lift_paging_out_of_qualify(ast: exp.Expr, target: str) -> exp.Expr:
    """Rewrite each `SELECT ... QUALIFY ... [ORDER BY] [LIMIT] [OFFSET]` as
    the subquery sqlglot would print, with the paging outside it.

    An ordering key that cannot be read from the subquery's output by name
    is computed inside it under a name of its own (`_o1`) and ordered by
    outside, so order and limit stay together. Like `_w`, that column shows
    in a `select *`; a query with named projections does not select it.
    Without a limit or an offset such an ordering is left where it is.
    """
    if has_qualify(target):
        return ast
    for select in list(ast.find_all(exp.Select)):
        if not select.args.get("qualify"):
            continue
        order = select.args.get("order")
        pages = any(select.args.get(key) is not None for key in ("limit", "offset"))
        carried: list[exp.Ordered] = []
        if order is not None:
            carried = [
                ordered
                for ordered in order.expressions
                if not _reads_output_by_name(select, ordered.this)
            ]
            if carried and (not pages or select.args.get("distinct")):
                # Nothing to cut, or a key that DISTINCT could not carry:
                # the ordering stays with the columns it names.
                if pages:
                    continue
                order = None
        moved = {
            key: select.args[key]
            for key in _PAGING
            if select.args.get(key) is not None
            and (key != "order" or order is not None)
        }
        if not moved:
            continue
        for node in moved.values():
            node.pop()
        taken = set(select.named_selects)
        keys: list[exp.Expr] = []
        for ordered in carried:
            name = find_new_name(taken, "_o")
            taken.add(name)
            keys.append(exp.alias_(ordered.this.copy(), name))
            ordered.set("this", exp.column(name))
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
        if keys:
            select.select(*keys, copy=False)
        for key, node in moved.items():
            outer.set(key, node)
        if with_ is not None:
            outer.set("with_", with_)
        if root:
            ast = outer
        else:
            holder.replace(outer)
    return ast
