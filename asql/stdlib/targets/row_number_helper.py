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
none, so the columns are listed here, before sqlglot wraps the SELECT:

- from the schema, or from a subquery or stage that names its columns;
- where neither says what the columns are, the query is refused
  (`ERR-TARGET-STAR-NEEDS-SCHEMA`): pass `schema=` or select the columns;
- two columns of one name (`orders.id` and `customers.id` under a join's
  `*`) cannot both be read by name from the subquery, and are refused
  (`ERR-TARGET-STAR-DUPLICATE-COLUMN`).

Only a SELECT whose columns reach the result is touched: one read through
`*` all the way to the statement's own SELECT. Where a later step names its
columns (`per g first by k select id, amount`), the helper is in a stage
nothing returns, and the query is as it was.
"""

from __future__ import annotations

import typing as t
from functools import lru_cache

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.qualify_columns import qualify_columns

from asql.dialect_features import supports_column_exclude
from asql.errors import ASQLDialectError
from asql.stdlib.diagnostics.targets import (
    TARGET_STAR_DUPLICATE_COLUMN,
    TARGET_STAR_NEEDS_SCHEMA,
)
from asql.stdlib.targets.qualify import has_qualify
from asql.stdlib.targets.sqlglot_schema_adapter import to_sqlglot_schema

_QUALIFY_STEPS = "`per ... first by`, `deduplicate by`, `sample ... per` or `qualify`"


@lru_cache(maxsize=64)
def has_distinct_on(target: str) -> bool:
    """Whether `target` prints DISTINCT ON as it is (asked of its generator)."""
    probe = sqlglot.parse_one("SELECT DISTINCT ON (a) a FROM t", read="duckdb")
    try:
        return "DISTINCT ON" in probe.sql(dialect=target or None).upper()
    except (ValueError, SqlglotError):
        return True  # an unknown target: leave the query to its generator


def _step(select: exp.Select, target: str) -> str | None:
    """The step `target` will compute a row-number column for on `select`,
    as the message names it."""
    if select.args.get("qualify") is not None and not has_qualify(target):
        return _QUALIFY_STEPS
    distinct = select.args.get("distinct")
    if (
        isinstance(distinct, exp.Distinct)
        and distinct.args.get("on") is not None
        and not has_distinct_on(target)
    ):
        return "`distinct on`"
    return None


def _has_star(select: exp.Select) -> bool:
    return any(each.is_star for each in select.expressions)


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
    that is. A subquery in an expression is counted as returned."""
    node = select
    while isinstance(node.parent, exp.SetOperation):
        node = node.parent
    parent = node.parent
    if parent is None:
        return True
    if isinstance(parent, exp.Subquery):
        holder = parent.parent
        if not isinstance(holder, (exp.From, exp.Join)):
            return True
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
    return True


def _numbered(ast: exp.Expr, target: str) -> list[tuple[exp.Select, str]]:
    """Each SELECT of `ast` that `target` will wrap around a row-number
    column and whose columns are returned, with the step it is for."""
    found = []
    for select in ast.find_all(exp.Select):
        step = _step(select, target)
        if step is not None and _returned(select, ast):
            found.append((select, step))
    return found


def _listed(ast: exp.Expr, target: str, schema: t.Any) -> exp.Expr | None:
    """`ast` with each `*` written as its columns, where the schema and the
    statement say what they are; None when sqlglot cannot read the query."""
    known = to_sqlglot_schema(schema, dialect=target) if schema else None
    tree = ast.copy()
    for alias in tree.find_all(exp.Alias):
        # sqlglot's own `exp.alias_` may leave the name as text, which its
        # optimizer reads as an identifier (`.copy()`).
        name = alias.args.get("alias")
        if isinstance(name, str):
            alias.set("alias", exp.to_identifier(name))
    try:
        return qualify_columns(
            tree,
            schema=known or {},
            expand_alias_refs=False,
            expand_stars=True,
            allow_partial_qualification=True,
            dialect=target,
        )
    except SqlglotError:
        return None


def list_columns_beside_row_number(
    ast: exp.Expr, target: str, schema: t.Any = None
) -> exp.Expr:
    """List the columns of each `*` that would return a row-number helper
    on `target`, or refuse the query; `ast` as it is where there is none."""
    if not target or supports_column_exclude(target):
        return ast
    starred = [step for select, step in _numbered(ast, target) if _has_star(select)]
    if not starred:
        return ast
    listed = _listed(ast, target, schema)
    if listed is None or any(
        _has_star(select) for select, _ in _numbered(listed, target)
    ):
        raise ASQLDialectError.from_code(
            TARGET_STAR_NEEDS_SCHEMA,
            target=target,
            what=(
                f"The rows of {starred[0]} are chosen by a row-number column, "
                "which `*` would return with them; leaving it out requires"
            ),
        )
    for select, step in _numbered(listed, target):
        names = [each.alias_or_name.lower() for each in select.expressions]
        twice = next((name for name in names if names.count(name) > 1), None)
        if twice is not None:
            raise ASQLDialectError.from_code(
                TARGET_STAR_DUPLICATE_COLUMN, target=target, step=step, name=twice
            )
    return listed
