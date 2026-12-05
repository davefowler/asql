"""Word operators: expression syntax that is not a function call.

Infix operators sit at comparison precedence (`name contains 'x'`); prefix
operators take the operand that follows (`day of week created_at`).
"""

from __future__ import annotations

from sqlglot import exp

from asql.core import Plugin

plugin = Plugin("asql.operators")

# =============================================================================
# String matching: contains, starts with, ends with (and case-insensitive i-)
# =============================================================================


def _like(spelling: str, before: str, after: str, insensitive: bool) -> None:
    """Register `left <spelling> right` as LIKE with the pattern wrapped in
    `before` / `after` wildcards."""

    @plugin.operator(spelling)
    def build(left: exp.Expr, right: exp.Expr) -> exp.Expr:
        pattern: exp.Expr
        if isinstance(right, exp.Literal) and right.is_string:
            pattern = exp.Literal.string(f"{before}{right.this}{after}")
        else:
            parts = [
                *([exp.Literal.string(before)] if before else []),
                right,
                *([exp.Literal.string(after)] if after else []),
            ]
            pattern = exp.Concat(expressions=parts) if len(parts) > 1 else right
        return (exp.ILike if insensitive else exp.Like)(this=left, expression=pattern)


_like("contains", "%", "%", insensitive=False)
_like("icontains", "%", "%", insensitive=True)
_like("starts with", "", "%", insensitive=False)
_like("istarts with", "", "%", insensitive=True)
_like("ends with", "%", "", insensitive=False)
_like("iends with", "%", "", insensitive=True)


@plugin.operator("matches")
def _matches(left: exp.Expr, right: exp.Expr) -> exp.Expr:
    """`name matches '^J.*'`: a regular expression, not a LIKE pattern."""
    return exp.RegexpLike(this=left, expression=right)


# =============================================================================
# Date parts: `month of year d` extracts a number (`month(d)` truncates)
# =============================================================================


@plugin.operator("day of week", position="prefix")
def _day_of_week(operand: exp.Expr) -> exp.Expr:
    """The day of the week of a date, as a number: 0 is Sunday, 6 Saturday.

    sqlglot's DayOfWeek counts from 1 unless told otherwise, and adjusts the
    target's own function to the node's convention.
    """
    return exp.DayOfWeek(this=operand, zero_based=True)


def _extract(spelling: str, part: str) -> None:
    @plugin.operator(
        spelling, position="prefix", doc=f"The {spelling} of a date, as a number."
    )
    def build(operand: exp.Expr) -> exp.Expr:
        return exp.Extract(this=exp.var(part), expression=operand)


_extract("day of month", "DAY")
_extract("day of year", "DOY")
_extract("week of year", "WEEK")
_extract("month of year", "MONTH")
_extract("quarter of year", "QUARTER")
