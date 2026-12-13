"""Date parts, truncation and time zones in each target's SQL.

`DATES` is the one table of how each target gives ASQL's meaning of them:

- `month of year d`, `day of year d`, ...: the part as a number.
- `week of year d`: the ISO 8601 week (weeks start on Monday; week 1 holds
  the year's first Thursday), whatever the database's own week number is.
- `day of week d`: 0 (Sunday) to 6, whatever the session's first day is.
- `month(d)`, `week(d)`, ...: the start of the unit.

A target that is not in the table gets the SQL standard's EXTRACT for the
fields the standard has and is refused the rest. Also here: the BigQuery
rewrites that need the type of a date, and spine week alignment.
"""

from __future__ import annotations

import contextlib
import dataclasses
import typing as t

from sqlglot import exp
from sqlglot.errors import OptimizeError
from sqlglot.optimizer.annotate_types import annotate_types
from sqlglot.optimizer.qualify_columns import qualify_columns

from asql.core.targets import TargetTable
from asql.dialect import ASQL
from asql.errors import ASQLDialectError
from asql.functions import ALIAS_FUNC_META, unit_function_arg, week_trunc
from asql.stdlib.diagnostics.dates import RELATIVE_DATE_TYPE_UNKNOWN
from asql.stdlib.diagnostics.targets import (
    TARGET_CALENDAR_INTERVAL_TYPE_UNKNOWN,
    TARGET_NO_TIME_ZONES,
    TARGET_UNSUPPORTED,
)
from asql.stdlib.targets import written
from asql.stdlib.targets.sqlglot_schema_adapter import to_sqlglot_schema

if t.TYPE_CHECKING:
    from asql.core import Context

_CALENDAR_UNITS = frozenset({"MONTH", "QUARTER", "YEAR"})
# sqlglot's BigQuery types: TIMESTAMP is TIMESTAMPTZ, DATETIME is the naive TIMESTAMP.
_TIMESTAMP_TYPES = frozenset({exp.DType.TIMESTAMPTZ, exp.DType.TIMESTAMPLTZ})
_CALENDAR_SAFE_TYPES = frozenset(
    {exp.DType.DATE, exp.DType.DATETIME, exp.DType.TIMESTAMP}
)
_TYPED_ID = "asql_typed_node"


def week_start_of(trunc: exp.Expr) -> str | None:
    """Start day (`monday`/`sunday`) of a node built by a week function, else None."""
    if isinstance(trunc, exp.Paren) and ALIAS_FUNC_META in trunc.meta:
        return "sunday"
    unit = trunc.args.get("unit")
    return unit.name.lower() if isinstance(unit, exp.WeekStart) else None


def transform_timezone_source(stmt: exp.Expr) -> exp.Expr:
    """MySQL's CONVERT_TZ needs the source zone; DATETIME values carry none, so UTC."""
    for node in stmt.find_all(exp.ConvertTimezone):
        if node.args.get("source_tz") is None:
            node.set("source_tz", exp.Literal.string("UTC"))
    return stmt


def _operand_type(node: exp.Expr) -> exp.DataType | None:
    """A truncation returns its argument's type; sqlglot leaves it untyped."""
    if isinstance(node, exp.ConvertTimezone):
        # BigQuery writes it as TIMESTAMP(DATETIME(ts, zone)).
        return exp.DataType.build("TIMESTAMPTZ")
    if node.type is not None and node.type.this != exp.DType.UNKNOWN:
        return node.type
    if isinstance(node, (exp.DateTrunc, exp.TimestampTrunc, exp.Paren)):
        return _operand_type(node.this)
    return None


