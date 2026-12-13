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

from asql.core.settings import CompileSettings
from asql.dialect import staging
from asql.dialect.staging import CARRIED_HELPERS, read_by
from asql.dialect_features import supports_column_exclude
from asql.errors import ASQLDialectError
from asql.stdlib.diagnostics.targets import (
    TARGET_ORDER_KEY_NEEDS_SCHEMA,
    TARGET_STAR_NEEDS_SCHEMA,
)
from asql.stdlib.targets.sqlglot_schema_adapter import to_sqlglot_schema

COLUMN_OPERATORS_REQUIRE = "Column operators ('except', 'rename', 'replace') require"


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
    if not schema and _list_known_columns(stmt, dialect):
        return stmt
    if not schema:
        # A `*` the compiler wrote, less the column a stage is sorted by.
        keys = next(
            (
                star.meta[CARRIED_HELPERS]
                for star in stmt.find_all(exp.Star)
                if star.meta.get(CARRIED_HELPERS)
            ),
            None,
        )
        if keys is not None and not any(
            star.args.get(modifier)
            for star in stmt.find_all(exp.Star)
            for modifier in ("except_", "rename", "replace")
            if not star.meta.get(CARRIED_HELPERS)
        ):
            raise ASQLDialectError.from_code(
                TARGET_ORDER_KEY_NEEDS_SCHEMA, target=dialect, key=keys
            )
        raise ASQLDialectError.from_code(
            TARGET_STAR_NEEDS_SCHEMA, target=dialect, what=COLUMN_OPERATORS_REQUIRE
        )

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
            name = read_by(source.this)
            if name is not None and name.quoted:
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


def _list_known_columns(stmt: exp.Expr, dialect: str) -> bool:
    """Write each `* EXCLUDE (...)` of `stmt` as the columns it returns,
    when it reads a stage or a subquery whose columns the statement names
    (`WITH s AS (SELECT x, y, _o ...) SELECT * EXCLUDE (_o) FROM s`). All
    or nothing: False, and `stmt` as it was, when one cannot be.

    The columns are named as the stage wrote them, quoted where it quoted
    them, and the ones left out are the ones `dialect` reads the
    exclusion as naming (`foo` is `Foo` there, and not `"Foo"`)."""
    try:
        normalize = Dialect.get_or_raise(dialect).normalize_identifier
    except ValueError:
        return False

    def key(name: exp.Identifier) -> str:
        return str(normalize(name.copy()).name)

    listed: list[tuple[exp.Select, exp.Expr, list[exp.Expr]]] = []
    for star in stmt.find_all(exp.Star):
        if not any(star.args.get(each) for each in ("except_", "rename", "replace")):
            continue
        if star.args.get("rename") or star.args.get("replace"):
            return False
        projection = star.parent if isinstance(star.parent, exp.Column) else star
        select = projection.parent
        if not isinstance(select, exp.Select) or projection not in select.expressions:
            return False
        table = projection.args.get("table")
        relation = staging.relation_of(select, table.name if table else None)
        names = (
            staging.relation_identifiers(select, relation, key=key)
            if relation is not None
            else None
        )
        if names is None or len({key(name) for name in names}) != len(names):
            return False
        left_out = {
            key(each.this)
            for each in star.args["except_"]
            if isinstance(each.this, exp.Identifier)
        }
        listed.append(
            (
                select,
                projection,
                [
                    exp.Column(this=name, table=table.copy() if table else None)
                    for name in names
                    if key(name) not in left_out
                ],
            )
        )
    for select, star_projection, columns in listed:
        expressions: list[exp.Expr] = []
        for each in select.expressions:
            expressions.extend(columns if each is star_projection else [each])
        select.set("expressions", expressions)
    return bool(listed)
