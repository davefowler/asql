"""Column operators (`except`, `rename`, `replace`) for the target.

They parse into star modifiers (`SELECT * EXCLUDE (col), expr AS col`). A
target that has them takes them as they are; for one that has not, each
such `*` is written as the columns it returns (`Relations.expand_stars`),
which the statement or the schema has to say.
"""

from __future__ import annotations

from sqlglot import exp

from asql.core.settings import CompileSettings
from asql.core.targets import has
from asql.dialect.staging import CARRIED_HELPERS
from asql.errors import ASQLDialectError
from asql.relations import STAR_MODIFIERS, Relations, name_key
from asql.stdlib.diagnostics.targets import (
    TARGET_ORDER_KEY_NEEDS_SCHEMA,
    TARGET_STAR_NEEDS_SCHEMA,
)

COLUMN_OPERATORS_REQUIRE = "Column operators ('except', 'rename', 'replace') require"


def _modified(stmt: exp.Expr) -> list[exp.Star]:
    return [
        star
        for star in stmt.find_all(exp.Star)
        if any(star.args.get(modifier) for modifier in STAR_MODIFIERS)
    ]


def transform_column_operators_for_dialect(
    stmt: exp.Expr,
    dialect: str | None,
    settings: CompileSettings,
) -> exp.Expr:
    """One EXCLUDE entry per column, as `dialect` names columns (a list
    naming one twice is an error where there is EXCLUDE); and for a dialect
    without star modifiers, the columns of each modified `*` listed."""
    stars = _modified(stmt) if dialect else []
    for star in stars:
        kept = {
            (
                name_key(each.args.get("table") or "", dialect),
                name_key(each, dialect),
            ): each
            for each in reversed(star.args.get("except_") or [])
        }
        if len(kept) < len(star.args.get("except_") or []):
            star.set("except_", list(reversed(kept.values())))
    if not stars or has(dialect, "star_exclude"):
        return stmt

    relations = Relations(stmt, dialect, settings.schema)
    for select in stmt.find_all(exp.Select):
        relations.expand_stars(select)
    left = _modified(stmt)
    if not left:
        return stmt
    # A `*` the compiler wrote, less the column a stage is sorted by.
    if all(star.meta.get(CARRIED_HELPERS) for star in left):
        raise ASQLDialectError.from_code(
            TARGET_ORDER_KEY_NEEDS_SCHEMA,
            target=dialect,
            key=left[0].meta[CARRIED_HELPERS],
        )
    raise ASQLDialectError.from_code(
        TARGET_STAR_NEEDS_SCHEMA, target=dialect, what=COLUMN_OPERATORS_REQUIRE
    )
