"""Sugar steps: `sample` and `pivot` / `unpivot`."""

from __future__ import annotations

import typing as t

from sqlglot import exp

from asql.core.pipeline import Step
from asql.core.steps import Stage
from asql.functions import SAMPLE_META
from asql.stdlib.operands import Grouping, Pivoted, Sample, Unpivoted
from asql.stdlib.rewrites.pivot_group_by import PIVOTED

# -- sample -----------------------------------------------------------------------


def _percent(sample: exp.TableSample) -> Sample | None:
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
    return Sample(percent, percent=True)


def sample(stage: Stage, node: exp.Expr) -> Sample | None:
    """The `sample` step `node` is part of, if it is.

    `sample N` is an ORDER BY RANDOM() LIMIT N and `sample N per col` a
    QUALIFY; the parser notes on the SELECT which it wrote, and the shape
    is checked to still be that.
    """
    if isinstance(node, exp.TableSample):
        return _percent(node)
    noted = stage.select.meta.get(SAMPLE_META)
    if not noted:
        return None
    per = noted.get("per")
    count = exp.Literal.number(str(noted.get("size")))
    if isinstance(node, exp.Qualify):
        condition = node.this
        if (
            per is not None
            and isinstance(condition, exp.LTE)
            and isinstance(condition.this, exp.Window)
            and isinstance(condition.this.this, exp.RowNumber)
            and condition.expression == count
        ):
            return Sample(count, per=per)
        return None
    limit = stage.get("limit")
    if (
        per is None
        and isinstance(node, exp.Order)
        and [type(o.this) for o in node.expressions] == [exp.Rand]
        and limit is not None
        and limit.expression == count
    ):
        stage.take("limit")
        return Sample(count)
    return None


# -- pivot / unpivot --------------------------------------------------------------


def _bare(column: exp.Expr) -> bool:
    return (
        isinstance(column, exp.Column)
        and isinstance(column.this, exp.Identifier)
        and not column.args.get("db")
        and not column.args.get("catalog")
    )


def pivot_operands(pivot: exp.Expr) -> Pivoted | Unpivoted | None:
    """A PIVOT or UNPIVOT node as the operands of the step that writes it:
    `pivot agg by col values (...)`, `unpivot a, b into name, value`. None
    for one the steps have no words for."""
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
        return Unpivoted(list(field.expressions), field.this, value)
    aggregate = pivot.expressions[0]
    if isinstance(aggregate, exp.Alias):
        aggregate = aggregate.this  # the parser's auto alias
    if isinstance(field, exp.In):
        if set(field.args) - {"this", "expressions"}:
            return None
        column, values = field.this, list(field.expressions)
    else:
        column, values = field, None
    if not _bare(column):
        return None
    return Pivoted(aggregate, column, values)


def pivot(stage: Stage, pivot: exp.Pivot) -> list[Step] | None:
    """`pivot ... [group by k]` or `unpivot ...` out of a pivoted FROM
    source, which becomes what the steps read.

    With keys the parser wrote `(SELECT k, <pivot columns> FROM t)
    PIVOT(...)`; `unpivot` and a pivot without keys sit on the table.
    """
    source = stage.source
    if not isinstance(source, (exp.Table, exp.Subquery)):
        return None
    if len(source.args.get("pivots") or []) != 1:
        return None
    found = pivot_operands(pivot)
    if found is None:
        return None
    if isinstance(source, exp.Table):
        below: exp.Expr = source
        keys: list[exp.Expr] = []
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
            for node in (*pivot.expressions, *pivot.args["fields"])
            for column in node.find_all(exp.Column)
        }
        keys = [c for c in inner.expressions if c.name not in read]
        if not keys and below is not source and inner.expressions:
            return None
    stage.source = below
    keyword = "UNPIVOT" if isinstance(found, Unpivoted) else "PIVOT"
    steps = [stage.step(keyword, found)]
    if keys:
        steps.append(stage.step("GROUP BY", Grouping(t.cast("list[exp.Expr]", keys))))
    return steps
