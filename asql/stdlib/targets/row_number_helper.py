"""The row number a target filters on is not a column of the result.

`per g first by k`, `deduplicate by`, `sample n per g` keep rows by a row
number in a QUALIFY; `distinct on (g)` is its own clause. For a target
without QUALIFY (PostgreSQL, MySQL, SQLite) or without DISTINCT ON (MySQL,
SQLite) sqlglot computes the number in a column of a subquery and filters
around it:

    SELECT * FROM (SELECT *, ROW_NUMBER() OVER (...) AS _w FROM t) AS _t
    WHERE _w = 1

It lists the columns outside by name when the SELECT names them; for a `*`
it writes `*`, which returns `_w` too: one column more than the same query
returns on DuckDB. A target with `* EXCLUDE` could leave it out; these have
none, so the `*` is written as its columns here, before sqlglot wraps the
SELECT:

- from the schema, named as the schema spells them and quoted, or from a
  subquery or stage that names its columns, as it wrote them;
- where neither says what the columns are, the query is refused
  (`ERR-TARGET-STAR-NEEDS-SCHEMA`): pass `schema=` or select the columns;
- two columns of one name (`orders.id` and `customers.id` under a join's
  `*`) cannot both be read by name from the subquery, and are refused
  (`ERR-TARGET-STAR-DUPLICATE-COLUMN`).

Only a SELECT sqlglot will add a column to is touched (`_step`): a QUALIFY
on a column, or on the alias of a window the SELECT names, is wrapped
without one. And only one whose columns reach the result: one read through
`*` all the way to the statement's own SELECT. Where a later step names its
columns (`per g first by k select id, amount`), or the SELECT is the
subquery of an `exists (...)`, the helper is in a stage nothing reads. Any
other subquery of an expression (`x in (...)`, a scalar subquery) has its
columns counted, and is listed like the statement's own.
Nothing else of the statement is rewritten.
"""

from __future__ import annotations

import re
import typing as t
from functools import lru_cache

import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect, NormalizationStrategy
from sqlglot.errors import SqlglotError

from asql.dialect import staging
from asql.dialect_features import supports_column_exclude
from asql.errors import ASQLDialectError
from asql.stdlib.diagnostics.targets import (
    TARGET_STAR_DUPLICATE_COLUMN,
    TARGET_STAR_NEEDS_SCHEMA,
)
from asql.stdlib.targets.qualify import has_qualify

_QUALIFY_STEPS = "`per ... first by`, `deduplicate by`, `sample ... per` or `qualify`"
_STAR_MODIFIERS = ("except_", "except", "rename", "replace")
_LOWER_CASE_NAME = re.compile(r"[a-z_][a-z0-9_]*")
# Words no target that raises unquoted names takes as a bare column: those
# reserved by both Oracle and Snowflake (their documented lists). A target
# whose generator has a list of its own (`RESERVED_KEYWORDS`) adds it.
_RESERVED = frozenset(
    [
        "all",
        "alter",
        "and",
        "any",
        "as",
        "between",
        "by",
        "check",
        "column",
        "connect",
        "create",
        "current",
        "delete",
        "distinct",
        "drop",
        "else",
        "exists",
        "for",
        "from",
        "grant",
        "group",
        "having",
        "in",
        "increment",
        "insert",
        "intersect",
        "into",
        "is",
        "like",
        "minus",
        "not",
        "null",
        "of",
        "on",
        "or",
        "order",
        "revoke",
        "row",
        "rows",
        "select",
        "set",
        "start",
        "table",
        "then",
        "to",
        "trigger",
        "union",
        "unique",
        "update",
        "values",
        "view",
        "whenever",
        "where",
        "with",
    ]
)


