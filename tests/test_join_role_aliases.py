"""`& users as owner` joins on `owner_id`: an alias that is not a short form
of the table's name says which role the table plays, and with
`infer_join_keys` the role names the foreign key."""

from __future__ import annotations

import typing as t

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.core.diagnostics import Diagnostic
from asql.errors import ASQLResolutionError
from asql.playground.schema import playground_schema

ROLES: dict[str, t.Any] = {
    "tables": {
        "opportunities": {"columns": ["id", "account_id", "owner_id", "amount"]},
        "users": {"columns": ["id", "name", "email"]},
        "tickets": {"columns": ["id", "user_id", "assignee_id"]},
    }
}

QUERY = "from opportunities &? users as owner select owner.name"


def conditions(query: str, **settings: t.Any) -> list[str]:
    (sql,) = asql.transpile(query, **settings)
    tree = sqlglot.parse_one(sql, dialect="duckdb")
    return [join.args["on"].sql() for join in tree.find_all(exp.Join)]


def no_relationship(query: str, **settings: t.Any) -> Diagnostic:
    with pytest.raises(ASQLResolutionError) as raised:
        asql.transpile(query, **settings)
    diagnostic = raised.value.diagnostic
    assert diagnostic is not None
    assert diagnostic.code == "ERR-JOIN-NO-RELATIONSHIP"
    return diagnostic


class TestRoleNamesTheKey:
    def test_with_a_schema_that_has_the_column(self) -> None:
        assert conditions(QUERY, schema=ROLES, infer_join_keys=True) == [
            "opportunities.owner_id = owner.id"
        ]

    def test_the_spec_example_on_the_playground_schema(self) -> None:
        assert conditions(
            "from opportunities &? users as owner "
            "select opportunities.amount, owner.name, owner.email",
            schema=playground_schema(),
            infer_join_keys=True,
        ) == ["opportunities.owner_id = owner.id"]

    def test_without_a_schema(self) -> None:
        assert conditions(QUERY, infer_join_keys=True) == [
            "opportunities.owner_id = owner.id"
        ]

    def test_the_role_wins_over_the_table_name_when_both_columns_exist(self) -> None:
        assert conditions(
            "from tickets & users as assignee", schema=ROLES, infer_join_keys=True
        ) == ["tickets.assignee_id = assignee.id"]

    def test_a_plural_role(self) -> None:
        assert conditions(
            "from opportunities & users as owners", schema=ROLES, infer_join_keys=True
        ) == ["opportunities.owner_id = owners.id"]

    def test_a_role_the_schema_has_no_column_for_falls_back_to_the_table(self) -> None:
        assert conditions(
            "from tickets & users as reporter", schema=ROLES, infer_join_keys=True
        ) == ["tickets.user_id = reporter.id"]

    @pytest.mark.parametrize("short", ["u", "us", "usr", "usrs"])
    def test_a_short_form_of_the_table_name_is_not_a_role(self, short: str) -> None:
        assert conditions(f"from orders & users as {short}", infer_join_keys=True) == [
            f"orders.user_id = {short}.id"
        ]

    def test_initials_are_not_a_role(self) -> None:
        assert conditions("from orders & order_items as oi", infer_join_keys=True) == [
            "orders.order_item_id = oi.id"
        ]

    def test_a_short_form_is_still_used_when_the_schema_has_its_column(self) -> None:
        schema = {
            "tables": {
                "orders": {"columns": ["id", "u_id"]},
                "users": {"columns": ["id"]},
            }
        }
        assert conditions(
            "from orders & users as u", schema=schema, infer_join_keys=True
        ) == ["orders.u_id = u.id"]

    def test_needs_infer_join_keys(self) -> None:
        diagnostic = no_relationship(QUERY, schema=ROLES)
        assert "opportunities.owner_id = owner.id" in diagnostic.message
        assert "`infer_join_keys` is off" in diagnostic.message
        assert diagnostic.fix is not None
        assert "enable `infer_join_keys`" in diagnostic.fix

    def test_a_relationship_named_by_the_role_needs_no_setting(self) -> None:
        schema = {
            "tables": {
                "orders": {"columns": ["id", "buyer_id", "seller_id"]},
                "users": {"columns": ["id"]},
            },
            "relationships": [
                {
                    "from_table": "orders",
                    "from_column": "buyer_id",
                    "to_table": "users",
                },
                {
                    "from_table": "orders",
                    "from_column": "seller_id",
                    "to_table": "users",
                },
            ],
        }
        assert conditions(
            "from orders & users as buyer & users as seller", schema=schema
        ) == ["orders.buyer_id = buyer.id", "orders.seller_id = seller.id"]


class TestKeyShorthandNamedAfterTheRole:
    def test_without_a_schema(self) -> None:
        assert conditions(
            "from accounts &? users as owner on owner_id", infer_join_keys=True
        ) == ["accounts.owner_id = owner.id"]

    def test_with_a_schema_that_does_not_know_the_left_table(self) -> None:
        # The playground has no `accounts` table: the schema cannot rule the
        # column out, and the role says which side it points at.
        assert conditions(
            "from accounts &? users as owner on owner_id",
            schema=playground_schema(),
            infer_join_keys=True,
        ) == ["accounts.owner_id = owner.id"]

    def test_the_role_on_the_left(self) -> None:
        assert conditions(
            "from users as owner & accounts on owner_id", infer_join_keys=True
        ) == ["accounts.owner_id = owner.id"]

    def test_needs_a_schema_or_the_setting(self) -> None:
        with pytest.raises(ASQLResolutionError) as raised:
            asql.transpile("from accounts &? users as owner on owner_id")
        assert raised.value.diagnostic is not None
        assert raised.value.diagnostic.code == "ERR-JOIN-KEY-NOT-FOUND"


class TestNoRelationshipMessage:
    """The message says why nothing was inferred, and its example names only
    columns the schema does not rule out."""

    def test_setting_on_and_the_schema_lacks_every_guess(self) -> None:
        diagnostic = no_relationship(
            "from opportunities & users as rep", schema=ROLES, infer_join_keys=True
        )
        assert diagnostic.fix is not None
        assert "is off" not in diagnostic.message
        assert "enable `infer_join_keys`" not in diagnostic.fix
        for text in (diagnostic.message, diagnostic.fix):
            assert "opportunities.user_id" not in text
            assert "opportunities.rep_id" not in text
        assert "'opportunities' has no `rep_id` or `user_id` column" in (
            diagnostic.message
        )
        assert "on opportunities.<column> = rep.id" in diagnostic.fix

    def test_setting_off_and_the_schema_lacks_every_guess(self) -> None:
        diagnostic = no_relationship("from opportunities & users as rep", schema=ROLES)
        assert diagnostic.fix is not None
        assert "opportunities.user_id" not in diagnostic.message
        assert "opportunities.user_id" not in diagnostic.fix
        assert "enable `infer_join_keys`" not in diagnostic.fix

    def test_setting_off_without_a_schema_keeps_the_guess(self) -> None:
        diagnostic = no_relationship("from orders & users")
        assert diagnostic.fix is not None
        assert "orders.user_id = users.id" in diagnostic.message
        assert "`infer_join_keys` is off" in diagnostic.message
        assert "`join users on orders.user_id = users.id`" in diagnostic.fix
        assert "enable `infer_join_keys`" in diagnostic.fix
