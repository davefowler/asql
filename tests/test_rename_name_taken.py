"""Two renames of one `rename` step to the same name.

`rename a as c, b as c` returns two columns named `c` whatever the rows
hold, so the step refuses it with no schema. Whether a new name is one a
column the step keeps already has is not checked: the step does not look up
the columns of its rows.
"""

from __future__ import annotations

import pytest
import sqlglot

import asql
from asql.errors import ASQLCompilationError

SCHEMA = {"tables": {"users": {"columns": ["id", "user_id", "name", "email"]}}}
TARGETS = ["duckdb", "postgres", "mysql", "sqlite", "bigquery", "snowflake"]


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("schema", [None, SCHEMA])
@pytest.mark.parametrize(
    "query",
    [
        "from users rename id as a, name as a",
        "from users rename id as a, email as b, name as a",
    ],
)
def test_two_renames_to_one_name_are_refused_without_a_schema(
    target: str, schema: dict[str, object] | None, query: str
) -> None:
    with pytest.raises(ASQLCompilationError) as refused:
        asql.transpile(query, write=target, schema=schema)
    diagnostic = refused.value.diagnostic
    assert diagnostic is not None and diagnostic.code == "ERR-RENAME-NAME-TAKEN"
    assert "two columns named `a`" in diagnostic.message
    assert "`rename name as a`" in diagnostic.message


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize(
    "query",
    [
        "from users rename id as uid",
        "from users rename id as uid, name as full_name",
        # Names spelled differently are the database's to judge.
        "from users rename id as a, name as A",
        "from users rename id as id",
    ],
)
def test_renames_to_different_names_compile(target: str, query: str) -> None:
    (sql,) = asql.transpile(query, write=target, schema=SCHEMA)
    sqlglot.parse_one(sql, read=target)


def test_nothing_of_the_step_s_own_making_is_in_the_query() -> None:
    """The step is one SELECT list: no stage and no held name of its own, in
    the SQL or written back as ASQL."""
    query = "from users rename id as user_id, user_id as id"
    (sql,) = asql.transpile(query)
    (text,) = asql.transpile(query, write="asql")
    assert "_renamed" not in sql and "_renamed" not in text
    assert " ".join(text.split()) == query


def test_a_rename_after_a_join_reads_each_name_from_its_table() -> None:
    (sql,) = asql.transpile(
        "from users join orders on users.id = orders.user_id "
        "rename users.email as name, users.name as email",
        write="sqlite",
        schema={
            "tables": {
                "users": {"columns": ["id", "name", "user_id", "email"]},
                "orders": {"columns": ["id", "user_id", "amount"]},
            }
        },
    )
    assert "users.email AS name" in sql and "users.name AS email" in sql
    assert "EXCEPT" not in sql
