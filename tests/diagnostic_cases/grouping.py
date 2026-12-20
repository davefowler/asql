"""Grouping: `spine`, `group by` on a pivot, and keys a `select` leaves out."""

from __future__ import annotations

_PIVOT = "from orders pivot sum(amount) by status values ('a', 'b') "

CASES: dict[str, dict[str, object]] = {
    "WARN-GROUP-KEY-NOT-SELECTED": {
        "sql": "from users group by country select count(*) as n",
    },
    "ERR-SPINE-UNITS-DO-NOT-NEST": {
        "sql": "from orders spine by month(created_at), week(created_at) (# as n)",
    },
    "ERR-SPINE-UNIT": {
        "sql": "from orders group by spine(minute(created_at)) (# as n)",
    },
    "ERR-SPINE-WITH-ROLLUP": {
        "sql": "select spine(month(created_at)) as m, region, count(*) as n "
        "from orders group by spine(month(created_at)), rollup (region)",
    },
    "ERR-SPINE-OUTSIDE-GROUP-BY": {
        "sql": "from orders select spine(month(created_at)) as m",
    },
    "ERR-SPINE-NO-SOURCE": {
        "sql": "select spine(month(d)) as m, count(*) as n group by spine(month(d))",
    },
    "ERR-PIVOT-GROUP-KEY-NOT-COLUMN": {
        "sql": _PIVOT + "group by lower(region)",
    },
    "ERR-PIVOT-GROUP-WITH-AGGREGATES": {
        "sql": _PIVOT + "group by region (# as n)",
    },
    "ERR-SHORTHAND-OUTSIDE-GROUP": {
        "sql": "from orders select sum_amount",
        "schema": {"tables": {"orders": {"columns": ["id", "amount"]}}},
    },
}
