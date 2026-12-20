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
from asql.errors import ASQLDialectError
from asql.schema import Column, Schema, Table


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


# A target without QUALIFY lists the columns of a `*` beside the row number
# it filters on, which takes a schema (`ERR-TARGET-STAR-NEEDS-SCHEMA`).
TABLES = {
    "tables": {
        "n": {"columns": ["x"]},
        "orders": {"columns": ["id", "customer", "seq"]},
        "customers": {"columns": ["id", "name"]},
    }
}


def _sql(query: str, dialect: str = "duckdb", **kw) -> str:
    if dialect not in ("duckdb", "snowflake"):
        kw.setdefault("schema", TABLES)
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

        def read_top(p):  # top 2 by x
            n = p._parse_number()
            p._match_text_seq("BY")
            return n, exp.Ordered(this=p._parse_column(), desc=True)

        @top.step("top", parse=read_top, writes=("order", "limit"))
        def _top(lowering, query, operands):
            n, key = operands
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
        new = asql.transpile(self.QUERY, write="postgres", schema=TABLES)[0]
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
        if dialect != "duckdb":
            # `orders.*, customers.*` has two columns named `id`: the query
            # around the row number can only read its columns by name.
            with pytest.raises(ASQLDialectError) as refused:
                _sql(self.JOIN + steps, dialect)
            assert refused.value.code == "ERR-TARGET-STAR-DUPLICATE-COLUMN"
            return
        assert _xs(joined, self.JOIN + steps, dialect) == expected

    # The same rows with the columns named: `customers.id` is still not the
    # output column `id`.
    NAMED = (
        "from orders join customers on orders.customer = customers.name "
        "select orders.id as id, customers.name as who, row_number() over "
        "(partition by orders.customer order by -orders.seq) as nth "
        "qualify nth = 1 "
    )

    @pytest.mark.parametrize("dialect", ["duckdb", "postgres", "mysql"])
    @pytest.mark.parametrize(
        ("steps", "expected"),
        [
            ("order by customers.id limit 2", [8, 6]),
            ("order by -customers.id limit 2", [2, 4]),
            ("order by orders.id limit 2", [2, 4]),
            ("order by customers.id", [8, 6, 4, 2]),
            ("order by customers.id limit 2 offset 1", [6, 4]),
            ("order by customers.id + 0, orders.id limit 3", [8, 6, 4]),
        ],
    )
    def test_ordered_by_the_table_named_with_named_columns(
        self, joined, dialect, steps, expected
    ):
        assert _xs(joined, self.NAMED + steps, dialect) == expected

    def test_the_key_is_not_read_by_its_bare_name(self):
        sql = asql.transpile(
            self.NAMED + "order by customers.id limit 2", write="postgres"
        )[0]
        outer = sql[sql.rindex("nth = 1") :]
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

    @pytest.mark.parametrize("dialect", ["postgres", "mysql"])
    @pytest.mark.parametrize(
        "steps",
        ["order by customers.id", "order by -customers.id, orders.id"],
    )
    def test_without_a_limit_the_order_is_the_result_s_too(self, dialect, steps):
        # An ORDER BY left in the subquery orders nothing a database has to
        # return: only DuckDB happened to keep it.
        sql = asql.transpile(self.NAMED + steps, write=dialect)[0]
        assert "ORDER BY" in sql[sql.rindex("nth = 1") :]

    @pytest.mark.parametrize(
        "query",
        [
            "from orders select id + 0 as n, * "
            "qualify row_number() over (partition by customer order by -seq) = 1",
            "from orders join (from customers select name) as c "
            "on orders.customer = c.name per orders.customer first by -orders.seq "
            "order by orders.id limit 2",
        ],
    )
    def test_each_column_of_a_star_is_read_once_outside(self, joined, query):
        # `n, *` (or `orders.*, c.*`) are the columns of the subquery, with
        # the row number: outside it each is read by name, once, and the
        # row number is not.
        sql = asql.transpile(query, write="postgres", schema=TABLES)[0]
        outer = sqlglot.parse_one(sql, read="postgres")
        assert not any(each.is_star for each in outer.expressions), sql
        want = joined.sql(asql.transpile(query)[0])
        got = joined.sql(sqlglot.transpile(sql, read="postgres", write="duckdb")[0])
        assert got.columns == want.columns
        assert sorted(got.fetchall()) == sorted(want.fetchall())

    @pytest.mark.parametrize("steps", ["", "order by orders.id limit 2"])
    def test_a_star_without_a_schema_is_refused(self, steps):
        with pytest.raises(ASQLDialectError) as refused:
            asql.transpile(self.JOIN + steps, write="postgres")
        assert refused.value.code == "ERR-TARGET-STAR-NEEDS-SCHEMA"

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
            "SELECT * FROM __tmp1 ORDER BY __tmp1.x DESC LIMIT 2"
        )
        assert _sql("from n order by n.x offset 2 offset 3") == (
            "WITH __tmp1 AS (SELECT * FROM n ORDER BY n.x NULLS FIRST OFFSET 2) "
            "SELECT * FROM __tmp1 ORDER BY __tmp1.x NULLS FIRST OFFSET 3"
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
            "WITH __tmp1 AS (SELECT x * 2 AS y, x AS _o FROM n "
            "ORDER BY x DESC LIMIT 3) "
            "SELECT * EXCLUDE (_o) FROM __tmp1 ORDER BY __tmp1._o DESC LIMIT 2"
        )
        assert con.sql(sql).columns == ["y"]
        # A target without `* EXCLUDE` lists the columns the select named.
        (sql,) = asql.transpile(
            "from n order by -x select x * 2 as y limit 3 limit 2", write="postgres"
        )
        assert sql.endswith(
            "SELECT y FROM __tmp1 ORDER BY __tmp1._o DESC NULLS LAST LIMIT 2"
        )

    def test_a_shadowed_name_is_never_read_outside(self):
        sql = _sql("from n order by x select -x as x limit 3 limit 2")
        assert "FROM __tmp1 ORDER BY __tmp1.x" not in sql
        assert sql.endswith(
            "SELECT * EXCLUDE (_o) FROM __tmp1 ORDER BY __tmp1._o NULLS FIRST LIMIT 2"
        )

    def test_the_same_column_is_read_by_name(self):
        sql = _sql("from n order by -x select x, x * 2 as y limit 3 limit 2")
        assert sql.endswith("SELECT * FROM __tmp1 ORDER BY __tmp1.x DESC LIMIT 2")

    @pytest.mark.parametrize(
        ("query", "fix"),
        [
            # Another column would change what DISTINCT keeps. (Written
            # before the `select distinct`, the ordering ends there: see
            # TestDistinctRowsWithoutTheKeyTheyWereSortedBy.)
            (
                "from n select distinct x % 3 as y order by -x limit 3 limit 2",
                "Fix: Add `x` to the `select distinct`",
            ),
            # One key reads a column the select does not output and an alias
            # that is no expression of one row.
            (
                "from n select row_number() over (order by x) as y order by y + x "
                "limit 3 limit 2",
                "(`..., y + x as sort_key`)",
            ),
            (
                "from n select x * 2 as y, y + 1 as z order by z + x offset 3 offset 2",
                "(`..., z + x as sort_key`)",
            ),
        ],
    )
    def test_an_order_that_cannot_be_kept_is_refused(self, query, fix):
        with pytest.raises(asql.errors.ASQLError) as error:
            asql.transpile(query, write="duckdb")
        assert error.value.code == "ERR-ORDER-NOT-KEPT"
        assert fix in str(error.value)

    @pytest.mark.parametrize(
        ("query", "expected"),
        [
            # A key of one table of a join, whose `*` has no list to repeat
            # outside the stage: all its columns but the key carried.
            (
                "from orders join customers on orders.customer = customers.name "
                "order by customers.id, orders.id limit 3 limit 2 select customer, seq",
                [("c", 1), ("c", 2)],
            ),
            (
                "from orders join customers on orders.customer = customers.name "
                "order by -customers.id, -orders.id limit 3 limit 2 select customer, seq",
                [("d", 2), ("d", 1)],
            ),
            # A column without a name beside it.
            ("from n order by -x select x * 2 limit 3 limit 2", [(40,), (38,)]),
            # An alias and a column the select leaves out, in one key: the
            # alias is what it stands for.
            (
                "from n select x * 2 as y order by -(y + x) limit 3 limit 2",
                [(40,), (38,)],
            ),
            (
                "from n select x * 2 as y order by -(y + x) offset 3 offset 2 limit 1",
                [(30,)],
            ),
            # An aggregate the block does not name: one more of the group's.
            (
                "from n group by x % 3 as k (# as c) order by -max(x) limit 3 limit 2",
                [(2, 7), (1, 7)],
            ),
        ],
    )
    def test_a_key_that_was_refused_is_carried(self, con, query, expected):
        # customers.id runs against the order of the names.
        con.sql(
            "create table customers as select * from (values "
            "(30, 'a'), (20, 'b'), (10, 'c'), (40, 'd')) t(id, name)"
        )
        assert con.sql(_sql(query)).fetchall() == expected


