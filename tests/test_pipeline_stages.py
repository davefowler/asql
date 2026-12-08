"""A step must read the output of the step before it (audit P3, P7, P8, P12)."""

from __future__ import annotations

import duckdb
import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.errors import ASQLCompilationError

from .fixtures import transpile


def _final_select(sql: str) -> exp.Select:
    tree = sqlglot.parse_one(sql, read="duckdb")
    assert isinstance(tree, exp.Select)
    return tree


# P3: underscore shorthand must not re-aggregate an earlier stage's output ----
def test_shorthand_does_not_expand_an_earlier_stage_alias() -> None:
    sql = transpile(
        'from users where status = "active" group by country ( # as total_users ) '
        "select country, total_users stash as revenue\n\nfrom revenue order by -total_users"
    )
    assert "SUM(users)" not in sql
    assert "SELECT country, total_users FROM __tmp1" in sql


def test_shorthand_does_not_expand_a_stash_output_column() -> None:
    sql = transpile(
        "from orders group by customer_id ( sum(amount) as total_spent ) stash as s\n\n"
        "from s where total_spent > 100 select customer_id, total_spent"
    )
    assert "SUM(spent)" not in sql
    assert sql.endswith(
        "SELECT customer_id, total_spent FROM s WHERE total_spent > 100"
    )


def test_shorthand_still_expands_over_a_base_table() -> None:
    assert transpile("from t group by a ( sum_amount )") == (
        "SELECT a, SUM(amount) AS sum_amount FROM t GROUP BY a"
    )


# P12: `select *, x as y` only excludes y when y is being overridden ----------
def test_star_plus_new_column_does_not_exclude_it() -> None:
    assert transpile("from users select *, 1 as flag") == (
        "SELECT *, 1 AS flag FROM users"
    )


def test_star_plus_override_still_excludes_the_column() -> None:
    assert transpile("from users select *, upper(name) as name") == (
        "SELECT * EXCLUDE (name), UPPER(name) AS name FROM users"
    )


def test_star_plus_new_column_compiles_on_postgres_without_a_schema() -> None:
    assert transpile("from users select *, 1 as flag", dialect="postgres") == (
        "SELECT *, 1 AS flag FROM users"
    )


# P7: steps after limit/offset read the limited rows --------------------------
@pytest.mark.parametrize(
    ("query", "expected"),
    [
        (
            "from orders limit 10 where x = 1",
            "WITH __tmp1 AS (SELECT * FROM orders LIMIT 10) "
            "SELECT * FROM __tmp1 WHERE x = 1",
        ),
        (
            "from t limit 10 group by x ( # as n )",
            "WITH __tmp1 AS (SELECT * FROM t LIMIT 10) "
            "SELECT x, COUNT(*) AS n FROM __tmp1 GROUP BY x",
        ),
        (
            "from t limit 10 order by x",
            "WITH __tmp1 AS (SELECT * FROM t LIMIT 10) "
            "SELECT * FROM __tmp1 ORDER BY x NULLS FIRST",
        ),
        (
            "from t order by x limit 10 offset 5",
            "SELECT * FROM t ORDER BY x NULLS FIRST LIMIT 10 OFFSET 5",
        ),
    ],
)
def test_steps_after_limit_read_the_limited_rows(query: str, expected: str) -> None:
    assert transpile(query) == expected


# P8: a step after a fixed projection reads that projection -------------------
def test_second_select_reads_the_first() -> None:
    assert transpile("from t select a + 1 as c select c, 2 as d") == (
        "WITH __tmp1 AS (SELECT a + 1 AS c FROM t) SELECT c, 2 AS d FROM __tmp1"
    )


def test_extend_after_select_keeps_the_projection() -> None:
    assert transpile("from t select a, b extend a + b as c") == (
        "WITH __tmp1 AS (SELECT a, b FROM t), __tmp2 AS (SELECT *, a + b AS c FROM __tmp1) "
        "SELECT * FROM __tmp2"
    )