@lru_cache(maxsize=64)
def has_distinct_on(target: str) -> bool:
    """Whether `target` prints DISTINCT ON as it is (asked of its generator)."""
    probe = sqlglot.parse_one("SELECT DISTINCT ON (a) a FROM t", read="duckdb")
    try:
        return "DISTINCT ON" in probe.sql(dialect=target or None).upper()
    except (ValueError, SqlglotError):
        return True  # an unknown target: leave the query to its generator


@lru_cache(maxsize=64)
def _raises_case(target: str) -> bool:
    """Whether `target` reads an unquoted name in upper case."""
    try:
        strategy = Dialect.get_or_raise(target).NORMALIZATION_STRATEGY
    except ValueError:
        return False
    return strategy is NormalizationStrategy.UPPERCASE


@lru_cache(maxsize=64)
def _reserved(target: str) -> frozenset[str]:
    """The words `target` does not read as a bare column name."""
    try:
        own = Dialect.get_or_raise(target).generator_class.RESERVED_KEYWORDS
    except ValueError:
        own = set()
    return _RESERVED | {word.lower() for word in own}


def schema_column(spelling: str, target: str) -> exp.Identifier:
    r"""The identifier of a column the schema spells `spelling`, for
    `target`: the name as spelled, quoted, so that a reserved word
    (`group`), capitals (`CreatedAt`) and a space (`some col`) all name the
    column the database has.

    A target that reads unquoted names in upper case is the exception for a
    name written in lower case: `id` there is the column `ID`, which the
    quoted `"id"` is not, so it is quoted as the target reads it. Not a
    reserved word (`group`): that is a column there only if it was created
    quoted, so the schema's spelling is its name, and it is what the query's
    own reference to the column (`per \`group\``, written `"group"`) reads.
    """
    if (
        _raises_case(target)
        and _LOWER_CASE_NAME.fullmatch(spelling)
        and spelling not in _reserved(target)
    ):
        spelling = spelling.upper()
    return exp.to_identifier(spelling, quoted=True)


def _step(select: exp.Select, target: str) -> str | None:
    """The step `target`'s generator will add a row-number column to
    `select` for, as the message names it; None when it adds none.

    sqlglot's `eliminate_qualify` adds one for each window of the QUALIFY's
    condition (a condition on columns is moved to a WHERE as it is), and its
    `eliminate_distinct_on` always adds one.
    """
    qualify = select.args.get("qualify")
    if (
        qualify is not None
        and not has_qualify(target)
        and qualify.find(exp.Window) is not None
    ):
        return _QUALIFY_STEPS
    distinct = select.args.get("distinct")
    if (
        isinstance(distinct, exp.Distinct)
        and distinct.args.get("on") is not None
        and not has_distinct_on(target)
    ):
        return "`distinct on`"
    return None


def _star_of(projection: exp.Expr) -> exp.Star | None:
    if isinstance(projection, exp.Star):
        return projection
    if isinstance(projection, exp.Column) and isinstance(projection.this, exp.Star):
        return projection.this
    return None


def _has_star(select: exp.Select) -> bool:
    return any(_star_of(each) is not None for each in select.expressions)


def _reads_all(reader: exp.Select, name: str) -> bool:
    """Whether `reader` returns every column of its source `name`."""
    for each in reader.expressions:
        if isinstance(each, exp.Star):
            return True
        if isinstance(each, exp.Column) and each.is_star:
            if not each.table or each.table.lower() == name.lower():
                return True
    return False


