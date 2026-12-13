"""Fanout protection: an aggregate over a join counts each row of its table once.

First found as fanout findings P12-P14 of ai_notes/audit-2026-11-30.md, executed on DuckDB.

Every expected number is what the tables give without the join multiplying
rows: order 1 has two items, order 2 has three, so a naive join counts order
1's shipping cost twice and order 2's three times.

    customer 10: orders 1 and 2, shipping 5 + 7 = 12, quantities 2,3 and 3,1,1
    customer 20: order 3, no items (dropped by the inner join)
"""

from __future__ import annotations

import duckdb
import pytest

import asql
from asql.errors import ASQLCompilationError
from asql.schema import Column, Relationship, Schema, Table

from .execution.test_execution import _fanout_schema, _fanout_schema_with_returns

_JOIN = "from orders & order_items on orders.order_id = order_items.order_id "
_REVERSE = "from order_items & orders on order_items.order_id = orders.order_id "


def _sql(query: str, schema: Schema | None = None) -> str:
    return asql.transpile(query, write="duckdb", schema=schema or _fanout_schema())[0]


def _schema_without_columns() -> Schema:
    """Relationships declared, column lists not: ownership of a bare column
    name cannot be decided."""
    schema = Schema()
    for name in ("orders", "order_items"):
        schema.add_table(Table(name=name))
    schema.add_relationship(
        Relationship(
            from_table="order_items",
            from_column="order_id",
            to_table="orders",
            to_column="order_id",
            source="explicit",
        )
    )
    return schema


@pytest.fixture
def con() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.sql(
        "create table orders as select * from (values (1, 10, 5.0), (2, 10, 7.0), "
        "(3, 20, 1.0)) t(order_id, customer_id, shipping_cost)"
    )
    con.sql(
        "create table order_items as select * from (values (1, 1, 2), (1, 2, 3), "
        "(2, 3, 3), (2, 4, 1), (2, 5, 1)) t(order_id, item_id, quantity)"
    )
    return con


def _rows(con: duckdb.DuckDBPyConnection, sql: str) -> list[tuple[float, ...]]:
    return [tuple(float(v) for v in row) for row in con.sql(sql).fetchall()]


# --- P12: which table an unqualified column belongs to -----------------------


def test_unqualified_columns_are_resolved_through_the_schema(con) -> None:
    sql = _sql(
        _JOIN
        + "group by orders.customer_id (sum(shipping_cost) as s, sum(quantity) as q)"
    )
    assert _rows(con, sql) == [(10, 12, 10)]


def test_unqualified_group_key_and_aggregates(con) -> None:
    sql = _sql(
        _JOIN + "group by customer_id (sum(shipping_cost) as s, count(item_id) as n)"
    )
    assert _rows(con, sql) == [(10, 12, 5)]


def test_unqualified_many_side_column_outside_aggregates_is_seen(con) -> None:
    """`item_id` as a group key makes the result one row per item, so the
    orders aggregate is a per-item figure the pass cannot protect: it must
    not collapse order_items to its join key (which loses `item_id`)."""
    with pytest.raises(ASQLCompilationError, match="order_items"):
        _sql(_JOIN + "group by item_id (sum(shipping_cost) as s)")


# --- PR #34 review, finding 5: grouped at the many side's grain --------------
# `sum(orders.shipping_cost)` grouped by an order_items column is inflated
# when several items can share the key's value, and is not when the key is
# unique in order_items: each group is then one joined row. The schema says
# which: `item_id` above is an ordinary column; below it is the primary key
# (or declared unique).


def _schema_with_item_key(**marks: bool) -> Schema:
    schema = _fanout_schema()
    items = schema.get_table("order_items")
    assert items is not None
    items.add_column(Column(name="item_id", **marks))
    return schema


_PER_ITEM = [(1, 5), (2, 5), (3, 7), (4, 7), (5, 7)]


def test_group_by_a_column_the_schema_does_not_call_unique_still_raises() -> None:
    for key in ("item_id", "order_items.item_id"):
        with pytest.raises(ASQLCompilationError, match="Fanout.*order_items"):
            _sql(_JOIN + f"group by {key} (sum(orders.shipping_cost) as s)")


