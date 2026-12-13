"""Sugar steps: `sample` and `pivot` / `unpivot`."""

from __future__ import annotations

import typing as t

from sqlglot import exp

from asql.core.steps import Stage
from asql.functions import SAMPLE_META
from asql.stdlib.rewrites.pivot_group_by import PIVOTED
from asql.stdlib.writing import entry_name

Hooks = dict[str, t.Any]


# -- sample -----------------------------------------------------------------------


def _percent(sample: exp.TableSample) -> str | None:
    """`sample 10%` is the only table sample the pipeline spells.

    It reads back as BERNOULLI, so a sample with another method, or with
    none (the engine's default, SYSTEM on some), keeps its SQL text.
    """
    percent = sample.args.get("percent")
    method = sample.args.get("method")
    if (
        any(v for k, v in sample.args.items() if k not in ("percent", "method"))
        or not isinstance(percent, exp.Literal)
        or not percent.is_number
        or not method
        or str(method).upper() != "BERNOULLI"
    ):
        return None
    return f"{percent.this}%"


def _sampled(stage: Stage, node: exp.Expr) -> tuple[str, exp.Expr | None] | None:
    """(size, the `per` column) of the `sample` step `node` is part of.

    `sample N` is an ORDER BY RANDOM() LIMIT N and `sample N per col` a
    QUALIFY; the parser notes on the SELECT which it wrote, and the shape
    is checked to still be that.
    """
    if isinstance(node, exp.TableSample):
        percent = _percent(node)
        return None if percent is None else (percent, None)
    noted = stage.select.meta.get(SAMPLE_META)
    if not noted:
        return None
    size = str(noted.get("size"))
    per = noted.get("per")
    count = exp.Literal.number(size)
    if isinstance(node, exp.Qualify):
        condition = node.this
        if (
            per is not None
            and isinstance(condition, exp.LTE)
            and isinstance(condition.this, exp.Window)
            and isinstance(condition.this.this, exp.RowNumber)
            and condition.expression == count
        ):
            return size, per
        return None
    limit = stage.get("limit")
    if (
        per is None
        and isinstance(node, exp.Order)
        and [type(o.this) for o in node.expressions] == [exp.Rand]
        and limit is not None
        and limit.expression == count
    ):
        return size, None
    return None


def _is_sample(stage: Stage, node: exp.Expr) -> bool:
    return _sampled(stage, node) is not None


def _sample_print(stage: Stage, node: exp.Expr, w: t.Any) -> str:
    size, per = t.cast("tuple[str, exp.Expr | None]", _sampled(stage, node))
    if isinstance(node, exp.Order):
        stage.take("limit")
    return f"sample {size} per {w.sql(per)}" if per is not None else f"sample {size}"


def _sample_json(stage: Stage, node: exp.Expr, g: t.Any) -> dict[str, t.Any]:
    size, per = t.cast("tuple[str, exp.Expr | None]", _sampled(stage, node))
    if isinstance(node, exp.Order):
        stage.take("limit")
    transform: dict[str, t.Any] = {"type": "sample", "size": size}
    if per is not None:
        transform["per"] = g.name_or_text(per)
    return transform


def _sample_text(transform: dict[str, t.Any], r: t.Any) -> str:
    size = transform.get("size")
    size = r.text(100 if size is None else size, "a number of rows", needed=True)
    per = transform.get("per")
    return f"sample {size}" if r.nothing(per) else f"sample {size} per {r.name(per)}"


SAMPLE: Hooks = {
    "slot": ("sample", "order", "qualify"),
    "recognise": _is_sample,
    "json": "sample",
    "print": _sample_print,
    "to_json": _sample_json,
    "from_json": _sample_text,
}


# -- pivot / unpivot --------------------------------------------------------------


class _Pivot(t.NamedTuple):
    """A pivot read back as steps. `source` is what the steps read; `keys`
    are the columns of the `group by` that follows a pivot."""

    source: exp.Expr
    unpivot: bool
    # pivot: the aggregate, the pivoted column, its values
    aggregate: exp.Expr | None = None
    column: exp.Expr | None = None
    values: tuple[exp.Expr, ...] = ()
    keys: tuple[exp.Column, ...] = ()
    # unpivot: the columns, the name column, the value column
    columns: tuple[exp.Expr, ...] = ()
    name: exp.Identifier | None = None
    value: exp.Identifier | None = None


def _bare(column: exp.Expr) -> bool:
    return (
        isinstance(column, exp.Column)
        and isinstance(column.this, exp.Identifier)
        and not column.args.get("db")
        and not column.args.get("catalog")
    )


