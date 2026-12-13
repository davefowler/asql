"""Steps a target has no clause for, written with what it has.

`unpivot` is `UNPIVOT` and `sample 10%` is `TABLESAMPLE` where the target has
them. Where it does not, each is a query any SQL database runs, with the
same rows:

- `unpivot jan, feb into month, value`: the table joined with the list of
  names, one row per name, the value picked by a CASE; a row whose value is
  NULL is dropped, as `UNPIVOT` drops it.
- `sample 10%`: each row kept when a uniform random number falls under 10.

Which targets lack the clause is sqlglot's knowledge, asked of its generator
(`lacks`), not a list kept here. What has no such rewrite is refused under a
code of its own (`asql/stdlib/targets/unsupported.py`).
"""

from __future__ import annotations

import typing as t

from sqlglot import exp
from sqlglot.dialects.dialect import Dialect, no_pivot_sql, no_tablesample_sql

# On a `*` whose columns have to be listed: what made it so, for the message
# of ERR-TARGET-STAR-NEEDS-SCHEMA.
STAR_REASON_META = "asql_star_reason"
UNPIVOT_STAR = (
    "`*` after `unpivot` is every column but the unpivoted ones, which requires"
)

_NAMES = "_unpivot"
_REFUSES = (no_pivot_sql, no_tablesample_sql)


def lacks(target: str, node: type[exp.Expr]) -> bool:
    """Whether sqlglot's generator for `target` refuses every `node`."""
    try:
        generator = Dialect.get_or_raise(target).generator_class
    except ValueError:
        return False
    return generator.TRANSFORMS.get(node) in _REFUSES


def write_without_native(ast: exp.Expr, target: str) -> exp.Expr:
    """`ast` with each clause `target` lacks written as plain SQL."""
    for node, rewrite in _REWRITES.items():
        if lacks(target, node):
            for found in list(ast.find_all(node)):
                rewrite(found)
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


def _write_unpivot(pivot: exp.Pivot) -> None:
    source = pivot.parent
    parts = _unpivot_parts(pivot)
    if parts is None or not isinstance(source, (exp.Table, exp.Subquery)):
        return
    select = source.find_ancestor(exp.Select)
    if select is None or pivot.args.get("include_nulls"):
        return
    value, name, columns = parts
    alias = exp.to_identifier(source.alias_or_name, quoted=_quoted(source))

    base = source.copy()
    base.set("pivots", None)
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


def _write_percent_sample(sample: exp.TableSample) -> None:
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


_REWRITES: dict[type[exp.Expr], t.Callable[[t.Any], None]] = {
    exp.Pivot: _write_unpivot,
    exp.TableSample: _write_percent_sample,
}
