"""Tests for ASQL spine feature.

Spine provides explicit gap-filling for date truncation columns in GROUP BY,
ensuring all dates appear in results.

Usage:
    from orders spine by month(created_at) (sum(amount))
    from orders group by spine(month(created_at)), region (sum(amount))
"""

from __future__ import annotations

import typing as t

import duckdb
import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.errors import ASQLCompilationError
from asql.schema import Schema

from .fixtures import transpile


class TestSpineBySyntax:
    """Test the 'spine by' syntax for explicit gap-filling."""

    def test_spine_by_basic(self):
        """Test basic spine by syntax."""
        asql = "from orders spine by month(created_at) (sum(amount))"
        sql = transpile(asql, dialect="duckdb")

        # Should generate spine CTE
        assert "spine" in sql.lower()
        assert "sum" in sql.lower() or "SUM" in sql

    def test_spine_by_with_where(self):
        """Test spine by with WHERE clause."""
        asql = """
        from orders
        where created_at >= @2024-01-01
        spine by month(created_at) (sum(amount))
        """
        sql = transpile(asql, dialect="duckdb")

        assert "spine" in sql.lower()

    def test_spine_by_multiple_aggs(self):
        """Test spine by with multiple aggregations."""
        asql = """
        from orders
        spine by month(created_at) (
            sum(amount) as revenue,
            count(*) as order_count
        )
        """
        sql = transpile(asql, dialect="duckdb")

        assert "spine" in sql.lower()
        assert "sum" in sql.lower() or "SUM" in sql
        assert "count" in sql.lower() or "COUNT" in sql


class TestSpineFunctionInGroupBy:
    """Test the spine() function in regular GROUP BY."""

    def test_spine_function_in_group_by(self):
        """Test spine() function wrapping a column in GROUP BY."""
        asql = "from orders group by spine(month(created_at)) (sum(amount))"
        sql = transpile(asql, dialect="duckdb")

        # Should generate spine CTE
        assert "spine" in sql.lower()

    def test_mixed_spine_and_regular_group_by(self):
        """Test mixing spine() with regular GROUP BY columns."""
        asql = """
        from orders
        group by spine(month(created_at)), region (
            sum(amount) as revenue
        )
        """
        sql = transpile(asql, dialect="duckdb")

        # Should generate spine CTE for date but not for region
        assert "spine" in sql.lower()
        assert "region" in sql.lower()


class TestGroupByWithoutSpine:
    """Test that regular GROUP BY doesn't add spine."""

    def test_group_by_no_spine(self):
        """Regular GROUP BY shouldn't add spine CTEs."""
        asql = "from orders group by month(created_at) (sum(amount))"
        sql = transpile(asql, dialect="duckdb")

        # Should NOT have spine CTE
        assert "_spine" not in sql.lower()

    def test_group_by_categorical(self):
        """Categorical GROUP BY shouldn't add spine."""
        asql = "from orders group by region (sum(amount))"
        sql = transpile(asql, dialect="duckdb")

        # Should NOT have spine CTE
        assert "_spine" not in sql.lower()


class TestSpineIsNeverDropped:
    """A spine the compiler cannot build is an error, not a query without it."""

    def test_spine_with_rollup_raises(self):
        with pytest.raises(ASQLCompilationError, match="ROLLUP or CUBE"):
            transpile(
                "select month(created_at) as m, region, count(*) as n from orders "
                "group by spine(month(created_at)), rollup(region)"
            )

    def test_spine_outside_group_by_keys_raises(self):
        with pytest.raises(ASQLCompilationError, match="group by"):
            transpile(
                "select region, count(*) as n from orders group by rollup(spine(region))"
            )


