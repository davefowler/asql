"""A date difference is the whole units elapsed, on every target that runs here.

`datediff(end, start, unit)`, and `days_since(x)` / `months_until(x)` which
are the same node against `now()`, count whole units from start to end and
truncate toward zero. Each (unit x pair of instants) below is compiled and
executed on DuckDB, on SQLite (`sqlite3`), and on PostgreSQL when
`ASQL_TEST_POSTGRES_URL` names a server; all must give the same answer.

The expected answers come from `whole_units`, a plain-Python statement of the
rule; the cases the language reference names are also written out by hand in
`NAMED`, so the reference implementation is itself held to them.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
import typing as t

import duckdb
import pytest

import asql
from asql.testing.executors import EXECUTORS, get_available_executors

UNITS = ("second", "minute", "hour", "day", "week", "month", "year")
SECONDS = {"second": 1, "minute": 60, "hour": 3600, "day": 86400, "week": 604800}

# (start, end). A value with no time of day is stored as a DATE.
PAIRS: list[tuple[str, str]] = [
    # --- the reference's examples ---
    ("2024-01-31", "2024-02-01"),  # 0 months
    ("2023-12-31", "2024-01-01"),  # 0 years
    ("2024-01-01 00:00:00", "2024-01-02 12:00:00"),  # 36 hours: 1 day
    ("2024-01-02 12:00:00", "2024-01-01 00:00:00"),  # and -1 the other way
    # --- month ends ---
    ("2024-01-31", "2024-02-28"),
    ("2024-01-31", "2024-02-29"),  # the last day of February is not a month on
    ("2024-01-31", "2024-03-01"),
    ("2023-01-31", "2023-02-28"),
    ("2024-03-31", "2024-04-30"),
    ("2024-02-29", "2025-02-28"),  # 11 months, 0 years
    ("2024-02-29", "2025-03-01"),
    ("2000-02-29", "2024-02-29"),
    ("2024-02-29 12:00:00", "2024-03-31 06:00:00"),
    # --- the same day of the month, either side of the time of day ---
    ("2024-01-15 10:00:00", "2024-02-15 09:59:59"),
    ("2024-01-15 10:00:00", "2024-02-15 10:00:00"),
    ("2020-06-15 12:30:00", "2024-06-15 12:29:59"),
    ("2020-06-15 12:30:00", "2024-06-15 12:30:00"),
    # --- year boundary ---
    ("2023-12-31 23:59:59", "2024-01-01 00:00:00"),
    ("2023-01-01", "2023-12-31"),
    ("2023-01-01", "2024-01-01"),
    # --- exact multiples, where a floating-point day count falls short ---
    ("2024-03-10 08:00:00", "2024-03-17 08:00:00"),
    ("2024-03-10 08:00:00", "2024-03-17 07:59:59"),
    ("2024-03-10 08:20:00", "2024-03-13 08:20:00"),
    # --- negative: truncated toward zero, not floored ---
    ("2024-02-01", "2024-01-31"),
    ("2024-02-28", "2024-01-31"),
    ("2024-03-01", "2024-01-31"),
    ("2025-02-28", "2024-02-29"),
    ("2024-05-31 18:00:00", "2024-01-31 19:00:00"),
    ("2024-05-31 18:00:00", "2024-01-31 17:00:00"),
    ("2024-01-01 00:00:00", "2023-12-31 23:59:59"),
    # --- the same instant ---
    ("2024-06-15", "2024-06-15"),
    ("2024-06-15 12:30:00", "2024-06-15 12:30:00"),
    # --- a DATE against a TIMESTAMP ---
    ("2024-01-31", "2024-02-28 23:59:59"),
    ("2024-01-01", "2024-01-02 12:00:00"),
    ("2024-01-15", "2024-03-15 00:00:00"),
    ("2024-01-15", "2024-03-14 23:59:59"),
    ("2024-01-01 12:00:00", "2024-01-03"),
    ("2024-01-31 00:00:01", "2024-03-31"),
    ("2024-03-31 00:00:01", "2024-01-31"),
]

# Written out by hand: (start, end) → the units the reference talks about.
NAMED: dict[tuple[str, str], dict[str, int]] = {
    ("2024-01-31", "2024-02-01"): {"month": 0, "day": 1, "week": 0},
    ("2023-12-31", "2024-01-01"): {"year": 0, "month": 0, "day": 1},
    ("2024-01-01 00:00:00", "2024-01-02 12:00:00"): {"day": 1, "hour": 36},
    ("2024-01-02 12:00:00", "2024-01-01 00:00:00"): {"day": -1, "hour": -36},
    ("2024-01-31", "2024-02-28"): {"month": 0, "day": 28, "week": 4},
    ("2024-01-31", "2024-02-29"): {"month": 0},
    ("2024-01-31", "2024-03-01"): {"month": 1},
    ("2024-02-29", "2025-02-28"): {"year": 0, "month": 11, "day": 365},
    ("2024-02-29", "2025-03-01"): {"year": 1, "month": 12},
    ("2000-02-29", "2024-02-29"): {"year": 24, "month": 288},
    ("2024-01-15 10:00:00", "2024-02-15 09:59:59"): {"month": 0, "day": 30},
    ("2024-01-15 10:00:00", "2024-02-15 10:00:00"): {"month": 1, "day": 31},
    ("2020-06-15 12:30:00", "2024-06-15 12:29:59"): {"year": 3, "month": 47},
    ("2023-12-31 23:59:59", "2024-01-01 00:00:00"): {"year": 0, "second": 1},
    ("2023-01-01", "2023-12-31"): {"year": 0, "month": 11, "week": 52},
    ("2024-03-10 08:00:00", "2024-03-17 08:00:00"): {"week": 1, "day": 7},
    ("2024-03-10 08:00:00", "2024-03-17 07:59:59"): {"week": 0, "day": 6},
    ("2024-02-28", "2024-01-31"): {"month": 0, "day": -28, "week": -4},
    ("2024-03-01", "2024-01-31"): {"month": -1},
    ("2025-02-28", "2024-02-29"): {"year": 0, "month": -11},
    ("2024-05-31 18:00:00", "2024-01-31 19:00:00"): {"month": -3},
    ("2024-05-31 18:00:00", "2024-01-31 17:00:00"): {"month": -4},
    ("2024-06-15", "2024-06-15"): dict.fromkeys(UNITS, 0),
    ("2024-01-31", "2024-02-28 23:59:59"): {"month": 0, "day": 28},
    ("2024-01-01 12:00:00", "2024-01-03"): {"day": 1, "hour": 36},
}


def _instant(text: str) -> dt.datetime:
    return dt.datetime.fromisoformat(text)


def _toward_zero(dividend: int, divisor: int) -> int:
    quotient = abs(dividend) // divisor
    return quotient if dividend >= 0 else -quotient


def whole_units(unit: str, start: str, end: str) -> int:
    """The rule, in Python: whole units elapsed, truncated toward zero."""
    first, last = _instant(start), _instant(end)
    if unit in SECONDS:
        delta = last - first
        return _toward_zero(delta.days * 86400 + delta.seconds, SECONDS[unit])
    months = (last.year - first.year) * 12 + last.month - first.month
    in_month_first = (first.day, first.time())
    in_month_last = (last.day, last.time())
    if last > first and in_month_last < in_month_first:
        months -= 1
    elif last < first and in_month_last > in_month_first:
        months += 1
    return months if unit == "month" else _toward_zero(months, 12)


def _is_date(text: str) -> bool:
    return len(text) == 10


def _kind(pair: tuple[str, str]) -> str:
    """Table name for the pair's operand types: `dd`, `dt`, `td` or `tt`."""
    return "pairs_" + "".join("d" if _is_date(value) else "t" for value in pair)


