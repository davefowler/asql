"""Steps that adjust the projection: `extend`, `except`, `rename`, `replace`."""

from __future__ import annotations

import typing as t

from sqlglot import exp

from asql.core.steps import Stage
from asql.dialect.staging import AUTO_CTE_RE, ordered_before_projection
from asql.stdlib.writing import entry_name
from asql.stdlib.writing.clauses import columns_text

Hooks = dict[str, t.Any]


# -- extend -----------------------------------------------------------------------


def _added(select: exp.Select) -> list[exp.Alias] | None:
    """The aliases of `*, expr as name, ...`; None for any other projection."""
    star, *others = select.expressions
    if (
        not isinstance(star, exp.Star)
        or any(star.args.values())
        or not others
        or not all(isinstance(e, exp.Alias) for e in others)
    ):
        return None
    return t.cast("list[exp.Alias]", others)


# What `extend` never shares a SELECT with: it closes the stage it adds to,
# so a later step is in the next one. (An `order by` written before it is
# the exception, and is written back before it.)
_AFTER_EXTEND = ("group", "having", "distinct", "qualify", "limit", "offset")


def _is_extend(stage: Stage, select: exp.Select) -> bool:
    """`*, expr as name` written by `extend`, or in a stage the pipeline
    closed itself (`__tmpN`), which only `extend` leaves so.

    Only where `extend` would build the same SELECT again: written after it,
    a clause of this SELECT would be read as a step on the closed stage.
    """
    if _added(select) is None or any(stage.filled(slot) for slot in _AFTER_EXTEND):
        return False
    if stage.filled("order") and not ordered_before_projection(stage.select):
        return False
    return stage.written_as("expressions", "EXTEND") or bool(
        stage.name and AUTO_CTE_RE.fullmatch(stage.name)
    )


def _extend_print(stage: Stage, select: exp.Select, w: t.Any) -> str:
    return f"extend {', '.join(w.sql(alias) for alias in select.expressions[1:])}"


def _extend_json(stage: Stage, select: exp.Select, g: t.Any) -> dict[str, t.Any]:
    return {
        "type": "extend",
        "columns": [g.aliased_column(alias) for alias in select.expressions[1:]],
    }


def _extend_text(transform: dict[str, t.Any], r: t.Any) -> list[str]:
    columns = r.items(transform.get("columns"))
    return [f"extend {', '.join(columns_text(columns, r))}"] if columns else []


EXTEND: Hooks = {
    "slot": "expressions",
    "recognise": _is_extend,
    "json": "extend",
    "print": _extend_print,
    "to_json": _extend_json,
    "from_json": _extend_text,
}


# -- except / rename / replace ----------------------------------------------------

# One step as found in a projection: its kind, and its entries.
#   except:  the excluded columns
#   rename:  (the column, the alias node naming it anew)
#   replace: (the column, the alias node computing it anew)
Op = tuple[str, list[t.Any]]


