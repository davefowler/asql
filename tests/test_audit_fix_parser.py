"""Regressions for the parser, staging and framework bugs left open by the
2026-11-30 audit (`ai_notes/audit-2026-11-30.md`: L3, L6, L17, L18, L20, F3,
F6)."""

from __future__ import annotations

import duckdb
import sqlglot

import asql
from asql.core import Plugin
from asql.dialect import ASQL


def compile_(query: str, write: str = "duckdb", **settings: object) -> str:
    return asql.transpile(query, write=write, **settings)[0]


def rows(query: str, setup: str, **settings: object) -> list[tuple]:
    con = duckdb.connect()
    con.execute(setup)
    return con.execute(compile_(query, **settings)).fetchall()


def same_sql(left: str, right: str) -> bool:
    return sqlglot.parse_one(left, read="duckdb") == sqlglot.parse_one(
        right, read="duckdb"
    )


ORDERS = """
create table users (id int, name text);
insert into users values (1, 'ann'), (2, 'bo');
create table orders (id int, user_id int, amount int);
insert into orders values (10, 1, 5), (11, 1, 50), (12, 2, 70);
"""


class TestSourceDefinitionAsJoinTarget:
    """L18: a source-shaped `def` joined to a pipeline is a table named after
    the definition, in the star expansion as everywhere else."""

    BIG = "def big(minimum) = (from orders where amount > minimum)\n"

    def test_star_expansion_names_the_definition(self):
        sql = compile_(self.BIG + "from users & big(10) on users.id = big.user_id")
        assert '""' not in sql
        assert "big.*" in sql

    def test_joined_rows(self):
        result = rows(
            self.BIG + "from users & big(10) on users.id = big.user_id order by big.id",
            ORDERS,
        )
        assert result == [(1, "ann", 11, 1, 50), (2, "bo", 12, 2, 70)]

    def test_as_the_from_source_of_a_join(self):
        result = rows(
            self.BIG + "from big(10) & users on users.id = big.user_id order by big.id",
            ORDERS,
        )
        assert result == [(11, 1, 50, 1, "ann"), (12, 2, 70, 2, "bo")]

    def test_an_explicit_alias_wins(self):
        sql = compile_(self.BIG + "from users & big(10) as b on users.id = b.user_id")
        assert "b.*" in sql and "AS b" in sql and "big" not in sql


class TestTableEntriesThroughChainedPlugins:
    """F6: `with_plugins` on an extended dialect rebuilds the function and
    step tables from the registry; an earlier plugin's `plugin.table` entry
    on one of them is applied again, not lost."""

    @staticmethod
    def _plugins() -> tuple[Plugin, Plugin]:
        first = Plugin("f6_first")
        first.table(
            "FUNCTIONS", "FORTY_TWO", lambda args: sqlglot.exp.Literal.number(42)
        )
        second = Plugin("f6_second")
        second.table("FUNCTIONS", "SEVEN", lambda args: sqlglot.exp.Literal.number(7))
        return first, second

    def test_chained(self):
        first, second = self._plugins()
        chained = ASQL.with_plugins([first]).with_plugins([second])
        assert asql.transpile(
            "from t select forty_two() as a, seven() as b", read=chained()
        ) == ["SELECT 42 AS a, 7 AS b FROM t"]

    def test_chained_is_the_same_as_together(self):
        first, second = self._plugins()
        query = "from t select forty_two() as a, seven() as b"
        together = ASQL.with_plugins([first, second])
        chained = ASQL.with_plugins([first]).with_plugins([second])
        assert asql.transpile(query, read=chained()) == asql.transpile(
            query, read=together()
        )

    def test_an_inherited_table_keeps_the_earlier_entry_once(self):
        from sqlglot.tokens import TokenType

        first = Plugin("f6_primary")
        first.table(
            "PRIMARY_PARSERS",
            TokenType.HASH,
            lambda p, token: sqlglot.exp.Literal.number(42),
        )
        second = Plugin("f6_other")
        second.macro("twice(a)", "a * 2")
        chained = ASQL.with_plugins([first]).with_plugins([second])
        assert asql.transpile("from t select twice(#) as n", read=chained()) == [
            "SELECT (42 * 2) AS n FROM t"
        ]
