"""A joined table is the table whatever way its name is written: bare,
in backticks, with its schema, and any of the parts quoted.

The rule: after a join operator a table is read the same way for every
spelling of its name. `*` is the one operator that is also something else
(the star of `select *`, a multiplication, PostgreSQL's wildcard suffix of
a table name), so it is the one that can take a spelling for something
else: ``from orders * `users` `` was read as `orders` under the alias
`users`, with no join. Each spelling here is compiled for every operator
and both sides, compared with the join written by hand, run on DuckDB,
and written back as ASQL text, from SQL, and through the visual JSON.
"""

from __future__ import annotations

import itertools
import json
import typing as t

import duckdb
import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.json_schema import json_to_asql

# How the name of a table of the schema `main` can be written.
SPELLINGS = {
    "bare": "{name}",
    "quoted": "`{name}`",
    "schema": "main.{name}",
    "quoted schema": "`main`.{name}",
    "schema, quoted": "main.`{name}`",
    "both quoted": "`main`.`{name}`",
}
ALIASES = {"no alias": "", "plain": " as {plain}", "quoted": " as `The {plain}`"}
OPERATORS = {
    "&": "INNER JOIN",
    "&?": "LEFT JOIN",
    "?&": "RIGHT JOIN",
    "?&?": "FULL OUTER JOIN",
    "*": "CROSS JOIN",
}


class Case(t.NamedTuple):
    operator: str
    left: str
    left_alias: str
    right: str
    right_alias: str

    @property
    def names(self) -> tuple[str, str]:
        """What each table is called in the rest of the query."""
        said = []
        for alias, plain, name in (
            (self.left_alias, "o", "orders"),
            (self.right_alias, "u", "users"),
        ):
            said.append(
                {"no alias": name, "plain": plain, "quoted": f"`The {plain}`"}[alias]
            )
        return said[0], said[1]

    @property
    def asql(self) -> str:
        left = SPELLINGS[self.left].format(name="orders") + ALIASES[
            self.left_alias
        ].format(plain="o")
        right = SPELLINGS[self.right].format(name="users") + ALIASES[
            self.right_alias
        ].format(plain="u")
        o, u = self.names
        on = "" if self.operator == "*" else f" on {o}.user_id = {u}.id"
        return (
            f"from {left} {self.operator} {right}{on} select {o}.id as o, {u}.id as u"
        )

    @property
    def by_hand(self) -> str:
        o, u = (name.replace("`", '"') for name in self.names)
        tables = []
        for spelling, name, said in (
            (self.left, "orders", o),
            (self.right, "users", u),
        ):
            table = name if spelling in ("bare", "quoted") else f"main.{name}"
            tables.append(table if said == name else f"{table} AS {said}")
        on = "" if self.operator == "*" else f" ON {o}.user_id = {u}.id"
        return (
            f"SELECT {o}.id AS o, {u}.id AS u FROM {tables[0]} "
            f"{OPERATORS[self.operator]} {tables[1]}{on}"
        )


CASES = [
    Case(operator, left, left_alias, right, right_alias)
    for operator in OPERATORS
    for (left, left_alias), (right, right_alias) in itertools.chain(
        # Every spelling of the right table, under every alias; and of the
        # left one, which is the table the `*` used to be taken as part of.
        (
            (("bare", "no alias"), right)
            for right in itertools.product(SPELLINGS, ALIASES)
        ),
        ((left, ("bare", "plain")) for left in itertools.product(SPELLINGS, ALIASES)),
        ((each, each) for each in itertools.product(SPELLINGS, ALIASES)),
    )
]


def _plain(sql: str) -> exp.Expr:
    """`sql` as a tree in which nothing says how a name was quoted (the
    queries here have no two names that differ by that) and `JOIN` is
    `INNER JOIN`."""
    tree = sqlglot.parse_one(sql, read="duckdb")
    for identifier in tree.find_all(exp.Identifier):
        identifier.set("quoted", False)
    for join in tree.find_all(exp.Join):
        if not join.args.get("kind") and not join.args.get("side"):
            join.set("kind", "INNER")
    return tree