class TestSpineSource:
    """The spine reads its values from the query's own source, as written."""

    def test_schema_qualified_source(self):
        sql = transpile(
            "from analytics.orders spine by month(created_at) (sum(amount) as total)"
        )
        assert "FROM analytics.orders)" in sql
        assert "FROM orders" not in sql

    def test_schema_qualified_source_for_values(self):
        sql = transpile("from analytics.orders spine by region (# as n)")
        assert "SELECT DISTINCT region AS spine_col_0_key FROM analytics.orders" in sql

    def test_subquery_source(self):
        sql = transpile(
            "from (from orders select *) spine by month(created_at) (# as n)"
        )
        assert "spine_col_0_spine" in sql
        assert "MIN(created_at) AS min_d" in sql

    @pytest.mark.parametrize("dialect", ["duckdb", "postgres", "bigquery", "snowflake"])
    def test_filter_with_a_quote_keeps_the_spine(self, dialect):
        """The filter is carried into the spine as a tree, not as SQL text read
        back in the target dialect (BigQuery escapes the quote differently)."""
        sql = transpile(
            "from orders where status = 'it''s' spine by region (# as n)",
            dialect=dialect,
        )
        assert "spine_col_0_spine" in sql
        sqlglot.parse_one(sql, dialect=dialect)


class TestSpineDialects:
    """Test spine generation for different dialects."""

    def test_spine_duckdb(self):
        """Test spine generation for DuckDB."""
        asql = "from orders spine by month(created_at) (sum(amount))"
        sql = transpile(asql, dialect="duckdb")

        assert "generate_series" in sql.lower() or "spine" in sql.lower()

    def test_spine_snowflake(self):
        """Test spine generation for Snowflake."""
        asql = """
        from orders
        where created_at >= @2024-01-01
        spine by month(created_at) (sum(amount))
        """
        sql = transpile(asql, dialect="snowflake")

        assert "spine" in sql.lower()

    def test_spine_postgres(self):
        """Test spine generation for PostgreSQL."""
        asql = """
        from orders
        where created_at >= @2024-01-01
        spine by month(created_at) (sum(amount))
        """
        sql = transpile(asql, dialect="postgres")

        # PostgreSQL should use generate_series
        assert "generate_series" in sql.lower() or "spine" in sql.lower()


class TestSpineWithDateFunctions:
    """Test spine with different date truncation functions."""

    def test_spine_with_year(self):
        """Test spine with year() truncation."""
        asql = "from orders spine by year(created_at) (sum(amount))"
        sql = transpile(asql, dialect="duckdb")

        assert "spine" in sql.lower()
        # Year should use INTERVAL '1 year'
        assert "year" in sql.lower()

    def test_spine_with_week(self):
        """Test spine with week() truncation."""
        asql = "from orders spine by week(created_at) (sum(amount))"
        sql = transpile(asql, dialect="duckdb")

        assert "spine" in sql.lower()

    def test_spine_with_day(self):
        """Test spine with day() truncation."""
        asql = """
        from orders
        where created_at >= @2024-01-01 and created_at < @2024-01-10
        spine by day(created_at) (sum(amount))
        """
        sql = transpile(asql, dialect="duckdb")

        assert "spine" in sql.lower()


class TestSpinePredicateHandling:
    """Test that WHERE predicates are properly used for spine bounds."""

    def test_spine_uses_where_dates(self):
        """Test that spine uses dates from WHERE clause for bounds."""
        asql = """
        from orders
        where created_at >= @2024-01-01 and created_at < @2024-04-01
        spine by month(created_at) (sum(amount))
        """
        sql = transpile(asql, dialect="duckdb")

        # Should contain the date bounds in the spine CTE
        assert "2024-01-01" in sql
        assert "2024-04-01" in sql or "2024-03-01" in sql

    def test_spine_without_where_uses_data_bounds(self):
        """Test that spine without WHERE uses MIN/MAX from data."""
        asql = "from orders spine by month(created_at) (sum(amount))"
        sql = transpile(asql, dialect="duckdb")

        # Should use subquery to get MIN/MAX if no explicit bounds
        # The spine CTE should exist even without WHERE
        assert "spine" in sql.lower()


