"""Regression tests for the join, spine, shorthand and comprehension findings
of the 2026-11-30 audit (P7, P15, P16, P19, P22, P23)."""

from __future__ import annotations

import typing as t

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.errors import ASQLResolutionError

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


def same_sql(actual: str, expected: str, dialect: str = "duckdb") -> bool:
    return sqlglot.parse_one(actual, dialect=dialect) == sqlglot.parse_one(
        expected, dialect=dialect
    )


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
