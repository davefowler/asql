"""Date differences: whole elapsed units on the targets in `WHOLE_UNITS`.

`days_since(x)`, `months_until(x)` and `datediff(end, start, unit)` count the
whole units elapsed from start to end, truncated toward zero: 36 hours is 1
day, Jan 31 to Feb 1 is 0 months, Dec 31 to Jan 1 is 0 years. The targets'
own functions disagree (DuckDB's, Snowflake's and Redshift's DATEDIFF count
the unit boundaries crossed; a PostgreSQL cast rounds), so each target gets
the SQL that produces that meaning:

- Seconds to weeks come from the elapsed time, divided with truncation.
- Months are the month boundaries crossed, less one when the later instant
  is earlier in its month (day and time of day) than the earlier one is in
  its own; years are whole months divided by 12.

Not the same on every target: sub-second remainders (some engines count
second boundaries), the session time zone a zoned value is read in, and the
integer type of the result.
"""

from __future__ import annotations

import dataclasses
import typing as t

from sqlglot import exp

from asql import date_differences, units
from asql.core.targets import TargetTable
from asql.errors import ASQLDialectError

ELAPSED_SECONDS = {unit.key: unit.seconds for unit in units.UNITS if unit.seconds}
CALENDAR_MONTHS = {unit.key: unit.months for unit in units.UNITS if unit.months}
UNITS = date_differences.DATE_DIFF_UNITS

Binary = t.Callable[[exp.Expr, exp.Expr], exp.Expr]
Unary = t.Callable[[exp.Expr], exp.Expr]


def unit_of(node: exp.DateDiff) -> str:
    """The unit in upper case; a difference with no unit is in days."""
    return (node.text("unit") or "DAY").upper()


def _native(node: exp.Expr) -> exp.Expr:
    """A DATEDIFF this pass wrote for the target to evaluate as its own (a
    piece of a whole-unit difference, or one the target already counts that
    way): not to be rewritten again."""
    return t.cast(exp.Expr, date_differences.mark(node, date_differences.TARGET))


def is_native(node: exp.Expr) -> bool:
    """Whether a DATEDIFF is one this pass left to the target."""
    return date_differences.counts(node) == date_differences.TARGET


def _number(value: int) -> exp.Expr:
    return exp.Literal.number(value)


# DateTrunc's constructor is untyped in sqlglot.
_date_trunc: t.Callable[..., exp.Expr] = exp.DateTrunc


def _var_diff(unit: str) -> Binary:
    """The target's own DATEDIFF, which sqlglot spells for it."""
    return lambda end, start: _native(
        exp.DateDiff(this=end.copy(), expression=start.copy(), unit=exp.var(unit))
    )


def _truncated(dividend: exp.Expr, divisor: int) -> exp.Expr:
    return exp.func(
        "TRUNC", exp.Div(this=dividend, expression=_number(divisor), typed=False)
    )


def _integer_division(dividend: exp.Expr, divisor: int) -> exp.Expr:
    return exp.IntDiv(this=dividend, expression=_number(divisor))


def _same(operand: exp.Expr) -> exp.Expr:
    return operand.copy()


