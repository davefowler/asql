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


SHOP: dict[str, t.Any] = {
    "tables": {
        "orders": {"columns": ["id", "user_id", "customer_id", "approver_id"]},
        "users": {"columns": ["id", "name", "manager_id", "user_id"]},
        "customers": {"columns": ["id"]},
    },
    "relationships": [
        {"from_table": "orders", "from_column": "user_id", "to_table": "users"},
        {
            "from_table": "orders",
            "from_column": "customer_id",
            "to_table": "customers",
        },
    ],
}


class TestWhatTheSchemaSaysIsNotGuessedOver:
    @pytest.mark.parametrize("infer", [False, True])
    def test_a_role_column_that_is_a_key_into_another_table(self, infer: bool) -> None:
        assert conditions(
            "from orders & users as customer", schema=SHOP, infer_join_keys=infer
        ) == ["orders.user_id = customer.id"]

    @pytest.mark.parametrize("infer", [False, True])
    def test_a_declared_relationship_beats_an_undeclared_role_column(
        self, infer: bool
    ) -> None:
        assert conditions(
            "from orders & users as approver", schema=SHOP, infer_join_keys=infer
        ) == ["orders.user_id = approver.id"]

    def test_several_declared_and_a_role_column_of_its_own(self) -> None:
        schema = {
            "tables": {
                "orders": {"columns": ["id", "buyer_id", "seller_id", "approver_id"]},
                "users": {"columns": ["id"]},
            },
            "relationships": [
                {"from_table": "orders", "from_column": key, "to_table": "users"}
                for key in ("buyer_id", "seller_id")
            ],
        }
        assert conditions(
            "from orders & users as approver", schema=schema, infer_join_keys=True
        ) == ["orders.approver_id = approver.id"]
        with pytest.raises(ASQLResolutionError) as raised:
            asql.transpile("from orders & users as approver", schema=schema)
        assert raised.value.code == "ERR-JOIN-AMBIGUOUS-RELATIONSHIP"


class TestATableJoinedToItself:
    def test_never_on_the_tables_own_key(self) -> None:
        # `users.user_id = boss.id` would be read as each row's own id.
        diagnostic = no_relationship(
            "from users & users as boss", schema=SHOP, infer_join_keys=True
        )
        assert "user_id" not in diagnostic.message
        assert "joined to itself" in diagnostic.message

    def test_on_the_role_column(self) -> None:
        assert conditions(
            "from users & users as manager", schema=SHOP, infer_join_keys=True
        ) == ["users.manager_id = manager.id"]

    def test_on_the_playground_schema(self) -> None:
        no_relationship(
            "from users & users as manager",
            schema=playground_schema(),
            infer_join_keys=True,
        )

    def test_a_declared_self_reference_needs_no_setting(self) -> None:
        schema = {
            "tables": {"users": {"columns": ["id", "manager_id"]}},
            "relationships": [
                {
                    "from_table": "users",
                    "from_column": "manager_id",
                    "to_table": "users",
                }
            ],
        }
        assert conditions("from users & users as manager", schema=schema) == [
            "users.manager_id = manager.id"
        ]


class TestAnAliasThatOnlyTellsTablesApart:
    @pytest.mark.parametrize("name", ["c", "u2", "t1", "x"])
    def test_is_not_a_role_without_a_schema(self, name: str) -> None:
        assert conditions(f"from orders & users as {name}", infer_join_keys=True) == [
            f"orders.user_id = {name}.id"
        ]

    def test_a_word_of_the_table_name_is_not_a_role(self) -> None:
        assert conditions(
            "from orders & order_items as items", infer_join_keys=True
        ) == ["orders.order_item_id = items.id"]


class TestTheRefusalNamesTheConventionItMeans:
    def test_a_role_key_is_not_called_the_table_s(self) -> None:
        schema = {
            "tables": {
                "orders": {"columns": ["id", "user_id"]},
                "users": {"columns": ["id", "manager_id"]},
            },
            "relationships": [
                {"from_table": "orders", "from_column": "user_id", "to_table": "users"}
            ],
        }
        diagnostic = no_relationship(
            "from orders & users & users as manager", schema=schema
        )
        assert diagnostic.fix is not None
        assert "users.manager_id = manager.id" in diagnostic.fix
        assert "<table>_id" not in diagnostic.fix
        assert "after the role 'manager'" in diagnostic.fix

    def test_a_table_key_is(self) -> None:
        diagnostic = no_relationship("from orders & users")
        assert diagnostic.fix is not None
        assert "<table>_id" in diagnostic.fix


