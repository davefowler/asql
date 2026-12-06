"""The order of a stage's rows, given to the SELECT that reads them.

A stage has no order of its own: an ORDER BY inside `WITH __tmp1 AS (...)`
orders nothing a database has to return. The parser only marks the SELECT
that reads a sorted stage (`staging.ORDER_OF_STAGE`, in `close_stage`); the
steps after it write onto that SELECT as onto any other, and see no column
or ORDER BY of the compiler's. Here, on the finished tree, it is written:

    from t order by x select -x as x, y limit 2 where y > 1

    WITH __tmp1 AS (SELECT -x AS x, y, x AS _o FROM t ORDER BY t.x LIMIT 2)
    SELECT * EXCLUDE (_o) FROM __tmp1 WHERE y > 1 ORDER BY __tmp1._o

Two passes:

- `give_carried_orders` writes the ORDER BY of each such SELECT: each key of
  the stage's ordering by its name in the stage's output, qualified with the
  stage (a joined table may have a column of the same name), or, where the
  output does not hold it, through a column added to the stage for it (`_o`;
  `__o` beside a `*`, whose columns are not known). It runs first in the
  compile stage: the running windows inherit the ordering of the SELECT they
  are in (`window_order`), and alias reuse may rewrite the SELECT into a
  chain of CTEs, after which it no longer reads the stage.
- `hide_carried_helpers` leaves those columns out of what each SELECT
  returns: a `*` that reads them becomes `* EXCLUDE (_o)`, or, for a target
  without one, the list of the stage's other columns when the steps name
  them all; a schema expands the rest (`column_operators`), and without one
  the target says so (ERR-TARGET-ORDER-KEY-NEEDS-SCHEMA). It runs after
  alias reuse, so the `*` it rewrites is the one the statement returns.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp

from asql.dialect import staging
from asql.dialect_features import supports_column_exclude
from asql.errors import ASQLCompilationError

if t.TYPE_CHECKING:
    from asql.core import Context

# Select.meta key, while `give_carried_orders` runs: the helper columns the
# SELECT returns (added to it, or passed through its `*` for a reader).
_EXPOSED = "asql_carried_exposed"
# Select.meta key: the helper columns a SELECT that returns the stage's rows
# as the user named them (`HIDES_HELPERS_OF`) leaves out.
_HIDDEN = "asql_carried_hidden"


def give_carried_orders(ast: exp.Expr, ctx: Context) -> exp.Expr:
    """Write the ORDER BY of every SELECT marked as reading a stage in the
    order of its rows (see the module docstring)."""
    readers = [
        select
        for select in ast.find_all(exp.Select)
        if staging.stage_order(select) is not None
    ]
    done: set[int] = set()
    for reader in readers:
        _give(reader, ctx, done)
    for select in list(ast.find_all(exp.Select)):
        name = select.meta.pop(staging.HIDES_HELPERS_OF, None)
        stage = staging.find_stage(select, name) if name else None
        if stage is not None and stage.meta.get(_EXPOSED):
            # Less the ones the stage leaves out of its own `*`: those it
            # sorts by and no reader of it took over.
            order = stage.args.get("order")
            own = (
                order.meta.get(staging.CARRIED_HELPERS) or []
                if isinstance(order, exp.Order)
                and order.meta.get(staging.CARRIED_ORDER)
                else []
            )
            exposed = [name for name in stage.meta[_EXPOSED] if name not in own]
            if exposed:
                select.meta[_HIDDEN] = exposed
    for select in ast.find_all(exp.Select):
        select.meta.pop(_EXPOSED, None)
    return ast


def _give(reader: exp.Select, ctx: Context, done: set[int]) -> None:
    if id(reader) in done:
        return
    done.add(id(reader))
    name = reader.meta.pop(staging.ORDER_OF_STAGE, None)
    stage = staging.find_stage(reader, name) if name else None
    if stage is None or reader.args.get("order") is not None:
        return
    if staging.stage_order(stage) is not None:
        _give(stage, ctx, done)
    try:
        keys = staging.stage_keys(stage)
    except staging.OrderNotKept as refused:
        from asql.stdlib.diagnostics.syntax import ORDER_NOT_KEPT

        written = refused.key.sql(dialect="asql")
        raise ASQLCompilationError.from_code(
            ORDER_NOT_KEPT,
            node=refused.key,
            step="step",
            key=written,
            why=refused.why,
            remedy=refused.remedy.format(key=written, step="step"),
        ) from None
    if not keys:
        return
    stage_order = stage.args.get("order")
    # The helpers the stage would leave out of its `*`: the ones a reader
    # of it sorts by pass through it, and are left out here instead.
    stage_hides: list[str] = (
        stage_order.meta.get(staging.CARRIED_HELPERS, [])
        if stage_order is not None
        else []
    )
    exposed: list[str] = stage.meta.setdefault(_EXPOSED, [])
    hidden: list[str] = []
    helper_keys: list[str] = []
    terms: list[exp.Expr] = []
    for key in keys:
        term = key.ordered.copy()
        if key.by_name is None:
            # A name nothing in the statement reads or outputs. Beside a
            # `*` the stage has columns no one named, and without a schema
            # one of them could be `_o`: there the name is one of the
            # compiler's own, as `__tmp1` is.
            base = "__o" if any(each.is_star for each in stage.expressions) else "_o"
            helper = staging.helper_name(stage, base, ctx.schema)
            stage.select(staging.carried_key(key.of_rows, helper), copy=False)
            exposed.append(helper)
            hidden.append(helper)
            helper_keys.append(key.of_rows.sql(dialect="asql"))
            term.set("this", exp.column(helper, table=name))
        elif key.positional:
            term.set("this", key.by_name.copy())
        else:
            outer = staging.qualified(key.by_name, t.cast(str, name))
            for column in outer.find_all(exp.Column):
                if column.name in stage_hides:
                    # The stage's own helper, read through its `*`.
                    stage_hides.remove(column.name)
                    hidden.append(column.name)
                    helper_keys.append(column.name)
            term.set("this", outer)
        terms.append(term)
    if any(each.is_star for each in reader.expressions):
        reader.meta[_EXPOSED] = list(hidden)
    order = exp.Order(expressions=terms)
    order.meta[staging.CARRIED_ORDER] = True
    # The keys read the stage's rows, never an alias of this SELECT.
    order.meta[staging.ORDER_BEFORE_PROJECTION] = True
    order.meta[staging.CARRIED_HELPERS] = hidden
    order.meta[staging.CARRIED_FROM] = name
    order.meta[_KEYS] = ", ".join(helper_keys)
    reader.set("order", order)


# Order.meta key: the keys a helper column holds, as the user wrote them.
_KEYS = "asql_carried_keys"


def hide_carried_helpers(ast: exp.Expr, ctx: Context) -> exp.Expr:
    """Leave the helper columns `give_carried_orders` added out of what
    each SELECT returns (see the module docstring)."""
    target = ctx.target or ""
    for select in list(ast.find_all(exp.Select)):
        order = select.args.get("order")
        names: list[str] = []
        qualifier: str | None = None
        keys = ""
        if isinstance(order, exp.Order) and order.meta.get(staging.CARRIED_ORDER):
            names = list(order.meta.get(staging.CARRIED_HELPERS) or [])
            qualifier = order.meta.get(staging.CARRIED_FROM)
            keys = order.meta.get(_KEYS, "")
        hidden = select.meta.pop(_HIDDEN, None)
        if hidden:
            names = [*names, *(name for name in hidden if name not in names)]
            keys = keys or ", ".join(hidden)
        if names:
            _hide(select, names, qualifier, keys, target)
    return ast


def _covers(star: exp.Expr, qualifier: str | None) -> exp.Star | None:
    """The `*` of `star` when it returns the columns of the stage named
    `qualifier`: a bare one, or that stage's `name.*`."""
    if isinstance(star, exp.Star):
        return star
    if (
        isinstance(star, exp.Column)
        and isinstance(star.this, exp.Star)
        and star.table == qualifier
    ):
        return star.this
    return None