@dataclasses.dataclass(frozen=True)
class _Target:
    """How one target spells the pieces a whole-unit difference is made of."""

    # (end, start) → elapsed seconds; None when `native` covers those units.
    seconds: Binary | None
    # (dividend, divisor) → quotient truncated toward zero.
    divide: t.Callable[[exp.Expr, int], exp.Expr]
    # (end, start) → month boundaries crossed.
    months: Binary
    # x → how far x is into its month, as something that orders.
    in_month: Unary
    # x → x as a value that compares with the other operand.
    instant: Unary = _same
    # (unit, end, start) → whole seconds-to-weeks units, when the target has
    # a function that already means that.
    native: t.Callable[[str, exp.Expr, exp.Expr], exp.Expr] | None = None

    def whole_months(self, end: exp.Expr, start: exp.Expr) -> exp.Expr:
        """Month boundaries crossed, less the month that is not complete."""
        later = exp.GT(this=self.instant(end), expression=self.instant(start))
        earlier = exp.LT(this=self.instant(end), expression=self.instant(start))
        short = exp.LT(this=self.in_month(end), expression=self.in_month(start))
        long = exp.GT(this=self.in_month(end), expression=self.in_month(start))
        incomplete = (
            exp.Case()
            .when(exp.and_(later, short), _number(1))
            .when(exp.and_(earlier, long), exp.Neg(this=_number(1)))
            .else_(_number(0))
        )
        return exp.paren(exp.Sub(this=self.months(end, start), expression=incomplete))

    def whole_units(self, unit: str, end: exp.Expr, start: exp.Expr) -> exp.Expr:
        if unit in CALENDAR_MONTHS:
            months = self.whole_months(end, start)
            return (
                months
                if unit == "MONTH"
                else self.divide(months, CALENDAR_MONTHS[unit])
            )
        if self.native is not None:
            return self.native(unit, end, start)
        assert self.seconds is not None
        seconds = self.seconds(end, start)
        if unit == "SECOND":
            return seconds
        return self.divide(seconds, ELAPSED_SECONDS[unit])


def _microseconds_into_month(operand: Unary) -> Unary:
    """DATEDIFF(MICROSECOND, DATE_TRUNC('MONTH', x), x): at this grain a
    boundary count is the elapsed time."""

    def in_month(x: exp.Expr) -> exp.Expr:
        return _native(
            exp.DateDiff(
                this=operand(x),
                expression=_date_trunc(
                    this=operand(x), unit=exp.Literal.string("MONTH")
                ),
                unit=exp.var("MICROSECOND"),
            )
        )

    return in_month


def _timestamp(x: exp.Expr) -> exp.Expr:
    return exp.cast(x.copy(), exp.DataType.Type.TIMESTAMP)


# DuckDB: DATE_SUB(part, start, end) is the number of complete parts between
# the two values for seconds to weeks (a day is 24 hours). For months
# it counts Jan 31 → Feb 29 as complete because Feb 29 ends its month, so
# months use the boundary count (DATE_DIFF) and the rule above.
_DUCKDB = _Target(
    seconds=None,
    # Written out: sqlglot spells a TimestampDiff in days as hours `// 24`.
    native=lambda unit, end, start: exp.Anonymous(
        this="DATE_SUB",
        expressions=[exp.Literal.string(unit), start.copy(), end.copy()],
    ),
    divide=_integer_division,  # `//` truncates toward zero
    months=_var_diff("MONTH"),
    in_month=_microseconds_into_month(_timestamp),
)

# Snowflake and Redshift: DATEDIFF(part, start, end) counts the part's
# boundaries crossed (on Snowflake DATEDIFF(year, '2020-12-31', '2021-01-01')
# is 1; Redshift's reference says as much in those words). In seconds
# that is the elapsed time up to the sub-second remainder, and `/` then TRUNC
# is truncation on both (Redshift's sqlglot spelling divides as DOUBLE).
_SNOWFLAKE = _Target(
    seconds=_var_diff("SECOND"),
    divide=_truncated,
    months=_var_diff("MONTH"),
    in_month=_microseconds_into_month(_same),
)


def _bigint_truncated(dividend: exp.Expr, divisor: int) -> exp.Expr:
    return exp.cast(_truncated(dividend, divisor), exp.DataType.Type.BIGINT)


# Redshift's DATEDIFF returns BIGINT; sqlglot spells the division for it as
# DOUBLE PRECISION, so the truncated quotient is cast back to BIGINT.
_REDSHIFT = dataclasses.replace(_SNOWFLAKE, divide=_bigint_truncated)


def _bigquery_timestamp(x: exp.Expr) -> exp.Expr:
    if isinstance(x, exp.CurrentTimestamp):
        return x.copy()
    return exp.cast(x.copy(), exp.DataType.Type.TIMESTAMPTZ)


def _bigquery_datetime(x: exp.Expr) -> exp.Expr:
    return exp.cast(x.copy(), exp.DataType.Type.DATETIME)


