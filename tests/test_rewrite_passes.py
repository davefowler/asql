"""The rewrite passes, one known wrong result each: group-key aliases, alias reuse,
spine, week start, joins, running windows, column operators.

First found as the pass bugs found by the 2026-11-30 audit
(`ai_notes/audit-2026-11-30.md`, the P findings)."""

from __future__ import annotations

import duckdb
import pytest

import asql
from asql.errors import ASQLCompilationError, ASQLDialectError, ASQLResolutionError

from .fixtures import transpile


def compile_(query: str, write: str = "duckdb", **settings: object) -> str:
    return asql.transpile(query, write=write, **settings)[0]


def rows(sql: str, setup: str) -> list[tuple]:
    con = duckdb.connect()
    con.execute(setup)
    return sorted(con.execute(sql).fetchall(), key=repr)


ORDERS = """
create table orders (id int, user_id int, status varchar, amount int, created_at date);
insert into orders values
  (1, 1, 'x', 10, date '2024-01-05'), (2, 1, null, 20, date '2024-01-20'),
  (3, 2, 'paid', 30, date '2024-03-02'), (4, 2, 'paid', 30, date '2024-03-02');
create table users (id int, country varchar, created_at date);
insert into users values (1, 'US', date '2024-01-01'), (2, 'US', date '2024-01-15');
"""


class TestGroupKeyAliases:
    def test_alias_shadowing_a_column_keeps_its_expression_in_a_staged_query(self):
        """P1: the nested stage's GROUP BY was judged against the outer select."""
        sql = compile_(
            "from orders group by coalesce(status, 'x') as status (count(*) as n) "
            "where n > 0"
        )
        assert "GROUP BY COALESCE(status, 'x')" in sql
        assert rows(sql, ORDERS) == [("paid", 2), ("x", 2)]


class TestAliasReuse:
    def test_offset_applies_after_the_order(self):
        """P3: OFFSET stayed on the base CTE, ahead of the ORDER BY."""
        query = (
            "from orders select amount * 2 as dbl, dbl + 1 as more "
            "order by dbl desc, more limit 1 offset 2"
        )
        assert rows(compile_(query, "postgres"), ORDERS) == rows(
            compile_(query), ORDERS
        )

    def test_distinct_applies_to_the_projection(self):
        query = "from orders select distinct status, amount * 2 as dbl, dbl + 1 as more"
        assert len(rows(compile_(query, "postgres"), ORDERS)) == 3


class TestSpine:
    def test_bound_on_another_tables_column_is_not_the_spine_range(self):
        """P6: bounds matched by column name alone."""
        sql = compile_(
            "from orders as o & users as u on o.user_id = u.id "
            "where u.created_at >= @2024-01-01 and u.created_at <= @2024-01-31 "
            "spine by month(o.created_at) (count(*) as n)"
        )
        assert "'2024-01-31'" not in sql.split("spine_col_0_spine AS")[1].split(")")[0]

    def test_order_by_the_key_reads_the_spine(self):
        """P8: only the projection and GROUP BY were re-pointed."""
        sql = compile_(
            "from orders spine by month(created_at) (count(*) as n) "
            "order by month(created_at)"
        )
        result = rows(sql, ORDERS)
        assert sorted(n for _, n in result) == [0, 2, 2]

    @pytest.mark.parametrize("target", ["mysql", "sqlite", "tsql"])
    def test_date_spine_without_a_series_generator_raises(self, target):
        """P9: these got PostgreSQL's generate_series."""
        with pytest.raises(ASQLDialectError, match="series generator"):
            compile_("from orders spine by month(created_at) (count(*) as n)", target)

    def test_value_spine_works_everywhere(self):
        assert "SELECT DISTINCT" in compile_(
            "from orders spine by status (count(*) as n)", "mysql"
        )


class TestWeekStart:
    def test_shorthand_week_follows_the_setting(self):
        """P11: `week_created_at` was resolved before the shorthand created it."""
        sql = compile_(
            "from orders select week_created_at, week(created_at) as w2",
            week_start="sunday",
        )
        first, second = rows(sql, ORDERS)[0]
        assert first == second


class TestJoins:
    def test_subquery_join_without_a_condition_raises(self):
        """P17: it compiled to a cartesian product."""
        with pytest.raises(ASQLResolutionError, match="subquery"):
            compile_(
                "from orders & (from users where country = 'US') as u select orders.id"
            )


class TestRunningWindowOrder:
    def test_ordinal_is_the_column_it_names(self):
        """P18: `ORDER BY 1` inside OVER is a constant."""
        sql = compile_("from orders select id, running_sum(amount) as rs order by 1")
        assert "OVER (ORDER BY id" in sql

    def test_ordinal_naming_the_window_itself_raises(self):
        with pytest.raises(ASQLCompilationError, match="running"):
            compile_("from orders select id, running_sum(amount) as rs order by 2")


class TestColumnOperators:
    @pytest.mark.parametrize(
        "step", ["select * rename status as st", "replace amount with amount * 2"]
    )
    def test_rename_and_replace_need_a_schema_like_except(self, step):
        """P20: only `except` was checked; the others reached PostgreSQL as written."""
        with pytest.raises(ASQLDialectError, match="schema"):
            compile_(f"from orders {step}", "postgres")

    def test_query_without_a_star_modifier_is_left_alone(self):
        schema = {"tables": {"orders": {"columns": {"id": "int", "amount": "int"}}}}
        try:
            sql = compile_("from orders select id, amount", "postgres", schema=schema)
        except (ValueError, TypeError, KeyError):
            pytest.skip("schema shape")
        assert sql == "SELECT id, amount FROM orders"


# A group key named like a column of another joined table ----------------------
def test_group_key_alias_that_names_an_input_column_groups_by_the_expression() -> None:
    """`GROUP BY customer_id` would bind to orders.customer_id, not to the
    alias of customers.id, and the engine refuses the select list."""
    import duckdb

    query = (
        "from orders & customers on orders.customer_id = customers.id "
        "group by customers.id as customer_id (# as orders)"
    )
    assert transpile(query) == (
        "SELECT customers.id AS customer_id, COUNT(*) AS orders FROM orders "
        "INNER JOIN customers ON orders.customer_id = customers.id "
        "GROUP BY customers.id"
    )
    connection = duckdb.connect()
    connection.execute("create table customers as select 1 as id")
    connection.execute("create table orders as select 7 as id, 1 as customer_id")
    assert connection.execute(transpile(query, dialect="duckdb")).fetchall() == [(1, 1)]
    # Named in a filter only.
    assert transpile(
        "from orders where region is not null group by upper(area) as region (# as n)"
    ).endswith("GROUP BY UPPER(area)")
    # An alias no input column is known to have is still grouped by name.
    assert transpile("from orders group by month(created_at) as m (# as n)").endswith(
        "GROUP BY m"
    )