@pytest.mark.parametrize("marks", [{"primary_key": True}, {"unique": True}])
@pytest.mark.parametrize("key", ["order_items.item_id", "item_id"])
@pytest.mark.parametrize("join", [_JOIN, _REVERSE])
def test_group_by_the_many_sides_unique_column_is_one_row_per_group(
    con, marks: dict[str, bool], key: str, join: str
) -> None:
    query = join + f"group by {key} (sum(orders.shipping_cost) as s) order by 1"
    sql = _sql(query, _schema_with_item_key(**marks))
    assert _rows(con, sql) == _PER_ITEM
    # What the plain join gives: nothing was inflated, nothing to protect.
    plain = asql.transpile(query, write="duckdb", fanout_protection=False)[0]
    assert _rows(con, plain) == _PER_ITEM


def test_unique_key_among_other_group_keys(con) -> None:
    sql = _sql(
        _JOIN + "group by orders.customer_id, order_items.item_id "
        "(sum(orders.shipping_cost) as s, count(*) as n) order by 2",
        _schema_with_item_key(primary_key=True),
    )
    assert _rows(con, sql) == [(10, i, s, 1) for i, s in _PER_ITEM]


def test_an_expression_over_the_unique_column_is_not_a_unique_key() -> None:
    with pytest.raises(ASQLCompilationError, match="Fanout.*order_items"):
        _sql(
            _JOIN + "group by order_items.item_id % 2 as odd "
            "(sum(orders.shipping_cost) as s)",
            _schema_with_item_key(primary_key=True),
        )


def _items_keyed_with_returns() -> Schema:
    schema = _fanout_schema_with_returns()
    items = schema.get_table("order_items")
    assert items is not None
    items.add_column(Column(name="item_id", primary_key=True))
    return schema


_WITH_RETURNS = _JOIN + "& returns on orders.order_id = returns.order_id "


def test_another_fanout_beside_the_grouped_one_is_still_protected(con) -> None:
    """One row per item; order 2's two returns must not double its cost."""
    con.sql(
        "create table returns as select * from (values (2, 100), (2, 101)) "
        "t(order_id, return_id)"
    )
    sql = _sql(
        _WITH_RETURNS
        + "group by order_items.item_id (sum(orders.shipping_cost) as s) order by 1",
        _items_keyed_with_returns(),
    )
    assert _rows(con, sql) == [(3, 7), (4, 7), (5, 7)]


def test_another_fanout_that_cannot_be_rewritten_still_raises() -> None:
    with pytest.raises(ASQLCompilationError, match="Fanout.*matching returns row"):
        _sql(
            _WITH_RETURNS + "where returns.return_id > 100 "
            "group by order_items.item_id (sum(orders.shipping_cost) as s)",
            _items_keyed_with_returns(),
        )


def test_undecidable_column_is_not_guessed() -> None:
    with pytest.raises(ASQLCompilationError, match=r"(?s)quantity.*qualif"):
        _sql(
            _JOIN + "group by orders.customer_id (sum(quantity) as q)",
            _schema_without_columns(),
        )


def test_qualified_columns_need_no_column_lists(con) -> None:
    sql = _sql(
        _JOIN + "group by orders.customer_id (sum(orders.shipping_cost) as s, "
        "sum(order_items.quantity) as q)",
        _schema_without_columns(),
    )
    assert _rows(con, sql) == [(10, 12, 10)]


# --- P13: expressions over aggregates, DISTINCT aggregates -------------------


def test_ratio_of_one_side_sum_to_many_side_count(con) -> None:
    sql = _sql(
        _JOIN + "group by orders.customer_id "
        "(sum(orders.shipping_cost) / count(order_items.item_id) as r)"
    )
    assert _rows(con, sql) == [(10, 12 / 5)]


def test_ratio_of_many_side_sum_to_one_side_count(con) -> None:
    sql = _sql(
        _JOIN + "group by orders.customer_id "
        "(sum(order_items.quantity) / count(orders.order_id) as r)"
    )
    assert _rows(con, sql) == [(10, 10 / 2)]


def test_aggregate_in_having_is_protected(con) -> None:
    sql = _sql(
        _JOIN + "group by orders.customer_id (sum(orders.shipping_cost) as s) "
        "having sum(order_items.quantity) > 9"
    )
    assert _rows(con, sql) == [(10, 12)]


def test_sum_distinct_is_not_summed_per_key(con) -> None:
    """SUM(DISTINCT quantity) over customer 10 is 1 + 2 + 3 = 6; summing the
    per-order distinct sums gives 5 + 4 = 9. It cannot be pre-aggregated, and
    the many side's own aggregates are right without a rewrite."""
    sql = _sql(
        _JOIN + "group by orders.customer_id (sum(distinct order_items.quantity) as d, "
        "max(orders.shipping_cost) as m)"
    )
    assert _rows(con, sql) == [(10, 6, 7)]


