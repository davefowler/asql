"""SQL → ASQL keeps what a date difference counts.

ASQL's `datediff(end, start, unit)` is the whole units elapsed. Other
databases' functions count that or the unit boundaries crossed;
`asql.date_differences.SOURCES` says which, per dialect, and the printer
writes a boundary count as the difference of the truncated values.

DuckDB is executed: the original SQL and SQL → ASQL → SQL run over instants
where the two meanings differ. For the other dialects, the examples of each
database's own reference are converted to ASQL, compiled for DuckDB and run:
the answer must be the documented one.
"""

from __future__ import annotations

import logging
import typing as t

import duckdb
import pytest
import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect

import asql
from asql import date_differences
from asql.date_differences import BOUNDARIES, DATE_DIFF_UNITS, SOURCES, WHOLE
from asql.errors import ASQLCompilationError

# (start, end): each pair crosses a boundary without a whole unit elapsing.
ROWS = [
    ("2024-01-31 12:00:00", "2024-02-01 09:00:00"),  # a month boundary, 21 hours
    ("2024-03-09 23:00:00", "2024-03-10 01:00:00"),  # midnight, 2 hours (Sat → Sun)
    ("2023-12-31 23:59:30", "2024-01-01 00:00:10"),  # a year boundary, 40 seconds
    ("2024-03-10 22:00:00", "2024-03-11 02:00:00"),  # Sun → Mon
    ("2024-02-01 09:00:00", "2024-01-31 12:00:00"),  # backwards
    ("2024-01-15 08:00:00", "2024-04-20 18:30:00"),  # whole units of every size
]


@pytest.fixture(scope="module")
def con() -> t.Iterator[duckdb.DuckDBPyConnection]:
    connection = duckdb.connect()
    connection.execute("SET TimeZone = 'UTC'")
    values = ", ".join(
        f"({i}, TIMESTAMP '{s}', TIMESTAMP '{e}')" for i, (s, e) in enumerate(ROWS)
    )
    connection.execute(f"CREATE TABLE t AS SELECT * FROM (VALUES {values}) v(i, s, e)")
    yield connection
    connection.close()


@pytest.fixture(autouse=True)
def _quiet_sqlglot() -> t.Iterator[None]:
    # sqlglot warns that DuckDB has no WEEK(SUNDAY) when it writes the original.
    logging.disable(logging.WARNING)
    yield
    logging.disable(logging.NOTSET)


def _run(con: duckdb.DuckDBPyConnection, sql: str) -> list[int]:
    return [int(row[0]) for row in con.execute(sql).fetchall()]


def _to_asql(read: str, expression: str) -> str:
    return asql.transpile(
        f"SELECT {expression} AS n FROM t ORDER BY i", read=read, write="asql"
    )[0]


def _round_trip(
    con: duckdb.DuckDBPyConnection, read: str, expression: str
) -> list[int]:
    return _run(con, asql.transpile(_to_asql(read, expression), write="duckdb")[0])


def _original(con: duckdb.DuckDBPyConnection, read: str, expression: str) -> list[int]:
    return _run(
        con,
        sqlglot.transpile(
            f"SELECT {expression} AS n FROM t ORDER BY i", read=read, write="duckdb"
        )[0],
    )


def _whole(con: duckdb.DuckDBPyConnection, unit: str) -> list[int]:
    query = f"from t order by i select datediff(e, s, {unit}) as n"
    return _run(con, asql.transpile(query, write="duckdb")[0])


UNITS = ["second", "minute", "hour", "day", "month", "year"]

