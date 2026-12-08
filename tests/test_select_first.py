"""SELECT-first compatibility: standard SQL is valid ASQL.

Pins the behavior matrix of the select-first initiative:
expression sugar works inside SELECT-first queries, trailing pipeline
transforms continue them, and ambiguous or silently-droppable constructs
error loudly instead of emitting wrong-but-plausible SQL.
"""

from __future__ import annotations

import duckdb
import pytest
import sqlglot

import asql
from asql.errors import ASQLSyntaxError

from .fixtures import transpile


class TestSugarInSelectFirst:
    """ASQL expression sugar compiles identically inside SELECT-first queries."""

    def test_count_shorthand(self) -> None:
        sql = transpile("select country, # as n from users group by country")
        assert "COUNT(*) AS n" in sql

    def test_order_by_desc_prefix(self) -> None:
        sql = transpile("select * from users order by -created_at")
        assert "created_at DESC" in sql

    def test_double_equals(self) -> None:
        sql = transpile('select * from users where status == "active"')
        assert "status = 'active'" in sql

    def test_trailing_stash(self) -> None:
        sql = transpile(
            "select country, # as n from users group by country stash as counts"
        )
        assert "WITH counts AS" in sql
        assert "SELECT * FROM counts" in sql

    def test_trailing_stash_keeps_definitions(self) -> None:
        """The SQL part is parsed by this parser, so a `def` applies to it."""
        sql = transpile(
            "def double(x) = x * 2\nselect double(a) as b from t stash as s"
        )
        assert "a * 2" in sql
        assert "DOUBLE" not in sql

    def test_trailing_stash_then_fresh_from(self) -> None:
        sql = transpile("select a from t stash as s\n\nfrom s select a")
        assert sql == "WITH s AS (SELECT a FROM t) SELECT a FROM s"

    def test_unfinished_sql_before_trailing_step_raises(self) -> None:
        with pytest.raises(ASQLSyntaxError):
            transpile("select a from t where stash as s")


class TestAggregateBlockRejected:
    """An ASQL aggregate block after a SELECT-first GROUP BY is ambiguous:
    the query already has a projection the block would replace. Reject it
    loudly — today it misparses as a function call (GROUP BY REGION(...))."""

    def test_aggregate_block_after_select_raises(self) -> None:
        with pytest.raises(ASQLSyntaxError, match="aggregate"):
            transpile("select * from orders group by region ( sum(amount) as rev )")

    def test_error_names_both_rewrites(self) -> None:
        with pytest.raises(ASQLSyntaxError, match=r"(?s)Start.*from.*SELECT"):
            transpile("select * from orders group by region ( sum(amount) as rev )")

    def test_count_shorthand_block_raises(self) -> None:
        with pytest.raises(ASQLSyntaxError, match="aggregate"):
            transpile("select * from users group by country ( # as n )")

    def test_function_call_group_by_still_works(self) -> None:
        sql = transpile(
            "SELECT date_trunc('month', created_at) AS m, COUNT(*) AS n "
            "FROM orders GROUP BY date_trunc('month', created_at)"
        )
        assert "DATE_TRUNC" in sql

    def test_from_first_block_still_works(self) -> None:
        sql = transpile("from orders group by region ( sum(amount) as rev )")
        assert "GROUP BY region" in sql
        assert "SUM(amount) AS rev" in sql


class TestTrailingWhereAfterGroupBy:
    """A top-level `where` after `group by` is invalid standard SQL, so the
    pipeline reading (post-aggregation filter via CTE) is the only sensible
    one — SELECT-first must match FROM-first exactly."""

    def test_matches_from_first(self) -> None:
        select_first = transpile(
            "select region, sum(amount) as rev from orders "
            "group by region where rev > 100"
        )
        from_first = transpile(
            "from orders group by region ( sum(amount) as rev ) where rev > 100"
        )
        assert select_first == from_first
        assert "WITH" in select_first  # post-aggregation filter is CTE-wrapped

    def test_transforms_continue_after_trailing_where(self) -> None:
        sql = transpile(
            "select region, sum(amount) as rev from orders "
            "group by region where rev > 100 order by -rev limit 5"
        )
        assert "WITH" in sql
        assert "rev DESC" in sql
        assert "LIMIT 5" in sql

    def test_having_untouched(self) -> None:
        sql = transpile(
            "select region, sum(amount) as rev from orders "
            "group by region having sum(amount) > 100"
        )
        assert "HAVING" in sql
        assert "WITH" not in sql

    def test_where_before_group_by_untouched(self) -> None:
        sql = transpile(
            "select region, sum(amount) as rev from orders "
            "where amount > 0 group by region"
        )
        assert "WHERE amount > 0" in sql
        assert "WITH" not in sql

    def test_union_second_branch_where_untouched(self) -> None:
        sql = transpile(
            "select region from a group by region "
            "union select region from b where x > 1"
        )
        assert "UNION" in sql
        assert "WHERE x > 1" in sql
        assert "WITH" not in sql

    def test_union_second_branch_group_by_then_where(self) -> None:
        """The GROUP BY *and* WHERE both live in the trailing set-op branch —
        the WHERE belongs to that branch, not the outer Union. Must not be
        treated as a trailing pipeline filter (which would emit an invalid
        `... GROUP BY b WHERE ...` on the Union node)."""
        sql = transpile(
            "select a from t union all select b from t2 group by b where b > 1"
        )
        assert "UNION ALL" in sql
        assert "WITH" not in sql
        # WHERE must land before GROUP BY (valid), not after it
        assert sql.index("WHERE") < sql.index("GROUP BY")