def _returned(select: exp.Expr, root: exp.Expr) -> bool:
    """Whether every column of `select` is a column of the statement's
    result: it is the statement's SELECT, or is read through `*` by one
    that is, or it is a subquery whose columns are counted: `x in (...)`
    and a scalar subquery take one column, and a helper would be a second.
    Only `exists (...)` reads no column of its subquery."""
    node = select
    while isinstance(node.parent, exp.SetOperation):
        node = node.parent
    parent = node.parent
    if parent is None:
        return True
    if isinstance(parent, exp.Subquery):
        holder = parent.parent
        if not isinstance(holder, (exp.From, exp.Join)):
            return not isinstance(holder, exp.Exists)
        reader = holder.parent
        if not isinstance(reader, exp.Select):
            return True
        return _reads_all(reader, parent.alias) and _returned(reader, root)
    if isinstance(parent, exp.CTE):
        for table in root.find_all(exp.Table):
            if table.name.lower() != parent.alias.lower() or table.args.get("db"):
                continue
            reader = table.find_ancestor(exp.Select)
            if (
                reader is not None
                and reader is not node
                and _reads_all(reader, table.alias_or_name)
                and _returned(reader, root)
            ):
                return True
        return False
    # A statement that keeps the rows (`CREATE TABLE ... AS`, `INSERT`)
    # keeps their columns, and `IN`, `ANY` and `ALL` count them; `EXISTS`
    # alone reads none.
    return not isinstance(parent, exp.Exists)


def _numbered(ast: exp.Expr, target: str) -> list[tuple[exp.Select, str]]:
    """Each SELECT of `ast` that `target` will wrap around a row-number
    column, that has a `*` and whose columns are returned, with the step it
    is for."""
    found = []
    for select in ast.find_all(exp.Select):
        step = _step(select, target)
        if step is not None and _has_star(select) and _returned(select, ast):
            found.append((select, step))
    return found


def _sources(select: exp.Select, table: str | None) -> list[exp.Expr] | None:
    """The sources of `select` whose columns `*` (`table` None) or
    `table.*` returns; None where that is not every column of each."""
    from_ = select.args.get("from_")
    if from_ is None:
        return None
    if table is not None:
        relation = staging.relation_of(select, table)
        return None if relation is None else [relation]
    sources = [from_.this]
    for join in select.args.get("joins") or []:
        if join.args.get("using") or join.kind in ("SEMI", "ANTI"):
            # A USING column is returned once, a semi join's table not at all.
            return None
        sources.append(join.this)
    return sources


def _listed(select: exp.Select, target: str, schema: t.Any) -> list[exp.Expr] | None:
    """The projections of `select` with each `*` written as the columns it
    returns; None when the schema and the statement do not say what they
    are."""
    listed: list[exp.Expr] = []
    for projection in select.expressions:
        star = _star_of(projection)
        if star is None:
            listed.append(projection)
            continue
        if any(star.args.get(each) for each in _STAR_MODIFIERS):
            return None
        table = projection.table if isinstance(projection, exp.Column) else None
        sources = _sources(select, table or None)
        if sources is None:
            return None
        for relation in sources:
            names = staging.relation_identifiers(
                select,
                relation,
                schema,
                named=lambda column: schema_column(column.spelling, target),
            )
            if names is None:
                return None
            read_by = staging.read_by(relation)
            listed.extend(
                exp.Column(
                    this=name.copy(),
                    table=read_by.copy() if read_by is not None else None,
                )
                for name in names
            )
    return listed


def list_columns_beside_row_number(
    ast: exp.Expr, target: str, schema: t.Any = None
) -> exp.Expr:
    """Write each `*` that would return a row-number helper on `target` as
    its columns, or refuse the query; `ast` as it is where there is none."""
    if not target or supports_column_exclude(target):
        return ast
    known = schema if hasattr(schema, "get_table") else None
    for select, step in _numbered(ast, target):
        listed = _listed(select, target, known)
        if listed is None:
            raise ASQLDialectError.from_code(
                TARGET_STAR_NEEDS_SCHEMA,
                target=target,
                what=(
                    f"The rows of {step} are chosen by a row-number column, "
                    "which `*` would return with them; leaving it out requires"
                ),
            )
        names = [each.alias_or_name.lower() for each in listed]
        twice = next((name for name in names if names.count(name) > 1), None)
        if twice is not None:
            raise ASQLDialectError.from_code(
                TARGET_STAR_DUPLICATE_COLUMN, target=target, step=step, name=twice
            )
        select.set("expressions", listed)
    return ast
