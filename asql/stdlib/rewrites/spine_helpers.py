"""Spine generation helpers.

This module contains helper functions for generating spine CTEs used for
gap-filling in GROUP BY queries.

Contains:
- Date spine generation (generate_series, etc.)
- Categorical spine generation (DISTINCT values or explicit values)
- Utility functions for extracting bounds and detecting date truncations
"""

from __future__ import annotations

import re
import typing as t
from datetime import date, timedelta
from typing import Any

import sqlglot
from sqlglot import exp

from asql.errors import ASQLDialectError
from asql.functions import ALIAS_FUNC_META, unit_function_arg
from asql.stdlib.targets.date_parts import retarget_spine_weeks

_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# Date truncation function names
DATE_TRUNC_FUNCTIONS = {
    "year",
    "month",
    "week",
    "day",
    "hour",
    "quarter",
    "date_trunc",
}


# Map truncation unit to interval for generate_series
TRUNC_TO_INTERVAL = {
    "year": "1 year",
    "month": "1 month",
    "week": "1 week",
    "day": "1 day",
    "hour": "1 hour",
    "quarter": "3 months",
}


def generate_spine_comment(metadata: dict[str, Any]) -> str:
    """Generate a descriptive comment for a spine CTE.

    Args:
        metadata: Dict with keys: alias, is_date, trunc_unit, explicit_values,
                  source_column, source_table, needs_data_bounds

    Returns:
        Comment text (without /* */ markers - SQLGlot adds those)
    """
    alias = metadata.get("alias", "column")
    is_date = metadata.get("is_date", False)
    trunc_unit = metadata.get("trunc_unit")
    explicit_values = metadata.get("explicit_values")
    source_column = metadata.get("source_column")
    source_table = metadata.get("source_table", "table")
    needs_data_bounds = metadata.get("needs_data_bounds", False)

    if explicit_values:
        # Explicit values from guarantee()
        values_preview = explicit_values[:3]
        if len(explicit_values) > 3:
            values_str = ", ".join(f"'{v}'" for v in values_preview) + ", ..."
        else:
            values_str = ", ".join(f"'{v}'" for v in values_preview)
        return f"Guaranteed values for {alias}: [{values_str}]"

    if is_date and trunc_unit:
        # Date spine
        col_ref = source_column or alias
        if needs_data_bounds:
            return (
                f"Date spine for {trunc_unit}({col_ref}) - range from data MIN to MAX"
            )
        else:
            return f"Date spine for {trunc_unit}({col_ref}) - ensures all {trunc_unit}s in range appear"

    # Categorical spine (DISTINCT values)
    col_ref = source_column or alias
    return f"All distinct values of '{col_ref}' from {source_table}"


def _get_source_column_from_trunc(trunc_expr: exp.Expr) -> exp.Expr | None:
    """Extract the source column from a date truncation expression."""
    expr_ = trunc_expr
    if isinstance(expr_, exp.Alias):
        expr_ = expr_.this

    if ALIAS_FUNC_META in expr_.meta:
        return unit_function_arg(expr_)

    if isinstance(expr_, (exp.Anonymous, exp.Func)):
        # Handle date_trunc('unit', column) - column is second argument
        if hasattr(expr_, "name") and expr_.name and expr_.name.lower() == "date_trunc":
            if len(expr_.expressions) > 1:
                return expr_.expressions[1]

        # Handle functions like MONTH(column), YEAR(column) where arg is in expressions
        if expr_.expressions:
            return expr_.expressions[0]

        # Handle SQLGlot's typed date functions (Month, Year, etc.) where arg is in .this
        if hasattr(expr_, "this") and expr_.this is not None:
            return expr_.this

    return None


def _columns_match(expr1: exp.Expr, expr2: exp.Expr) -> bool:
    """Check if two expressions refer to the same column."""
    if isinstance(expr1, exp.Column) and isinstance(expr2, exp.Column):
        if expr1.table and expr2.table and expr1.table != expr2.table:
            return False
        return expr1.name == expr2.name
    return expr1.sql() == expr2.sql()


