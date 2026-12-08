"""`pivot` and `unpivot` as steps: the rows they read after other steps, and what they compile to."""

from __future__ import annotations

import typing as t

import duckdb
import pytest

import asql

from .fixtures import transpile


def test_non_aggregate_pivot_uses_max() -> None:
    """Spec: a bare column pivots with MAX, which also works for strings."""
    sql = asql.transpile(
        "from user_settings pivot value by setting_name values ('theme', 'language') group by user_id",
        write="duckdb",
    )[0]
    assert "MAX(value)" in sql
    assert "SUM(" not in sql


STAGE = (
    "WITH __tmp1 AS (SELECT DATE_TRUNC('MONTH', created_at) AS m, "
    "SUM(amount) AS revenue FROM orders GROUP BY m ORDER BY m NULLS FIRST) "
)


# `pivot` after other steps ----------------------------------------------------
def _shop() -> object:

    connection = duckdb.connect()
    connection.execute(
        "create table customers as select * from (values (1, 'north'), (2, 'south'), "
        "(3, 'north')) as t(id, region)"
    )
    connection.execute(
        "create table orders as select * from (values (10, 1, 'paid', 5.0), "
        "(11, 1, 'pending', 2.0), (12, 2, 'paid', 7.0), (13, 3, 'paid', 1.0), "
        "(14, 3, 'refunded', 9.0)) as t(id, customer_id, status, shipping_cost)"
    )
    return connection


def _rows(query: str) -> list[tuple[object, ...]]:
    connection = t.cast(t.Any, _shop())
    return sorted(connection.execute(transpile(query, dialect="duckdb")).fetchall())


PIVOT = "pivot # by status values ('paid', 'pending') "


def test_pivot_after_a_join_with_on() -> None:
    """`pivot` was only read straight after `from table`."""
    by_region = [("north", 2, 1), ("south", 1, 0)]
    joined = "from orders & customers on orders.customer_id = customers.id "
    assert _rows(joined + PIVOT + "group by region") == by_region
    assert transpile(
        joined + "select customers.region, orders.status " + PIVOT + "group by region"
    ) == (
        "WITH __tmp1 AS (SELECT customers.region, orders.status FROM orders "
        "INNER JOIN customers ON orders.customer_id = customers.id) "
        "SELECT * FROM (SELECT region, status FROM __tmp1) "
        "PIVOT(COUNT(*) AS num FOR status IN ('paid', 'pending'))"
    )
    # The joined rows are a stage by then: a table-qualified name says so.
    with pytest.raises(Exception, match="ERR-CLOSED-STAGE-REFERENCE"):
        transpile(joined + PIVOT + "group by customers.region")


def test_pivot_after_where_and_select() -> None:
    assert _rows(
        "from orders where shipping_cost > 1.5 " + PIVOT + "group by customer_id"
    ) == [(1, 1, 1), (2, 1, 0), (3, 0, 0)]
    assert _rows(
        "from orders select customer_id, status, shipping_cost "
        "pivot sum(shipping_cost) by status values ('paid', 'pending') "
        "group by customer_id"
    ) == [(1, 5.0, 2.0), (2, 7.0, None), (3, 1.0, None)]


def test_pivot_of_a_parenthesized_source_groups_by_its_keys() -> None:
    """It compiled to `... PIVOT(...) GROUP BY region`, which no engine takes."""
    assert _rows(
        "from (from orders & customers on orders.customer_id = customers.id "
        "select customers.region, orders.status) " + PIVOT + "group by region"
    ) == [("north", 2, 1), ("south", 1, 0)]


def test_steps_after_a_grouped_pivot_read_its_columns() -> None:
    assert _rows(
        "from orders " + PIVOT + "group by customer_id where paid_num > 0 "
        "select customer_id, paid_num + pending_num as open_or_paid"
    ) == [(1, 2), (2, 1), (3, 1)]


def _wide_rows(query: str) -> list[tuple[object, ...]]:

    connection = duckdb.connect()
    connection.execute(
        "create table sales as select * from (values (1, 'north', 10, 20), "
        "(2, 'south', 30, 40), (3, 'north', 50, 60)) as t(store_id, region, jan, feb)"
    )
    connection.execute(
        "create table stores as select * from (values (1, 'Alpha'), (2, 'Beta'), "
        "(3, 'Gamma')) as t(id, name)"
    )
    return sorted(connection.execute(transpile(query, dialect="duckdb")).fetchall())


def test_unpivot_after_where_reads_the_filtered_rows() -> None:
    assert _wide_rows(
        "from sales where region = 'north' unpivot jan, feb into month, amount"
    ) == [
        (1, "north", "feb", 20),
        (1, "north", "jan", 10),
        (3, "north", "feb", 60),
        (3, "north", "jan", 50),
    ]
    # A step after it reads the unpivoted rows.
    assert _wide_rows(
        "from sales where region = 'north' unpivot jan, feb into month, amount "
        "where amount > 15 select store_id, month"
    ) == [(1, "feb"), (3, "feb"), (3, "jan")]


def test_unpivot_after_a_join_reads_the_joined_rows() -> None:
    assert _wide_rows(
        "from sales & stores on sales.store_id = stores.id "
        "select name, jan, feb unpivot jan, feb into month, amount"
    ) == [
        ("Alpha", "feb", 20),
        ("Alpha", "jan", 10),
        ("Beta", "feb", 40),
        ("Beta", "jan", 30),
        ("Gamma", "feb", 60),
        ("Gamma", "jan", 50),
    ]
    # Straight after the join, every column of both tables comes along.
    assert _wide_rows(
        "from sales & stores on sales.store_id = stores.id "
        "unpivot jan, feb into month, amount "
        "group by name (sum(amount) as total)"
    ) == [("Alpha", 30), ("Beta", 70), ("Gamma", 110)]


def test_pivot_after_limit_pivots_the_limited_rows() -> None:
    # The two dearest orders: 14 (customer 3, refunded) and 12 (2, paid).
    assert _rows(
        "from orders order by -shipping_cost limit 2 " + PIVOT + "group by customer_id"
    ) == [(2, 1, 0), (3, 0, 0)]
    assert _rows(
        "from orders order by -shipping_cost limit 3 "
        "pivot sum(shipping_cost) by status values ('paid', 'pending')"
        " group by customer_id"
    ) == [(1, 5.0, None), (2, 7.0, None), (3, None, None)]


def test_pivot_straight_after_from_is_unchanged() -> None:
    assert transpile("from orders " + PIVOT + "group by customer_id") == (
        "SELECT * FROM (SELECT customer_id, status FROM orders) "
        "PIVOT(COUNT(*) AS num FOR status IN ('paid', 'pending'))"
    )
    assert transpile("from sales unpivot jan, feb into month, amount") == (
        "SELECT * FROM sales UNPIVOT(amount FOR month IN (jan, feb))"
    )
