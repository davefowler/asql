"""The key a join without a condition is given, over every combination of
what can decide it.

One earlier table and the table joined, so the chain rule (the previous
table first, `tests/test_join_chain_grid.py`) has one table to ask. What
is asked of it, in this order:

1. A relationship the schema declares on `<role>_id` to the joined table,
   where the role is the singular of the alias the table was given. The
   table's own name in the other number (`users as user`, `data as datum`)
   is no role: `user_id` is the table's key, which 2, 4 and 5 ask for.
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
   itself, which is asked 1 and 3 only.

Each case is compiled and its condition compared with the one the rules
give. Chains of more than two tables, and the rows a join returns, are in
`tests/test_join_chain_grid.py`.
"""

from __future__ import annotations

import itertools
import typing as t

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
    "user": False,
    "owner": True,
    "owners": True,
    "manager": True,
    "u": False,
    "usr": False,
    "c": False,
    "u2": False,
    "t1": False,
}
# The table's own name in the singular: an alias, and no role.
OWN_NAME = {"user"}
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
        if not self.alias or self.alias in OWN_NAME:
            return None
        return f"{singularize(self.alias)}_id"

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
        if role_column != "absent" and (
            schema == "none" or not alias or alias in OWN_NAME
        ):
            continue
        if self_join and (not alias or schema == "related"):
            # A table joined to itself needs a name of its own, and a
            # relationship of a table with itself is the `here` column.
            continue
        yield Case(schema, role_column, self_join, infer, alias)


CASES = list(_cases())


def test_the_grid_is_large_enough() -> None:
    assert len(CASES) > 150
    assert {case.expected() for case in CASES} >= {None, "user_id", "owner_id"}


@pytest.mark.parametrize("case", CASES, ids=lambda case: "-".join(map(str, case)))
def test_the_key_is_the_one_the_rules_give(case: Case) -> None:
    key = case.expected()
    if key is None:
        with pytest.raises(ASQLResolutionError) as refused:
            asql.transpile(case.query, **case.settings())
        assert refused.value.code == "ERR-JOIN-NO-RELATIONSHIP"
        return
    (sql,) = asql.transpile(case.query, **case.settings())
    (join,) = sqlglot.parse_one(sql, dialect="duckdb").find_all(exp.Join)
    assert (
        join.args["on"].sql().replace(chr(34), "")
        == f"{case.left}.{key} = {case.right}.id"
    )
    if case.self_join:
        assert key != "user_id"


# A table and an alias that is the same word in the other number, regular
# and not: the alias is no role, in either direction.
ONE_WORD = [
    ("users", "user"),
    ("user", "users"),
    ("data", "datum"),
    ("people", "person"),
    ("person", "people"),
    ("categories", "category"),
    ("indices", "index"),
    ("children", "child"),
    ("statuses", "status"),
]


@pytest.mark.parametrize(("table", "alias"), ONE_WORD)
def test_the_table_s_name_in_the_other_number_is_no_role(
    table: str, alias: str
) -> None:
    """Joined to another table it is joined on the table's key; joined to
    itself there is no role column to ask, and it is refused."""
    key = f"{singularize(table)}_id"
    (sql,) = asql.transpile(
        f"from orders & {table} as {alias} select orders.id as l",
        infer_join_keys=True,
    )
    (join,) = sqlglot.parse_one(sql, read="duckdb").find_all(exp.Join)
    assert join.args["on"].sql().replace(chr(34), "") == f"orders.{key} = {alias}.id"
    for settings in (
        {"infer_join_keys": True},
        {
            "infer_join_keys": True,
            "schema": {"tables": {table: {"columns": ["id", key, f"{alias}_id"]}}},
        },
    ):
        with pytest.raises(ASQLResolutionError) as refused:
            asql.transpile(f"from {table} & {table} as {alias}", **settings)
        assert refused.value.code == "ERR-JOIN-NO-RELATIONSHIP"