LEFTS = {
    "no alias": "orders",
    "plain": "orders as o",
    "quoted": "orders as `My Orders`",
}
RIGHTS = {
    "no alias": "users",
    "plain": "users as buyer",
    "quoted": "users as `The Buyer`",
    "quoted table": "`users`",
    "schema": "main.users",
    "quoted schema": "`my db`.users as b",
    "all quoted": "`my db`.`users` as `The Buyer`",
}
CHAIN: dict[str, t.Any] = {
    "tables": {
        "orders": {"columns": ["id", "user_id"]},
        "tickets": {"columns": ["id", "order_id", "user_id"]},
        "notes": {"columns": ["id", "ticket_id"]},
        "users": {"columns": ["id"]},
    },
    "relationships": [
        {"from_table": "orders", "from_column": "user_id", "to_table": "users"},
        {"from_table": "tickets", "from_column": "user_id", "to_table": "users"},
        {"from_table": "tickets", "from_column": "order_id", "to_table": "orders"},
        {"from_table": "notes", "from_column": "ticket_id", "to_table": "tickets"},
    ],
}
TWO_WAYS: dict[str, t.Any] = {
    "tables": {
        "orders": {"columns": ["id", "buyer_id", "seller_id"]},
        "users": {"columns": ["id"]},
    },
    "relationships": [
        {"from_table": "orders", "from_column": "buyer_id", "to_table": "users"},
        {"from_table": "orders", "from_column": "seller_id", "to_table": "users"},
    ],
}
NO_ID: dict[str, t.Any] = {
    "tables": {"orders": {"columns": ["id", "user_id"]}, "users": {"columns": ["key"]}}
}
KEYED: dict[str, t.Any] = {
    "tables": {"orders": {"columns": ["id", "user_id"]}, "users": {"columns": ["id"]}}
}
# code → the query (`{left}`, `{right}` as written), its settings, and how
# each condition or join the fix offers is cut out of it: a pattern with one
# group, and what the group is written into.
OFFERS: dict[str, tuple[str, dict[str, t.Any], list[tuple[str, str]]]] = {
    "ERR-JOIN-NO-RELATIONSHIP": (
        "from {left} & {right}",
        {},
        [
            (r"e\.g\. `(join .+? on .+?)`, or define", "from {left} {offer}"),
            (r"use `(\* .+)`\.$", "from {left} {offer}"),
        ],
    ),
    "ERR-JOIN-NO-RELATIONSHIP, a key the setting would guess": (
        "from {left} & {right}",
        {"schema": KEYED},
        [(r"e\.g\. `(join .+? on .+?)`, or define", "from {left} {offer}")],
    ),
    # The example it offers joins on `users.id`, which this schema says
    # `users` does not have: the offer is not checked.
    "ERR-JOIN-NO-RELATIONSHIP, no id": (
        "from {left} & {right}",
        {"schema": NO_ID, "infer_join_keys": True},
        [],
    ),
    "ERR-JOIN-KEY-NOT-FOUND": (
        "from {left} & {right} on foo_id",
        {},
        [(r"e\.g\. `(on .+? = .+?\.id)`, provide", "from {left} & {right} {offer}")],
    ),
    "ERR-JOIN-AMBIGUOUS-LEFT": (
        "from {left} & tickets & notes & {right}",
        {"schema": CHAIN},
        [
            (
                r": `(on .+?)` or `on ",
                "from {left} & tickets & notes & {right} {offer}",
            ),
            (r"` or `(on .+)`\.$", "from {left} & tickets & notes & {right} {offer}"),
        ],
    ),
    "ERR-JOIN-AMBIGUOUS-RELATIONSHIP": (
        "from {left} & {right}",
        {"schema": TWO_WAYS},
        [
            (r"follow: `(on \w+)` or ", "from {left} & {right} {offer}"),
            (r" or `(on \w+)`\. The", "from {left} & {right} {offer}"),
            (r"in full, `(on .+ = .+)`\.$", "from {left} & {right} {offer}"),
        ],
    ),
    "ERR-JOIN-SOURCE-NEEDS-ALIAS": (
        "from (from orders) & {right}",
        {},
        [
            (
                r"as o (& .+) on \.\.\.`",
                "from (from orders) as o {offer} on o.user_id = {said}.id",
            )
        ],
    ),
}


