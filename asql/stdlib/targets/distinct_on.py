"""PostgreSQL's rule for DISTINCT ON: its expressions lead the ORDER BY.

`order by x distinct on (g)` keeps, for each `g`, the first row in the
order of `x`, and returns the rows in that order. DuckDB takes `SELECT
DISTINCT ON (g) * ... ORDER BY x` as it is; PostgreSQL refuses it ("SELECT
DISTINCT ON expressions must match initial ORDER BY expressions"). There the
SELECT sorts by the ON expressions first, which chooses the same row for each
`g`, and a SELECT around it sorts them by the keys as written, then takes
the `limit` and `offset`:

    SELECT * FROM (SELECT DISTINCT ON (g) * FROM t ORDER BY g, x) AS _distinct_on
    ORDER BY x

That is done where the order of the rows matters: where the statement, or a
subquery, returns them, and in a stage (a CTE) with a limit or an offset. A
stage without either, or a branch of a set operation, has rows in no order,
and only the leading keys are added.

The SELECT around it reads the keys from the rows. With a list of named
columns each key is computed inside under a name of its own (`_dk`, `_dk2`,
...), so an alias that shadows a column (`-x AS x ... ORDER BY t.x`) is not
read for it, and the list is selected again outside. A `*` (whose columns are
not known) is selected as `*`, and a key is read by its column's name: a name
a named column of the rows also has, or a column of one table of a join
without a schema, could be another column, and is refused
(`ERR-TARGET-DISTINCT-ON-ORDER`). A position (`ORDER BY 2`) counts the same
columns inside and out.

The same holds for an ordering a stage carries into a `distinct on` that
reads it (`carried_order`).
"""

from __future__ import annotations

import typing as t

from sqlglot import exp

from asql.dialect.staging import helper_name
from asql.errors import ASQLDialectError
from asql.stdlib.diagnostics.targets import TARGET_DISTINCT_ON_ORDER

_WRAPPER = "_distinct_on"


def order_distinct_on(ast: exp.Expr, schema: t.Any = None) -> exp.Expr:
    """Lead each DISTINCT ON's ORDER BY with its ON keys; the new root when
    the statement's own SELECT was wrapped."""
    for select in list(ast.find_all(exp.Select)):
        wrapped = _lead_with_the_on_keys(select, schema)
        if select is ast and wrapped is not None:
            ast = wrapped
    return ast


def _lead_with_the_on_keys(select: exp.Select, schema: t.Any) -> exp.Select | None:
    """Sort `select` by its ON expressions first; the SELECT around it
    that sorts the rows as written, when their order matters."""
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
    select.set(
        "order",
        exp.Order(
            expressions=[exp.Ordered(this=each.copy()) for each in on_keys]
            + [each.copy() for each in original if each.this.sql() not in written]
        ),
    )
    if not _order_matters(select):
        return None
    star = any(each.is_star for each in select.expressions)
    if star:
        columns: list[exp.Expr] = [exp.Star()]
        outer_keys = [_read_by_name(select, ordered, schema) for ordered in original]
    else:
        columns = [_output_column(select, each) for each in select.expressions]
        outer_keys = [_computed(select, ordered) for ordered in original]
    limit = select.args.get("limit")
    offset = select.args.get("offset")
    select.set("limit", None)
    select.set("offset", None)
    outer = exp.select(*columns).from_(select.copy().subquery(_WRAPPER))
    outer.set("order", exp.Order(expressions=outer_keys))
    outer.set("limit", limit)
    outer.set("offset", offset)
    with_ = select.args.get("with_")
    if with_ is not None:
        outer.set("with_", with_)
        outer.args["from_"].this.this.set("with_", None)
    select.replace(outer)
    return outer


def _order_matters(select: exp.Select) -> bool:
    """Whether the rows of `select` are returned in an order someone reads:
    not a branch of a set operation, and not a stage (CTE) that keeps all
    of its rows."""
    parent = select.parent
    if isinstance(parent, exp.SetOperation):
        return False
    if isinstance(parent, exp.CTE):
        return any(select.args.get(key) is not None for key in ("limit", "offset"))
    return True


def _position(key: exp.Expr) -> bool:
    return isinstance(key, exp.Literal) and key.is_int


def _computed(select: exp.Select, ordered: exp.Ordered) -> exp.Ordered:
    """The outer key of `ordered`, computed inside under a name of its own
    (a position counts the same columns outside)."""
    key = ordered.copy()
    if _position(ordered.this):
        return key
    name = helper_name(select, "_dk", None)
    select.select(exp.alias_(ordered.this.copy(), name), copy=False)
    key.set("this", exp.column(name))
    return key


def _read_by_name(
    select: exp.Select, ordered: exp.Ordered, schema: t.Any
) -> exp.Ordered:
    """The outer key of `ordered` read from the `*` of the rows by column
    name; refused when that name could be another column."""
    key = ordered.copy()
    if _position(ordered.this):
        return key
    named = {
        each.alias_or_name.lower()
        for each in select.expressions
        if not each.is_star and each.alias_or_name
    }
    joined = bool(select.args.get("joins"))
    for column in key.find_all(exp.Column):
        name = column.name.lower()
        other = name in named or (
            joined and column.table and not _one_relation_has(select, name, schema)
        )
        if other:
            raise ASQLDialectError.from_code(
                TARGET_DISTINCT_ON_ORDER, key=ordered.this.sql(dialect="postgres")
            )
        column.set("table", None)
    return key


def _one_relation_has(select: exp.Select, name: str, schema: t.Any) -> bool:
    """Whether the schema shows exactly one table `select` reads with a
    column `name` (False when a table is not known)."""
    if schema is None:
        return False
    sources = [select.args.get("from_"), *(select.args.get("joins") or [])]
    having = 0
    for source in sources:
        table = source.this if source is not None else None
        if not isinstance(table, exp.Table):
            return False
        known = schema.get_table(table.name)
        if known is None:
            return False
        having += name in {each.lower() for each in known.columns}
    return having == 1


def _output_column(select: exp.Select, projection: exp.Expr) -> exp.Column:
    """The column a SELECT around `select` reads `projection` by: its
    name, which has to be one no other column of the rows has."""
    name = projection.alias_or_name
    names = [each.alias_or_name.lower() for each in select.expressions]
    if not name or names.count(name.lower()) > 1:
        raise ASQLDialectError.from_code(
            TARGET_DISTINCT_ON_ORDER, key=projection.sql(dialect="postgres")
        )
    identifier = projection.args.get("alias") or projection.this
    quoted = isinstance(identifier, exp.Identifier) and identifier.quoted
    return exp.column(name, quoted=quoted)