class TestHiveOnlyModifiersRejected:
    """Hive-only ordering modifiers would be silently dropped by every
    non-Hive generator — reject them with an `order by` hint instead."""

    def test_sort_by_raises(self) -> None:
        with pytest.raises(ASQLSyntaxError, match="order by"):
            transpile("select * from users sort by -created_at")

    def test_cluster_by_raises(self) -> None:
        with pytest.raises(ASQLSyntaxError, match="order by"):
            transpile("select * from users cluster by created_at")

    def test_distribute_by_raises(self) -> None:
        with pytest.raises(ASQLSyntaxError, match="order by"):
            transpile("select * from users distribute by created_at")


def compile_(query: str, write: str = "duckdb", **settings: object) -> str:
    return asql.transpile(query, write=write, **settings)[0]


def rows(query: str, setup: str, **settings: object) -> list[tuple]:
    con = duckdb.connect()
    con.execute(setup)
    return con.execute(compile_(query, **settings)).fetchall()


def same_sql(left: str, right: str) -> bool:
    return sqlglot.parse_one(left, read="duckdb") == sqlglot.parse_one(
        right, read="duckdb"
    )


T = """
create table t (a int, b int);
insert into t values (1, 10), (2, 20), (3, 30), (4, 40);
create table u (a int);
insert into u values (7), (8);
"""


class TestSelectFirstClauseAfterLimit:
    """L20: sqlglot reads the clauses of a SELECT in any order, so `limit 2
    where a > 1` after a SELECT-first query became WHERE ... LIMIT. A clause
    written after the limit is a pipeline step: it reads the limited rows."""

    def test_where_filters_the_limited_rows(self):
        # DuckDB keeps insertion order for a small table: rows 1 and 2.
        assert rows("select a from t limit 2 where a > 1", T) == [(2,)]
        assert rows("select a from t limit 2 where a > 1", T) == rows(
            "from t select a limit 2 where a > 1", T
        )

    @pytest.mark.parametrize(
        ("select_first", "pipeline"),
        [
            (
                "select a from t limit 2 where a > 1",
                "from t select a limit 2 where a > 1",
            ),
            (
                "select a, b from t order by a limit 3 where b > 10 order by -a",
                "from t select a, b order by a limit 3 where b > 10 order by -a",
            ),
            (
                "select a from t offset 2 where a > 3",
                "from t select a offset 2 where a > 3",
            ),
            (
                "select a from t limit 3 order by -a",
                "from t select a limit 3 order by -a",
            ),
            (
                "select a from t limit 3 group by a (count(*) as n)",
                "from t select a limit 3 group by a (count(*) as n)",
            ),
            (
                "select a from t limit 2 where a > 1 stash as x from x where a < 5",
                "from t select a limit 2 where a > 1 stash as x from x where a < 5",
            ),
        ],
    )
    def test_reads_as_the_pipeline_does(self, select_first, pipeline):
        assert same_sql(compile_(select_first), compile_(pipeline))

    def test_in_a_subquery(self):
        result = rows("from (select a from t limit 2 where a > 1) as s", T)
        assert result == [(2,)]
        result = rows(
            "from t where a in (select a from t limit 2 where a > 1) select a", T
        )
        assert result == [(2,)]

    def test_in_a_cte(self):
        result = rows(
            "with c as (select a from t limit 2 where a > 1) from c select a", T
        )
        assert result == [(2,)]

    def test_sql_order_is_left_alone(self):
        for query in (
            "select a from t where a > 1 limit 2",
            "select a from t where a > 1 limit 2 offset 1",
            "select a from t group by a having a > 1 limit 2",
            "select a from t limit (select max(a) as m from u where a > 2)",
            "select a from (select a from t limit 2) as s where a > 1",
        ):
            assert same_sql(compile_(query), query)

    def test_after_a_set_operation_it_is_ambiguous(self):
        # `limit` binds to the union in SQL; the `where` could be read either way.
        with pytest.raises(sqlglot.errors.ParseError, match="parenthes"):
            compile_("select a from t union all select a from u limit 2 where a > 1")

    def test_a_step_after_a_cte_body_is_not_a_step_of_the_body(self):
        result = rows("with c as (select a from t) from c rename a as z limit 1", T)
        assert result == [(1,)]


class TestPipeAfterSelectFirst:
    """L5: `select ... | step` went through sqlglot's BigQuery pipe engine."""

    def test_projection_is_kept(self):
        sql = compile_("select a, b from t | extend a + 1 as d | where d > 1")
        assert "SELECT a, b FROM t" in sql and sql.endswith("WHERE d > 1")

    def test_filter_after_limit_reads_the_limited_rows(self):
        sql = compile_("select * from t | limit 5 | where a = 1")
        assert sql == (
            "WITH __tmp1 AS (SELECT * FROM t LIMIT 5) SELECT * FROM __tmp1 WHERE a = 1"
        )

    @pytest.mark.parametrize(
        "step", ["rename a as x", "per a first by b", "stash as s"]
    )
    def test_any_step_may_follow(self, step):
        compile_(f"select a, b from t | {step}")
