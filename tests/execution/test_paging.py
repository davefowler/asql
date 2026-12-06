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


class TestLimitAfterKeepOnePerGroup:
    """`per ... first by` keeps a row per group with QUALIFY. A target that
    has no QUALIFY gets a subquery and a filter outside it; what comes after
    the step (`order by`, `limit`, `offset`) has to stay outside too."""

    QUERY = "from orders per customer first by -seq order by id limit 3"

    @pytest.mark.parametrize("dialect", ["duckdb", "snowflake", "postgres", "mysql"])
    def test_limits_the_rows_kept(self, con, dialect):
        # The last order of each customer: ids 2, 4, 6, 8; the first three.
        assert _xs(con, self.QUERY, dialect) == [2, 4, 6]

    def test_what_the_subquery_form_used_to_return(self, con):
        # The limit inside the subquery, as it was printed for PostgreSQL:
        # the first three orders, of which one is a customer's last.
        old = (
            "SELECT * FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY customer "
            "ORDER BY seq DESC NULLS LAST) AS _w FROM orders ORDER BY id NULLS "
            "FIRST LIMIT 3) AS _t WHERE _w = 1"
        )
        assert [row[0] for row in con.sql(old).fetchall()] == [2]
        new = asql.transpile(self.QUERY, write="postgres")[0]
        assert new != old
        assert new.index("_w = 1") < new.index("LIMIT 3")

    @pytest.mark.parametrize(
        ("steps", "expected"),
        [
            ("limit 2", 2),
            ("order by id limit 2 offset 1", [4, 6]),
            ("order by -id limit 1", [8]),
            ("order by orders.id limit 2", [2, 4]),
            ("select id, customer order by id limit 2", [2, 4]),
            ("select customer order by id limit 2", None),
        ],
    )
    def test_other_shapes(self, con, steps, expected):
        query = f"from orders per customer first by -seq {steps}"
        for dialect in ("duckdb", "postgres"):
            rows = con.sql(_sql(query, dialect)).fetchall()
            if expected is None:
                # ordered by a column the projection drops
                assert rows == [("a",), ("b",)]
            elif isinstance(expected, int):
                assert len(rows) == expected
                assert {row[0] for row in rows} <= {2, 4, 6, 8}
            else:
                assert [row[0] for row in rows] == expected

    def test_a_written_qualify_too(self, con):
        query = (
            "from orders select id, row_number() over "
            "(partition by customer order by -seq) as nth qualify nth = 1 "
            "order by id limit 2"
        )
        for dialect in ("duckdb", "postgres"):
            assert _xs(con, query, dialect) == [2, 4]

    def test_targets_with_qualify_are_unchanged(self):
        assert asql.transpile(self.QUERY, write="duckdb")[0] == (
            "SELECT * FROM orders QUALIFY ROW_NUMBER() OVER (PARTITION BY customer "
            "ORDER BY seq DESC) = 1 ORDER BY id NULLS FIRST LIMIT 3"
        )


@pytest.fixture
def joined(con) -> duckdb.DuckDBPyConnection:
    # Each order's customer has an id that runs against the order ids, so
    # sorting by the wrong table's `id` gives another answer.
    con.sql(
        "create table customers as select * from (values "
        "(40, 'a'), (30, 'b'), (20, 'c'), (10, 'd')) t(id, name)"
    )
    return con


