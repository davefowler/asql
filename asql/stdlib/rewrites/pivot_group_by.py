"""`pivot ... group by k` — group the pivot by the key columns.

A table-level PIVOT groups by every column it does not consume, so a trailing
GROUP BY cannot be emitted (it would not even be valid SQL). The keys are instead
selected into a subquery next to the pivot's own columns, which makes the pivot's
implicit grouping land exactly on them:

    SELECT * FROM (SELECT customer_id, status, amount FROM orders) PIVOT(...)
"""

from __future__ import annotations

from sqlglot import exp

from asql.core.provenance import absorb
from asql.errors import ASQLCompilationError
from asql.stdlib.diagnostics.grouping import (
    PIVOT_GROUP_KEY_NOT_COLUMN,
    PIVOT_GROUP_WITH_AGGREGATES,
)

# The name a parenthesized pivot source gets under the key subquery.
PIVOTED = "_pivoted"


def apply_pivot_group_by(stmt: exp.Expr) -> exp.Expr:
    """Fold a trailing GROUP BY on a pivoted source into the pivot's source."""
    for select in list(stmt.find_all(exp.Select)):
        group = select.args.get("group")
        from_ = select.args.get("from_")
        if group is None or from_ is None:
            continue
        # A table, or a parenthesized query: `from (from a & b ...) pivot ...`.
        table = from_.this
        if not isinstance(table, (exp.Table, exp.Subquery)):
            continue
        pivots = table.args.get("pivots") or []
        if not pivots or any(p.args.get("unpivot") for p in pivots):
            continue

        keys = group.expressions
        if not all(isinstance(k, exp.Column) for k in keys):
            raise ASQLCompilationError.from_code(
                PIVOT_GROUP_KEY_NOT_COLUMN,
                node=group,
                keys=", ".join(k.sql() for k in keys),
            )
        if [type(e) for e in select.expressions] != [exp.Star]:
            raise ASQLCompilationError.from_code(
                PIVOT_GROUP_WITH_AGGREGATES, node=group
            )

        needed: dict[str, exp.Column] = {}
        for column in keys:
            needed.setdefault(column.name, exp.Column(this=column.this.copy()))
        for pivot in pivots:
            for node in [*pivot.expressions, *pivot.args.get("fields", [])]:
                for column in node.find_all(exp.Column):
                    needed.setdefault(column.name, exp.Column(this=column.this.copy()))

        source = table.copy()
        source.set("pivots", None)
        if isinstance(source, exp.Subquery) and not source.alias:
            source.set("alias", exp.TableAlias(this=exp.to_identifier(PIVOTED)))
        inner = exp.select(*needed.values()).from_(source)
        pivoted = exp.Subquery(this=inner, pivots=[p.copy() for p in pivots])
        # The `group by` step is now part of the pivot.
        absorb(pivoted.args["pivots"][0], group)
        table.replace(pivoted)
        select.set("group", None)
    return stmt
