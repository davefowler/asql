"""Fan-out: columns whose table decides which aggregates a join inflates."""

from __future__ import annotations

from .fanout_and_dates import fanout_schema

CASES: dict[str, dict[str, object]] = {
    # The schema lists `order_id` for both tables, and the join repeats
    # orders rows, so whether SUM(order_id) is inflated is undecided. (A
    # column it lists for neither is ERR-UNKNOWN-COLUMN.)
    "ERR-FANOUT-COLUMN-UNDECIDED": {
        "sql": "from orders & order_items on orders.order_id = order_items.order_id "
        "group by orders.customer_id (sum(order_id) as s)",
        "schema": fanout_schema(),
    },
}
