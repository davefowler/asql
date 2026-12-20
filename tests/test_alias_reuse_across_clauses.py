"""An alias read again in the same query: in a grouping, a nested SELECT, a chain of
aliases, the clauses after the projection, and a later stage.

First found as the alias findings of the 2026-11-30 audit
(`ai_notes/audit-2026-11-30.md`: P2, P4, P5, P10, P31, P32).

DuckDB resolves a reference to an earlier alias itself, so running the SQL
compiled for PostgreSQL on DuckDB proves the result but not that PostgreSQL
would accept the statement. `assert_plain_sql` checks that part: on the syntax
tree, no projection, HAVING or ORDER BY expression may name an output alias
of its own SELECT; and the statement must run on SQLite, which has no such
references in a select list either.
"""

from __future__ import annotations

import sqlite3
import typing as t

import duckdb
import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.errors import ASQLCompilationError
from asql.schema import Column, Schema, Table

SETUP = """
create table orders (id int, user_id int, region varchar, amount int);
insert into orders values (1, 1, 'a', 10), (2, 1, 'a', 20), (3, 2, 'b', 5);
create table users (id int, country varchar, bonus int);
insert into users values (1, 'US', 100), (2, 'CA', 200), (3, 'US', 300);
"""


def compile_(query: str, write: str = "postgres", **settings: t.Any) -> str:
    return asql.transpile(query, write=write, **settings)[0]


def execute(sql: str, read: str = "postgres") -> list[tuple[t.Any, ...]]:
    """Run compiled SQL on DuckDB; rows in a stable order."""
    con = duckdb.connect()
    con.execute(SETUP)
    if read != "duckdb":
        sql = sqlglot.transpile(sql, read=read, write="duckdb")[0]
    return sorted(con.execute(sql).fetchall(), key=repr)


def run(
    query: str, write: str = "postgres", **settings: t.Any
) -> list[tuple[t.Any, ...]]:
    return execute(compile_(query, write, **settings), read=write)


def _own_columns(node: exp.Expr) -> t.Iterator[exp.Column]:
    """Unqualified columns under `node`, outside nested queries and aggregates."""
    if isinstance(node, exp.Column):
        if not node.table:
            yield node
        return
    if isinstance(node, (exp.Query, exp.AggFunc)):
        return
    for child in node.iter_expressions():
        yield from _own_columns(child)


def assert_plain_sql(sql: str, read: str = "postgres") -> None:
    """No SELECT of `sql` relies on its own output aliases."""
    for select in sqlglot.parse_one(sql, read=read).find_all(exp.Select):
        defined: set[str] = set()
        for projection in select.expressions:
            used = {column.name for column in _own_columns(projection)} & defined
            assert not used, f"{projection.sql()} reuses {used}: {sql}"
            if isinstance(projection, exp.Alias):
                defined.add(projection.alias)
        having = select.args.get("having")
        used = {c.name for c in _own_columns(having)} & defined if having else set()
        assert not used, f"HAVING names the output alias {used}: {sql}"
        order = select.args.get("order")
        for ordered in order.expressions if order else []:
            if isinstance(ordered.this, exp.Column):
                continue  # an output name alone is a valid sort key
            used = {c.name for c in _own_columns(ordered)} & defined
            assert not used, f"ORDER BY computes with the output alias {used}: {sql}"
    con = sqlite3.connect(":memory:")
    con.executescript(SETUP)
    con.execute(sqlglot.transpile(sql, read=read, write="sqlite")[0]).fetchall()


