"""What was once read as something else and emitted."""

from __future__ import annotations

CASES: dict[str, dict[str, object]] = {
    "ERR-PICK-OUTSIDE-GROUP": {"sql": "from orders select arg_max(id, amount) as top"},
    "ERR-NOT-A-QUERY": {"sql": "month(created_at)"},
    "ERR-NOT-IMPLEMENTED": {"sql": "from orders pivot sum(amount) by status"},
    "ERR-COMPARISON-CHAIN": {"sql": "from orders where amount > 1 & id > 1"},
    "ERR-GROUP-KEY-OR-CALL": {"sql": "from orders group by region (median_of(amount))"},
    "ERR-STASH-NAME-TAKEN": {"sql": "from orders stash as s where id > 1 stash as s"},
}
