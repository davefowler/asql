"""Compiler transforms for ASQL column operators (except/rename/replace).

These operators parse into BigQuery/Snowflake-style star modifiers like:
    SELECT * EXCEPT(col), expr AS col

Some dialects do not support this syntax. When a schema is provided, we can
expand `*` into an explicit column list instead.
"""

from __future__ import annotations

from sqlglot import exp
from sqlglot.optimizer.qualify_columns import qualify_columns

from asql.config import CompileSettings
from asql.dialect.staging import CARRIED_HELPERS
from asql.dialect_features import supports_column_exclude
from asql.errors import ASQLDialectError
from asql.stdlib.diagnostics.targets import (
    TARGET_ORDER_KEY_NEEDS_SCHEMA,
    TARGET_STAR_NEEDS_SCHEMA,
)
from asql.stdlib.targets.sqlglot_schema_adapter import to_sqlglot_schema


def transform_column_operators_for_dialect(
    stmt: exp.Expr,
    dialect: str | None,
    settings: CompileSettings,
) -> exp.Expr:
    """Rewrite star column operators into explicit columns for unsupported dialects.

    This uses SQLGlot's schema-aware star expansion (`qualify_columns(..., expand_stars=True)`),
    which already understands `Star(except_=...)`.
    """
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
        raise ASQLDialectError.from_code(TARGET_STAR_NEEDS_SCHEMA, target=dialect)

    sqlglot_schema = to_sqlglot_schema(schema, dialect=dialect)
    if not sqlglot_schema:
        return stmt

    # NOTE: qualify_columns also performs column qualification; we allow partial qualification
    # to reduce the amount of rewriting. We only rely on the star expansion behavior here.
    return qualify_columns(
        stmt,
        schema=sqlglot_schema,
        expand_alias_refs=False,
        expand_stars=True,
        allow_partial_qualification=True,
        dialect=dialect,
    )
