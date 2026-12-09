"""The key a join without a condition is given, over every combination of
what can decide it.

The rules, in the order they are asked:

1. A relationship the schema declares on `<role>_id` to the joined table,
   where the role is the singular of the alias the table was given.
2. A relationship the schema declares between the two tables. A guess
   never replaces it.
3. With `infer_join_keys`, the column `<role>_id`. With a schema that lists
   the left table's columns the alias is a role when that column exists
   and the schema does not say it points at another table. Without one it
   is a role when it is a word of three letters or more, without digits,
   that does not shorten the table's name.
4. A relationship the schema infers from the names of its columns
   (`Schema.infer_relationships`, which loading a file runs).
5. With `infer_join_keys`, `<table>_id`. Never for a table joined to
   itself, which would join each row to itself.

Each case is compiled, its condition compared with the one the rules give,
and both are run on DuckDB.
"""

from __future__ import annotations

import itertools
import typing as t

import duckdb
import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.errors import ASQLResolutionError
from asql.inflection import singularize
from asql.schema import Schema

# Aliases of `users`, and whether each is a role where no schema says.
ALIASES: dict[str, bool] = {
    "": False,
    "owner": True,
    "owners": True,
    "manager": True,
    "u": False,
    "usr": False,
    "c": False,
    "u2": False,
    "t1": False,
}
ROLE_COLUMN = ("absent", "exists", "elsewhere", "here")
SCHEMAS = ("none", "columns", "inferred", "related")


class Case(t.NamedTuple):
    schema: str
    role_column: str
    self_join: bool
    infer: bool
    alias: str

    @property
    def left(self) -> str:
        return "users" if self.self_join else "orders"

    @property
    def right(self) -> str:
        return self.alias or "users"

    @property
    def role_key(self) -> str | None:
        return f"{singularize(self.alias)}_id" if self.alias else None

    @property
    def query(self) -> str:
        named = f" as {self.alias}" if self.alias else ""
        return f"from {self.left} & users{named} select {self.left}.id as l"

    def settings(self) -> dict[str, t.Any]:
        settings: dict[str, t.Any] = {"infer_join_keys": self.infer}
        if self.schema == "none":
            return settings
        left = ["id", "name", "user_id"]
        if self.role_column != "absent" and self.role_key:
            left.append(self.role_key)
        tables = {
            self.left: {"columns": left},
            "users": {"columns": left if self.self_join else ["id", "name"]},
            "others": {"columns": ["id"]},
        }
        relationships = []
        if self.schema == "related":
            relationships.append((self.left, "user_id", "users"))
        if self.role_column == "elsewhere":
            relationships.append((self.left, self.role_key, "others"))
        if self.role_column == "here":
            relationships.append((self.left, self.role_key, "users"))
        schema = Schema.from_dict(
            {
                "tables": tables,
                "relationships": [
                    {"from_table": a, "from_column": column, "to_table": b}
                    for a, column, b in relationships
                ],
            }
        )
        if self.schema == "inferred":
            schema.infer_relationships()
        settings["schema"] = schema
        return settings

    def expected(self) -> str | None:
        """The column of the left table the rules join on, or None for a
        refusal."""
        if self.role_key and self.role_column == "here":
            return self.role_key
        if self.schema == "related":
            return "user_id"
        if self.infer and self.role_key:
            if self.schema == "none":
                if ALIASES[self.alias]:
                    return self.role_key
            elif self.role_column == "exists":
                return self.role_key
        if self.self_join:
            return None
        if self.schema == "inferred" or self.infer:
            return "user_id"
        return None


def _cases() -> t.Iterator[Case]:
    for schema, role_column, self_join, infer, alias in itertools.product(
        SCHEMAS, ROLE_COLUMN, (False, True), (False, True), ALIASES
    ):
        if role_column != "absent" and (schema == "none" or not alias):
            continue
        if self_join and (not alias or schema == "related"):
            # A table joined to itself needs a name of its own, and a
            # relationship of a table with itself is the `here` column.
            continue
        yield Case(schema, role_column, self_join, infer, alias)


CASES = list(_cases())


@pytest.fixture(scope="module")
def con() -> t.Iterator[duckdb.DuckDBPyConnection]:
    keys = sorted({case.role_key for case in CASES if case.role_key} | {"user_id"})
    columns = ", ".join(f"{key} INT" for key in keys)
    con = duckdb.connect()
    # Every key column holds another permutation of the ids, so no two
    # conditions return the same rows.
    for table in ("orders", "users"):
        con.execute(f"CREATE TABLE {table} (id INT, name TEXT, {columns})")
        for row in range(1, 8):
            values = [(row * (3 + at) + at) % 7 + 1 for at in range(len(keys))]
            con.execute(
                f"INSERT INTO {table} VALUES (?, ?, {', '.join('?' * len(keys))})",
                [row, f"n{row}", *values],
            )
    con.execute("CREATE TABLE others (id INT)")
    yield con
    con.close()


def test_the_grid_is_large_enough() -> None:
    assert len(CASES) > 150
    assert {case.expected() for case in CASES} >= {None, "user_id", "owner_id"}


@pytest.mark.parametrize("case", CASES, ids=lambda case: "-".join(map(str, case)))
def test_the_key_is_the_one_the_rules_give(
    case: Case, con: duckdb.DuckDBPyConnection
) -> None:
    key = case.expected()
    if key is None:
        with pytest.raises(ASQLResolutionError) as refused:
            asql.transpile(case.query, **case.settings())
        assert refused.value.code == "ERR-JOIN-NO-RELATIONSHIP"
        return
    (sql,) = asql.transpile(case.query, **case.settings())
    (join,) = sqlglot.parse_one(sql, dialect="duckdb").find_all(exp.Join)
    assert join.args["on"].sql() == f"{case.left}.{key} = {case.right}.id"
    if case.self_join:
        assert key != "user_id"
    (written,) = asql.transpile(
        case.query.replace(
            " select ", f" on {case.left}.{key} = {case.right}.id select "
        )
    )
    rows = sorted(con.sql(sql).fetchall())
    assert rows == sorted(con.sql(written).fetchall())
    assert rows