class TestPagingAfterKeepOnePerGroupOverAJoin:
    """The ordering key of a joined query names a table. Outside the subquery
    a target without QUALIFY gets, there is one relation, `_t`: a key that
    is not one output column by its name alone is carried out under a name
    of its own."""

    JOIN = (
        "from orders join customers on orders.customer = customers.name "
        "per orders.customer first by -orders.seq "
    )

    @pytest.mark.parametrize("dialect", ["duckdb", "postgres", "mysql"])
    @pytest.mark.parametrize(
        ("steps", "expected"),
        [
            # customers d, c, b, a: their last orders are 8, 6, 4, 2
            ("order by customers.id limit 2", [8, 6]),
            ("order by -customers.id limit 2", [2, 4]),
            ("order by orders.id limit 2", [2, 4]),
            ("order by customers.id", [8, 6, 4, 2]),
            ("order by customers.id limit 2 offset 1", [6, 4]),
            ("order by customers.id + 0, orders.id limit 3", [8, 6, 4]),
        ],
    )
    def test_ordered_by_the_table_named(self, joined, dialect, steps, expected):
        assert _xs(joined, self.JOIN + steps, dialect) == expected

    def test_the_key_is_not_read_by_its_bare_name(self):
        sql = asql.transpile(
            self.JOIN + "order by customers.id limit 2", write="postgres"
        )[0]
        outer = sql[sql.rindex("_w = 1") :]
        assert "ORDER BY id" not in outer
        assert "LIMIT 2" in outer

    @pytest.mark.parametrize("dialect", ["duckdb", "postgres"])
    def test_a_key_the_projection_renames(self, joined, dialect):
        # `customers.id` is the input column, not the output named `id`.
        query = (
            "from orders join customers on orders.customer = customers.name "
            "select orders.id as id, customers.name as who, row_number() over "
            "(partition by orders.customer order by -orders.seq) as nth "
            "qualify nth = 1 order by customers.id limit 2"
        )
        assert _xs(joined, query, dialect) == [8, 6]

    def test_a_dropped_key_keeps_order_and_limit_together(self, con):
        # Ordered by a column the projection drops: order and limit are both
        # outside, the key carried out under a name the projection lacks.
        sql = asql.transpile(
            "from orders per customer first by -seq select customer "
            "order by -id limit 2",
            write="postgres",
        )[0]
        outer = sql[sql.rindex("_w = 1") :]
        assert "ORDER BY" in outer
        assert "LIMIT 2" in outer
        rows = con.sql(sqlglot.transpile(sql, read="postgres", write="duckdb")[0])
        assert rows.fetchall() == [("d",), ("c",)]
        assert rows.columns == ["customer"]


class TestSecondLimitKeepsTheOrder:
    """`order by x limit 3 limit 2` keeps the first two of the three by `x`.
    A stage has no order of its own, so the ordering is repeated on the query
    that reads it."""

    def test_the_order_is_repeated_outside(self):
        assert _sql("from n order by -x limit 3 limit 2") == (
            "WITH __tmp1 AS (SELECT * FROM n ORDER BY x DESC LIMIT 3) "
            "SELECT * FROM __tmp1 ORDER BY x DESC LIMIT 2"
        )
        assert _sql("from n order by n.x offset 2 offset 3") == (
            "WITH __tmp1 AS (SELECT * FROM n ORDER BY n.x NULLS FIRST OFFSET 2) "
            "SELECT * FROM __tmp1 ORDER BY x NULLS FIRST OFFSET 3"
        )

    @pytest.mark.parametrize(
        ("steps", "expected"),
        [
            ("order by -x limit 3 limit 2", [20, 19]),
            ("order by -x limit 5 offset 1 limit 2 offset 1", [18, 17]),
            ("order by -x offset 2 offset 3 limit 2", [15, 14]),
            ("select x, -x as y order by y limit 3 limit 2", [20, 19]),
        ],
    )
    def test_rows(self, con, steps, expected):
        assert _xs(con, f"from n {steps}") == expected

    def test_a_random_order_is_not_drawn_again(self):
        sql = _sql("from n order by random() limit 3 limit 2")
        assert sql.endswith("SELECT * FROM __tmp1 LIMIT 2")

    def test_printed_back_as_asql_it_means_the_same(self):
        query = "from n order by -x limit 3 limit 2"
        (printed,) = asql.transpile(query, write="asql")
        assert sqlglot.parse_one(_sql(printed)) == sqlglot.parse_one(_sql(query))