# BigQuery: the DIFF functions take one operand type each, so both sides are
# cast (CAST accepts DATE, DATETIME, TIMESTAMP and STRING). TIMESTAMP_DIFF in
# SECOND is the elapsed seconds; DIV is integer division, truncating toward
# zero. DATETIME_DIFF counts the part boundaries crossed, which is the
# month count wanted, and in MICROSECOND from DATETIME_TRUNC(x, MONTH) it is
# the position in the month.
_BIGQUERY = _Target(
    seconds=lambda end, start: exp.TimestampDiff(
        this=_bigquery_timestamp(end),
        expression=_bigquery_timestamp(start),
        unit=exp.var("SECOND"),
    ),
    divide=_integer_division,
    months=lambda end, start: exp.DatetimeDiff(
        this=_bigquery_datetime(end),
        expression=_bigquery_datetime(start),
        unit=exp.var("MONTH"),
    ),
    in_month=lambda x: exp.DatetimeDiff(
        this=_bigquery_datetime(x),
        expression=exp.DatetimeTrunc(this=_bigquery_datetime(x), unit=exp.var("MONTH")),
        unit=exp.var("MICROSECOND"),
    ),
    instant=_bigquery_datetime,
)


def _strftime(fmt: str, x: exp.Expr) -> exp.Expr:
    return exp.func("STRFTIME", exp.Literal.string(fmt), x.copy())


def _sqlite_integer(fmt: str, x: exp.Expr) -> exp.Expr:
    return exp.cast(_strftime(fmt, x), exp.DataType.Type.INT)


def _sqlite_month_number(x: exp.Expr) -> exp.Expr:
    return exp.Add(
        this=exp.Mul(this=_sqlite_integer("%Y", x), expression=_number(12)),
        expression=_sqlite_integer("%m", x),
    )


# SQLite has no date difference. strftime('%s', x) is x in whole seconds
# since 1970 (JULIANDAY differences are floating point: seven days can come
# out as 6.999...), and `/` between integers truncates toward zero. The
# position in the month is the zero-padded text 'DD HH:MM:SS.SSS'.
_SQLITE = _Target(
    seconds=lambda end, start: exp.paren(
        exp.Sub(
            this=_sqlite_integer("%s", end), expression=_sqlite_integer("%s", start)
        )
    ),
    divide=lambda dividend, divisor: exp.Div(
        this=dividend, expression=_number(divisor), typed=True
    ),
    months=lambda end, start: exp.paren(
        exp.Sub(
            this=exp.paren(_sqlite_month_number(end)),
            expression=exp.paren(_sqlite_month_number(start)),
        )
    ),
    in_month=lambda x: _strftime("%d %H:%M:%f", x),
    instant=lambda x: exp.func("JULIANDAY", x.copy()),
)


def _mysql(unit: str, end: exp.Expr, start: exp.Expr) -> exp.Expr:
    """TIMESTAMPDIFF(unit, start, end) is the whole units elapsed: MySQL
    takes the month difference and drops one when the end's day and time are
    before the start's (`TIMESTAMPDIFF(MONTH, '2012-05-31', '2012-06-30')` is
    0), and seconds to weeks come from the elapsed seconds. DATEDIFF(a, b),
    which sqlglot prints, is the calendar dates crossed, whatever the unit.
    """
    return exp.TimestampDiff(
        this=end.copy(), expression=start.copy(), unit=exp.var(unit)
    )


def _postgres(unit: str, end: exp.Expr, start: exp.Expr) -> exp.Expr | None:
    """Seconds to weeks: the epoch of the difference, truncated, then cast.

    sqlglot prints `CAST(EXTRACT(epoch FROM a - b) / 86400 AS BIGINT)`, and a
    PostgreSQL cast to BIGINT rounds: 40 hours came out as 2 days. Months and
    years it reads from AGE(), which is the whole-month rule already (AGE of
    Jan 31 to Feb 29 is 29 days), so they are left to it.
    """
    seconds = ELAPSED_SECONDS.get(unit)
    if unit == "QUARTER":
        # sqlglot's `years * 4 + months / 3` is rounded by the cast.
        return _bigint_truncated(_var_diff("MONTH")(end, start), 3)
    if seconds is None:
        return None
    elapsed: exp.Expr = exp.Extract(
        this=exp.var("epoch"),
        expression=exp.Sub(this=_timestamp(end), expression=_timestamp(start)),
    )
    if seconds != 1:
        elapsed = exp.Div(this=elapsed, expression=_number(seconds))
    return exp.cast(exp.func("TRUNC", elapsed), exp.DataType.Type.BIGINT)


