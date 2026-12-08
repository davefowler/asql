"""`group by` with its aggregate block, and `spine by`."""

from __future__ import annotations

import typing as t

from sqlglot import exp

from asql.core.hooks import has_aggregates
from asql.core.steps import Stage
from asql.dialect.generator import no_spelling
from asql.dialect.staging import unwrap_spine
from asql.expressions import Spine
from asql.stdlib.diagnostics import reverse as dx
from asql.stdlib.writing.clauses import column_entries, select_transform

Hooks = dict[str, t.Any]

_GROUPING_SETS: dict[str, tuple[type[exp.Expr], str]] = {
    "rollup": (exp.Rollup, "GROUP BY ROLLUP"),
    "cube": (exp.Cube, "GROUP BY CUBE"),
    "grouping_sets": (exp.GroupingSets, "GROUP BY GROUPING SETS"),
}
_ONE_QUERY_PER_LEVEL = (
    "Write one query per grouping level and combine them with `union all`."
)


# -- ASQL text ------------------------------------------------------------------


def _keys(select: exp.Select, group: exp.Group, w: t.Any) -> list[str]:
    """The keys of a GROUP BY; `GROUP BY ALL` is spelled out."""
    if group.args.get("totals"):
        raise no_spelling(
            "GROUP BY ... WITH TOTALS",
            _ONE_QUERY_PER_LEVEL,
            dx.SQL_GROUPING_SETS,
            group,
        )
    for arg, (node_type, name) in _GROUPING_SETS.items():
        if group.args.get(arg) or any(
            isinstance(key, node_type) for key in group.expressions
        ):
            raise no_spelling(name, _ONE_QUERY_PER_LEVEL, dx.SQL_GROUPING_SETS, group)
    if not group.args.get("all"):
        return [w.sql(key) for key in group.expressions]

    # GROUP BY ALL: every projection that is not an aggregate is a key.
    keys: list[str] = []
    for projection in select.expressions:
        value = projection.unalias()
        if value.is_star or value.find(exp.Window):
            raise no_spelling(
                "GROUP BY ALL over `*` or a window function",
                "List the grouping columns.",
                dx.SQL_ALL_SHORTHAND,
                value,
            )
        if not has_aggregates(value):
            keys.append(w.sql(value))
    return keys


def _print(stage: Stage, group: exp.Group, w: t.Any) -> list[str]:
    """The keys; the projection is written by `select`, as the next step."""
    keys = _keys(stage.select, group, w)
    return [f"group by {', '.join(keys)}"] if keys else []


def _all_spined(stage: Stage, group: exp.Group) -> bool:
    keys = group.expressions
    return (
        stage.written_as("group", "SPINE")
        and bool(keys)
        and not any(value for key, value in group.args.items() if key != "expressions")
        and all(unwrap_spine(key) is not key for key in keys)
    )


def _spine_print(stage: Stage, group: exp.Group, w: t.Any) -> str:
    keys = [w.sql(unwrap_spine(key)) for key in group.expressions]
    return f"spine by {', '.join(keys)}"


# -- visual JSON ----------------------------------------------------------------


def _matches(select_expr: exp.Expr, key: exp.Expr, g: t.Any) -> bool:
    """Does a projection entry re-select this GROUP BY key?"""
    if isinstance(key, exp.Alias):
        return select_expr == key or (
            isinstance(select_expr, exp.Alias)
            and select_expr.alias == key.alias
            and _matches(select_expr.this, key.this, g)
        )
    core_key = key.this if isinstance(key, Spine) else key
    core = select_expr.this if isinstance(select_expr, exp.Alias) else select_expr
    if core in (key, core_key):
        return True
    # `week(x)`: the key carries an unresolved WeekStart, the projection the
    # resolved one; both spell the same.
    return bool(g.text(core) == g.text(core_key))


def _projected_name(select: exp.Select, key: exp.Expr, g: t.Any) -> str:
    """Output name of a computed key (its alias in the projection)."""
    for expr in select.expressions:
        if isinstance(expr, exp.Alias) and _matches(expr, key, g):
            return expr.alias
    return str(g.text(key))


def _aggregate(expr: exp.Expr, g: t.Any) -> dict[str, t.Any]:
    """Aggregate entry: structured for `agg(column)`, expression text otherwise."""
    if isinstance(expr, exp.Alias) and not g.alias_fits(expr):
        return {"expression": g.text(expr), "alias": None}
    alias = g.alias_name(expr) if isinstance(expr, exp.Alias) else None
    core = expr.this if isinstance(expr, exp.Alias) else expr
    if isinstance(core, exp.AggFunc):
        this = core.this
        distinct = False
        if (
            isinstance(core, exp.Count)
            and isinstance(this, exp.Distinct)
            and len(this.expressions) == 1
        ):
            this, distinct = this.expressions[0], True
        if this is None or isinstance(this, exp.Star):
            column: str | None = "*"
        elif g.is_plain_column(this):
            column = g.column_name(this)
        else:
            column = None
        if column is not None:
            spelled = (
                f"{core.sql_name()}({'DISTINCT ' if distinct else ''}"
                f"{g.text(this) if column != '*' else '*'})"
            )
            if spelled == g.text(core):
                entry: dict[str, t.Any] = {
                    "function": core.sql_name().lower(),
                    "column": column,
                    "alias": alias,
                }
                if distinct:
                    entry["distinct"] = True
                return entry
    return {"expression": g.text(core), "alias": alias}


