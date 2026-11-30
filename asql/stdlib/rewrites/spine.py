"""Spine transformation for explicit spine() expressions.

This module processes exp.Spine nodes in GROUP BY clauses and generates
gap-filling CTEs. It replaces the auto-detection approach with explicit
spine marking.

Usage:
    from orders spine by month(created_at) (sum(amount))
    from orders group by spine(month(created_at)), region (sum(amount))

Both syntaxes create Spine() wrapped columns in GROUP BY, which this
module processes to generate gap-filling CTEs.
"""

from __future__ import annotations

from sqlglot import exp

from asql.config import CompileSettings
from asql.errors import ASQLCompilationError
from asql.expressions import Spine
from asql.functions import week_trunc

# Import helpers from spine_helpers
from asql.stdlib.rewrites.spine_helpers import (
    DATE_TRUNC_FUNCTIONS,
    TRUNC_TO_INTERVAL,
    _get_source_column_from_trunc,
    build_date_spine,
    build_date_spine_from_data,
    build_distinct_values_spine,
    date_bounds_from_where,
    generate_spine_comment,
    spine_scope,
)
from asql.stdlib.targets.date_parts import week_start_of

_ROW_MARKER = "__asql_row"

# Which coarser units a finer unit's periods nest in exactly. Weeks straddle
# months, so a week spine cannot derive a month key (nor the reverse).
_NESTS_IN: dict[str, frozenset[str]] = {
    "hour": frozenset({"day", "week", "month", "quarter", "year"}),
    "day": frozenset({"week", "month", "quarter", "year"}),
    "week": frozenset(),
    "month": frozenset({"quarter", "year"}),
    "quarter": frozenset({"year"}),
    "year": frozenset(),
}
_UNIT_RANK = {u: i for i, u in enumerate(_NESTS_IN)}


class _SpineKey:
    """How a spined GROUP BY key is read once the spines drive the query.

    ``ref`` is the expression the projection and GROUP BY use in place of the
    key (a spine CTE column, or a truncation of a finer spine's column);
    ``key`` is the source-side expression it joins on; ``cte`` names the CTE
    this key owns, None when it is derived from another key's spine.
    """

    def __init__(
        self, ref: exp.Expr, inner: exp.Expr, key: exp.Expr, cte: str | None
    ) -> None:
        self.ref = ref
        self.inner = inner
        self.key = key
        self.cte = cte


def _derived_date_keys(
    spine_columns: list[tuple[str, exp.Expr, str | None, bool]],
) -> dict[int, int]:
    """Map the index of each date key to the index of the finest-grained date
    key on the same source column, when they differ.

    `spine by year(d), month(d)` wants every month with its year, not every
    year crossed with every month: the month spine alone drives the query and
    the year key is read off it. Raise when the units do not nest.
    """
    by_source: dict[str, list[int]] = {}
    for index, (_, inner, unit, is_date) in enumerate(spine_columns):
        source = _get_source_column_from_trunc(inner) if is_date and unit else None
        if source is not None and unit in _UNIT_RANK:
            by_source.setdefault(source.sql(), []).append(index)
    derived: dict[int, int] = {}
    for indexes in by_source.values():
        if len(indexes) < 2:
            continue
        finest = min(indexes, key=lambda i: _UNIT_RANK[spine_columns[i][2] or ""])
        fine_unit = spine_columns[finest][2] or ""
        for index in indexes:
            if index == finest:
                continue
            unit = spine_columns[index][2] or ""
            if unit not in _NESTS_IN[fine_unit]:
                raise ASQLCompilationError(
                    f"spine by {unit} and {fine_unit} of the same column: "
                    f"{fine_unit}s do not nest in {unit}s. Spine by one unit "
                    "and derive the other in the projection."
                )
            derived[index] = finest
    return derived


def transform_spine_expressions(
    stmt: exp.Expr,
    dialect: str,
    settings: CompileSettings,
) -> exp.Expr:
    """Transform Spine() expressions into gap-filling CTEs.

    Finds Spine(column) expressions in GROUP BY and generates:
    1. Date spine CTE (for date truncation columns)
    2. Categorical spine CTE (for other columns)
    3. LEFT JOIN to ensure all values appear in output

    Args:
        stmt: SQLGlot expression (typically a SELECT)
        dialect: Target SQL dialect (for generate_series syntax)
        settings: Compile settings (for comments, etc.)

    Returns:
        Transformed expression with spine CTEs
    """
    # A pipeline step after the aggregate block moves the block into a CTE, so the
    # Spine can sit in a nested SELECT rather than the root.
    for select in list(stmt.find_all(exp.Select)):
        group = select.args.get("group")
        if group is None or not any(_spine_of(g) for g in group.expressions):
            continue
        if select.find(exp.Rollup, exp.Cube):
            raise ASQLCompilationError(
                "spine cannot be combined with ROLLUP or CUBE; fill the gaps in "
                "one stage (`spine by ...`) and add the subtotals in the next"
            )
        _apply_spine_transform(select, _find_spine_columns(select), dialect, settings)
    if stmt.find(Spine):
        raise ASQLCompilationError(
            "spine(...) marks a `group by` key to fill gaps for; it cannot be "
            "used anywhere else"
        )
    return stmt