KINDS = sorted({_kind(pair) for pair in PAIRS})


def _query(kind: str, write: str) -> str:
    columns = ", ".join(f"datediff(e, s, {unit}) as {unit}_n" for unit in UNITS)
    return asql.transpile(f"from {kind} select id, {columns} order by id", write=write)[
        0
    ]


def _expected(kind: str) -> list[tuple[int, ...]]:
    return [
        (number, *(whole_units(unit, *pair) for unit in UNITS))
        for number, pair in enumerate(PAIRS)
        if _kind(pair) == kind
    ]


def _typed_rows(kind: str) -> t.Iterator[tuple[int, str, str]]:
    for number, pair in enumerate(PAIRS):
        if _kind(pair) == kind:
            yield (number, *pair)


def _sql_type(letter: str) -> str:
    return "DATE" if letter == "d" else "TIMESTAMP"


def _create_typed(execute: t.Callable[[str], object], kind: str) -> None:
    """One table per operand-type pair, the columns typed DATE or TIMESTAMP."""
    start_type, end_type = (_sql_type(letter) for letter in kind[-2:])
    execute(f"CREATE TABLE {kind} (id INT, s {start_type}, e {end_type})")
    for number, start, end in _typed_rows(kind):
        execute(
            f"INSERT INTO {kind} VALUES ({number}, "
            f"CAST('{start}' AS {start_type}), CAST('{end}' AS {end_type}))"
        )


