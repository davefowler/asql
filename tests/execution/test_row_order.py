"""The order of a pipeline's rows, by the rows a database returns.

`order by` gives the rows of a pipeline an order. A later step keeps it
(a filter, a projection, a join, a limit, a window), or ends it (a
grouping, another `order by`, a set operation, a `distinct` of rows that
do not have the keys). The compiler folds steps into one SELECT while it
can and closes a stage (a CTE) where it cannot; a stage has no order, so
the order is written again on the SELECT that reads it, by name. It is
kept past a stage only when the stage's rows hold every column the keys
read; else the query is refused (`ERR-ORDER-NOT-KEPT`) and what the
refusal says to write compiles.

Every case is run on DuckDB over the same rows and compared in order.
"""

from __future__ import annotations

import typing as t

import duckdb
import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.errors import ASQLError
from asql.schema import Column, Schema, Table

# `v` sorts the rows in another order than `id` does, without ties. `u`
# has a `v` and an `id` of its own: a key read after a join has to say
# which. `Amt` is written in mixed case; "Mixed Name" needs its quotes.
_SETUP = """
create table t as select * from (values
  (1, 'a', 30, 3, 100),
  (2, 'b', 10, 1, 500),
  (3, 'a', 50, 5, 300),
  (4, 'c', 20, 2, 400),
  (5, 'b', 40, 4, 200)
) rows(id, g, v, "Amt", "Mixed Name");
create table u as select * from (values
  ('a', 9, 100), ('b', 8, 200), ('c', 7, 300)
) rows(g, v, id);
create table t2 as select * from t where id > 3;
"""


@pytest.fixture(scope="module")
def con() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.sql(_SETUP)
    return con


def sql_of(query: str, **settings: t.Any) -> str:
    return asql.transpile(query, write="duckdb", **settings)[-1]


def rows(con: duckdb.DuckDBPyConnection, query: str) -> list[tuple[t.Any, ...]]:
    return con.sql(sql_of(query)).fetchall()


def ids(con: duckdb.DuckDBPyConnection, query: str) -> list[t.Any]:
    return [row[0] for row in rows(con, query)]


def refusal(query: str) -> ASQLError:
    with pytest.raises(ASQLError) as raised:
        sql_of(query)
    return raised.value


def orderings(query: str) -> list[exp.Order]:
    """Every ORDER BY of the compiled statement that is not a window's."""
    tree = sqlglot.parse_one(sql_of(query), read="duckdb")
    return [
        order
        for order in tree.find_all(exp.Order)
        if not isinstance(order.parent, exp.Window)
    ]


# By `v`: ids 2, 4, 1, 5, 3.


class TestOneSelect:
    """Steps that fold into the SELECT the `order by` is on."""

    def test_select_keeping_the_key(self, con: t.Any) -> None:
        assert ids(con, "from t order by v select id, v") == [2, 4, 1, 5, 3]

    def test_select_dropping_the_key(self, con: t.Any) -> None:
        # No stage is closed: SQL sorts by a column the SELECT reads.
        assert ids(con, "from t order by v select id") == [2, 4, 1, 5, 3]

    def test_select_giving_the_name_to_something_else(self, con: t.Any) -> None:
        # The key is the column the rows had, not the output of its name.
        assert ids(con, "from t order by v select id, -v as v") == [2, 4, 1, 5, 3]
        assert ids(con, "from t order by Amt select id, -v as amt") == [2, 4, 1, 5, 3]

    def test_where_and_limit(self, con: t.Any) -> None:
        assert ids(con, "from t order by v where id != 4 limit 3") == [2, 1, 5]

    def test_a_second_order_by_replaces_the_first(self, con: t.Any) -> None:
        assert ids(con, "from t order by v order by -id") == [5, 4, 3, 2, 1]
        assert len(orderings("from t order by v order by -id")) == 1

    def test_join_after_the_order_by(self, con: t.Any) -> None:
        # `u` has a `v` too: the key is the one of the rows that were sorted.
        query = "from t order by v join u on t.g = u.g select t.id, t.v"
        assert ids(con, query) == [2, 4, 1, 5, 3]
        assert ids(con, "from t order by v join u on t.g = u.g") == [2, 4, 1, 5, 3]

    def test_window_reads_the_order(self, con: t.Any) -> None:
        assert rows(con, "from t order by v select id, prior(id) as before") == [
            (2, None),
            (4, 2),
            (1, 4),
            (5, 1),
            (3, 5),
        ]
        assert rows(con, "from t order by v select id, running_sum(v) as total") == [
            (2, 10),
            (4, 30),
            (1, 60),
            (5, 100),
            (3, 150),
        ]