def types_on_copy(
    stmt: exp.Expr, nodes: list[exp.Expr], schema: t.Any, dialect: str = "bigquery"
) -> list[exp.DataType | None]:
    """`dialect`'s types of `nodes`, read from a column-qualified copy of `stmt`.

    Qualifying the copy lets sqlglot type bare columns while the emitted SQL
    keeps them as written; expanding its stars carries a table's types
    through `SELECT *` CTEs and subqueries, which every `where` stage makes.
    """
    for i, node in enumerate(nodes):
        node.meta[_TYPED_ID] = i
    typed = stmt.copy()
    for node in nodes:
        del node.meta[_TYPED_ID]
    sg_schema = to_sqlglot_schema(schema, dialect=dialect)
    # Unresolvable columns stay UNKNOWN.
    with contextlib.suppress(OptimizeError):
        qualify_columns(typed, schema=sg_schema or {}, expand_stars=True)
    annotate_types(typed, schema=sg_schema, dialect=dialect)
    found = {
        node.meta[_TYPED_ID]: _operand_type(node)
        for node in typed.walk()
        if _TYPED_ID in node.meta
    }
    return [found[i] for i in range(len(nodes))]


def _is_relative_date(node: exp.Expr) -> bool:
    """`now()`, `N units ago` or `N units from now`, as the parser builds them."""
    if isinstance(node, exp.Paren):
        return _is_relative_date(node.this)
    if isinstance(node, (exp.Add, exp.Sub)):
        return isinstance(node.expression, exp.Interval) and _is_relative_date(
            node.this
        )
    return isinstance(node, exp.CurrentTimestamp)


def transform_bigquery_relative_date_comparisons(
    stmt: exp.Expr, schema: t.Any, ctx: Context | None = None
) -> exp.Expr:
    """Count a relative date from today when BigQuery compares it with a DATE.

    `7 days ago` is a TIMESTAMP and BigQuery has no `DATE >= TIMESTAMP` or
    `DATETIME >= TIMESTAMP`, so against a DATE it counts from CURRENT_DATE and
    against a DATETIME from CURRENT_DATETIME(). Only relative dates move;
    comparing a DATE with another TIMESTAMP is left for BigQuery to reject.
    A column whose type is not known is compared as written, with a warning:
    that is right for a TIMESTAMP column only.
    """
    pairs: list[tuple[exp.Expr, exp.Expr]] = []
    for cmp in stmt.find_all(exp.GT, exp.GTE, exp.LT, exp.LTE, exp.EQ, exp.NEQ):
        left, right = cmp.this, cmp.expression
        if _is_relative_date(left) and not _is_relative_date(right):
            pairs.append((left, right))
        elif _is_relative_date(right) and not _is_relative_date(left):
            pairs.append((right, left))
    for between in stmt.find_all(exp.Between):
        if not _is_relative_date(between.this):
            for bound in (between.args["low"], between.args["high"]):
                if _is_relative_date(bound):
                    pairs.append((bound, between.this))
    if not pairs:
        return stmt

    others = list({id(other): other for _, other in pairs}.values())
    types = dict(
        zip(
            (id(o) for o in others),
            types_on_copy(stmt, others, schema),
            strict=True,
        )
    )
    for relative, other in pairs:
        dtype = types[id(other)]
        if dtype is None:
            if ctx is not None and other.find(exp.Column) is not None:
                # What to cast is the whole operand: `a + b`, not `a`.
                written = other.sql(dialect=ASQL)
                # ASQL may spell a call as an operator (`a ?? b`), so
                # anything but a plain column is wrapped.
                if not isinstance(other, (exp.Column, exp.Paren)):
                    written = f"({written})"
                ctx.warn(RELATIVE_DATE_TYPE_UNKNOWN, node=other, column=written)
            continue
        today: type[exp.Expr]
        if dtype.this == exp.DType.DATE:
            today = exp.CurrentDate
        elif dtype.this in (exp.DType.DATETIME, exp.DType.TIMESTAMP):
            today = exp.CurrentDatetime
        else:
            continue
        for now in list(relative.find_all(exp.CurrentTimestamp)):
            now.replace(today())
    return stmt


