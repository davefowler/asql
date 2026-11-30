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
        # expression. Any other column name mentioned in the SELECT counts.
        referenced = {
            column.name
            for expression in select.expressions
            for column in expression.find_all(exp.Column)
        }
        new_exprs = []
        for group_expr in group.expressions:
            if isinstance(group_expr, exp.Alias):
                alias_name = group_expr.alias
                if alias_name in referenced:
                    new_exprs.append(group_expr.this.copy())
                else:
                    # Convert to alias reference: GROUP BY cohort
                    new_exprs.append(exp.Column(this=exp.to_identifier(alias_name)))
            else:
                new_exprs.append(group_expr)

        group.set("expressions", new_exprs)

    return ast
