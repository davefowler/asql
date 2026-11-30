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


class TestDefinitionBodiesFollowSettings:
    """F3: the body of a `plugin.macro` or `plugin.define` definition is
    parsed with the settings of the query that calls it, not with those of
    whichever query used the plugin first."""

    QUERY = "from t where recent(d)"

    @staticmethod
    def _plugin(kind: str) -> Plugin:
        plugin = Plugin(f"f3_{kind}")
        if kind == "macro":
            plugin.macro("recent(d)", "d > 7 days ago")
        elif kind == "define":
            plugin.define("def recent(d) = d > 7 days ago")
        else:
            plugin.define("def late(d) = d > 7 days ago\ndef recent(d) = late(d)")
        return plugin

    @pytest.mark.parametrize("kind", ["macro", "define", "nested"])
    def test_a_setting_passed_after_the_first_use(self, kind):
        plugin = self._plugin(kind)
        first = compile_(self.QUERY, plugins=[plugin])
        assert "CURRENT_TIMESTAMP" in first
        as_date = compile_(self.QUERY, plugins=[plugin], relative_date_type="date")
        assert "CURRENT_DATE" in as_date and "CURRENT_TIMESTAMP" not in as_date
        again = compile_(self.QUERY, plugins=[plugin])
        assert again == first

    @pytest.mark.parametrize("kind", ["macro", "define", "nested"])
    def test_an_inline_set(self, kind):
        plugin = self._plugin(kind)
        compile_(self.QUERY, plugins=[plugin])
        as_date = compile_(
            "SET relative_date_type = 'date';\n" + self.QUERY, plugins=[plugin]
        )
        assert "CURRENT_DATE" in as_date and "CURRENT_TIMESTAMP" not in as_date

    def test_a_set_keeps_the_definitions_of_the_query(self):
        plugin = self._plugin("define")
        sql = compile_(
            "def old(d) = not recent(d)\n"
            "SET relative_date_type = 'date';\n"
            "from t where old(d) or recent(d)",
            plugins=[plugin],
        )
        # `old` was written before the SET and keeps what it meant there.
        assert sql.count("CURRENT_TIMESTAMP") == 1
        assert sql.count("CURRENT_DATE") == 1

    def test_a_mistake_in_a_definition_is_still_reported_on_loading(self):
        plugin = Plugin("f3_bad")
        plugin.define("def broken(a) = a +")
        with pytest.raises(Exception, match="broken|expression|Unexpected"):
            ASQL.with_plugins([plugin])

    def test_a_macro_and_a_definition_can_call_each_other(self):
        plugin = Plugin("f3_mixed")
        plugin.define("def late(d) = d > 7 days ago")
        plugin.macro("recent(d)", "late(d)")
        plugin.define("def very_recent(d) = recent(d) and d > 1 days ago")
        query = "from t where very_recent(d)"
        assert compile_(query, plugins=[plugin]).count("CURRENT_TIMESTAMP") == 2
        as_date = compile_(query, plugins=[plugin], relative_date_type="date")
        assert as_date.count("CURRENT_DATE") == 2 and "late" not in as_date.lower()

    def test_a_dialect_instance_follows_its_settings(self):
        plugin = self._plugin("define")
        dialect = ASQL.with_plugins([plugin])()
        first = asql.transpile(self.QUERY, read=dialect)[0]
        assert asql.transpile(self.QUERY, read=dialect)[0] == first
        assert "CURRENT_TIMESTAMP" in first
        other = ASQL.with_plugins([plugin])(relative_date_type="date")
        assert "CURRENT_DATE" in asql.transpile(self.QUERY, read=other)[0]


