"""List comprehensions: `[x * 2 for x in arr if x > 0]`.

The parse stage expands it to `ARRAY(SELECT x * 2 FROM UNNEST(arr) AS x WHERE
x > 0)` and keeps the written comprehension in meta. No one spelling runs
everywhere, so the compile stage picks the target's own:

- DuckDB has the syntax natively.
- PostgreSQL and BigQuery take the array subquery.
- Snowflake, Spark, Databricks, Trino, Presto, Athena and ClickHouse have
  `TRANSFORM(FILTER(arr, x -> x > 0), x -> x * 2)` (ClickHouse as
  `arrayMap`/`arrayFilter`).
- Any other target is an error.
"""

from __future__ import annotations

from sqlglot import exp

from asql.errors import ASQLDialectError
from asql.functions import COMPREHENSION_META

# Targets with array functions that take a lambda.
_LAMBDA_TARGETS = frozenset(
    {"snowflake", "spark", "databricks", "trino", "presto", "athena", "clickhouse"}
)
# Targets where ARRAY(SELECT ... FROM UNNEST(arr) AS x) is valid as expanded
# (`dialect` is sqlglot's generic SQL).
_SUBQUERY_TARGETS = frozenset({"postgres", "dialect", ""})
_OFFSET = "__asql_offset"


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


def compile_comprehensions(ast: exp.Expr, target: str) -> exp.Expr:
    """Spell every expanded comprehension the way `target` can run it.

    Built from the expanded tree, not the written comprehension in meta, so
    whatever earlier passes rewrote inside it is kept.
    """
    # Innermost first: an outer comprehension is rebuilt around its inner ones.
    for node in reversed(list(ast.find_all(exp.Array))):
        written = node.meta.get(COMPREHENSION_META)
        if written is None:
            continue
        select = node.expressions[0]
        unnest = select.args["from_"].this
        variable = unnest.args["alias"].this
        element = select.expressions[0]
        iterator = unnest.expressions[0]
        where = select.args.get("where")
        condition = where.this if where else None

        if target == "duckdb":
            node.set(
                "expressions",
                [
                    exp.Comprehension(
                        this=element,
                        expression=written.expression.copy(),
                        iterator=iterator,
                        condition=condition,
                    )
                ],
            )
        elif target in _LAMBDA_TARGETS:
            node.replace(_with_lambdas(element, variable, iterator, condition))
        elif target == "bigquery":
            # BigQuery names the element with a column alias, and promises the
            # array's order only when asked for it.
            unnest.set("alias", exp.TableAlias(columns=[variable]))
            unnest.set("offset", exp.to_identifier(_OFFSET))
            select.set("order", exp.Order(expressions=[exp.column(_OFFSET)]))
        elif target not in _SUBQUERY_TARGETS:
            raise ASQLDialectError(
                f"{target} cannot express the list comprehension "
                f"`[{written.sql('duckdb')}]`: it has neither array functions "
                "that take a lambda nor an array subquery over UNNEST. Unnest "
                "the array into rows in a query of its own and aggregate them "
                "back, or compute the list before loading."
            )
    return ast


def _with_lambdas(
    element: exp.Expr,
    variable: exp.Identifier,
    iterator: exp.Expr,
    condition: exp.Expr | None,
) -> exp.Expr:
    """`TRANSFORM(FILTER(iterator, x -> condition), x -> element)`."""
    result = iterator
    if condition is not None:
        result = exp.ArrayFilter(
            this=result,
            expression=exp.Lambda(this=condition, expressions=[variable.copy()]),
        )
    identity = (
        isinstance(element, exp.Column)
        and not element.table
        and element.name == variable.name
    )
    if not identity:
        result = exp.Transform(
            this=result,
            expression=exp.Lambda(this=element, expressions=[variable.copy()]),
        )
    return result
