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


_MATCHES: dict[str, tuple[type[exp.Expr], str]] = {
    "contains": (exp.Contains, "has the value somewhere in it"),
    "starts with": (exp.StartsWith, "begins with the value"),
    "ends with": (exp.EndsWith, "ends with the value"),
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
    found anywhere in the text. `full_match=False` says so on the node: a
    REGEXP_LIKE written as SQL says nothing, and is the database's."""
    return exp.RegexpLike(this=left, expression=right, full_match=False)


# =============================================================================
# Date parts: `month of year d` extracts a number (`month(d)` truncates)
# =============================================================================


def _part_example(spelling: str) -> str:
    return f"from orders select id, {spelling} created_at as {spelling.split()[0]}"


@plugin.operator(
    "day of week",
    position="prefix",
    example=_part_example("day of week"),
)
def _day_of_week(operand: exp.Expr) -> exp.Expr:
    """The day of the week of a date, as a number: 0 is Sunday, 6 Saturday.

    sqlglot's DayOfWeek counts from 1 unless told otherwise, and adjusts the
    target's own function to the node's convention.
    """
    return exp.DayOfWeek(this=operand, zero_based=True)


def _extract(spelling: str, part: str) -> None:
    @plugin.operator(
        spelling,
        position="prefix",
        doc=f"{spelling.capitalize()} of a date, as a number.",
        example=_part_example(spelling),
    )
    def build(operand: exp.Expr) -> exp.Expr:
        if part == "WEEK":
            # The ISO 8601 week. `EXTRACT(WEEK FROM d)` is the database's.
            return exp.WeekOfYear(this=operand)
        return exp.Extract(this=exp.var(part), expression=operand)

    # The call form: `month_of_year(d)`.
    plugin.builder(
        spelling.replace(" ", "_").upper(),
        lambda args: build(*args),
        category="date",
        args=["date"],
        returns="integer",
        doc=f"{spelling.capitalize()} of a date, as a number: the call form "
        f"of `{spelling} d`.",
        example=f"from orders select id, {spelling.replace(' ', '_')}(created_at) "
        f"as {spelling.split()[0]}",
    )


_extract("day of month", "DAY")
_extract("day of year", "DOY")
_extract("week of year", "WEEK")
_extract("month of year", "MONTH")
_extract("quarter of year", "QUARTER")