class TestSpineEdgeCases:
    """Test edge cases and error handling for spine."""

    def test_spine_with_join(self):
        """Test spine with a JOIN clause."""
        asql = """
        from orders
        join customers on orders.customer_id = customers.id
        spine by month(created_at) (
            sum(amount) as total
        )
        """
        sql = transpile(asql, dialect="duckdb")

        assert "spine" in sql.lower()
        assert "join" in sql.lower()

    def test_multiple_spine_columns(self):
        """Test multiple spine columns in same GROUP BY."""
        asql = """
        from orders
        group by spine(month(created_at)), spine(category) (
            sum(amount)
        )
        """
        sql = transpile(asql, dialect="duckdb")

        # Should generate spine CTEs for both columns
        assert "spine" in sql.lower()

    def test_spine_with_complex_where(self):
        """Test spine with complex WHERE clause."""
        asql = """
        from orders
        where status = 'completed'
          and created_at >= @2024-01-01
          and created_at < @2024-04-01
        spine by month(created_at) (sum(amount))
        """
        sql = transpile(asql, dialect="duckdb")

        assert "spine" in sql.lower()
        assert "completed" in sql.lower()


class TestSpineExecution:
    """Execute spine SQL on DuckDB: the spine must actually fill the gaps."""

    @pytest.fixture
    def conn(self):
        import duckdb

        conn = duckdb.connect(":memory:")
        conn.execute(
            "CREATE TABLE orders (id INT, created_at DATE, region VARCHAR, amount INT)"
        )
        conn.execute(
            "INSERT INTO orders VALUES "
            "(1, '2024-01-15', 'east', 10), (2, '2024-01-20', 'west', 5), "
            "(3, '2024-02-10', 'east', 20), (4, '2024-04-30', 'east', 40)"
        )
        yield conn
        conn.close()

    def test_spine_by_fills_gap_month(self, conn):
        sql = transpile(
            "from orders spine by month(created_at) "
            "( sum(amount) as revenue ) order by 1",
            dialect="duckdb",
        )
        rows = conn.execute(sql).fetchall()
        assert [(str(r[0]), r[1]) for r in rows] == [
            ("2024-01-01", 15),
            ("2024-02-01", 20),
            ("2024-03-01", None),
            ("2024-04-01", 40),
        ]

    def test_spine_by_with_where_bounds_and_filter(self, conn):
        sql = transpile(
            "from orders where created_at >= @2024-01-01 and region = 'east' "
            "spine by month(created_at) ( sum(amount) as revenue ) order by 1",
            dialect="duckdb",
        )
        rows = conn.execute(sql).fetchall()
        assert [r[1] for r in rows] == [10, 20, None, 40]

    def test_spine_by_gap_start_mid_month_does_not_skip_month(self, conn):
        conn.execute(
            "DELETE FROM orders; INSERT INTO orders VALUES "
            "(1, '2024-01-31', 'east', 1), (2, '2024-03-05', 'east', 2)"
        )
        sql = transpile(
            "from orders spine by month(created_at) ( sum(amount) as revenue ) "
            "order by 1",
            dialect="duckdb",
        )
        rows = conn.execute(sql).fetchall()
        assert [(str(r[0]), r[1]) for r in rows] == [
            ("2024-01-01", 1),
            ("2024-02-01", None),
            ("2024-03-01", 2),
        ]

    def test_group_by_spine_function_form(self, conn):
        sql = transpile(
            "from orders where created_at >= @2024-01-01 "
            "group by spine(month(created_at)), region "
            "( sum_amount, # as order_count ) order by 1, 2",
            dialect="duckdb",
        )
        assert "SPINE(" not in sql.upper()
        rows = conn.execute(sql).fetchall()
        months = {str(r[0]) for r in rows}
        assert months == {"2024-01-01", "2024-02-01", "2024-03-01", "2024-04-01"}
        march = [r for r in rows if str(r[0]) == "2024-03-01"]
        assert march == [(march[0][0], None, None, 0)]
        jan_east = [r for r in rows if str(r[0]) == "2024-01-01" and r[1] == "east"]
        assert [(r[2], r[3]) for r in jan_east] == [(10, 1)]

    def test_spine_by_with_join_keeps_gap(self, conn):
        """The spine covers the rows the query reads, which are the joined ones.

        This used to pin a range read from `orders` alone (a month whose only
        order has no customer stayed, as a trailing empty row). The spine now
        reads the joined source, as it must when the key or a filter names a
        joined table, so a month stays only between months that have rows.
        """
        conn.execute("CREATE TABLE customers (id INT, name VARCHAR)")
        conn.execute("INSERT INTO customers VALUES (1, 'a'), (2, 'b'), (4, 'd')")
        sql = transpile(
            "from orders join customers on orders.id = customers.id "
            "spine by month(created_at) ( sum(amount) as revenue ) order by 1",
            dialect="duckdb",
        )
        rows = conn.execute(sql).fetchall()
        # February's only order has no customer, so it drops out of the inner
        # join, and March has no order: both months stay in the spine.
        assert [r[1] for r in rows] == [15, None, None, 40]

    def test_spine_range_ends_with_the_joined_rows(self, conn):
        conn.execute("CREATE TABLE customers (id INT, name VARCHAR)")
        conn.execute("INSERT INTO customers VALUES (1, 'a'), (2, 'b'), (3, 'c')")
        sql = transpile(
            "from orders join customers on orders.id = customers.id "
            "spine by month(created_at) ( sum(amount) as revenue ) order by 1",
            dialect="duckdb",
        )
        # April's only order has no customer: no joined row is later than
        # February, as with a WHERE that excludes it.
        assert [r[1] for r in conn.execute(sql).fetchall()] == [15, 20]

    def test_where_after_spine_block_filters_output(self, conn):
        sql = transpile(
            "from orders spine by month(created_at) ( sum(amount) as revenue ) "
            "where revenue > 0 order by 1",
            dialect="duckdb",
        )
        assert [r[1] for r in conn.execute(sql).fetchall()] == [15, 20, 40]

    @staticmethod
    def _months(conn, asql: str):
        rows = conn.execute(transpile(asql, dialect="duckdb")).fetchall()
        return [(str(r[0]), r[1]) for r in rows]

    def test_half_open_range_has_no_phantom_period(self, conn):
        got = self._months(
            conn,
            "from orders where created_at >= @2024-01-01 and created_at < @2024-04-01 "
            "spine by month(created_at) ( sum(amount) as revenue ) order by 1",
        )
        assert got == [
            ("2024-01-01", 15),
            ("2024-02-01", 20),
            ("2024-03-01", None),
        ]

    def test_inclusive_range_keeps_last_period(self, conn):
        got = self._months(
            conn,
            "from orders where created_at >= @2024-01-01 and created_at <= @2024-04-30 "
            "spine by month(created_at) ( sum(amount) as revenue ) order by 1",
        )
        assert [m for m, _ in got] == [
            "2024-01-01",
            "2024-02-01",
            "2024-03-01",
            "2024-04-01",
        ]

    def test_strict_lower_bound_is_not_shifted(self, conn):
        got = self._months(
            conn,
            "from orders where created_at > @2024-01-31 and created_at < @2024-04-01 "
            "spine by month(created_at) ( sum(amount) as revenue ) order by 1",
        )
        # A leading empty period is harmless; dropping a timestamp row is not.
        assert got == [("2024-01-01", None), ("2024-02-01", 20), ("2024-03-01", None)]

    def test_range_bounds_fill_tail_beyond_data(self, conn):
        got = self._months(
            conn,
            "from orders where created_at >= @2024-01-01 and created_at < @2024-07-01 "
            "spine by month(created_at) ( sum(amount) as revenue ) order by 1",
        )
        assert [m for m, _ in got][-2:] == ["2024-05-01", "2024-06-01"]

    def test_count_star_in_earlier_stage_is_untouched(self, conn):
        asql = (
            "from orders group by created_at, region ( # as n ) "
            "spine by month(created_at) ( sum(n) as total ) order by 1"
        )
        sql = transpile(asql, dialect="duckdb")
        assert "COUNT(*)" in sql
        rows = conn.execute(sql).fetchall()
        assert [(str(r[0]), r[1]) for r in rows] == [
            ("2024-01-01", 2),
            ("2024-02-01", 1),
            ("2024-03-01", None),
            ("2024-04-01", 1),
        ]

    def test_categorical_spine_keeps_output_name(self, conn):
        sql = transpile(
            "from orders spine by region ( sum(amount) as revenue ) order by region",
            dialect="duckdb",
        )
        cur = conn.execute(sql)
        assert [d[0] for d in cur.description] == ["region", "revenue"]
        assert cur.fetchall() == [("east", 70), ("west", 5)]

    def test_categorical_spine_keeps_null_key_rows(self, conn):
        conn.execute("INSERT INTO orders VALUES (9, '2024-02-02', NULL, 3)")
        sql = transpile(
            "from orders spine by region ( sum(amount) as revenue ) order by 1",
            dialect="duckdb",
        )
        got = dict(conn.execute(sql).fetchall())
        assert got == {"east": 70, "west": 5, None: 3}

    def test_strict_lower_bound_keeps_timestamp_rows(self, conn):
        conn.execute("CREATE TABLE ev (ts TIMESTAMP, amount INT)")
        conn.execute(
            "INSERT INTO ev VALUES ('2024-01-31 12:00:00', 7), ('2024-02-10', 3)"
        )
        sql = transpile(
            "from ev where ts > @2024-01-31 and ts < @2024-03-01 "
            "spine by month(ts) ( sum(amount) as total ) order by 1",
            dialect="duckdb",
        )
        got = [(str(r[0])[:10], r[1]) for r in conn.execute(sql).fetchall()]
        assert got == [("2024-01-01", 7), ("2024-02-01", 3)]

    def test_unaliased_expression_key_projection_uses_spine(self, conn):
        from asql.config import CompileSettings
        from asql.stdlib.rewrites.spine import transform_spine_expressions

        stmt = sqlglot.parse_one(
            "SELECT created_at + INTERVAL 1 DAY, SUM(amount) AS s FROM orders "
            "GROUP BY created_at + INTERVAL 1 DAY",
            dialect="duckdb",
        )
        from asql.expressions import Spine

        group = stmt.args["group"]
        group.set("expressions", [Spine(this=group.expressions[0].copy())])
        out = transform_spine_expressions(stmt, "duckdb", CompileSettings())
        sql = out.sql("duckdb")
        assert (
            out.args["expressions"][0]
            .sql("duckdb")
            .startswith("spine_col_0_spine.spine_col_0_key")
        )
        conn.execute(sql)


