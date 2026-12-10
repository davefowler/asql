"""GROUP BY keys written with an alias: `group by month(date) as cohort`."""

from __future__ import annotations

from sqlglot import exp


def strip_group_by_aliases(ast: exp.Expr) -> exp.Expr:
    """Convert GROUP BY aliases to alias references.

    ASQL allows: group by month(date) as cohort (count(*))
    SQL standard: GROUP BY cohort (reference the SELECT alias)

    This transform converts GROUP BY Alias(expr, name) to GROUP BY name,
    which is supported by all major SQL dialects.
    """
    for select in ast.find_all(exp.Select):
        group = select.args.get("group")
        if not group:
            continue

        # `coalesce(region, 'unknown') as region`: GROUP BY region would bind
        # to the input column on most engines, so such keys keep their
        # expression. Any column name the query reads from its input counts:
        # `& customers on orders.customer_id = customers.id` and then
        # `group by customers.id as customer_id` names an input column in
        # the join condition only. (`order by` and `having` may name the
        # alias itself, so they say nothing.)
        reading = [*select.expressions, *select.args.get("joins", [])]
        reading += [select.args[k] for k in ("from_", "where") if select.args.get(k)]
        referenced = {
            column.name for part in reading for column in part.find_all(exp.Column)
        }
        new_exprs = []
        for group_expr in group.expressions:
            if isinstance(group_expr, exp.Alias):
                alias_name = group_expr.alias
                if alias_name in referenced:
                    new_exprs.append(group_expr.this.copy())
                else:
                    # Convert to alias reference: GROUP BY cohort
                    new_exprs.append(exp.Column(this=group_expr.args["alias"].copy()))
            else:
                new_exprs.append(group_expr)

        group.set("expressions", new_exprs)

    return ast