# P2 ---------------------------------------------------------------------------
class TestGroupedAliasReuse:
    def test_alias_mixed_with_another_aggregate(self) -> None:
        """P2: `total / count(*)` moved to a CTE over the grouped rows, where
        COUNT(*) had no GROUP BY (PostgreSQL rejects it; the count would be
        of groups, not rows)."""
        sql = compile_(
            "from orders group by region (sum(amount) as total, total / count(*) as avg)"
        )
        assert_plain_sql(sql)
        assert execute(sql) == [("a", 30, 15.0), ("b", 5, 5.0)]

    def test_aggregates_without_group_by(self) -> None:
        """The same split put SUM(amount) beside `*` in an ungrouped CTE."""
        sql = compile_(
            "from orders select sum(amount) as total, total / count(*) as avg"
        )
        assert_plain_sql(sql)
        assert execute(sql) == [(35, pytest.approx(35 / 3))]

    @pytest.mark.parametrize("write", ["postgres", "duckdb"])
    def test_alias_named_like_the_aggregated_column(self, write: str) -> None:
        """Inside an aggregate, `amount` is the column; outside, the alias.
        DuckDB alone would read the column in both places."""
        query = (
            "from orders group by region "
            "(sum(amount) as amount, avg(amount) as mean, amount * 2 as dbl)"
        )
        assert run(query, write) == [("a", 30, 15.0, 60), ("b", 5, 5.0, 10)]

    def test_window_over_an_aggregate_alias(self) -> None:
        sql = compile_(
            "from orders group by region "
            "(sum(amount) as total, total / sum(total) over () as share)"
        )
        assert_plain_sql(sql)
        assert execute(sql) == [
            ("a", 30, pytest.approx(30 / 35)),
            ("b", 5, pytest.approx(5 / 35)),
        ]

    def test_window_alias_inside_a_window_is_refused(self) -> None:
        """A grouped SELECT cannot be split and a window cannot nest."""
        with pytest.raises(ASQLCompilationError, match="following stage"):
            compile_(
                "from orders group by region (sum(amount) as total, "
                "row_number() over (order by total) as rn, sum(rn) over () as s)"
            )


# P4 ---------------------------------------------------------------------------
class TestAliasReuseInNestedSelects:
    def test_union_branches(self) -> None:
        sql = compile_(
            "from orders select amount as a, a * 2 as b "
            "union all from orders select amount as a, a * 3 as b"
        )
        assert_plain_sql(sql)
        assert execute(sql) == sorted(
            [(10, 20), (20, 40), (5, 10), (10, 30), (20, 60), (5, 15)], key=repr
        )

    def test_from_subquery(self) -> None:
        sql = compile_(
            "from (from orders select amount as a, a * 2 as b) as s select b"
        )
        assert_plain_sql(sql)
        assert execute(sql) == [(10,), (20,), (40,)]

    def test_in_subquery(self) -> None:
        sql = compile_(
            "from users where id in "
            "(from orders select user_id as u, u + 1 as v select v) select id"
        )
        assert_plain_sql(sql)
        assert execute(sql) == [(2,), (3,)]

    def test_cte_of_a_cte(self) -> None:
        sql = compile_(
            "from orders select amount as a, a * 2 as b stash as s "
            "from s select b + 1 as c, c * 2 as d"
        )
        assert_plain_sql(sql)
        assert execute(sql) == [(11, 22), (21, 42), (41, 82)]