def _column_is_date(settings: CompileSettings, table: str, column: str) -> bool:
    """True when the schema types ``table.column`` as a DATE (not a timestamp)."""
    schema_table = settings.schema.get_table(table) if settings.schema else None
    schema_column = schema_table.get_column(column) if schema_table else None
    return bool(schema_column and (schema_column.type or "").upper() == "DATE")


def _spine_of(group_expr: exp.Expr) -> Spine | None:
    """The Spine node of a GROUP BY key, written bare or as `spine(...) as m`."""
    if isinstance(group_expr, Spine):
        return group_expr
    if isinstance(group_expr, exp.Alias) and isinstance(group_expr.this, Spine):
        return group_expr.this
    return None


def _find_spine_columns(
    stmt: exp.Expr,
) -> list[tuple[str, exp.Expr, str | None, bool]]:
    """Find Spine() expressions in GROUP BY.

    Returns list of tuples: (alias, inner_expr, trunc_unit, is_date)
    """
    results: list[tuple[str, exp.Expr, str | None, bool]] = []

    group_by = stmt.args.get("group")
    if not group_by:
        return results

    for i, group_expr in enumerate(group_by.expressions):
        spine_node = None
        alias = None

        # Handle Spine directly or wrapped in Alias
        if isinstance(group_expr, Spine):
            spine_node = group_expr
            alias = f"spine_col_{i}"
        elif isinstance(group_expr, exp.Alias):
            if isinstance(group_expr.this, Spine):
                spine_node = group_expr.this
                alias = group_expr.alias

        if spine_node is None:
            continue

        # Extract the inner expression from Spine
        inner_expr = spine_node.this
        if isinstance(inner_expr, exp.Alias):
            # `spine by month(x) as m`: the key is the expression, m its name
            alias = inner_expr.alias
            inner_expr = inner_expr.this
            spine_node.set("this", inner_expr)

        # Determine if this is a date truncation
        trunc_unit = _get_trunc_unit(inner_expr)
        is_date = trunc_unit is not None

        if alias is None:
            # Generate alias from inner expression
            if isinstance(inner_expr, exp.Column):
                alias = inner_expr.name
            elif isinstance(inner_expr, exp.Alias):
                alias = inner_expr.alias
            else:
                alias = f"spine_col_{i}"

        results.append((alias, inner_expr, trunc_unit, is_date))

    return results


def _get_trunc_unit(expr: exp.Expr) -> str | None:
    """Get the truncation unit if expr is a date truncation function."""
    if isinstance(expr, exp.Paren) and week_start_of(expr):
        return "week"

    # Hour gets a date spine; minute/second have no spine interval, so they fall
    # through to a categorical spine
    if isinstance(expr, exp.TimestampTrunc):
        ts_unit = expr.args.get("unit")
        if (
            isinstance(ts_unit, (exp.Literal, exp.Var))
            and ts_unit.this.lower() in TRUNC_TO_INTERVAL
        ):
            return ts_unit.this.lower()
        return None

    # Check for Anonymous function calls
    if isinstance(expr, exp.Anonymous):
        func_name = expr.name.lower() if expr.name else ""
        if func_name in DATE_TRUNC_FUNCTIONS:
            if func_name == "date_trunc":
                # DATE_TRUNC('month', col) - get unit from first arg
                if expr.expressions:
                    first_arg = expr.expressions[0]
                    if isinstance(first_arg, exp.Literal):
                        return first_arg.this.lower()
            else:
                return func_name

    # Check for DateTrunc expression
    if isinstance(expr, exp.DateTrunc):
        dt_unit = expr.args.get("unit")
        if isinstance(dt_unit, exp.WeekStart):
            return "week"
        if isinstance(dt_unit, (exp.Literal, exp.Var)):
            return dt_unit.this.lower()

    return None