def test_bigquery_exclusive_upper_bound_is_a_plain_date_literal():
    sql = transpile(
        "from orders where created_at >= @2024-01-01 and created_at < @2024-04-01 "
        "spine by month(created_at) ( sum(amount) as revenue )",
        dialect="bigquery",
    )
    assert "GENERATE_DATE_ARRAY" in sql
    assert "'2024-03-31'" in sql
    assert "INTERVAL" not in sql.split("GENERATE_DATE_ARRAY")[1].split(")")[0]


class TestSpineKeepsTheOrdering:
    """PR #34 review, finding 3: `order by <spined key>` reads the spine's
    column and keeps its direction and its NULL placement."""

    SALES = (
        "create table sales (region text, amount int);"
        "insert into sales values ('east', 1), (NULL, 2), ('west', 3);"
    )

    def _rows(self, query: str) -> list[tuple]:
        import duckdb

        con = duckdb.connect(":memory:")
        con.execute(self.SALES)
        return con.execute(transpile(query, dialect="duckdb")).fetchall()

    @pytest.mark.parametrize(
        ("order", "expected"),
        [
            ("region", [(None, 2), ("east", 1), ("west", 3)]),
            ("region asc", [(None, 2), ("east", 1), ("west", 3)]),
            ("-region", [("west", 3), ("east", 1), (None, 2)]),
            ("region desc", [("west", 3), ("east", 1), (None, 2)]),
            ("region nulls last", [("east", 1), ("west", 3), (None, 2)]),
            ("region desc nulls first", [(None, 2), ("west", 3), ("east", 1)]),
            ("upper(region)", [(None, 2), ("east", 1), ("west", 3)]),
            ("upper(region) desc", [("west", 3), ("east", 1), (None, 2)]),
        ],
    )
    def test_rows_in_order_match_group_by(self, order, expected):
        block = f"region (sum(amount) as s) order by {order}"
        grouped = self._rows(f"from sales group by {block}")
        spined = self._rows(f"from sales spine by {block}")
        assert grouped == expected
        assert spined == expected

    def test_the_ordering_node_survives(self):
        sql = transpile(
            "from sales spine by region (sum(amount) as s) order by region",
            dialect="duckdb",
        )
        order = sqlglot.parse_one(sql, read="duckdb").args["order"].expressions[0]
        assert order.this.sql() == "spine_col_0_spine.spine_col_0_key"
        assert order.args.get("nulls_first") is True


