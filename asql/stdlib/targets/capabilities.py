"""Steps a target has no clause for, written with what it has.

`unpivot` is `UNPIVOT` and `sample 10%` is `TABLESAMPLE` where the target has
them. Where it does not, each is a query any SQL database runs, with the
same rows:

- `unpivot jan, feb into month, value`: the table joined with the list of
  names, one row per name, the value picked by a CASE; a row whose value is
  NULL is dropped, as `UNPIVOT` drops it.
- `sample 10%`: each row kept when a uniform random number falls under 10.

Which targets lack the clause is sqlglot's knowledge, asked by having its
generator write the clause (`lacks`), not a list kept here. What has no such
rewrite is refused under a code of its own
(`asql/stdlib/targets/unsupported.py`).
"""

from __future__ import annotations

import typing as t

from sqlglot import exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.dialects.mysql import MySQL
from sqlglot.errors import ErrorLevel, UnsupportedError

from asql.dialect import staging
from asql.errors import ASQLCompilationError, ASQLDialectError
from asql.stdlib.diagnostics.targets import (
    TARGET_UNPIVOT_NEEDS_COLUMNS,
    UNPIVOT_NAME_TAKEN,
)
from asql.stdlib.targets.row_number_helper import schema_column

# The names the rewrite of `unpivot` gives: its source, the list of names
# and, where the source had no name, the rows.
_SOURCE = "_source"
_NAMES = "_unpivot"
_ROWS = "_unpivoted"

# What sqlglot writes for a target that the target does not read: ClickHouse
# samples with `SAMPLE 0.1`, and only a table declared with a sampling key.
_WRITTEN_WRONG: frozenset[tuple[str, type[exp.Expr]]] = frozenset(
    {("clickhouse", exp.TableSample)}
)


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


def lacks(target: str, node: exp.Expr) -> bool:
    """Whether `target` has no clause for `node`: sqlglot's generator for it
    refuses to write it (StarRocks has PIVOT and no UNPIVOT, which only
    writing the node tells), or writes what the target does not read."""
    if (target, type(node)) in _WRITTEN_WRONG:
        return True
    try:
        dialect = Dialect.get_or_raise(target)
    except ValueError:
        return False
    try:
        dialect.generator(unsupported_level=ErrorLevel.RAISE).generate(node.copy())
    except UnsupportedError:
        return True
    return False


def write_without_native(ast: exp.Expr, target: str, schema: t.Any = None) -> exp.Expr:
    """`ast` with each clause `target` lacks written as plain SQL."""
    for kind, rewrite in _REWRITES.items():
        for found in list(ast.find_all(kind)):
            if lacks(target, found):
                rewrite(found, target, schema)
    return ast


# --- unpivot ----------------------------------------------------------------------


def _unpivot_parts(
    pivot: exp.Pivot,
) -> tuple[exp.Identifier, exp.Identifier, list[tuple[str, exp.Column]]] | None:
    """The value column, the name column and (name, column) for each
    unpivoted column of `UNPIVOT(value FOR name IN (a, b))`; None for any
    other shape, which is left to the target's generator to refuse."""
    values, fields = pivot.expressions, pivot.args.get("fields") or []
    if not pivot.args.get("unpivot") or len(values) != 1 or len(fields) != 1:
        return None
    value, field = values[0], fields[0]
    if not isinstance(value, exp.Identifier) or not isinstance(field, exp.In):
        return None
    name = field.this.this if isinstance(field.this, exp.Column) else field.this
    if not isinstance(name, exp.Identifier):
        return None
    columns: list[tuple[str, exp.Column]] = []
    for each in field.expressions:
        if not isinstance(each, exp.Column) or each.table:
            return None
        columns.append((each.name, each))
    return (value, name, columns) if columns else None


def _source(
    pivot: exp.Pivot, schema: t.Any, target: str
) -> tuple[exp.Expr, list[exp.Identifier] | None] | None:
    """The table or subquery `pivot` is on, without it, and every column
    of it, each spelled as the schema or the step that names it spells it.
    None for the columns where they cannot all be listed: no schema, a
    `*` over a join."""
    source = pivot.parent
    select = source.find_ancestor(exp.Select) if source is not None else None
    if not isinstance(source, (exp.Table, exp.Subquery)) or select is None:
        return None
    base = source.copy()
    base.set("pivots", None)
    known = staging.relation_identifiers(
        select,
        base,
        schema,
        named=lambda column: schema_column(column.spelling, target),
    )
    return base, known or None


