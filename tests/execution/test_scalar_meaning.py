"""Values databases compute differently give ASQL's answer on each:
`max(a, b)`, a number made whole before a cast, slices from the end, the
date differences written `days(b - a)` and `days_between(a, b)`."""

from __future__ import annotations

import typing as t

import pytest

import asql
from asql.errors import ASQLCompilationError
from asql.schema import Schema

from .engines import Tables, engines, normalized, rows_by_engine, run_sql, same_rows

PAIRS = [(1, 5, 9), (2, None, 4), (3, 7, None), (4, None, None), (5, 3, 3), (6, -2, -8)]
NUMBERS: Tables = {
    "pairs": ({"id": "INT", "a": "INT", "b": "INT"}, PAIRS),
    "prices": (
        {"id": "INT", "price": "DECIMAL(10, 2)", "code": "VARCHAR"},
        [
            (1, "2.70", "12"),
            (2, "2.20", "-7"),
            (3, "-2.70", "0"),
            (4, "-2.20", "41"),
            (5, "3.00", "5"),
            (6, "0.50", "6"),
            (7, "-0.50", "7"),
            (8, "1.50", "8"),
            (9, None, None),
        ],
    ),
    "words": (
        {"id": "INT", "name": "VARCHAR", "n": "INT"},
        [(1, "alphabet", 3), (2, "ab", 3), (3, "", 0), (4, None, 2), (5, "xyz", 0)],
    ),
}


def _largest(*values: int | None) -> int | None:
    present = [value for value in values if value is not None]
    return max(present) if present else None


def _smallest(*values: int | None) -> int | None:
    present = [value for value in values if value is not None]
    return min(present) if present else None


def test_the_largest_of_several_values_ignores_null() -> None:
    rows = same_rows(
        NUMBERS,
        "from pairs order by id select max(a, b) as hi, min(a, b) as lo, "
        "max(a, b, 0) as hi0, min(a, b, 0) as lo0, max(min(a, b), 0) as inner",
        True,
    )
    assert rows == [
        (
            _largest(a, b),
            _smallest(a, b),
            _largest(a, b, 0),
            _smallest(a, b, 0),
            _largest(_smallest(a, b), 0),
        )
        for _, a, b in PAIRS
    ]


def test_one_argument_is_still_the_aggregate() -> None:
    assert same_rows(NUMBERS, "from pairs select max(a) as hi, min(b) as lo") == [
        (7, -8)
    ]


def test_a_greatest_written_as_one_is_the_databases() -> None:
    """DuckDB's and PostgreSQL's GREATEST ignore NULL and SQLite's MAX(a, b)
    is NULL for one: what each gives is its own, not made the same."""
    by_engine = rows_by_engine(
        NUMBERS, "from pairs where id = 2 select greatest(a, b) as hi"
    )
    assert by_engine["duckdb"] == [(4,)]
    assert by_engine["sqlite"] == [(None,)]
    if "postgres" in by_engine:
        assert by_engine["postgres"] == [(4,)]


def test_a_number_is_made_whole_the_way_the_query_says() -> None:
    """A cast to an integer follows the database for a fraction (PostgreSQL
    rounds, SQLite drops it); `round`, `floor`, `trunc` and `ceil` say which,
    and mean the same on each."""
    rows = same_rows(
        NUMBERS,
        "from prices order by id select round(price)::INT as r, "
        "floor(price)::INT as f, trunc(price)::INT as t, ceil(price)::INT as c, "
        "code::INT as n",
        True,
    )
    # A half goes away from zero, as a decimal rounds on every database.
    assert rows == [
        (3, 2, 2, 3, 12),
        (2, 2, 2, 3, -7),
        (-3, -3, -2, -2, 0),
        (-2, -3, -2, -2, 41),
        (3, 3, 3, 3, 5),
        (1, 0, 0, 1, 6),
        (-1, -1, 0, 0, 7),
        (2, 1, 1, 2, 8),
        (None, None, None, None, None),
    ]


