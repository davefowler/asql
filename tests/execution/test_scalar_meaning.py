"""Values databases compute differently give ASQL's answer on each:
`max(a, b)`, a cast to an integer, slices from the end, the date
differences written `days(b - a)` and `days_between(a, b)`."""

from __future__ import annotations

import typing as t

import pytest

import asql
from asql.errors import ASQLCompilationError
from asql.schema import Schema

from .engines import Tables, engines, normalized, run_sql, same_rows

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


@pytest.mark.parametrize(("big", "small"), [("max", "min"), ("greatest", "least")])
def test_the_largest_of_several_values_ignores_null(big: str, small: str) -> None:
    rows = same_rows(
        NUMBERS,
        f"from pairs order by id select {big}(a, b) as hi, {small}(a, b) as lo, "
        f"{big}(a, b, 0) as hi0, {small}(a, b, 0) as lo0",
        True,
    )
    assert rows == [
        (_largest(a, b), _smallest(a, b), _largest(a, b, 0), _smallest(a, b, 0))
        for _, a, b in PAIRS
    ]


def test_one_argument_is_still_the_aggregate() -> None:
    assert same_rows(NUMBERS, "from pairs select max(a) as hi, min(b) as lo") == [
        (7, -8)
    ]


def test_a_cast_to_an_integer_rounds() -> None:
    rows = same_rows(
        NUMBERS,
        "from prices order by id select price::INT as i, price::BIGINT as b, "
        "floor(price)::INT as f, code::INT as c",
        True,
    )
    # Half goes away from zero, as a decimal rounds on every database.
    assert rows == [
        (3, 3, 2, 12),
        (2, 2, 2, -7),
        (-3, -3, -3, 0),
        (-2, -2, -3, 41),
        (3, 3, 3, 5),
        (1, 1, 0, 6),
        (-1, -1, -1, 7),
        (2, 2, 1, 8),
        (None, None, None, None),
    ]


BIG = 2**53 + 1  # the first integer a double cannot hold
WHOLE: Tables = {
    "ids": (
        {"id": "BIGINT", "code": "VARCHAR", "amount": "DOUBLE"},
        [
            (BIG, str(BIG), 2.7),
            (-BIG, str(-BIG), -2.7),
            (7, "7", 0.2),
            (None, None, None),
        ],
    )
}
WHOLE_SCHEMA = Schema.from_dict(
    {
        "tables": {
            "ids": {
                "columns": [
                    {"name": "id", "type": "BIGINT"},
                    {"name": "code", "type": "VARCHAR"},
                    {"name": "amount", "type": "DOUBLE"},
                ]
            }
        }
    }
)


@pytest.mark.parametrize("schema", [None, WHOLE_SCHEMA], ids=["untyped", "typed"])
@pytest.mark.parametrize(
    "written",
    ["id::BIGINT", "(id + 0)::BIGINT", "code::BIGINT", "max(id, 0)::BIGINT"],
)
def test_a_cast_of_a_whole_value_keeps_every_digit(
    schema: Schema | None, written: str
) -> None:
    """It was CAST(ROUND(id) AS INTEGER) on SQLite, whose ROUND returns a
    double: 2^53 + 1 came back as 2^53. Text is cast as it is."""
    settings = {"schema": schema} if schema else {}
    rows = same_rows(
        WHOLE,
        f"from ids order by amount select {written} as v, amount::INT as w",
        **settings,
    )
    assert rows == sorted(
        [
            (BIG if "max" not in written else BIG, 3),
            (-BIG if "max" not in written else 0, -3),
            (7, 0),
            (None if "max" not in written else 0, None),
        ],
        key=repr,
    )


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