def _describe(kind: str, rows: list[tuple[t.Any, ...]]) -> str:
    """The cells that differ from the rule, by pair and unit."""
    expected = {row[0]: row[1:] for row in _expected(kind)}
    lines = []
    for row in rows:
        for unit, got, want in zip(UNITS, row[1:], expected[row[0]], strict=True):
            if int(got) != want:
                start, end = PAIRS[row[0]]
                lines.append(f"{unit}: {start} -> {end}: got {got}, want {want}")
    return "\n".join(lines)


def test_the_reference_implementation_gives_the_named_answers() -> None:
    assert set(NAMED) <= set(PAIRS)
    for (start, end), answers in NAMED.items():
        for unit, answer in answers.items():
            assert whole_units(unit, start, end) == answer, (unit, start, end)


def test_every_operand_type_pair_is_covered() -> None:
    assert KINDS == ["pairs_dd", "pairs_dt", "pairs_td", "pairs_tt"]


@pytest.mark.parametrize("kind", KINDS)
def test_duckdb(kind: str) -> None:
    con = duckdb.connect()
    _create_typed(con.execute, kind)
    rows = con.execute(_query(kind, "duckdb")).fetchall()
    assert [row[0] for row in rows] == [row[0] for row in _expected(kind)]
    assert not _describe(kind, rows)


@pytest.mark.parametrize("kind", KINDS)
def test_sqlite(kind: str) -> None:
    # SQLite has no date types: the values are the same text.
    con = sqlite3.connect(":memory:")
    con.execute(f"CREATE TABLE {kind} (id INTEGER, s TEXT, e TEXT)")
    con.executemany(f"INSERT INTO {kind} VALUES (?, ?, ?)", list(_typed_rows(kind)))
    rows = con.execute(_query(kind, "sqlite")).fetchall()
    assert len(rows) == len(_expected(kind))
    assert not _describe(kind, rows)
    assert all(isinstance(value, int) for row in rows for value in row)


@pytest.fixture
def postgres() -> t.Iterator[t.Any]:
    if "postgres" not in get_available_executors():
        pytest.skip("no PostgreSQL server (ASQL_TEST_POSTGRES_URL)")
    executor = EXECUTORS["postgres"]()
    executor.setup()
    yield executor
    executor.teardown()


@pytest.mark.parametrize("kind", KINDS)
def test_postgres(postgres: t.Any, kind: str) -> None:
    def execute(sql: str) -> None:
        with postgres.conn.cursor() as cursor:
            cursor.execute(sql)

    _create_typed(execute, kind)
    rows = postgres.execute(_query(kind, "postgres"))
    assert len(rows) == len(_expected(kind))
    assert not _describe(kind, rows)


class TestAgainstNow:
    """`*_since` / `*_until` are the same difference, with `now()` on one side."""

    @pytest.mark.parametrize("write", ["duckdb", "sqlite", "postgres"])
    @pytest.mark.parametrize("unit", UNITS)
    def test_same_sql_as_the_two_instant_form(self, unit: str, write: str) -> None:
        since = asql.transpile(f"from t select {unit}s_since(c) as n", write=write)
        until = asql.transpile(f"from t select {unit}s_until(c) as n", write=write)
        assert since == asql.transpile(
            f"from t select datediff(now(), c, {unit}) as n", write=write
        )
        assert until == asql.transpile(
            f"from t select datediff(c, now(), {unit}) as n", write=write
        )

    def _columns(self) -> str:
        since = ", ".join(f"{unit}s_since(past) as {unit}_since" for unit in UNITS)
        until = ", ".join(f"{unit}s_until(future) as {unit}_until" for unit in UNITS)
        return f"{since}, {until}"

    # 40 days and 5 hours either side of now: every unit has a whole answer
    # that a second's delay between insert and query does not move.
    WANT: t.ClassVar[dict[str, int]] = {
        "minute": 57900,
        "hour": 965,
        "day": 40,
        "week": 5,
        "month": 1,
        "year": 0,
    }

    def _check(self, row: tuple[t.Any, ...]) -> None:
        got = dict(zip([*UNITS, *(f"{u}_until" for u in UNITS)], row, strict=True))
        for unit, want in self.WANT.items():
            assert int(got[unit]) == want, unit
            # A moment has passed since the row was written.
            assert int(got[f"{unit}_until"]) in (want, want - 1), unit
        assert 3474000 <= int(got["second"]) <= 3474060

    def test_duckdb(self) -> None:
        con = duckdb.connect()
        # A zoneless column against now() is read in the session's zone, and
        # 965 wall-clock hours span a daylight-saving change in some zones:
        # the session time zone is one of the things not held equal.
        con.execute("SET TimeZone = 'UTC'")
        con.execute(
            "CREATE TABLE t AS SELECT "
            "CAST(CURRENT_TIMESTAMP AS TIMESTAMP) - INTERVAL '965 hours' AS past, "
            "CAST(CURRENT_TIMESTAMP AS TIMESTAMP) + INTERVAL '965 hours' AS future"
        )
        sql = asql.transpile(f"from t select {self._columns()}", write="duckdb")[0]
        row = con.execute(sql).fetchone()
        assert row is not None
        self._check(row)

    def test_sqlite(self) -> None:
        con = sqlite3.connect(":memory:")
        con.execute(
            "CREATE TABLE t AS SELECT datetime('now', '-965 hours') AS past, "
            "datetime('now', '+965 hours') AS future"
        )
        sql = asql.transpile(f"from t select {self._columns()}", write="sqlite")[0]
        self._check(con.execute(sql).fetchone())

    def test_postgres(self, postgres: t.Any) -> None:
        with postgres.conn.cursor() as cursor:
            cursor.execute(
                "CREATE TABLE t AS SELECT "
                "LOCALTIMESTAMP - INTERVAL '965 hours' AS past, "
                "LOCALTIMESTAMP + INTERVAL '965 hours' AS future"
            )
        sql = asql.transpile(f"from t select {self._columns()}", write="postgres")[0]
        self._check(postgres.execute(sql)[0])


