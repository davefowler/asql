"""A name written quoted is quoted in the SQL, wherever the compiler moves it.

`Foo` in backticks is the column (or table) `Foo` with that case. Unquoted,
PostgreSQL reads it as `foo` and Snowflake as `FOO`: another name. Each case
below is one place the compiler builds a node from a name the query wrote;
it builds it from the identifier as written, not from its text.
"""

from __future__ import annotations

import typing as t

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.errors import ASQLError
from asql.schema import Schema

# PostgreSQL has no EXCLUDE: a star with one needs the table's columns.
SCHEMA = Schema.from_dict(
    {
        "tables": {
            "t": {"columns": [{"name": n} for n in ("id", "a", "d", "x", "tags")]},
            "u": {"columns": [{"name": n} for n in ("id", "c")]},
        }
    }
)

JOINED = "from t & u on t.id = u.id "

# (where the name is rebuilt, the query, the targets that can say it)
CASES: list[tuple[str, str, tuple[str, ...]]] = [
    (
        "auto_qualify: except on a table's star",
        JOINED + "except t.`Foo`",
        ("snowflake",),
    ),
    (
        "auto_qualify: rename on a table's star",
        JOINED + "select * rename (t.`Foo` as `Bar`)",
        ("snowflake",),
    ),
    ("auto_qualify: the table's star", "from t as `Foo` & u on u.id = `Foo`.id", ()),
    (
        "column_operators: a star expanded from the schema",
        "from t as `Foo` & u on u.id = `Foo`.id except `Foo`.a",
        ("postgres",),
    ),
    ("steps: explode", "from t where x > 1 explode tags as `Foo`", ()),
    ("parser: explode on the source", "from t explode tags as `Foo`", ()),
    ("steps: replace", "from t replace a with a + 1, `Foo` with 1", ("snowflake",)),
    ("steps: rank", "from t rank by -a as `Foo`", ()),
    ("steps: per ... number", "from t per a number by x as `Foo`", ()),
    ("pipeline: stash", "from t where a > 1 stash as `Foo`\n\nfrom `Foo` select a", ()),
    (
        "pipeline: stash naming the stage before it",
        "from t extend a + 1 as c stash as `Foo`\n\nfrom `Foo`",
        (),
    ),
    (
        "group_aliases: a group key's name",
        "from t group by a + 1 as `Foo` (# as n)",
        (),
    ),
    ("spine: a key's name", "from t spine by month(d) as `Foo` (# as n)", ()),
    ("over_shorthand: the partition", "from t select sum(x) over `Foo` as s", ()),
    (
        "pivot_group_by: the group key",
        "from t pivot sum(x) by a values ('p', 'q') group by `Foo`",
        ("snowflake",),
    ),
    (
        "staging: a column re-pointed at a stage",
        "from t where a > 1 stash as `Foo`\n\nfrom `Foo` & u on u.id = `Foo`.id select t.a",
        (),
    ),
    (
        "joins: a filter before a left join",
        "from `Foo` where a > 1 &? u on u.id = `Foo`.id",
        (),
    ),
    (
        "joins: a filter before a right join",
        "from `Foo` where a > 1 ?& u on u.id = `Foo`.id",
        (),
    ),
]

TARGETS = ("snowflake", "postgres")


def _params() -> list[t.Any]:
    return [
        pytest.param(query, target, id=f"{name}-{target}")
        for name, query, only in CASES
        for target in (only or TARGETS)
    ]


@pytest.mark.parametrize(("query", "target"), _params())
def test_a_quoted_name_stays_quoted(query: str, target: str) -> None:
    (sql,) = asql.transpile(query, write=target, schema=SCHEMA)
    unquoted = [
        identifier.sql(target)
        for identifier in sqlglot.parse_one(sql, read=target).find_all(exp.Identifier)
        if identifier.this in ("Foo", "Bar") and not identifier.quoted
    ]
    assert not unquoted, sql


class TestATableNameIsFoldedLikeTheTarget:
    @pytest.mark.parametrize("written", ["select * rename (T.a as z)", "except T.a"])
    def test_an_unquoted_table_in_another_case_is_that_table(
        self, written: str
    ) -> None:
        (sql,) = asql.transpile(JOINED + written, write="duckdb")
        assert sql.startswith("SELECT t.* ")

    def test_a_quoted_one_is_not(self) -> None:
        with pytest.raises(ASQLError) as raised:
            asql.transpile(JOINED + "except `T`.a", write="duckdb")
        assert raised.value.code == "ERR-STAR-COLUMN-NEEDS-TABLE"


@pytest.mark.parametrize("target", TARGETS)
def test_a_group_key_through_fanout_protection_stays_quoted(target: str) -> None:
    # fanout: the key the re-aggregating stage carries out, and groups by.
    from tests.features.test_fanout_protection import _fanout_schema

    query = (
        "from order_items ?& orders on order_items.order_id = orders.order_id "
        "group by orders.`Region` ( sum(orders.shipping_cost) as ship )"
    )
    (sql,) = asql.transpile(
        query, write=target, schema=_fanout_schema(), fanout_protection=True
    )
    assert "__fanout_stage2" in sql
    unquoted = [
        identifier.sql(target)
        for identifier in sqlglot.parse_one(sql, read=target).find_all(exp.Identifier)
        if identifier.this == "Region" and not identifier.quoted
    ]
    assert not unquoted, sql
