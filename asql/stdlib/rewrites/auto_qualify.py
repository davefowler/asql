"""Expand `SELECT *` to `table.*` per table when a query joins."""

from __future__ import annotations

from sqlglot import exp

from asql.errors import ASQLCompilationError
from asql.stdlib.diagnostics.joins import STAR_COLUMN_NEEDS_TABLE


def _collect_joined_tables(expression: exp.Expr) -> list[tuple[str, str | None]]:
    """
    Collect all table names and aliases from a query with joins.

    Returns list of (table_name, alias) tuples.
    """
    tables: list[tuple[str, str | None]] = []

    if isinstance(expression, exp.Select):
        # Only this SELECT's own FROM/JOINs: a closed pipeline stage (CTE) is a
        # table to the SELECT reading it, not its joined tables.
        # Get the FROM table
        from_expr = expression.args.get("from_")
        if from_expr:
            from_table = from_expr.this
            if isinstance(from_table, exp.Table):
                tables.append((from_table.name, from_table.alias))
            elif isinstance(from_table, exp.Alias):
                if isinstance(from_table.this, exp.Table):
                    tables.append((from_table.this.name, from_table.alias))

        # Get all joined tables
        for join in expression.args.get("joins") or []:
            join_table = join.this
            if isinstance(join_table, exp.Table):
                tables.append((join_table.name, join_table.alias))
            elif isinstance(join_table, exp.Alias):
                if isinstance(join_table.this, exp.Table):
                    tables.append((join_table.this.name, join_table.alias))

    return tables


def _has_joins(expression: exp.Expr) -> bool:
    """Check if a SELECT query has any joins."""
    if isinstance(expression, exp.Select):
        return bool(expression.args.get("joins"))
    return False


def _expand_select_star_with_qualification(select: exp.Select) -> None:
    """
    Expand SELECT * to table-qualified columns when joins are present.

    For queries like:
        SELECT * FROM users JOIN orders

    Expands to:
        SELECT users.*, orders.*

    This allows columns to be referenced as table.column, avoiding conflicts.
    """
    if not _has_joins(select):
        return

    tables = _collect_joined_tables(select)
    if len(tables) < 2:
        return

    # Find SELECT * expressions
    select_expressions = select.expressions
    has_star = False

    for expr in select_expressions:
        if (
            isinstance(expr, exp.Star)
            or isinstance(expr, exp.Column)
            and expr.name == "*"
            and not expr.table
        ):
            has_star = True
            break

    if not has_star:
        return

    # Replace SELECT * with table.* for each table
    new_expressions: list[exp.Expr] = []
    star_replaced = False

    for expr in select_expressions:
        is_star = isinstance(expr, exp.Star) or (
            isinstance(expr, exp.Column) and expr.name == "*" and not expr.table
        )

        if is_star and not star_replaced:
            # `except users.password_hash` lives on the Star; each entry moves
            # to the table.* it names. An unqualified name has no home here.
            excluded = (
                (expr.args.get("except_") or []) if isinstance(expr, exp.Star) else []
            )
            refs = [alias if alias else table_name for table_name, alias in tables]
            # `* REPLACE (a + 1 AS a)` and `* RENAME (a AS z)` name a column
            # with no table: there is no one star to keep them on.
            modified = [
                exp.column(entry.alias if kind == "replace" else entry.this.name)
                for kind in ("replace", "rename")
                for entry in (expr.args.get(kind) or [])
                if isinstance(expr, exp.Star)
            ]
            for column in [*excluded, *modified]:
                if not column.table or column.table not in refs:
                    raise ASQLCompilationError.from_code(
                        STAR_COLUMN_NEEDS_TABLE,
                        node=column,
                        column=column.name,
                        problem=(
                            f"is qualified with `{column.table}`, which is not "
                            "a table of this query"
                            if column.table
                            else "does not say which table it belongs to"
                        ),
                        tables=", ".join(refs),
                    )
            # Replace first * with table.* for each table
            for table_ref in refs:
                own = [exp.column(c.name) for c in excluded if c.table == table_ref]
                star = exp.Star(except_=own) if own else exp.Star()
                new_expressions.append(
                    # The same node a written `t.*` parses to; a Column whose
                    # name is the identifier "*" gets aliased as a column later.
                    exp.Column(this=star, table=exp.to_identifier(table_ref))
                )
            star_replaced = True
        elif not is_star:
            new_expressions.append(expr)

    if star_replaced:
        select.set("expressions", new_expressions)


def auto_qualify_columns(expression: exp.Expr) -> exp.Expr:
    """
    Expand a bare `*` to one `table.*` per table in every SELECT that joins.

    Example:
        SELECT * FROM users JOIN orders
    becomes:
        SELECT users.*, orders.* FROM users JOIN orders

    Column references are left as written; only the star is expanded.
    """
    for select in list(expression.find_all(exp.Select)):
        _expand_select_star_with_qualification(select)

    return expression
