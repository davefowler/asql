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
from sqlglot.dialects.dialect import Dialect, NormalizationStrategy
from sqlglot.dialects.mysql import MySQL
from sqlglot.errors import ErrorLevel, UnsupportedError

from asql.dialect import staging
from asql.errors import ASQLCompilationError
from asql.stdlib.diagnostics.targets import UNPIVOT_NAME_TAKEN

# On a `*` whose columns have to be listed: what made it so, for the message
# of ERR-TARGET-STAR-NEEDS-SCHEMA.
STAR_REASON_META = "asql_star_reason"
UNPIVOT_STAR = (
    "`*` after `unpivot` is every column but the unpivoted ones, which requires"
)

_NAMES = "_unpivot"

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


def _source_columns(
    pivot: exp.Pivot, schema: t.Any
) -> tuple[exp.Expr, list[exp.Identifier] | None] | None:
    """The table or subquery `pivot` is on, without it, and its columns
    where they are known (from `schema`, or a step that names them)."""
    source = pivot.parent
    select = source.find_ancestor(exp.Select) if source is not None else None
    if not isinstance(source, (exp.Table, exp.Subquery)) or select is None:
        return None
    base = source.copy()
    base.set("pivots", None)
    return base, staging.relation_identifiers(select, base, schema)


def _label(column: exp.Column, known: list[exp.Identifier] | None, target: str) -> str:
    """The name `unpivot` gives the rows of `column`: the column's name as
    the table has it, which is what a native UNPIVOT returns. From the
    columns where they are known; otherwise the name as written, lowered or
    raised as `target` does to a name that is not quoted."""
    written = column.this
    for name in known or ():
        if name.name.lower() == written.name.lower():
            return str(name.name)
    if not written.quoted:
        strategy = Dialect.get_or_raise(target).normalization_strategy
        if strategy == NormalizationStrategy.LOWERCASE:
            return str(written.name).lower()
        if strategy == NormalizationStrategy.UPPERCASE:
            return str(written.name).upper()
    return str(written.name)


def reject_unpivot_onto_existing(ast: exp.Expr, schema: t.Any, target: str) -> None:
    """Refuse `unpivot a, b into name, value` where the rows would have two
    columns of one name: the table has a `name` or a `value` that is not
    unpivoted, or the two names after `into` are one. On every target,
    where the columns are known."""

    key = same_column(target) or same_column(None)
    assert key is not None
    for pivot in ast.find_all(exp.Pivot):
        parts = _unpivot_parts(pivot)
        found = _source_columns(pivot, schema) if parts is not None else None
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
                    UNPIVOT_NAME_TAKEN,
                    name=new.name,
                    relation=(
                        f"`{base.name}`"
                        if isinstance(base, exp.Table)
                        else "the step before it"
                    ),
                )


def _write_unpivot(pivot: exp.Pivot, target: str, schema: t.Any) -> None:
    source = pivot.parent
    parts = _unpivot_parts(pivot)
    found = _source_columns(pivot, schema)
    if parts is None or found is None:
        return
    assert isinstance(source, (exp.Table, exp.Subquery))
    select = source.find_ancestor(exp.Select)
    if select is None or pivot.args.get("include_nulls"):
        return
    value, name, written = parts
    base, known = found
    columns = [(_label(column, known, target), column) for _, column in written]
    alias = exp.to_identifier(source.alias_or_name, quoted=_quoted(source))

    names: exp.Query = exp.select(exp.Literal.string(columns[0][0]).as_(name.copy()))
    for label, _ in columns[1:]:
        names = names.union(exp.select(exp.Literal.string(label)), distinct=False)
    picked = exp.Case(
        this=exp.column(name.copy(), table=_NAMES),
        ifs=[
            exp.If(
                this=exp.Literal.string(label),
                true=exp.Column(this=column.this.copy(), table=alias.copy()),
            )
            for label, column in columns
        ],
    )
    rows = (
        exp.select(
            exp.Column(this=exp.Star(), table=alias.copy()),
            exp.column(name.copy(), table=_NAMES).as_(name.copy()),
            picked.as_(value.copy()),
        )
        .from_(base)
        .join(names.subquery(_NAMES), join_type="cross")
    )
    kept = (
        exp.select(exp.Star())
        .from_(rows.subquery(alias.copy()))
        .where(exp.column(value.copy()).is_(exp.null()).not_())
    )
    source.replace(kept.subquery(alias.copy()))

    # What `*` returned of the table: its columns less the unpivoted ones.
    for projection in select.expressions:
        star = projection.this if isinstance(projection, exp.Column) else projection
        if not isinstance(star, exp.Star):
            continue
        if isinstance(projection, exp.Column) and projection.table != alias.name:
            continue
        already = star.args.get("except_") or []
        star.set("except_", [*already, *(column.copy() for _, column in columns)])
        star.meta.setdefault(STAR_REASON_META, UNPIVOT_STAR)


def _quoted(source: exp.Expr) -> bool:
    alias = source.args.get("alias")
    named = alias.this if isinstance(alias, exp.TableAlias) else source.this
    return bool(isinstance(named, exp.Identifier) and named.quoted)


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
    alias = exp.to_identifier(source.alias_or_name, quoted=_quoted(source))
    source.replace(
        exp.select(exp.Star()).from_(source.copy()).where(drawn).subquery(alias)
    )


_REWRITES: dict[type[exp.Expr], t.Callable[[t.Any, str, t.Any], None]] = {
    exp.Pivot: _write_unpivot,
    exp.TableSample: _write_percent_sample,
}
