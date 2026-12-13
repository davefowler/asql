"""Compiler transforms for ASQL column operators (except/rename/replace).

These operators parse into BigQuery/Snowflake-style star modifiers like:
    SELECT * EXCEPT(col), expr AS col

Some dialects do not support this syntax. When a schema is provided, we can
expand `*` into an explicit column list instead.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.dialects.mysql import MySQL
from sqlglot.optimizer.qualify_columns import qualify_columns

from asql.core.settings import CompileSettings
from asql.dialect import staging
from asql.dialect.staging import CARRIED_HELPERS, read_by
from asql.dialect_features import supports_column_exclude
from asql.errors import ASQLCompilationError, ASQLDialectError
from asql.stdlib.diagnostics.targets import (
    RENAME_NAME_TAKEN,
    TARGET_ORDER_KEY_NEEDS_SCHEMA,
    TARGET_STAR_NEEDS_SCHEMA,
)
from asql.stdlib.targets.capabilities import STAR_REASON_META
from asql.stdlib.targets.sqlglot_schema_adapter import to_sqlglot_schema

COLUMN_OPERATORS_REQUIRE = "Column operators ('except', 'rename', 'replace') require"


def same_column(target: str | None) -> t.Callable[[exp.Identifier], str] | None:
    """What makes two names one column on `target`, as a key to compare by;
    None for a target sqlglot does not know, whose names are not ours to fold.

    The rule is the target's own for identifiers, as sqlglot has it:
    PostgreSQL lowers a name that is not quoted and keeps a quoted one as
    written, so `"User_Id"` and `user_id` are two columns there; Snowflake
    raises the unquoted one; DuckDB, SQLite and BigQuery ignore case, quoted
    or not; ClickHouse never does. MySQL's rule in sqlglot is the one for
    its table names: its column names ignore case.
    """
    try:
        dialect = Dialect.get_or_raise(target or "duckdb")
    except ValueError:
        return None
    if isinstance(dialect, MySQL):
        return lambda name: str(name.name).lower()
    normalize = dialect.normalize_identifier
    return lambda name: str(normalize(name.copy()).name)


def _one_exclusion_per_column(stmt: exp.Expr, dialect: str) -> None:
    """Keep one entry of a star's EXCLUDE per column, as `dialect` names
    columns (`same_column`): the parser kept `"A"` and `a` apart, which are
    one column on DuckDB and on Snowflake, and two on PostgreSQL. A list
    naming one column twice is an error on the targets that have EXCLUDE."""
    same = same_column(dialect)
    if same is None:
        return

    def key(column: exp.Expr) -> tuple[str, str]:
        if not isinstance(column, exp.Column):
            return ("", column.sql())
        table = column.args.get("table")
        return (
            same(table) if isinstance(table, exp.Identifier) else "",
            same(column.this),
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


def reject_rename_onto_existing(
    stmt: exp.Expr, schema: t.Any, target: str | None = None
) -> None:
    """Refuse `rename a as b` where the result would have two columns `b`:
    another rename of the step gives the name too, or the rows it reads
    already have a `b`. The second is asked where the columns are known,
    from `schema` or from a step that names them. Two names are one column
    as `target` has it (`same_column`)."""
    key = same_column(target) or same_column(None)
    assert key is not None
    for star in stmt.find_all(exp.Star):
        excluded = star.args.get("except_")
        projection = star.parent if isinstance(star.parent, exp.Column) else star
        select = projection.parent
        if not excluded or not isinstance(select, exp.Select):
            continue
        table = projection.args.get("table")
        relation = staging.relation_of(select, table.name if table else None)
        names = (
            staging.relation_identifiers(select, relation, schema)
            if relation is not None
            else None
        )
        left_out = {key(_identifier(each)) for each in excluded}
        kept = {key(name) for name in names or ()} - left_out
        given: set[str] = set()
        for other in select.expressions:
            if not isinstance(other, exp.Alias):
                continue
            new = key(other.args["alias"])
            if new in given:
                where = "another rename of the step"
            elif new in kept and relation is not None:
                stage = staging.find_stage(select, relation.name)
                where = (
                    "the step before it"
                    if stage is not None or isinstance(relation, exp.Subquery)
                    else f"`{relation.name}`"
                )
            else:
                given.add(new)
                continue
            raise ASQLCompilationError.from_code(
                RENAME_NAME_TAKEN,
                old=other.this.sql(dialect="asql"),
                new=other.alias,
                relation=where,
            )


def _identifier(column: exp.Expr) -> exp.Identifier:
    name = column.this if isinstance(column, exp.Column) else column
    return name if isinstance(name, exp.Identifier) else exp.to_identifier(column.name)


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
        # A `*` a target rewrite left to be listed says why itself.
        what = next(
            (
                star.meta[STAR_REASON_META]
                for star in stmt.find_all(exp.Star)
                if star.meta.get(STAR_REASON_META)
            ),
            COLUMN_OPERATORS_REQUIRE,
        )
        raise ASQLDialectError.from_code(
            TARGET_STAR_NEEDS_SCHEMA, target=dialect, what=what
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
