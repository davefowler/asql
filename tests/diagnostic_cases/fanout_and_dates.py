"""Fan-out and relative dates."""

from __future__ import annotations

from asql.schema import Column, Relationship, Schema, Table


def fanout_schema() -> Schema:
    """orders 1:N order_items, on order_id."""
    schema = Schema()
    for name, columns in (
        ("orders", ("order_id", "customer_id", "shipping_cost")),
        ("order_items", ("order_id", "item_id", "quantity")),
    ):
        schema.add_table(Table(name=name, columns={c: Column(name=c) for c in columns}))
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


_JOIN = "from orders & order_items on orders.order_id = order_items.order_id "

CASES: dict[str, dict[str, object]] = {
    "ERR-DATEDIFF-TWO-UNITS": {"sql": "from t select datediff(day, a, quarter) as n"},
    "ERR-DATEDIFF-NO-UNIT": {"sql": "from t select datediff(a, b, c) as n"},
    "WARN-RELATIVE-DATE-TYPE-UNKNOWN": {
        "sql": "from orders where created_at >= 7 days ago",
        "write": "bigquery",
    },
    "ERR-QUARTERS-NOT-WHOLE-MONTHS": {
        "sql": "from orders where created_at >= 1.5 quarters ago",
    },
    "WARN-FANOUT-COUNT-STAR": {
        "sql": _JOIN
        + "group by orders.customer_id (sum(orders.shipping_cost) as s, # as n)",
        "schema": fanout_schema(),
    },
    "ERR-FANOUT-UNPROTECTED": {
        "sql": _JOIN + "where order_items.quantity > 1 "
        "group by orders.customer_id (sum(orders.shipping_cost) as s)",
        "schema": fanout_schema(),
    },
}