def compile_one(query: str, write: str = "duckdb", **settings: t.Any) -> str:
    (sql,) = asql.transpile(query, write=write, **settings)
    return sql


@pytest.fixture
def db() -> t.Iterator[t.Any]:
    duckdb = pytest.importorskip("duckdb")
    con = duckdb.connect()
    con.execute(
        """
        create table users(id int, name text, region text, signup_date date);
        create table orders(
            id int, user_id int, amount int, status text, created_at timestamp
        );
        insert into users values
            (1, 'a', 'east', '2024-01-05'), (2, 'b', 'west', '2024-03-10'),
            (3, 'c', 'north', '2024-03-11');
        insert into orders values
            (1, 1, 10, 'paid', '2024-01-10'), (2, 1, 20, 'paid', '2024-03-02'),
            (3, 2, 5, 'open', '2024-03-20'), (4, 2, 7, 'paid', '2024-05-01');
        """
    )
    yield con
    con.close()


def rows(db: t.Any, query: str, **settings: t.Any) -> list[tuple[t.Any, ...]]:
    result: list[tuple[t.Any, ...]] = db.execute(
        compile_one(query, **settings)
    ).fetchall()
    return sorted(result, key=repr)


JOINED = "from orders & users on orders.user_id = users.id"


class TestSpineOverJoins:
    """P7: the spine reads its values from the joined source, not only from
    the first table, so a key or a filter on a joined table is in scope."""

    def test_categorical_key_on_a_joined_table(self, db: t.Any) -> None:
        query = f"{JOINED} spine by users.region (sum(orders.amount) as total)"
        assert rows(db, query) == [("east", 30), ("west", 12)]

    def test_aliased_tables(self, db: t.Any) -> None:
        query = (
            "from orders as o & users as u on o.user_id = u.id "
            "spine by u.region (sum(o.amount) as total)"
        )
        assert rows(db, query) == [("east", 30), ("west", 12)]

    def test_filter_on_a_joined_table(self, db: t.Any) -> None:
        query = (
            f"{JOINED} where users.region != 'west' "
            "spine by orders.status (sum(orders.amount) as total)"
        )
        assert rows(db, query) == [("paid", 30)]

    def test_date_key_on_a_joined_table(self, db: t.Any) -> None:
        import datetime

        query = f"{JOINED} spine by month(users.signup_date) (count(*) as n)"
        assert rows(db, query) == sorted(
            [
                (datetime.date(2024, 1, 1), 2),
                (datetime.date(2024, 2, 1), 0),
                (datetime.date(2024, 3, 1), 2),
            ],
            key=repr,
        )

    def test_date_range_respects_a_filter_on_a_joined_table(self, db: t.Any) -> None:
        import datetime

        query = (
            f"{JOINED} where users.region = 'west' "
            "spine by month(orders.created_at) (sum(orders.amount) as total)"
        )
        assert rows(db, query) == sorted(
            [
                (datetime.date(2024, 3, 1), 5),
                (datetime.date(2024, 4, 1), None),
                (datetime.date(2024, 5, 1), 7),
            ],
            key=repr,
        )

    @pytest.mark.parametrize("target", ["postgres", "bigquery", "snowflake"])
    @pytest.mark.parametrize(
        "key", ["users.region", "month(users.signup_date)", "month(orders.created_at)"]
    )
    def test_every_spine_subquery_reads_the_joined_source(
        self, target: str, key: str
    ) -> None:
        sql = compile_one(
            f"{JOINED} where users.region != 'west' "
            f"spine by {key} (sum(orders.amount) as total)",
            write=target,
        )
        tree = sqlglot.parse_one(sql, dialect=target)
        for select in tree.find_all(exp.Select):
            source = select.args.get("from_")
            if source is None or source.this.name != "orders":
                continue
            joined = {join.this.name for join in select.args.get("joins") or []}
            assert "users" in joined, select.sql(dialect=target)