def test_sum_distinct_beside_an_inflatable_aggregate_raises() -> None:
    with pytest.raises(ASQLCompilationError, match="fanout_protection"):
        _sql(
            _JOIN
            + "group by orders.customer_id (sum(distinct order_items.quantity) as d, "
            "sum(orders.shipping_cost) as s)"
        )


def test_cross_table_aggregate_keeps_its_many_side_columns(con) -> None:
    """An aggregate over both tables is computed per item row; pre-aggregating
    order_items for the other aggregate would take `quantity` away from it."""
    sql = _sql(
        _JOIN + "group by orders.customer_id "
        "(sum(orders.shipping_cost * order_items.quantity) as b, "
        "sum(order_items.quantity) as q)"
    )
    assert _rows(con, sql) == [(10, 5 * 5 + 7 * 5, 10)]


# --- P14: proven fan-out is rewritten or refused, never left to a comment ----


def test_ungrouped_aggregates_are_protected(con) -> None:
    sql = _sql(
        _JOIN + "select sum(orders.shipping_cost) as s, sum(order_items.quantity) as q"
    )
    assert _rows(con, sql) == [(12, 10)]


def test_ungrouped_join_used_as_filter(con) -> None:
    sql = _sql(_JOIN + "select sum(orders.shipping_cost) as s")
    assert _rows(con, sql) == [(12,)]


def test_ungrouped_reverse_join(con) -> None:
    sql = _sql(
        _REVERSE
        + "select sum(orders.shipping_cost) as s, sum(order_items.quantity) as q"
    )
    assert _rows(con, sql) == [(12, 10)]


def test_reverse_join_with_order_by_and_limit(con) -> None:
    sql = _sql(
        _REVERSE + "group by orders.customer_id (sum(orders.shipping_cost) as s) "
        "order by -s limit 5"
    )
    assert _rows(con, sql) == [(10, 12)]


def test_reverse_join_with_having(con) -> None:
    sql = _sql(
        _REVERSE + "group by orders.customer_id (sum(orders.shipping_cost) as s) "
        "having sum(orders.shipping_cost) < 20"
    )
    assert _rows(con, sql) == [(10, 12)]


def test_unrewritable_fanout_raises_with_the_way_out() -> None:
    """A filter on the many side leaves the join multiplying order rows; the
    sum would be 5 * 2 + 7 * 1 = 17 for 12."""
    with pytest.raises(ASQLCompilationError) as error:
        _sql(
            _JOIN + "where order_items.quantity > 1 "
            "group by orders.customer_id (sum(orders.shipping_cost) as s)"
        )
    message = str(error.value)
    assert "SUM(orders.shipping_cost)" in message
    assert "order_items" in message
    assert "SET fanout_protection = false" in message


def test_unrewritable_reverse_fanout_raises() -> None:
    """Two joins are outside the re-aggregation rewrite."""
    with pytest.raises(ASQLCompilationError, match="fanout_protection"):
        _sql(
            _REVERSE + "& customers on orders.customer_id = customers.customer_id "
            "group by customers.state (sum(orders.shipping_cost) as s)"
        )


@pytest.mark.parametrize("join", ["&?", "?&", "?&?"])
def test_outer_joins_to_the_many_side_are_protected(con, join: str) -> None:
    """An outer join multiplies rows like an inner one. `?&` and `?&?` were
    not recognised as fan-out at all."""
    con.sql("insert into order_items values (9, 6, 4)")
    sql = _sql(
        f"from orders {join} order_items on orders.order_id = order_items.order_id "
        "group by orders.customer_id "
        "(sum(orders.shipping_cost) as s, sum(order_items.quantity) as q)"
    )
    expected = con.sql(
        "select o.customer_id, sum(o.shipping_cost), sum(i.q) from orders o "
        f"{ {'&?': 'left', '?&': 'right', '?&?': 'full'}[join] } join "
        "(select order_id, sum(quantity) as q from order_items group by 1) i "
        "on o.order_id = i.order_id group by 1"
    ).fetchall()
    assert sorted(con.sql(sql).fetchall(), key=repr) == sorted(expected, key=repr)