# --- a difference inside another's operand ----------------------------------

# (ASQL, the same in terms of the rule): the inner difference decides which
# value the outer one is taken from, so an inner boundary count shows.
NESTED: list[tuple[str, t.Callable[[str, str], int]]] = [
    (
        "datediff(e, datediff(e, s, day) >= 1 ? s : e, hour)",
        lambda s, e: whole_units("hour", s if whole_units("day", s, e) >= 1 else e, e),
    ),
    (
        "datediff(e, datediff(e, s, month) >= 1 ? s : e, day)",
        lambda s, e: whole_units("day", s if whole_units("month", s, e) >= 1 else e, e),
    ),
    (
        "datediff(e, datediff(e, s, year) <= -1 ? s : e, month)",
        lambda s, e: whole_units(
            "month", s if whole_units("year", s, e) <= -1 else e, e
        ),
    ),
    (
        "datediff(e, s, month) - datediff(e, s, year) * 12",
        lambda s, e: whole_units("month", s, e) - whole_units("year", s, e) * 12,
    ),
]


def _nested_query(kind: str, write: str) -> str:
    columns = ", ".join(f"{text} as n{i}" for i, (text, _) in enumerate(NESTED))
    return asql.transpile(f"from {kind} select id, {columns} order by id", write=write)[
        0
    ]


def _nested_expected(kind: str) -> list[tuple[int, ...]]:
    return [
        (number, *(rule(*pair) for _, rule in NESTED))
        for number, pair in enumerate(PAIRS)
        if _kind(pair) == kind
    ]


def _integers(rows: list[tuple[t.Any, ...]]) -> list[tuple[int, ...]]:
    return [tuple(int(value) for value in row) for row in rows]


def test_the_nested_cases_tell_an_inner_boundary_count_apart() -> None:
    # 2024-01-01 → 2024-01-02 12:00 has crossed... the pairs include ones
    # where a boundary is crossed with no whole unit elapsed.
    assert whole_units("day", "2023-12-31 23:59:59", "2024-01-01 00:00:00") == 0
    assert ("2023-12-31 23:59:59", "2024-01-01 00:00:00") in PAIRS


@pytest.mark.parametrize("kind", KINDS)
def test_nested_duckdb(kind: str) -> None:
    con = duckdb.connect()
    _create_typed(con.execute, kind)
    rows = con.execute(_nested_query(kind, "duckdb")).fetchall()
    assert _integers(rows) == _nested_expected(kind)


@pytest.mark.parametrize("kind", KINDS)
def test_nested_sqlite(kind: str) -> None:
    con = sqlite3.connect(":memory:")
    con.execute(f"CREATE TABLE {kind} (id INTEGER, s TEXT, e TEXT)")
    con.executemany(f"INSERT INTO {kind} VALUES (?, ?, ?)", list(_typed_rows(kind)))
    rows = con.execute(_nested_query(kind, "sqlite")).fetchall()
    assert _integers(rows) == _nested_expected(kind)


@pytest.mark.parametrize("kind", KINDS)
def test_nested_postgres(postgres: t.Any, kind: str) -> None:
    def execute(sql: str) -> None:
        with postgres.conn.cursor() as cursor:
            cursor.execute(sql)

    _create_typed(execute, kind)
    rows = postgres.execute(_nested_query(kind, "postgres"))
    assert _integers(rows) == _nested_expected(kind)
