"""What a date difference counts, and how its unit is named.

ASQL's `datediff(end, start, unit)` is the whole units elapsed. Other
databases' functions count either that or the unit boundaries crossed (Dec 31
to Jan 1 is 1 year), and nothing in the syntax tree says which: the node is a
`DateDiff` either way. So every difference carries a mark (`COUNTS_META`):

- ASQL's own builders set it (`WHOLE`, or `TARGET` for a unit ASQL does not
  define, which is left to the target database).
- SQL read from another dialect gets it from `SOURCES`, a table of what each
  database documents, through `mark_source_differences`.

The ASQL printer writes a marked node so that it keeps its count, and refuses
a `DateDiff` with no mark: it does not guess.
"""

from __future__ import annotations

import dataclasses
import typing as t

from sqlglot import exp
from sqlglot.dialects.dialect import Dialect

COUNTS_META = "asql_counts"
WHOLE = "whole"  # whole units elapsed, truncated toward zero
BOUNDARIES = "boundaries"  # unit boundaries crossed
TARGET = "target"  # whatever the target database's own DATEDIFF counts
UNSTATED = "unstated"  # read from a dialect whose count is not in SOURCES
# On a difference read from another dialect: the dialect's name, and where
# its boundary-counted weeks begin (a day's name, or DAY for days over seven).
READ_META = "asql_read_from"
WEEK_META = "asql_week_from"
# Set with UNSTATED on a DATEDIFF in days whose two forms sqlglot reads as
# one node, when the operands' positions do not tell them apart.
EITHER_FORM_META = "asql_either_form"

# The units ASQL defines a date difference in.
DATE_DIFF_UNITS = frozenset(
    {"SECOND", "MINUTE", "HOUR", "DAY", "WEEK", "MONTH", "YEAR"}
)
# Units read as units, whose count is the target database's own.
OTHER_UNITS = frozenset(
    {
        "QUARTER",
        "DECADE",
        "CENTURY",
        "MILLENNIUM",
        "MILLISECOND",
        "MICROSECOND",
        "NANOSECOND",
    }
)
# Finer than any remainder ASQL holds equal: at this grain the boundaries
# crossed and the elapsed time are the same number.
SUBSECOND_UNITS = frozenset({"MILLISECOND", "MICROSECOND", "NANOSECOND"})


def date_diff_unit(
    text: str,
    *,
    mapping: t.Mapping[str, str] = Dialect.DATE_PART_MAPPING,
    abbreviations: bool = True,
) -> str | None:
    """The unit a spelling names (`days`, `DD`, `Month` → DAY, DAY, MONTH), or
    None when it names none.

    The one place a unit spelling is read: by ASQL's own functions, by the
    marking of SQL from another dialect (with that dialect's `mapping`) and
    by the ASQL printer. `mapping` is sqlglot's table of date part spellings;
    without `abbreviations` only a unit's full name and its plural count,
    which is the rule for a bare word that could also be a column (`d`, `s`).
    """
    name = text.upper()
    known = DATE_DIFF_UNITS | OTHER_UNITS
    for candidate in (name, name.removesuffix("S")):
        if candidate in known:
            return candidate
    if not abbreviations:
        return None
    unit = mapping.get(name)
    return unit if unit in known else None


def counts(node: exp.Expr) -> str | None:
    """What a difference counts: its mark, or None when nothing says.

    SQL parsed by sqlglot alone (`sqlglot.transpile(sql, read="duckdb",
    write="asql")`) never passes `mark_source_differences`. For it the one
    statement on the node is sqlglot's own `date_part_boundary`, which its
    DuckDB, Snowflake, BigQuery, ClickHouse and MySQL parsers set on the
    functions that count boundaries; a test holds it to `SOURCES`. SQL that
    did pass it goes by the table alone.
    """
    marked = t.cast("str | None", node.meta.get(COUNTS_META))
    if marked is None and node.args.get("date_part_boundary"):
        return BOUNDARIES
    return None if marked == UNSTATED else marked


def mark(node: exp.Expr, what: str) -> t.Any:
    """Record on a difference what it counts."""
    node.meta[COUNTS_META] = what
    return node


