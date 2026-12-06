"""SQL → ASQL keeps what a date difference counts.

ASQL's `datediff(end, start, unit)` is the whole units elapsed. The DATEDIFF
of DuckDB, Snowflake, Redshift, BigQuery (DATE_DIFF, DATETIME_DIFF) and MySQL
counts the unit boundaries crossed, so printing one as `DATEDIFF(e, s, UNIT)`
would change its answer. It is printed as the difference of the truncated
values instead, which is the same count on every target.

Each case runs the original SQL (as sqlglot writes it for DuckDB) and
SQL → ASQL → SQL on DuckDB, over instants where the two meanings differ.
"""

from __future__ import annotations

import typing as t

import duckdb
import pytest
import sqlglot

import asql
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


def _run(con: duckdb.DuckDBPyConnection, sql: str) -> list[int]:
    return [int(row[0]) for row in con.execute(sql).fetchall()]


def _to_asql(read: str, expression: str) -> str:
    return sqlglot.transpile(
        f"SELECT {expression} AS n FROM t ORDER BY i", read=read, write="asql"
    )[0]


def _round_trip(
    con: duckdb.DuckDBPyConnection, read: str, expression: str
) -> list[int]:
    return _run(con, asql.transpile(_to_asql(read, expression), write="duckdb")[0])


def _whole(con: duckdb.DuckDBPyConnection, unit: str) -> list[int]:
    query = f"from t order by i select datediff(e, s, {unit}) as n"
    return _run(con, asql.transpile(query, write="duckdb")[0])


UNITS = ["second", "minute", "hour", "day", "month", "year"]

# The difference function of each source dialect, per unit.
SOURCES: dict[str, t.Callable[[str], str]] = {
    "duckdb date_diff": lambda u: f"date_diff('{u}', s, e)",
    "duckdb datediff": lambda u: f"datediff('{u}', s, e)",
    "snowflake DATEDIFF": lambda u: f"DATEDIFF({u}, s, e)",
    "snowflake TIMESTAMPDIFF": lambda u: f"TIMESTAMPDIFF({u}, s, e)",
    "redshift DATEDIFF": lambda u: f"DATEDIFF({u}, s, e)",
    "bigquery DATE_DIFF": lambda u: f"DATE_DIFF(e, s, {u.upper()})",
    "bigquery DATETIME_DIFF": lambda u: f"DATETIME_DIFF(e, s, {u.upper()})",
    # Whole units by BigQuery's and MySQL's own rules: kept as they are.
    "bigquery TIMESTAMP_DIFF": lambda u: f"TIMESTAMP_DIFF(e, s, {u.upper()})",
    "mysql TIMESTAMPDIFF": lambda u: f"TIMESTAMPDIFF({u.upper()}, s, e)",
}


@pytest.mark.parametrize("unit", UNITS)
@pytest.mark.parametrize("source", list(SOURCES))
def test_round_trip_keeps_the_answer(
    con: duckdb.DuckDBPyConnection, source: str, unit: str
) -> None:
    read = source.split()[0]
    expression = SOURCES[source](unit)
    original = sqlglot.transpile(
        f"SELECT {expression} AS n FROM t ORDER BY i", read=read, write="duckdb"
    )[0]
    assert _round_trip(con, read, expression) == _run(con, original)


def test_mysql_datediff_counts_days(con: duckdb.DuckDBPyConnection) -> None:
    original = sqlglot.transpile(
        "SELECT DATEDIFF(e, s) AS n FROM t ORDER BY i", read="mysql", write="duckdb"
    )[0]
    assert _round_trip(con, "mysql", "DATEDIFF(e, s)") == _run(con, original)
    assert _run(con, original) == [1, 1, 1, 1, -1, 96]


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


@pytest.mark.parametrize(
    ("read", "expression"),
    [
        ("duckdb", "date_diff('week', s, e)"),
        ("snowflake", "DATEDIFF(week, s, e)"),
    ],
)
def test_a_week_with_no_stated_start_is_refused(read: str, expression: str) -> None:
    # Where the week starts is the source database's setting, not in the SQL.
    with pytest.raises(ASQLCompilationError, match="counts week boundaries") as raised:
        _to_asql(read, expression)
    message = str(raised.value)
    assert "datediff(end, start, week)" in message
    assert "datediff(week(end), week(start), week)" in message


@pytest.mark.parametrize("unit", ["second", "minute", "hour", "day", "week"])
def test_duckdb_date_sub_reads_as_whole_units(
    con: duckdb.DuckDBPyConnection, unit: str
) -> None:
    text = _to_asql("duckdb", f"date_sub('{unit}', s, e)")
    # In ASQL the call is the whole-unit difference, and prints as one.
    again = sqlglot.transpile(text, read="asql", write="asql")[0]
    assert f"DATEDIFF(e, s, {unit.upper()})" in again
    assert _round_trip(con, "duckdb", f"date_sub('{unit}', s, e)") == _run(
        con, f"SELECT date_sub('{unit}', s, e) FROM t ORDER BY i"
    )


@pytest.mark.parametrize("unit", ["month", "year"])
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
        "date_diff('day', s, e)",
        "days_since(s)",
        "months_until(e)",
    ],
)
def test_asql_differences_print_as_whole_units(written: str) -> None:
    text = sqlglot.transpile(
        f"from t select {written} as n", read="asql", write="asql"
    )[0]
    assert "month(" not in text and "day(" not in text
    for target in ("duckdb", "snowflake", "bigquery", "mysql", "postgres"):
        assert asql.transpile(text, write=target) == asql.transpile(
            f"from t select {written} as n", write=target
        )