# The difference function of each source dialect, per unit.
SOURCE_CALLS: dict[str, t.Callable[[str], str]] = {
    "duckdb date_diff": lambda u: f"date_diff('{u}', s, e)",
    "duckdb datediff": lambda u: f"datediff('{u}', s, e)",
    "snowflake DATEDIFF": lambda u: f"DATEDIFF({u}, s, e)",
    "snowflake TIMESTAMPDIFF": lambda u: f"TIMESTAMPDIFF({u}, s, e)",
    "redshift DATEDIFF": lambda u: f"DATEDIFF({u}, s, e)",
    "bigquery DATE_DIFF": lambda u: f"DATE_DIFF(e, s, {u.upper()})",
    "bigquery DATETIME_DIFF": lambda u: f"DATETIME_DIFF(e, s, {u.upper()})",
    "bigquery TIMESTAMP_DIFF": lambda u: f"TIMESTAMP_DIFF(e, s, {u.upper()})",
    "mysql TIMESTAMPDIFF": lambda u: f"TIMESTAMPDIFF({u.upper()}, s, e)",
    "clickhouse dateDiff": lambda u: f"dateDiff('{u}', s, e)",
}


@pytest.mark.parametrize("unit", UNITS)
@pytest.mark.parametrize("source", list(SOURCE_CALLS))
def test_round_trip_keeps_the_answer(
    con: duckdb.DuckDBPyConnection, source: str, unit: str
) -> None:
    # sqlglot's own writing of the source SQL for DuckDB is the reference.
    read = source.split()[0]
    expression = SOURCE_CALLS[source](unit)
    assert _round_trip(con, read, expression) == _original(con, read, expression)


def test_mysql_datediff_counts_days(con: duckdb.DuckDBPyConnection) -> None:
    assert _round_trip(con, "mysql", "DATEDIFF(e, s)") == [1, 1, 1, 1, -1, 96]


@pytest.mark.parametrize("unit", ["hour", "day", "month", "year"])
def test_the_rows_tell_the_two_meanings_apart(
    con: duckdb.DuckDBPyConnection, unit: str
) -> None:
    boundaries = _round_trip(con, "snowflake", f"DATEDIFF({unit}, s, e)")
    assert boundaries != _whole(con, unit)


def test_named_answers(con: duckdb.DuckDBPyConnection) -> None:
    # Jan 31 12:00 → Feb 1 09:00, then 23:00 → 01:00 the next day.
    assert _round_trip(con, "snowflake", "DATEDIFF(month, s, e)")[:2] == [1, 0]
    assert _round_trip(con, "snowflake", "DATEDIFF(day, s, e)")[:2] == [1, 1]
    assert _whole(con, "month")[:2] == [0, 0]
    assert _whole(con, "day")[:2] == [0, 0]


# --- every dialect with a date difference function --------------------------

