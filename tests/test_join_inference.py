"""Tests for shared join inference logic."""

from __future__ import annotations

import typing as t

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.errors import ASQLResolutionError
from asql.schema import Column, Relationship, Schema, Table
from asql.stdlib.rewrites.join_inference import JoinCondition, resolve_join_condition


class TestResolveJoinCondition:
    """Test the unified join condition resolution."""

    def test_explicit_relationship_takes_precedence(self) -> None:
        """Explicit relationships should be used first."""
        schema = Schema()
        schema.add_table(Table.from_column_list("orders", ["id", "customer_id"]))
        schema.add_table(Table.from_column_list("customers", ["id", "name"]))
        schema.add_relationship(
            Relationship(
                from_table="orders",
                from_column="customer_id",
                to_table="customers",
                to_column="id",
                source="explicit",
            )
        )

        condition = resolve_join_condition("orders", "customers", schema)

        assert condition is not None
        assert condition.source == "explicit"
        assert condition.left_column == "customer_id"
        assert condition.right_column == "id"

    def test_inferred_relationship_used_when_no_explicit(self) -> None:
        """Inferred relationships should be used when no explicit exists."""
        schema = Schema()
        schema.add_table(Table.from_column_list("orders", ["id", "user_id"]))
        schema.add_table(Table.from_column_list("users", ["id", "name"]))
        schema.infer_relationships()

        condition = resolve_join_condition("orders", "users", schema)

        assert condition is not None
        assert condition.source == "inferred"
        assert condition.left_column == "user_id"
        assert condition.right_column == "id"

    def test_hint_column_with_schema(self) -> None:
        """Hint column should help resolve when schema available."""
        schema = Schema()
        users = Table(name="users")
        users.add_column(Column(name="user_id", primary_key=True))
        users.add_column(Column(name="name"))
        schema.add_table(users)

        orders = Table(name="orders")
        orders.add_column(Column(name="id", primary_key=True))
        orders.add_column(Column(name="user_id"))
        schema.add_table(orders)

        condition = resolve_join_condition(
            "orders", "users", schema, hint_column="user_id"
        )

        assert condition is not None
        # user_id IS the PK of users, so should be detected
        assert condition.left_column == "user_id"
        assert condition.right_column == "user_id"

    def test_convention_fallback_without_schema(self) -> None:
        """Without schema, should use convention-based guessing."""
        condition = resolve_join_condition("orders", "users", schema=None)

        assert condition is not None
        assert condition.source == "convention"
        assert condition.left_column == "user_id"  # {singular}_id convention
        assert condition.right_column == "id"

    def test_convention_fallback_with_hint(self) -> None:
        """With hint but no schema, should use hint on left, 'id' on right."""
        condition = resolve_join_condition(
            "orders", "customers", schema=None, hint_column="customer_id"
        )

        assert condition is not None
        assert condition.source == "convention"
        assert condition.left_column == "customer_id"
        assert condition.right_column == "id"

    def test_singularization_variations(self) -> None:
        """Test various table name singularization."""
        # Regular plural
        condition = resolve_join_condition("orders", "users", schema=None)
        assert condition is not None, "Expected join condition for orders/users"
        assert condition.left_column == "user_id"

        # -ies → -y
        condition = resolve_join_condition("orders", "categories", schema=None)
        assert condition is not None, "Expected join condition for orders/categories"
        assert condition.left_column == "category_id"

        # -es ending
        condition = resolve_join_condition("orders", "boxes", schema=None)
        assert condition is not None, "Expected join condition for orders/boxes"
        assert condition.left_column == "box_id"

    def test_as_sql(self) -> None:
        """Test the as_sql helper method."""
        condition = JoinCondition(
            left_table="orders",
            left_column="user_id",
            right_table="users",
            right_column="id",
            source="explicit",
        )

        assert condition.as_sql() == "orders.user_id = users.id"


class TestJoinConditionDataclass:
    """Test the JoinCondition dataclass."""

    def test_attributes(self) -> None:
        """Test that all attributes are accessible."""
        condition = JoinCondition(
            left_table="a",
            left_column="b_id",
            right_table="b",
            right_column="id",
            source="inferred",
        )

        assert condition.left_table == "a"
        assert condition.left_column == "b_id"
        assert condition.right_table == "b"
        assert condition.right_column == "id"
        assert condition.source == "inferred"


def test_identical_explicit_relationships_are_not_ambiguous() -> None:
    from asql.schema import Relationship, Schema, Table
    from asql.transpile import transpile

    schema = Schema()
    schema.add_table(Table.from_column_list("orders", ["id", "customer_id"]))
    schema.add_table(Table.from_column_list("customers", ["id", "name"]))
    for _ in range(2):  # a dbt manifest yields one from the ref and one from the test
        schema.add_relationship(
            Relationship(
                from_table="orders",
                from_column="customer_id",
                to_table="customers",
                to_column="id",
                alias="customer",
                source="explicit",
            )
        )
    sql = transpile("from orders & customers", schema=schema)[0]
    assert "ON orders.customer_id = customers.id" in sql