class TestStepDefinitionBodies:
    """L17: a step-shaped `def` may start with any step: one whose word is a
    SQL keyword token (`rename`, `replace`, `number`), or another step def."""

    @pytest.mark.parametrize(
        ("defined", "written"),
        [
            ("def r(x) = rename x as y\nfrom t r(a)", "from t rename a as y"),
            (
                "def bump(x) = replace x with x + 1\nfrom t bump(a)",
                "from t replace a with a + 1",
            ),
            (
                "def bump(x, y) = replace x with x + 1, y with 0\nlimit 3\nfrom t bump(a, b)",
                "from t replace a with a + 1, b with 0 limit 3",
            ),
            ("def numbered(x) = number by x\nfrom t numbered(a)", "from t number by a"),
            (
                "def numbered(x) = number by -x as n\nwhere n = 1\nfrom t numbered(a)",
                "from t number by -a as n where n = 1",
            ),
            (
                "def big(x) = where x > 1\ndef top(x) = big(x) limit 3\nfrom t top(a)",
                "from t where a > 1 limit 3",
            ),
            (
                "def big(x) = where x > 1\n"
                "def top(x) = big(x) order by -x\n"
                "def top3(x) = top(x) limit 3\n"
                "from t top3(a)",
                "from t where a > 1 order by -a limit 3",
            ),
            (
                "def bump(x) = replace x with x + 1\nwith c as (from t) from c bump(a)",
                "with c as (from t) from c replace a with a + 1",
            ),
        ],
    )
    def test_expands_to_the_steps_written_out(self, defined, written):
        assert compile_(defined) == compile_(written)

    def test_a_plugin_step_definition_can_start_another(self):
        plugin = Plugin("l17")
        plugin.define("def big(x) = where x > 1\ndef top(x) = big(x) limit 3")
        assert compile_("from t top(a)", plugins=[plugin]) == compile_(
            "from t where a > 1 limit 3"
        )

    @pytest.mark.parametrize(
        ("defined", "written"),
        [
            # A keyword that is called, or that is a column, is an expression.
            (
                "def f(x) = replace(x, 'a', 'b')\nfrom t select f(a) as r",
                "from t select replace(a, 'a', 'b') as r",
            ),
            (
                "def f(x) = number + x\nfrom t select f(a) as r",
                "from t select (number + a) as r",
            ),
            (
                "def f(x) = rank() over (order by x)\nfrom t select f(a) as r",
                "from t select rank() over (order by a) as r",
            ),
        ],
    )
    def test_expression_definitions_are_still_expressions(self, defined, written):
        assert same_sql(compile_(defined), compile_(written))

    def test_step_definitions_cannot_call_each_other_in_a_circle(self):
        query = (
            "def first_one() = limit 1 second_one()\n"
            "def second_one() = limit 1 first_one()\n"
            "from t first_one()"
        )
        with pytest.raises(ASQLCompilationError, match="call"):
            compile_(query)


T = """
create table t (a int, b int);
insert into t values (1, 10), (2, 20), (3, 30), (4, 40);
create table u (a int);
insert into u values (7), (8);
"""


class TestSelectFirstClauseAfterLimit:
    """L20: sqlglot reads the clauses of a SELECT in any order, so `limit 2
    where a > 1` after a SELECT-first query became WHERE ... LIMIT. A clause
    written after the limit is a pipeline step: it reads the limited rows."""

    def test_where_filters_the_limited_rows(self):
        # DuckDB keeps insertion order for a small table: rows 1 and 2.
        assert rows("select a from t limit 2 where a > 1", T) == [(2,)]
        assert rows("select a from t limit 2 where a > 1", T) == rows(
            "from t select a limit 2 where a > 1", T
        )

    @pytest.mark.parametrize(
        ("select_first", "pipeline"),
        [
            (
                "select a from t limit 2 where a > 1",
                "from t select a limit 2 where a > 1",
            ),
            (
                "select a, b from t order by a limit 3 where b > 10 order by -a",
                "from t select a, b order by a limit 3 where b > 10 order by -a",
            ),
            (
                "select a from t offset 2 where a > 3",
                "from t select a offset 2 where a > 3",
            ),
            (
                "select a from t limit 3 order by -a",
                "from t select a limit 3 order by -a",
            ),
            (
                "select a from t limit 3 group by a (count(*) as n)",
                "from t select a limit 3 group by a (count(*) as n)",
            ),
            (
                "select a from t limit 2 where a > 1 stash as x from x where a < 5",
                "from t select a limit 2 where a > 1 stash as x from x where a < 5",
            ),
        ],
    )
    def test_reads_as_the_pipeline_does(self, select_first, pipeline):
        assert same_sql(compile_(select_first), compile_(pipeline))

    def test_in_a_subquery(self):
        result = rows("from (select a from t limit 2 where a > 1) as s", T)
        assert result == [(2,)]
        result = rows(
            "from t where a in (select a from t limit 2 where a > 1) select a", T
        )
        assert result == [(2,)]

    def test_in_a_cte(self):
        result = rows(
            "with c as (select a from t limit 2 where a > 1) from c select a", T
        )
        assert result == [(2,)]

    def test_sql_order_is_left_alone(self):
        for query in (
            "select a from t where a > 1 limit 2",
            "select a from t where a > 1 limit 2 offset 1",
            "select a from t group by a having a > 1 limit 2",
            "select a from t limit (select max(a) as m from u where a > 2)",
            "select a from (select a from t limit 2) as s where a > 1",
        ):
            assert same_sql(compile_(query), query)

    def test_after_a_set_operation_it_is_ambiguous(self):
        # `limit` binds to the union in SQL; the `where` could be read either way.
        with pytest.raises(sqlglot.errors.ParseError, match="parenthes"):
            compile_("select a from t union all select a from u limit 2 where a > 1")

    def test_a_step_after_a_cte_body_is_not_a_step_of_the_body(self):
        result = rows("with c as (select a from t) from c rename a as z limit 1", T)
        assert result == [(1,)]


