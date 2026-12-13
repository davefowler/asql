"""Date parts and truncations give the same values on every database."""

from __future__ import annotations

import datetime as dt

import pytest

import asql
from asql.errors import ASQLDialectError

from .engines import Tables, same_rows

# Year ends on every weekday, a leap day, quarter ends, and each day of a week.
DAYS = [
    "2020-12-31",
    "2021-01-01",
    "2021-01-03",
    "2021-01-04",
    "2023-01-01",
    "2024-02-29",
    "2024-03-31",
    "2024-04-01",
    "2024-06-30",
    "2024-09-30",
    "2024-12-29",
    "2024-12-30",
    "2024-12-31",
    "2026-01-01",
    *(f"2025-07-{day:02d}" for day in range(6, 14)),
]
MOMENTS = [
    "2024-03-15 13:45:59",
    "2024-01-01 00:00:00",
    "2024-12-31 23:59:59",
    "2021-01-03 00:00:01",
    "2025-06-30 06:07:08",
]
TABLES: Tables = {
    "days": (
        {"id": "INT", "d": "DATE"},
        [*enumerate(DAYS), (len(DAYS), None)],
    ),
    "moments": (
        {"id": "INT", "ts": "TIMESTAMP"},
        [*enumerate(MOMENTS), (len(MOMENTS), None)],
    ),
}


def _day(text: str) -> dt.date:
    return dt.date.fromisoformat(text)


def _expected_parts(text: str) -> tuple[int, ...]:
    day = _day(text)
    return (
        day.isocalendar().week,
        day.isoweekday() % 7,
        day.day,
        day.timetuple().tm_yday,
        day.month,
        (day.month + 2) // 3,
    )


PARTS = (
    "week of year d as w, day of week d as dw, day of month d as dm, "
    "day of year d as dy, month of year d as m, quarter of year d as q"
)
PART_CALLS = (
    "week_of_year(d) as w, day_of_week(d) as dw, day_of_month(d) as dm, "
    "day_of_year(d) as dy, month_of_year(d) as m, quarter_of_year(d) as q"
)


@pytest.mark.parametrize("parts", [PARTS, PART_CALLS], ids=["words", "calls"])
def test_parts_of_a_date(parts: str) -> None:
    rows = same_rows(
        TABLES, f"from days where d is not null order by id select {parts}", True
    )
    assert rows == [_expected_parts(text) for text in DAYS]


def test_parts_of_a_timestamp() -> None:
    rows = same_rows(
        TABLES,
        "from moments where ts is not null order by id select "
        "week of year ts as w, day of week ts as dw, day of year ts as dy, "
        "quarter of year ts as q, extract(hour from ts) as h, "
        "extract(minute from ts) as mi, extract(second from ts) as s, "
        "extract(year from ts) as y",
        True,
    )
    expected = []
    for text in MOMENTS:
        at = dt.datetime.fromisoformat(text)
        expected.append(
            (
                at.isocalendar().week,
                at.isoweekday() % 7,
                at.timetuple().tm_yday,
                (at.month + 2) // 3,
                at.hour,
                at.minute,
                at.second,
                at.year,
            )
        )
    assert rows == expected


def _starts(day: dt.date) -> tuple[str, ...]:
    monday = day - dt.timedelta(days=day.weekday())
    sunday = day - dt.timedelta(days=day.isoweekday() % 7)
    return (
        day.replace(month=1, day=1).isoformat(),
        day.replace(month=3 * ((day.month - 1) // 3) + 1, day=1).isoformat(),
        day.replace(day=1).isoformat(),
        monday.isoformat(),
        monday.isoformat(),
        sunday.isoformat(),
        day.isoformat(),
    )


TRUNCATIONS = (
    "year({0}) as y, quarter({0}) as q, month({0}) as m, week({0}) as w, "
    "week_monday({0}) as wm, week_sunday({0}) as ws, day({0}) as d0"
)


def test_truncations_of_a_date() -> None:
    rows = same_rows(
        TABLES,
        f"from days where d is not null order by id select {TRUNCATIONS.format('d')}",
        True,
    )
    assert rows == [_starts(_day(text)) for text in DAYS]


def test_truncations_of_a_timestamp() -> None:
    rows = same_rows(
        TABLES,
        "from moments where ts is not null order by id select "
        f"{TRUNCATIONS.format('ts')}, hour(ts) as h, minute(ts) as mi, "
        "second(ts) as s",
        True,
    )
    expected = []
    for text in MOMENTS:
        at = dt.datetime.fromisoformat(text)
        clock = tuple(
            stamp.isoformat(sep=" ").removesuffix(" 00:00:00")
            for stamp in (
                at.replace(minute=0, second=0),
                at.replace(second=0),
                at,
            )
        )
        expected.append((*_starts(at.date()), *clock))
    assert rows == expected


def test_null_stays_null() -> None:
    rows = same_rows(
        TABLES,
        "from days where d is null select month(d) as m, week(d) as w, "
        "quarter(d) as q, week of year d as wy, quarter of year d as qy",
    )
    assert rows == [(None,) * 5]


def test_grouping_by_a_truncation() -> None:
    rows = same_rows(
        TABLES, "from days where d is not null group by quarter(d) (# as n)"
    )
    assert ("2024-10-01", 3) in rows and ("2025-07-01", 8) in rows


def test_a_time_zone_is_refused_on_sqlite_with_what_to_write() -> None:
    with pytest.raises(ASQLDialectError) as refused:
        asql.transpile("from moments select ts::UTC as utc", write="sqlite")
    assert refused.value.code == "ERR-TARGET-NO-TIME-ZONES"
    # What the error offers compiles.
    assert asql.transpile(
        "from moments select ts::timestamp - 8 hours as shifted", write="sqlite"
    )


def test_a_target_with_no_entry_is_refused() -> None:
    with pytest.raises(ASQLDialectError) as refused:
        asql.transpile("from days select week of year d as w", write="teradata")
    assert refused.value.code == "ERR-TARGET-NOT-COVERED"