@pytest.mark.parametrize("join", ["&?", "?&", "?&?"])
def test_outer_joins_from_the_many_side_are_protected(con, join: str) -> None:
    con.sql("insert into order_items values (9, 6, 4)")
    sql = _sql(
        f"from order_items {join} orders on order_items.order_id = orders.order_id "
        "group by orders.customer_id "
        "(sum(orders.shipping_cost) as s, sum(order_items.quantity) as q)"
    )
    expected = con.sql(
        "select o.customer_id, sum(o.shipping_cost), sum(i.q) from "
        "(select order_id, sum(quantity) as q from order_items group by 1) i "
        f"{ {'&?': 'left', '?&': 'right', '?&?': 'full'}[join] } join orders o "
        "on o.order_id = i.order_id group by 1"
    ).fetchall()
    assert sorted(con.sql(sql).fetchall(), key=repr) == sorted(expected, key=repr)


def test_fanout_protection_off_keeps_the_joined_row_result(con) -> None:
    sql = _sql(
        "SET fanout_protection = false; " + _JOIN + "where order_items.quantity > 1 "
        "group by orders.customer_id (sum(orders.shipping_cost) as s)"
    )
    assert _rows(con, sql) == [(10, 5 * 2 + 7 * 1)]


def test_duplicate_insensitive_aggregates_do_not_raise(con) -> None:
    sql = _sql(
        _JOIN + "where order_items.quantity > 1 group by orders.customer_id "
        "(max(orders.shipping_cost) as m, count(distinct orders.order_id) as n)"
    )
    assert _rows(con, sql) == [(10, 7, 2)]


def test_filtered_aggregates(con) -> None:
    """A FILTER on the many side makes the aggregate a per-item figure, like
    any aggregate over both tables; a FILTER on the aggregate's own table
    cannot cross the pre-aggregation, and nothing here is inflated without it."""
    sql = _sql(
        _JOIN + "group by orders.customer_id "
        "(sum(orders.shipping_cost) filter (where order_items.quantity > 1) as s, "
        "sum(order_items.quantity) filter (where order_items.quantity > 1) as q)"
    )
    assert _rows(con, sql) == [(10, 5 * 2 + 7 * 1, 2 + 3 + 3)]


def test_filtered_many_side_aggregate_beside_an_inflatable_one_raises() -> None:
    with pytest.raises(ASQLCompilationError, match="fanout_protection"):
        _sql(
            _JOIN + "group by orders.customer_id (sum(orders.shipping_cost) as s, "
            "sum(order_items.quantity) filter (where order_items.quantity > 1) as q)"
        )


def test_aggregate_at_the_many_side_grain_does_not_raise(con) -> None:
    """Grouping by an item column with only item aggregates has nothing to
    inflate."""
    sql = _sql(
        _JOIN + "group by order_items.item_id (sum(order_items.quantity) as q) "
        "order by order_items.item_id"
    )
    assert _rows(con, sql) == [(1, 2), (2, 3), (3, 3), (4, 1), (5, 1)]


# C8 ---------------------------------------------------------------------------
def _chain_schema() -> Schema:
    schema = Schema()
    orders = Table(name="orders")
    orders.add_column(Column(name="order_id", primary_key=True))
    schema.add_table(orders)
    items = Table(name="order_items")
    for name in ("order_id", "product_id", "quantity"):
        items.add_column(Column(name=name))
    schema.add_table(items)
    products = Table(name="products")
    products.add_column(Column(name="id", primary_key=True))
    products.add_column(Column(name="name"))
    schema.add_table(products)
    schema.add_relationship(
        Relationship(
            from_table="order_items",
            from_column="order_id",
            to_table="orders",
            to_column="order_id",
            source="explicit",
        )
    )
    schema.add_relationship(
        Relationship(
            from_table="order_items",
            from_column="product_id",
            to_table="products",
            to_column="id",
            source="explicit",
        )
    )
    return schema


def test_fanout_keeps_columns_a_later_join_needs() -> None:
    con = duckdb.connect()
    con.sql("create table orders as select * from (values (1), (2)) t(order_id)")
    con.sql(
        "create table products as select * from (values (10, 'a'), (11, 'b')) t(id, name)"
    )
    con.sql(
        "create table order_items as select * from (values (1, 10, 2), (1, 11, 1), (2, 10, 3)) "
        "t(order_id, product_id, quantity)"
    )
    sql = asql.transpile(
        "from orders join order_items on orders.order_id = order_items.order_id "
        "join products on order_items.product_id = products.id "
        "group by products.name (sum(order_items.quantity) as qty)",
        write="duckdb",
        schema=_chain_schema(),
    )[0]
    assert sorted(con.sql(sql).fetchall()) == [("a", 5), ("b", 1)]