def transform_bigquery_calendar_intervals(stmt: exp.Expr, schema: t.Any) -> exp.Expr:
    """Route BigQuery TIMESTAMP ± MONTH/QUARTER/YEAR through DATETIME.

    BigQuery type-checks `ts - INTERVAL 1 MONTH` and then rejects it at run
    time; DATE and DATETIME accept it. An unknown type is an error: a DATE
    wrapped as a TIMESTAMP stops comparing with DATE columns.
    """
    targets = [
        node
        for node in stmt.find_all(exp.Add, exp.Sub)
        if isinstance(node.expression, exp.Interval)
        and node.expression.text("unit").upper() in _CALENDAR_UNITS
    ]
    if not targets:
        return stmt

    operand_types = types_on_copy(stmt, [node.this for node in targets], schema)
    for node, dtype in zip(targets, operand_types, strict=True):
        if dtype is not None and dtype.this in _CALENDAR_SAFE_TYPES:
            continue
        if dtype is None or dtype.this not in _TIMESTAMP_TYPES:
            raise ASQLDialectError.from_code(
                TARGET_CALENDAR_INTERVAL_TYPE_UNKNOWN,
                node=node,
                operand=node.this.sql("bigquery"),
            )
        shifted = node.__class__(
            this=exp.func("DATETIME", node.this.copy()),
            expression=node.expression.copy(),
        )
        node.replace(exp.func("TIMESTAMP", shifted))
    return stmt


def retarget_spine_weeks(spine: exp.Expr, start: str) -> exp.Expr:
    """Make a generated spine's week truncation use `start`, matching the query side."""
    for node in list(spine.find_all(exp.DateTrunc, exp.TimestampTrunc)):
        unit = node.args["unit"]
        if isinstance(unit, exp.WeekStart) or unit.name.upper() == "WEEK":
            node.replace(week_trunc(node.this, start))
    return spine


def transform_timestamp_literals(ast: exp.Expr) -> exp.Expr:
    """Spell `@2024-01-03T06:00:00` as a cast where `TIMESTAMP('…')` is not a
    function: PostgreSQL and Redshift have the type but no such function."""
    for node in list(ast.find_all(exp.Timestamp)):
        if isinstance(node.this, exp.Literal) and node.args.get("zone") is None:
            node.replace(exp.cast(node.this.copy(), exp.DataType.Type.TIMESTAMP))
    return ast


# =============================================================================
# How each target writes a date part, a truncation and a time zone
# =============================================================================

Part = t.Callable[[str, exp.Expr], exp.Expr | None]
Unary = t.Callable[[exp.Expr], exp.Expr]
# (unit, the day a week starts on, operand) → the start of the unit.
Trunc = t.Callable[[str, str, exp.Expr], exp.Expr | None]


@dataclasses.dataclass(frozen=True)
class _Dates:
    """How one target writes dates. None: as sqlglot prints the node."""

    # (part, operand) → the part as a number; the part WEEK is the ISO week.
    part: Part
    # operand → 0 (Sunday) to 6.
    day_of_week: Unary | None = None
    trunc: Trunc | None = None
    # `created_at::UTC` can be written.
    zones: bool = True


def _number(value: int) -> exp.Expr:
    return exp.Literal.number(value)


def _text(value: str) -> exp.Expr:
    return exp.Literal.string(value)


def _extract(**renamed: str) -> Part:
    """EXTRACT, with the parts the target names differently."""

    def part(name: str, operand: exp.Expr) -> exp.Expr | None:
        if name not in renamed:
            return None
        return exp.Extract(this=exp.var(renamed[name]), expression=operand)

    return part


def _named_functions(name: str, operand: exp.Expr) -> exp.Expr | None:
    """WEEKOFYEAR (MySQL) and toISOWeek (ClickHouse), as sqlglot spells
    WeekOfYear for them: the ISO week. Their EXTRACT(WEEK) is not, and
    their EXTRACT has no DOY: DAYOFYEAR and toDayOfYear."""
    if name == "WEEK":
        return exp.WeekOfYear(this=operand)
    if name == "DOY":
        return exp.DayOfYear(this=operand)
    return None


