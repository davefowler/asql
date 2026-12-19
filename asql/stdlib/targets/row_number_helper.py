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
returns on DuckDB. A target with `* EXCLUDE` leaves it out there
(`qualify.wrapped`). For the others the `*` is written as its columns here
(`Relations.expand_stars`), before sqlglot wraps the SELECT:

- from the schema, named as the schema spells them and quoted (as the
  query names one it names), or from a subquery, a stage or an alias's
  column list, as written there;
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

import typing as t

from sqlglot import exp

from asql.core.targets import has, prints
from asql.errors import ASQLDialectError
from asql.relations import STAR_MODIFIERS, Relations, read_by, star_of
from asql.stdlib.diagnostics.targets import (
    TARGET_STAR_DUPLICATE_COLUMN,
    TARGET_STAR_NEEDS_SCHEMA,
)
from asql.stdlib.targets.qualify import DISTINCT_ON, QUALIFY

_QUALIFY_STEPS = "`per ... first by`, `deduplicate by`, `sample ... per` or `qualify`"


def _has_star(select: exp.Select) -> bool:
    return any(star_of(each) is not None for each in select.expressions)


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
        and not prints(target, *QUALIFY)
        and qualify.find(exp.Window) is not None
    ):
        return _QUALIFY_STEPS
    distinct = select.args.get("distinct")
    if (
        isinstance(distinct, exp.Distinct)
        and distinct.args.get("on") is not None
        and not prints(target, *DISTINCT_ON)
    ):
        return "`distinct on`"
    return None


def _reads_all(reader: exp.Select, source: exp.Expr, relations: Relations) -> bool:
    """Whether `reader` returns every column of its `source`."""
    name = read_by(source)
    return any(
        star_of(each) is not None
        and (
            not each.args.get("table")
            or (
                name is not None
                and relations.key(each.args["table"]) == relations.key(name)
            )
        )
        for each in reader.expressions
    )


def _added(select: exp.Expr, target: str) -> int | None:
    """How many columns `target`'s generator adds to `select` beside its
    `*`: one for each window of a QUALIFY, one for a DISTINCT ON. None for
    what is not a plain SELECT (a nested set operation, a subquery)."""
    if not isinstance(select, exp.Select):
        return None
    if _step(select, target) is None or not _has_star(select):
        return 0
    added = 0
    qualify = select.args.get("qualify")
    if qualify is not None and not prints(target, *QUALIFY):
        added += len(list(qualify.find_all(exp.Window)))
    distinct = select.args.get("distinct")
    if (
        isinstance(distinct, exp.Distinct)
        and distinct.args.get("on") is not None
        and not prints(target, *DISTINCT_ON)
    ):
        added += 1
    return added


def _sides(operation: exp.Expr) -> t.Iterator[exp.Expr]:
    """The SELECTs a set operation is of, left to right."""
    for side in (operation.this, operation.expression):
        if isinstance(side, exp.SetOperation):
            yield from _sides(side)
        else:
            yield side


def _returned(select: exp.Expr, relations: Relations) -> bool:
    """Whether every column of `select` is a column of the statement's
    result: it is the statement's SELECT, or is read through `*` by one
    that is, or it is a subquery whose columns are counted: `x in (...)`
    and a scalar subquery take one column, and a helper would be a second.
    Only `exists (...)` reads no column of its subquery.

    One side of a set operation is asked as the whole operation is, unless
    the sides would then differ: each has to have as many columns as the
    others, so where one gets a helper and another does not (or not as
    many), every side that gets one is listed."""
    node: exp.Expr = select
    above: exp.Expr | None = select.parent
    while isinstance(above, exp.SetOperation):
        node, above = above, above.parent
    if node is not select:
        added = {_added(side, relations.target or "") for side in _sides(node)}
        if len(added) > 1 or None in added:
            return True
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
        return _reads_all(reader, parent, relations) and _returned(reader, relations)
    if isinstance(parent, exp.CTE):
        for table in relations.tree.find_all(exp.Table):
            reader = table.find_ancestor(exp.Select)
            if (
                reader is not None
                and reader is not node
                and relations.stage(table) is parent
                and _reads_all(reader, table, relations)
                and _returned(reader, relations)
            ):
                return True
        return False
    # A statement that keeps the rows (`CREATE TABLE ... AS`, `INSERT`)
    # keeps their columns, and `IN`, `ANY` and `ALL` count them; `EXISTS`
    # alone reads none.
    return not isinstance(parent, exp.Exists)


def _numbered(relations: Relations, target: str) -> list[tuple[exp.Select, str]]:
    """Each SELECT of `ast` that `target` will wrap around a row-number
    column, that has a `*` and whose columns are returned, with the step it
    is for."""
    found = []
    for select in relations.tree.find_all(exp.Select):
        step = _step(select, target)
        if step is not None and _has_star(select) and _returned(select, relations):
            found.append((select, step))
    return found


def list_columns_beside_row_number(
    ast: exp.Expr, target: str, schema: t.Any = None
) -> exp.Expr:
    """Write each `*` that would return a row-number helper on `target` as
    its columns, or refuse the query; `ast` as it is where there is none."""
    if not target or has(target, "star_exclude"):
        return ast  # `qualify.wrapped` leaves the helper out of the `*`
    relations = Relations(ast, target, schema)
    for select, step in _numbered(relations, target):
        modified = any(
            star.args.get(each)
            for star in map(star_of, select.expressions)
            for each in STAR_MODIFIERS
            if star is not None
        )
        if modified or not relations.expand_stars(select, modified_only=False):
            raise ASQLDialectError.from_code(
                TARGET_STAR_NEEDS_SCHEMA,
                target=target,
                what=(
                    f"The rows of {step} are chosen by a row-number column, "
                    "which `*` would return with them; leaving it out requires"
                ),
            )
        names = [relations.key(each) for each in relations.outputs(select) or []]
        twice = next((name for name in names if names.count(name) > 1), None)
        if twice is not None:
            raise ASQLDialectError.from_code(
                TARGET_STAR_DUPLICATE_COLUMN, target=target, step=step, name=twice
            )
    return ast