def test_where_after_aliased_select_filters_the_alias() -> None:
    sql = transpile("from t select a + 1 as c where c > 1", dialect="postgres")
    assert sql == (
        "WITH __tmp1 AS (SELECT a + 1 AS c FROM t) SELECT * FROM __tmp1 WHERE c > 1"
    )


def test_order_and_limit_after_select_stay_on_the_same_stage() -> None:
    assert transpile("from t select a, b order by -a limit 5") == (
        "SELECT a, b FROM t ORDER BY a DESC LIMIT 5"
    )


def test_select_after_except_reads_the_excluded_projection() -> None:
    """`except email` fixes the projection as much as `rename` does: a later
    `select *` reads that stage rather than replacing it (the exclusion was
    silently dropped)."""
    sql = transpile("from users except email select *, upper(name) as n")
    assert sql == (
        "WITH __tmp1 AS (SELECT * EXCLUDE (email) FROM users) "
        "SELECT *, UPPER(name) AS n FROM __tmp1"
    )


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


TU = """
create table t (a int, b int);
insert into t values (1, 10), (2, 20), (2, 21), (3, 30);
create table u (a int, c int);
insert into u values (1, 100), (2, 200), (3, 300);
"""


TU_SCHEMA = {
    "tables": {
        "t": {"columns": {"a": {"type": "int"}, "b": {"type": "int"}}},
        "u": {"columns": {"a": {"type": "int"}, "c": {"type": "int"}}},
    }
}


