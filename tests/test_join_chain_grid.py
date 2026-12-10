"""The condition a join without `on` is given when more than one table is
already in the query, case by case.

What the spec says (§7.3, and ERR-JOIN-AMBIGUOUS-LEFT):

- In `from a & b & c` the new table joins the previous one when the schema
  relates them, by a relationship it declares or one it inferred from the
  column names alike. Only when it does not are the earlier tables asked,
  and two of them related to the new table is refused, not guessed between.
  A relationship of an earlier table never replaces one of the previous
  table, whichever kind each is.
- With `infer_join_keys` and nothing in the schema, the `<table>_id` column
  of the nearest table that has one.
- A table that is already in the query (`& users & users as manager`) joins
  on the role's column only: a relationship or a `<table>_id` column of any
  table in the chain is to the table, which the first copy of it already
  took, so a second join on it would repeat the first.
- The role's column is asked of the nearest table first.

Each case below states the condition expected, written by hand from those
sentences, or the code of the refusal. A sample is run on DuckDB against a
join written by hand in SQL.
"""

from __future__ import annotations

import typing as t

import duckdb
import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.errors import ASQLResolutionError
from asql.schema import Schema

REFUSED = "ERR-JOIN-NO-RELATIONSHIP"
AMBIGUOUS = "ERR-JOIN-AMBIGUOUS-LEFT"

# Schemas: table → columns, and the declared relationships.
Tables = dict[str, list[str]]
Declared = list[tuple[str, str, str]]

PLAIN: tuple[Tables, Declared] = (
    {"orders": ["id", "user_id"], "users": ["id", "name", "manager_id"]},
    [("orders", "user_id", "users")],
)
DECLARED_ROLE: tuple[Tables, Declared] = (
    PLAIN[0],
    [*PLAIN[1], ("users", "manager_id", "users")],
)
BOTH_HAVE_THE_ROLE: tuple[Tables, Declared] = (
    {
        "orders": ["id", "user_id", "manager_id"],
        "users": ["id", "name", "manager_id"],
    },
    [("orders", "user_id", "users")],
)
ORDERS_DECLARE_THE_ROLE: tuple[Tables, Declared] = (
    BOTH_HAVE_THE_ROLE[0],
    [("orders", "user_id", "users"), ("orders", "manager_id", "users")],
)
ONLY_ORDERS_HAVE_THE_ROLE: tuple[Tables, Declared] = (
    {"orders": ["id", "user_id", "manager_id"], "users": ["id", "name"]},
    [("orders", "user_id", "users")],
)
THREE: tuple[Tables, Declared] = (
    {
        "orders": ["id", "user_id", "owner_id"],
        "tickets": ["id", "order_id", "user_id"],
        "notes": ["id", "ticket_id"],
        "users": ["id", "name"],
    },
    [
        ("orders", "user_id", "users"),
        ("tickets", "user_id", "users"),
        ("tickets", "order_id", "orders"),
        ("notes", "ticket_id", "tickets"),
    ],
)
# The same shapes with the relationships `Schema.infer_relationships` adds
# from the column names (loading a schema file runs it): `notes.user_id`
# is then an inferred relationship to `users`.
NOTES: Tables = {
    "orders": ["id", "user_id"],
    "notes": ["id", "order_id", "user_id"],
    "users": ["id", "name"],
}
DECLARED_EARLIER_INFERRED_PREVIOUS: tuple[Tables, Declared] = (
    NOTES,
    [("orders", "user_id", "users"), ("notes", "order_id", "orders")],
)
DECLARED_PREVIOUS_INFERRED_EARLIER: tuple[Tables, Declared] = (
    NOTES,
    [("notes", "user_id", "users"), ("notes", "order_id", "orders")],
)
INFERRED_BOTH: tuple[Tables, Declared] = (NOTES, [("notes", "order_id", "orders")])
INFERRED_EARLIER_ONLY: tuple[Tables, Declared] = (
    {**NOTES, "notes": ["id", "order_id"]},
    [("notes", "order_id", "orders")],
)
THREE_AND_AN_INFERRED: tuple[Tables, Declared] = (
    {**THREE[0], "notes": ["id", "ticket_id", "user_id"]},
    THREE[1],
)
INFERRED = (
    DECLARED_EARLIER_INFERRED_PREVIOUS,
    DECLARED_PREVIOUS_INFERRED_EARLIER,
    INFERRED_BOTH,
    INFERRED_EARLIER_ONLY,
    THREE_AND_AN_INFERRED,
)
NOTES_CHAIN = "from orders & notes & users select orders.id as o, users.id as m"
NOTES_SQL = (
    "SELECT orders.id, users.id FROM orders JOIN notes ON notes.order_id = orders.id "
    "JOIN users ON {on}"
)
NONE = None


