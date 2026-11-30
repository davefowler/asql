"""Regressions for the parser, staging and framework bugs left open by the
2026-11-30 audit (`ai_notes/audit-2026-11-30.md`: L3, L6, L17, L18, L20, F3,
F6)."""

from __future__ import annotations

import duckdb
import pytest
import sqlglot

import asql
from asql.core import Plugin
from asql.dialect import ASQL
from asql.errors import ASQLCompilationError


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
            self.BIG
            + "from big(10) & users on users.id = big.user_id order by big.id",
            ORDERS,
        )
        assert result == [(11, 1, 50, 1, "ann"), (12, 2, 70, 2, "bo")]

    def test_an_explicit_alias_wins(self):
        sql = compile_(self.BIG + "from users & big(10) as b on users.id = b.user_id")
        assert "b.*" in sql and "AS b" in sql and "big" not in sql
