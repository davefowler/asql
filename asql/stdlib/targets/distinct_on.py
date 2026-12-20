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

The SELECT around it sorts by what each key means on the DISTINCT ON's own
SELECT, as DuckDB reads it there: a name written after the projection is
the projection's column (`select g, -x as x order by x` sorts by `-x`), one
written before it, or qualified, a column of the rows it reads
(`staging.output_reading`). A key whose every column is an output column of
that name is read from the rows by name. Any other is computed inside
under a name of its own (`_dk`, `_dk2`, ...), with an alias it reads
written out (`staging.key_of_input`), and the named columns are listed
again outside. Under a `*` such a column would be returned, so a key is
read by name only where the schema shows one table with each column it
reads and no named column has the name; otherwise it is refused
(`ERR-TARGET-DISTINCT-ON-ORDER`). A position (`ORDER BY 2`) counts the same
columns inside and out.

The same holds for an ordering a stage carries into a `distinct on` that
reads it (`carried_order`).
"""

from __future__ import annotations

import typing as t

from sqlglot import exp

from asql.dialect.staging import (
    ORDER_BEFORE_PROJECTION,
    helper_name,
    key_of_input,
    output_reading,
)
from asql.errors import ASQLDialectError
from asql.relations import sources, table_in
from asql.stdlib.diagnostics.targets import TARGET_DISTINCT_ON_ORDER

_WRAPPER = "_distinct_on"


def order_distinct_on(
    ast: exp.Expr, schema: t.Any = None, target: str | None = "postgres"
) -> exp.Expr:
    """Lead each DISTINCT ON's ORDER BY with its ON keys; the new root when
    the statement's own SELECT was wrapped."""
    for select in list(ast.find_all(exp.Select)):
        wrapped = _lead_with_the_on_keys(select, schema, target)
        if select is ast and wrapped is not None:
            ast = wrapped
    return ast


def _lead_with_the_on_keys(
    select: exp.Select, schema: t.Any, target: str | None
) -> exp.Select | None:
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
    reads_input = bool(order.meta.get(ORDER_BEFORE_PROJECTION))
    star = any(each.is_star for each in select.expressions)
    if star:
        columns: list[exp.Expr] = [exp.Star()]
    else:
        columns = [_output_column(select, each) for each in select.expressions]
    outer_keys = [
        _outer_key(select, ordered, reads_input, star, schema, target)
        for ordered in original
    ]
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


def _outer_key(
    select: exp.Select,
    ordered: exp.Ordered,
    reads_input: bool,
    star: bool,
    schema: t.Any,
    target: str | None,
) -> exp.Ordered:
    """The key the SELECT around `select` sorts by for `ordered`, which
    means what it means on `select` (DuckDB's reading): a name read after
    the projection is the projection's own column, one read before it, or
    qualified, the column of the rows `select` reads.

    - A position counts the same columns outside.
    - A key every column of which is an output column of that name (the
      same column, or the alias it reads) is read from the rows by name.
    - Otherwise, with named columns, it is computed inside under a name of
      its own (`_dk`, ...): as it is when it reads input columns only, with
      each alias replaced by what it stands for when it reads both.
    - Under a `*` a column computed inside would be returned: a key of
      input columns is read by name only where the schema shows one table
      with that column, no other column of the rows having it; else it is
      refused.
    """
    key = ordered.copy()
    if _position(ordered.this):
        return key
    reading = output_reading(select, ordered.this, reads_input)
    if reading == "name":
        return _by_name(key)
    if not star:
        computed = (
            ordered.this if reading == "carry" else key_of_input(select, ordered.this)
        )
        if computed is not None:
            name = helper_name(select, "_dk", None)
            select.select(exp.alias_(computed.copy(), name), copy=False)
            key.set("this", exp.column(name))
            return key
    elif reading == "carry" and _one_relation_has_each(
        select, ordered.this, schema, target
    ):
        return _by_name(key)
    raise ASQLDialectError.from_code(
        TARGET_DISTINCT_ON_ORDER, key=ordered.this.sql(dialect="postgres")
    )


def _by_name(key: exp.Ordered) -> exp.Ordered:
    for column in key.find_all(exp.Column):
        column.set("table", None)
    return key


def _one_relation_has_each(
    select: exp.Select, key: exp.Expr, schema: t.Any, target: str | None
) -> bool:
    """Whether each column `key` reads is one the rows of `select` have
    under its name once: no named column of `select` has the name, and the
    schema shows exactly one of the tables it reads with that column."""
    named = {
        each.alias_or_name.lower()
        for each in select.expressions
        if not each.is_star and each.alias_or_name
    }
    return all(
        column.name.lower() not in named
        and _one_relation_has(select, column.name.lower(), schema, target)
        for column in key.find_all(exp.Column)
    )


def _one_relation_has(
    select: exp.Select, name: str, schema: t.Any, target: str | None
) -> bool:
    """Whether the schema shows exactly one table `select` reads with a
    column `name` (False when a table is not known)."""
    if schema is None:
        return False
    having = 0
    for source in sources(select):
        known = (
            table_in(schema, source, target) if isinstance(source, exp.Table) else None
        )
        if known is None:
            return False
        having += known.has_column(name)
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
