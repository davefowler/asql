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


def schema_column(spelling: str, target: str) -> exp.Identifier:
    """The identifier of a column the schema spells `spelling` and the
    query does not name, for `target`: the name as spelled, quoted, so that
    a reserved word (`group`), capitals (`CreatedAt`) and a space (`some
    col`) all name the column the database has.

    A target that reads unquoted names in upper case is the exception for a
    name written in lower case. Whether the database has `id` as `ID`
    (created unquoted) or as `id` (created quoted) a lower-case spelling
    cannot say; it is taken as what an unquoted `id` reads there, `ID`, and
    quoted, so that a reserved word is a name as well. A column that was
    created quoted in lower case is named by the query (`_as_written`), or
    spelled in the schema with what tells it apart.
    """
    if _raises_case(target) and _LOWER_CASE_NAME.fullmatch(spelling):
        spelling = spelling.upper()
    return exp.to_identifier(spelling, quoted=True)


def _source_names(select: exp.Select) -> list[str]:
    """The names the sources of `select` are read by, in lower case."""
    from_ = select.args.get("from_")
    sources = [from_.this] if from_ is not None else []
    sources += [join.this for join in select.args.get("joins") or []]
    return [each.alias_or_name.lower() for each in sources]


def _scope_of(column: exp.Column) -> exp.Select | None:
    """The SELECT whose sources `column` is first read against."""
    scope = column.find_ancestor(exp.Select)
    return scope if isinstance(scope, exp.Select) else None


def _only_here(
    name: str, select: exp.Select, relation: exp.Expr, schema: t.Any
) -> bool:
    """Whether an unqualified `name` in `select` can only be a column of
    `relation`: it is the only source, or the schema lists the columns of
    every other one and none has the name. A source the schema does not
    know (or a subquery) could have it, so the reference says nothing."""
    from_ = select.args.get("from_")
    sources = [from_.this] if from_ is not None else []
    sources += [join.this for join in select.args.get("joins") or []]
    for source in sources:
        if source is relation:
            continue
        names = staging.relation_names(select, source, schema)
        if names is None or name in {each.lower() for each in names}:
            return False
    return True


def _alias_columns(source: exp.Expr) -> bool:
    """Whether `source` is read under column names of its alias (`ev as e
    (a, b)`, `WITH s (a, b) AS`): its columns are then not the ones its
    table or its SELECT names."""
    given = source.args.get("alias")
    return isinstance(given, exp.TableAlias) and bool(given.args.get("columns"))


def _readers(select: exp.Select, root: exp.Expr) -> t.Iterator[exp.Select]:
    """The SELECTs that read `select` alone, by `*` or by name, each of
    whose unqualified columns is therefore a column `select` returns: the
    SELECT of a `FROM (select)`, or of a `FROM stage` when `select` is that
    stage, and theirs in turn."""
    parent = select.parent
    readers: list[exp.Select] = []
    if isinstance(parent, exp.Subquery) and isinstance(parent.parent, exp.From):
        reader = parent.parent.parent
        if isinstance(reader, exp.Select) and not _alias_columns(parent):
            readers.append(reader)
    elif isinstance(parent, exp.CTE) and not _alias_columns(parent):
        for table in root.find_all(exp.Table):
            if table.name.lower() != parent.alias.lower() or table.args.get("db"):
                continue
            reader = table.parent.parent if isinstance(table.parent, exp.From) else None
            if (
                isinstance(reader, exp.Select)
                and reader is not select
                and not _alias_columns(table)
                # The stage of that name nearest the reader is this one.
                and staging.find_stage(reader, table.name) is select
            ):
                readers.append(reader)
    for reader in readers:
        if len(_source_names(reader)) == 1:
            yield reader
            yield from _readers(reader, root)


