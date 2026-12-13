"""Steps written with what every target has.

`sample 10%` is `TABLESAMPLE` where the target has it, and elsewhere each
row kept when a uniform random number falls under 10. Which targets lack
the clause is sqlglot's knowledge, asked by having its generator write it
(`lacks`), not a list kept here.

What has no such rewrite is refused under a code of its own
(`asql/stdlib/targets/unsupported.py`).
"""

from __future__ import annotations

from sqlglot import exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.errors import ErrorLevel, UnsupportedError

from asql.errors import ASQLDialectError
from asql.stdlib.diagnostics.targets import TARGET_SAMPLE_NEEDS_ALIAS

# What sqlglot writes for a target that the target does not read: ClickHouse
# samples with `SAMPLE 0.1`, and only a table declared with a sampling key.
_WRITTEN_WRONG: frozenset[tuple[str, type[exp.Expr]]] = frozenset(
    {("clickhouse", exp.TableSample)}
)


def lacks(target: str, node: exp.Expr) -> bool:
    """Whether `target` has no clause for `node`: sqlglot's generator for it
    refuses to write it, or writes what the target does not read."""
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


def write_without_native(ast: exp.Expr, target: str) -> exp.Expr:
    """`ast` with each `sample N%` that `target` has no clause for written
    as a filter."""
    for sample in list(ast.find_all(exp.TableSample)):
        if lacks(target, sample):
            _write_percent_sample(sample, target)
    return ast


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


def _write_percent_sample(sample: exp.TableSample, target: str) -> None:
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
    if isinstance(source, exp.Table) and len(source.parts) > 1 and not source.alias:
        # `main.n.x` elsewhere in the query would name no subquery.
        name = exp.Table(**{k: source.args.get(k) for k in ("this", "db", "catalog")})
        raise ASQLDialectError.from_code(
            TARGET_SAMPLE_NEEDS_ALIAS, target=target, table=name.sql(dialect=target)
        )
    source.replace(
        exp.select(exp.Star())
        .from_(source.copy())
        .where(drawn)
        .subquery(_outward(source, "_sampled"))
    )
