"""A column named like a function word, in `order by ... nulls last`.

`month created_at` is `month(created_at)`: a function word followed by a
name is the paren-free call. `order by month nulls last` is the column
`month`, sorted with nulls last; it was read as `month(nulls)` and refused
at `last`. SQL → ASQL prints exactly that for `ORDER BY month NULLS LAST`,
so the printed query did not read back.
"""

from __future__ import annotations

import pytest
import sqlglot

import asql

NAMES = [
    "month",
    "year",
    "day",
    "week",
    "quarter",
    "hour",
    "minute",
    "second",
    "count",
    "sum",
    "avg",
    "min",
    "max",
    "total",
    "average",
    "uniq",
]


def _same(sql: str, expected: str) -> None:
    assert sqlglot.parse_one(sql, read="duckdb") == sqlglot.parse_one(
        expected, read="duckdb"
    ), sql


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("{n} nulls last", "{n} NULLS LAST"),
        ("{n} nulls first", "{n} NULLS FIRST"),
        ("-{n} nulls first", "{n} DESC NULLS FIRST"),
        ("{n} desc nulls last", "{n} DESC NULLS LAST"),
        ("{n} asc", "{n} NULLS FIRST"),
        ("{n}, id nulls last", "{n} NULLS FIRST, id NULLS LAST"),
        ("id, {n} nulls last", "id NULLS FIRST, {n} NULLS LAST"),
        ("{n}", "{n} NULLS FIRST"),
    ],
)
def test_hand_written(name: str, written: str, expected: str) -> None:
    (sql,) = asql.transpile(f"from t order by {written.format(n=name)}")
    _same(sql, f"SELECT * FROM t ORDER BY {expected.format(n=name)}")


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize(
    "order",
    ["{n} NULLS LAST", "{n} DESC NULLS FIRST", "{n} NULLS FIRST, id DESC NULLS LAST"],
)
def test_sql_to_asql_reads_back(name: str, order: str) -> None:
    sql = f"SELECT * FROM t ORDER BY {order.format(n=name)}"
    (printed,) = asql.transpile(sql, read="duckdb", write="asql")
    (back,) = asql.transpile(printed)
    _same(back, sql)


@pytest.mark.parametrize("name", NAMES)
def test_in_a_window_and_before_a_step(name: str) -> None:
    (sql,) = asql.transpile(
        f"from t select id, row_number() over (order by {name} nulls last) as n"
    )
    _same(sql, f"SELECT id, ROW_NUMBER() OVER (ORDER BY {name} NULLS LAST) AS n FROM t")
    (sql,) = asql.transpile(f"from t order by {name} nulls last limit 3")
    _same(sql, f"SELECT * FROM t ORDER BY {name} NULLS LAST LIMIT 3")


def test_the_paren_free_call_still_takes_its_argument() -> None:
    (sql,) = asql.transpile("from t order by month created_at nulls last")
    _same(sql, "SELECT * FROM t ORDER BY DATE_TRUNC('MONTH', created_at) NULLS LAST")
    (sql,) = asql.transpile("from t group by region (sum amount)")
    _same(sql, "SELECT region, SUM(amount) AS sum_amount FROM t GROUP BY region")


def test_a_column_named_nulls_is_still_an_argument() -> None:
    (sql,) = asql.transpile("from t group by region (sum nulls as n)")
    _same(sql, "SELECT region, SUM(nulls) AS n FROM t GROUP BY region")