def _identity(identifier: exp.Expr | None) -> tuple[str, bool]:
    assert isinstance(identifier, exp.Identifier)
    return identifier.name, bool(identifier.args.get("quoted"))


def _sources(tree: exp.Expr) -> set[tuple[str, bool]]:
    """The names the sources of the last join's SELECT are read by, each as
    written: text and whether it is quoted."""
    select = list(tree.find_all(exp.Join))[-1].parent
    relations = [select.args["from_"].this, *(j.this for j in select.args["joins"])]
    return {
        _identity(each.args["alias"].this if each.args.get("alias") else each.this)
        for each in relations
    }


def _qualifiers(tree: exp.Expr) -> set[tuple[str, bool]]:
    """The table each column of the last join's condition is qualified
    with, as written."""
    on = list(tree.find_all(exp.Join))[-1].args.get("on")
    columns = on.find_all(exp.Column) if on is not None else ()
    return {_identity(column.args.get("table")) for column in columns}


class TestWhatARefusalOffersCanBeWritten:
    """Every join refusal, for a table with no alias, a plain one and a
    quoted one on either side: each condition or join its fix offers
    compiles as written, and joins the table the query joined."""

    @pytest.mark.parametrize("right", RIGHTS)
    @pytest.mark.parametrize("left", LEFTS)
    @pytest.mark.parametrize("case", OFFERS)
    def test_it_compiles(self, case: str, left: str, right: str) -> None:
        import re

        query, settings, offers = OFFERS[case]
        names = {"left": LEFTS[left], "right": RIGHTS[right]}
        if case == "ERR-JOIN-AMBIGUOUS-RELATIONSHIP" and right == "plain":
            # `users as buyer` is the role of one of the two: no refusal.
            (on,) = conditions(query.format(**names), **settings)
            assert on.endswith(".buyer_id = buyer.id")
            return
        with pytest.raises(ASQLResolutionError) as refused:
            asql.transpile(query.format(**names), **settings)
        diagnostic = refused.value.diagnostic
        assert diagnostic is not None and diagnostic.fix is not None
        assert diagnostic.code == case.split(",")[0]
        # What the rest of a query calls the table: its alias, or its
        # name without the schema.
        said = RIGHTS[right].split(" as ")[-1].split(".")[-1]
        for pattern, into in offers:
            found = re.search(pattern, diagnostic.fix)
            assert found is not None, (pattern, diagnostic.fix)
            offer = found.group(1)
            for placeholder, column in (("<column>", "id"), ("<key>", "id")):
                offer = offer.replace(placeholder, column)
            written = into.format(offer=offer, said=said, **names)
            (sql,) = asql.transpile(written, **settings)
            tree = sqlglot.parse_one(sql, dialect="duckdb")
            joined = [join.this for join in tree.find_all(exp.Join)]
            assert joined[-1].name == "users", (written, sql)
            assert joined[-1].alias_or_name == said.strip("`"), (written, sql)
            assert _qualifiers(tree) <= _sources(tree), (written, sql)

    def test_a_table_of_another_schema_is_offered_as_that_table(self) -> None:
        diagnostic = no_relationship("from orders & analytics.users as buyer")
        assert diagnostic.fix is not None
        assert "`join analytics.users as buyer on " in diagnostic.fix
        assert "`* analytics.users as buyer`" in diagnostic.fix
        with pytest.raises(ASQLResolutionError) as refused:
            asql.transpile("from (from orders) & analytics.users as buyer")
        assert refused.value.code == "ERR-JOIN-SOURCE-NEEDS-ALIAS"
        assert "& analytics.users as buyer on" in str(refused.value.diagnostic.fix)  # type: ignore[union-attr]

    def test_a_key_named_after_a_table_with_a_space_is_quoted(self) -> None:
        import re

        diagnostic = no_relationship("from orders & `my users` as b")
        assert diagnostic.fix is not None
        found = re.search(r"e\.g\. `(join .+? on .+?)`, or define", diagnostic.fix)
        assert found is not None, diagnostic.fix
        assert found.group(1) == "join `my users` as b on orders.`my user_id` = b.id"
        (sql,) = asql.transpile(f"from orders {found.group(1)}")
        assert 'orders."my user_id" = b.id' in sql
        with pytest.raises(ASQLResolutionError) as refused:
            asql.transpile("from orders & users on `foo id`")
        fix = refused.value.diagnostic.fix  # type: ignore[union-attr]
        assert "`on orders.`foo id` = users.id`" in str(fix)

    def test_a_subquery_s_fix_names_the_query_s_tables(self) -> None:
        for query, example in (
            (
                "from accounts as `My Accounts` & (from users) as `The Owner`",
                "on `My Accounts`.<column> = `The Owner`.<column>",
            ),
            (
                "from accounts & (from users) as o on owner_id",
                "on accounts.<column> = o.<column>",
            ),
        ):
            with pytest.raises(ASQLResolutionError) as refused:
                asql.transpile(query)
            diagnostic = refused.value.diagnostic
            assert diagnostic is not None and diagnostic.fix is not None
            assert diagnostic.code == "ERR-JOIN-SUBQUERY-NEEDS-ON"
            assert f"`{example}`" in diagnostic.fix
            head = query.split(" on ")[0]
            (sql,) = asql.transpile(f"{head} {example.replace('<column>', 'id')}")
            tree = sqlglot.parse_one(sql, dialect="duckdb")
            assert _qualifiers(tree) <= _sources(tree), sql

    @pytest.mark.parametrize(
        ("query", "example"),
        [
            (
                "from (from orders) & (from users)",
                "from (...) as a & (...) as s on a.<column> = s.<column>",
            ),
            (
                "from (from orders) & (from users) as u",
                "from (...) as a & (...) as u on a.<column> = u.<column>",
            ),
            (
                "from (from orders) & (from users) as `The U` on user_id",
                "from (...) as a & (...) as `The U` on a.<column> = `The U`.<column>",
            ),
        ],
    )
    def test_a_subquery_joined_to_an_unnamed_one_is_told_to_name_it(
        self, query: str, example: str
    ) -> None:
        with pytest.raises(ASQLResolutionError) as refused:
            asql.transpile(query)
        diagnostic = refused.value.diagnostic
        assert diagnostic is not None and diagnostic.fix is not None
        assert diagnostic.code == "ERR-JOIN-SUBQUERY-NEEDS-ON"
        assert "<table>" not in diagnostic.message + diagnostic.fix
        assert "the subquery in `from` has no alias" in diagnostic.message
        assert f"`{example}`" in diagnostic.fix
        written = (
            example.replace("(...) as a", "(from orders) as a")
            .replace("(...)", "(from users)")
            .replace("<column>", "id")
        )
        (sql,) = asql.transpile(written)
        tree = sqlglot.parse_one(sql, dialect="duckdb")
        assert _qualifiers(tree) <= _sources(tree), sql

    def test_the_message_names_them_the_same_way(self) -> None:
        diagnostic = no_relationship(
            "from orders as `My Orders` & users as `The Buyer`"
        )
        assert "join '`My Orders`' to 'users as `The Buyer`'" in diagnostic.message
        with pytest.raises(ASQLResolutionError) as refused:
            asql.transpile(
                "from orders as `My Orders` & tickets & notes & users", schema=CHAIN
            )
        message = refused.value.diagnostic.message  # type: ignore[union-attr]
        assert "`on `My Orders`.user_id = users.id`" in message
        assert "tickets.user_id = users.id" in message


class TestAKeyWrittenForASubquery:
    """`on user_id` is a column, and which table has it is known per table
    of the schema: for a subquery it is refused, not written as the join's
    whole condition."""

    @pytest.mark.parametrize(
        "query",
        [
            "from orders & (from users) as u on user_id",
            "from orders &? (from users select id) as u on user_id",
        ],
    )
    def test_is_refused(self, query: str) -> None:
        with pytest.raises(ASQLResolutionError) as refused:
            asql.transpile(query, infer_join_keys=True)
        assert refused.value.code == "ERR-JOIN-SUBQUERY-NEEDS-ON"
        diagnostic = refused.value.diagnostic
        assert diagnostic is not None and "user_id" in diagnostic.message

    def test_a_condition_written_out_is_kept(self) -> None:
        (sql,) = asql.transpile(
            "from orders & (from users) as u on orders.user_id = u.id"
        )
        assert "ON orders.user_id = u.id" in sql
