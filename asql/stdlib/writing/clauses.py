"""The clauses SQL has: the projection, `distinct`, ordering, paging."""

from __future__ import annotations

import typing as t

from sqlglot import exp

from asql.core.hooks import has_aggregates
from asql.core.pipeline import Step
from asql.core.shapes import Operands
from asql.core.steps import Stage
from asql.dialect.generator import no_spelling, null_ordering
from asql.dialect.staging import is_plain_star_projection, stage_order
from asql.stdlib.diagnostics import reverse as dx
from asql.stdlib.operands import Limited, Projection, Ranked

# -- select / distinct ----------------------------------------------------------


def _on(select: exp.Select) -> list[exp.Expr]:
    on = select.args["distinct"].args["on"]
    return list(on.expressions) if isinstance(on, exp.Tuple) else [on]


def select(stage: Stage, select: exp.Select) -> t.Any:
    """The projection, with the DISTINCT of its SELECT: `select distinct
    ...`, and for a DISTINCT ON the step that keeps one row of each key,
    before or after."""
    distinct = stage.get("distinct")
    columns = list(select.expressions)
    if distinct is not None and distinct.args.get("on") is not None:
        stage.take("distinct")
        if carried_distinct_on(select):
            return Projection(columns, True, _on(select))
        dedupe, before = distinct_on_step(stage, select)
        projection = stage.step("SELECT", Projection(columns))
        return [dedupe, projection] if before else [projection, dedupe]
    if distinct is not None and not stage.filled("qualify"):
        # (After a `qualify` it is a step of its own: see `Stage.pieces`.)
        stage.take("distinct")
        return Projection(columns, True)
    return Projection(columns)


def distinct(stage: Stage, distinct: exp.Distinct) -> t.Any:
    # With a projection the `select` step wrote it; here every column is kept.
    if distinct.args.get("on") is not None:
        if carried_distinct_on(stage.select):
            return Operands(on=_on(stage.select))
        return distinct_on_step(stage, stage.select)[0]
    plain = is_plain_star_projection(stage.select)
    # After a `qualify` (see `Stage.pieces`) a `select` would be a stage.
    if plain and not stage.filled("qualify"):
        return stage.step("SELECT", Projection([exp.Star()], True))
    return Operands(on=None)


def carried_distinct_on(select: exp.Select) -> bool:
    """Whether `select` is a `distinct on (keys)` that reads its stage in
    order and has no ORDER BY of its own. The row kept is the first in the
    order of the stage it reads, which the compiler writes
    (`carried_order`): `distinct on` as it was written."""
    distinct = select.args.get("distinct")
    on = distinct.args.get("on") if isinstance(distinct, exp.Distinct) else None
    return bool(on is not None and not select.args.get("order") and stage_order(select))


def distinct_on_step(stage: Stage, select: exp.Select) -> tuple[Step, bool]:
    """`SELECT DISTINCT ON (keys) ... ORDER BY keys, tie_breaks` as a step.

    Returns the step and whether it goes before the projection. The row
    kept per key is the first by the ORDER BY keys that follow the DISTINCT
    ON keys: `per keys first by tie_break`, or the ROW_NUMBER filter that
    is short for when `per` cannot hold the keys.
    """
    keys = _on(select)
    order = select.args.get("order")
    tie_breaks: list[exp.Expr] = list(order.expressions) if order else []
    while tie_breaks and tie_breaks[0].this in keys:
        tie_breaks.pop(0)
    if any(node.is_int for node in (*keys, *(o.this for o in tie_breaks))):
        raise no_spelling(
            "DISTINCT ON with a column position",
            "Name the columns instead.",
            dx.SQL_DISTINCT_ON,
            select,
        )
    if select.args.get("qualify"):
        raise no_spelling(
            "DISTINCT ON together with QUALIFY",
            "Write the dedupe as a ROW_NUMBER() filter in a later step.",
            dx.SQL_DISTINCT_ON,
            select,
        )

    # Which rows does it read? Source columns → dedupe, then project.
    # Columns of the projection only → project, then dedupe.
    outputs = {p.alias_or_name.lower(): p for p in select.expressions}
    computed = {name for name, p in outputs.items() if not isinstance(p, exp.Column)}
    read = [
        column for node in (*keys, *tie_breaks) for column in node.find_all(exp.Column)
    ]
    plain = not (
        select.args.get("group")
        or select.args.get("having")
        or any(p.find(exp.Window) or has_aggregates(p) for p in select.expressions)
    )
    if plain and not any(
        not column.table and column.name.lower() in computed for column in read
    ):
        before_select = True
    elif not select.is_star and all(
        not column.table and column.name.lower() in outputs for column in read
    ):
        before_select = False
    else:
        raise no_spelling(
            "this DISTINCT ON",
            "Its keys and ORDER BY mix source columns with computed ones; "
            "select the columns it needs in a subquery first.",
            dx.SQL_DISTINCT_ON,
            select,
        )

    # An arbitrary row per key when nothing orders the rows within one.
    ordering = tie_breaks or keys
    if (
        len(ordering) == 1
        and all(isinstance(key, exp.Column) for key in keys)
        and not (isinstance(ordering[0], exp.Ordered) and null_ordering(ordering[0]))
    ):
        return stage.step("PER", Ranked(keys, "first", ordering)), before_select
    kept = exp.Window(
        this=exp.RowNumber(),
        partition_by=[key.copy() for key in keys],
        order=exp.Order(expressions=[o.copy() for o in ordering]),
    ).eq(exp.Literal.number(1))
    return stage.step("QUALIFY", Operands(condition=kept)), before_select


# -- order by -------------------------------------------------------------------


def order_by(stage: Stage, order: exp.Order) -> Operands:
    """The keys of an ORDER BY; DuckDB's `ORDER BY ALL` is spelled out."""
    if order.args.get("siblings"):
        raise no_spelling("ORDER SIBLINGS BY", "Keep this query in SQL.")
    keys: list[exp.Expr] = []
    for key in order.expressions:
        if not (isinstance(key.this, exp.Var) and key.name.upper() == "ALL"):
            keys.append(key)
            continue
        # ORDER BY ALL: every output column, left to right.
        for projection in stage.select.expressions:
            name = projection.output_name
            if projection.is_star or not name:
                raise no_spelling(
                    "ORDER BY ALL over `*` or an unnamed column",
                    "List the columns to order by.",
                    dx.SQL_ALL_SHORTHAND,
                    projection,
                )
            column = exp.column(name, quoted=projection.find(exp.Identifier).quoted)
            each = key.copy()
            each.set("this", column)
            keys.append(each)
    return Operands(expressions=keys)


# -- limit ----------------------------------------------------------------------


def limit(stage: Stage, limit: exp.Expr) -> Limited:
    """A LIMIT, or the FETCH FIRST n ROWS ONLY that is the same thing."""
    options = limit.args.get("limit_options")
    if options and options.args.get("with_ties"):
        raise no_spelling(
            "FETCH ... WITH TIES",
            "Use `rank by` and filter on the rank.",
            dx.SQL_LIMIT_VARIANT,
            limit,
        )
    percent = bool(options and options.args.get("percent"))
    if isinstance(limit, exp.Fetch):
        # FETCH FIRST ROW ONLY is one row
        return Limited(limit.args.get("count") or exp.Literal.number(1), percent)
    if limit.args.get("expressions"):
        raise no_spelling(
            "LIMIT ... BY",
            "Use `per ... number by` and filter.",
            dx.SQL_LIMIT_VARIANT,
            limit,
        )
    return Limited(limit.expression, percent, skip=limit.args.get("offset"))