# (dialect, call, documented result): the examples of each reference, as
# quoted beside the dialect's entry in SOURCES. String operands are typed,
# since DuckDB, which runs them here, does not guess a string's type.
DOCUMENTED: list[tuple[str, str, int]] = [
    (
        "duckdb",
        "date_diff('hour', TIMESTAMP '1992-09-30 23:59:59', "
        "TIMESTAMP '1992-10-01 01:58:00')",
        2,
    ),
    ("duckdb", "date_diff('month', DATE '1992-09-15', DATE '1992-11-14')", 2),
    (
        "duckdb",
        "date_sub('hour', TIMESTAMP '1992-09-30 23:59:59', "
        "TIMESTAMP '1992-10-01 01:58:00')",
        1,
    ),
    ("duckdb", "date_sub('month', DATE '1992-09-15', DATE '1992-11-14')", 1),
    (
        "snowflake",
        "DATEDIFF(hour, '2016-01-01 01:59:59'::TIMESTAMP, "
        "'2016-01-01 02:00:00'::TIMESTAMP)",
        1,
    ),
    ("snowflake", "DATEDIFF(year, '2015-12-31'::DATE, '2016-01-01'::DATE)", 1),
    ("snowflake", "DATEDIFF(month, '2016-08-23'::DATE, '2016-09-07'::DATE)", 1),
    ("snowflake", "TIMEDIFF(MONTH, '2017-01-01'::DATE, '2017-12-31'::DATE)", 11),
    ("redshift", "DATEDIFF(year, '2008-12-31'::DATE, '2009-01-01'::DATE)", 1),
    (
        "redshift",
        "DATEDIFF(hour, '2009-01-01 08:30:00'::TIMESTAMP, "
        "'2009-01-01 10:00:00'::TIMESTAMP)",
        2,
    ),
    ("bigquery", "DATE_DIFF(DATE '2017-10-15', DATE '2017-10-14', WEEK)", 1),
    ("bigquery", "DATE_DIFF(DATE '2017-12-18', DATE '2017-12-17', WEEK)", 0),
    ("bigquery", "DATE_DIFF(DATE '2017-12-18', DATE '2017-12-17', WEEK(MONDAY))", 1),
    ("bigquery", "DATE_DIFF(DATE '2017-12-18', DATE '2017-12-17', ISOWEEK)", 1),
    ("bigquery", "DATE_DIFF(DATE '2017-12-30', DATE '2014-12-30', YEAR)", 3),
    (
        "bigquery",
        "DATETIME_DIFF(DATETIME '2017-10-15 00:00:00', "
        "DATETIME '2017-10-14 00:00:00', WEEK)",
        1,
    ),
    (
        "bigquery",
        "TIMESTAMP_DIFF(TIMESTAMP '2001-02-01 01:00:00', "
        "TIMESTAMP '2001-02-01 00:00:01', HOUR)",
        0,
    ),
    (
        "mysql",
        "DATEDIFF(CAST('2010-11-30 23:59:59' AS DATETIME), "
        "CAST('2010-12-31' AS DATETIME))",
        -31,
    ),
    (
        "mysql",
        "TIMESTAMPDIFF(MONTH, CAST('2003-02-01' AS DATE), CAST('2003-05-01' AS DATE))",
        3,
    ),
    (
        "tsql",
        "DATEDIFF(hour, CAST('2005-12-31 23:59:59.9999999' AS DATETIME2), "
        "CAST('2006-01-01 00:00:00.0000000' AS DATETIME2))",
        1,
    ),
    (
        "tsql",
        "DATEDIFF(year, CAST('2005-12-31 23:59:59.9999999' AS DATETIME2), "
        "CAST('2006-01-01 00:00:00.0000000' AS DATETIME2))",
        1,
    ),
    (
        "tsql",
        "DATEDIFF(day, CAST('2036-03-01' AS DATE), CAST('2036-02-28' AS DATE))",
        -2,
    ),
    (
        "clickhouse",
        "dateDiff('month', CAST('2021-12-29' AS DATE), CAST('2022-01-01' AS DATE))",
        1,
    ),
    (
        "clickhouse",
        "dateDiff('year', CAST('2021-12-29' AS DATE), CAST('2022-01-01' AS DATE))",
        1,
    ),
    (
        "clickhouse",
        "dateDiff('day', CAST('2021-12-29' AS DATE), CAST('2022-01-01' AS DATE))",
        3,
    ),
    (
        "databricks",
        "datediff(MONTH, TIMESTAMP'2021-02-28 12:00:00', "
        "TIMESTAMP'2021-03-28 11:59:59')",
        0,
    ),
    (
        "databricks",
        "datediff(MONTH, TIMESTAMP'2021-02-28 12:00:00', "
        "TIMESTAMP'2021-03-28 12:00:00')",
        1,
    ),
    ("databricks", "datediff(YEAR, DATE'2021-01-01', DATE'1900-03-28')", -120),
    (
        "databricks",
        "timestampdiff(MONTH, TIMESTAMP'2021-02-28 12:00:00', "
        "TIMESTAMP'2021-03-28 11:59:59')",
        0,
    ),
    ("databricks", "datediff(DATE'2009-07-31', DATE'2009-07-30')", 1),
    ("databricks", "datediff(DATE'2009-07-30', DATE'2009-07-31')", -1),
    ("spark", "datediff('2009-07-31', '2009-07-30')", 1),
    ("spark", "datediff('2009-07-30', '2009-07-31')", -1),
]


