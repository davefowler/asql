"""Column operators (`except`, `rename`, `replace`) for the target.

They parse into star modifiers (`SELECT * EXCLUDE (col), expr AS col`). A
target that has them takes them as they are. For one that has not, each
such `*` is written as the columns it returns: with a schema by sqlglot's
own star expansion (`qualify_columns`), without one from the stage or
subquery it reads, where that names its columns (`Relations.expand_stars`).
"""

from __future__ import annotations

from sqlglot import exp
from sqlglot.optimizer.qualify_columns import qualify_columns

from asql.core.settings import CompileSettings
from asql.core.targets import has
from asql.dialect.staging import CARRIED_HELPERS
from asql.errors import ASQLDialectError
from asql.relations import STAR_MODIFIERS, Relations, name_key, read_by, sources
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
                name_key(each.args.get("table") or "", dialect, "table"),
                name_key(each, dialect),
            ): each
            for each in reversed(star.args.get("except_") or [])
        }
        if len(kept) < len(star.args.get("except_") or []):
            star.set("except_", list(reversed(kept.values())))
    if not stars or has(dialect, "star_exclude"):
        return stmt

    schema = settings.schema
    if schema and schema.tables:
        _spell_as_the_columns(stars, Relations(stmt, dialect, schema))
        stmt = qualify_columns(
            stmt,
            schema=schema.mapping(dialect),
            expand_alias_refs=False,
            expand_stars=True,
            allow_partial_qualification=True,
            dialect=dialect,
        )
        _quote_tables_as_written(stmt)
    # What the statement itself says: a stage or a subquery that names its
    # columns (with a schema, one sqlglot did not find: `Big` read as `big`).
    relations = Relations(stmt, dialect, schema)
    for select in stmt.find_all(exp.Select):
        relations.expand_stars(select)
    left = _modified(stmt)
    if schema or not left:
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


def _spell_as_the_columns(stars: list[exp.Star], relations: Relations) -> None:
    """Spell each column a star's modifier names as the star's source has
    it: sqlglot's star expansion matches the two as text, and `AMT` is the
    column `amt` wherever the target reads them as one name. A table's
    columns are spelled as sqlglot's schema has them (as the target reads
    the schema's names), a stage's or a subquery's as it wrote them."""
    for star in stars:
        projection = star.parent if isinstance(star.parent, exp.Column) else star
        select = projection.parent
        if not isinstance(select, exp.Select):
            continue
        spelled: dict[str, str] = {}
        table = projection.args.get("table")
        for source in relations.star_sources(select, table) or []:
            known = (
                relations.schema.table_of(source)
                if relations.schema is not None
                and isinstance(source, exp.Table)
                and relations.stage(source) is None
                else None
            )
            if known is not None:
                keys = [relations.key(column.name) for column in known.columns.values()]
                found = dict(zip(keys, keys, strict=True))
            else:
                found = {
                    relations.key(name): name.name
                    for name in relations.columns(source) or []
                }
            spelled = {**found, **spelled}
        named = [
            *(star.args.get("except_") or []),
            *(each.this for each in star.args.get("rename") or []),
        ]
        for name in [each.this for each in named] + [
            each.args.get("alias") for each in star.args.get("replace") or []
        ]:
            spelling = (
                spelled.get(relations.key(name))
                if isinstance(name, exp.Identifier)
                else None
            )
            if spelling is not None and spelling != name.name:
                name.set("this", spelling)


def _quote_tables_as_written(stmt: exp.Expr) -> None:
    """The columns a star expanded to name their table by its name as a
    string; where the query wrote that name quoted (`FROM t AS "Foo"`),
    the column says it quoted too, or it names another table."""
    for select in stmt.find_all(exp.Select):
        quoted = {
            name.name: name
            for name in map(read_by, sources(select))
            if name is not None and name.quoted
        }
        for column in select.expressions if quoted else ():
            for part in column.find_all(exp.Column):
                table = part.args.get("table")
                if (
                    isinstance(table, exp.Identifier)
                    and not table.quoted
                    and table.name in quoted
                ):
                    part.set("table", quoted[table.name].copy())
