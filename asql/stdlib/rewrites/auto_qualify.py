"""Expand `SELECT *` to `table.*` per table when a query joins."""

from __future__ import annotations

from sqlglot import exp

from asql.dialect.staging import folded, read_by
from asql.errors import ASQLCompilationError
from asql.stdlib.diagnostics.joins import STAR_COLUMN_NEEDS_TABLE


def _collect_joined_tables(expression: exp.Expr) -> list[exp.Identifier]:
    """The name each table of a query with joins is read by, as written
    (its alias, else its name), quoted as it was.

    Empty when a source is not a table (a subquery, an UNNEST). A `*`
    expanded to the tables alone would leave that source's columns out."""
    refs: list[exp.Identifier] = []
    if not isinstance(expression, exp.Select):
        return refs
    # Only this SELECT's own FROM/JOINs: a closed pipeline stage (CTE) is a
    # table to the SELECT reading it, not its joined tables.
    from_expr = expression.args.get("from_")
    sources = [from_expr.this] if from_expr else []
    sources += [join.this for join in expression.args.get("joins") or []]
    for source in sources:
        table = source.this if isinstance(source, exp.Alias) else source
        # (`from t explode xs as x` hangs the UNNEST on the table.)
        if not isinstance(table, exp.Table) or table.args.get("joins"):
            return []
        name = read_by(source)
        if name is None:
            return []
        refs.append(name)
    return refs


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
            # `except users.password_hash` and `* RENAME (users.a AS z)` live
            # on the Star; each entry moves to the table.* it names. An
            # unqualified name has no home here, nor has a REPLACE, whose
            # name (`AS a`) cannot say a table.
            star_args = expr.args if isinstance(expr, exp.Star) else {}
            excluded = list(star_args.get("except_") or [])
            renamed = list(star_args.get("rename") or [])
            names = [ref.name for ref in tables]

            def ref_of(column: exp.Column) -> exp.Identifier | None:
                # `T.a` is a column of `t`: every target folds both alike.
                table = column.args.get("table")
                for ref in tables:
                    if isinstance(table, exp.Identifier) and folded(table) == folded(
                        ref
                    ):
                        return ref
                return None

            for column in [*excluded, *(entry.this for entry in renamed)]:
                if ref_of(column) is None:
                    raise _needs_table(
                        column,
                        column.name,
                        f"is qualified with `{column.table}`, which is not "
                        "a table of this query"
                        if column.table
                        else "does not say which table it belongs to",
                        names,
                    )
            for entry in star_args.get("replace") or []:
                raise _needs_table(
                    entry,
                    entry.alias,
                    "is the name a REPLACE gives, which cannot say a table",
                    names,
                )
            # Replace first * with table.* for each table; each name keeps
            # the quotes it was written with.
            for ref in tables:
                own = [
                    exp.Column(this=c.this.copy()) for c in excluded if ref_of(c) is ref
                ]
                renames = [
                    exp.Alias(
                        this=exp.Column(this=entry.this.this.copy()),
                        alias=entry.args["alias"].copy(),
                    )
                    for entry in renamed
                    if ref_of(entry.this) is ref
                ]
                star = exp.Star(except_=own or None, rename=renames or None)
                new_expressions.append(
                    # The same node a written `t.*` parses to; a Column whose
                    # name is the identifier "*" gets aliased as a column later.
                    exp.Column(this=star, table=ref.copy())
                )
            star_replaced = True
        elif not is_star:
            new_expressions.append(expr)

    if star_replaced:
        select.set("expressions", new_expressions)


def _needs_table(
    node: exp.Expr, column: str, problem: str, refs: list[str]
) -> ASQLCompilationError:
    return ASQLCompilationError.from_code(
        STAR_COLUMN_NEEDS_TABLE,
        node=node,
        column=column,
        problem=problem,
        tables=", ".join(refs),
    )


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