@pytest.mark.parametrize(("read", "call", "documented"), DOCUMENTED)
def test_the_documented_example_keeps_its_answer(
    con: duckdb.DuckDBPyConnection, read: str, call: str, documented: int
) -> None:
    text = asql.transpile(f"SELECT {call} AS n", read=read, write="asql")[0]
    assert _run(con, asql.transpile(text, write="duckdb")[0]) == [documented]


def test_every_listed_dialect_has_a_documented_example() -> None:
    assert {read for read, _, _ in DOCUMENTED} == set(SOURCES)


# How each of sqlglot's dialects spells a difference, where it has one.
_FORMS = [
    "DATEDIFF(month, s, e)",
    "DATEDIFF('month', s, e)",
    "DATEDIFF(e, s)",
    "DATE_DIFF('month', s, e)",
    "DATE_DIFF(e, s, MONTH)",
    "DATETIME_DIFF(e, s, MONTH)",
    "TIMESTAMP_DIFF(e, s, MONTH)",
    "TIMESTAMPDIFF(MONTH, s, e)",
]


def _differences() -> list[tuple[str, str]]:
    """(dialect, call) for every form a dialect reads as a difference from s
    to e, over all of sqlglot's dialects."""
    found = []
    for name in sorted(Dialect.classes):
        if not name or "asql" in name:
            continue
        for form in _FORMS:
            try:
                node = sqlglot.parse_one(f"SELECT {form}", read=name).selects[0]
            except sqlglot.errors.SqlglotError:
                continue
            if not isinstance(node, date_differences.DIFFERENCES):
                continue
            operands = [node.this.find(exp.Column), node.expression.find(exp.Column)]
            if [c and c.name for c in operands] == ["e", "s"]:
                found.append((name, form))
    return found


@pytest.mark.parametrize(("read", "call"), _differences())
def test_no_dialect_is_assumed(read: str, call: str) -> None:
    """A dialect in SOURCES prints by its entry; any other is refused, never
    read as ASQL's own difference."""
    node = sqlglot.parse_one(f"SELECT {call}", read=read).selects[0]
    date_differences.mark_source_differences(node, read)
    what = date_differences.counts(node)
    if what is None:
        with pytest.raises(ASQLCompilationError, match="no ASQL spelling"):
            _to_asql(read, call)
        return
    text = _to_asql(read, call)
    assert "TIMESTAMPDIFF" not in text
    assert "DATETIME_DIFF" not in text
    if what == WHOLE:
        assert "DATEDIFF(" in text
        assert "month(" not in text
        assert "day(" not in text
    else:
        assert what == BOUNDARIES
        assert "DATEDIFF(month(" in text or "DATEDIFF(day(" in text


def test_only_documented_dialects_are_listed() -> None:
    read_by_sqlglot = {read for read, _ in _differences()}
    assert set(SOURCES) <= read_by_sqlglot
    # Read by sqlglot, not in the table: refused or kept as written (above).
    assert {"trino", "presto", "athena", "postgres", "doris", "starrocks"} <= (
        read_by_sqlglot - set(SOURCES)
    )


def test_sqlglot_flag_agrees_with_the_table() -> None:
    """Where sqlglot's own parser records a boundary count on a node of a
    listed dialect, the table says the same (the flag is what the printer
    goes by for SQL parsed without `asql.transpile`)."""
    for read, call in _differences():
        node = sqlglot.parse_one(f"SELECT {call}", read=read).selects[0]
        if read in SOURCES and node.args.get("date_part_boundary"):
            date_differences.mark_source_differences(node, read)
            assert date_differences.counts(node) == BOUNDARIES, (read, call)


def test_plain_sqlglot_goes_by_its_own_flag_or_refuses() -> None:
    flagged = sqlglot.transpile(
        "SELECT DATEDIFF(month, s, e) FROM t", read="snowflake", write="asql"
    )[0]
    assert "DATEDIFF(month(e), month(s), MONTH)" in flagged
    with pytest.raises(ASQLCompilationError, match="asql.transpile"):
        sqlglot.transpile(
            "SELECT DATEDIFF(MONTH, s, e) FROM t", read="databricks", write="asql"
        )


