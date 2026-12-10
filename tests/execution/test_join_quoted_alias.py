"""A join condition ASQL infers names each table by the identifier the
query gave it: `users as \\`Buyer\\`` is `"Buyer"` in the condition too.
Written bare, PostgreSQL reads `Buyer.id` as `buyer.id`, a table the query
does not have. Run on DuckDB and, with a server, on PostgreSQL.
"""

from __future__ import annotations

import typing as t

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.testing.executors import EXECUTORS, get_available_executors

QUERIES = {
    "a role": (
        "from orders & users as `Buyer` select orders.id as o, `Buyer`.id as b",
        "SELECT orders.id, u.id FROM orders JOIN users AS u ON orders.buyer_id = u.id",
    ),
    "a role, the key written": (
        "from orders & users as `Buyer` on buyer_id "
        "select orders.id as o, `Buyer`.id as b",
        "SELECT orders.id, u.id FROM orders JOIN users AS u ON orders.buyer_id = u.id",
    ),
    "the earlier table": (
        "from orders as `My Orders` & users select `My Orders`.id as o, users.id as b",
        "SELECT o.id, users.id FROM orders AS o JOIN users ON o.user_id = users.id",
    ),
    "a table joined to itself": (
        "from users as `Staff` & users as `Manager` "
        "select `Staff`.id as o, `Manager`.id as b",
        "SELECT s.id, m.id FROM users AS s JOIN users AS m ON s.manager_id = m.id",
    ),
}
TABLES: dict[str, tuple[dict[str, str], list[tuple[int, ...]]]] = {
    "orders": (
        {"id": "INTEGER", "user_id": "INTEGER", "buyer_id": "INTEGER"},
        [(1, 1, 2), (2, 2, 3), (3, 3, 1), (4, 1, 1)],
    ),
    "users": (
        {"id": "INTEGER", "manager_id": "INTEGER"},
        [(1, 2), (2, 3), (3, 3)],
    ),
}


@pytest.fixture(scope="module", params=["duckdb", "postgres"])
def database(request: pytest.FixtureRequest) -> t.Iterator[t.Any]:
    if request.param not in get_available_executors():
        pytest.skip("no PostgreSQL server (ASQL_TEST_POSTGRES_URL)")
    executor = EXECUTORS[request.param]()
    executor.setup()
    for name, (columns, rows) in TABLES.items():
        executor.create_table(name, columns, rows)
    yield request.param, executor
    executor.teardown()


@pytest.mark.parametrize("name", QUERIES)
def test_the_condition_names_the_table_as_the_query_does(
    database: tuple[str, t.Any], name: str
) -> None:
    dialect, executor = database
    query, by_hand = QUERIES[name]
    (sql,) = asql.transpile(query, write=dialect, infer_join_keys=True)
    _, rows = executor.execute_and_fetch_columns(sql)
    _, expected = executor.execute_and_fetch_columns(by_hand)
    assert sorted(rows) == sorted(expected)
    assert rows


@pytest.mark.parametrize("name", QUERIES)
@pytest.mark.parametrize("target", ["postgres", "duckdb", "snowflake", "oracle"])
def test_every_name_of_a_table_is_the_same_identifier(name: str, target: str) -> None:
    """In the FROM clause, in the condition and in the SELECT list."""
    (sql,) = asql.transpile(QUERIES[name][0], write=target, infer_join_keys=True)
    tree = sqlglot.parse_one(sql, read=target)
    given = {
        alias.name.lower(): (alias.name, bool(alias.args.get("quoted")))
        for alias in (
            table.args["alias"].this
            for table in tree.find_all(exp.Table)
            if table.args.get("alias")
        )
    }
    assert given
    seen = 0
    for column in tree.find_all(exp.Column):
        qualifier = column.args.get("table")
        if qualifier is not None and qualifier.name.lower() in given:
            seen += 1
            assert (qualifier.name, bool(qualifier.args.get("quoted"))) == given[
                qualifier.name.lower()
            ], sql
    assert seen >= 2