class Case(t.NamedTuple):
    name: str
    schema: tuple[Tables, Declared] | None
    query: str
    infer: bool
    # The condition of the last join, or the code it is refused with.
    expected: str
    # The same query in SQL, written by hand, for the cases that are run.
    by_hand: str = ""


CHAIN = "from orders & users & users as manager select orders.id as o, manager.id as m"
CHAIN_SQL = (
    "SELECT orders.id, manager.id FROM orders JOIN users ON orders.user_id = users.id "
    "JOIN users AS manager ON {on}"
)

# With two declared relationships to `users`, the first join says which.
CHAIN_ON = CHAIN.replace("& users &", "& users on orders.user_id = users.id &")

CASES = [
    # -- a table joined to itself, after another table ------------------------
    Case(
        "the role column of the table joined to itself, not the order's user",
        PLAIN,
        CHAIN,
        True,
        "users.manager_id = manager.id",
        CHAIN_SQL.format(on="users.manager_id = manager.id"),
    ),
    Case(
        "a role column is a guess: not without the setting",
        PLAIN,
        CHAIN,
        False,
        REFUSED,
    ),
    Case(
        "a declared role column needs no setting",
        DECLARED_ROLE,
        CHAIN,
        False,
        "users.manager_id = manager.id",
        CHAIN_SQL.format(on="users.manager_id = manager.id"),
    ),
    Case(
        "a declared role column, with the setting",
        DECLARED_ROLE,
        CHAIN,
        True,
        "users.manager_id = manager.id",
    ),
    Case(
        "no role: the order's user was joined already",
        PLAIN,
        "from orders & users & users as u2 select orders.id as o, u2.id as m",
        True,
        REFUSED,
    ),
    Case(
        "no role, no setting",
        PLAIN,
        "from orders & users & users as u2 select orders.id as o, u2.id as m",
        False,
        REFUSED,
    ),
    Case(
        "the copy joined to itself is not the previous table",
        PLAIN,
        "from users & orders & users as manager select orders.id as o, manager.id as m",
        True,
        "users.manager_id = manager.id",
        "SELECT orders.id, manager.id FROM users JOIN orders ON orders.user_id = users.id "
        "JOIN users AS manager ON users.manager_id = manager.id",
    ),
    Case(
        "the copy is not the previous table, and has no role",
        PLAIN,
        "from users & orders & users as other select orders.id as o, other.id as m",
        True,
        REFUSED,
    ),
    Case(
        "the role column of both: the nearest table's",
        BOTH_HAVE_THE_ROLE,
        CHAIN,
        True,
        "users.manager_id = manager.id",
        CHAIN_SQL.format(on="users.manager_id = manager.id"),
    ),
    Case(
        "a declared role column of the order beats a guessed one of the user",
        ORDERS_DECLARE_THE_ROLE,
        CHAIN_ON,
        True,
        "orders.manager_id = manager.id",
        CHAIN_SQL.format(on="orders.manager_id = manager.id"),
    ),
    Case(
        "a declared role column of the order, no setting",
        ORDERS_DECLARE_THE_ROLE,
        CHAIN_ON,
        False,
        "orders.manager_id = manager.id",
    ),
    Case(
        "only the order has the role column",
        ONLY_ORDERS_HAVE_THE_ROLE,
        CHAIN,
        True,
        "orders.manager_id = manager.id",
        CHAIN_SQL.format(on="orders.manager_id = manager.id"),
    ),
    Case(
        "only the order has the role column, no setting",
        ONLY_ORDERS_HAVE_THE_ROLE,
        CHAIN,
        False,
        REFUSED,
    ),
    Case(
        "the first table under a role, the plain copy later",
        PLAIN,
        "from users as manager & orders & users select orders.id as o, users.id as m",
        True,
        REFUSED,
    ),
    Case(
        "no schema: the role column", NONE, CHAIN, True, "users.manager_id = manager.id"
    ),
    Case("no schema, no setting", NONE, CHAIN, False, REFUSED),
    Case(
        "no schema, an alias that only tells the copies apart",
        NONE,
        "from orders & users & users as u2 select orders.id as o, u2.id as m",
        True,
        REFUSED,
    ),
    Case(
        "three copies, each by its role",
        (
            {"users": ["id", "name", "manager_id", "mentor_id"]},
            [],
        ),
        "from users & users as manager & users as mentor select users.id as o, mentor.id as m",
        True,
        "manager.mentor_id = mentor.id",
    ),
    # -- the same, with the column named: `on manager_id` -----------------------
    Case(
        "the column named is the role's: of the copy, to the role",
        PLAIN,
        CHAIN.replace(" select", " on manager_id select"),
        False,
        "users.manager_id = manager.id",
        CHAIN_SQL.format(on="users.manager_id = manager.id"),
    ),
    Case(
        "the column named is the role's, with the setting",
        PLAIN,
        CHAIN.replace(" select", " on manager_id select"),
        True,
        "users.manager_id = manager.id",
    ),
    Case(
        "the column named is the role's, the copy first in the chain",
        PLAIN,
        "from users & orders & users as manager on manager_id "
        "select orders.id as o, manager.id as m",
        False,
        "users.manager_id = manager.id",
    ),
    Case(
        "the column named is the role's, and only the order has it",
        ONLY_ORDERS_HAVE_THE_ROLE,
        CHAIN.replace(" select", " on manager_id select"),
        False,
        "orders.manager_id = manager.id",
    ),
    Case(
        "the column named is another copy's role, and declared to another table",
        (
            {
                "users": ["id", "note_id"],
                "notes": ["id", "owner_id", "manager_id"],
            },
            [("users", "note_id", "notes"), ("notes", "manager_id", "users")],
        ),
        "from users & notes as manager & notes as owner on manager_id "
        "select users.id as o, owner.id as m",
        False,
        "owner.manager_id = users.id",
    ),
    # -- declared and inferred relationships in one chain -------------------------
    Case(
        "inferred of the previous table, declared of an earlier one",
        DECLARED_EARLIER_INFERRED_PREVIOUS,
        NOTES_CHAIN,
        False,
        "notes.user_id = users.id",
        NOTES_SQL.format(on="notes.user_id = users.id"),
    ),
    Case(
        "the same, with the setting",
        DECLARED_EARLIER_INFERRED_PREVIOUS,
        NOTES_CHAIN,
        True,
        "notes.user_id = users.id",
    ),
    Case(
        "declared of the previous table, inferred of an earlier one",
        DECLARED_PREVIOUS_INFERRED_EARLIER,
        NOTES_CHAIN,
        False,
        "notes.user_id = users.id",
    ),
    Case(
        "inferred of both: the previous table's",
        INFERRED_BOTH,
        NOTES_CHAIN,
        False,
        "notes.user_id = users.id",
    ),
    Case(
        "inferred of the earlier table only",
        INFERRED_EARLIER_ONLY,
        NOTES_CHAIN,
        False,
        "orders.user_id = users.id",
        NOTES_SQL.format(on="orders.user_id = users.id"),
    ),
    Case(
        "four tables: the previous one's inferred, not an ambiguity of the earlier",
        THREE_AND_AN_INFERRED,
        "from orders & tickets & notes & users select orders.id as o, users.id as m",
        False,
        "notes.user_id = users.id",
    ),
    Case(
        "four tables, with the setting",
        THREE_AND_AN_INFERRED,
        "from orders & tickets & notes & users select orders.id as o, users.id as m",
        True,
        "notes.user_id = users.id",
    ),
    # -- tables that are not copies --------------------------------------------
    Case(
        "the previous table, when both earlier ones are related",
        THREE,
        "from orders & tickets & users select orders.id as o, users.id as m",
        False,
        "tickets.user_id = users.id",
        "SELECT orders.id, users.id FROM orders JOIN tickets ON tickets.order_id = orders.id "
        "JOIN users ON tickets.user_id = users.id",
    ),
    Case(
        "an earlier table, when the previous one is not related",
        THREE,
        "from tickets & notes & users select tickets.id as o, users.id as m",
        False,
        "tickets.user_id = users.id",
        "SELECT tickets.id, users.id FROM tickets JOIN notes ON notes.ticket_id = tickets.id "
        "JOIN users ON tickets.user_id = users.id",
    ),
    Case(
        "two earlier tables are related and the previous one is not",
        THREE,
        "from orders & tickets & notes & users select orders.id as o, users.id as m",
        False,
        AMBIGUOUS,
    ),
    Case(
        "the same, with the setting: still not guessed between",
        THREE,
        "from orders & tickets & notes & users select orders.id as o, users.id as m",
        True,
        AMBIGUOUS,
    ),
    Case(
        "the same, and a role with a column of its own chooses",
        THREE,
        "from orders & tickets & notes & users as owner select orders.id as o, owner.id as m",
        True,
        "orders.owner_id = owner.id",
        "SELECT orders.id, owner.id FROM orders JOIN tickets ON tickets.order_id = orders.id "
        "JOIN notes ON notes.ticket_id = tickets.id "
        "JOIN users AS owner ON orders.owner_id = owner.id",
    ),
    Case(
        "the table's own name in the singular is no role: still not chosen",
        THREE,
        "from orders & tickets & notes & users as user "
        "select orders.id as o, user.id as m",
        False,
        AMBIGUOUS,
    ),
    Case(
        "the table's own name in the singular, with the setting",
        THREE,
        "from orders & tickets & notes & users as user "
        "select orders.id as o, user.id as m",
        True,
        AMBIGUOUS,
    ),
    Case(
        "the same role, without the setting, is no choice",
        THREE,
        "from orders & tickets & notes & users as owner select orders.id as o, owner.id as m",
        False,
        AMBIGUOUS,
    ),
]