def _to_json(stage: Stage, group: exp.Group, g: t.Any) -> list[dict[str, t.Any]] | None:
    """The group_by transform, and a select transform after it when the
    projection is not `keys, aggregates`. None when GROUP BY has no pipeline
    form (ROLLUP, GROUP BY ALL, ...)."""
    select = stage.select
    if any(value for key, value in group.args.items() if key != "expressions"):
        return None

    dims: list[t.Any] = []
    dim_columns: list[dict[str, t.Any]] = []
    for expr in group.expressions:
        if g.is_plain_column(expr):
            dims.append(g.column_name(expr))
            dim: dict[str, t.Any] = {"name": expr.name}
            if expr.table:
                dim["source"] = expr.table
            if expr.type:
                dim["type"] = str(expr.type)
            dim_columns.append(dim)
        elif isinstance(expr, exp.Alias) and g.alias_fits(expr):
            dims.append({"expression": g.text(expr.this), "alias": g.alias_name(expr)})
            dim_columns.append({"name": expr.alias})
        elif isinstance(expr, exp.Alias):
            dims.append({"expression": g.text(expr), "alias": None})
            dim_columns.append({"name": expr.alias})
        else:
            dims.append({"expression": g.text(expr), "alias": None})
            dim_columns.append({"name": _projected_name(select, expr, g)})

    def grouped(aggregates: list[dict[str, t.Any]]) -> dict[str, t.Any]:
        named = [
            {"name": a.get("alias") or a.get("expression") or a["function"]}
            for a in aggregates
        ]
        return {
            "type": "group_by",
            "dimensions": dims,
            "aggregates": aggregates,
            "_columns": dim_columns + named,
        }

    projection = list(select.expressions)
    if stage.get("expressions") is None:
        return [grouped([])]  # bare `group by k`: the projection is still *

    keys = group.expressions
    leading, rest = projection[: len(keys)], projection[len(keys) :]
    if (
        rest
        and len(leading) == len(keys)
        and all(_matches(e, k, g) for e, k in zip(leading, keys, strict=True))
    ):
        stage.take("expressions")
        return [grouped([_aggregate(expr, g) for expr in rest])]

    # A projection that is not `keys, aggregates`: `group by k`, then a select.
    columns = column_entries(projection, g)
    if columns is None:
        return None
    stage.take("expressions")
    return [grouped([]), select_transform(columns)]


def _dimension(dim: t.Any, r: t.Any) -> str:
    """A GROUP BY key: a name string or {"expression": ..., "alias": ...}."""
    if not isinstance(dim, dict):
        return str(r.name(dim, "a key to group by"))
    expression = dim.get("expression")
    if r.nothing(expression):
        text = r.name(dim.get("name"), "a key to group by")
    else:
        text = r.text(expression)
    alias = dim.get("alias")
    return str(text) if r.nothing(alias) else f"{text} as {r.alias(alias)}"


def _aggregate_text(aggregate: dict[str, t.Any], r: t.Any) -> str:
    """One aggregate block entry."""
    aggregate = r.node(aggregate, "an aggregate object")
    alias = aggregate.get("alias")
    expression = aggregate.get("expression")
    if not r.nothing(expression):
        text = r.text(expression)
    else:
        function = aggregate.get("function")
        function = "count" if function is None else function
        function = r.text(function, "the name of a function", needed=True)
        column = aggregate.get("column")
        column = "*" if r.nothing(column) else r.text(column)
        distinct = r.flag(aggregate.get("distinct"))
        if column.lower().startswith("distinct "):
            column, distinct = column[len("distinct ") :].strip(), True
        text = f"{function}({'distinct ' if distinct else ''}{r.name(column)})"
        if r.nothing(alias):
            alias = f"{function}_{column}" if column != "*" else None
    return str(text) if r.nothing(alias) else f"{text} as {r.alias(alias)}"


def _from_json(transform: dict[str, t.Any], r: t.Any) -> list[str]:
    given = transform.get("dimensions")
    dimensions = r.items(given)
    aggregates = [_aggregate_text(a, r) for a in r.items(transform.get("aggregates"))]
    if not dimensions:
        if aggregates:
            # The aggregates would be left out without a word.
            raise r.wrong(
                given,
                "the keys of a `group by` with aggregates",
                at=r.place(transform, "dimensions"),
            )
        return []
    keys = ", ".join(_dimension(dim, r) for dim in dimensions)
    if not aggregates:
        return [f"group by {keys}"]
    return [f"group by {keys} (", "  " + ",\n    ".join(aggregates), ")"]


GROUP_BY: Hooks = {
    "slot": "group",
    "json": "group_by",
    "print": _print,
    "to_json": _to_json,
    "from_json": _from_json,
}

# `spine by k (...)` is a `group by` whose keys are all marked. The JSON has
# them as `spine(k)` keys of a group_by transform, which reads back the same.
SPINE: Hooks = {
    "recognise": _all_spined,
    "print": _spine_print,
    "to_json": _to_json,
}
