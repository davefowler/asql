"""What to write instead of a query refused with `ERR-ORDER-NOT-KEPT`.

The remedy is the query itself, edited: the column kept in the `select`
that left it out (under a name of its own where another column has its
name), or the key given a name where it is computed. It is offered only
when the edited query compiles.

Moving the `order by` to where the rows are read is never offered: the
rows there do not have the key (that is why it was lost), unless a later
step made another column of that name, which is not the key.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp

if t.TYPE_CHECKING:
    from asql.core.pipeline import Step
    from asql.dialect.staging import OrderNotKept

Compiles = t.Callable[[str], "exp.Expr | None"]
# What the fix says, and the whole query it means.
Remedy = tuple[str, str]


def _span(step: Step, sql: str) -> tuple[int, int] | None:
    """Where `step` is in `sql`; None for a step that is not written there
    (found in SQL, or part of a `def`)."""
    if step.at is None or step.call is not None:
        return None
    end = step.after.start if step.after is not None else len(sql)
    return step.at.start, len(sql[:end].rstrip())


def of(
    sql: str,
    steps: t.Sequence[Step],
    lost: OrderNotKept,
    compiles: Compiles,
    written: t.Callable[[exp.Expr], str],
) -> list[Remedy]:
    """The remedies for `lost`, an order by a key the rows no longer have
    where they are read in it."""
    if not lost.staged:
        return []
    kept = _kept(sql, steps, lost, compiles, written)
    return [kept] if kept is not None else []


def _kept(
    sql: str,
    steps: t.Sequence[Step],
    lost: OrderNotKept,
    compiles: Compiles,
    written: t.Callable[[exp.Expr], str],
) -> Remedy | None:
    """The key kept in the rows: the column added to the last `select`
    before the stage (under a name of its own where another column has its
    name), or the key named in the block that computes it."""
    holder = next(
        (
            steps[i]
            for i in range(lost.at - 1, -1, -1)
            if steps[i].keyword in ("SELECT", "GROUP BY")
        ),
        None,
    )
    span = _span(holder, sql) if holder is not None else None
    if holder is None or span is None or holder.at is None:
        return None
    start, end = span
    text = sql[start:end]
    if lost.names:
        named = f"{written(lost.part)} as sort_key"
        if holder.keyword == "GROUP BY":
            if not text.endswith(")"):
                return None
            edited = f"{text[:-1].rstrip()}, {named})"
        else:
            edited = f"{text}, {named}"
        says = "Give the key a name where it is computed"
    elif lost.column is None or holder.keyword != "SELECT":
        return None
    elif lost.shadowed:
        # After the others, and with its table: a name in a `select` can be
        # read as the column of that name written before it.
        if not lost.column.table:
            return None
        edited = f"{text}, {written(lost.column)} as sort_key"
        says = f"Select `{lost.column.name}` under a name of its own as well"
    else:
        column = written(exp.column(lost.column.this.copy()))
        edited = f"{text}, {column}"
        says = f"Keep `{column}` in the rows"
    query = sql[:start] + edited + sql[end:]
    compiled = compiles(query)
    if compiled is None or any(
        # A column more makes other rows distinct: no remedy.
        each.args.get("distinct") is not None
        and not each.args["distinct"].args.get("on")
        for each in compiled.find_all(exp.Select)
    ):
        return None
    return f"{says}: `{' '.join(edited.split())}`.", query
