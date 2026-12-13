"""Word operators: expression syntax that is not a function call.

Infix operators sit at comparison precedence (`name contains 'x'`); prefix
operators take the operand that follows (`day of week created_at`).
"""

from __future__ import annotations

from sqlglot import exp

from asql import expressions as own
from asql.core import Plugin

plugin = Plugin("asql.operators")

# =============================================================================
# String matching: contains, starts with, ends with (and case-insensitive i-)
# =============================================================================


_MATCHES: dict[str, tuple[type[exp.Expr], str]] = {
    "contains": (own.TextContains, "has the value somewhere in it"),
    "starts with": (own.TextStartsWith, "begins with the value"),
    "ends with": (own.TextEndsWith, "ends with the value"),
}


def _text_match(spelling: str, insensitive: bool) -> None:
    """Register `left <spelling> right`: the text of `right`, as written,
    found in `left`. `asql.stdlib.targets.text_match` writes the SQL."""
    node, what = _MATCHES[spelling]

    @plugin.operator(
        ("i" if insensitive else "") + spelling,
        doc=f"The text {what}, "
        + (
            "ignoring case."
            if insensitive
            else "in the same case. `%` and `_` in the value are those characters."
        ),
        example=f"from users where email {'i' if insensitive else ''}{spelling} "
        "'example'",
        category="string",
    )
    def build(left: exp.Expr, right: exp.Expr) -> exp.Expr:
        if insensitive:
            left, right = exp.Lower(this=left), exp.Lower(this=right)
        return node(this=left, expression=right)


for _spelling in _MATCHES:
    _text_match(_spelling, insensitive=False)
    _text_match(_spelling, insensitive=True)


@plugin.operator(
    "matches",
    doc="The text matches a regular expression (not a LIKE pattern).",
    example="from users where name matches '^J.*'",
    category="string",
)
def _matches(left: exp.Expr, right: exp.Expr) -> exp.Expr:
    """`name matches '^J.*'`: a regular expression, not a LIKE pattern,
    found anywhere in the text. A REGEXP_LIKE written as SQL is the
    database's function, and another node."""
    return own.Matches(this=left, expression=right)


# =============================================================================
# Date parts: `month of year d` extracts a number (`month(d)` truncates)
# =============================================================================


def _part_example(spelling: str) -> str:
    return f"from orders select id, {spelling} created_at as {spelling.split()[0]}"


def _part(node: type[own.DatePart]) -> None:
    spelling = node.spelling

    @plugin.operator(
        spelling,
        position="prefix",
        doc=(node.__doc__ or f"{spelling.capitalize()} of a date, as a number.")
        .strip()
        .replace("\n", " "),
        example=_part_example(spelling),
    )
    def build(operand: exp.Expr) -> exp.Expr:
        return node(this=operand)

    if node is own.DayOfWeek:
        return  # `day_of_week(d)` is registered with the functions
    # The call form: `month_of_year(d)`.
    plugin.builder(
        node.sql_name(),
        lambda args: build(*args),
        category="date",
        args=["date"],
        returns="integer",
        doc=f"{spelling.capitalize()} of a date, as a number: the call form "
        f"of `{spelling} d`.",
        example=f"from orders select id, {node.sql_name().lower()}(created_at) "
        f"as {spelling.split()[0]}",
    )


for _node in (
    own.DayOfWeek,
    own.DayOfMonth,
    own.DayOfYear,
    own.WeekOfYear,
    own.MonthOfYear,
    own.QuarterOfYear,
):
    _part(_node)
