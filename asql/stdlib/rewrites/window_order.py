"""Orderings for the running_* / rolling_* window helpers.

The helpers build a frame-only window (see asql/functions.py); this pass gives
each one a concrete ORDER BY, from an explicit `over (...)` or from the query.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp

from asql.core.provenance import origin_of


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


def resolve_running_window_order(ast: exp.Expr) -> exp.Expr:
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
        order, inherited = _query_order(select, shift, f"`{name}()`")
        assert select is not None
        window = exp.Window(this=shift.copy())
        window.set(
            "order",
            order.copy()
            if inherited
            else _order_without_aliases(order, select, window),
        )
        shift.replace(window)

    # Pass 2: inherit the query ORDER BY into any framed window still missing one.
    # After Pass 1 merges an explicit `over (partition by ...)`, the frame window may
    # now carry a partition but still no order — it must not slip through here.
    for win in list(ast.find_all(exp.Window)):
        if not _frame_needs_order(win):
            continue
        select = win.find_ancestor(exp.Select)
        order, inherited = _query_order(select, win, f"`{_written(win)}`")
        assert select is not None
        win.set(
            "order",
            order.copy() if inherited else _order_without_aliases(order, select, win),
        )

    return ast


INHERITED_ORDER = "asql_inherited_order"


def _query_order(
    select: exp.Select | None, node: exp.Expr, function: str
) -> tuple[exp.Order, bool]:
    """The ordering a window in `select` takes from the query, and whether
    it is inherited.

    It is the `order by` of the select itself, or of the step before it:
    `group by ... order by k` and then `extend running_sum(x)` puts the
    ordering on the stage the `extend` reads. An inherited ordering is in
    the names of the rows the select reads, so it goes into `OVER (...)` as
    it is: a name this select gives to one of its own columns is another
    column. The select is ordered the same way, so the rows come back in the
    order the window ran in.
    """
    from asql.errors import ASQLCompilationError
    from asql.stdlib.diagnostics.windows import (
        WINDOW_NEEDS_ORDER,
        WINDOW_ORDER_COLUMN_DROPPED,
    )

    if select is None:
        raise ASQLCompilationError.from_code(
            WINDOW_NEEDS_ORDER, node=node, function=function
        )
    order = select.args.get("order")
    if order is not None:
        # A second window of the same select finds the ordering the first
        # one inherited.
        return t.cast(exp.Order, order), bool(order.meta.get(INHERITED_ORDER))
    inherited, lost = _order_of_source(select)
    if inherited is not None:
        # The select's own ORDER BY would read a name it defines itself as
        # that column, and not as the one the rows are ordered by: there the
        # key is written with the name of the rows it comes from.
        relation = select.args["from_"].this.alias_or_name
        for ordered in inherited.expressions:
            if not _shadowed(ordered.this, select):
                continue
            if not relation:
                lost = ordered.this.sql(dialect="asql")
                break
            for column in ordered.this.find_all(exp.Column):
                column.set("table", exp.to_identifier(relation))
    if inherited is None or lost is not None:
        if lost is not None:
            raise ASQLCompilationError.from_code(
                WINDOW_ORDER_COLUMN_DROPPED,
                node=node,
                function=function,
                order=lost,
            )
        raise ASQLCompilationError.from_code(
            WINDOW_NEEDS_ORDER, node=node, function=function
        )
    inherited.meta[INHERITED_ORDER] = True
    if not (select.args.get("distinct") or select.args.get("group")):
        select.set("order", inherited)
    return inherited, True


def _shadowed(key: exp.Expr, select: exp.Select) -> bool:
    """`select` gives the name of a column in `key` to something else
    (`amount as created_at`), or takes it out of its `*`."""
    names = {column.name for column in key.find_all(exp.Column)}
    for projection in select.expressions:
        if isinstance(projection, exp.Alias) and projection.alias in names:
            written = projection.this
            if not (
                isinstance(written, exp.Column) and written.name == projection.alias
            ):
                return True
    return False


def _left_out_of_star(key: exp.Expr, select: exp.Select) -> bool:
    """A `*` of `select` leaves a column of `key` out (`except`, `rename`
    and `replace` all do)."""
    names = {column.name for column in key.find_all(exp.Column)}
    return any(
        column.name in names
        for projection in select.expressions
        if projection.is_star
        for column in (projection.find(exp.Star) or projection).args.get("except_")
        or ()
    )


def _source_select(select: exp.Select) -> exp.Select | None:
    """The one query `select` reads its rows from (a stage of the pipeline or
    a subquery), when it reads nothing else."""
    source = select.args.get("from_")
    if source is None or select.args.get("joins"):
        return None
    relation = source.this
    if isinstance(relation, exp.Subquery):
        inner = relation.this
        return inner if isinstance(inner, exp.Select) else None
    if not isinstance(relation, exp.Table) or relation.db:
        return None
    scope: exp.Expr | None = select
    while scope is not None:
        with_ = scope.args.get("with_")
        for cte in with_.expressions if with_ is not None else ():
            if cte.alias == relation.name:
                inner = cte.this
                if inner is select or not isinstance(inner, exp.Select):
                    return None
                return inner
        scope = scope.parent
    return None


def _order_of_source(select: exp.Select) -> tuple[exp.Order | None, str | None]:
    """The ordering of the rows `select` reads, in the names it reads them
    by; or None with the ordering expression that has no such name."""
    source = _source_select(select)
    if source is None:
        return None, None
    order = source.args.get("order")
    own = order is not None
    if order is None:
        order, lost = _order_of_source(source)
        if order is None:
            return None, lost
    else:
        order = order.copy()
    has_star = any(e.is_star for e in source.expressions)
    for ordered in order.expressions:
        key = ordered.this
        name = _output_name(key, source, own)
        if name is not None:
            key.replace(exp.column(name, quoted=_quoted(key)))
        elif (
            has_star
            and not (isinstance(key, exp.Literal) and key.is_int)
            and not _left_out_of_star(key, source)
            and not _shadowed(key, source)
        ):
            for column in key.find_all(exp.Column):
                column.set("table", None)
        else:
            return None, key.sql(dialect="asql")
    return order, None


def _quoted(key: exp.Expr) -> bool:
    return isinstance(key, exp.Column) and bool(key.this.args.get("quoted"))


def _output_name(key: exp.Expr, source: exp.Select, own: bool) -> str | None:
    """The output column of `source` that holds `key`, an ordering
    expression of `source` itself (`own`) or of the rows it reads."""
    projections = source.expressions
    if isinstance(key, exp.Literal) and key.is_int:
        index = int(key.name) - 1
        if any(e.is_star for e in projections[: index + 1]):
            return None
        if not 0 <= index < len(projections):
            return None
        return projections[index].alias_or_name or None
    if own and isinstance(key, exp.Column) and not key.table:
        # A select's own `order by` may name one of its output columns.
        for projection in projections:
            if isinstance(projection, exp.Alias) and projection.alias == key.name:
                return key.name
    for projection in projections:
        if projection.is_star or not projection.alias_or_name:
            continue
        written = projection.unalias()
        if written == key or (
            isinstance(key, exp.Column)
            and isinstance(written, exp.Column)
            and written.name == key.name
            and (not key.table or not written.table or key.table == written.table)
        ):
            return projection.alias_or_name
    return None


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
    order: exp.Order, select: exp.Select, window: exp.Window
) -> exp.Order:
    """A copy of the query ORDER BY with projection aliases replaced by their
    expressions: inside OVER (...) an output alias is not yet defined."""
    from asql.errors import ASQLCompilationError
    from asql.stdlib.diagnostics.windows import (
        ORDER_POSITION_AFTER_STAR,
        ORDER_POSITION_OUT_OF_RANGE,
        WINDOW_ORDERED_BY_ITSELF,
    )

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