def _call(name: str, *args: exp.Expr | str) -> exp.Expr:
    return exp.Anonymous(
        this=name,
        expressions=[
            exp.Literal.string(arg) if isinstance(arg, str) else arg for arg in args
        ],
    )


def _month_number(year: Unary, month: Unary) -> Binary:
    """`(year(end) * 12 + month(end)) - (year(start) * 12 + month(start))`:
    the month boundaries crossed, where no function of the target counts
    them."""

    def number(x: exp.Expr) -> exp.Expr:
        return exp.paren(
            exp.Add(
                this=exp.Mul(this=year(x), expression=_number(12)),
                expression=month(x),
            )
        )

    return lambda end, start: exp.paren(
        exp.Sub(this=number(end), expression=number(start))
    )


def _typed_division(dividend: exp.Expr, divisor: int) -> exp.Expr:
    return exp.Div(this=dividend, expression=_number(divisor), typed=True)


# Trino (and Presto, Athena): date_diff(unit, a, b) is in whole units, but
# by adding months to the start with the day clamped, so Jan 31 to Feb 29 is
# a month there; the months are counted here from the year and month
# numbers. A DATE takes no 'second', so both sides are TIMESTAMPs; `/`
# between BIGINTs is integer division, truncating toward zero (Trino
# documentation, "Date and time functions" and "Mathematical operators").
_TRINO = _Target(
    seconds=lambda end, start: _native(
        exp.DateDiff(
            this=_timestamp(end), expression=_timestamp(start), unit=exp.var("SECOND")
        )
    ),
    divide=_typed_division,
    months=_month_number(
        lambda x: exp.Year(this=x.copy()), lambda x: exp.Month(this=x.copy())
    ),
    in_month=lambda x: _native(
        exp.DateDiff(
            this=_timestamp(x),
            expression=_date_trunc(
                this=_timestamp(x), unit=exp.Literal.string("MONTH")
            ),
            unit=exp.var("MILLISECOND"),
        )
    ),
    instant=_timestamp,
)

# SQL Server: DATEDIFF counts the datepart boundaries crossed (Transact-SQL
# reference, DATEDIFF: "the count of the specified datepart boundaries
# crossed"). In seconds that is the elapsed time; DATEDIFF_BIG, since an INT
# of seconds overflows after 68 years. `/` between integers truncates toward
# zero. The start of a month is DATEADD(MONTH, DATEDIFF(MONTH, 0, x), 0),
# which every version has (DATETRUNC is 2022's).
_TSQL = _Target(
    seconds=lambda end, start: _call(
        "DATEDIFF_BIG", exp.var("SECOND"), start.copy(), end.copy()
    ),
    divide=_typed_division,
    months=_var_diff("MONTH"),
    in_month=lambda x: _call(
        "DATEDIFF_BIG",
        exp.var("MILLISECOND"),
        _call(
            "DATEADD",
            exp.var("MONTH"),
            _call("DATEDIFF", exp.var("MONTH"), _number(0), x.copy()),
            _number(0),
        ),
        x.copy(),
    ),
)

# ClickHouse: dateDiff counts the unit boundaries crossed ("the count of the
# specified unit boundaries crossed between the startdate and the enddate",
# ClickHouse reference, dateDiff), which in seconds is the elapsed time;
# intDiv truncates toward zero.
_CLICKHOUSE = _Target(
    seconds=_var_diff("SECOND"),
    divide=lambda dividend, divisor: _call("intDiv", dividend, _number(divisor)),
    months=_var_diff("MONTH"),
    in_month=lambda x: _native(
        exp.DateDiff(
            this=x.copy(),
            expression=_call("toStartOfMonth", x.copy()),
            unit=exp.var("SECOND"),
        )
    ),
)