def _apply_spine_transform(
    stmt: exp.Select,
    spine_columns: list[tuple[str, exp.Expr, str | None, bool]],
    dialect: str,
    settings: CompileSettings,
) -> exp.Expr:
    """Apply spine transformation to the statement.

    This is a simplified version that handles the most common cases.
    For complex queries, we delegate to the existing auto_spine machinery.
    """

    # Get existing CTEs
    existing_ctes = []
    with_clause = stmt.args.get("with_")
    if with_clause:
        existing_ctes = list(with_clause.expressions)

    spine_ctes = []
    spine_keys: list[_SpineKey] = []
    derived = _derived_date_keys(spine_columns)
    derived_pending: list[tuple[int, str, exp.Expr, exp.Expr]] = []

    # Where the spines read their values from: the query's own source and filter.
    from_clause = stmt.args.get("from_")
    source_table = ""
    if from_clause and isinstance(from_clause.this, exp.Table):
        source_table = from_clause.this.name
    joined = bool(stmt.args.get("joins"))
    scope = spine_scope(stmt)
    if scope is None:
        raise ASQLCompilationError(
            "spine needs a source to read its values from; start the query with `from`"
        )

    def add_spine(alias: str, select: exp.Expr, comment: dict[str, object]) -> None:
        if settings.include_transpilation_comments:
            select.add_comments([generate_spine_comment(comment)])
        spine_ctes.append(
            exp.CTE(
                this=select,
                alias=exp.TableAlias(this=exp.to_identifier(f"{alias}_spine")),
            )
        )

    for index, (alias, inner_expr, trunc_unit, is_date) in enumerate(spine_columns):
        spine_alias = f"{alias}_spine"
        # Distinct from any source column so the join/ON conditions stay unambiguous.
        spine_col = f"{alias}_key"
        key_expr = inner_expr

        if is_date and trunc_unit:
            source_col = _get_source_column_from_trunc(inner_expr)
            week_start = week_start_of(inner_expr)
            if source_col is not None:
                # Explicit truncation, so the join key matches the spine's DATE_TRUNC
                # whatever month()/week() themselves compile to.
                if week_start:
                    # Sunday weeks shift the truncation; the spine side is
                    # retargeted to match.
                    key_expr = week_trunc(source_col.copy(), week_start)
                else:
                    key_expr = exp.func(
                        "DATE_TRUNC", exp.Literal.string(trunc_unit), source_col.copy()
                    )
            source_col_name = (
                source_col.name if isinstance(source_col, exp.Column) else None
            )
            if index in derived:
                # Read off the finer spine on the same column, built below.
                derived_pending.append(
                    (derived[index], trunc_unit, inner_expr, key_expr)
                )
                continue

            # The range: the query's own bounds on the column, else the data's.
            min_date, max_date, max_exclusive = None, None, False
            if source_col_name:
                min_date, max_date, max_exclusive = date_bounds_from_where(
                    stmt,
                    exp.column(
                        source_col_name,
                        table=(isinstance(source_col, exp.Column) and source_col.table)
                        or (source_table if joined else None),
                    ),
                    column_is_date=_column_is_date(
                        settings, source_table, source_col_name
                    ),
                )
            bounded = min_date is not None and max_date is not None
            if min_date is not None and max_date is not None:
                spine_select = build_date_spine(
                    spine_col,
                    trunc_unit,
                    min_date,
                    max_date,
                    dialect,
                    max_exclusive=max_exclusive,
                    week_start=week_start,
                )
            else:
                spine_select = build_date_spine_from_data(
                    spine_col,
                    trunc_unit,
                    source_col if source_col is not None else exp.column(alias),
                    scope,
                    dialect,
                    week_start=week_start,
                )
            add_spine(
                alias,
                spine_select,
                {
                    "alias": alias,
                    "is_date": True,
                    "trunc_unit": trunc_unit,
                    "source_column": source_col_name,
                    "source_table": source_table,
                    "needs_data_bounds": not bounded,
                },
            )
        else:
            # Every distinct value of the key in the source.
            add_spine(
                alias,
                build_distinct_values_spine(spine_col, inner_expr, scope),
                {
                    "alias": alias,
                    "is_date": False,
                    "source_column": inner_expr.sql(),
                    "source_table": source_table,
                },
            )
        spine_keys.append(
            _SpineKey(
                exp.column(spine_col, table=spine_alias),
                inner_expr,
                key_expr,
                spine_alias,
            )
        )

    built = {key.cte: key for key in spine_keys}
    for finest_index, unit, inner_expr, key_expr in derived_pending:
        finest = built[f"{spine_columns[finest_index][0]}_spine"]
        week_start = week_start_of(inner_expr)
        ref = (
            week_trunc(finest.ref.copy(), week_start)
            if week_start
            else exp.func("DATE_TRUNC", exp.Literal.string(unit), finest.ref.copy())
        )
        spine_keys.append(_SpineKey(ref, inner_expr, key_expr, None))

    # Combine CTEs
    all_ctes = existing_ctes + spine_ctes

    # Create new WITH clause, preserving recursive flag from original
    recursive = with_clause.args.get("recursive") if with_clause else False
    new_with = exp.With(expressions=all_ctes, recursive=recursive)

    # Update the statement
    stmt.set("with_", new_with)

    _rewire_to_spines(stmt, spine_keys)
    return stmt


