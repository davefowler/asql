"""PostgreSQL's rule for DISTINCT ON: its expressions lead the ORDER BY.

`order by x distinct on (g)` keeps, for each `g`, the first row in the
order of `x`, and returns the rows in that order. DuckDB takes `SELECT
DISTINCT ON (g) * ... ORDER BY x` as it is; PostgreSQL refuses it ("SELECT
DISTINCT ON expressions must match initial ORDER BY expressions"). There the
SELECT sorts by the ON expressions first, which chooses the same row for each
`g`, and, where the statement returns its rows (not inside a stage, whose
rows have no order), a SELECT around it sorts them by the keys as written:

    SELECT * FROM (SELECT DISTINCT ON (g) * FROM t ORDER BY g, x) AS _distinct_on
    ORDER BY x

A key the rows do not return is computed in the inner SELECT under a name of
its own (`_dk`), and the SELECT around it lists the rows' columns.

The same holds for an ordering a stage carries into a `distinct on` that
reads it (`carried_order`).
"""

from __future__ import annotations

from sqlglot import exp

from asql.dialect.staging import helper_name

_WRAPPER = "_distinct_on"


def order_distinct_on(ast: exp.Expr) -> exp.Expr:
    """Lead each DISTINCT ON's ORDER BY with its ON keys; the new root when
    the statement's own SELECT was wrapped."""
    for select in list(ast.find_all(exp.Select)):
        wrapped = _lead_with_the_on_keys(select)
        if select is ast and wrapped is not None:
            ast = wrapped
    return ast


def _lead_with_the_on_keys(select: exp.Select) -> exp.Select | None:
    """Sort `select` by its ON expressions first; the SELECT around it
    that sorts the rows as written, when one is needed and can."""
    distinct = select.args.get("distinct")
    on = distinct.args.get("on") if isinstance(distinct, exp.Distinct) else None
    order = select.args.get("order")
    if on is None or not isinstance(order, exp.Order):
        return None
    on_keys = list(on.expressions) if isinstance(on, exp.Tuple) else [on]
    written = [each.sql() for each in on_keys]
    leading = [each.this.sql() for each in order.expressions[: len(on_keys)]]
    if sorted(leading) == sorted(written):
        return None
    original = [each.copy() for each in order.expressions]
    keys = [exp.Ordered(this=each.copy()) for each in on_keys] + [
        each.copy() for each in original if each.this.sql() not in written
    ]
    wrap = _wrappable(select, original)
    select.set("order", exp.Order(expressions=keys))
    if wrap is None:
        return None
    limit = select.args.get("limit")
    offset = select.args.get("offset")
    select.set("limit", None)
    select.set("offset", None)
    outer_keys = []
    for ordered in original:
        key = ordered.copy()
        if wrap:
            # A key the rows do not return: computed under a name of its own.
            name = helper_name(select, "_dk", None)
            select.select(exp.alias_(ordered.this.copy(), name), copy=False)
            key.set("this", exp.column(name))
        for column in key.find_all(exp.Column):
            column.set("table", None)
        outer_keys.append(key)
    columns: list[exp.Expr] = [*wrap] if wrap else [exp.Star()]
    outer = exp.select(*columns).from_(select.copy().subquery(_WRAPPER))
    outer.set("order", exp.Order(expressions=outer_keys))
    outer.set("limit", limit)
    outer.set("offset", offset)
    for arg in ("with_",):
        if select.args.get(arg) is not None:
            outer.set(arg, select.args[arg])
            outer.args["from_"].this.this.set(arg, None)
    select.replace(outer)
    return outer


def _wrappable(select: exp.Select, keys: list[exp.Ordered]) -> list[exp.Column] | None:
    """Whether the order the statement returns its rows in matters (not a
    stage's) and a SELECT around `select` can sort by `keys`: None when it
    cannot; [] when every column they read is one `select` returns by that
    name (the SELECT around it reads `*`); otherwise the columns it returns,
    which the SELECT around it lists, its keys computed beside them."""
    parent = select.parent
    if isinstance(parent, (exp.CTE, exp.Union, exp.Intersect, exp.Except)):
        return None
    star = any(each.is_star for each in select.expressions)
    names = {each.alias_or_name for each in select.expressions}
    if star or all(
        column.name in names for key in keys for column in key.find_all(exp.Column)
    ):
        return []
    if not all(each.alias_or_name for each in select.expressions):
        return None
    return [_output_column(each) for each in select.expressions]


def _output_column(projection: exp.Expr) -> exp.Column:
    """The column a SELECT around `projection`'s reads it by."""
    identifier = projection.args.get("alias") or projection.this
    quoted = isinstance(identifier, exp.Identifier) and identifier.quoted
    return exp.column(projection.alias_or_name, quoted=quoted)