# C7 ---------------------------------------------------------------------------
def test_data_bounded_date_spine_on_bigquery_and_snowflake() -> None:
    bq = transpile(
        "from orders spine by month(order_date) (sum(amount) as s)", dialect="bigquery"
    )
    assert (
        "GENERATE_DATE_ARRAY" in bq
        and "MIN(order_date)" in bq
        and "DISTINCT DATE_TRUNC(order_date" not in bq
    )
    sf = transpile(
        "from orders spine by month(order_date) (sum(amount) as s)", dialect="snowflake"
    )
    assert "GENERATOR" in sf and "MIN(order_date)" in sf


def test_data_bounded_date_spine_is_a_series_everywhere() -> None:
    for dialect in ("spark", "trino", "postgres"):
        sql = transpile(
            "from orders spine by month(order_date) (sum(amount) as s)", dialect=dialect
        )
        assert "MIN(order_date)" in sql and "DISTINCT DATE_TRUNC" not in sql.replace(
            "DISTINCT DATE_TRUNC(d", ""
        )


def test_strict_lower_bound_on_a_date_column_starts_the_spine_next_day() -> None:
    schema = Schema.from_dict(
        {
            "tables": {
                "orders": {"columns": {"d": "DATE", "ts": "TIMESTAMP", "amount": "INT"}}
            }
        }
    )
    con = duckdb.connect()
    con.sql(
        "create table orders as select date '2024-01-03' as d, timestamp '2024-01-01 09:00' as ts, 1 as amount"
    )
    sql = asql.transpile(
        "from orders where d > @2024-01-01 and d < @2024-01-05 spine by day(d) (sum(amount) as rev)",
        write="duckdb",
        schema=schema,
    )[0]
    assert len(con.sql(sql).fetchall()) == 3  # Jan 2, 3, 4
    # A timestamp column has rows later on the bound's day, so it keeps the day.
    sql = asql.transpile(
        "from orders where ts > @2024-01-01 and ts < @2024-01-05 spine by day(ts) (sum(amount) as rev)",
        write="duckdb",
        schema=schema,
    )[0]
    assert len(con.sql(sql).fetchall()) == 4


def test_spine_bounds_ignore_a_subquery_where() -> None:
    sql = asql.transpile(
        "from orders where exists (from x where d >= @2020-01-01) "
        "spine by month(d) (sum(amount) as rev)",
        write="duckdb",
    )[0]
    # Bounds come from the data, not from the subquery's own filter
    assert "GENERATE_SERIES(CAST(DATE_TRUNC('MONTH', CAST(min_d" in sql