def _rewire_to_spines(stmt: exp.Select, spine_keys: list[_SpineKey]) -> None:
    """Make the spines drive the query so empty periods survive.

    FROM <spines, cross joined> LEFT JOIN <original source> ON <keys match AND WHERE>.
    The WHERE moves into the ON: left as a WHERE it would discard the NULL-extended
    rows the spine exists to produce. Spined keys in the projection and GROUP BY
    read from the spine column; COUNT(*) counts matched source rows only.
    """
    ref_by_sql = {key.inner.sql(): key.ref for key in spine_keys}

    group = stmt.args["group"]

    def _key(g: exp.Expr) -> exp.Expr:
        spine = _spine_of(g)
        if spine is None:
            return g
        ref = ref_by_sql[spine.this.sql()].copy()
        return exp.alias_(ref, g.alias) if isinstance(g, exp.Alias) else ref

    group.set("expressions", [_key(g) for g in group.expressions])

    projections = list(stmt.expressions)
    for position, projection in enumerate(projections):
        top_ref = ref_by_sql.get(projection.sql())
        if top_ref is not None:
            # A bare key column keeps its output name rather than the spine's.
            name = projection.alias_or_name
            projections[position] = (
                exp.alias_(top_ref.copy(), name) if name else top_ref.copy()
            )
            continue
        for node in list(projection.find_all(exp.Expr)):
            # `spine(x) as m` keeps its Spine wrapper in the projection
            key_sql = node.this.sql() if isinstance(node, Spine) else node.sql()
            ref = ref_by_sql.get(key_sql)
            if ref is not None and node.find_ancestor(exp.AggFunc) is None:
                node.replace(ref.copy())
    stmt.set("expressions", projections)
    for clause in ("order", "having", "qualify"):
        modifier = stmt.args.get(clause)
        for node in list(modifier.find_all(exp.Expr)) if modifier else []:
            ref = ref_by_sql.get(node.sql())
            if ref is not None and node.find_ancestor(exp.AggFunc) is None:
                node.replace(ref.copy())
    source = stmt.args["from_"].this
    joins = stmt.args.get("joins") or []
    counts = [
        count
        for count in stmt.find_all(exp.Count)
        if isinstance(count.this, exp.Star) and count.find_ancestor(exp.Select) is stmt
    ]
    qualifier = source.alias_or_name if not joins else ""
    if counts and qualifier:
        # COUNT(*) would count the NULL-extended row of an empty period, and
        # COUNT(<key>) misses a NULL categorical key; count a marker column
        # that is never NULL on the source side instead.
        marked = exp.select(
            exp.Star(), exp.alias_(exp.Literal.number(1), _ROW_MARKER)
        ).from_(source.copy())
        source = exp.Subquery(
            this=marked,
            alias=exp.TableAlias(this=exp.to_identifier(qualifier)),
        )
        for count in counts:
            count.set("this", exp.column(_ROW_MARKER, table=qualifier))
    elif counts:
        # Joined or unnamed sources: the first key is NULL only on the
        # NULL-extended rows (and for a NULL categorical key).
        for count in counts:
            count.set("this", spine_keys[0].key.copy())
    if joins:
        source.set("joins", joins)
        source = exp.Subquery(this=source)
    # Null-safe so a NULL categorical key keeps its rows instead of vanishing.
    on: exp.Expr = exp.and_(
        *[exp.NullSafeEQ(this=key.ref.copy(), expression=key.key) for key in spine_keys]
    )
    where = stmt.args.get("where")
    if where is not None:
        on = exp.and_(on, where.this)
        stmt.set("where", None)

    spine_tables = [exp.to_table(key.cte) for key in spine_keys if key.cte]
    stmt.set("from_", exp.From(this=spine_tables[0]))
    stmt.set(
        "joins",
        [exp.Join(this=t, kind="CROSS") for t in spine_tables[1:]]
        + [exp.Join(this=source, kind="LEFT", on=on)],
    )