def _hide(
    select: exp.Select,
    names: list[str],
    qualifier: str | None,
    keys: str,
    target: str,
) -> None:
    expressions: list[exp.Expr] = []
    for projection in select.expressions:
        star = _covers(projection, qualifier)
        if star is None:
            expressions.append(projection)
            continue
        listed = None
        if not supports_column_exclude(target) and not any(
            star.args.get(arg) for arg in ("except_", "except", "replace", "rename")
        ):
            listed = _listed(select, projection, names)
        if listed is not None:
            expressions.extend(listed)
            continue
        excepted = list(star.args.get("except_") or star.args.get("except") or [])
        known = {each.name for each in excepted}
        star.set("except", None)
        star.set(
            "except_",
            [*excepted, *(exp.column(name) for name in names if name not in known)],
        )
        # For the message, should the target need the columns listed.
        star.meta[staging.CARRIED_HELPERS] = keys
        expressions.append(projection)
    select.set("expressions", expressions)


def _listed(
    select: exp.Select, projection: exp.Expr, hidden: list[str]
) -> list[exp.Expr] | None:
    """The columns of the `*` `projection` but the `hidden` ones, by name,
    when the statement names them all; else None."""
    table = projection.table if isinstance(projection, exp.Column) else None
    relation = _relation(select, table)
    names = _relation_names(select, relation) if relation is not None else None
    if names is None or len(set(names)) != len(names):
        return None
    return [exp.column(name, table=table) for name in names if name not in hidden]


def _relation(select: exp.Select, table: str | None) -> exp.Expr | None:
    from_ = select.args.get("from_")
    relations = [from_.this] if from_ is not None else []
    joins = [join.this for join in select.args.get("joins") or []]
    if table is None:
        return relations[0] if relations and not joins else None
    return next(
        (each for each in [*relations, *joins] if each.alias_or_name == table), None
    )


def _relation_names(select: exp.Select, relation: exp.Expr) -> list[str] | None:
    """The names of the columns `relation`, a source of `select`, has: a
    subquery's or a stage's, as far as their projections say."""
    if isinstance(relation, exp.Subquery) and isinstance(relation.this, exp.Select):
        return _output_names(relation.this)
    if isinstance(relation, exp.Table) and not relation.db:
        stage = staging.find_stage(select, relation.name)
        return _output_names(stage) if stage is not None else None
    return None


def _output_names(select: exp.Select) -> list[str] | None:
    names: list[str] = []
    for projection in select.expressions:
        star = (
            projection
            if isinstance(projection, exp.Star)
            else projection.this
            if isinstance(projection, exp.Column)
            and isinstance(projection.this, exp.Star)
            else None
        )
        if star is None:
            if not projection.alias_or_name:
                return None
            names.append(projection.alias_or_name)
            continue
        table = projection.table if isinstance(projection, exp.Column) else None
        relation = _relation(select, table)
        inner = _relation_names(select, relation) if relation is not None else None
        if inner is None:
            return None
        gone = {
            each.name
            for each in star.args.get("except_") or star.args.get("except") or []
        }
        renamed = {each.this.name: each.alias for each in star.args.get("rename") or []}
        names.extend(renamed.get(name, name) for name in inner if name not in gone)
    return names