def _pivoted(stage: Stage, pivot: exp.Pivot) -> _Pivot | None:
    """`pivot agg by col values (...) [group by k]`, or `unpivot a, b into
    name, value`, out of a pivoted FROM source.

    With keys the parser wrote `(SELECT k, <pivot columns> FROM t)
    PIVOT(...)`; `unpivot` and a pivot without keys sit on the table.
    """
    source = stage.source
    if not isinstance(source, (exp.Table, exp.Subquery)):
        return None
    if len(source.args.get("pivots") or []) != 1:
        return None
    fields = pivot.args.get("fields") or []
    if (
        any(
            value
            for key, value in pivot.args.items()
            if key not in ("expressions", "fields", "unpivot")
        )
        or len(pivot.expressions) != 1
        or len(fields) != 1
    ):
        return None
    field = fields[0]

    if isinstance(source, exp.Table):
        below: exp.Expr = source
        keys: tuple[exp.Column, ...] = ()
    else:
        inner = source.this
        if source.alias:
            return None
        below = inner.args["from_"].this if inner.args.get("from_") else source
        if (
            not isinstance(inner, exp.Select)
            or set(inner.args) - {"expressions", "from_"}
            or not all(_bare(c) for c in inner.expressions)
        ):
            # `from (query) pivot ...`: the query is what is pivoted.
            below = source.copy()
            below.set("pivots", None)
            inner = exp.Select()
        elif isinstance(below, exp.Subquery) and below.alias == PIVOTED:
            # `from (query) pivot ... group by k`: the query, as written.
            below = below.copy()
            below.set("alias", None)
        elif not isinstance(below, exp.Table):
            return None
        read = {
            column.name
            for node in (*pivot.expressions, *fields)
            for column in node.find_all(exp.Column)
        }
        keys = tuple(c for c in inner.expressions if c.name not in read)
        if not keys and below is not source and inner.expressions:
            return None

    if pivot.args.get("unpivot"):
        # UNPIVOT(value FOR name IN (c1, c2))
        value = pivot.expressions[0]
        if not (
            isinstance(value, exp.Identifier)
            and isinstance(field, exp.In)
            and isinstance(field.this, exp.Identifier)
            and all(_bare(c) for c in field.expressions)
        ):
            return None
        return _Pivot(
            below,
            True,
            keys=keys,
            columns=tuple(field.expressions),
            name=field.this,
            value=value,
        )
    aggregate = pivot.expressions[0]
    if isinstance(aggregate, exp.Alias):
        aggregate = aggregate.this  # the parser's auto alias
    if isinstance(field, exp.In):
        if set(field.args) - {"this", "expressions"}:
            return None
        column, values = field.this, tuple(field.expressions)
    else:
        column, values = field, ()
    if not _bare(column):
        return None
    return _Pivot(below, False, aggregate, column, values, keys)


def _is_pivot(stage: Stage, pivot: exp.Pivot) -> bool:
    return _pivoted(stage, pivot) is not None


def _pivot_print(stage: Stage, pivot: exp.Pivot, w: t.Any) -> list[str]:
    found = t.cast(_Pivot, _pivoted(stage, pivot))
    stage.source = found.source
    if found.unpivot:
        columns = ", ".join(w.sql(c) for c in found.columns)
        written = [f"unpivot {columns} into {w.sql(found.name)}, {w.sql(found.value)}"]
    else:
        line = f"pivot {w.sql(found.aggregate)} by {w.sql(found.column)}"
        if found.values:
            line += f" values ({', '.join(w.sql(v) for v in found.values)})"
        written = [line]
    if found.keys:
        written.append(f"group by {', '.join(w.sql(key) for key in found.keys)}")
    return written


def _pivot_json(
    stage: Stage, pivot: exp.Pivot, g: t.Any
) -> list[dict[str, t.Any]] | None:
    found = t.cast(_Pivot, _pivoted(stage, pivot))
    named = (*found.keys, *found.columns, *([found.column] if found.column else []))
    if not all(g.is_plain_column(column) for column in named):
        return None  # a name no name slot can hold
    transform: dict[str, t.Any]
    if found.unpivot:
        name, value = (
            t.cast(exp.Identifier, found.name),
            t.cast(exp.Identifier, found.value),
        )
        transform = {
            "type": "unpivot",
            "columns": [g.column_name(c) for c in found.columns],
            "name": g.name_part(name) or name.name,
            "value": g.name_part(value) or value.name,
        }
    else:
        transform = {
            "type": "pivot",
            "aggregate": g.text(found.aggregate),
            "column": g.column_name(found.column),
            "values": [g.expression(v) for v in found.values],
        }
    stage.source = found.source
    if not found.keys:
        return [transform]
    keys = [g.column_name(key) for key in found.keys]
    return [transform, {"type": "group_by", "dimensions": keys, "aggregates": []}]


def _pivot_text(transform: dict[str, t.Any], r: t.Any) -> str:
    aggregate = r.text(transform.get("aggregate"), "an aggregate", needed=True)
    column = r.name(transform.get("column"), "the column to pivot by")
    line = f"pivot {aggregate} by {column}"
    values = r.items(transform.get("values"))
    if values:
        line += f" values ({', '.join(r.expression(v, 'a value') for v in values)})"
    return line


def _unpivot_text(transform: dict[str, t.Any], r: t.Any) -> str:
    given = transform.get("columns")
    columns = [r.name(entry_name(c), "a column") for c in r.items(given)]
    if not columns:
        raise r.wrong(given, "the columns to unpivot", at=r.place(transform, "columns"))
    name, value = transform.get("name"), transform.get("value")
    name = r.alias("name" if name is None else name, "a name")
    value = r.alias("value" if value is None else value, "a name")
    return f"unpivot {', '.join(columns)} into {name}, {value}"


def _pivot_step(kind: str, from_json: t.Callable[..., str]) -> Hooks:
    # One node holds either; each step finds and writes what is there.
    return {
        "slot": "pivots",
        "recognise": _is_pivot,
        "json": kind,
        "print": _pivot_print,
        "to_json": _pivot_json,
        "from_json": from_json,
    }


PIVOT = _pivot_step("pivot", _pivot_text)
UNPIVOT = _pivot_step("unpivot", _unpivot_text)
