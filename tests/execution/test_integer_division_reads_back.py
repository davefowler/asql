"""Integer division printed as ASQL is still integer division.

`years_since(d)` on DuckDB is the whole months elapsed `// 12`. SQL → ASQL
printed `a // b` as `(a / b)::BIGINT`, sqlglot's fallback for a dialect
without the operator: a division and a cast, which rounds (23 months is two
years) where `//` truncates (one). ASQL writes it `a div b`.

Each query is compiled to DuckDB SQL, that SQL printed as ASQL and compiled
again, and both are run: the rows are the same.
"""

from __future__ import annotations

import duckdb
import pytest
import sqlglot
from sqlglot import exp

import asql

UNITS = ["year", "quarter", "month", "week", "day", "hour"]


@pytest.fixture(scope="module")
def con() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    # Pairs a whole number of units apart, just under, and just over; in
    # both directions; and a null.
    con.sql(
        "create table spans as select * from (values "
        "(timestamp '2020-01-15 10:00:00', timestamp '2021-12-14 09:00:00'), "
        "(timestamp '2020-01-15 10:00:00', timestamp '2021-12-15 10:00:00'), "
        "(timestamp '2020-01-15 10:00:00', timestamp '2022-01-15 09:59:59'), "
        "(timestamp '2020-01-15 10:00:00', timestamp '2022-01-15 10:00:00'), "
        "(timestamp '2020-01-15 10:00:00', timestamp '2023-07-01 00:00:00'), "
        "(timestamp '2022-01-15 10:00:00', timestamp '2020-02-14 09:00:00'), "
        "(timestamp '2023-07-01 00:00:00', timestamp '2020-01-15 10:00:00'), "
        "(timestamp '2020-01-15 10:00:00', NULL)) t(a, b)"
    )
    con.sql(
        "create table n as select * from (values (23, 12), (24, 12), (-23, 12), "
        "(23, -12), (7, 2), (-7, 2), (0, 5), (NULL, 3)) t(a, b)"
    )
    return con


def _read_back(query: str) -> tuple[str, str, str]:
    (sql,) = asql.transpile(query)
    (printed,) = asql.transpile(sql, read="duckdb", write="asql")
    (back,) = asql.transpile(printed)
    return sql, printed, back


@pytest.mark.parametrize("unit", UNITS)
def test_a_date_difference_reads_back_to_the_same_rows(
    con: duckdb.DuckDBPyConnection, unit: str
) -> None:
    sql, printed, back = _read_back(
        f"from spans select a, b, datediff(b, a, {unit}) as n order by a, b"
    )
    assert con.sql(back).fetchall() == con.sql(sql).fetchall(), printed


@pytest.mark.parametrize("function", ["years_since", "years_until"])
def test_since_and_until_keep_their_integer_division(function: str) -> None:
    sql, printed, back = _read_back(f"from spans select {function}(a) as n")
    assert sqlglot.parse_one(sql, read="duckdb").find(exp.IntDiv) is not None
    assert "BIGINT" not in printed
    divisions = [
        sqlglot.parse_one(each, read="duckdb").find_all(exp.IntDiv)
        for each in (sql, back)
    ]
    assert [len(list(each)) for each in divisions] == [1, 1], printed


def test_written_in_sql(con: duckdb.DuckDBPyConnection) -> None:
    sql = "SELECT a, b, a // b AS q, (a + 1) // (b - 1) AS r FROM n ORDER BY a, b"
    (printed,) = asql.transpile(sql, read="duckdb", write="asql")
    assert "a div b" in printed
    (back,) = asql.transpile(printed)
    assert con.sql(back).fetchall() == con.sql(sql).fetchall(), printed


def test_written_in_asql(con: duckdb.DuckDBPyConnection) -> None:
    query = "from n where a is not null select a, b, a div b as q order by a, b"
    (sql,) = asql.transpile(query)
    assert con.sql(sql).fetchall() == [
        (-23, 12, -1),
        (-7, 2, -3),
        (0, 5, 0),
        (7, 2, 3),
        (23, -12, -1),
        (23, 12, 1),
        (24, 12, 2),
    ]
    (printed,) = asql.transpile(query, write="asql")
    assert "a div b" in printed