def _oracle_date(x: exp.Expr) -> exp.Expr:
    return exp.cast(x.copy(), exp.DataType.Type.DATE)


# Oracle has no date difference. A DATE there has a time of day, and one
# DATE less another is the days between them as a NUMBER (Oracle Database
# SQL Language Reference, "Datetime/Interval Arithmetic"): times 86400 and
# rounded, the elapsed seconds. TRUNC(n) truncates toward zero, and
# TRUNC(d, 'MM') is the start of the month.
_ORACLE = _Target(
    seconds=lambda end, start: exp.func(
        "ROUND",
        exp.Mul(
            this=exp.paren(
                exp.Sub(this=_oracle_date(end), expression=_oracle_date(start))
            ),
            expression=_number(86400),
        ),
    ),
    divide=_truncated,
    months=_month_number(
        lambda x: exp.Extract(this=exp.var("YEAR"), expression=_oracle_date(x)),
        lambda x: exp.Extract(this=exp.var("MONTH"), expression=_oracle_date(x)),
    ),
    in_month=lambda x: exp.paren(
        exp.Sub(this=_oracle_date(x), expression=_call("TRUNC", _oracle_date(x), "MM"))
    ),
    instant=_oracle_date,
)


def _unix_timestamp(x: exp.Expr) -> exp.Expr:
    return _call("UNIX_TIMESTAMP", x.copy())


# Spark and Databricks: unix_timestamp(x) is x in whole seconds since 1970
# for a date, a timestamp or text; `div` is integral division, truncating
# toward zero; trunc(x, 'MM') is the first day of x's month (Spark SQL
# built-in functions: unix_timestamp, div, trunc). Their DATEDIFF with a
# unit is not relied on: months_between and datediff differ between them.
_SPARK = _Target(
    seconds=lambda end, start: exp.paren(
        exp.Sub(this=_unix_timestamp(end), expression=_unix_timestamp(start))
    ),
    divide=_integer_division,
    months=_month_number(
        lambda x: exp.Year(this=x.copy()), lambda x: exp.Month(this=x.copy())
    ),
    in_month=lambda x: exp.paren(
        exp.Sub(
            this=_unix_timestamp(x),
            expression=_unix_timestamp(_call("TRUNC", x.copy(), "MM")),
        )
    ),
    instant=_timestamp,
)

# (unit, end, start) → the whole units elapsed, or None where the target's
# own difference, as sqlglot prints it, is that already. A target that is
# not here is refused: its DATEDIFF may count the boundaries crossed, and
# the SQL standard has no date difference to fall back on.
WHOLE_UNITS: TargetTable[t.Callable[[str, exp.Expr, exp.Expr], exp.Expr | None]] = (
    TargetTable(
        "A date difference in whole units",
        {
            "duckdb": _DUCKDB.whole_units,
            "snowflake": _SNOWFLAKE.whole_units,
            "redshift": _REDSHIFT.whole_units,
            "bigquery": _BIGQUERY.whole_units,
            "sqlite": _SQLITE.whole_units,
            "mysql": _mysql,
            "postgres": _postgres,
            ("trino", "presto", "athena"): _TRINO.whole_units,
            ("tsql", "fabric"): _TSQL.whole_units,
            "clickhouse": _CLICKHOUSE.whole_units,
            "oracle": _ORACLE.whole_units,
            ("spark", "databricks"): _SPARK.whole_units,
        },
    )
)


# Calls that give a new value each time they are evaluated, by any target's
# name for them. `now()` and CURRENT_TIMESTAMP are one value per statement
# everywhere; PostgreSQL's clock_timestamp() and timeofday(), MySQL's
# SYSDATE() and SQL Server's SYSDATETIME() family read the clock at each call.
_VOLATILE_CALLS = frozenset(
    {
        "RANDOM",
        "RAND",
        "RANDN",
        "RANDOMBLOB",
        "SETSEED",
        "UUID",
        "UUIDV4",
        "UUIDV7",
        "UUID_STRING",
        "GEN_RANDOM_UUID",
        "GENERATE_UUID",
        "UUID_GENERATE_V4",
        "NEWID",
        "CLOCK_TIMESTAMP",
        "TIMEOFDAY",
        "SYSDATE",
        "SYSDATETIME",
        "SYSTIMESTAMP",
        "NEXTVAL",
    }
)


