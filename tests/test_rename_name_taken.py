"""`rename a as b` where the rows already have a `b`.

The result would have two columns named `b`. On DuckDB that compiled to SQL
returning both; on PostgreSQL the step after it could not list the columns
and the error blamed "EXCEPT in the SELECT projection". Where ASQL knows the
columns it refuses the rename itself, on every target, and says what to
write.
"""

from __future__ import annotations

import pytest
import sqlglot

import asql
from asql.errors import ASQLCompilationError

SCHEMA = {
    "tables": {
        "users": {"columns": ["id", "user_id", "name", "password_hash", "email"]},
        "departments": {"columns": ["id", "name", "password_hash"]},
    }
}
TARGETS = ["duckdb", "postgres", "mysql", "sqlite", "bigquery", "snowflake"]
CHAIN = "except password_hash rename id as user_id replace name with upper(name)"


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize(
    "query",
    [
        f"from users {CHAIN}",
        "from users rename id as user_id",
        "from users rename id as USER_ID",
        "from users rename name as n, id as email",
        "from users rename id as name replace name with upper(name)",
        "from users where id > 1 rename id as user_id select *",
        # The columns of a step that names them need no schema.
        "from departments select id, name as user_id rename id as user_id",
    ],
)
def test_a_rename_onto_an_existing_column_is_refused(target: str, query: str) -> None:
    with pytest.raises(ASQLCompilationError) as refused:
        asql.transpile(query, write=target, schema=SCHEMA)
    diagnostic = refused.value.diagnostic
    assert diagnostic is not None
    assert diagnostic.code == "ERR-RENAME-NAME-TAKEN"
    assert "EXCEPT in the SELECT projection" not in str(refused.value)
    assert "two columns named" in diagnostic.message


@pytest.mark.parametrize("target", TARGETS)
def test_the_fix_compiles_and_returns_one_column_of_the_name(target: str) -> None:
    with pytest.raises(ASQLCompilationError) as refused:
        asql.transpile(f"from users {CHAIN}", write=target, schema=SCHEMA)
    assert "`except user_id rename id as user_id`" in refused.value.diagnostic.fix
    (sql,) = asql.transpile(
        "from users except user_id rename id as user_id", write=target, schema=SCHEMA
    )
    sqlglot.parse_one(sql, read=target)


def test_the_fix_returns_the_renamed_column_only() -> None:
    import duckdb

    con = duckdb.connect()
    con.execute(
        "create table users as select 1 as id, 9 as user_id, 'a' as name, "
        "'h' as password_hash, 'e' as email"
    )
    (sql,) = asql.transpile(
        "from users except user_id rename id as user_id", schema=SCHEMA
    )
    result = con.execute(sql)
    assert sorted(column[0] for column in result.description) == [
        "email",
        "name",
        "password_hash",
        "user_id",
    ]
    assert 1 in result.fetchone()


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize(
    "query",
    [
        f"from departments {CHAIN}",
        "from users rename id as uid",
        # The name is free once the other column is gone or renamed away.
        "from users except user_id rename id as user_id",
        "from users rename user_id as old_id, id as user_id",
        "from users replace name with upper(name) rename id as uid",
    ],
)
def test_a_rename_to_a_free_name_compiles(target: str, query: str) -> None:
    (sql,) = asql.transpile(query, write=target, schema=SCHEMA)
    sqlglot.parse_one(sql, read=target)


@pytest.mark.parametrize("target", ["duckdb", "bigquery", "snowflake"])
def test_without_a_schema_the_columns_are_not_known(target: str) -> None:
    assert asql.transpile("from users rename id as user_id", write=target)