def _settings(case: Case) -> dict[str, t.Any]:
    settings: dict[str, t.Any] = {"infer_join_keys": case.infer}
    if case.schema is not None:
        tables, declared = case.schema
        settings["schema"] = Schema.from_dict(
            {
                "tables": {
                    name: {"columns": columns} for name, columns in tables.items()
                },
                "relationships": [
                    {"from_table": a, "from_column": column, "to_table": b}
                    for a, column, b in declared
                ],
            }
        )
        if case.schema in INFERRED:
            settings["schema"].infer_relationships()
    return settings


@pytest.fixture(scope="module")
def con() -> t.Iterator[duckdb.DuckDBPyConnection]:
    """Every key column is another permutation of the ids, so two different
    conditions never return the same rows."""
    con = duckdb.connect()
    columns = {
        "orders": ["user_id", "manager_id", "owner_id"],
        "users": ["manager_id", "mentor_id"],
        "tickets": ["order_id", "user_id"],
        "notes": ["ticket_id", "order_id", "user_id"],
    }
    seed = 0
    for table, keys in columns.items():
        con.execute(
            f"CREATE TABLE {table} (id INT, name TEXT, {', '.join(f'{k} INT' for k in keys)})"
        )
        for row in range(1, 8):
            values = [(row * (2 + seed + at) + at) % 7 + 1 for at in range(len(keys))]
            con.execute(
                f"INSERT INTO {table} VALUES (?, ?, {', '.join('?' * len(keys))})",
                [row, f"n{row}", *values],
            )
        seed += len(keys)
    yield con
    con.close()