def _as_written(
    select: exp.Select, relation: exp.Expr, root: exp.Expr, schema: t.Any
) -> dict[str, exp.Identifier]:
    """The identifier the query names each column of `relation`, a source
    of `select`, with: its name in lower case → the first reference that
    resolves to it.

    A list of columns the pass writes names a column the query names with
    this identifier, text and quoting, and not with one made here: the
    generator then prints both the same way, so a statement cannot name one
    column two ways (`"DATE"` in the list beside `PARTITION BY "date"`).

    A reference resolves to `relation` when it is

    - in `select`'s own scope and qualified with the name the relation is
      read by, or unqualified where no other source can have a column of
      that name (`_only_here`);
    - in a subquery of `select`, qualified with that name, where no scope
      on the way has a source of the same name (a correlated reference);
    - unqualified, in a SELECT that reads `select` alone (`_readers`), when
      `relation` is `select`'s only source: a column of the stage is one of
      the relation's.

    A column of the same name in another table, another stage, a subquery's
    own table or the other side of a union is another column: it says
    nothing here, and the schema's spelling is used.
    """
    read_by = relation.alias_or_name.lower()
    written: dict[str, exp.Identifier] = {}
    for column in select.find_all(exp.Column):
        identifier = column.this
        if not isinstance(identifier, exp.Identifier):
            continue
        name = identifier.name.lower()
        scope = _scope_of(column)
        if scope is select:
            if column.table:
                here = column.table.lower() == read_by and not column.args.get("db")
            else:
                here = _only_here(name, select, relation, schema)
        else:
            # An unqualified column of a subquery is its own source's.
            here = (
                bool(read_by)
                and column.table.lower() == read_by
                and not column.args.get("db")
            )
            while here and scope is not None and scope is not select:
                here = read_by not in _source_names(scope)
                parent = scope.parent
                scope = parent.find_ancestor(exp.Select) if parent is not None else None
            here = here and scope is select
        if here:
            written.setdefault(name, identifier)
    if len(_source_names(select)) == 1:
        for reader in _readers(select, root):
            for column in reader.find_all(exp.Column):
                identifier = column.this
                if (
                    isinstance(identifier, exp.Identifier)
                    and not column.table
                    and _scope_of(column) is reader
                ):
                    written.setdefault(identifier.name.lower(), identifier)
    return written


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
    if qualify is not None and not has_qualify(target):
        added += len(list(qualify.find_all(exp.Window)))
    distinct = select.args.get("distinct")
    if (
        isinstance(distinct, exp.Distinct)
        and distinct.args.get("on") is not None
        and not has_distinct_on(target)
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


def _returned(select: exp.Expr, root: exp.Expr, target: str) -> bool:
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
        added = {_added(side, target) for side in _sides(node)}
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
        return _reads_all(reader, parent.alias) and _returned(reader, root, target)
    if isinstance(parent, exp.CTE):
        for table in root.find_all(exp.Table):
            if table.name.lower() != parent.alias.lower() or table.args.get("db"):
                continue
            reader = table.find_ancestor(exp.Select)
            if (
                reader is not None
                and reader is not node
                and _reads_all(reader, table.alias_or_name)
                and _returned(reader, root, target)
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
        if step is not None and _has_star(select) and _returned(select, ast, target):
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
        if (
            join.args.get("using")
            or join.kind in ("SEMI", "ANTI")
            or (join.method or "").upper() == "NATURAL"
        ):
            # A USING column (a NATURAL join's shared one) is returned once,
            # a semi join's table not at all.
            return None
        sources.append(join.this)
    return sources


def _renames_columns(
    select: exp.Select, relation: exp.Expr, seen: frozenset[int] = frozenset()
) -> bool:
    """Whether `relation`, a source of `select`, or a source it is made of
    (a subquery's, a stage's) is read under column names of the alias (`ev
    as e (a, b)`): its columns are then not the schema's or the
    subquery's by name."""
    for source in relation.find_all(exp.Table, exp.Subquery):
        if _alias_columns(source):
            return True
        if isinstance(source, exp.Table) and not source.db:
            stage = staging.find_stage(select, source.name)
            if stage is not None and id(stage) not in seen:
                if stage.parent is not None and _alias_columns(stage.parent):
                    return True  # WITH s (a, b) AS (...)
                if _renames_columns(stage, stage, seen | {id(stage)}):
                    return True
    return False


def _listed(
    select: exp.Select, target: str, schema: t.Any, root: exp.Expr
) -> list[exp.Expr] | None:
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
            if _renames_columns(select, relation):
                return None
            written = _as_written(select, relation, root, schema)
            names = staging.relation_identifiers(
                select,
                relation,
                schema,
                named=lambda column, written=written: (  # type: ignore[misc]
                    written.get(column.spelling.lower())
                    or schema_column(column.spelling, target)
                ),
            )
            if not names:
                # Unknown, or a table the schema lists no column of: a
                # SELECT of nothing but the helper is not what `*` returns.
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
        listed = _listed(select, target, known, ast)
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