@dataclasses.dataclass(frozen=True)
class Source:
    """What one database's date difference functions count.

    None is "not stated here": the printer refuses the function.
    """

    # DATEDIFF / DATE_DIFF with a unit (sqlglot's DateDiff, DatetimeDiff and
    # TsOrDsDiff nodes).
    with_unit: str | None = None
    # The two-argument DATEDIFF(end, start), in days.
    two_argument: str | None = None
    # TIMESTAMPDIFF / TIMESTAMP_DIFF (sqlglot's TimestampDiff node).
    timestamp_diff: str | None = None
    # sqlglot gives the two-argument form the unit DAY: which form a DateDiff
    # in days was is read from the order of its operands in the SQL.
    two_argument_reads_as_day: bool = False
    # A boundary count in weeks: the day the weeks begin on, or DAY when it
    # is the days' count over seven. None: the SQL does not say.
    week: str | None = None


# Keyed by sqlglot dialect name. Each entry gives the sentence and the example
# of the database's own reference (read 2026-12) that settle it. A dialect
# that is not here is not assumed to be like another one: Trino's `date_diff`
# is defined as "timestamp2 - timestamp1 expressed in terms of unit" with no
# example that tells the two counts apart, so it has no entry.
SOURCES: dict[str, Source] = {
    # DuckDB: date_diff (alias datediff) is "the signed number of part
    # boundaries between" the two values, `date_diff('hour', TIMESTAMP
    # '1992-09-30 23:59:59', TIMESTAMP '1992-10-01 01:58:00')` is 2. Its
    # date_sub, the interval "truncated to whole multiples of part" (1 for the
    # same values), is not a DateDiff node. In weeks it is not the Mondays
    # crossed but the midnights crossed over seven (Tuesday to the next
    # Monday is 0). All of it is executed in the tests.
    "duckdb": Source(with_unit=BOUNDARIES, week="DAY"),
    # Snowflake DATEDIFF: "Difference calculations compare the specified date
    # or time part, not the complete date or time"; `DATEDIFF(hour,
    # '2016-01-01 01:59:59', '2016-01-01 02:00:00')` is 1, and 2015-12-31 to
    # 2016-01-01 is 1 year. TIMESTAMPDIFF and TIMEDIFF are each an
    # "Alternative for DATEDIFF"; sqlglot reads all three as one node.
    "snowflake": Source(with_unit=BOUNDARIES),
    # Amazon Redshift DATEDIFF "determines the number of date part boundaries
    # that are crossed between two expressions": 12-31-2008 to 01-01-2009 is
    # 1 year, 8:30 to 10:00 is 2 hours.
    "redshift": Source(with_unit=BOUNDARIES),
    # BigQuery DATE_DIFF and DATETIME_DIFF: "the number of unit boundaries
    # between two" values; `DATE_DIFF(DATE '2017-10-15', DATE '2017-10-14',
    # WEEK)` is 1. TIMESTAMP_DIFF has the same opening sentence, but its
    # example decides otherwise: `TIMESTAMP_DIFF("2001-02-01 01:00:00",
    # "2001-02-01 00:00:01", HOUR)` is 0 "because only the number of whole
    # specified HOUR intervals are included".
    "bigquery": Source(with_unit=BOUNDARIES, timestamp_diff=WHOLE),
    # MySQL DATEDIFF(expr1, expr2): "Only the date parts of the values are
    # used in the calculation"; `DATEDIFF('2010-11-30 23:59:59',
    # '2010-12-31')` is -31. For TIMESTAMPDIFF the reference states no rule
    # and its examples fit both counts (`TIMESTAMPDIFF(MONTH, '2003-02-01',
    # '2003-05-01')` is 3). It is read as whole units, which is what the SQL
    # ASQL writes for MySQL relies on (`_mysql` in stdlib/targets/date_diff):
    # one reading in both directions, argued there, not run here.
    "mysql": Source(two_argument=BOUNDARIES, timestamp_diff=WHOLE),
    # SQL Server DATEDIFF is "the count ... of the specified datepart
    # boundaries crossed": from '2005-12-31 23:59:59.9999999' to '2006-01-01
    # 00:00:00.0000000' is 1 in year, month, day, hour, minute and second.
    # "DATEDIFF always uses Sunday as the first day of the week", whatever
    # SET DATEFIRST says.
    "tsql": Source(with_unit=BOUNDARIES, week="SUNDAY"),
    # ClickHouse dateDiff (aliases date_diff, timestampDiff): "the count of
    # the specified unit boundaries crossed"; 2021-12-29 to 2022-01-01 is 1
    # month and 1 year.
    "clickhouse": Source(with_unit=BOUNDARIES),
    # Databricks `datediff(unit, start, stop)` is "a synonym for
    # timestampdiff" and "counts whole elapsed units ... with a DAY being
    # 86400 seconds": `datediff(MONTH, TIMESTAMP'2021-02-28 12:00:00',
    # TIMESTAMP'2021-03-28 11:59:59')` is 0. Its two-argument `datediff
    # (endDate, startDate)` is "the number of days from startDate to endDate"
    # of two DATE expressions: the dates crossed. sqlglot reads that as the
    # same node in DAY (see `_written_end_first`).
    "databricks": Source(
        with_unit=WHOLE,
        two_argument=BOUNDARIES,
        timestamp_diff=WHOLE,
        two_argument_reads_as_day=True,
    ),
    # Spark SQL documents only `datediff(endDate, startDate)`, "the number of
    # days from startDate to endDate" for two dates (`datediff('2009-07-31',
    # '2009-07-30')` is 1). sqlglot casts both sides to DATE, and between two
    # dates the whole days and the midnights crossed are the same number.
    "spark": Source(two_argument=WHOLE),
}