def _spelled(
    select: exp.Select, relation: exp.Expr, name: str, schema: t.Any, target: str
) -> str | None:
    """The name the column `name` of `relation`, a source of `select`, has
    in the database: what a native UNPIVOT gives its rows, however the
    query spells the column. A table's column is spelled as the schema
    spells it, and one a step named with `as` as the step named it. One a
    step only reads (`select jan`) has the name of what it reads; None
    where that is not known, as with no schema."""
    inner = relation.this if isinstance(relation, exp.Subquery) else None
    if isinstance(relation, exp.Table) and not relation.db:
        inner = staging.find_stage(select, relation.name)
    if not isinstance(inner, exp.Select):
        if not isinstance(relation, exp.Table) or schema is None:
            return None
        table = schema.get_table(".".join(part.name for part in relation.parts))
        column = table.columns.get(name.lower()) if table is not None else None
        return schema_column(column.spelling, target).name if column else None

    def read_from(table: str) -> str | None:
        """Through the one source of `inner` the column can be read from."""
        from_ = inner.args.get("from_")
        sources = [from_.this] if from_ is not None else []
        sources += [join.this for join in inner.args.get("joins") or []]
        if table:
            sources = [each for each in sources if each.alias_or_name == table]
        found = {_spelled(inner, each, name, schema, target) for each in sources}
        found.discard(None)
        return found.pop() if len(found) == 1 else None

    for projection in inner.expressions:
        if isinstance(projection, exp.Alias):
            if projection.alias.lower() == name.lower():
                return str(projection.alias)
        elif isinstance(projection, exp.Star):
            return read_from("")
        elif isinstance(projection, exp.Column) and (
            isinstance(projection.this, exp.Star)
            or projection.name.lower() == name.lower()
        ):
            spelled = read_from(projection.table)
            if spelled is not None or not isinstance(projection.this, exp.Star):
                return spelled
    return None


def _called(source: exp.Expr, pivot: exp.Pivot) -> str:
    """How a message names the rows `pivot` reads: a table by its name."""
    select = pivot.find_ancestor(exp.Select)
    if isinstance(source, exp.Table) and (
        select is None or staging.find_stage(select, source.name) is None
    ):
        return f"`{source.name}`"
    return "the step before it"


def reject_unpivot_onto_existing(ast: exp.Expr, schema: t.Any, target: str) -> None:
    """Refuse `unpivot a, b into name, value` where the rows would have two
    columns of one name: the table has a `name` or a `value` that is not
    unpivoted, or the two names after `into` are one. On every target,
    where the columns are known."""

    key = same_column(target) or same_column(None)
    assert key is not None
    for pivot in ast.find_all(exp.Pivot):
        parts = _unpivot_parts(pivot)
        found = _source(pivot, schema, target) if parts is not None else None
        if parts is None or found is None:
            continue
        value, name, columns = parts
        base, known = found
        if key(name) == key(value):
            raise ASQLCompilationError.from_code(
                UNPIVOT_NAME_TAKEN, name=value.name, relation="the name before it"
            )
        unpivoted = {key(column.this) for _, column in columns}
        left = {key(each) for each in known or ()} - unpivoted
        for new in (name, value):
            if key(new) in left:
                raise ASQLCompilationError.from_code(
                    UNPIVOT_NAME_TAKEN, name=new.name, relation=_called(base, pivot)
                )