def test_databricks_days_with_no_positions_are_refused() -> None:
    # Which form was written is read from where the operands stand in the
    # SQL; a tree built without positions does not say.
    node = exp.DateDiff(
        this=exp.column("e"), expression=exp.column("s"), unit=exp.var("DAY")
    )
    date_differences.mark_source_differences(node, "databricks")
    assert date_differences.counts(node) is None
    with pytest.raises(ASQLCompilationError, match="no ASQL spelling"):
        node.sql(dialect="asql")


def test_databricks_month_is_whole_units(con: duckdb.DuckDBPyConnection) -> None:
    assert "DATEDIFF(e, s, MONTH)" in _to_asql("databricks", "DATEDIFF(MONTH, s, e)")
    assert _round_trip(con, "databricks", "DATEDIFF(MONTH, s, e)") == _whole(
        con, "month"
    )


def test_whole_quarters_are_a_quarter_difference(
    con: duckdb.DuckDBPyConnection,
) -> None:
    # It was refused while ASQL had no whole-quarter difference.
    assert "DATEDIFF(e, s, QUARTER)" in _to_asql(
        "databricks", "DATEDIFF(QUARTER, s, e)"
    )
    assert _round_trip(con, "databricks", "DATEDIFF(QUARTER, s, e)") == _whole(
        con, "quarter"
    )


def test_quarter_boundaries_are_the_truncated_difference(
    con: duckdb.DuckDBPyConnection,
) -> None:
    assert "DATEDIFF(quarter(e), quarter(s), QUARTER)" in _to_asql(
        "snowflake", "DATEDIFF(quarter, s, e)"
    )
    assert _round_trip(con, "snowflake", "DATEDIFF(quarter, s, e)") == _original(
        con, "snowflake", "DATEDIFF(quarter, s, e)"
    )


# --- every spelling of a unit ------------------------------------------------

# Dialects whose function takes the unit as written, with the call for it.
_UNIT_CALLS: dict[str, t.Callable[[str], str]] = {
    "duckdb": lambda u: f"date_diff('{u}', s, e)",
    "snowflake": lambda u: f"DATEDIFF({u}, s, e)",
    "redshift": lambda u: f"DATEDIFF({u}, s, e)",
    "bigquery": lambda u: f"DATE_DIFF(e, s, {u})",
    "tsql": lambda u: f"DATEDIFF({u}, s, e)",
    "clickhouse": lambda u: f"dateDiff('{u}', s, e)",
    "databricks": lambda u: f"DATEDIFF({u}, s, e)",
}


def _spellings() -> list[tuple[str, str, str]]:
    """(dialect, spelling, unit) for every spelling in sqlglot's date part
    table of the dialect, and every plural, that names a unit ASQL defines."""
    cases = []
    for read in _UNIT_CALLS:
        mapping = Dialect.classes[read].DATE_PART_MAPPING
        names = {*mapping, *DATE_DIFF_UNITS, *(f"{u}S" for u in DATE_DIFF_UNITS)}
        for spelling in sorted(names):
            if not spelling.isidentifier():
                continue
            unit = date_differences.date_diff_unit(spelling, mapping=mapping)
            if unit in DATE_DIFF_UNITS:
                cases.append((read, spelling.lower(), unit))
    return cases


def test_spellings_are_enumerated() -> None:
    cases = _spellings()
    assert ("duckdb", "days", "DAY") in cases
    assert ("duckdb", "hrs", "HOUR") in cases
    assert ("snowflake", "mons", "MONTH") in cases
    assert ("tsql", "m", "MONTH") in cases  # a minute elsewhere
    assert len(cases) > 200


