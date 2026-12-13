"""Set operations (`union`, `intersect`, `except`) between FROM-first pipelines."""

from __future__ import annotations

import duckdb

import asql


def compile_(query: str, write: str = "duckdb", **settings: object) -> str:
    return asql.transpile(query, write=write, **settings)[0]


def rows(query: str, setup: str) -> list[tuple]:
    con = duckdb.connect()
    con.execute(setup)
    return con.execute(compile_(query)).fetchall()


T = """
create table t (a int, b int, c int);
insert into t values (1, 1, 0), (1, 2, 1), (2, 1, 1), (2, 2, 1), (3, 1, 0), (null, 5, 1);
"""


U = (
    T
    + "create table u (a int, b int, c int); insert into u values (10, 1, 0), (20, 2, 1);"
)


class TestSetOperationsBetweenPipelines:
    """L8: the right side was read by sqlglot's SELECT parser, which stops at
    the first ASQL step."""

    def test_steps_on_the_right_side(self):
        assert sorted(
            rows("from t select a, b union all from u group by a (sum(b) as b)", U),
            key=repr,
        )[-2:] == [(3, 1), (None, 5)]

    def test_filter_after_a_projection_on_the_right_reads_the_projection(self):
        result = rows("from t select a union all from t select b as a where a > 4", U)
        assert sorted(result, key=repr)[-1] == (None,) and (5,) in result
        assert len(result) == 7

    def test_staged_ctes_join_the_head_of_the_query(self):
        sql = compile_(
            "from t extend a + 1 as d where d > 2 union all from u extend a + 1 as d"
        )
        assert sql.startswith("WITH __tmp1 AS") and "UNION ALL WITH" not in sql
        assert (
            len(
                rows(
                    "from t extend a + 1 as d where d > 2 union all from u extend a + 1 as d",
                    U,
                )
            )
            == 5
        )

    def test_three_branches(self):
        assert compile_("from a union from b union all from c") == (
            "SELECT * FROM a UNION SELECT * FROM b UNION ALL SELECT * FROM c"
        )
