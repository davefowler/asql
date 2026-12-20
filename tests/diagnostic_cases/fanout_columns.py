"""Fan-out: columns whose table decides which aggregates a join inflates."""

from __future__ import annotations

from .fanout_and_dates import fanout_schema

CASES: dict[str, dict[str, object]] = {
    # The schema lists `amount` for neither table, and the join repeats
    # orders rows, so whether SUM(amount) is inflated is undecided.
    "ERR-FANOUT-COLUMN-UNDECIDED": {
        "sql": "from orders & order_items on orders.order_id = order_items.order_id "
        "group by orders.customer_id (sum(amount) as s)",
        "schema": fanout_schema(),
    },
}
