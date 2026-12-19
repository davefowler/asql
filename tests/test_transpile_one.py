"""`asql.transpile_one`: one statement in, one string out."""

from __future__ import annotations

import pytest

import asql
from asql.errors import ASQLSyntaxError
from tests.conftest import run, same_sql


def test_one_statement_is_returned_as_a_string() -> None:
    sql = asql.transpile_one("from a where x > 1", write="postgres")
    assert same_sql(sql, "SELECT * FROM a WHERE x > 1", "postgres")
    assert asql.transpile_one("select 1 as x", read="duckdb") == "SELECT 1 AS x"


@pytest.mark.parametrize("query", ["from a; from b", "from a; from b; from c"])
def test_several_statements_are_refused(query: str) -> None:
    count = query.count("from")
    with pytest.raises(ValueError, match=f"Expected 1 statement, got {count}"):
        asql.transpile_one(query)


def test_settings_and_schema_reach_the_compiler() -> None:
    schema = {"tables": {"users": {"columns": ["id", "secret"]}}}
    sql = asql.transpile_one(
        "from users except secret", write="postgres", schema=schema
    )
    assert same_sql(sql, "SELECT users.id AS id FROM users", "postgres")

    # 2024-01-03 is a Wednesday.
    setup = "create table t as select date '2024-01-03' as d"
    query = "from t select week(d)::date::text as w"
    assert run(asql.transpile_one(query), setup) == [("2024-01-01",)]
    assert run(asql.transpile_one(query, week_start="sunday"), setup) == [
        ("2023-12-31",)
    ]


def test_an_empty_query_is_refused_by_the_compiler_not_counted() -> None:
    with pytest.raises(ASQLSyntaxError, match="ERR-EMPTY-QUERY"):
        asql.transpile_one("")


def test_pretty_reaches_the_writer() -> None:
    query = "from a where x > 1 select x, y"
    flat = asql.transpile_one(query)
    pretty = asql.transpile_one(query, pretty=True)
    assert "\n" not in flat
    assert pretty == asql.transpile(query, pretty=True)[0]
    assert pretty.count("\n") >= 3
    assert same_sql(flat, pretty)
