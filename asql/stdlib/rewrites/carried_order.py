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
        keys = staging.stage_keys(stage, ctx.schema)
        staging.positions_kept(reader, ctx.schema)
    except staging.OrderNotKept as refused:
        from asql.stdlib.diagnostics.syntax import ORDER_NOT_KEPT

        # The parser refuses these where the step is written; a tree built
        # another way is refused here, naming the last step that wrote on
        # the reader.
        step = reader.meta.get(staging.LAST_STEP, "step")
        written = refused.key.sql(dialect="asql")
        raise ASQLCompilationError.from_code(
            ORDER_NOT_KEPT,
            node=refused.key,
            step=step,
            key=written,
            why=refused.why,
            remedy=refused.remedy.format(key=written, step=step),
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
    # `FROM __tmp1 AS s` after `stash as s`: the keys read `s`.
    qualifier = staging.reads_as(reader, t.cast(str, name))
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
            term.set("this", exp.column(helper, table=qualifier))
        elif key.positional:
            term.set("this", key.by_name.copy())
        else:
            outer = staging.qualified(key.by_name, qualifier)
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
    _qualify_carried_keys(stage)
    order = exp.Order(expressions=terms)
    order.meta[staging.CARRIED_ORDER] = True
    # The keys read the stage's rows, never an alias of this SELECT.
    order.meta[staging.ORDER_BEFORE_PROJECTION] = True
    order.meta[staging.CARRIED_HELPERS] = hidden
    order.meta[staging.CARRIED_FROM] = qualifier
    order.meta[_KEYS] = ", ".join(helper_keys)
    reader.set("order", order)


# Order.meta key: the keys a helper column holds, as the user wrote them.
_KEYS = "asql_carried_keys"


def hide_carried_helpers(ast: exp.Expr, ctx: Context) -> exp.Expr:
    """Leave the helper columns `give_carried_orders` added out of what
    each SELECT returns (see the module docstring)."""
    target = ctx.target or ""
    schema = ctx.schema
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
            _hide(select, names, qualifier, keys, target, schema)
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
    schema: t.Any,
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
            listed = _listed(select, projection, names, schema)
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
    select: exp.Select, projection: exp.Expr, hidden: list[str], schema: t.Any
) -> list[exp.Expr] | None:
    """The columns of the `*` `projection` but the `hidden` ones, by name,
    when the statement (or the schema) names them all; else None."""
    table = projection.table if isinstance(projection, exp.Column) else None
    relation = staging.relation_of(select, table)
    names = (
        staging.relation_names(select, relation, schema)
        if relation is not None
        else None
    )
    if names is None or len(set(names)) != len(names):
        return None
    return [exp.column(name, table=table) for name in names if name not in hidden]


def written_out(
    tree: exp.Expr, schema: t.Any = None
) -> tuple[exp.Expr, dict[int, exp.Expr]]:
    """A copy of `tree` with every carried order written as the compiler
    writes it (the ORDER BY, and the columns it needs, left out of what the
    SELECTs return), for a writer that prints a query in SQL's shape, where
    no pipeline goes on from a stage and the record would be lost (a `with
    recursive`, the SQL text of the visual JSON). With it, what each node of
    `tree` is in the copy (by `id`). The tree itself when nothing in it is
    read in order, or the order cannot be written (a refusal the compiler
    would make)."""
    from asql.core import Context

    if not any(staging.stage_order(s) for s in tree.find_all(exp.Select)):
        return tree, {}
    copy = tree.copy()
    nodes = {
        id(original): copied
        for original, copied in zip(tree.walk(), copy.walk(), strict=True)
    }
    # `duckdb`: a `* EXCLUDE`, which ASQL text has as `* except`.
    ctx = Context(
        settings={"schema": schema} if schema is not None else {}, target="duckdb"
    )
    try:
        give_carried_orders(copy, ctx)
        hide_carried_helpers(copy, ctx)
    except ASQLCompilationError:
        return tree, {}
    return copy, nodes


def _qualify_carried_keys(select: exp.Select) -> None:
    """`__tmp1.id AS __o` beside `100 - id AS id`: a helper column reads
    the rows the stage reads. SQL reads an unqualified `id` so too, but the
    same SQL read back as ASQL text (the writers) reads the alias."""
    aliases = {
        each.alias
        for each in select.expressions
        if isinstance(each, exp.Alias) and not each.meta.get(staging.CARRIED_KEY)
    }
    from_ = select.args.get("from_")
    if not aliases or from_ is None or select.args.get("joins"):
        return
    source = from_.this
    pivots = source.args.get("pivots")
    # `FROM t PIVOT (...) AS _ordered`: the rows are the pivot's.
    alias = (pivots[-1] if pivots else source).args.get("alias")
    name = (
        alias.this
        if isinstance(alias, exp.TableAlias) and alias.this
        else None
        if pivots
        else source.this
        if isinstance(source, exp.Table)
        else None
    )
    if not isinstance(name, exp.Identifier):
        return
    for projection in select.expressions:
        if projection.meta.get(staging.CARRIED_KEY):
            for column in projection.find_all(exp.Column):
                if not column.table and column.name in aliases:
                    column.set("table", name.copy())
