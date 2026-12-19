"""One model of what a SELECT reads and returns (`asql/relations.py`).

Each case here was a place where two passes answered "what are this
relation's columns" or "are these two names the same" differently. They are
tested by running the SQL (compiled for PostgreSQL, which has no
`* EXCLUDE`, run on DuckDB, which reads the same text) over seeded rows.
"""

from __future__ import annotations

import datetime as dt
import typing as t

import duckdb
import pytest
import sqlglot
from sqlglot import exp

import asql

SCHEMA: dict[str, t.Any] = {
    "tables": {"orders": {"columns": ["amount", "user_id", "created_at"]}}
}
SCHEMAS = pytest.mark.parametrize("schema", [None, SCHEMA], ids=["bare", "schema"])


def run(sql: str, *setup: str) -> tuple[list[str], list[tuple[t.Any, ...]]]:
    con = duckdb.connect()
    for statement in (
        "CREATE TABLE orders (amount INTEGER, user_id INTEGER, created_at DATE)",
        "INSERT INTO orders VALUES (5, 1, '2024-01-01'), (7, 1, '2024-01-03'), "
        "(2, 2, '2024-01-02')",
        *setup,
    ):
        con.execute(statement)
    cursor = con.execute(sql)
    return [each[0] for each in cursor.description], sorted(cursor.fetchall())


def compiled(query: str, schema: t.Any = None, write: str = "postgres") -> str:
    return asql.transpile(query, write=write, schema=schema)[0]


STASH = "from orders select amount as amt, user_id stash as {name} from big "


@SCHEMAS
def test_a_stage_is_read_by_its_name_in_any_case(schema: t.Any) -> None:
    """`stash as Big` then `from big`: one name on every target."""
    lower = run(compiled(STASH.format(name="big") + "except amt", schema))
    upper = run(compiled(STASH.format(name="Big") + "except amt", schema))
    assert lower == upper == (["user_id"], [(1,), (1,), (2,)])


@SCHEMAS
def test_rename_names_a_column_in_any_case(schema: t.Any) -> None:
    """`rename AMT as total` renames `amt`, with a schema or without."""
    names, rows = run(
        compiled(STASH.format(name="big") + "rename AMT as total", schema)
    )
    assert sorted(names) == ["total", "user_id"]
    assert sorted(dict(zip(names, row, strict=True))["total"] for row in rows) == [
        2,
        5,
        7,
    ]


RAW = (
    "CREATE SCHEMA raw",
    "CREATE TABLE raw.orders AS SELECT * FROM orders",
)


def test_a_table_under_a_schema_name_is_the_table_the_schema_has() -> None:
    """`raw.orders` with a schema that has `orders`: every pass that lists
    a table's columns finds it."""
    names, rows = run(compiled("from raw.orders except amount", SCHEMA), *RAW)
    assert names == ["user_id", "created_at"] and len(rows) == 3
    names, rows = run(
        compiled("from raw.orders per user_id first by -created_at", SCHEMA), *RAW
    )
    assert names == ["amount", "user_id", "created_at"]
    assert rows == [(2, 2, dt.date(2024, 1, 2)), (7, 1, dt.date(2024, 1, 3))]


SPINE = "from bounds group by spine(month(created_at)) (count(*) as n)"


def test_a_spine_over_a_table_named_like_its_helper() -> None:
    """A name the compiler makes up is no name of the query's."""
    _, rows = run(
        compiled(SPINE, write="duckdb"),
        "CREATE TABLE bounds AS SELECT * FROM orders UNION ALL "
        "SELECT 1, 1, DATE '2024-03-05'",
    )
    assert [row[-1] for row in rows] == [3, 0, 1]


@pytest.mark.parametrize("target", ["duckdb", "postgres", "redshift"])
def test_no_stage_the_compiler_names_is_a_table_it_reads(target: str) -> None:
    tree = sqlglot.parse_one(compiled(SPINE, write=target), read=target)
    stages = {cte.alias for cte in tree.find_all(exp.CTE)}
    assert "bounds" not in stages and len(stages) == 2


@pytest.mark.parametrize("unit", ["hour", "minute", "second"])
def test_a_spine_of_a_unit_finer_than_a_day_fills_its_gaps(unit: str) -> None:
    """Every unit of `asql.units` gap-fills: a spine of minutes is not a
    DISTINCT of the minutes there are rows for."""
    seconds = {"hour": 3600, "minute": 60, "second": 1}[unit]
    setup = (
        "CREATE TABLE ticks AS SELECT TIMESTAMP '2024-01-01 00:00:00' + "
        f"INTERVAL ({seconds} * i) SECOND AS ts FROM (VALUES (0), (0), (3)) AS v(i)"
    )
    query = f"from ticks group by spine({unit}(ts)) (count(*) as n)"
    _, rows = run(compiled(query, write="duckdb"), setup)
    assert [row[-1] for row in rows] == [2, 0, 0, 1]


@pytest.mark.parametrize(
    "query",
    [
        "from orders as o (a, u, d) per u first by -a",
        "from (from orders) as o (a, u, d) per u first by -a",
        "from orders as o (a, u, d) stash as s\nfrom s per u first by -a",
    ],
)
def test_a_star_returns_the_column_names_an_alias_gives(query: str) -> None:
    """`orders as o (a, u, d)`: the columns are `a`, `u` and `d`, and a `*`
    written as its columns (PostgreSQL filters on a row number beside
    them) names them so."""
    names, rows = run(compiled(query, SCHEMA))
    assert names == ["a", "u", "d"]
    assert [row[:2] for row in rows] == [(2, 2), (7, 1)]
