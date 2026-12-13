"""The units of time ASQL knows, in one table.

Every piece of date syntax reads it: the truncations (`month(d)`), the
differences (`months_since(d)`, `months_between(a, b)`, `months(b - a)`,
`datediff(b, a, month)`), the relative dates (`3 months ago`, `d + 3
months`) and the target passes that write them as SQL. A unit added here is
a unit in all of them.
"""

from __future__ import annotations

import dataclasses
import decimal

from sqlglot import exp


@dataclasses.dataclass(frozen=True)
class Unit:
    """One unit of time.

    A unit is a number of `seconds` (a day is 24 hours, a week seven days)
    or a number of calendar `months` (a quarter is three, a year twelve):
    never both.
    """

    name: str
    seconds: int = 0
    months: int = 0

    @property
    def plural(self) -> str:
        return self.name + "s"

    @property
    def key(self) -> str:
        """The name sqlglot's nodes carry: `MONTH`."""
        return self.name.upper()

    @property
    def clock(self) -> bool:
        """Finer than a day: it takes and gives a timestamp, not a date."""
        return 0 < self.seconds < 86400

    def interval(self, number: str) -> exp.Interval:
        """`number` of this unit as an interval. Quarters are written as
        months, which every target has an interval of."""
        if self.name == "quarter":
            months = decimal.Decimal(number) * self.months
            if months != months.to_integral_value():
                from asql.errors import ASQLCompilationError
                from asql.stdlib.diagnostics.dates import QUARTERS_NOT_WHOLE_MONTHS

                raise ASQLCompilationError.from_code(
                    QUARTERS_NOT_WHOLE_MONTHS,
                    number=number,
                    months=format(months.normalize(), "f"),
                )
            # Never an exponent: `30`, not `3E+1`.
            return MONTH.interval(format(months.to_integral_value(), "f"))
        # A structured unit lets sqlglot write INTERVAL '7' DAY (BigQuery,
        # MySQL, Trino) or INTERVAL '7 DAY' (PostgreSQL).
        return exp.Interval(this=exp.Literal.string(number), unit=exp.var(self.key))


SECOND = Unit("second", seconds=1)
MINUTE = Unit("minute", seconds=60)
HOUR = Unit("hour", seconds=3600)
DAY = Unit("day", seconds=86400)
WEEK = Unit("week", seconds=604800)
MONTH = Unit("month", months=1)
QUARTER = Unit("quarter", months=3)
YEAR = Unit("year", months=12)

# Coarsest last.
UNITS: tuple[Unit, ...] = (SECOND, MINUTE, HOUR, DAY, WEEK, MONTH, QUARTER, YEAR)
BY_KEY: dict[str, Unit] = {unit.key: unit for unit in UNITS}
# `day` and `days` → the unit.
BY_WORD: dict[str, Unit] = {
    word: unit for unit in UNITS for word in (unit.name, unit.plural)
}
