"""List comprehensions: `[x * 2 for x in arr if x > 0]`.

DuckDB has the syntax natively. Everywhere else it is
`ARRAY(SELECT x * 2 FROM UNNEST(arr) AS x WHERE x > 0)`, so the parse stage
expands to that portable form and keeps the written comprehension in meta;
the compile stage restores it when the target is DuckDB.
"""

from __future__ import annotations

from sqlglot import exp

from asql.functions import COMPREHENSION_META


def comprehension_to_array_select(comp: exp.Comprehension) -> exp.Array:
    """`[expr for var in iterator if condition]` as ARRAY(SELECT ...)."""
    var = comp.expression
    var_name = var.name if hasattr(var, "name") else str(var)
    unnest = exp.Unnest(
        expressions=[comp.args.get("iterator")],
        alias=exp.TableAlias(this=exp.to_identifier(var_name)),
    )
    select = exp.Select(expressions=[comp.this], from_=exp.From(this=unnest))
    condition = comp.args.get("condition")
    if condition:
        select.set("where", exp.Where(this=condition))
    return exp.Array(expressions=[select])


def expand_comprehensions(stmt: exp.Expr) -> exp.Expr:
    """Rewrite every comprehension to the portable ARRAY(SELECT ...) form."""
    for node in stmt.walk():
        if isinstance(node, exp.Array):
            exprs = node.expressions
            if exprs and isinstance(exprs[0], exp.Comprehension):
                comp = exprs[0]
                node.meta[COMPREHENSION_META] = comp.copy()
                node.set("expressions", comprehension_to_array_select(comp).expressions)
    return stmt


def restore_comprehensions(ast: exp.Expr) -> exp.Expr:
    """Put the written comprehension back, for a target that has the syntax."""
    for node in list(ast.find_all(exp.Array)):
        comprehension = node.meta.get(COMPREHENSION_META)
        if comprehension is not None:
            node.set("expressions", [comprehension.copy()])
    return ast