@pytest.fixture
def helper_named(con) -> duckdb.DuckDBPyConnection:
    # A table with a column of the name the compiler gives the ordering key
    # it carries out of a stage. `_o` runs against `x`.
    con.sql(
        "create table h as select range as x, range % 2 as k, "
        "100 - range as _o, 200 - range as _o2 from range(1, 7)"
    )
    return con


def _h_schema() -> Schema:
    schema = Schema()
    columns = {name: Column(name=name) for name in ("x", "k", "_o", "_o2")}
    schema.add_table(Table(name="h", columns=columns))
    return schema


H = _h_schema()


class TestACarriedKeyTakesNoNameTheQueryReads:
    """The column a stage carries its ordering key out in is the compiler's
    own. It has a name nothing in the query reads or outputs (nor, with a
    schema, any column of a table the query reads), and no projection of the
    select can read it as an earlier alias."""

    @pytest.mark.parametrize("schema", [None, H], ids=["no schema", "schema"])
    @pytest.mark.parametrize("dialect", ["duckdb", "postgres", "mysql", "bigquery"])
    @pytest.mark.parametrize(
        ("steps", "expected"),
        [
            # The stage keeps x = 6, 5, 4, whose `_o` is 94, 95, 96.
            ("order by -x select _o as y limit 3 limit 2", [94, 95]),
            ("order by -x select _o + 0 as y, y + 1 as z limit 3 limit 2", [94, 95]),
            ("order by -x select _o as y, _o2 as _o limit 3 limit 2", [94, 95]),
            ("select _o as y order by -x limit 3 limit 2", [94, 95]),
            ("order by -x select _o as y offset 1 offset 1 limit 2", [96, 97]),
            ("order by -x select -x as x, _o as y limit 3 limit 2", [-6, -5]),
        ],
    )
    def test_second_limit(self, helper_named, dialect, steps, expected, schema):
        kw = {"schema": schema} if schema else {}
        query = f"from h {steps}"
        assert _xs(helper_named, query, dialect, **kw) == expected
        (printed,) = asql.transpile(query, write="asql", **kw)
        assert _xs(helper_named, printed, dialect, **kw) == expected

    @pytest.mark.parametrize("dialect", ["postgres", "mysql"])
    def test_second_limit_names(self, dialect):
        sql = asql.transpile(
            "from h order by -x select _o as y limit 3 limit 2", write=dialect
        )[0]
        # `_o` is read by the query: the helper is `_o2`.
        assert "x AS _o2" in sql
        assert "x AS _o," not in sql

    def test_with_a_schema_the_tables_columns_are_avoided(self):
        # The query names neither `_o` nor `_o2`; the table has both.
        sql = asql.transpile(
            "from h order by -x select k as y limit 3 limit 2", write="duckdb", schema=H
        )[0]
        assert "x AS _o3" in sql

    @pytest.mark.parametrize("schema", [None, H], ids=["no schema", "schema"])
    @pytest.mark.parametrize("dialect", ["postgres", "mysql"])
    @pytest.mark.parametrize(
        ("select", "expected"),
        [
            ("_o as y", [95, 94]),
            ("_o as y, _o2 as z", [95, 94]),
        ],
    )
    def test_after_keep_one_per_group(
        self, helper_named, dialect, select, expected, schema
    ):
        # One row per `k`: x = 5 (k 1) and x = 6 (k 0), read in the order of x.
        kw = {"schema": schema} if schema else {}
        query = (
            f"from h select {select}, row_number() over "
            "(partition by k order by -x) as nth qualify nth = 1 "
            "order by h.x limit 2"
        )
        assert _xs(helper_named, query, dialect, **kw) == expected

    def test_after_keep_one_per_group_with_a_schema(self, helper_named):
        # The query names neither `_o` nor `_o2`; the table has both.
        query = (
            "from h select k as y, row_number() over "
            "(partition by k order by -x) as nth qualify nth = 1 "
            "order by -h.x limit 2"
        )
        sql = asql.transpile(query, write="postgres", schema=H)[0]
        assert "h.x AS _o3" in sql
        assert _xs(helper_named, query, "postgres", schema=H) == [0, 1]