def test_the_cases_cover_what_they_say() -> None:
    assert sum(1 for case in CASES if case.by_hand) >= 8
    assert {case.expected for case in CASES} >= {REFUSED, AMBIGUOUS}


@pytest.mark.parametrize("case", CASES, ids=lambda case: f"{case.name} [{case.infer}]")
def test_the_last_join_is_the_one_the_spec_gives(
    case: Case, con: duckdb.DuckDBPyConnection
) -> None:
    if case.expected.startswith("ERR-"):
        with pytest.raises(ASQLResolutionError) as refused:
            asql.transpile(case.query, **_settings(case))
        assert refused.value.code == case.expected
        return
    (sql,) = asql.transpile(case.query, write="duckdb", **_settings(case))
    last = list(sqlglot.parse_one(sql, dialect="duckdb").find_all(exp.Join))[-1]
    assert last.args["on"].sql() == case.expected
    if case.by_hand:
        rows = sorted(con.sql(sql).fetchall())
        assert rows == sorted(con.sql(case.by_hand).fetchall())
        assert rows


def test_two_conditions_never_return_the_same_rows(
    con: duckdb.DuckDBPyConnection,
) -> None:
    """Or the rows compared above would not tell one key from another."""
    by_user = con.sql(CHAIN_SQL.format(on="orders.user_id = manager.id")).fetchall()
    by_role = con.sql(CHAIN_SQL.format(on="users.manager_id = manager.id")).fetchall()
    of_order = con.sql(CHAIN_SQL.format(on="orders.manager_id = manager.id")).fetchall()
    assert len({tuple(sorted(rows)) for rows in (by_user, by_role, of_order)}) == 3
