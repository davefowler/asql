"""Orderings for the running_* / rolling_* window helpers.

The helpers build a frame-only window (see asql/functions.py); this pass gives
each one a concrete ORDER BY, from an explicit `over (...)` or from the query.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp

from asql.core.provenance import origin_of
from asql.dialect.staging import ORDER_BEFORE_PROJECTION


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
    # Pass 0: an `order by` written before the projection of its SELECT reads
    # the input columns.
    for ordered in list(ast.find_all(exp.Select)):
        written = ordered.args.get("order")
        if written is not None and written.meta.get(ORDER_BEFORE_PROJECTION):
            _bind_to_input(written, ordered)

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

# What ORDER BY binds a name to when an output alias and a column of the rows
# read share it, found by running the queries of
# tests/execution/test_window_order_inheritance.py on DuckDB 1.x and
# PostgreSQL 15 (`select id, amount as created_at from o order by ...`):
#
#   order by created_at          the alias (`amount`), on both, also when the
#                                alias is written in another case
#   order by o.created_at        the input column, on both
#   order by created_at + 0      the input column, on both
#   over (order by created_at)   the input column, on both
#   * replace (amount as created_at) ... order by created_at   the replaced
#                                value on DuckDB; `o.created_at` the input
#
# So a name qualified with the relation the SELECT reads is the one form no
# projection can capture, and an ordering that means the rows read is always
# written that way. PostgreSQL 15 also refuses a subquery in FROM without an
# alias, so an unnamed one is given a name.
ORDERED = "_ordered"


def _relation(select: exp.Select) -> str | None:
    """The name of the one relation `select` reads, giving a parenthesized
    query a name if it has none; None when it reads several."""
    source = select.args.get("from_")
    if source is None or select.args.get("joins"):
        return None
    relation = source.this
    if isinstance(relation, exp.Subquery) and not relation.alias:
        relation.set("alias", exp.TableAlias(this=exp.to_identifier(ORDERED)))
    return relation.alias_or_name or None


def _qualify(order: exp.Order, relation: str) -> None:
    for ordered in order.expressions:
        for column in ordered.this.find_all(exp.Column):
            if not column.table:
                column.set("table", exp.to_identifier(relation))


def _plain(select: exp.Select) -> bool:
    """Every output column of `select` is an input column under its own
    name, so no output name can mean anything else."""
    return all(
        (isinstance(e, exp.Column) and not e.is_star)
        or (isinstance(e, exp.Star) and not any(e.args.values()))
        for e in select.expressions
    )


def _bind_to_input(order: exp.Order, select: exp.Select) -> None:
    """`order by created_at select id, amount as created_at`: the ordering
    was written for the rows before the select."""
    if _plain(select):
        return
    relation = _relation(select)
    if relation is not None:
        # With a join there is no telling which table a bare name is from;
        # it stays as written.
        _qualify(order, relation)


def _query_order(
    select: exp.Select | None, node: exp.Expr, function: str
) -> tuple[exp.Order, bool]:
    """The ordering a window in `select` takes from the query, and whether
    it is in the names of the rows the select reads.

    It is the `order by` of the select itself, or of the step before it:
    `group by ... order by k` and then `extend running_sum(x)` puts the
    ordering on the stage the `extend` reads. An ordering of the rows read
    goes into `OVER (...)` as it is, qualified with the relation they come
    from: a name this select gives to one of its own columns is another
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
        # Written before this select's projection, or what an earlier window
        # of the select inherited.
        of_input = order.meta.get(INHERITED_ORDER) or order.meta.get(
            ORDER_BEFORE_PROJECTION
        )
        return t.cast(exp.Order, order), bool(of_input)
    inherited, lost = _order_of_source(select)
    if inherited is None:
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
    relation = _relation(select)
    assert relation is not None  # `_source_select` found the one it reads
    _qualify(inherited, relation)
    inherited.meta[INHERITED_ORDER] = True
    if not (select.args.get("distinct") or select.args.get("group")):
        select.set("order", inherited)
    return inherited, True


def _names(key: exp.Expr) -> set[str]:
    return {column.name.lower() for column in key.find_all(exp.Column)}


def _shadowed(key: exp.Expr, select: exp.Select) -> bool:
    """`select` gives the name of a column in `key` to something else
    (`amount as created_at`). Names are compared as the databases compare
    unquoted ones, without case."""
    names = _names(key)
    for projection in select.expressions:
        if isinstance(projection, exp.Alias) and projection.alias.lower() in names:
            written = projection.this
            if not (
                isinstance(written, exp.Column)
                and written.name.lower() == projection.alias.lower()
            ):
                return True
    return False


def _left_out_of_star(key: exp.Expr, select: exp.Select) -> bool:
    """A `*` of `select` leaves a column of `key` out (`except`, `rename`
    and `replace` all do)."""
    names = _names(key)
    star_names = (
        named.alias_or_name.lower()
        for projection in select.expressions
        if projection.is_star
        for arg in ("except_", "replace", "rename")
        for named in (projection.find(exp.Star) or projection).args.get(arg) or ()
    )
    return any(name in names for name in star_names)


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
    _relation(source)  # names a parenthesized query it reads, if unnamed
    order = source.args.get("order")
    # An ordering written after the select may name its output columns.
    own = order is not None and not order.meta.get(ORDER_BEFORE_PROJECTION)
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
            if (
                isinstance(projection, exp.Alias)
                and projection.alias.lower() == key.name.lower()
            ):
                return projection.alias
    for projection in projections:
        if projection.is_star or not projection.alias_or_name:
            continue
        written = projection.unalias()
        if written == key or (
            isinstance(key, exp.Column)
            and isinstance(written, exp.Column)
            and written.name.lower() == key.name.lower()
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