_WITH_UNIT = (exp.DateDiff, exp.DatetimeDiff, exp.TsOrDsDiff)
DIFFERENCES = (*_WITH_UNIT, exp.TimestampDiff)


def _dialect_name(read: t.Any) -> str:
    if isinstance(read, str):
        return read.split(",")[0].strip().lower()
    cls = read if isinstance(read, type) else type(read)
    return next((name for name, c in Dialect.classes.items() if c is cls), "")


def _first_position(node: exp.Expr) -> int | None:
    starts = [n.meta["start"] for n in node.walk() if "start" in n.meta]
    return min(starts) if starts else None


def _written_end_first(node: exp.Expr) -> bool | None:
    """Whether the end value stands before the start value in the SQL, as in
    the two-argument `datediff(end, start)`; the three-argument form is
    `datediff(unit, start, end)`. From the positions sqlglot's parser records
    on names, literals and calls; None when an operand has none, as the bare
    keyword `current_date` (the unit has none either, and the distance from
    the function's name depends on the spacing)."""
    end, start = _first_position(node.this), _first_position(node.expression)
    if end is None or start is None:
        return None
    return end < start


def mark_source_differences(tree: exp.Expr, read: t.Any) -> exp.Expr:
    """Mark each date difference in SQL read from `read` with what it counts
    there, and name its unit in full. One the table does not cover is marked
    as not stated."""
    name = _dialect_name(read)
    source = SOURCES.get(name)
    mapping = Dialect.classes[name].DATE_PART_MAPPING if name in Dialect.classes else {}
    for node in tree.find_all(*DIFFERENCES):
        if COUNTS_META in node.meta:
            continue
        node.meta[READ_META] = name
        unit_node = node.args.get("unit")
        unit = None
        if unit_node is not None and not isinstance(unit_node, exp.WeekStart):
            unit = date_diff_unit(unit_node.name, mapping=mapping)
            if unit is not None:
                node.set("unit", exp.var(unit))
        what: str | None
        if source is None:
            what = None
        elif isinstance(node, exp.TimestampDiff):
            what = source.timestamp_diff
        elif unit_node is None:
            what = source.two_argument
        elif source.two_argument_reads_as_day and unit == "DAY":
            end_first = _written_end_first(node)
            if end_first is None:
                what = None
                node.meta[EITHER_FORM_META] = True
            else:
                what = source.two_argument if end_first else source.with_unit
        else:
            what = source.with_unit
        if source is not None and source.week is not None:
            node.meta[WEEK_META] = source.week
        mark(node, what or UNSTATED)
    return tree