def _column_ops(select: exp.Select) -> list[Op] | None:
    """`* EXCLUDE (a)`, `* EXCLUDE (a), a AS b` or `* EXCLUDE (c), f(c) AS c`
    as the one `except`, `rename` or `replace` step it stands for (a list of
    one); None for any other projection, a mix of the three included.
    """
    star, *others = select.expressions
    if not isinstance(star, exp.Star) or not all(
        isinstance(e, exp.Alias) for e in others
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
    consumed: set[str] = set()
    ops: list[Op] = []
    for alias in others:
        source = alias.this
        if (
            _bare_column(source)
            and source.name in by_name
            and source.name not in consumed
            and source.name != alias.alias
        ):
            kind, name = "rename", source.name
        elif alias.alias in by_name and alias.alias not in consumed:
            kind, name = "replace", alias.alias
        else:
            return None
        consumed.add(name)
        if not ops or ops[-1][0] != kind:
            ops.append((kind, []))
        ops[-1][1].append((by_name[name], alias))
    left = [column for name, column in by_name.items() if name not in consumed]
    steps: list[Op] = [("except", left), *ops] if left else ops
    # One step is one projection. Two are two stages, the second reading
    # what the first left: another query, and a wrong one where the second
    # reads a column the first removed (`* EXCLUDE (a, b), f(a) AS b`).
    return steps if len(steps) == 1 else None


def _bare_column(node: exp.Expr) -> bool:
    return (
        isinstance(node, exp.Column)
        and isinstance(node.this, exp.Identifier)
        and not node.table
    )


def _is_column_ops(stage: Stage, select: exp.Select) -> bool:
    # Written after a `group by` the step would read the grouped rows, as a
    # stage: the star of a grouped SELECT stays the `select` it is.
    return _column_ops(select) is not None and not (
        stage.filled("group") or stage.filled("having")
    )


def _ops_print(stage: Stage, select: exp.Select, w: t.Any) -> list[str]:
    written = []
    for kind, entries in _column_ops(select) or []:
        if kind == "except":
            items = [w.sql(column) for column in entries]
        elif kind == "rename":
            items = [
                f"{w.sql(column)} as {w.sql(alias, 'alias')}"
                for column, alias in entries
            ]
        else:
            items = [
                f"{w.sql(column)} with {w.sql(alias.this)}" for column, alias in entries
            ]
        written.append(f"{kind} {', '.join(items)}")
    return written


def _ops_json(
    stage: Stage, select: exp.Select, g: t.Any
) -> list[dict[str, t.Any]] | None:
    ops = _column_ops(select) or []
    columns = [
        column for kind, entries in ops if kind == "except" for column in entries
    ]
    columns += [
        column for kind, entries in ops if kind != "except" for column, _ in entries
    ]
    if not all(g.is_plain_column(column) for column in columns):
        return None  # a name no name slot can hold
    transforms: list[dict[str, t.Any]] = []
    for kind, entries in ops:
        if kind == "except":
            transforms.append(
                {"type": "except", "columns": [g.column_name(c) for c in entries]}
            )
        elif kind == "rename":
            mappings = [
                {"from": g.column_name(column), "to": g.alias_name(alias)}
                for column, alias in entries
            ]
            transforms.append({"type": "rename", "mappings": mappings})
        else:
            replaced = [
                {"name": g.column_name(column), "expression": g.text(alias.this)}
                for column, alias in entries
            ]
            transforms.append({"type": "replace", "columns": replaced})
    return transforms


def _except_text(transform: dict[str, t.Any], r: t.Any) -> list[str]:
    names = [
        r.name(entry_name(column), "a column")
        for column in r.items(transform.get("columns"))
    ]
    return [f"except {', '.join(names)}"] if names else []


def _rename_text(transform: dict[str, t.Any], r: t.Any) -> list[str]:
    renames = [
        f"{r.name(m.get('from', m.get('old')), 'a column')} as "
        f"{r.alias(m.get('to', m.get('new')), 'a new name')}"
        for m in map(r.node, r.items(transform.get("mappings")))
    ]
    return [f"rename {', '.join(renames)}"] if renames else []


def _replace_text(transform: dict[str, t.Any], r: t.Any) -> list[str]:
    replaced = []
    for column in r.items(transform.get("columns")):
        if isinstance(column, dict):
            name = column.get("name")
            column_name = r.name(name, "a column")
            expression = column.get("expression")
            expression = r.text(name if r.nothing(expression) else expression)
            replaced.append(f"{column_name} with {expression}")
        else:
            replaced.append(r.text(column, "a replacement", needed=True))
    return [f"replace {', '.join(replaced)}"] if replaced else []


def _column_op(kind: str, from_json: t.Callable[..., list[str]]) -> Hooks:
    # The three share a projection, so each finds and writes all of it.
    return {
        "slot": "expressions",
        "recognise": _is_column_ops,
        "json": kind,
        "print": _ops_print,
        "to_json": _ops_json,
        "from_json": from_json,
    }


EXCEPT = _column_op("except", _except_text)
RENAME = _column_op("rename", _rename_text)
REPLACE = _column_op("replace", _replace_text)