class TestPastAStage:
    """A step that cannot fold reads a stage; the order is written on the
    SELECT that reads it when the stage has the keys."""

    def test_where_after_a_limit(self, con: t.Any) -> None:
        assert ids(con, "from t order by v limit 4 where id != 4") == [2, 1, 5]

    def test_where_after_a_select_that_keeps_the_key(self, con: t.Any) -> None:
        assert ids(con, "from t order by v select id, v where id != 4") == [2, 1, 5, 3]

    def test_descending_and_several_keys(self, con: t.Any) -> None:
        query = "from t order by g desc, -v select id, g, v where id != 4"
        assert ids(con, query) == [5, 2, 3, 1]

    def test_key_under_a_new_name(self, con: t.Any) -> None:
        assert ids(con, "from t order by v select id, v as w where id != 4") == [
            2,
            1,
            5,
            3,
        ]
        assert ids(con, "from t order by v rename v as w limit 4 where id != 4") == [
            2,
            1,
            5,
        ]

    def test_an_expression_of_columns_the_stage_has(self, con: t.Any) -> None:
        assert ids(con, "from t order by -(v + id) limit 4 where id != 5") == [3, 1, 4]

    def test_mixed_case_and_quoted_names(self, con: t.Any) -> None:
        assert ids(con, "from t order by Amt select id, amt where id != 4") == [
            2,
            1,
            5,
            3,
        ]
        assert ids(con, "from t order by amt select id, AMT limit 4 where id != 4") == [
            2,
            1,
            5,
        ]
        query = "from t order by `Mixed Name` select id, `Mixed Name` where id != 4"
        assert ids(con, query) == [1, 5, 3, 2]
        assert ids(con, "from t order by `Mixed Name` limit 4 where id != 4") == [
            1,
            5,
            3,
        ]

    def test_join_after_a_limit(self, con: t.Any) -> None:
        query = "from t order by v limit 4 join u on __tmp1.g = u.g where u.id < 300"
        assert ids(con, query) == [2, 1, 5]

    def test_window_after_a_limit(self, con: t.Any) -> None:
        query = "from t order by v limit 4 select id, running_sum(v) as total"
        assert rows(con, query) == [(2, 10), (4, 30), (1, 60), (5, 100)]
        query = "from t order by v select id, v extend prior(id) as before"
        assert rows(con, query) == [
            (2, 10, None),
            (4, 20, 2),
            (1, 30, 4),
            (5, 40, 1),
            (3, 50, 5),
        ]

    def test_several_stages(self, con: t.Any) -> None:
        query = "from t order by v limit 4 where id != 4 limit 2 where id > 1"
        assert ids(con, query) == [2]
        query = "from t order by v select id, v where id != 4 limit 3 where id != 1"
        assert ids(con, query) == [2, 5]

    def test_stash_and_go_on(self, con: t.Any) -> None:
        assert ids(con, "from t order by v stash as s where id != 4") == [2, 1, 5, 3]
        assert ids(con, "from t order by v stash as s where s.id != 4") == [2, 1, 5, 3]

    def test_the_stage_keeps_no_dead_order_by(self) -> None:
        # One ORDER BY: on the statement. The stage's own sorted nothing.
        assert len(orderings("from t order by v select id, v where id != 4")) == 1
        # A stage that keeps the first rows in an order needs it.
        assert len(orderings("from t order by v limit 4 where id != 4")) == 2


# (the query, the step that is refused, a query the refusal's fix leads to)
REFUSED = [
    (
        "from t order by v select id where id != 4",
        "where",
        "from t order by v select id, v where id != 4",
    ),
    (
        "from t order by v select id where id != 4",
        "where",
        "from t select id, v where id != 4 order by v",
    ),
    (
        "from t order by v select id, -v as v limit 4 where id != 4",
        "where",
        "from t order by v select id, v as key, -v as v limit 4 where id != 4",
    ),
    (
        "from t order by v except v limit 4 where id != 4",
        "where",
        "from t order by v limit 4 where id != 4 except v",
    ),
    (
        "from t order by v select id extend prior(id) as before",
        "extend",
        "from t order by v select id, v extend prior(id) as before",
    ),
    (
        "from t order by v select id stash as s where id != 4",
        "where",
        "from t select id, v stash as s where id != 4 order by v",
    ),
    (
        "from t order by 3 limit 4 select id where id != 4",
        "select",
        "from t order by v limit 4 select id, v where id != 4",
    ),
]


