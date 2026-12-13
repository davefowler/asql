"""Which key joins two tables when the schema's only relationships between
them are read off the column names (`Schema.infer_relationships`, which
`from_yaml` and `from_dbt` run): `user_id`, `users_id`, `owner_user_id` and
`created_by_user_id` all point at `users`.

The rule, for a join with no `on`, no declared relationship and no role
alias that picks a key:

a. one of them is the joined table's own key (`<singular>_id` for a
   singular of its name, or `<table>_id`): that one, whatever else there is;
b. several are own keys (`user_id` and `users_id`; `data_id` and
   `datum_id`): refused, `ERR-JOIN-AMBIGUOUS-RELATIONSHIP`;
c. none is an own key and there is one: that one;
d. none is an own key and there are several (`owner_user_id` and
   `created_by_user_id`): refused. The first in column order used to be
   taken, and the order of a table's columns says nothing.

A role alias comes first, as everywhere: `users as owner` joins on the
relationship inferred under the name `owner` (`owner_user_id`). An alias
that names no relationship changes nothing.

Every cell is compiled with the columns in both orders, from a schema
built from a mapping and from a YAML file, with and without
`infer_join_keys`: the answer is the same in all of them.
"""

from __future__ import annotations

import itertools
import re
import typing as t

import pytest
import sqlglot
import yaml
from sqlglot import exp

import asql
from asql.errors import ASQLResolutionError
from asql.schema import Schema

AMBIGUOUS = "ERR-JOIN-AMBIGUOUS-RELATIONSHIP"
NONE = "ERR-JOIN-NO-RELATIONSHIP"
OWN: dict[str, list[str]] = {
    "absent": [],
    "one": ["user_id"],
    "the table's name": ["users_id"],
    "two": ["user_id", "users_id"],
}
ROLES: dict[str, list[str]] = {
    "none": [],
    "owner": ["owner_user_id"],
    "created by": ["created_by_user_id"],
    "two": ["owner_user_id", "created_by_user_id"],
}
ALIASES = {"plain": "", "short": " as u", "a role": " as owner"}


class Case(t.NamedTuple):
    own: str
    roles: str
    alias: str
    reverse: bool
    source: str
    infer: bool

    @property
    def keys(self) -> list[str]:
        keys = [*OWN[self.own], *ROLES[self.roles]]
        return keys[::-1] if self.reverse else keys

    @property
    def expected(self) -> str:
        """The key, or the code of the refusal."""
        own, roles = OWN[self.own], ROLES[self.roles]
        if self.alias == "a role" and "owner_user_id" in roles:
            return "owner_user_id"
        if len(own) == 1:
            return own[0]
        if own:
            return AMBIGUOUS
        if len(roles) == 1:
            return roles[0]
        return AMBIGUOUS if roles else NONE


CASES = [
    Case(*cell)
    for cell in itertools.product(
        OWN, ROLES, ALIASES, [False, True], ["mapping", "yaml"], [False, True]
    )
]


def _schema(case: Case, tmp_path: t.Any) -> Schema:
    tables = {
        "orders": {"columns": ["id", *case.keys, "amount"]},
        "users": {"columns": ["id", "name"]},
    }
    if case.source == "mapping":
        schema = Schema.from_dict({"tables": tables})
        schema.infer_relationships()
        return schema
    path = tmp_path / "schema.yml"
    path.write_text(yaml.safe_dump({"tables": tables}))
    return Schema.from_yaml(str(path))


def _key(query: str, **settings: t.Any) -> str:
    (sql,) = asql.transpile(query, **settings)
    (join,) = sqlglot.parse_one(sql, read="duckdb").find_all(exp.Join)
    on = join.args["on"]
    assert isinstance(on, exp.EQ), sql
    left, right = on.this, on.expression
    assert left.table == "orders" and right.name == "id", sql
    return str(left.name)


def test_the_grid_has_every_case() -> None:
    assert {case.expected for case in CASES} == {
        AMBIGUOUS,
        NONE,
        "user_id",
        "users_id",
        "owner_user_id",
        "created_by_user_id",
    }


@pytest.mark.parametrize("case", CASES, ids=lambda case: " | ".join(map(str, case)))
def test_the_key_is_the_table_s_own_or_the_only_one(
    case: Case, tmp_path: t.Any
) -> None:
    settings = {"schema": _schema(case, tmp_path), "infer_join_keys": case.infer}
    query = f"from orders & users{ALIASES[case.alias]}"
    if not case.expected.startswith("ERR-"):
        assert _key(query, **settings) == case.expected
        return
    with pytest.raises(ASQLResolutionError) as refused:
        asql.transpile(query, **settings)
    assert refused.value.code == case.expected
    if case.expected != AMBIGUOUS:
        return
    # Each candidate is named and offered as `on <column>`, which compiles
    # to the join on it; nothing that is not a candidate is offered.
    diagnostic = refused.value.diagnostic
    assert diagnostic is not None and diagnostic.fix is not None
    candidates = OWN[case.own] or ROLES[case.roles]
    offered = re.findall(r"`on (\w+)`", diagnostic.fix)
    assert sorted(offered) == sorted(candidates), diagnostic.fix
    for key in candidates:
        assert key in diagnostic.message
        assert _key(f"{query} on {key}", **settings) == key


def test_the_cases_as_reported() -> None:
    schema = Schema.from_dict(
        {
            "tables": {
                "orders": {"columns": ["id", "owner_user_id", "user_id"]},
                "users": {"columns": ["id", "name"]},
            }
        }
    )
    schema.infer_relationships()
    assert _key("from orders & users", schema=schema) == "user_id"
    assert _key("from orders & users as u", schema=schema) == "user_id"


@pytest.mark.parametrize("columns", [["data_id", "datum_id"], ["datum_id", "data_id"]])
def test_a_key_under_each_singular_is_two_own_keys(columns: list[str]) -> None:
    schema = Schema.from_dict(
        {
            "tables": {
                "orders": {"columns": ["id", *columns, "by_datum_id"]},
                "data": {"columns": ["id"]},
            }
        }
    )
    schema.infer_relationships()
    with pytest.raises(ASQLResolutionError) as refused:
        asql.transpile("from orders & data", schema=schema)
    assert refused.value.code == AMBIGUOUS
    diagnostic = refused.value.diagnostic
    assert diagnostic is not None and diagnostic.fix is not None
    fix = diagnostic.fix
    assert sorted(re.findall(r"`on (\w+)`", fix)) == ["data_id", "datum_id"]


def test_a_declared_relationship_is_not_weighed_against_inferred_ones() -> None:
    """Declared, it is the join, beside any number read off the names."""
    schema = Schema.from_dict(
        {
            "tables": {
                "orders": {
                    "columns": ["id", "user_id", "owner_user_id", "created_by_user_id"]
                },
                "users": {"columns": ["id"]},
            },
            "relationships": [
                {
                    "from_table": "orders",
                    "from_column": "created_by_user_id",
                    "to_table": "users",
                }
            ],
        }
    )
    schema.infer_relationships()
    assert _key("from orders & users", schema=schema) == "created_by_user_id"


@pytest.mark.parametrize(
    "table", ["users", "analytics.users", "warehouse.analytics.Users", "USERS"]
)
def test_the_own_key_is_named_for_the_table_not_for_where_it_is(table: str) -> None:
    """A schema-qualified name has the keys of its last part. No join gets
    here with one today (`infer_relationships` reads no relationship
    between qualified tables), so this is the function itself."""
    from asql.stdlib.rewrites.join_inference import _own_keys

    assert _own_keys(table) == {"user_id", "users_id"}
