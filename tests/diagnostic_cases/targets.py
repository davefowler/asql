"""What a target dialect cannot express."""

from __future__ import annotations

CASES: dict[str, dict[str, object]] = {
    "ERR-TARGET-DATEDIFF-REPEATS-OPERAND": {
        "sql": "from t select datediff(e + random(), s, month) as n",
        "write": "duckdb",
    },
    "ERR-TARGET-DATEDIFF-TOO-DEEP": {
        "sql": (
            "from t select datediff(e, datediff(e, datediff(e, s, year) > 1 "
            "? s : f, month) > 1 ? s : f, month) as n"
        ),
        "write": "duckdb",
    },
    # sqlglot's generator, not an ASQL pass, refuses this one.
    "ERR-TARGET-UNSUPPORTED": {
        "sql": "from orders select [1, 2] as xs",
        "write": "mysql",
    },
    "ERR-TARGET-NO-FILL": {
        "sql": "from prices order by day select day, fill_forward(price) as p",
        "write": "postgres",
    },
    "ERR-TARGET-NO-EXPLODE": {
        "sql": "from posts explode tags as tag",
        "write": "sqlite",
    },
    "ERR-TARGET-UNPIVOT-NEEDS-COLUMNS": {
        "sql": "from sales unpivot jan, feb into month, value",
        "write": "postgres",
    },
    "ERR-UNPIVOT-NAME-TAKEN": {
        "sql": "from sales unpivot jan, feb into month, value",
        "schema": {"tables": {"sales": {"columns": ["id", "jan", "feb", "value"]}}},
    },
    "ERR-RENAME-NAME-TAKEN": {
        "sql": "from users rename id as user_id",
        "schema": {"tables": {"users": {"columns": ["id", "user_id"]}}},
    },
    # Two of its refusals that ASQL says more about.
    "ERR-TARGET-NO-PIVOT": {
        "sql": "from sales pivot sum(amount) by region values ('east', 'west')",
        "write": "postgres",
    },
    "ERR-TARGET-INTERVAL-NEEDS-TYPE": {
        "sql": "from orders select order_date + 7 days as due",
        "write": "sqlite",
    },
    "ERR-TARGET-REGEXP-FLAGS": {
        "sql": "from users select regexp_replace(name, 'a', 'b', 'i') as n",
        "write": "snowflake",
    },
    "ERR-TARGET-NO-DATE-SPINE": {
        "sql": "from orders spine by month(created_at) (count(*) as n)",
        "write": "mysql",
    },
    "ERR-TARGET-NO-COMPREHENSION": {
        "sql": "from orders select [x * 2 for x in amounts] as doubled",
        "write": "mysql",
    },
    "ERR-TARGET-NO-ARG-MAX": {
        "sql": "from orders group by user_id (first(status order by created_at) as s)",
        "write": "mysql",
    },
    "ERR-TARGET-STAR-NEEDS-SCHEMA": {
        "sql": "from orders except password_hash",
        "write": "postgres",
    },
    "ERR-TARGET-STAR-DUPLICATE-COLUMN": {
        "sql": (
            "from (from orders select id, customer_id) as o "
            "& (from customers select id) as c on o.customer_id = c.id "
            "per o.customer_id first by o.id"
        ),
        "write": "postgres",
    },
    "ERR-TARGET-STAR-COLUMN-CASE": {
        "sql": "from ev per user_id first by -id where `date` is not null",
        "write": "oracle",
        "schema": {"tables": {"ev": {"columns": ["id", "user_id", "date"]}}},
    },
    "ERR-TARGET-NO-TRY-CAST": {
        "sql": "from orders select try_cast(note as integer) as n",
        "write": "postgres",
    },
    "ERR-TARGET-ORDER-KEY-NEEDS-SCHEMA": {
        "sql": (
            "from orders & customers on orders.customer_id = customers.id "
            "order by customers.name limit 10 where amount > 5"
        ),
        "write": "postgres",
    },
    "ERR-TARGET-DISTINCT-ON-ORDER": {
        "sql": (
            "from orders & customers on orders.customer_id = customers.id "
            "order by orders.id desc distinct on (customer_id)"
        ),
        "write": "postgres",
    },
    "ERR-TARGET-CALENDAR-INTERVAL-TYPE-UNKNOWN": {
        "sql": "from orders select created_at + 1 month as due",
        "write": "bigquery",
    },
}