class TestRefused:
    @pytest.mark.parametrize(("query", "step", "fixed"), REFUSED)
    def test_a_key_the_stage_does_not_have(
        self, con: t.Any, query: str, step: str, fixed: str
    ) -> None:
        error = refusal(query)
        assert error.code == "ERR-ORDER-NOT-KEPT"
        assert f"`{step}`" in str(error)
        assert con.sql(sql_of(fixed)).fetchall()

    def test_a_key_of_one_table_of_a_join(self, con: t.Any) -> None:
        """The stage returns every column of both tables. A key of the
        first is the stage's first column of that name; whether its column
        of that name is the key of another table, the schema says or the
        query does."""
        query = "from t join u on t.g = u.g order by t.`Amt` limit 2 where `Amt` > 0"
        assert ids(con, query) == [2, 4]
        query = "from t join u on t.g = u.g order by u.id limit 2 where `Amt` > 0"
        assert refusal(query).code == "ERR-CLOSED-STAGE-REFERENCE"
        schema = Schema()
        for name, columns in (("t", "id g v Amt"), ("u", "g v id")):
            schema.add_table(
                Table(name=name, columns={c: Column(name=c) for c in columns.split()})
            )
        # Both tables have an `id`: the key is given a name of its own.
        with pytest.raises(ASQLError, match="ERR-CLOSED-STAGE-REFERENCE"):
            sql_of(query, schema=schema)
        # ... a key of the first table too, where the schema shows the
        # second has a column of that name: `__tmp1.id` would be ambiguous
        # on PostgreSQL.
        first = "from t join u on t.g = u.g order by t.id limit 2 where `Amt` > 0"
        assert ids(con, first) == [1, 2]
        with pytest.raises(ASQLError, match="ERR-ORDER-NOT-KEPT"):
            sql_of(first, schema=schema)
        assert "__tmp1.`Amt`" in sql_of(
            "from t join u on t.g = u.g order by t.`Amt` limit 2 where id > 0",
            schema=schema,
        ).replace('"', "`")
        fixed = (
            "from t join u on t.g = u.g select t.id, u.id as uid order by uid, t.id "
            "limit 2 where id != 4"
        )
        assert rows(con, fixed) == [(1, 100), (3, 100)]

    def test_the_fix_says_both_ways(self) -> None:
        message = str(refusal("from t order by v select id where id != 4"))
        assert "`v`" in message
        assert "order by" in message and "select" in message.lower()

    def test_nothing_is_added_to_the_rows(self, con: t.Any) -> None:
        # No helper column, on any target: the stage has what was selected.
        query = "from t order by v select id, v where id != 4"
        assert con.sql(sql_of(query)).columns == ["id", "v"]
        for target in ("postgres", "bigquery", "snowflake", "tsql"):
            sql = asql.transpile(query, write=target)[-1]
            assert "_o" not in sql and "EXCLUDE" not in sql.upper()


