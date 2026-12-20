"""Joins: finding the condition, and where a join may stand."""

from __future__ import annotations

from asql.schema import Column, Relationship, Schema, Table


def _schema(
    tables: dict[str, tuple[str, ...]], *relationships: tuple[str, str, str, str]
) -> Schema:
    schema = Schema()
    for name, columns in tables.items():
        schema.add_table(Table(name=name, columns={c: Column(name=c) for c in columns}))
    for from_table, from_column, to_table, to_column in relationships:
        schema.add_relationship(
            Relationship(
                from_table=from_table,
                from_column=from_column,
                to_table=to_table,
                to_column=to_column,
                source="explicit",
            )
        )
    return schema


CASES: dict[str, dict[str, object]] = {
    "ERR-JOIN-SUBQUERY-NEEDS-ON": {
        "sql": "from orders & (from users where active) as u",
    },
    "ERR-JOIN-SOURCE-NEEDS-ALIAS": {
        "sql": "from (from orders where total > 0) & users",
    },
    # notes references both orders and users; neither is the previous table.
    "ERR-JOIN-AMBIGUOUS-LEFT": {
        "sql": "from orders & users & tags on tags.id = orders.tag_id & notes",
        "schema": _schema(
            {
                "orders": ("id", "user_id", "tag_id"),
                "users": ("id",),
                "tags": ("id",),
                "notes": ("id", "order_id", "user_id"),
            },
            ("orders", "user_id", "users", "id"),
            ("notes", "order_id", "orders", "id"),
            ("notes", "user_id", "users", "id"),
        ),
    },
    "ERR-JOIN-KEY-NOT-FOUND": {
        "sql": "from orders & users on buyer_ref",
    },
    "ERR-JOIN-NO-RELATIONSHIP": {
        "sql": "from orders & users",
    },
    "ERR-JOIN-AMBIGUOUS-RELATIONSHIP": {
        "sql": "from orders & users",
        "schema": _schema(
            {"orders": ("id", "buyer_id", "seller_id"), "users": ("id",)},
            ("orders", "buyer_id", "users", "id"),
            ("orders", "seller_id", "users", "id"),
        ),
    },
    "ERR-JOIN-OUTER-AFTER-WHERE": {
        "sql": "from orders & users on orders.user_id = users.id "
        "where orders.total > 0 "
        "?& refunds on refunds.order_id = orders.id",
    },
    "ERR-STAR-COLUMN-NEEDS-TABLE": {
        "sql": "from orders & users on orders.user_id = users.id except password_hash",
    },
}