def _unknown_part(target: str, name: str, operand: exp.Expr) -> ASQLDialectError:
    return ASQLDialectError.from_code(
        TARGET_UNSUPPORTED,
        node=operand,
        target=target,
        feature=f"EXTRACT({name} FROM ...)",
    )


# -- SQLite: dates are text, read with strftime() and moved with modifiers ----

_SQLITE_FORMATS = {
    "YEAR": "%Y",
    "MONTH": "%m",
    "DAY": "%d",
    "DOY": "%j",
    "HOUR": "%H",
    "MINUTE": "%M",
    "SECOND": "%S",
    "EPOCH": "%s",
}


def _strftime(fmt: str, operand: exp.Expr) -> exp.Expr:
    return exp.cast(
        exp.func("STRFTIME", _text(fmt), operand.copy()), exp.DataType.Type.INT
    )


def _sqlite_part(name: str, operand: exp.Expr) -> exp.Expr:
    if name == "QUARTER":
        month = exp.paren(exp.Add(this=_strftime("%m", operand), expression=_number(2)))
        return exp.paren(exp.Div(this=month, expression=_number(3), typed=True))
    if name == "WEEK":
        # The Thursday of the date's week is in the year the week belongs
        # to; its day of the year, in sevens, is the week's number.
        thursday = exp.func(
            "DATE", operand.copy(), _text("-3 days"), _text("weekday 4")
        )
        days = exp.paren(exp.Sub(this=_strftime("%j", thursday), expression=_number(1)))
        return exp.paren(
            exp.Add(
                this=exp.Div(this=days, expression=_number(7), typed=True),
                expression=_number(1),
            )
        )
    if name not in _SQLITE_FORMATS:
        raise _unknown_part("sqlite", name, operand)
    return _strftime(_SQLITE_FORMATS[name], operand)


# The modifiers that move a date to the start of its unit. `weekday N` moves
# forward to the next such day (or stays on one), so the week's first day is
# six days before its last.
_SQLITE_STARTS: dict[tuple[str, str], tuple[str, ...]] = {
    ("YEAR", ""): ("start of year",),
    ("MONTH", ""): ("start of month",),
    ("WEEK", "MONDAY"): ("weekday 0", "-6 days"),
    ("WEEK", "SUNDAY"): ("weekday 6", "-6 days"),
    ("DAY", ""): (),
}
_SQLITE_CLOCK = {
    "HOUR": "%Y-%m-%d %H:00:00",
    "MINUTE": "%Y-%m-%d %H:%M:00",
    "SECOND": "%Y-%m-%d %H:%M:%S",
}


def _sqlite_trunc(unit: str, week_start: str, operand: exp.Expr) -> exp.Expr | None:
    if unit in _SQLITE_CLOCK:
        return exp.func("STRFTIME", _text(_SQLITE_CLOCK[unit]), operand.copy())
    if unit == "QUARTER":
        # Back from the month's start by the months into the quarter.
        into = exp.paren(
            exp.Mod(
                this=exp.paren(
                    exp.Sub(this=_strftime("%m", operand), expression=_number(1))
                ),
                expression=_number(3),
            )
        )
        back = exp.DPipe(
            this=exp.DPipe(this=_text("-"), expression=into),
            expression=_text(" months"),
        )
        return exp.func("DATE", operand.copy(), _text("start of month"), back)
    modifiers = _SQLITE_STARTS.get((unit, week_start if unit == "WEEK" else ""))
    if modifiers is None:
        return None
    return exp.func("DATE", operand.copy(), *(_text(m) for m in modifiers))


_SQLITE = _Dates(
    part=_sqlite_part,
    day_of_week=lambda operand: _strftime("%w", operand),
    trunc=_sqlite_trunc,
    zones=False,
)

# -- Oracle: EXTRACT has no week, quarter or day of the year -------------------