class TestQualifiedReferencesAfterAStage:
    """L3: once the pipeline closes a query into a stage, its tables are out
    of scope. `t.a` written after that is the stage's column `a` when the
    stage outputs it, and an error when it does not."""

    @pytest.mark.parametrize(
        ("qualified", "plain"),
        [
            (
                "from t group by t.a (count(*) as n) where t.a > 1 order by t.a",
                "from t group by a (count(*) as n) where a > 1 order by a",
            ),
            (
                "from t as x group by x.a (count(*) as n) where x.a > 1 order by x.a",
                "from t group by a (count(*) as n) where a > 1 order by a",
            ),
            (
                "from t select t.a, t.b where t.a > 1 order by t.b",
                "from t select a, b where a > 1 order by b",
            ),
            (
                "from t order by b limit 3 where t.a > 1 order by t.b",
                "from t order by b limit 3 where a > 1 order by b",
            ),
            (
                "from t & u on t.a = u.a select t.a, u.c where u.c > 100 order by t.a",
                "from t & u on t.a = u.a select t.a, u.c where c > 100 order by a",
            ),
            (
                # The stage outputs t.a under another name.
                "from t select t.a as k, b where t.a > 1 order by t.b",
                "from t select a as k, b where k > 1 order by b",
            ),
            (
                "from t rename t.a as k where t.a > 1 order by t.b",
                "from t rename a as k where k > 1 order by b",
            ),
            (
                # Through two stages.
                "from t extend b * 2 as d where d > 20 select t.a, d "
                "where t.a > 1 order by d",
                "from t extend b * 2 as d where d > 20 select a, d "
                "where a > 1 order by d",
            ),
            (
                # A join after the stage: the reference names the stage.
                "from t group by t.a (count(*) as n) join u on t.a = u.a "
                "select t.a, n, u.c order by t.a",
                "from t group by a (count(*) as n) stash as g\n"
                "from g & u on g.a = u.a select g.a, n, u.c order by g.a",
            ),
            (
                # From a subquery of the step after the stage.
                "from t group by t.a (count(*) as n) "
                "where exists (from u where u.a = t.a and u.c > 100) order by t.a",
                "from t group by a (count(*) as n) stash as g\n"
                "from g where exists (from u where u.a = g.a and u.c > 100) "
                "order by a",
            ),
            (
                "from t group by t.a (count(*) as n) stash as g "
                "where t.a > 1 order by t.a",
                "from t group by a (count(*) as n) where a > 1 order by a",
            ),
        ],
    )
    def test_reads_the_stage_column(self, qualified, plain):
        expected = rows(plain, TU)
        assert expected
        assert rows(qualified, TU) == expected

    def test_the_issue_as_reported(self):
        sql = compile_("from t group by t.a (count(*) as n) where t.a > 1")
        assert same_sql(
            sql,
            "WITH __tmp1 AS (SELECT t.a, COUNT(*) AS n FROM t GROUP BY t.a) "
            "SELECT * FROM __tmp1 WHERE a > 1",
        )

    def test_a_table_still_in_scope_is_left_alone(self):
        sql = compile_("from t group by t.a (count(*) as n) order by t.a limit 2")
        assert "WITH" not in sql
        assert "ORDER BY t.a" in sql
        sql = compile_(
            "from t group by t.a (count(*) as n) stash as g\n"
            "from g & t on g.a = t.a where t.b > 10"
        )
        assert "t.b > 10" in sql
        assert "g.a = t.a" in sql

    def test_a_struct_field_is_not_a_table_reference(self):
        sql = compile_("from t select payload limit 5 where payload.kind = 1")
        assert "payload.kind = 1" in sql

    def test_a_hand_written_cte_is_left_alone(self):
        sql = compile_("with c as (select a from t) select t.a from c")
        assert "t.a" in sql

    @pytest.mark.parametrize(
        ("query", "says"),
        [
            # Not output by the stage.
            (
                "from t group by t.a (count(*) as n) where t.b > 1",
                r"`t\.b`.*\ba, n\b",
            ),
            ("from t select t.a where t.b > 1", r"`t\.b`"),
            (
                "from t group by month(t.b) as m (count(*) as n) where t.b > 1",
                r"`t\.b`",
            ),
            ("from t select *, b + 1 as b where t.b > 1", r"`t\.b`"),
            (
                "from t extend 1 as one group by one (count(*) as n) where t.a > 1",
                r"`t\.a`",
            ),
            # Output twice under one name.
            (
                "from t & u on t.a = u.a select t.a, u.a where u.a > 1",
                r"`u\.a`.*more than one",
            ),
            # Every column of several tables: `a` could be either's.
            (
                "from t & u on t.a = u.a limit 5 where u.a > 1",
                r"(?s)`u\.a`.*name of its own",
            ),
            ("from t & u on t.a = u.a extend 1 as one where u.c > 1", r"`u\.c`"),
            ("from t group by t.a (count(*) as n) select t.*", r"`t\.\*`"),
        ],
    )
    def test_what_the_stage_does_not_output_raises(self, query, says):
        with pytest.raises(ASQLCompilationError, match=says):
            compile_(query)

    def test_a_schema_tells_which_joined_table_has_the_column(self):
        query = (
            "from t & u on t.a = u.a order by t.b limit 3 where u.c > 100 order by t.b"
        )
        plain = "from t & u on t.a = u.a order by b limit 3 where c > 100 order by b"
        assert rows(query, TU, schema=TU_SCHEMA) == rows(plain, TU)
        with pytest.raises(ASQLCompilationError, match=r"`u\.a`"):
            compile_("from t & u on t.a = u.a limit 3 where u.a > 1", schema=TU_SCHEMA)

    def test_in_a_source_definition(self):
        query = (
            "def counted(low) = "
            "(from t group by t.a (count(*) as n) where t.a > low)\n"
            "from counted(1) order by a"
        )
        assert rows(query, TU) == [(2, 2), (3, 1)]


