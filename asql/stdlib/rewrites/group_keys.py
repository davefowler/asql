"""`group by k select ...`: the keys the `select` leaves out.

A `group by` without a block awaits its `select`, which is the grouping's
whole projection: `group by country select count(*) as n` has a row for each
country and no column that says which. That is a query, and now and then the
one meant, so it compiles as written and the caller is told
(WARN-GROUP-KEY-NOT-SELECTED).

Told of the rows the statement returns, also through a union or a join.
Counts that a later step folds again (`select avg(n)`, `distinct`, a
pivot), and a grouped query that is a value, a list or a test for another
(`where id in (...)`), need no name for their groups.
"""

from __future__ import annotations

from sqlglot import exp

from asql.core import Context
from asql.dialect import staging
from asql.stdlib.diagnostics.grouping import GROUP_KEY_NOT_SELECTED


def _as_compared(node: exp.Expr) -> exp.Expr:
    """`node` with its names as a database compares them: without case,
    unless quoted."""
    node = node.copy()
    for name in node.find_all(exp.Identifier):
        if not name.quoted:
            name.set("this", name.name.lower())
    return node


def _selects(key: exp.Expr, name: str | None, projection: list[exp.Expr]) -> bool:
    """Whether a column of `projection` is the key, reads it, or reads the
    name the `group by` gave it."""
    key = _as_compared(key)
    for column in projection:
        if column.is_star:  # `*`, `users.*`: not the one of `count(*)`
            return True
        for node in _as_compared(column.unalias()).walk():
            if node == key:
                return True
            if not isinstance(node, exp.Column):
                continue
            if name is not None and not node.table and node.name == name:
                return True
            # `users.country` and `country`: the one may be the other.
            if (
                isinstance(key, exp.Column)
                and node.this == key.this
                and not (node.table and key.table)
            ):
                return True
    return False


def _folds(select: exp.Select) -> bool:
    """Whether `select` makes other rows of those it reads: it groups,
    aggregates, pivots or keeps the distinct ones."""
    return bool(
        select.args.get("group")
        or select.args.get("distinct")
        or select.find(exp.Pivot)
        or any(staging.has_aggregate(each) for each in select.expressions)
    )


def _returned(query: exp.Expr, seen: frozenset[int] = frozenset()) -> bool:
    """Whether the rows of `query` are rows of the statement's result. It
    is the statement or a branch of its union, or what reads it (as a
    stage, in `from (...)` or in a join) does not fold its rows and is
    returned itself. A query that is a value, a list or a test for another
    (`in (...)`, `exists (...)`) is not."""
    parent = query.parent
    if parent is None:
        return True
    if id(query) in seen:
        return False
    seen = seen | {id(query)}
    if isinstance(parent, exp.Subquery) and isinstance(parent.parent, exp.SetOperation):
        parent = parent.parent  # a branch in parentheses
    if isinstance(parent, exp.SetOperation):
        return _returned(parent, seen)
    sources: list[exp.Expr] = []
    if isinstance(parent, exp.CTE) and isinstance(parent.parent, exp.With):
        within = parent.parent.parent
        sources = [
            table
            for table in (within.find_all(exp.Table) if within is not None else ())
            if not table.db and table.name == parent.alias
        ]
    elif isinstance(parent, exp.Subquery):
        sources = [parent]
    for source in sources:
        reader = source.parent.parent if source.parent is not None else None
        if (
            isinstance(source.parent, (exp.From, exp.Join))
            and isinstance(reader, exp.Select)
            and not _folds(reader)
            and _returned(reader, seen)
        ):
            return True
    return False


def warn_of_group_keys_not_selected(ast: exp.Expr, ctx: Context) -> None:
    """Report each `group by k select ...` of `ast` whose `select` returns
    no column for a key, and whose rows the statement returns. The tree is
    left as it is."""
    for select in ast.find_all(exp.Select):
        group = select.args.get("group")
        if group is None or not select.meta.get(staging.GROUP_SELECTED_BY_STEP):
            continue
        missing: list[exp.Expr] = []
        for written in group.expressions:
            key = staging.unwrap_spine(written)
            name = key.alias.lower() if isinstance(key, exp.Alias) else None
            key = key.unalias()
            # A constant (`1`, `true`, `null`, `-1`) names no group.
            if key.find(exp.Column) is None:
                continue
            if not _selects(key, name, select.expressions):
                missing.append(written)
        if missing and not select.args.get("distinct") and _returned(select):
            keys = [staging.unwrap_spine(each) for each in missing]
            ctx.warn(
                GROUP_KEY_NOT_SELECTED,
                node=missing[0],
                keys=", ".join(f"`{each.alias or each.sql('asql')}`" for each in keys),
            )
