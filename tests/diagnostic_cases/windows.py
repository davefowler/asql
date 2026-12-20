"""Window functions: their ordering, their size, and `over`."""

from __future__ import annotations

CASES: dict[str, dict[str, object]] = {
    "ERR-WINDOW-SPEC-CLASH": {
        "sql": "from t select sum(x) over (partition by a) over b as s",
    },
    "ERR-WINDOW-NEEDS-ORDER": {
        "sql": "from sales select day, running_sum(amount) as total",
    },
    "ERR-WINDOW-ORDER-COLUMN-DROPPED": {
        "sql": (
            "from (from sales order by day select region, amount) "
            "select region, running_sum(amount) as total"
        ),
    },
    "ERR-WINDOW-ORDERED-BY-ITSELF": {
        "sql": "from sales select day, running_sum(amount) as total order by total",
    },
    "ERR-ORDER-POSITION-OUT-OF-RANGE": {
        "sql": "from sales select day, running_sum(amount) as total order by 3",
    },
    "ERR-ORDER-POSITION-AFTER-STAR": {
        "sql": "from sales select *, running_sum(amount) as total order by 1",
    },
    "ERR-ROLLING-WINDOW-SIZE": {
        "sql": "from sales select rolling_sum(amount, n) as total order by day",
    },
}
