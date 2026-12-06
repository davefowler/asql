"""`weeks_since` and the other date differences where the target's own
function does not count whole elapsed units."""

from __future__ import annotations

from sqlglot import exp


def _week_diffs(ast: exp.Expr) -> list[exp.DateDiff]:
    return [
        node
        for node in ast.find_all(exp.DateDiff)
        if node.text("unit").upper() == "WEEK"
    ]


def _replace(ast: exp.Expr, node: exp.Expr, new: exp.Expr) -> exp.Expr:
    if node is ast:
        return new
    node.replace(new)
    return ast


def transform_weeks_as_days(ast: exp.Expr) -> exp.Expr:
    """Whole weeks as whole days divided by 7, with integer division.

    BigQuery's DATE_DIFF(..., WEEK) counts the Sundays crossed (Saturday to
    Sunday is 1), which sqlglot refuses to print for a week difference, and
    SQLite has no week difference at all. The day difference is the one the
    target already gets for `days_since`, so it is valid for the same operands.
    """
    for node in _week_diffs(ast):
        days = node.copy()
        days.set("unit", exp.var("DAY"))
        ast = _replace(
            ast, node, exp.IntDiv(this=days, expression=exp.Literal.number(7))
        )
    return ast


def transform_mysql_date_diff(ast: exp.Expr) -> exp.Expr:
    """MySQL's DATEDIFF(a, b) takes no unit and returns days, so every unit
    but the day is TIMESTAMPDIFF(unit, b, a): the whole units elapsed."""
    for node in list(ast.find_all(exp.DateDiff)):
        unit = node.text("unit").upper()
        if unit and unit != "DAY":
            ast = _replace(
                ast,
                node,
                exp.TimestampDiff(
                    this=node.this.copy(),
                    expression=node.expression.copy(),
                    unit=exp.var(unit),
                ),
            )
    return ast


_SECONDS = {"SECOND": 1, "MINUTE": 60, "HOUR": 3600, "DAY": 86400, "WEEK": 604800}


def transform_postgres_date_diff(ast: exp.Expr) -> exp.Expr:
    """Whole seconds to weeks on PostgreSQL: truncate, then cast.

    sqlglot prints `CAST(EXTRACT(epoch FROM a - b) / 86400 AS BIGINT)`, and a
    PostgreSQL cast to BIGINT rounds: 40 hours came out as 2 days. Months and
    years, which it reads from AGE() as whole numbers, are left to it.
    """
    for node in list(ast.find_all(exp.DateDiff)):
        seconds = _SECONDS.get((node.text("unit") or "DAY").upper())
        if seconds is None:
            continue
        elapsed: exp.Expr = exp.Extract(
            this=exp.var("epoch"),
            expression=exp.Sub(
                this=exp.cast(node.this.copy(), exp.DataType.Type.TIMESTAMP),
                expression=exp.cast(
                    node.expression.copy(), exp.DataType.Type.TIMESTAMP
                ),
            ),
        )
        if seconds != 1:
            elapsed = exp.Div(this=elapsed, expression=exp.Literal.number(seconds))
        ast = _replace(
            ast,
            node,
            exp.cast(exp.func("TRUNC", elapsed), exp.DataType.Type.BIGINT),
        )
    return ast
