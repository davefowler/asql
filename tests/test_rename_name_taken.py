"""Two renames of one `rename` step to the same name.

`rename a as c, b as c` returns two columns named `c` whatever the rows
hold, so it is refused with no schema needed for the check. Whether two
names are one is the target's rule for identifiers. Whether a new name is
one a column the step keeps already has is not checked.
"""

from __future__ import annotations

import pytest
import sqlglot

import asql
from asql.errors import ASQLCompilationError

SCHEMA = {"tables": {"users": {"columns": ["id", "user_id", "name", "email"]}}}
TARGETS = ["duckdb", "postgres", "mysql", "sqlite", "bigquery", "snowflake"]


def _code(query: str, target: str) -> str | None:
    try:
        (sql,) = asql.transpile(query, write=target, schema=SCHEMA)
    except ASQLCompilationError as refused:
        return refused.code
    sqlglot.parse_one(sql, read=target)
    return None


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("schema", [None, SCHEMA])
@pytest.mark.parametrize(
    "query",
    [
        "from users rename id as a, name as a",
        "from users rename id as a, email as b, name as a",
    ],
)
def test_two_renames_to_one_name_are_refused(
    target: str, schema: dict[str, object] | None, query: str
) -> None:
    with pytest.raises(ASQLCompilationError) as refused:
        asql.transpile(query, write=target, schema=schema)
    diagnostic = refused.value.diagnostic
    assert diagnostic is not None and diagnostic.code == "ERR-RENAME-NAME-TAKEN"
    assert "two columns named `a`" in diagnostic.message
    assert "`rename name as a`" in diagnostic.message


# Which targets take the two new names for one column.
ONE_NAME = {
    # Not quoted: every target folds the case, one way or the other.
    "x, name as X": set(TARGETS),
    # Quoted, another case: one column only where quotes do not keep case.
    "`A`, name as `a`": {"duckdb", "mysql", "sqlite", "bigquery"},
    # Quoted lower case beside unquoted: Snowflake raises the unquoted one.
    "`c`, name as c": {"duckdb", "postgres", "mysql", "sqlite", "bigquery"},
    # Quoted upper case beside unquoted: PostgreSQL lowers the unquoted one.
    "`C`, name as c": {"duckdb", "mysql", "sqlite", "bigquery", "snowflake"},
    "a, name as b": set(),
}


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("names", ONE_NAME)
def test_names_are_one_by_the_target_s_rule_for_identifiers(
    target: str, names: str
) -> None:
    refused = _code(f"from users rename id as {names}", target)
    expected = "ERR-RENAME-NAME-TAKEN" if target in ONE_NAME[names] else None
    assert refused == expected


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize(
    "query",
    [
        # A list the user wrote is not a rename.
        "from users select * exclude (id, name), id as a, name as a",
        "from users rename id as id",
        "from users rename id as uid, name as full_name",
        # Onto a column the step keeps: not checked.
        "from users rename id as email",
    ],
)
def test_what_the_check_does_not_judge(target: str, query: str) -> None:
    assert _code(query, target) != "ERR-RENAME-NAME-TAKEN"


def test_a_rename_is_written_back_as_it_was_written() -> None:
    query = "from users rename id as user_id, user_id as id"
    (text,) = asql.transpile(query, write="asql")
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