# P5 ---------------------------------------------------------------------------
class TestAliasChainColumns:
    def test_qualified_column_beside_the_chain(self) -> None:
        """P5: the final SELECT read `o.id` from the chain's CTE."""
        sql = compile_(
            "from orders as o select o.id, o.amount * 2 as dbl, dbl + 1 as more"
        )
        assert_plain_sql(sql)
        assert execute(sql) == [(1, 20, 21), (2, 40, 41), (3, 10, 11)]

    def test_qualified_column_in_a_later_step_and_order_by(self) -> None:
        sql = compile_(
            "from orders as o & users as u on o.user_id = u.id "
            "select u.id as uid, o.amount * 2 as dbl, dbl + u.bonus as more "
            "order by o.id desc limit 2"
        )
        assert_plain_sql(sql)
        assert execute(sql) == [(1, 40, 140), (2, 10, 210)]

    def test_same_named_columns_of_two_tables(self) -> None:
        sql = compile_(
            "from orders as o & users as u on o.user_id = u.id "
            "select o.id, u.id, o.amount * 2 as dbl, dbl + u.id as more"
        )
        assert_plain_sql(sql)
        assert execute(sql) == [(1, 1, 20, 21), (2, 1, 40, 41), (3, 2, 10, 12)]

    @pytest.mark.parametrize("write", ["postgres", "duckdb"])
    def test_alias_shadowing_its_source_column(self, write: str) -> None:
        """P5: `SELECT *, amount * 2 AS amount` made two `amount` columns.
        The earlier alias wins on every target (DuckDB alone reads the column)."""
        query = "from orders select amount * 2 as amount, amount + 1 as more"
        assert run(query, write) == [(10, 11), (20, 21), (40, 41)]

    def test_later_alias_named_like_a_source_column(self) -> None:
        sql = compile_("from orders select id, amount * 2 as dbl, dbl + 1 as amount")
        assert_plain_sql(sql)
        assert execute(sql) == [(1, 20, 21), (2, 40, 41), (3, 10, 11)]

    def test_qualified_column_named_like_an_alias(self) -> None:
        sql = compile_(
            "from orders as o select o.amount * 2 as amount, amount + o.amount as both"
        )
        assert_plain_sql(sql)
        assert execute(sql) == [(10, 15), (20, 30), (40, 60)]

    def test_star_over_a_join_with_a_qualified_reference(self) -> None:
        """With `*` the chain cannot rename what it carries: the reference
        is replaced by its expression instead."""
        sql = compile_(
            "from orders as o & users as u on o.user_id = u.id "
            "select o.*, o.amount * 2 as dbl, dbl + u.bonus as more"
        )
        assert_plain_sql(sql)
        assert execute(sql) == [
            (1, 1, "a", 10, 20, 120),
            (2, 1, "a", 20, 40, 140),
            (3, 2, "b", 5, 10, 210),
        ]

    def test_correlated_subquery_in_a_later_step(self) -> None:
        sql = compile_(
            "from users as u select u.id, u.bonus * 2 as dbl, "
            "dbl + (select max(o.amount) from orders as o where o.user_id = u.id) as more"
        )
        assert_plain_sql(sql)
        assert execute(sql) == [(1, 200, 220), (2, 400, 405), (3, 600, None)]

    def test_unaliased_expression_using_an_alias(self) -> None:
        """Only aliased projections counted as references before."""
        sql = compile_("from orders select amount * 2 as dbl, dbl + id")
        assert_plain_sql(sql)
        assert "_alias0_1" not in sql  # the final SELECT computes it: one step
        assert execute(sql) == [(10, 13), (20, 21), (40, 42)]

    def test_volatile_alias_is_computed_once(self) -> None:
        """`random()` must not be written out again where its alias is used."""
        sql = compile_("from orders select random() as r, r - r as zero")
        assert sql.upper().count("RANDOM()") == 1
        assert [row[1] for row in execute(sql)] == [0.0, 0.0, 0.0]


# P31 --------------------------------------------------------------------------
class TestOutputAliasesInClauses:
    def test_having_names_an_aggregate_alias(self) -> None:
        """P31: PostgreSQL has no output names in HAVING."""
        sql = compile_(
            "from orders group by region (sum(amount) as total) having total > 6"
        )
        assert_plain_sql(sql)
        expected = sqlglot.parse_one(
            "SELECT region, SUM(amount) AS total FROM orders "
            "GROUP BY region HAVING SUM(amount) > 6",
            read="postgres",
        )
        assert sqlglot.parse_one(sql, read="postgres") == expected
        assert execute(sql) == [("a", 30)]

    def test_having_keeps_a_column_inside_an_aggregate(self) -> None:
        sql = compile_(
            "from orders group by region (sum(amount) as amount) having max(amount) > 6"
        )
        assert "HAVING MAX(amount) > 6" in sql
        assert execute(sql) == [("a", 30)]

    def test_order_by_an_expression_of_an_alias(self) -> None:
        """PostgreSQL takes an output name in ORDER BY only on its own."""
        sql = compile_(
            "from orders group by region (sum(amount) as total) order by total * -1"
        )
        assert_plain_sql(sql)
        con = duckdb.connect()
        con.execute(SETUP)
        assert con.execute(sql).fetchall() == [("a", 30), ("b", 5)]

    def test_duckdb_keeps_the_alias(self) -> None:
        sql = compile_(
            "from orders group by region (sum(amount) as total) having total > 6",
            write="duckdb",
        )
        assert "HAVING total > 6" in sql