class TestOrderEnds:
    """Steps after which the rows have no order: nothing is carried, and
    no ORDER BY is left where it sorts nothing."""

    def test_group_by(self, con: t.Any) -> None:
        query = "from t order by v group by g (sum(v) as total)"
        assert sorted(rows(con, query)) == [("a", 80), ("b", 50), ("c", 20)]
        assert orderings(query) == []

    def test_group_by_of_the_first_rows(self, con: t.Any) -> None:
        query = "from t order by v limit 3 group by g (sum(v) as total)"
        assert sorted(rows(con, query)) == [("a", 30), ("b", 10), ("c", 20)]
        assert len(orderings(query)) == 1  # the stage's, with its LIMIT

    def test_aggregating_select(self, con: t.Any) -> None:
        query = "from t order by v select sum(v) as total"
        assert rows(con, query) == [(150,)]
        assert orderings(query) == []

    def test_distinct_of_rows_without_the_key(self, con: t.Any) -> None:
        query = "from t order by v select distinct g"
        assert sorted(rows(con, query)) == [("a",), ("b",), ("c",)]
        assert orderings(query) == []

    def test_distinct_of_rows_with_the_key(self, con: t.Any) -> None:
        assert rows(con, "from t order by v select g, v distinct") == [
            ("b", 10),
            ("c", 20),
            ("a", 30),
            ("b", 40),
            ("a", 50),
        ]

    def test_set_operation(self, con: t.Any) -> None:
        query = "from t order by v union all from t2"
        assert sorted(ids(con, query)) == [1, 2, 3, 4, 4, 5, 5]
        # The first rows in an order, and then the rest.
        query = "from t order by v limit 2 union all from t2"
        assert sorted(ids(con, query)) == [2, 4, 4, 5]

    def test_a_query_in_parentheses_is_a_table(self, con: t.Any) -> None:
        query = "from (from t order by v) where id != 4"
        assert sorted(ids(con, query)) == [1, 2, 3, 5]

    def test_a_window_does_not_read_an_order_that_ended(self) -> None:
        error = refusal(
            "from t order by v group by g (sum(v) as total) "
            "extend running_sum(total) as so_far"
        )
        assert error.code == "ERR-WINDOW-NEEDS-ORDER"
        error = refusal("from (from t order by v) extend running_sum(v) as so_far")
        assert error.code == "ERR-WINDOW-NEEDS-ORDER"

    def test_stash_and_start_again(self, con: t.Any) -> None:
        # The rows of `s` are a table to the pipeline that starts after it.
        query = (
            "from t order by v limit 3 select id stash as s "
            "from t2 join s on t2.id = s.id select t2.id"
        )
        assert ids(con, query) == [4]


class TestStepAfterSelect:
    """A step reads the rows of the step before it: the columns a `select`
    or a `group by` left out are not there to read."""

    def test_group_by_after_an_aggregating_select(self, con: t.Any) -> None:
        # Was `WITH s AS (SELECT g, SUM(v) AS total FROM t) SELECT g FROM s
        # GROUP BY g`: a stage no database takes, and the total gone.
        error = refusal("from t select g, sum(v) as total group by g")
        assert error.code == "ERR-SELECT-MIXES-AGGREGATE"
        fixed = "from t group by g (sum(v) as total)"
        assert sorted(rows(con, fixed)) == [("a", 80), ("b", 50), ("c", 20)]

    @pytest.mark.parametrize(
        "query",
        [
            "from t select sum(v) as total group by total",
            "from t select max(v, id) as m, g group by g (count(*) as n)",
            "from t select g, v group by g (sum(v) as total)",
        ],
    )
    def test_group_by_after_a_select_of_rows(self, con: t.Any, query: str) -> None:
        assert con.sql(sql_of(query)).fetchall()

    @pytest.mark.parametrize(
        ("query", "fixed"),
        [
            (
                "from t group by g (count(*) as n) where v > 15",
                "from t where v > 15 group by g (count(*) as n)",
            ),
            (
                "from t select id where v > 15",
                "from t where v > 15 select id",
            ),
            (
                "from t select id group by g (count(*) as n)",
                "from t select id, g group by g (count(*) as n)",
            ),
            (
                "from t select id extend v + 1 as more",
                "from t select id, v extend v + 1 as more",
            ),
            (
                "from t select id limit 2 where v > 15",
                "from t select id, v limit 2 where v > 15",
            ),
        ],
    )
    def test_a_column_the_rows_do_not_have(
        self, con: t.Any, query: str, fixed: str
    ) -> None:
        """The step reads the stage, never the table behind it: the database
        says the stage has no such column, and returns no rows of another
        meaning."""
        staged = sqlglot.parse_one(sql_of(query), read="duckdb")
        assert staged.args.get("with_") is not None
        with pytest.raises(duckdb.BinderException, match='"[vg]"'):
            con.sql(staged.sql("duckdb")).fetchall()
        con.sql(sql_of(fixed)).fetchall()

    @pytest.mark.parametrize(
        "query",
        [
            "from t select id, v as w where w > 15",
            "from t group by g (sum(v) as total) where total > 15 and g != 'c'",
            "from t group by g (sum(v) as total) having total > 15",
            "from t group by g (sum(v) as total) having sum(v) > 15",
            "from t select id, v extend v + 1 as more, more * 2 as twice",
            "from t select id, g as tg join u on u.g = tg where v > 7",
            "from t select id, g where g in (from u where v > 7 select g)",
            "from t select * except v where id > 1",
            "from t select id, v limit 2 where [n * 2 for n in [v]][0] > 0",
        ],
    )
    def test_a_column_the_rows_have(self, con: t.Any, query: str) -> None:
        assert con.sql(sql_of(query)).fetchall()