EMPLOYEES = """
create schema hr;
create table employees (id int, manager_id int, name text, dept_id int);
insert into employees values
  (1, null, 'ann', 1), (2, 1, 'bo', 1), (3, 2, 'cy', 2), (4, 1, 'di', 2),
  (5, null, 'ed', 2);
create table hr.employees as select * from employees;
create table depts (dept_id int, dept text);
insert into depts values (1, 'eng'), (2, 'ops');
"""


class TestRecurseKeepsTheQuerySoFar:
    """L6: `recurse` walks the table the pipeline reads, starting from the
    rows its `where` keeps. It was rebuilt from the bare table name and the
    first WHERE found, which lost the schema, the alias and earlier stages."""

    def test_schema_and_alias(self):
        query = "from hr.employees as e where e.id = 1 recurse(manager_id) select id, _level order by id"
        assert "hr.employees" in compile_(query)
        assert rows(query, EMPLOYEES) == [(1, 1), (2, 2), (3, 3), (4, 2)]

    def test_table_qualified_filter_without_an_alias(self):
        query = "from employees where employees.id = 2 recurse(manager_id) select id order by id"
        assert rows(query, EMPLOYEES) == [(2,), (3,)]

    def test_an_earlier_stage_is_kept(self):
        query = (
            "from employees extend upper(name) as shout where id = 2 "
            "recurse(manager_id) select id, shout order by id"
        )
        assert rows(query, EMPLOYEES) == [(2, "BO"), (3, "CY")]

    def test_a_stashed_stage_is_kept(self):
        query = (
            "from employees where dept_id = 1 or id = 3 stash as some\n"
            "from some where id = 1 recurse(manager_id) select id order by id"
        )
        assert rows(query, EMPLOYEES) == [(1,), (2,), (3,)]

    def test_the_whole_table_without_a_where(self):
        query = "from employees recurse(manager_id, 1) select id order by id"
        assert rows(query, EMPLOYEES) == [(1,), (2,), (3,), (4,), (5,)]

    def test_max_depth(self):
        query = (
            "from employees where id = 1 recurse(manager_id, 2) select id order by id"
        )
        assert rows(query, EMPLOYEES) == [(1,), (2,), (4,)]

    def test_the_filter_of_a_subquery_is_not_the_starting_point(self):
        query = (
            "from employees where id in (from depts where dept = 'eng' select dept_id) "
            "recurse(manager_id) select id order by id"
        )
        assert rows(query, EMPLOYEES) == [(1,), (2,), (3,), (4,)]

    def test_steps_after_it_read_its_rows(self):
        query = (
            "from employees where id = 1 recurse(manager_id)\n"
            "& depts on _recurse_employees.dept_id = depts.dept_id\n"
            "where dept = 'ops' select id order by id"
        )
        assert rows(query, EMPLOYEES) == [(3,), (4,)]

    def test_two_recursions_get_two_names(self):
        query = (
            "from employees where id = 2 recurse(manager_id) select id stash as below\n"
            "from employees where id = 1 recurse(manager_id, 2)\n"
            "where id not in (from below select id) select id order by id"
        )
        assert rows(query, EMPLOYEES) == [(1,), (4,)]

    def test_in_a_set_operation(self):
        query = (
            "from employees where id = 2 recurse(manager_id) select id\n"
            "union all\n"
            "from employees where id = 5 select id"
        )
        assert sorted(rows(query, EMPLOYEES)) == [(2,), (3,), (5,)]

    @pytest.mark.parametrize(
        ("query", "says"),
        [
            (
                "from employees & depts on employees.dept_id = depts.dept_id "
                "where dept = 'eng' recurse(manager_id)",
                "join after",
            ),
            (
                "from employees where id = 1 select id, manager_id recurse(manager_id)",
                "select",
            ),
            ("from employees where id = 1 order by id recurse(manager_id)", "order by"),
            ("from employees where id = 1 distinct recurse(manager_id)", "distinct"),
            (
                "from employees per dept_id first by id recurse(manager_id)",
                "per",
            ),
            (
                "from (from employees where dept_id = 1) as e where id = 1 recurse(manager_id)",
                "stash as",
            ),
        ],
    )
    def test_a_shape_it_cannot_keep_raises(self, query, says):
        with pytest.raises(ASQLCompilationError, match=says):
            compile_(query)

    @pytest.mark.parametrize(
        "query",
        [
            "from employees where id = 1 recurse(manager_id) where _level > 1 select id where id > 3",
            "from employees where id = 1 recurse(manager_id) extend _level * 2 as twice",
            "from employees where dept_id = 1 stash as some\nfrom some where id = 1 recurse(manager_id)",
            "from employees where id = 1 recurse(manager_id) stash as tree\nfrom tree where id > 1",
            "from employees where id = 2 recurse(manager_id) select id\nunion all\nfrom employees select id",
        ],
    )
    def test_the_with_stays_recursive(self, query):
        # Postgres and MySQL reject a self-referencing CTE without the keyword.
        assert compile_(query, write="postgres").startswith("WITH RECURSIVE ")
        rows(query, EMPLOYEES)