SCHEMA: dict[str, t.Any] = {
    "tables": {
        "orders": {"columns": ["id", "user_id", "product_id", "amount", "created_at"]},
        "users": {"columns": ["id", "name", "country_id", "signup_date"]},
        "products": {"columns": ["id", "title"]},
        "countries": {"columns": ["id", "name"]},
    },
    "relationships": [
        {"from_table": "orders", "from_column": "user_id", "to_table": "users"},
        {"from_table": "orders", "from_column": "product_id", "to_table": "products"},
        {"from_table": "users", "from_column": "country_id", "to_table": "countries"},
    ],
}


COLUMNS_ONLY: dict[str, t.Any] = {"tables": SCHEMA["tables"]}


def compile_one(query: str, write: str = "duckdb", **settings: t.Any) -> str:
    (sql,) = asql.transpile(query, write=write, **settings)
    return sql


def join_conditions(sql: str) -> list[str]:
    tree = sqlglot.parse_one(sql, dialect="duckdb")
    return [join.args["on"].sql() for join in tree.find_all(exp.Join)]


class TestJoinChainLeftTable:
    """P15: a join attaches to the table in the chain that has the key."""

    def test_fk_shorthand_uses_the_table_that_has_the_column(self) -> None:
        sql = compile_one(
            "from orders & users on user_id & products on product_id",
            schema=COLUMNS_ONLY,
        )
        assert join_conditions(sql) == [
            "orders.user_id = users.id",
            "orders.product_id = products.id",
        ]

    def test_fk_shorthand_prefers_the_previous_table_when_it_has_the_key(self) -> None:
        sql = compile_one(
            "from orders & users on user_id & countries on country_id",
            schema=COLUMNS_ONLY,
        )
        assert join_conditions(sql) == [
            "orders.user_id = users.id",
            "users.country_id = countries.id",
        ]

    def test_fk_shorthand_follows_relationships_to_an_earlier_table(self) -> None:
        sql = compile_one(
            "from orders & users on user_id & products on product_id", schema=SCHEMA
        )
        assert join_conditions(sql)[1] == "orders.product_id = products.id"

    def test_missing_on_follows_relationships_to_an_earlier_table(self) -> None:
        sql = compile_one("from orders & users & products", schema=SCHEMA)
        assert join_conditions(sql) == [
            "orders.user_id = users.id",
            "orders.product_id = products.id",
        ]

    def test_convention_does_not_pick_a_column_the_schema_lacks(self) -> None:
        """`infer_join_keys` guessed `users.product_id` although the schema
        lists the columns of `users`."""
        sql = compile_one(
            "from orders & users on user_id & products",
            schema=COLUMNS_ONLY,
            infer_join_keys=True,
        )
        assert join_conditions(sql)[1] == "orders.product_id = products.id"

    def test_no_table_in_the_chain_has_the_key(self) -> None:
        with pytest.raises(ASQLResolutionError, match="on warehouse_id"):
            compile_one(
                "from orders & users on user_id & products on warehouse_id",
                schema=COLUMNS_ONLY,
            )

    def test_two_earlier_tables_qualify(self) -> None:
        schema = {
            "tables": {
                "orders": {"columns": ["id", "region_id", "user_id"]},
                "users": {"columns": ["id", "region_id"]},
                "notes": {"columns": ["id", "user_id"]},
                "regions": {"columns": ["id"]},
            },
            "relationships": [
                {"from_table": "orders", "from_column": "user_id", "to_table": "users"},
                {"from_table": "notes", "from_column": "user_id", "to_table": "users"},
                {
                    "from_table": "orders",
                    "from_column": "region_id",
                    "to_table": "regions",
                },
                {
                    "from_table": "users",
                    "from_column": "region_id",
                    "to_table": "regions",
                },
            ],
        }
        with pytest.raises(ASQLResolutionError, match="which table 'regions'"):
            compile_one("from orders & users & notes & regions", schema=schema)


class TestJoinInferenceWithAliases:
    """P16: the schema is consulted by table name, the condition uses aliases."""

    def test_missing_on(self) -> None:
        sql = compile_one("from orders as o & users as u", schema=SCHEMA)
        assert join_conditions(sql) == ["o.user_id = u.id"]

    def test_fk_shorthand(self) -> None:
        sql = compile_one("from orders as o & users as u on user_id", schema=SCHEMA)
        assert join_conditions(sql) == ["o.user_id = u.id"]

    def test_fk_shorthand_from_columns(self) -> None:
        sql = compile_one(
            "from users as u & orders as o on user_id", schema=COLUMNS_ONLY
        )
        assert join_conditions(sql) == ["o.user_id = u.id"]

    def test_one_side_aliased_in_a_chain(self) -> None:
        sql = compile_one("from orders as o & users & products as p", schema=SCHEMA)
        assert join_conditions(sql) == [
            "o.user_id = users.id",
            "o.product_id = p.id",
        ]

    def test_convention_uses_the_table_name(self) -> None:
        """It guessed `o.u_id` from the alias."""
        sql = compile_one("from orders as o & users as u", infer_join_keys=True)
        assert join_conditions(sql) == ["o.user_id = u.id"]

    def test_self_join_needs_a_condition(self) -> None:
        schema = {
            "tables": {"employees": {"columns": ["id", "manager_id"]}},
            "relationships": [
                {
                    "from_table": "employees",
                    "from_column": "manager_id",
                    "to_table": "employees",
                }
            ],
        }
        with pytest.raises(ASQLResolutionError, match="Cannot infer how to join"):
            compile_one("from employees as e & employees as m", schema=schema)