def date_bounds_from_where(
    stmt: exp.Expr,
    column_expr: exp.Expr,
    column_is_date: bool = False,
) -> tuple[exp.Expr | None, exp.Expr | None, bool]:
    """Extract date bounds from the query's own WHERE for a column expression.

    Looks for conditions like:
    - col >= '2024-01-01' (min bound)
    - col <= '2024-12-31' (max bound)
    - col BETWEEN '2024-01-01' AND '2024-12-31' (both bounds)

    Returns (min, max, max_exclusive). A date-literal `<` bound is shifted a
    day earlier here; a timestamp (or other non-date) `<` bound is returned as
    written with ``max_exclusive`` True, for the series builder to end before.
    A strict `>` shifts a day later only when the column is known to be a
    DATE (``column_is_date``): a timestamp column has rows later that day.
    """
    where = stmt.args.get("where") if isinstance(stmt, exp.Select) else None
    if not where:
        return None, None, False

    min_date: exp.Expr | None = None
    max_date: exp.Expr | None = None
    max_exclusive = False

    def bound(node: exp.Expr, day_offset: int = 0) -> exp.Expr | None:
        """A date-literal bound, shifted by ``day_offset`` days; None when
        ``node`` is not a literal (e.g. a column or parameter).

        The shift is computed here and emitted as a plain DATE literal, so it is
        valid in every dialect's series generator. Only date literals shift; a
        timestamp bound stays as written.
        """
        iso: str | None = None
        if (
            isinstance(node, exp.Date)
            and isinstance(node.this, exp.Literal)
            or (
                isinstance(node, exp.Cast)
                and isinstance(node.this, exp.Literal)
                and node.to.is_type(exp.DataType.Type.DATE)
            )
        ):
            iso = node.this.this
        elif not (
            isinstance(node, (exp.Literal, exp.Cast))
            or (isinstance(node, exp.Timestamp) and isinstance(node.this, exp.Literal))
        ):
            return None
        if iso is None or not _ISO_DATE.match(iso):
            return node.copy()
        shifted = date.fromisoformat(iso) + timedelta(days=day_offset)
        return exp.cast(exp.Literal.string(shifted.isoformat()), exp.DataType.Type.DATE)

    def check_condition(node: exp.Expr) -> None:
        nonlocal min_date, max_date, max_exclusive

        if isinstance(node, (exp.GTE, exp.GT)):
            if _columns_match(node.this, column_expr):
                shift = 1 if isinstance(node, exp.GT) and column_is_date else 0
                min_date = bound(node.expression, shift)
        elif isinstance(node, (exp.LTE, exp.LT)):
            if _columns_match(node.this, column_expr):
                # A strict `<` ends the day before: `< @2024-04-01` has no April.
                strict = isinstance(node, exp.LT)
                max_date = bound(node.expression, -1 if strict else 0)
                max_exclusive = strict and not _is_date_literal(node.expression)
        elif isinstance(node, exp.Between):
            if _columns_match(node.this, column_expr):
                min_date = bound(node.args["low"])
                max_date = bound(node.args["high"])
        elif isinstance(node, exp.And):
            check_condition(node.this)
            check_condition(node.expression)

    check_condition(where.this)
    return min_date, max_date, max_exclusive


def _is_date_literal(node: exp.Expr) -> bool:
    """A literal DATE (`@2024-01-01`), as opposed to a timestamp or expression."""
    if isinstance(node, exp.Date) and isinstance(node.this, exp.Literal):
        return bool(_ISO_DATE.match(node.this.this))
    return (
        isinstance(node, exp.Cast)
        and isinstance(node.this, exp.Literal)
        and node.to.is_type(exp.DataType.Type.DATE)
        and bool(_ISO_DATE.match(node.this.this))
    )


# Where a template takes a node. They parse as plain columns (and the alias as
# a plain name) in every dialect, and are swapped for syntax trees, so nothing
# the user wrote is ever printed into SQL text and read back.
_LO, _HI, _ALIAS = "__asql_lo__", "__asql_hi__", "__asql_alias__"
_MIN_D, _MAX_D = "min_d", "max_d"
# Targets with no table function that generates a series of dates.
_NO_SERIES = frozenset({"mysql", "sqlite", "tsql"})


def _series_end(trunc_unit: str, dialect: str, exclusive: bool) -> str:
    """Template for the last value of the series: the upper bound itself, or
    for an exclusive bound the period just before it (one second earlier,
    truncated)."""
    if not exclusive:
        return _HI
    if dialect == "bigquery":
        return (
            f"TIMESTAMP_TRUNC(TIMESTAMP_SUB(TIMESTAMP({_HI}), INTERVAL 1 SECOND), "
            f"{trunc_unit.upper()})"
        )
    if dialect == "snowflake":
        return f"DATE_TRUNC('{trunc_unit}', DATEADD(second, -1, {_HI}))"
    return f"DATE_TRUNC('{trunc_unit}', {_HI}::timestamp - INTERVAL '1 second')"


