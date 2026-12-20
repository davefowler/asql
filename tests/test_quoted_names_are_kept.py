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


class TestAQuotedNameWhereAStageIsReadInOrder:
    """A quoted name in the functions that also keep the order of a
    stage's rows: each node is built from the identifier as written, and
    the stage is still read in order (the ORDER BY written again where it
    is read, by the names of the stage's columns)."""

    @staticmethod
    def _rows(query: str) -> tuple[list[str], list[tuple[t.Any, ...]]]:
        import duckdb

        con = duckdb.connect()
        con.sql(
            "create table t as select * from (values (3, 30), (1, 10), (2, 20)) v(x, y)"
        )
        con.sql('create table "My T" as select * from t')
        con.sql(
            "create table u as select * from (values (1, 'a'), (2, 'b')) v(x, label)"
        )
        (sql,) = asql.transpile(query, write="duckdb")
        result = con.sql(sql)
        return result.columns, result.fetchall()

    def test_stash_as_a_quoted_name_of_rows_in_order(self) -> None:
        # `stash` (asql/stdlib/pipeline.py): the stage keeps the name as
        # written, and the step after it reads its rows in their order.
        query = "from t order by x select -x as z, x, y stash as `My S` where y > 10"
        assert self._rows(query) == (["z", "x", "y"], [(-2, 2, 20), (-3, 3, 30)])
        (sql,) = asql.transpile(query, write="postgres")
        tree = sqlglot.parse_one(sql, read="postgres")
        names = [
            identifier
            for identifier in tree.find_all(exp.Identifier)
            if identifier.this == "My S"
        ]
        assert names and all(name.quoted for name in names), sql
        assert 'ORDER BY "My S".x' in sql

    def test_stash_of_rows_sorted_by_a_column_they_lose(self) -> None:
        query = "from t order by x select -x as x, y stash as `My S` where y > 10"
        with pytest.raises(ASQLError, match="ERR-ORDER-NOT-KEPT"):
            asql.transpile(query, write="duckdb")

    def test_a_quoted_stash_is_read_by_name_after_it(self) -> None:
        # Another pipeline: the stash is a table to it, in no order.
        query = (
            "from t order by x select -x as x, y stash as `My S`\n"
            "from `My S` where `My S`.y > 10"
        )
        assert sorted(self._rows(query)[1]) == [(-3, 30), (-2, 20)]

    def test_a_star_less_a_quoted_column_under_a_limit(self) -> None:
        # The star override of the parser: names are compared as the
        # target folds them and the exclusions kept as written, and the
        # SELECT is read in the order of the rows before it.
        query = "from t order by x limit 2 select * except (`Y`), x + 1 as x"
        (sql,) = asql.transpile(query, write="duckdb")
        lists = [
            {(c.name, c.this.quoted) for c in star.args["except_"]}
            for star in sqlglot.parse_one(sql, read="duckdb").find_all(exp.Star)
            if star.args.get("except_")
        ]
        assert {("Y", True), ("x", False)} in lists, sql
        assert self._rows(query) == (["x"], [(2,), (3,)])

    def test_a_quoted_table_on_both_sides_of_a_set_operation(self) -> None:
        # `parse_set_operation`: each side's order ends there, and the
        # sides keep the names they wrote.
        query = "from `My T` order by x limit 2 union all from `My T` where x > 2"
        columns, rows = self._rows(query)
        assert columns == ["x", "y"] and sorted(rows) == [(1, 10), (2, 20), (3, 30)]
        (sql,) = asql.transpile(query, write="postgres")
        assert sql.count('FROM "My T"') == 2 and sql.count("ORDER BY") == 1

    def test_a_where_before_a_join_to_a_quoted_subquery_in_order(self) -> None:
        # `auto_qualify._collect_joined_tables`: the source's name as the
        # query reads it, for a source that is a subquery.
        query = (
            "from (from t order by x limit 2) as `My S` where y > 10 "
            "& u on `My S`.x = u.x select `My S`.x, label"
        )
        assert self._rows(query) == (["x", "label"], [(2, "b")])
        (sql,) = asql.transpile(query, write="postgres")
        assert 'WHERE "My S".y > 10' in sql
