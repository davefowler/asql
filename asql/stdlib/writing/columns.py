"""Steps that adjust the projection: `extend`, `except`, `rename`, `replace`."""

from __future__ import annotations

import typing as t

from sqlglot import exp

from asql.core.shapes import Operands
from asql.core.steps import Stage
from asql.dialect.staging import AUTO_CTE_RE, ordered_before_projection
from asql.stdlib.operands import Pairs, Renamed, Replaced

# What `extend` never shares a SELECT with: it closes the stage it adds to,
# so a later step is in the next one. (An `order by` written before it is
# the exception, and is written back before it.)
_AFTER_EXTEND = ("group", "having", "distinct", "qualify", "limit", "offset")


def extend(stage: Stage, select: exp.Select) -> Operands | None:
    """`*, expr as name` in a stage the pipeline closed itself (`__tmpN`),
    which only `extend` leaves so.

    Only where `extend` would build the same SELECT again: written after it,
    a clause of this SELECT would be read as a step on the closed stage.
    """
    star, *others = select.expressions
    if (
        not isinstance(star, exp.Star)
        or any(star.args.values())
        or not others
        or not all(isinstance(e, exp.Alias) for e in others)
        or any(stage.filled(slot) for slot in _AFTER_EXTEND)
        or (stage.filled("order") and not ordered_before_projection(stage.select))
        or not (stage.name and AUTO_CTE_RE.fullmatch(stage.name))
    ):
        return None
    return Operands(columns=others)


def _bare_column(node: exp.Expr) -> bool:
    return (
        isinstance(node, exp.Column)
        and isinstance(node.this, exp.Identifier)
        and not node.table
    )


def column_operator(stage: Stage, select: exp.Select) -> t.Any:
    """`* EXCLUDE (a)`, `* EXCLUDE (a), a AS b` or `* EXCLUDE (c), f(c) AS c`
    as the one `except`, `rename` or `replace` step it stands for; None for
    any other projection, a mix of the three included.

    One step is one projection. Two are two stages, the second reading
    what the first left: another query, and a wrong one where the second
    reads a column the first removed (`* EXCLUDE (a, b), f(a) AS b`).
    """
    star, *others = select.expressions
    # Written after a `group by` the step would read the grouped rows, as a
    # stage: the star of a grouped SELECT stays the `select` it is.
    if (
        not isinstance(star, exp.Star)
        or not all(isinstance(e, exp.Alias) for e in others)
        or stage.filled("group")
        or stage.filled("having")
    ):
        return None
    excluded: list[exp.Expr] = list(star.args.get("except_") or [])
    if (
        not excluded
        or star.args.get("replace")
        or star.args.get("rename")
        or not all(_bare_column(column) for column in excluded)
    ):
        return None
    by_name = {column.name: column for column in excluded}
    renamed: list[t.Any] = []
    replaced: list[t.Any] = []
    for alias in others:
        source = alias.this
        if (
            _bare_column(source)
            and source.name in by_name
            and source.name != alias.alias
        ):
            renamed.append(Renamed(by_name.pop(source.name), alias.args["alias"]))
        elif alias.alias in by_name:
            replaced.append(Replaced(by_name.pop(alias.alias), alias.this))
        else:
            return None
    left = list(by_name.values())
    if bool(left) + bool(renamed) + bool(replaced) != 1:
        return None
    if left:
        return Operands(columns=left)
    if renamed:
        return stage.step("RENAME", Pairs(renamed))
    return stage.step("REPLACE", Pairs(replaced))