def _series_template(trunc_unit: str, dialect: str, end: str, source: str = "") -> str:
    """The dialect's series generator from `_LO` to `end`, one row per period.

    ``trunc_unit`` comes from the fixed set of unit functions and the interval
    from ``TRUNC_TO_INTERVAL``; ``source`` is a relation to read the bounds
    from, for the dialects that can.
    """
    interval = TRUNC_TO_INTERVAL.get(trunc_unit, "1 day")
    # Sub-day periods need a timestamp series; a date series has no hours.
    t = "timestamp" if trunc_unit == "hour" else "date"

    if dialect == "bigquery":
        if trunc_unit == "hour":
            return (
                f"SELECT DISTINCT TIMESTAMP_TRUNC(d, HOUR) AS {_ALIAS} "
                f"FROM UNNEST(GENERATE_TIMESTAMP_ARRAY(TIMESTAMP({_LO}), "
                f"TIMESTAMP({end}), INTERVAL 1 HOUR)) AS d"
            )
        return (
            f"SELECT DISTINCT DATE_TRUNC(d, {trunc_unit.upper()}) AS {_ALIAS} "
            f"FROM UNNEST(GENERATE_DATE_ARRAY({_LO}, DATE({end}))) AS d"
        )
    if dialect == "snowflake":
        step = f"DATE_TRUNC('{trunc_unit}', DATEADD({trunc_unit}, SEQ4(), {_LO}::{t}))"
        return (
            f"SELECT DISTINCT {step} AS {_ALIAS} "
            f"FROM TABLE(GENERATOR(ROWCOUNT => 10000)) WHERE {step} <= {end}"
        )
    if dialect in _NO_SERIES:
        raise ASQLDialectError(
            f"A date spine needs a series generator, which {dialect} does not "
            "have: join a calendar table instead, or spine a column whose "
            "values exist in the data (`spine by region`)."
        )
    series = (
        f"generate_series(DATE_TRUNC('{trunc_unit}', {_LO}::{t})::{t}, "
        f"{end}::{t}, INTERVAL '{interval}')"
    )
    if dialect == "duckdb":
        return (
            f"SELECT DATE_TRUNC('{trunc_unit}', d) AS {_ALIAS} "
            f"FROM {source}{series} AS t(d)"
        )
    # PostgreSQL, Redshift and generic SQL
    return (
        f"SELECT DATE_TRUNC('{trunc_unit}', d::{t}) AS {_ALIAS} "
        f"FROM {source}{series} AS d"
    )


def _build(
    template: str,
    dialect: str,
    alias: str,
    week_start: str | None,
    **nodes: exp.Expr,
) -> exp.Expr:
    """Parse a template and put the alias and ``nodes`` in their places.

    The week retargeting runs on the template alone, before any of the
    user's expressions are in the tree.
    """
    tree = sqlglot.parse_one(template, dialect=dialect or None)
    if week_start:
        tree = retarget_spine_weeks(tree, week_start)
    for aliased in tree.find_all(exp.Alias):
        if aliased.alias == _ALIAS:
            aliased.set("alias", exp.to_identifier(alias))

    def fill(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Column) and not node.table and node.name in nodes:
            return nodes[node.name].copy()
        return node

    return tree.transform(fill)


def build_date_spine(
    alias: str,
    trunc_unit: str,
    min_date: exp.Expr,
    max_date: exp.Expr,
    dialect: str | None = None,
    max_exclusive: bool = False,
    week_start: str | None = None,
) -> exp.Expr:
    """A date spine with explicit bounds.

    Uses generate_series (or equivalent) to create every period between the
    bounds. An hour spine is a timestamp series; the others are date series.
    ``max_exclusive`` ends the series in the period before ``max_date``.
    """
    name = dialect.lower() if dialect else ""
    end = _series_end(trunc_unit, name, max_exclusive)
    return _build(
        _series_template(trunc_unit, name, end),
        name,
        alias,
        week_start,
        **{_LO: min_date, _HI: max_date},
    )


def build_date_spine_from_data(
    alias: str,
    trunc_unit: str,
    column: exp.Expr,
    scope: exp.Select,
    dialect: str | None = None,
    week_start: str | None = None,
) -> exp.Expr:
    """A date spine running from the MIN to the MAX of ``column`` in ``scope``.

    ``scope`` is the query's own source and filter (see ``spine_scope``).
    """
    name = dialect.lower() if dialect else ""
    lowest = exp.Min(this=column.copy())
    highest = exp.Max(this=column.copy())

    if name in ("postgres", "redshift", "duckdb"):
        # These can read the series bounds from a relation.
        spine = _build(
            _series_template(trunc_unit, name, _HI, source="bounds, "),
            name,
            alias,
            week_start,
            **{_LO: exp.column(_MIN_D), _HI: exp.column(_MAX_D)},
        )
        bounds = scope.copy().select(
            exp.alias_(lowest, _MIN_D), exp.alias_(highest, _MAX_D), append=False
        )
        return t.cast(exp.Select, spine).with_("bounds", as_=bounds)

    # Every other dialect: the bounds are scalar subqueries over the data.
    lo: exp.Expr = scope.copy().select(lowest, append=False).subquery()
    hi: exp.Expr = scope.copy().select(highest, append=False).subquery()
    if name == "bigquery":
        wrap = exp.Timestamp if trunc_unit == "hour" else exp.Date
        lo, hi = wrap(this=lo), wrap(this=hi)
    return build_date_spine(alias, trunc_unit, lo, hi, dialect, week_start=week_start)


def build_distinct_values_spine(
    alias: str, value: exp.Expr, scope: exp.Select
) -> exp.Expr:
    """A categorical spine: every distinct ``value`` in ``scope``."""
    return (
        scope.copy()
        .select(exp.alias_(value.copy(), exp.to_identifier(alias)), append=False)
        .distinct()
    )


def spine_scope(stmt: exp.Select) -> exp.Select | None:
    """The rows a spine's values are read from: the query's first source and
    its WHERE. None when the query has no source."""
    from_ = stmt.args.get("from_")
    if from_ is None:
        return None
    scope = exp.Select().from_(from_.this.copy())
    where = stmt.args.get("where")
    if where is not None and where.this is not None:
        scope = scope.where(where.this.copy())
    return scope
