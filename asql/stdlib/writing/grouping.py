"""`group by`: the keys of a GROUP BY. Its projection is the `select` after."""

from __future__ import annotations

from sqlglot import exp

from asql.core.hooks import has_aggregates
from asql.core.pipeline import Step
from asql.core.steps import Stage
from asql.dialect.generator import no_spelling
from asql.stdlib.diagnostics import reverse as dx
from asql.stdlib.operands import Grouping

_GROUPING_SETS: dict[str, tuple[type[exp.Expr], str]] = {
    "rollup": (exp.Rollup, "GROUP BY ROLLUP"),
    "cube": (exp.Cube, "GROUP BY CUBE"),
    "grouping_sets": (exp.GroupingSets, "GROUP BY GROUPING SETS"),
}
_ONE_QUERY_PER_LEVEL = (
    "Write one query per grouping level and combine them with `union all`."
)


def group_by(stage: Stage, group: exp.Group) -> Grouping | list[Step]:
    """The keys; `GROUP BY ALL` is spelled out, and needs no step when it
    has none."""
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
        return Grouping(list(group.expressions))

    # GROUP BY ALL: every projection that is not an aggregate is a key.
    keys: list[exp.Expr] = []
    for projection in stage.select.expressions:
        value = projection.unalias()
        if value.is_star or value.find(exp.Window):
            raise no_spelling(
                "GROUP BY ALL over `*` or a window function",
                "List the grouping columns.",
                dx.SQL_ALL_SHORTHAND,
                value,
            )
        if not has_aggregates(value):
            keys.append(value)
    return Grouping(keys) if keys else []