# P10 --------------------------------------------------------------------------
class TestAutoNamedColumnInALaterStage:
    def test_reference_is_not_expanded_again(self) -> None:
        """P10: `sum_amount` in the second stage became SUM(amount) over the
        first stage's rows, which have no `amount`."""
        sql = compile_(
            "from orders group by region (sum(amount)) select region, sum_amount"
        )
        assert "SUM(" not in sql.split(")", 2)[-1], sql
        assert execute(sql) == [("a", 30), ("b", 5)]

    def test_shorthand_over_an_auto_named_column_still_expands(self) -> None:
        sql = compile_(
            "from orders group by region (sum(amount), #) "
            "group by num (max_sum_amount)",
            write="duckdb",
        )
        assert "MAX(sum_amount) AS max_sum_amount" in sql

    def test_shorthand_over_an_auto_named_column_with_no_group(self) -> None:
        """The stage read names its columns, and `max_sum_amount` is none of
        them: outside a group that is said, with the call to write."""
        with pytest.raises(ASQLCompilationError) as raised:
            compile_(
                "from orders group by region (sum(amount) as sum_amount, # as num) "
                "select max_sum_amount, num"
            )
        diagnostic = raised.value.diagnostic
        assert diagnostic is not None
        assert diagnostic.code == "ERR-SHORTHAND-OUTSIDE-GROUP"
        assert (
            diagnostic.fix is not None
            and "`max(sum_amount) as max_sum_amount`" in diagnostic.fix
        )

    def test_subquery_source(self) -> None:
        sql = compile_(
            "from (from orders group by region (sum(amount))) as s select region, sum_amount"
        )
        assert execute(sql) == [("a", 30), ("b", 5)]


# P32 --------------------------------------------------------------------------
def _schema() -> Schema:
    schema = Schema()
    for name, columns in {
        "users": ["id", "country", "bonus"],
        "orders": ["id", "user_id", "region", "amount"],
    }.items():
        schema.add_table(Table(name=name, columns={c: Column(name=c) for c in columns}))
    schema.infer_relationships()
    return schema


class TestAutoAliasCollisions:
    QUERY = (
        "from users & orders on users.id = orders.user_id "
        "group by users.country (# users, # orders)"
    )

    def test_two_entity_counts_get_different_names(self) -> None:
        """P32: both were `num_id`, the name of neither."""
        sql = compile_(self.QUERY, write="duckdb", schema=_schema())
        names = [p.alias_or_name for p in sqlglot.parse_one(sql, read="duckdb").selects]
        assert names == ["country", "num_users_id", "num_orders_id"]
        assert execute(sql, read="duckdb") == [("CA", 1, 1), ("US", 1, 2)]

    def test_the_names_are_usable_in_the_next_stage(self) -> None:
        sql = compile_(
            self.QUERY + " select country, num_orders_id",
            write="duckdb",
            schema=_schema(),
        )
        assert execute(sql, read="duckdb") == [("CA", 1), ("US", 2)]

    def test_a_lone_count_keeps_its_short_name(self) -> None:
        sql = compile_(
            "from users & orders on users.id = orders.user_id "
            "group by users.country (# orders)",
            write="duckdb",
            schema=_schema(),
        )
        assert "AS num_id" in sql

    def test_same_named_columns_of_two_tables(self) -> None:
        sql = compile_(
            "from users as u & orders as o on u.id = o.user_id select max(u.id), max(o.id)",
            write="duckdb",
        )
        names = [p.alias_or_name for p in sqlglot.parse_one(sql, read="duckdb").selects]
        assert names == ["max_u_id", "max_o_id"]
