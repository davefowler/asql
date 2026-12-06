"""`limit` and `offset` as pipeline steps, executed on DuckDB.

A second `limit` reads the rows the first one kept, like every other step
after a limit; it used to replace the first. For a target without QUALIFY
the compiled SQL is re-read by sqlglot and run as DuckDB SQL, so the subquery
form is what gets executed.
"""

from __future__ import annotations

import duckdb
import pytest
import sqlglot
from sqlglot import exp

import asql


@pytest.fixture
def con() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.sql("create table n as select range as x from range(1, 21)")
    # Two orders per customer; the later one has the larger id.
    con.sql(
        "create table orders as select * from (values "
        "(1, 'a', 1), (2, 'a', 2), (3, 'b', 1), (4, 'b', 2), (5, 'c', 1), "
        "(6, 'c', 2), (7, 'd', 1), (8, 'd', 2)) t(id, customer, seq)"
    )
    return con


def _sql(query: str, dialect: str = "duckdb", **kw) -> str:
    sql = asql.transpile(query, write=dialect, **kw)[0]
    if dialect != "duckdb":
        sql = sqlglot.transpile(sql, read=dialect, write="duckdb")[0]
    return sql


def _xs(con, query: str, dialect: str = "duckdb", **kw) -> list[int]:
    return [row[0] for row in con.sql(_sql(query, dialect, **kw)).fetchall()]


class TestSecondLimit:
    @pytest.mark.parametrize(
        ("steps", "expected"),
        [
            ("limit 2 limit 10", [1, 2]),
            ("limit 10 limit 2", [1, 2]),
            ("limit 5 limit 5", [1, 2, 3, 4, 5]),
            # skip 2, keep 5 (3..7); of those keep 10
            ("limit 5 offset 2 limit 10", [3, 4, 5, 6, 7]),
            # skip 2, keep 5 (3..7); of those skip 1, keep 10
            ("limit 5 offset 2 limit 10 offset 1", [4, 5, 6, 7]),
            # skip 2, keep 5 (3..7); of those skip 1, keep 2
            ("limit 5 offset 2 limit 2 offset 1", [4, 5]),
            # skip 5, keep 3 (6..8); of those skip 2
            ("offset 5 limit 3 offset 2", [8]),
            ("offset 2 offset 3 limit 2", [6, 7]),
            # the SQL pair, in either order, is one clause
            ("limit 3 offset 2", [3, 4, 5]),
            ("offset 2 limit 3", [3, 4, 5]),
        ],
    )
    def test_reads_the_rows_the_first_kept(self, con, steps, expected):
        assert _xs(con, f"from n order by x {steps}") == expected

    def test_the_second_limit_reads_a_stage(self):
        assert _sql("from n limit 10 limit 2") == (
            "WITH __tmp1 AS (SELECT * FROM n LIMIT 10) SELECT * FROM __tmp1 LIMIT 2"
        )
        # One limit and one offset, in either order, stay one SELECT.
        assert _sql("from n offset 2 limit 3") == "SELECT * FROM n LIMIT 3 OFFSET 2"

    def test_a_step_s_own_limit_is_kept(self, con):
        top = asql.Plugin("top")

        @top.step("top", reads_output=False)
        def _top(p, query):  # top 2 by x
            n = p._parse_number()
            p._match_text_seq("BY")
            key = exp.Ordered(this=p._parse_column(), desc=True)
            return query.order_by(key, copy=False).limit(n, copy=False)

        assert _xs(con, "from n top 2 by x limit 10", plugins=[top]) == [20, 19]
        assert _xs(con, "from n top 5 by x limit 3", plugins=[top]) == [20, 19, 18]

    def test_sample_then_limit(self, con):
        assert len(_xs(con, "from n sample 2 limit 10")) == 2