def test_slices_from_either_end() -> None:
    rows = same_rows(
        NUMBERS,
        "from words order by id select name[-2:] as last2, name[:3] as first3, "
        "right(name, n) as last_n, left(name, n) as first_n",
        True,
    )
    assert rows == [
        ("et", "alp", "bet", "alp"),
        ("ab", "ab", "ab", "ab"),
        ("", "", "", ""),
        (None, None, None, None),
        ("yz", "xyz", "", ""),
    ]


SPANS = [
    ("2024-01-31", "2024-02-29"),
    ("2024-01-31", "2024-03-01"),
    ("2023-12-31", "2024-01-01"),
    ("2024-01-01", "2024-12-31"),
    ("2024-01-15", "2025-01-15"),
    ("2024-03-10", "2024-03-01"),
    ("2020-02-29", "2025-02-28"),
    ("2024-01-01", "2024-01-01"),
]
DATES: Tables = {
    "spans": (
        {"id": "INT", "s": "DATE", "e": "DATE"},
        [(i, *p) for i, p in enumerate(SPANS)],
    )
}
UNITS = ["second", "minute", "hour", "day", "week", "month", "quarter", "year"]


@pytest.mark.parametrize("unit", UNITS)
def test_three_spellings_of_one_difference(unit: str) -> None:
    rows = same_rows(
        DATES,
        f"from spans order by id select datediff(e, s, {unit}) as a, "
        f"{unit}s(e - s) as b, {unit}s_between(e, s) as c, "
        f"{unit}_between(e, s) as d",
        True,
    )
    assert all(len(set(row)) == 1 for row in rows), rows


def test_whole_quarters_and_years() -> None:
    rows = same_rows(
        DATES,
        "from spans order by id select days(e - s) as d, months(e - s) as m, "
        "quarters(e - s) as q, years(e - s) as y",
        True,
    )
    assert rows == [
        (29, 0, 0, 0),
        (30, 1, 0, 0),
        (1, 0, 0, 0),
        (365, 11, 3, 0),
        (366, 12, 4, 1),
        (-9, 0, 0, 0),
        (1826, 59, 19, 4),
        (0, 0, 0, 0),
    ]


def test_a_unit_of_something_else_is_refused_with_what_to_write() -> None:
    with pytest.raises(ASQLCompilationError) as refused:
        asql.transpile("from spans select days(e) as d")
    assert refused.value.code == "ERR-UNIT-OF-DIFFERENCE"
    for fix in ("days(e - s)", "datediff(e, s, day)", "days_between(e, s)", "day(e)"):
        assert asql.transpile(f"from spans select {fix} as d")


def test_relative_quarters() -> None:
    for target in ("duckdb", "sqlite", "postgres"):
        assert asql.transpile(
            "from spans where s > 3 quarters ago", write=target
        ) == asql.transpile("from spans where s > 9 months ago", write=target)


def _columns(query: str) -> dict[str, tuple[list[str], list[tuple[t.Any, ...]]]]:
    schema = Schema.from_dict(
        {"tables": {"words": {"columns": list(NUMBERS["words"][0])}}}
    )
    found = {}
    for engine in engines():
        sql = asql.transpile(query, write=engine, schema=schema)[0]
        names, rows = run_sql(engine, NUMBERS, sql)
        found[engine] = (names, normalized(rows))
    return found


@pytest.mark.parametrize(
    ("query", "names"),
    [
        # A replaced column follows the ones kept, in the order written.
        ("from words replace name with upper(name)", ["id", "n", "name"]),
        (
            "from words replace name with upper(name), id with id + 1",
            ["n", "name", "id"],
        ),
        ("from words rename name as word", ["id", "n", "word"]),
        ("from words except n", ["id", "name"]),
    ],
)
def test_column_steps_give_the_same_columns_in_the_same_order(
    query: str, names: list[str]
) -> None:
    found = _columns(query)
    assert {engine: columns for engine, (columns, _) in found.items()} == dict.fromkeys(
        found, names
    )
    assert len({repr(rows) for _, rows in found.values()}) == 1, found
