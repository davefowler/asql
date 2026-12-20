"""What a target dialect cannot express."""

from __future__ import annotations

CASES: dict[str, dict[str, object]] = {
    # A dialect no table of ASQL's says how to write the construct for.
    "ERR-TARGET-NOT-COVERED": {
        "sql": "from orders select week of year created_at as w",
        "write": "teradata",
    },
    # `max` on MySQL names each argument twice, so that a NULL is ignored.
    "ERR-TARGET-EVALUATES-TWICE": {
        "sql": "from orders select max(random(), discount) as d",
        "write": "mysql",
    },
    "ERR-TARGET-NESTED-DIFFERENCES": {
        "sql": (
            "from orders select datediff(datediff(datediff(a, b, month), c, "
            "month), d, month) as m"
        ),
        "write": "sqlite",
    },
    "ERR-TARGET-NO-TIME-ZONES": {
        "sql": "from orders select created_at::UTC as utc",
        "write": "sqlite",
    },
    # sqlglot's generator, not an ASQL pass, refuses this one.
    "ERR-TARGET-UNSUPPORTED": {
        "sql": "from orders sample 10%",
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
