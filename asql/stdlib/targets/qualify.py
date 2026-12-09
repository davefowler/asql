"""QUALIFY on targets that do not have it.

sqlglot prints a SELECT with QUALIFY for such a target as a subquery that
computes the window and a filter outside it:

    SELECT * FROM (SELECT *, ROW_NUMBER() OVER (...) AS _w FROM t) AS _t
    WHERE _w = 1

and leaves the SELECT's ORDER BY, LIMIT and OFFSET inside the subquery. A
limit there keeps N rows before the filter drops most of them, so
`per customer first by -created_at limit 10` returned fewer rows than ten,
and not the right ones. Here they are moved to the outer query.

It also writes one `*` outside for a star beside other projections: sqlglot
lists each projection there by its name, `o.*, c.*` as `*, *`, which returns
every column twice (a name read after it is ambiguous on PostgreSQL).
"""

from __future__ import annotations

import typing as t
from functools import lru_cache

import sqlglot
from sqlglot import exp, transforms

from asql.dialect.staging import (
    ORDER_BEFORE_PROJECTION,
    carried_key,
    helper_name,
    reads_output_by_name,
)

_PAGING = ("order", "limit", "offset")


@lru_cache(maxsize=64)
def has_qualify(target: str) -> bool:
    """Whether `target` prints QUALIFY as it is (asked of its generator)."""
    probe = sqlglot.parse_one("SELECT a FROM t QUALIFY a = 1", read="duckdb")
    try:
        return "QUALIFY" in probe.sql(dialect=target or None).upper()
    except (ValueError, sqlglot.errors.SqlglotError):
        return True  # an unknown target: leave the query to its generator


def lift_paging_out_of_qualify(
    ast: exp.Expr, target: str, schema: t.Any = None
) -> exp.Expr:
    """Rewrite each `SELECT ... QUALIFY ... [ORDER BY] [LIMIT] [OFFSET]` as
    the subquery sqlglot would print, with the paging outside it.

    An ordering key that cannot be read from the subquery's output by name
    is computed inside it under a name of its own (`_o`, or `_o2`, ...:
    one the statement and, with a schema, its tables do not have) and ordered by
    outside, so order and limit stay together. Like `_w`, that column would
    show in a `*` outside; a `*` whose columns the statement returns has
    been listed before this pass (`row_number_helper`), and a query with
    named projections does not select it.
    It is carried without a limit or an offset too: an ORDER BY left in
    the subquery is no ordering of the result.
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
                if not reads_output_by_name(
                    select,
                    ordered.this,
                    bool(order.meta.get(ORDER_BEFORE_PROJECTION)),
                )
            ]
            if carried and select.args.get("distinct"):
                # A key that DISTINCT could not carry: the ordering stays
                # with the columns it names.
                if pages:
                    continue
                order = None
        moved = {
            key: select.args[key]
            for key in _PAGING
            if select.args.get(key) is not None
            and (key != "order" or order is not None)
        }
        # A star beside other projections: outside, sqlglot would list it
        # and them, each column of theirs twice.
        doubled = len(select.expressions) > 1 and any(
            each.is_star for each in select.expressions
        )
        if not moved and not doubled:
            continue
        keys: list[exp.Expr] = []
        for ordered in carried:
            # A name the statement does not have (nor, with a schema, its
            # tables); each is in the tree before the next is chosen.
            name = helper_name(select, "_o", schema)
            helper = carried_key(ordered.this, name)
            keys.append(helper)
            ordered.set("this", exp.column(name))
            select.select(helper, copy=False)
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
        # Added again after the rewrite, which would list them outside.
        for helper in keys:
            helper.pop()
        outer = t.cast(exp.Select, transforms.eliminate_qualify(select))
        if doubled:
            # The subquery's `*` has each relation's columns, and the named
            # projections after them, once.
            outer.set("expressions", [exp.Star()])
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
