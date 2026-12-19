"""ASQL custom expression types.

These extend SQLGlot's expression system with ASQL-specific AST nodes.
"""

from __future__ import annotations

import typing as t

from sqlglot import exp

__all__ = [
    "DatePart",
    "DayOfMonth",
    "DayOfWeek",
    "DayOfYear",
    "Definition",
    "FirstCharacters",
    "Largest",
    "LastCharacters",
    "Matches",
    "MonthOfYear",
    "OWN",
    "QuarterOfYear",
    "Smallest",
    "Spine",
    "TextContains",
    "TextEndsWith",
    "TextMatch",
    "TextStartsWith",
    "WeekOfYear",
]


class Spine(exp.Expression, exp.Func):
    """Mark a column for gap-filling spine treatment.

    Used in GROUP BY to indicate a column should have gap-filling applied:
    - spine by month(created_at) → GROUP BY Spine(month(created_at))
    - group by spine(month(created_at)), region → GROUP BY Spine(month(created_at)), region

    The spine transform processes these nodes to generate gap-filling CTEs.

    For date columns: generates date sequence (generate_series or equivalent)
    For categorical: generates DISTINCT values from data
    """

    arg_types = {"this": True}

    @property
    def output_name(self) -> str:
        """Return the output name for this spine column."""
        inner = self.this
        if isinstance(inner, exp.Alias):
            return inner.alias
        if hasattr(inner, "output_name"):
            return inner.output_name
        return ""


class Definition(exp.Expression):
    """A statement made only of `def` lines.

    Definitions produce no SQL; the parser registers them and drops this node
    from its result, as it does a `SET`.
    """

    arg_types = {"expressions": False}


# -- what ASQL spells and means itself -----------------------------------------
#
# Each spelling whose meaning ASQL owns parses to a node of its own, which a
# pass in `asql/stdlib/targets/` writes as each target's SQL for that
# meaning. sqlglot's nodes for the SQL functions of the same family
# (`Contains`, `RegexpLike`, `Greatest`, `Extract`, `Left`) are what a query
# that calls those functions holds; they are the database's and no target
# pass reads them.


class TextMatch(exp.Expression, exp.Binary, exp.Predicate):
    """`text contains value` and its kin: `value` is text, not a pattern,
    and its case counts. An operator at the level of a comparison."""


class TextContains(TextMatch):
    """`a contains b`."""


class TextStartsWith(TextMatch):
    """`a starts with b`."""


class TextEndsWith(TextMatch):
    """`a ends with b`."""


class Matches(exp.Expression, exp.Binary, exp.Predicate):
    """`text matches pattern`: the regular expression is found somewhere in
    the text."""


class Largest(exp.Expression, exp.Func):
    """`max(a, b)`: the largest of the values that are not NULL."""

    arg_types = {"this": True, "expressions": True}
    is_var_len_args = True
    _sql_names = ["MAX"]


class Smallest(exp.Expression, exp.Func):
    """`min(a, b)`: the smallest of the values that are not NULL."""

    arg_types = {"this": True, "expressions": True}
    is_var_len_args = True
    _sql_names = ["MIN"]


# Every part there is: a pass that writes one has all of them to write.
PartName = t.Literal["DAY", "DOY", "WEEK", "MONTH", "QUARTER", "DOW"]


class DatePart(exp.Expression, exp.Func):
    """A part of a date as a number, the same number on every database.
    `part` is the name of the field in the SQL standard's EXTRACT, or the
    one most databases give it."""

    arg_types = {"this": True}
    part: t.ClassVar[PartName]
    spelling: t.ClassVar[str]


class DayOfMonth(DatePart):
    _sql_names = ["DAY_OF_MONTH"]
    part = "DAY"
    spelling = "day of month"


class DayOfYear(DatePart):
    _sql_names = ["DAY_OF_YEAR"]
    part = "DOY"
    spelling = "day of year"


class WeekOfYear(DatePart):
    """The ISO 8601 week."""

    _sql_names = ["WEEK_OF_YEAR"]
    part = "WEEK"
    spelling = "week of year"


class MonthOfYear(DatePart):
    _sql_names = ["MONTH_OF_YEAR"]
    part = "MONTH"
    spelling = "month of year"


class QuarterOfYear(DatePart):
    _sql_names = ["QUARTER_OF_YEAR"]
    part = "QUARTER"
    spelling = "quarter of year"


class DayOfWeek(DatePart):
    """0 on Sunday to 6 on Saturday."""

    _sql_names = ["DAY_OF_WEEK"]
    part = "DOW"
    spelling = "day of week"


class FirstCharacters(exp.Expression, exp.Condition):
    """`text[:n]`: the first `n` characters."""

    arg_types = {"this": True, "expression": True}


class LastCharacters(exp.Expression, exp.Condition):
    """`text[-n:]`: the last `n` characters."""

    arg_types = {"this": True, "expression": True}


# Every class above: what a target pass writes, and nothing else is.
OWN: tuple[type[exp.Expr], ...] = (
    TextMatch,
    Matches,
    Largest,
    Smallest,
    DatePart,
    FirstCharacters,
    LastCharacters,
)