class TestDottedGroupKeyBeforeTheBlock:
    """PR #34 review, finding 1: `t.region (` is a qualified key followed by
    the aggregate block, never a call to a function named `region`."""

    @pytest.mark.parametrize(
        ("query", "expected"),
        [
            (
                "from orders o group by o.status ( any_value(o.id) )",
                "SELECT o.status, ANY_VALUE(o.id) AS any_value_id "
                "FROM orders AS o GROUP BY o.status",
            ),
            (
                "from t group by t.region ( volume )",
                "SELECT t.region, volume FROM t GROUP BY t.region",
            ),
            (
                "from t group by t.region ( median(x) )",
                "SELECT t.region, MEDIAN(x) AS median_x FROM t GROUP BY t.region",
            ),
            (
                "from t group by t.region ( string_agg(x, ',') )",
                "SELECT t.region, LISTAGG(x, ',') AS group_concat_x "
                "FROM t GROUP BY t.region",
            ),
            (
                "from s.t group by s.t.region ( median(x) )",
                "SELECT s.t.region, MEDIAN(x) AS median_x FROM s.t GROUP BY s.t.region",
            ),
            (
                "from t group by `t`.region ( median(x) )",
                'SELECT "t".region, MEDIAN(x) AS median_x FROM t GROUP BY "t".region',
            ),
            (
                "from t group by t.`my region` ( median(x) )",
                'SELECT t."my region", MEDIAN(x) AS median_x '
                'FROM t GROUP BY t."my region"',
            ),
            (
                "from t group by a, t.region ( median(x) )",
                "SELECT a, t.region, MEDIAN(x) AS median_x FROM t GROUP BY a, t.region",
            ),
        ],
    )
    def test_the_parenthesis_opens_the_block(self, query, expected):
        assert same_sql(compile_(query), expected), compile_(query)

    def test_rows(self):
        setup = (
            "create table orders (id int, status text);"
            "insert into orders values (1, 'a'), (2, 'b');"
        )
        query = "from orders o group by o.status ( any_value(o.id) ) order by 1"
        assert rows(query, setup) == [("a", 1), ("b", 2)]

    def test_a_function_key_with_a_dotted_argument_is_still_a_key(self):
        assert same_sql(
            compile_("from t group by t.region, month(t.d)"),
            "SELECT t.region, DATE_TRUNC('MONTH', t.d) AS month_d FROM t "
            "GROUP BY t.region, DATE_TRUNC('MONTH', t.d)",
        )

    # The other direction (PR #34 re-review): a dotted name that is not a
    # column of a source of the query is a qualified function, unless what
    # the parentheses hold is an aggregate block.
    @pytest.mark.parametrize(
        ("query", "expected"),
        [
            (
                "from t group by util.clean(region)",
                "SELECT util.clean(region) FROM t GROUP BY util.clean(region)",
            ),
            (
                "from t group by k, util.clean(region)",
                "SELECT k, util.clean(region) FROM t GROUP BY k, util.clean(region)",
            ),
            (
                "from t group by util.clean(t.region, 2)",
                "SELECT util.clean(t.region, 2) FROM t "
                "GROUP BY util.clean(t.region, 2)",
            ),
            (
                "from t group by util.clean(region) ( # as n )",
                "SELECT util.clean(region), COUNT(*) AS n FROM t "
                "GROUP BY util.clean(region)",
            ),
            (
                "from t group by k, util.clean(region) select k, # as n",
                "SELECT k, COUNT(*) AS n FROM t GROUP BY k, util.clean(region)",
            ),
        ],
    )
    def test_a_qualified_function_is_a_key(self, query, expected):
        assert same_sql(compile_(query), expected), compile_(query)

    @pytest.mark.parametrize(
        ("query", "expected"),
        [
            # A name the query does not read from: the contents decide.
            (
                "from t group by x.region ( sum(v) )",
                "SELECT x.region, SUM(v) AS sum_v FROM t GROUP BY x.region",
            ),
            (
                "from t group by x.region ( # )",
                "SELECT x.region, COUNT(*) AS num FROM t GROUP BY x.region",
            ),
            (
                "from t group by x.region ( sum(v) as s )",
                "SELECT x.region, SUM(v) AS s FROM t GROUP BY x.region",
            ),
            # A joined source, an alias, and a source of an earlier step.
            (
                "from t & u on t.id = u.id group by u.region ( v )",
                "SELECT u.region, v FROM t INNER JOIN u ON t.id = u.id "
                "GROUP BY u.region",
            ),
            (
                "from orders o group by o.status ( total )",
                "SELECT o.status, total FROM orders AS o GROUP BY o.status",
            ),
            (
                "from t select a, region group by t.region ( total )",
                "WITH __tmp1 AS (SELECT a, region FROM t) "
                "SELECT region, total FROM __tmp1 GROUP BY region",
            ),
        ],
    )
    def test_a_column_of_a_source_or_an_aggregate_block_is_a_block(
        self, query, expected
    ):
        assert same_sql(compile_(query), expected), compile_(query)