def why_not_repeatable(operand: exp.Expr) -> str | None:
    """Why an operand cannot be written more than once, or None if it can.

    A column, a literal, `now()` (one value per statement on every target)
    and any expression of them give the same value each time they are
    evaluated; repeating one costs time, not meaning.
    """
    for node in operand.walk():
        if isinstance(node, (exp.Subquery, exp.Select)):
            return "a subquery, which would run each time"
        if isinstance(node, (exp.Rand, exp.Randn, exp.Uuid)) or (
            isinstance(node, exp.Func)
            and (
                node.name if isinstance(node, exp.Anonymous) else node.sql_name()
            ).upper()
            in _VOLATILE_CALLS
        ):
            return "a different value each time it is evaluated"
    return None


def _repeats(unit: str, target: str) -> bool:
    """Months and years are spelled with each operand several times over
    (twice on PostgreSQL, six to eight times elsewhere; once on MySQL)."""
    if unit not in CALENDAR_MONTHS or target == "mysql":
        return False
    return not (target == "postgres" and unit == "YEAR")


# Set on the SQL of a difference that repeats its operands: how many such
# differences stand inside one another, this one included.
_DEPTH_META = "asql_repeated_depth"
_MAX_DEPTH = 2


def _check_repeatable(unit: str, target: str, *operands: exp.Expr) -> int:
    """Refuse an operand that cannot be written more than once, or that
    would multiply: each level of a month difference inside another's operand
    is some seven times the SQL. Returns the depth reached."""
    depth = 1
    for operand in operands:
        reason = why_not_repeatable(operand)
        written = operand.sql(dialect="asql")
        if reason is not None:
            raise ASQLDialectError(
                f"A difference in {unit.lower()}s on {target} evaluates each "
                f"value more than once, and `{written}` is {reason}. Compute "
                f"it in an earlier step (`select ..., {written} as x`) and "
                "take the difference of that column."
            )
        inner = max(
            (node.meta.get(_DEPTH_META, 0) for node in operand.walk()), default=0
        )
        depth = max(depth, inner + 1)
    if depth > _MAX_DEPTH:
        raise ASQLDialectError(
            f"Differences in months or years inside one another, "
            f"{depth} deep: on {target} each one writes its values several "
            "times, so the SQL multiplies at every level. Compute the inner "
            "difference in an earlier step (`select ..., datediff(end, start, "
            "month) as x`) and use that column."
        )
    return depth


def transform_whole_unit_differences(ast: exp.Expr, target: str) -> exp.Expr:
    """Replace each date difference in a unit ASQL defines with the target's
    SQL for the whole units elapsed. Other units (`quarter`, `millisecond`)
    stay the target's own difference function.

    Innermost first: a difference inside another's operand is rewritten
    before the outer one copies that operand into its own SQL.
    """
    for node in reversed(list(ast.find_all(exp.DateDiff))):
        unit = unit_of(node)
        end, start = node.this, node.expression
        spelled: exp.Expr | None
        depth = 0
        if unit not in UNITS:
            if target != "mysql" or node.args.get("unit") is None:
                continue
            # sqlglot's MySQL DATEDIFF(a, b) is days whatever the unit;
            # TIMESTAMPDIFF takes one.
            spelled = _mysql(unit, end, start)
        elif is_native(node):
            continue
        else:
            whole_units = WHOLE_UNITS.of(target, node)
            if _repeats(unit, target):
                depth = _check_repeatable(unit, target, end, start)
            spelled = whole_units(unit, end, start)
        if spelled is None:
            # The target's own function is the whole-unit count already.
            _native(node)
            node.meta[_DEPTH_META] = depth
            continue
        spelled.comments = node.comments
        spelled.meta[_DEPTH_META] = depth
        if node is ast:
            ast = spelled
        else:
            node.replace(spelled)
    return ast
