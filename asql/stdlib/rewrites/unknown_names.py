"""With a schema, a table or column it does not have is reported.

Only where that is certain. A table is reported when the schema lacks it
and has one of nearly that name; a schema need not list every table. A
column is reported in a SELECT whose sources are all tables whose columns
the schema lists, when no source has it and the SELECT gives nothing that
name. Everything else (a CTE, a subquery, a pivot, an unnested list, a
correlated subquery, a lambda) is left to the database.
"""

from __future__ import annotations

import difflib
import typing as t

from sqlglot import exp
from sqlglot.errors import OptimizeError
from sqlglot.optimizer.scope import Scope, traverse_scope

from asql.errors import ASQLCompilationError
from asql.stdlib.diagnostics.names import UNKNOWN_COLUMN, UNKNOWN_TABLE

if t.TYPE_CHECKING:
    from asql.schema import Schema, Table


def _nearest(name: str, names: t.Iterable[str]) -> str | None:
    found = difflib.get_close_matches(name.lower(), list(names), 1, 0.8)
    return found[0] if found else None


def _own_names(select: exp.Select) -> set[str]:
    """The names `select` gives itself: its aliases (ASQL reads one in the
    clauses beside it), its named windows."""
    named = [*select.expressions, *(select.args.get("windows") or ())]
    group = select.args.get("group")
    named += group.expressions if group else []
    return {item.alias.lower() for item in named if item.alias}


def _tables_read(
    select: exp.Select, scope: Scope, schema: Schema
) -> dict[str, Table] | None:
    """The schema's table for each source of `scope`, by the name columns
    are qualified with; None when a source is anything else."""
    if scope.is_subquery or scope.is_udtf:
        return None
    read: dict[str, Table] = {}
    for name, source in scope.sources.items():
        # `from t as s (a, b)` renames the columns; a pivot makes its own.
        if (
            not isinstance(source, exp.Table)
            or source.db
            or source.args.get("pivots")
            or source.alias_column_names
        ):
            return None
        table = schema.get_table(source.name)
        if table is None or not table.columns:
            return None
        read[name.lower()] = table
    return read or None


def check_names(ast: exp.Expr, schema: Schema | None) -> None:
    """Raise for the first table or column of `ast` that `schema` shows is
    not there."""
    if schema is None or not getattr(schema, "tables", None):
        return
    try:
        scopes = traverse_scope(ast)
    except OptimizeError:
        return
    for scope in scopes:
        for source in scope.sources.values():
            if (
                isinstance(source, exp.Table)
                and isinstance(source.this, exp.Identifier)
                and not source.db
                and not schema.has_table(source.name)
                and (nearest := _nearest(source.name, schema.tables))
            ):
                raise ASQLCompilationError.from_code(
                    UNKNOWN_TABLE, node=source, table=source.name, nearest=nearest
                )
        select = scope.expression
        read = (
            _tables_read(select, scope, schema)
            if isinstance(select, exp.Select)
            else None
        )
        if read is None or not isinstance(select, exp.Select):
            continue
        own = _own_names(select)
        for column in scope.columns:
            if (
                not isinstance(column.this, exp.Identifier)
                # Of a subquery: sqlglot lists what it could not place there.
                or column.find_ancestor(exp.Select, exp.Lambda) is not select
                # `count(distinct orders)`: the table, as a row.
                or column.name.lower() in read
            ):
                continue
            # `orders.user.name`: the column `user` of `orders`, and a field.
            qualifier: str | None = column.table or None
            name = column.name
            if len(column.parts) > 2 and column.parts[-3].name.lower() in read:
                qualifier, name = column.parts[-3].name, column.parts[-2].name
            if qualifier is None:
                if name.lower() in own:
                    continue
                among = list(read.values())
            elif qualifier.lower() in read:
                among = [read[qualifier.lower()]]
            else:
                # `user.name`: neither a table read here nor a column (a
                # struct) of one. A longer name may be schema-qualified.
                if len(column.parts) > 2 or any(
                    table.has_column(qualifier) for table in read.values()
                ):
                    continue
                among, name = [], qualifier
            if any(table.has_column(name) for table in among):
                continue
            nearest = _nearest(name, [c for table in among for c in table.columns])
            if not among:
                near = _nearest(name, read) or next(
                    (n for n in read if schema._find_table_by_name(name) == n), None
                )
                nearest = f"{near}.{column.name}" if near else None
            tables = " or ".join(f"`{table.name}`" for table in among or read.values())
            raise ASQLCompilationError.from_code(
                UNKNOWN_COLUMN,
                node=column,
                column=name,
                tables=tables if among else f"{tables}, nor a table read here",
                remedy=f"Write `{nearest}`."
                if nearest
                else f"Write a column {tables} has; for a column of another "
                "table, join that table and qualify the column with it.",
            )