def _write_unpivot(pivot: exp.Pivot, target: str, schema: t.Any) -> None:
    """`source UNPIVOT(value FOR name IN (a, b))` as a subquery of the same
    name: the source under a name of the rewrite's own, joined with the
    list of names, returning the columns that are not unpivoted, the name
    and the value. Every column is named, so the source has to be known in
    full; where it is not, the step is refused."""
    source = pivot.parent
    parts = _unpivot_parts(pivot)
    found = _source(pivot, schema, target)
    if parts is None or found is None or pivot.args.get("include_nulls"):
        return  # another shape than ASQL's `unpivot`: the generator's to refuse
    assert isinstance(source, (exp.Table, exp.Subquery))
    value, name, written = parts
    base, known = found

    def refuse(reason: str) -> t.NoReturn:
        raise ASQLDialectError.from_code(
            TARGET_UNPIVOT_NEEDS_COLUMNS,
            target=target,
            columns=", ".join(column.sql(dialect="asql") for _, column in written),
            name=name.sql(dialect="asql"),
            value=value.sql(dialect="asql"),
            reason=reason,
        )

    if known is None:
        refuse(f"the columns of {_called(base, pivot)} are not known")
    by_name: dict[str, list[exp.Identifier]] = {}
    for each in known:
        by_name.setdefault(each.name.lower(), []).append(each)
    twice = next((names[0] for names in by_name.values() if len(names) > 1), None)
    if twice is not None:
        refuse(f"{_called(base, pivot)} has two columns named `{twice.name}`")
    select = source.find_ancestor(exp.Select)
    assert select is not None
    columns: list[tuple[str, exp.Column]] = []
    for _, column in written:
        if by_name.pop(column.name.lower(), None) is None:
            refuse(
                f"`{column.name}` is not among the columns of {_called(base, pivot)}"
            )
        label = _spelled(select, source, column.name, schema, target)
        if label is None:
            refuse(
                f"the name `{column.name}` has in the database, which its rows "
                "are given, is not known"
            )
        columns.append((label, column))

    base.set("alias", exp.TableAlias(this=exp.to_identifier(_SOURCE)))
    names: exp.Query = exp.select(exp.Literal.string(columns[0][0]).as_(name.copy()))
    for label, _ in columns[1:]:
        names = names.union(exp.select(exp.Literal.string(label)), distinct=False)
    picked = exp.Case(
        this=exp.column(name.copy(), table=_NAMES),
        ifs=[
            exp.If(
                this=exp.Literal.string(label),
                true=exp.Column(
                    this=column.this.copy(), table=exp.to_identifier(_SOURCE)
                ),
            )
            for label, column in columns
        ],
    )
    rows = (
        exp.select(
            *(
                exp.Column(this=kept.copy(), table=exp.to_identifier(_SOURCE))
                for (kept,) in by_name.values()
            ),
            exp.column(name.copy(), table=_NAMES).as_(name.copy()),
            picked.as_(value.copy()),
        )
        .from_(base)
        .join(names.subquery(_NAMES), join_type="cross")
        # A value that is NULL gives no row, as UNPIVOT gives none.
        .where(picked.copy().is_(exp.null()).not_())
    )
    source.replace(rows.subquery(_outward(source, _ROWS)))


def _outward(source: exp.Expr, otherwise: str) -> exp.Identifier:
    """The name the rest of the query knows `source` by, or `otherwise` for
    a subquery that was given none."""
    alias = source.args.get("alias")
    named = alias.this if isinstance(alias, exp.TableAlias) else None
    if named is None and isinstance(source, exp.Table):
        named = source.this
    if isinstance(named, exp.Identifier) and named.name:
        return named.copy()
    return exp.to_identifier(otherwise)


# --- sample N% --------------------------------------------------------------------


def _write_percent_sample(sample: exp.TableSample, target: str, schema: t.Any) -> None:
    source = sample.parent
    percent = sample.args.get("percent")
    if percent is None or not isinstance(source, (exp.Table, exp.Subquery)):
        return
    select = source.find_ancestor(exp.Select)
    if select is None or sample.args.get("seed") is not None:
        return  # a seeded sample is repeatable, which a random filter is not
    source.set("sample", None)
    # Each row on its own, as BERNOULLI: under `percent` of a hundred.
    drawn = exp.LT(
        this=exp.Mul(this=exp.Rand(), expression=exp.Literal.number(100)),
        expression=percent.copy(),
    )
    if not select.args.get("joins") and source.parent is select.args.get("from_"):
        # A filter and a per-row sample commute.
        select.where(drawn, copy=False)
        return
    # Beside a join the table is sampled, not the joined rows.
    source.replace(
        exp.select(exp.Star())
        .from_(source.copy())
        .where(drawn)
        .subquery(_outward(source, "_sampled"))
    )


_REWRITES: dict[type[exp.Expr], t.Callable[[t.Any, str, t.Any], None]] = {
    exp.Pivot: _write_unpivot,
    exp.TableSample: _write_percent_sample,
}