@pytest.mark.parametrize(("read", "spelling", "unit"), _spellings())
def test_a_unit_spelling_reads_as_its_unit(
    con: duckdb.DuckDBPyConnection, read: str, spelling: str, unit: str
) -> None:
    call = _UNIT_CALLS[read]
    try:
        node = sqlglot.parse_one(f"SELECT {call(spelling)}", read=read).selects[0]
    except sqlglot.errors.SqlglotError:
        pytest.skip("sqlglot does not read this spelling in this dialect")
    if not isinstance(node, date_differences.DIFFERENCES) or isinstance(
        node.args.get("unit"), exp.WeekStart
    ):
        pytest.skip("not a difference in a plain unit (BigQuery's WEEK: below)")
    # Some parsers name the unit themselves, by their own rule (`m` is a
    # month to ClickHouse's): what the dialect's reading comes to.
    mapping = Dialect.classes[read].DATE_PART_MAPPING
    unit = date_differences.date_diff_unit(node.text("unit"), mapping=mapping) or ""
    if unit not in DATE_DIFF_UNITS:
        pytest.skip("this dialect reads the spelling as another date part")
    whole = SOURCES[read].with_unit == WHOLE
    if unit == "WEEK" and not whole:
        if SOURCES[read].week is None:
            with pytest.raises(ASQLCompilationError, match="counts week boundaries"):
                _to_asql(read, call(spelling))
        elif read == "duckdb":
            # sqlglot reads spellings DuckDB itself does not take (`wk`).
            assert _round_trip(con, read, call(spelling)) == _run(
                con, f"SELECT {call('week')} FROM t ORDER BY i"
            )
        else:
            assert f"week_{SOURCES[read].week.lower()}(" in _to_asql(
                read, call(spelling)
            )
        return
    if whole:
        assert _round_trip(con, read, call(spelling)) == _whole(con, unit)
        return
    # The same answer as the unit's full name gives, by sqlglot's own
    # writing of that for DuckDB.
    assert _round_trip(con, read, call(spelling)) == _original(
        con, read, call(unit if read == "bigquery" else unit.lower())
    )


# --- weeks --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("unit", "function", "expected"),
    [
        # BigQuery: WEEK begins on Sunday; WEEK(MONDAY) and ISOWEEK on Monday.
        # Sat 23:00 → Sun 01:00 and Sun 22:00 → Mon 02:00 are rows 1 and 3.
        ("WEEK", "week_sunday", (1, 0)),
        ("WEEK(SUNDAY)", "week_sunday", (1, 0)),
        ("WEEK(MONDAY)", "week_monday", (0, 1)),
        ("ISOWEEK", "week_monday", (0, 1)),
    ],
)
@pytest.mark.parametrize("name", ["DATE_DIFF", "DATETIME_DIFF"])
def test_bigquery_weeks_keep_their_start(
    con: duckdb.DuckDBPyConnection,
    name: str,
    unit: str,
    function: str,
    expected: tuple[int, int],
) -> None:
    text = _to_asql("bigquery", f"{name}(e, s, {unit})")
    assert f"DATEDIFF({function}(e), {function}(s), WEEK)" in text
    result = _round_trip(con, "bigquery", f"{name}(e, s, {unit})")
    assert (result[1], result[3]) == expected


def test_bigquery_week_starting_another_day_says_so() -> None:
    with pytest.raises(ASQLCompilationError) as raised:
        _to_asql("bigquery", "DATE_DIFF(e, s, WEEK(TUESDAY))")
    message = str(raised.value)
    assert "weeks that start on Tuesday (WEEK(TUESDAY))" in message
    assert "does not say" not in message
    assert "week_sunday(x)" in message


@pytest.mark.parametrize(
    ("read", "expression"),
    [
        ("snowflake", "DATEDIFF(week, s, e)"),
        ("snowflake", "DATEDIFF(wk, s, e)"),
        ("redshift", "DATEDIFF(week, s, e)"),
        ("clickhouse", "dateDiff('week', s, e)"),
    ],
)
def test_a_week_with_no_stated_start_is_refused(read: str, expression: str) -> None:
    # Where the week starts is the source database's setting, not in the SQL.
    with pytest.raises(ASQLCompilationError, match="counts week boundaries") as raised:
        _to_asql(read, expression)
    message = str(raised.value)
    assert "datediff(end, start, week)" in message
    assert "datediff(week(end), week(start), week)" in message


