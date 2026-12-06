"""Compiler transforms for ASQL column operators (except/rename/replace).

These operators parse into BigQuery/Snowflake-style star modifiers like:
    SELECT * EXCEPT(col), expr AS col

Some dialects do not support this syntax. When a schema is provided, we can
expand `*` into an explicit column list instead.
"""

from __future__ import annotations

from sqlglot import exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.optimizer.qualify_columns import qualify_columns

from asql.config import CompileSettings
from asql.dialect_features import supports_column_exclude
from asql.errors import ASQLDialectError
from asql.stdlib.diagnostics.targets import TARGET_STAR_NEEDS_SCHEMA
from asql.stdlib.targets.sqlglot_schema_adapter import to_sqlglot_schema


def _one_exclusion_per_column(stmt: exp.Expr, dialect: str) -> None:
    """Keep one entry of a star's EXCLUDE per column, as `dialect` names
    columns: the parser kept `"A"` and `a` apart, which are one column on
    DuckDB (which ignores case, quoted or not) and on Snowflake (which
    raises an unquoted name), and two on PostgreSQL. A list naming one
    column twice is an error on the targets that have EXCLUDE."""
    try:
        normalize = Dialect.get_or_raise(dialect).normalize_identifier
    except ValueError:
        return  # a target sqlglot does not know: its names are not ours to fold

    def key(column: exp.Expr) -> tuple[str, str]:
        if not isinstance(column, exp.Column):
            return ("", column.sql())
        table = column.args.get("table")
        return (
            normalize(table.copy()).name if isinstance(table, exp.Identifier) else "",
            normalize(column.this.copy()).name,
        )

    for star in stmt.find_all(exp.Star):
        excluded = star.args.get("except_")
        if not excluded:
            continue
        seen: set[tuple[str, str]] = set()
        kept = []
        for column in excluded:
            if key(column) not in seen:
                seen.add(key(column))
                kept.append(column)
        if len(kept) < len(excluded):
            star.set("except_", kept)


def transform_column_operators_for_dialect(
    stmt: exp.Expr,
    dialect: str | None,
    settings: CompileSettings,
) -> exp.Expr:
    """Rewrite star column operators into explicit columns for unsupported dialects.

    This uses SQLGlot's schema-aware star expansion (`qualify_columns(..., expand_stars=True)`),
    which already understands `Star(except_=...)`.
    """
    if dialect:
        _one_exclusion_per_column(stmt, dialect)
    if not dialect or supports_column_exclude(dialect):
        return stmt
    modified = any(
        star.args.get(modifier)
        for star in stmt.find_all(exp.Star)
        for modifier in ("except_", "rename", "replace")
    )
    if not modified:
        return stmt

    schema = settings.schema
    if not schema:
        raise ASQLDialectError.from_code(TARGET_STAR_NEEDS_SCHEMA, target=dialect)

    sqlglot_schema = to_sqlglot_schema(schema, dialect=dialect)
    if not sqlglot_schema:
        return stmt

    # NOTE: qualify_columns also performs column qualification; we allow partial qualification
    # to reduce the amount of rewriting. We only rely on the star expansion behavior here.
    expanded = qualify_columns(
        stmt,
        schema=sqlglot_schema,
        expand_alias_refs=False,
        expand_stars=True,
        allow_partial_qualification=True,
        dialect=dialect,
    )
    _quote_tables_as_written(expanded)
    return expanded


def _quote_tables_as_written(stmt: exp.Expr) -> None:
    """The columns a star expanded to name their table by its name as a
    string; where the query wrote that name quoted (`FROM t AS "Foo"`),
    the column says it quoted too, or it names another table."""
    for select in stmt.find_all(exp.Select):
        quoted: dict[str, exp.Identifier] = {}
        sources = [select.args.get("from_"), *(select.args.get("joins") or [])]
        for source in sources:
            if source is None:
                continue
            relation = source.this
            alias = relation.args.get("alias")
            name = alias.this if isinstance(alias, exp.TableAlias) else alias
            if not isinstance(name, exp.Identifier) and isinstance(relation, exp.Table):
                name = relation.this
            if isinstance(name, exp.Identifier) and name.quoted:
                quoted[name.name] = name
        if not quoted:
            continue
        for column in select.expressions:
            for part in column.find_all(exp.Column):
                table = part.args.get("table")
                if (
                    isinstance(table, exp.Identifier)
                    and not table.quoted
                    and table.name in quoted
                ):
                    part.set("table", quoted[table.name].copy())