_ORACLE_FORMATS = {
    "YEAR": "YYYY",
    "QUARTER": "Q",
    "MONTH": "MM",
    "WEEK": "IW",
    "DAY": "DD",
    "DOY": "DDD",
    "HOUR": "HH24",
    "MINUTE": "MI",
    "SECOND": "SS",
}


def _oracle_part(name: str, operand: exp.Expr) -> exp.Expr:
    if name not in _ORACLE_FORMATS:
        raise _unknown_part("oracle", name, operand)
    return exp.func(
        "TO_NUMBER", exp.func("TO_CHAR", operand.copy(), _text(_ORACLE_FORMATS[name]))
    )


def _oracle_day_of_week(operand: exp.Expr) -> exp.Expr:
    """Days since the Monday of the ISO week (`TRUNC(d, 'IW')`), moved on by
    one and taken modulo 7: 0 on Sunday. TO_CHAR(d, 'D') follows the
    session's territory."""
    since_monday = exp.Sub(
        this=exp.func("TRUNC", operand.copy()),
        expression=exp.func("TRUNC", operand.copy(), _text("IW")),
    )
    return exp.func(
        "MOD", exp.Add(this=since_monday, expression=_number(1)), _number(7)
    )


def _snowflake_day_of_week(operand: exp.Expr) -> exp.Expr:
    """DAYOFWEEK follows the session's WEEK_START parameter. DAYOFWEEKISO is
    1 (Monday) to 7 (Sunday) whatever the session says: modulo 7, 0 on
    Sunday."""
    return exp.paren(
        exp.Mod(this=exp.DayOfWeekIso(this=operand), expression=_number(7))
    )


def _tsql_day_of_week(operand: exp.Expr) -> exp.Expr:
    """DATEPART(WEEKDAY) counts from the session's DATEFIRST; adding
    @@DATEFIRST takes that out: 0 on Sunday under any setting."""
    weekday = exp.Extract(this=exp.var("WEEKDAY"), expression=operand)
    shifted = exp.Sub(
        this=exp.Add(
            this=weekday, expression=exp.Parameter(this=exp.var("@DATEFIRST"))
        ),
        expression=_number(1),
    )
    return exp.paren(exp.Mod(this=exp.paren(shifted), expression=_number(7)))


# EXTRACT(WEEK) is the ISO week on DuckDB, PostgreSQL, Redshift, Trino and
# Spark, by their references; where a target has another name for it, or its
# WEEK is another numbering, the entry says which part is.
_ISO_EXTRACT = _Dates(part=_extract())

DATES: TargetTable[_Dates] = TargetTable(
    "A date part or a truncation",
    {
        (
            "duckdb",
            "postgres",
            "redshift",
            "trino",
            "presto",
            "athena",
            "spark",
            "databricks",
        ): _ISO_EXTRACT,
        # WEEK there starts on Sunday; DOY is spelled out.
        "bigquery": _Dates(part=_extract(WEEK="ISOWEEK", DOY="DAYOFYEAR")),
        # WEEK there follows the session's WEEK_OF_YEAR_POLICY.
        "snowflake": _Dates(
            part=_extract(WEEK="WEEKISO"), day_of_week=_snowflake_day_of_week
        ),
        # WEEK(d) there is mode 0: weeks from Sunday, counted from 0.
        "mysql": _Dates(part=_named_functions),
        "clickhouse": _Dates(part=_named_functions),
        # DATEPART(WEEK) follows DATEFIRST and starts week 1 on January 1.
        ("tsql", "fabric"): _Dates(
            part=_extract(WEEK="ISO_WEEK"), day_of_week=_tsql_day_of_week
        ),
        "oracle": _Dates(part=_oracle_part, day_of_week=_oracle_day_of_week),
        "sqlite": _SQLITE,
    },
    # EXTRACT of a field the SQL standard names, AT TIME ZONE, and a
    # truncation as sqlglot writes it for the dialect (the standard has
    # none, and a start of a month is the same date by any name).
    standard=_Dates(part=_extract()),
)
# The fields of the standard's EXTRACT. The ISO week and the day of the
# week counted from Sunday are ASQL's meanings, which a target with no entry
# is refused; a quarter or a day of the year is its EXTRACT as written.
_STANDARD_FIELDS = frozenset({"YEAR", "MONTH", "DAY", "HOUR", "MINUTE", "SECOND"})
# The parts that are one number on every database, under whatever name:
# these are written from the table. Any other EXTRACT (`EXTRACT(WEEK FROM
# d)`, `EXTRACT(DOW FROM d)`) is SQL the query
# wrote, and is the target's own.
_PARTS = _STANDARD_FIELDS | {"QUARTER", "DOY", "EPOCH"}
_TRUNCATIONS = (exp.DateTrunc, exp.TimestampTrunc)