@pytest.fixture(scope="module")
def database() -> t.Iterator[duckdb.DuckDBPyConnection]:
    connection = duckdb.connect(":memory:")
    connection.execute("CREATE TABLE orders (id INTEGER, user_id INTEGER)")
    connection.execute("INSERT INTO orders VALUES (1, 1), (2, 2), (3, 9), (4, 1)")
    connection.execute("CREATE TABLE users (id INTEGER)")
    connection.execute("INSERT INTO users VALUES (1), (2), (3)")
    yield connection
    connection.close()


def _rows(connection: duckdb.DuckDBPyConnection, sql: str) -> list[tuple[t.Any, ...]]:
    return sorted(connection.execute(sql).fetchall(), key=repr)


def test_the_grid_is_large_enough() -> None:
    assert len(set(CASES)) > 200


@pytest.mark.parametrize("case", CASES, ids=lambda case: " | ".join(case))
def test_it_is_the_join_written_by_hand(
    case: Case, database: duckdb.DuckDBPyConnection
) -> None:
    (sql,) = asql.transpile(case.asql, write="duckdb")
    assert _plain(sql) == _plain(case.by_hand), (case.asql, sql)
    expected = _rows(database, case.by_hand)
    assert expected
    assert _rows(database, sql) == expected, (case.asql, sql)


@pytest.mark.parametrize("case", CASES, ids=lambda case: " | ".join(case))
def test_it_is_written_back_as_the_same_join(
    case: Case, database: duckdb.DuckDBPyConnection
) -> None:
    """As ASQL text, from the SQL it compiled to, and through the JSON."""
    (sql,) = asql.transpile(case.asql, write="duckdb")
    expected = _rows(database, case.by_hand)
    (as_text,) = asql.transpile(case.asql, write="asql")
    (from_sql,) = sqlglot.transpile(sql, read="duckdb", write="asql")
    (pipelines,) = sqlglot.transpile(case.asql, read="asql", write="visual_asql")
    from_json = json_to_asql(json.loads(pipelines))
    for way, written in (
        ("as text", as_text),
        ("from SQL", from_sql),
        ("the JSON", from_json),
    ):
        (again,) = asql.transpile(written, write="duckdb")
        assert _plain(again) == _plain(sql), (way, case.asql, written)
        assert _rows(database, again) == expected, (way, case.asql, written)


@pytest.mark.parametrize(
    ("query", "sql"),
    [
        # The star of a table's columns, with and without what follows it.
        ("from orders select orders.*", "SELECT orders.* FROM orders"),
        (
            "from orders select orders.*, id as `The Id`",
            'SELECT orders.*, id AS "The Id" FROM orders',
        ),
        ("from orders select `orders`.*", 'SELECT "orders".* FROM orders'),
        # A multiplication by a quoted column, and a count of the rows.
        (
            "from orders select id * `user_id` as n",
            'SELECT id * "user_id" AS n FROM orders',
        ),
        (
            "from orders group by user_id (count(*) as `The N`)",
            'SELECT user_id, COUNT(*) AS "The N" FROM orders GROUP BY user_id',
        ),
        (
            "from orders group by user_id (#* as `The N`)",
            'SELECT user_id, COUNT(*) AS "The N" FROM orders GROUP BY user_id',
        ),
        (
            "from orders where id * `user_id` > 1 order by -id * `user_id`",
            'SELECT * FROM orders WHERE id * "user_id" > 1 '
            'ORDER BY id * "user_id" DESC',
        ),
        (
            "from orders\nwhere id\n* `user_id` > 1",
            'SELECT * FROM orders WHERE id * "user_id" > 1',
        ),
        # SQL's own: a quoted alias after `SELECT *`, a quoted column
        # after a table's star.
        ("SELECT * FROM orders AS `o`", 'SELECT * FROM orders AS "o"'),
        ("SELECT o.*, `id` FROM orders AS o", 'SELECT o.*, "id" FROM orders AS o'),
        (
            "SELECT orders.* FROM orders, `users`",
            'SELECT orders.* FROM orders, "users"',
        ),
    ],
)
def test_a_star_that_is_no_join_is_what_it_was(query: str, sql: str) -> None:
    (compiled,) = asql.transpile(query, write="duckdb")
    assert sqlglot.parse_one(compiled, read="duckdb") == sqlglot.parse_one(
        sql, read="duckdb"
    ), compiled