# --- DuckDB's date_sub, and ASQL's own ------------------------------------------


@pytest.mark.parametrize("unit", ["second", "minute", "hour", "day", "week", "days"])
def test_duckdb_date_sub_reads_as_whole_units(
    con: duckdb.DuckDBPyConnection, unit: str
) -> None:
    text = _to_asql("duckdb", f"date_sub('{unit}', s, e)")
    # In ASQL the call is the whole-unit difference: the SQL of `datediff`.
    call = f"date_sub('{unit}', s, e)"
    assert call in text
    whole = text.replace(call, f"datediff(e, s, {unit.upper().removesuffix('S')})")
    assert asql.transpile(text, write="duckdb") == asql.transpile(whole, write="duckdb")
    assert _round_trip(con, "duckdb", f"date_sub('{unit}', s, e)") == _run(
        con, f"SELECT date_sub('{unit}', s, e) FROM t ORDER BY i"
    )


@pytest.mark.parametrize("unit", ["month", "year", "quarter"])
def test_duckdb_date_sub_in_months_stays_as_written(
    con: duckdb.DuckDBPyConnection, unit: str
) -> None:
    # DuckDB counts Jan 31 → Feb 29 as a month, ASQL does not: not the same.
    assert _round_trip(con, "duckdb", f"date_sub('{unit}', s, e)") == _run(
        con, f"SELECT date_sub('{unit}', s, e) FROM t ORDER BY i"
    )


@pytest.mark.parametrize(
    "written",
    [
        "datediff(e, s, month)",
        "datediff(e, s)",
        "datediff(e, s, quarter)",
        "datediff(e, s, 'days')",
        "date_diff('day', s, e)",
        "date_diff('quarter', s, e)",
        "days_since(s)",
        "months_until(e)",
    ],
)
def test_asql_differences_print_as_they_were_written(written: str) -> None:
    text = sqlglot.transpile(
        f"from t select {written} as n", read="asql", write="asql"
    )[0]
    assert "month(" not in text and "day(" not in text and "quarter(" not in text
    for target in ("duckdb", "snowflake", "bigquery", "mysql", "postgres"):
        assert asql.transpile(text, write=target) == asql.transpile(
            f"from t select {written} as n", write=target
        )


# --- second review ------------------------------------------------------------


def test_mysql_timestampdiff_is_the_whole_unit_difference(
    con: duckdb.DuckDBPyConnection,
) -> None:
    text = _to_asql("mysql", "TIMESTAMPDIFF(MONTH, s, e)")
    assert "DATEDIFF(e, s, MONTH)" in text
    assert "TIMESTAMPDIFF" not in text
    assert _round_trip(con, "mysql", "TIMESTAMPDIFF(MONTH, s, e)") == _whole(
        con, "month"
    )


@pytest.mark.parametrize("read", ["starrocks", "doris", "singlestore", "spark"])
def test_a_timestampdiff_not_in_the_table_is_refused_not_reordered(read: str) -> None:
    # It printed as `TIMESTAMPDIFF(e, s, MONTH)`: not what was written, and a
    # different count on each target.
    with pytest.raises(ASQLCompilationError, match="no ASQL spelling"):
        _to_asql(read, "TIMESTAMPDIFF(MONTH, s, e)")


def test_sql_server_weeks_start_on_sunday(con: duckdb.DuckDBPyConnection) -> None:
    text = _to_asql("tsql", "DATEDIFF(week, s, e)")
    assert "week_sunday(" in text
    result = _round_trip(con, "tsql", "DATEDIFF(week, s, e)")
    # Sat 23:00 → Sun 01:00 crosses a Sunday; Sun 22:00 → Mon 02:00 does not.
    assert (result[1], result[3]) == (1, 0)