class TestSecondLimitOrdersByWhatTheFirstDid:
    """The ordering repeated outside the stage is the one the stage sorted
    by. A name is enough when it is the same column on both sides; a key the
    stage's output does not hold under its name is carried out of it, and
    not selected."""

    # `n.x` runs 1..20. The stage keeps 20, 19, 18 in that order.
    @pytest.mark.parametrize(
        ("steps", "expected"),
        [
            # Written before the select, the key is the input column, and
            # the select gives its name to something else.
            ("order by -x select -x as x limit 3 limit 2", [-20, -19]),
            ("order by -x limit 3 select -x as x limit 2", [-20, -19]),
            ("order by -x select -x as x offset 2 offset 3 limit 2", [-15, -14]),
            (
                "order by -x select -x as x limit 9 offset 1 offset 1 limit 2",
                [-18, -17],
            ),
            # Written after it, the key is the alias.
            ("select -x as x order by x limit 3 limit 2", [-20, -19]),
            ("select -x as x order by -x limit 3 limit 2", [-1, -2]),
            ("select -x as x order by x offset 2 offset 3 limit 2", [-15, -14]),
            ("select x * 2 as y order by -y - 1 limit 3 limit 2", [40, 38]),
            # A key the select does not output.
            ("order by -x select x * 2 as y limit 3 limit 2", [40, 38]),
            ("select x * 2 as y order by -x limit 3 limit 2", [40, 38]),
            ("order by -x select x * 2 as y offset 2 offset 3 limit 2", [30, 28]),
            ("order by -x select x * 2 as _o limit 3 limit 2", [40, 38]),
            ("order by x % 2, -x select x * 2 as y limit 3 limit 2", [40, 36]),
            # The same column on both sides.
            ("order by -x select x, x * 2 as y limit 3 limit 2", [20, 19]),
            ("order by -n.x select n.x as x limit 3 limit 2", [20, 19]),
        ],
    )
    @pytest.mark.parametrize("dialect", ["duckdb", "postgres"])
    def test_rows(self, con, steps, expected, dialect):
        query = f"from n {steps}"
        assert _xs(con, query, dialect) == expected
        # Printed as ASQL and compiled, it is the same rows.
        (printed,) = asql.transpile(query, write="asql")
        assert _xs(con, printed, dialect) == expected

    def test_a_carried_key_is_not_selected(self, con):
        sql = _sql("from n order by -x select x * 2 as y limit 3 limit 2")
        assert sql == (
            "WITH __tmp1 AS (SELECT x AS _o, x * 2 AS y FROM n "
            "ORDER BY x DESC LIMIT 3) "
            "SELECT y FROM __tmp1 ORDER BY _o DESC LIMIT 2"
        )
        assert con.sql(sql).columns == ["y"]

    def test_a_shadowed_name_is_never_read_outside(self):
        sql = _sql("from n order by x select -x as x limit 3 limit 2")
        assert "FROM __tmp1 ORDER BY x" not in sql
        assert sql.endswith("SELECT x FROM __tmp1 ORDER BY _o NULLS FIRST LIMIT 2")

    def test_the_same_column_is_read_by_name(self):
        sql = _sql("from n order by -x select x, x * 2 as y limit 3 limit 2")
        assert sql.endswith("SELECT * FROM __tmp1 ORDER BY x DESC LIMIT 2")

    @pytest.mark.parametrize(
        "query",
        [
            # No column list to write outside the stage.
            "from orders join customers on orders.customer = customers.name "
            "order by customers.id limit 3 limit 2",
            "from n order by -x select x * 2 limit 3 limit 2",
            # Another column would change what DISTINCT or the grouping keeps.
            "from n order by -x select distinct x % 3 as y limit 3 limit 2",
            "from n group by x % 3 as k (# as c) order by -max(x) limit 3 limit 2",
            # One key reads an alias and a column the select does not output.
            "from n select x * 2 as y order by y + x limit 3 limit 2",
            "from n select x * 2 as y order by y + x offset 3 offset 2",
        ],
    )
    def test_an_order_that_cannot_be_kept_is_refused(self, query):
        with pytest.raises(asql.errors.ASQLError) as error:
            asql.transpile(query, write="duckdb")
        assert error.value.code == "ERR-ORDER-NOT-KEPT"
        assert "after the `select`" in str(error.value)