def _unit_and_week_start(node: exp.Expr) -> tuple[str, str]:
    unit = node.args["unit"]
    if isinstance(unit, exp.WeekStart):
        return "WEEK", unit.name.upper() or "MONDAY"
    name = unit.name.upper()
    return name, "MONDAY" if name == "WEEK" else ""


def write_date_parts(ast: exp.Expr, target: str) -> exp.Expr:
    """Every date part, truncation and time zone of `ast` as `target`
    writes it (see `DATES`)."""
    kinds = (
        exp.Extract,
        exp.WeekOfYear,
        exp.DayOfWeek,
        exp.AtTimeZone,
        exp.ConvertTimezone,
    )
    if ast.find(*kinds, *_TRUNCATIONS) is None:
        return ast
    dates = DATES.of(target, ast.find(*kinds, *_TRUNCATIONS))

    if dates.trunc is not None:
        # A Sunday week is parsed as a shifted Monday one: written whole,
        # outermost first, before the truncation inside it is.
        for paren in list(ast.find_all(exp.Paren)):
            if week_start_of(paren) == "sunday":
                whole = dates.trunc("WEEK", "SUNDAY", unit_function_arg(paren))
                if whole is not None:
                    ast = written.put(ast, paren, whole, DATES.what, target)

    # Innermost first: an operand is written before what holds it copies it.
    for node in reversed(list(ast.find_all(*kinds, *_TRUNCATIONS))):
        spelled: exp.Expr | None = None
        if isinstance(node, (exp.AtTimeZone, exp.ConvertTimezone)):
            if not dates.zones:
                raise ASQLDialectError.from_code(
                    TARGET_NO_TIME_ZONES, node=node, target=target
                )
        elif isinstance(node, (exp.Extract, exp.WeekOfYear)):
            # `week of year d` is the ISO week, the part named WEEK here.
            name = node.name.upper() if isinstance(node, exp.Extract) else "WEEK"
            if name not in _PARTS and isinstance(node, exp.Extract):
                continue
            if target not in DATES and name not in _STANDARD_FIELDS:
                if isinstance(node, exp.Extract):
                    # A quarter or a day of the year is one number wherever
                    # a database has the field: its EXTRACT as it stands.
                    continue
                raise DATES.refusal(target, node)
            operand = node.args["expression" if name != "WEEK" else "this"]
            spelled = dates.part(name, operand.copy())
            if spelled is None and name == "WEEK":
                spelled = exp.Extract(this=exp.var("WEEK"), expression=operand.copy())
        elif isinstance(node, exp.DayOfWeek):
            if target not in DATES:
                raise DATES.refusal(target, node)
            if dates.day_of_week is not None:
                spelled = dates.day_of_week(node.this.copy())
                if not node.args.get("zero_based"):
                    # Counted from 1: none of ASQL's own syntax builds it.
                    spelled = exp.paren(exp.Add(this=spelled, expression=_number(1)))
        elif dates.trunc is not None:
            spelled = dates.trunc(*_unit_and_week_start(node), node.this.copy())
        # A part or truncation left as it is is still the target's SQL for
        # ASQL's spelling, and sqlglot's to write.
        whole = node if spelled is None else spelled
        ast = written.put(ast, node, whole, DATES.what, target)
    return ast