WEEK_PAIRS = [
    ("2024-03-05", "2024-03-11"),  # Tue → Mon: 6 days, a Monday crossed
    ("2024-03-05", "2024-03-12"),
    ("2024-03-04", "2024-03-10"),
    ("2024-03-09 23:00:00", "2024-03-10 01:00:00"),
    ("2024-03-10 23:00:00", "2024-03-11 01:00:00"),
    ("2024-03-12", "2024-03-05"),
    ("2024-03-11", "2024-03-05"),
    ("2024-01-01 12:00:00", "2024-03-31 11:00:00"),
    ("2023-12-25 23:59:59", "2024-01-08 00:00:00"),
]


@pytest.mark.parametrize("spelling", ["week", "weeks", "w"])
def test_duckdb_weeks_are_days_over_seven(spelling: str) -> None:
    # DuckDB's own answer, for each pair, against SQL → ASQL → SQL.
    connection = duckdb.connect()
    values = ", ".join(
        f"({i}, TIMESTAMP '{s}', TIMESTAMP '{e}')"
        for i, (s, e) in enumerate(WEEK_PAIRS)
    )
    connection.execute(f"CREATE TABLE t AS SELECT * FROM (VALUES {values}) v(i, s, e)")
    call = f"date_diff('{spelling}', s, e)"
    theirs = _run(connection, f"SELECT {call} FROM t ORDER BY i")
    assert theirs[0] == 0  # not a count of Mondays
    assert _round_trip(connection, "duckdb", call) == theirs


def test_databricks_two_arguments_are_the_days_between_dates(
    con: duckdb.DuckDBPyConnection,
) -> None:
    assert "DATEDIFF(day(e), day(s), DAY)" in _to_asql("databricks", "DATEDIFF(e, s)")
    # Dates crossed, not 24-hour days: 21 hours over a midnight is 1.
    assert _round_trip(con, "databricks", "datediff(e, s)")[:2] == [1, 1]
    documented = asql.transpile(
        "SELECT datediff(DATE'2009-07-31', DATE'2009-07-30') AS n",
        read="databricks",
        write="asql",
    )[0]
    assert _run(con, asql.transpile(documented, write="duckdb")[0]) == [1]


def test_databricks_three_arguments_in_days_are_whole_days(
    con: duckdb.DuckDBPyConnection,
) -> None:
    assert "DATEDIFF(e, s, DAY)" in _to_asql("databricks", "DATEDIFF(DAY, s, e)")
    assert _round_trip(con, "databricks", "DATEDIFF(DAY, s, e)") == _whole(con, "day")


def test_the_refusal_quotes_the_sql_as_its_dialect_writes_it() -> None:
    with pytest.raises(ASQLCompilationError) as raised:
        _to_asql("trino", "date_diff('month', s, e)")
    assert "(DATE_DIFF('MONTH', s, e))" in str(raised.value)
    with pytest.raises(ASQLCompilationError) as raised:
        sqlglot.transpile("SELECT DATEDIFF(day, s, e) FROM t", write="asql")
    # sqlglot's generic reading, which takes the last argument for the unit.
    assert "(DATEDIFF(day, s, E))" in str(raised.value)


@pytest.mark.parametrize(
    "call", ["datediff(current_date, s)", "datediff(DAY, s, current_date)"]
)
def test_databricks_days_with_a_bare_keyword_say_what_to_write(call: str) -> None:
    # `current_date` without parentheses has no position in sqlglot's tree,
    # so which form was written cannot be read off it.
    with pytest.raises(ASQLCompilationError, match="no ASQL spelling") as raised:
        _to_asql("databricks", call)
    message = str(raised.value)
    assert "current_date()" in message
    assert "read=<dialect>" not in message
    assert "datediff(day(end), day(start), day)" in message
    assert "datediff(end, start, day)" in message


def test_databricks_days_with_the_keyword_called_are_read(
    con: duckdb.DuckDBPyConnection,
) -> None:
    assert "DATEDIFF(day(CURRENT_DATE), day(s), DAY)" in _to_asql(
        "databricks", "datediff(current_date(), s)"
    )
    assert "DATEDIFF(CURRENT_DATE, s, DAY)" in _to_asql(
        "databricks", "datediff(DAY, s, current_date())"
    )
