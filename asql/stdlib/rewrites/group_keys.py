"""`group by k select ...`: the keys the `select` leaves out.

A `group by` without a block awaits its `select`, which is the grouping's
whole projection: `group by country select count(*) as n` has a row for each
country and no column that says which. That is a query, and now and then the
one meant, so it compiles as written and the caller is told
(WARN-GROUP-KEY-NOT-SELECTED).
"""

from __future__ import annotations

from sqlglot import exp

from asql.core import Context
from asql.dialect import staging
from asql.stdlib.diagnostics.grouping import GROUP_KEY_NOT_SELECTED


def _selects(key: exp.Expr, name: str | None, projection: list[exp.Expr]) -> bool:
    """Whether a column of `projection` is the key, reads it, or reads the
    name the `group by` gave it."""
    for column in projection:
        if column.is_star:  # `*`, `users.*`: not the one of `count(*)`
            return True
        for node in column.unalias().walk():
            if node == key:
                return True
            if not isinstance(node, exp.Column):
                continue
            if name is not None and not node.table and node.name == name:
                return True
            # `users.country` and `country`: the one may be the other.
            if (
                isinstance(key, exp.Column)
                and node.name == key.name
                and not (node.table and key.table)
            ):
                return True
    return False


def warn_of_group_keys_not_selected(ast: exp.Expr, ctx: Context) -> None:
    """Report each `group by k select ...` of `ast` whose `select` returns
    no column for a key. The tree is left as it is."""
    for select in ast.find_all(exp.Select):
        group = select.args.get("group")
        if group is None or not select.meta.get(staging.GROUP_SELECTED_BY_STEP):
            continue
        missing: list[exp.Expr] = []
        for written in group.expressions:
            key = staging.unwrap_spine(written)
            name = key.alias if isinstance(key, exp.Alias) else None
            key = key.unalias()
            # A constant, or a position in the select, is no column.
            if isinstance(key, exp.Literal):
                continue
            if not _selects(key, name, select.expressions):
                missing.append(written)
        if missing:
            keys = [staging.unwrap_spine(each) for each in missing]
            ctx.warn(
                GROUP_KEY_NOT_SELECTED,
                node=missing[0],
                keys=", ".join(f"`{each.alias or each.sql('asql')}`" for each in keys),
            )
