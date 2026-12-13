"""`rename a as b` where the rows already have a `b`.

The result would have two columns named `b`. On DuckDB that compiled to SQL
returning both; on PostgreSQL the step after it could not list the columns
and the error blamed "EXCEPT in the SELECT projection". Where ASQL knows the
columns the `rename` step refuses the rename itself, on every target, and
says what to write. It is the step's refusal, about a rename the user wrote:
a `select` that lists `*` beside an expression of the same name is not one.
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


# --- what is not a rename the step can judge ----------------------------------


@pytest.mark.parametrize("target", ["duckdb", "postgres"])
@pytest.mark.parametrize(
    "query",
    [
        # Lists the user wrote: `*` less a column, and an expression.
        "from users select * except (id), id + 1 as user_id",
        "select * exclude (id), id as user_id from users",
        "from users select * exclude (id), 1 as x, 2 as x",
        "from users select *, id as user_id",
    ],
)
def test_a_select_list_is_not_a_rename(target: str, query: str) -> None:
    (sql,) = asql.transpile(query, write=target, schema=SCHEMA)
    sqlglot.parse_one(sql, read=target)


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("new", ["USER_ID", "`User_Id`", "User_Id"])
def test_a_name_spelled_another_way_is_the_database_s_to_judge(
    target: str, new: str
) -> None:
    """Whether `User_Id` is the column `user_id` is the target's rule, and a
    quoted name's another. The step compares the names as written."""
    (sql,) = asql.transpile(
        f"from users rename id as {new}", write=target, schema=SCHEMA
    )
    sqlglot.parse_one(sql, read=target)


@pytest.mark.parametrize("schema", [None, SCHEMA])
@pytest.mark.parametrize(
    "query", ["from users rename id as id", "from users rename id as ID"]
)
def test_a_rename_to_the_name_it_has_makes_no_stage(
    schema: dict[str, object] | None, query: str
) -> None:
    (sql,) = asql.transpile(query, schema=schema)
    tree = sqlglot.parse_one(sql, read="duckdb")
    assert (
        tree.find(sqlglot.exp.CTE) is None and tree.find(sqlglot.exp.Subquery) is None
    )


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
    assert "another rename of the step has one too" in diagnostic.message


@pytest.mark.parametrize("target", TARGETS)
def test_a_rename_in_a_later_step_to_a_name_an_earlier_one_gave(target: str) -> None:
    with pytest.raises(ASQLCompilationError) as refused:
        asql.transpile(
            "from users rename id as a rename name as a", write=target, schema=SCHEMA
        )
    assert refused.value.code == "ERR-RENAME-NAME-TAKEN"


# --- names given to each other ------------------------------------------------


@pytest.mark.parametrize("schema", [None, SCHEMA])
@pytest.mark.parametrize(
    ("query", "row"),
    [
        (
            "from users rename id as user_id, user_id as id",
            {"id": 9, "user_id": 1, "name": "a"},
        ),
        (
            "from users rename user_id as id, id as user_id",
            {"id": 9, "user_id": 1, "name": "a"},
        ),
        (
            "from users rename id as name, name as user_id, user_id as id",
            {"name": 1, "user_id": "a", "id": 9},
        ),
        (
            "from users rename id as user_id, user_id as id where id = 9 select *",
            {"id": 9, "user_id": 1, "name": "a"},
        ),
    ],
)
def test_names_swapped_in_one_rename_are_each_read_from_the_rows_it_was_given(
    schema: dict[str, object] | None, query: str, row: dict[str, object]
) -> None:
    import duckdb

    con = duckdb.connect()
    con.execute("create table users as select 1 as id, 9 as user_id, 'a' as name")
    small = {"tables": {"users": {"columns": ["id", "user_id", "name"]}}}
    for target in ("duckdb", "postgres") if schema else ("duckdb",):
        (sql,) = asql.transpile(query, write=target, schema=schema and small)
        result = con.execute(sqlglot.transpile(sql, read=target, write="duckdb")[0])
        names = [column[0] for column in result.description]
        assert dict(zip(names, result.fetchone(), strict=True)) == row