@pytest.mark.parametrize("join", ["&", "&?", "?&", "?&?"])
@pytest.mark.parametrize("subquery", ["(from users)", "(from users select id)"])
@pytest.mark.parametrize("infer", [False, True])
def test_the_key_shorthand_is_refused_for_a_subquery(
    join: str, subquery: str, infer: bool
) -> None:
    """Which table has `user_id` is known per table of the schema; the
    column is never the join's whole condition."""
    for settings in (
        {},
        {"schema": {"tables": {"orders": {"columns": ["id", "user_id"]}}}},
    ):
        with pytest.raises(ASQLResolutionError) as refused:
            asql.transpile(
                f"from orders {join} {subquery} as u on user_id",
                infer_join_keys=infer,
                **settings,
            )
        assert refused.value.code == "ERR-JOIN-SUBQUERY-NEEDS-ON"
    (sql,) = asql.transpile(
        f"from orders {join} {subquery} as u on orders.user_id = u.id"
    )
    (on,) = [
        each.args["on"].sql() for each in sqlglot.parse_one(sql).find_all(exp.Join)
    ]
    assert on == "orders.user_id = u.id"


@pytest.mark.parametrize(
    ("table", "key", "alias"),
    [
        ("data", "datum_id", "datum"),
        ("data", "datum_id", ""),
        ("data", "data_id", ""),
        ("indices", "index_id", ""),
        ("people", "person_id", "person"),
    ],
)
@pytest.mark.parametrize("related", [False, True])
def test_the_table_s_key_is_any_singular_of_its_name(
    table: str, key: str, alias: str, related: bool
) -> None:
    """`<table>_id` with the table in the singular; a name with more than
    one singular (`data`: `data`, `datum`) is asked each, and the schema
    says which column there is."""
    schema = Schema.from_dict(
        {"tables": {"orders": {"columns": ["id", key]}, table: {"columns": ["id"]}}}
    )
    if related:
        schema.infer_relationships()
    named = f" as {alias}" if alias else ""
    (sql,) = asql.transpile(
        f"from orders & {table}{named} select orders.id as l",
        schema=schema,
        infer_join_keys=True,
    )
    (join,) = sqlglot.parse_one(sql, read="duckdb").find_all(exp.Join)
    assert (
        join.args["on"].sql().replace(chr(34), "")
        == f"orders.{key} = {alias or table}.id"
    )


BOTH_KEYS = {
    "tables": {
        "orders": {"columns": ["id", "data_id", "datum_id"]},
        "data": {"columns": ["id"]},
    }
}


@pytest.mark.parametrize("related", [False, True])
@pytest.mark.parametrize("alias", ["", " as datum", " as d"])
def test_a_key_under_each_singular_of_the_name_is_not_chosen_between(
    related: bool, alias: str
) -> None:
    """`orders.data_id` and `orders.datum_id` are both the key of `data` by
    its name: neither is taken; `on <key>` says which."""
    schema = Schema.from_dict(BOTH_KEYS)
    if related:
        schema.infer_relationships()
    with pytest.raises(ASQLResolutionError) as refused:
        asql.transpile(
            f"from orders & data{alias}", schema=schema, infer_join_keys=True
        )
    assert refused.value.code == "ERR-JOIN-AMBIGUOUS-RELATIONSHIP"
    assert "data_id" in str(refused.value) and "datum_id" in str(refused.value)
    for key in ("data_id", "datum_id"):
        (sql,) = asql.transpile(
            f"from orders & data{alias} on {key}", schema=schema, infer_join_keys=True
        )
        (join,) = sqlglot.parse_one(sql, read="duckdb").find_all(exp.Join)
        said = alias.split(" as ")[-1] or "data"
        assert join.args["on"].sql().replace(chr(34), "") == f"orders.{key} = {said}.id"


def test_the_nearest_table_with_a_key_under_any_singular_is_joined() -> None:
    """`from x & y & data`: `y` is asked first, for `data_id` and then for
    `datum_id`, before `x` is asked for either."""
    schema = Schema.from_dict(
        {
            "tables": {
                "x": {"columns": ["id", "data_id", "y_id"]},
                "y": {"columns": ["id", "datum_id"]},
                "data": {"columns": ["id"]},
            }
        }
    )
    (sql,) = asql.transpile("from x & y & data", schema=schema, infer_join_keys=True)
    joins = list(sqlglot.parse_one(sql, read="duckdb").find_all(exp.Join))
    assert joins[-1].args["on"].sql() == "y.datum_id = data.id"
