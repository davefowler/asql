"""Orderings for the running_* / rolling_* window helpers.

The helpers build a frame-only window (see asql/functions.py); this pass gives
each one a concrete ORDER BY, from an explicit `over (...)` or from the query.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp

from asql.core.provenance import origin_of
from asql.dialect import staging
from asql.errors import ASQLCompilationError
from asql.relations import name_key, same_name
from asql.stdlib.diagnostics.windows import (
    KEEPING,
    NEEDS_AN_ORDER_BY,
    NO_ORDER_BY,
    ORDER_BY_IN_PARENTHESES,
    ORDER_BY_MOVED,
    ORDER_BY_REPEATED,
    ORDER_POSITION_AFTER_STAR,
    ORDER_POSITION_OUT_OF_RANGE,
    UNDER_ANOTHER_NAME,
    WINDOW_NEEDS_ORDER,
    WINDOW_ORDERED_BY_ITSELF,
)

if t.TYPE_CHECKING:
    from asql.core import Context


def _is_bare_frame_helper(node: exp.Expr) -> bool:
    """The exact window a running_*/rolling_* helper emits: a ROWS/RANGE frame with
    no ORDER BY and no PARTITION BY (see functions.py).

    Used to spot the inner helper when the parser has wrapped it in an explicit
    ``over (...)``; distinct from _frame_needs_order, which is the broader "any framed
    window still missing its ordering" test applied after that wrapper is merged.
    """
    return _frame_needs_order(node) and not node.args.get("partition_by")


def _frame_needs_order(node: exp.Expr) -> bool:
    """A window carrying a ROWS/RANGE frame but no ORDER BY.

    Such a frame accumulates over the engine's arbitrary physical row order — with or
    without a PARTITION BY — so the value is meaningless until it gets an ordering.
    """
    return (
        isinstance(node, exp.Window)
        and node.args.get("spec") is not None
        and node.args.get("order") is None
    )


def resolve_running_window_order(ast: exp.Expr, ctx: Context | None = None) -> exp.Expr:
    """Give running/rolling window helpers a concrete ORDER BY.

    running_avg(x) etc. compile to a frame-only window (ROWS frame, no ORDER BY).
    Two situations are fixed here:

    - Explicit ``over (...)``: the parser wraps the frame window in an OUTER window
      that carries the partition/order, yielding an invalid nested ``OVER``. Merge the
      outer partition/order into the frame window and drop the wrapper.
    - Bare helper: inherit the enclosing query's ``ORDER BY`` so the running value
      accumulates in the same order the query returns rows. With no ``ORDER BY`` a
      running total is undefined, so raise instead of emitting a wrong-but-plausible
      number.
    """
    # Pass 1: collapse `<frame window> OVER (partition/order)` into one window.
    for outer in list(ast.find_all(exp.Window)):
        if outer.args.get("spec") is not None:
            continue
        inner = outer.this
        core = inner.this if isinstance(inner, exp.Coalesce) else inner
        if not _is_bare_frame_helper(core):
            continue
        if outer.args.get("partition_by"):
            core.set("partition_by", [p.copy() for p in outer.args["partition_by"]])
        if outer.args.get("order") is not None:
            core.set("order", outer.args["order"].copy())
        outer.replace(inner)

    # Pass 1.5: prior()/next() are LAG/LEAD, which only exist as window
    # functions; give them the query's ordering (or an explicit `over`).
    for shift in list(ast.find_all(exp.Lag, exp.Lead)):
        if isinstance(shift.parent, exp.Window):
            continue
        select = shift.find_ancestor(exp.Select)
        name = "prior" if isinstance(shift, exp.Lag) else "next"
        order = _query_order(select, shift, f"`{name}()`")
        window = exp.Window(this=shift.copy())
        window.set("order", _order_without_aliases(order, select, window))
        shift.replace(window)

    # Pass 2: inherit the query ORDER BY into any framed window still missing one.
    # After Pass 1 merges an explicit `over (partition by ...)`, the frame window may
    # now carry a partition but still no order — it must not slip through here.
    for win in list(ast.find_all(exp.Window)):
        if not _frame_needs_order(win):
            continue
        select = win.find_ancestor(exp.Select)
        order = _query_order(select, win, f"`{_written(win)}`")
        win.set("order", _order_without_aliases(order, select, win))

    return ast


def _query_order(select: exp.Select | None, node: exp.Expr, function: str) -> exp.Order:
    """The ordering a window in `select` takes from the query: the order
    its rows are in where the function is written, which lowering keeps as
    the ORDER BY of the SELECT (`asql.dialect.lowering`). The rows come
    back in the order the window ran in."""
    order = select.args.get("order") if select is not None else None
    if order is None:
        from_ = select.args.get("from_") if select is not None else None
        table = from_.this if from_ is not None else None
        inner = table.this if isinstance(table, exp.Subquery) else None
        inside = inner.args.get("order") if isinstance(inner, exp.Select) else None
        lacks, remedy = NO_ORDER_BY, NEEDS_AN_ORDER_BY
        if isinstance(inner, exp.Select) and inside is not None:
            lacks, remedy = ORDER_BY_IN_PARENTHESES, _order_by_outside(inner, inside)
        raise ASQLCompilationError.from_code(
            WINDOW_NEEDS_ORDER, node=node, function=function, lacks=lacks, remedy=remedy
        )
    return t.cast(exp.Order, order)


def _order_by_outside(inner: exp.Select, order: exp.Order) -> str:
    """What to do with the `order by` of `inner`, a query in parentheses
    whose rows a window outside reads: move it out, or (where `inner` keeps
    rows by it) write it outside as well; with the key columns `inner`
    does not return to be kept in it."""
    bare = order.copy()
    for column in bare.find_all(exp.Column):
        column.set("table", None)  # outside, the columns are the query's
    written = bare.sql(dialect="asql", normalize_functions="lower")[len("ORDER BY ") :]
    remedy = ORDER_BY_REPEATED if staging.uses_its_order(inner) else ORDER_BY_MOVED
    names = staging.output_names(inner)
    have = {name_key(name) for name in names} if names is not None else None
    # A column of the query's that is not the key has the key's name.
    taken = {
        name_key(each.alias_or_name)
        for each in inner.expressions
        if not each.is_star
        and not (
            isinstance(each.unalias(), exp.Column)
            and same_name(each.unalias(), each.alias_or_name)
        )
    }
    keys = sorted({column.name for column in order.find_all(exp.Column)})
    renamed = [f"`{name}`" for name in keys if name_key(name) in taken]
    missing = [
        f"`{name}`"
        for name in keys
        if name_key(name) not in taken
        and have is not None
        and name_key(name) not in have
    ]
    said = remedy.format(key=written)
    if missing:
        said += KEEPING.format(columns=" and ".join(missing))
    if renamed:
        said += UNDER_ANOTHER_NAME.format(columns=" and ".join(renamed))
    return said


def _written(window: exp.Window) -> str:
    """The window function as the query has it: `running_sum(amount)`, not
    the `SUM(amount)` it expanded to."""
    # The origin is on the outermost node of the expansion, which may wrap
    # the window (`running_sum` is a COALESCE around it).
    node: exp.Expr | None = window
    while node is not None and not isinstance(node, (exp.Alias, exp.Select)):
        origin = origin_of(node, "call")
        if origin is not None:
            return origin.spell(lambda arg: arg.sql(dialect="asql"))
        node = node.parent
    return str(window.this.sql(dialect="asql"))


def _order_without_aliases(
    order: exp.Order, select: exp.Select | None, window: exp.Window
) -> exp.Order:
    """A copy of the query ORDER BY with projection aliases replaced by their
    expressions: inside OVER (...) an output alias is not yet defined."""

    assert select is not None
    aliases = {e.alias: e.this for e in select.expressions if isinstance(e, exp.Alias)}
    own = window.find_ancestor(exp.Alias)
    own_name = own.alias if own is not None and own.parent is select else None
    copied = order.copy()
    for ordered in copied.expressions:
        position = ordered.this
        if isinstance(position, exp.Literal) and position.is_int:
            index = int(position.name) - 1
            stars = [i for i, e in enumerate(select.expressions) if e.is_star]
            if stars and index >= stars[0]:
                # `*` is not expanded yet: what a later position holds, and
                # how many columns there are, is unknown.
                raise ASQLCompilationError.from_code(
                    ORDER_POSITION_AFTER_STAR,
                    node=position,
                    position=position.name,
                    function=f"`{_written(window)}`",
                )
            if not 0 <= index < len(select.expressions):
                raise ASQLCompilationError.from_code(
                    ORDER_POSITION_OUT_OF_RANGE,
                    node=position,
                    position=position.name,
                    count=len(select.expressions),
                )
            target = select.expressions[index]
            if target is own:
                raise ASQLCompilationError.from_code(
                    WINDOW_ORDERED_BY_ITSELF, node=position, order=position.name
                )
            position.replace(target.unalias().copy())
    for column in list(copied.find_all(exp.Column)):
        if column.table or column.name not in aliases:
            continue
        if column.name == own_name:
            raise ASQLCompilationError.from_code(
                WINDOW_ORDERED_BY_ITSELF, node=column, order=column.name
            )
        column.replace(aliases[column.name].copy())
    return copied
