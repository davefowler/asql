"""`def name(params) = expression`: functions defined in the query file."""

from __future__ import annotations

import json
import re
import time
import typing as t

import duckdb
import pytest
import sqlglot

import asql
from asql.core import Plugin
from asql.core.provenance import origin_of
from asql.dialect import ASQL
from asql.errors import ASQLCompilationError
from asql.json_schema import json_to_asql


def compile_one(query: str, write: str = "duckdb") -> str:
    (sql,) = asql.transpile(query, write=write)
    return sql


def same(sql: str, expected: str, dialect: str = "duckdb") -> bool:
    """Compare meaning, ignoring redundant parentheses."""

    def tree(text: str) -> sqlglot.exp.Expr:
        parsed = sqlglot.parse_one(text, read=dialect)
        for paren in list(parsed.find_all(sqlglot.exp.Paren)):
            paren.replace(paren.this)
        return parsed

    return tree(sql) == tree(expected)


class TestExpansion:
    def test_definition_expands_at_the_call(self):
        sql = compile_one(
            "def safe_divide(a, b) = a / nullif(b, 0)\n"
            "from t select safe_divide(x, y) as r"
        )
        assert same(sql, "SELECT x / NULLIF(y, 0) AS r FROM t")

    def test_definition_emits_no_statement(self):
        assert asql.transpile("def f(a) = a + 1") == []
        assert len(asql.transpile("def f(a) = a + 1; from t select f(x) as y")) == 1

    def test_an_argument_stays_one_operand(self):
        sql = compile_one(
            "def safe_divide(a, b) = a / nullif(b, 0)\n"
            "from t select safe_divide(x + 1, y - 1) as r"
        )
        assert "(x + 1) / NULLIF((y - 1), 0)" in sql

    def test_a_call_stays_one_operand(self):
        # 2 * (x / y), not (2 * x) / y: the two differ under integer division.
        sql = compile_one("def ratio(a, b) = a / b\nfrom t select 2 * ratio(x, y) as r")
        assert "2 * (x / y)" in sql

    def test_definitions_can_use_earlier_definitions(self):
        sql = compile_one(
            "def safe_divide(a, b) = a / nullif(b, 0)\n"
            "def pct(a, b) = 100 * safe_divide(a, b)\n"
            "from t select pct(x, y) as p"
        )
        assert same(sql, "SELECT 100 * (x / NULLIF(y, 0)) AS p FROM t")

    def test_body_may_use_asql_syntax(self):
        sql = compile_one(
            "def is_recent(d) = d > 7 days ago\nfrom t where is_recent(created_at)",
            write="postgres",
        )
        assert "created_at > CURRENT_TIMESTAMP - INTERVAL '7 DAY'" in sql

    def test_zero_parameters(self):
        sql = compile_one("def cutoff() = 100\nfrom t where amount > cutoff()")
        assert sql == "SELECT * FROM t WHERE amount > 100"

    def test_definition_applies_to_every_later_statement(self):
        first, second = asql.transpile(
            "def double(x) = x * 2; from t select double(a) as d; from u select double(b) as d"
        )
        assert "a * 2" in first and "b * 2" in second

    def test_parameters_are_case_insensitive_and_scoped_to_the_body(self):
        sql = compile_one("def f(Amount) = amount * 2\nfrom t select f(x) as y, amount")
        assert sql == "SELECT (x * 2) AS y, amount FROM t"

    def test_a_qualified_or_quoted_name_is_a_column_not_a_parameter(self):
        sql = compile_one("def f(a) = a + t.a + `a`\nfrom t select f(x) as y")
        assert 'x + t.a + "a"' in sql

    def test_works_in_every_clause(self):
        sql = compile_one(
            "def net(a, b) = a - b\n"
            "from orders where net(amount, refund) > 0\n"
            "group by region ( sum(net(amount, refund)) as net_revenue )\n"
            "order by -net_revenue"
        )
        assert "WHERE (amount - refund) > 0" in sql
        assert "SUM((amount - refund)) AS net_revenue" in sql

    def test_a_column_named_def_is_still_a_column(self):
        assert compile_one("from t select def, x") == "SELECT def, x FROM t"

    @pytest.mark.parametrize("target", ["duckdb", "postgres", "bigquery", "snowflake"])
    def test_same_definition_on_every_target(self, target: str):
        sql = compile_one(
            "def safe_divide(a, b) = a / nullif(b, 0)\n"
            "from t select safe_divide(x, y) as r",
            write=target,
        )
        assert "NULLIF(y, 0)" in sql


class TestTableShape:
    def test_a_subquery_body_is_a_parameterized_source(self):
        sql = compile_one(
            "def big_orders(n) = (from orders where amount > n)\n"
            "from big_orders(100) select id"
        )
        # Named after the definition: a derived table needs an alias on most
        # warehouses.
        assert sql == (
            "SELECT id FROM (SELECT * FROM orders WHERE amount > 100) AS big_orders"
        )

    def test_an_explicit_alias_is_kept(self):
        sql = compile_one(
            "def big_orders(n) = (from orders where amount > n)\n"
            "from big_orders(100) as b select b.id"
        )
        assert sql.endswith("AS b")

    def test_a_subquery_body_works_in_a_condition(self):
        sql = compile_one(
            "def big_spenders(n) = (from orders where amount > n select customer_id)\n"
            "from customers where id in big_spenders(100)"
        )
        assert same(
            sql,
            "SELECT * FROM customers WHERE id IN "
            "(SELECT customer_id FROM orders WHERE amount > 100)",
        )


class TestErrors:
    def test_wrong_argument_count(self):
        with pytest.raises(
            ASQLCompilationError, match=r"f\(\) takes 2 arguments \(a, b\), got 1"
        ):
            asql.transpile("def f(a, b) = a + b\nfrom t select f(1)")

    def test_self_reference(self):
        with pytest.raises(ASQLCompilationError, match="cannot call itself"):
            asql.transpile("def f(a) = f(a) + 1\nfrom t select f(x)")

    def test_redefining_an_asql_function(self):
        with pytest.raises(
            ASQLCompilationError, match="`year` is already one of ASQL's own functions"
        ):
            asql.transpile("def year(x) = x\nfrom t")

    def test_defining_twice(self):
        with pytest.raises(ASQLCompilationError, match="`f` is already defined"):
            asql.transpile("def f(a) = a\ndef f(b) = b\nfrom t")

    def test_duplicate_parameter(self):
        with pytest.raises(ASQLCompilationError, match="duplicate parameter"):
            asql.transpile("def f(a, a) = a\nfrom t")

    def test_missing_equals(self):
        with pytest.raises(sqlglot.errors.ParseError, match="Expected `=` after"):
            asql.transpile("def f(a) a + 1\nfrom t")

    def test_a_definition_does_not_leak_into_the_next_call(self):
        asql.transpile("def only_here(a) = a + 1\nfrom t select only_here(x) as y")
        assert "ONLY_HERE(x)" in compile_one("from t select only_here(x) as y")

    def test_a_plain_sql_function_can_be_given_a_definition(self):
        # sqlglot knows SAFE_DIVIDE (BigQuery); the file's definition wins.
        sql = compile_one(
            "def safe_divide(a, b) = a / nullif(b, 0)\n"
            "from t select safe_divide(x, y) as r",
            write="bigquery",
        )
        assert "SAFE_DIVIDE" not in sql


class TestVisualRoundTrip:
    QUERY = (
        "def safe_divide(a, b) = a / nullif(b, 0)\n"
        "from orders\n"
        "group by region ( sum(amount) as revenue, sum(refunds) as refunds )\n"
        "extend safe_divide(refunds, revenue) as refund_rate"
    )

    def test_json_spells_the_call_and_carries_the_definition(self):
        (text,) = sqlglot.transpile(self.QUERY, read="asql", write="visual_asql")
        pipelines = json.loads(text)
        assert pipelines[0]["definitions"] == [
            "def safe_divide(a, b) = a / nullif(b, 0)"
        ]
        assert "safe_divide(refunds, revenue)" in text

    def test_json_to_asql_reproduces_the_definition(self):
        (text,) = sqlglot.transpile(self.QUERY, read="asql", write="visual_asql")
        back = json_to_asql(json.loads(text))
        assert back.startswith("def safe_divide(a, b) = a / nullif(b, 0)\n")
        assert asql.transpile(back) == asql.transpile(self.QUERY)

    @pytest.mark.parametrize(
        ("definition", "call"),
        [
            # The body is itself a remembered call: the definition's call is
            # what was written, not the body's (PR #34 review).
            ("def f(x) = month(x)", "f(d)"),
            ("def f(x) = slugify(month(x))", "f(d)"),
            ("def f(x) = days_since(x)", "f(d)"),
            ("def same(x) = x", "same(month(d))"),
            ("def f(x) = month(x)\ndef g(x) = f(x)", "g(d)"),
        ],
    )
    def test_a_body_that_is_a_call_round_trips_as_the_definitions_call(
        self, definition, call
    ):
        query = f"{definition}\nfrom t select {call} as m"
        (text,) = sqlglot.transpile(query, read="asql", write="visual_asql")
        back = json_to_asql(json.loads(text))
        assert back.startswith(definition + "\n")
        assert f"select {call} as m" in back
        assert asql.transpile(back) == asql.transpile(query)


class TestStepShape:
    """`def name(params) = <pipeline steps>`, used as `name(args)` in a pipeline."""

    def test_a_step_body_is_used_as_a_step(self):
        sql = compile_one(
            "def dedupe(keys, o) = per keys first by o\n"
            "from orders dedupe(customer_id, -created_at)"
        )
        assert sql == (
            "SELECT * FROM orders QUALIFY ROW_NUMBER() OVER "
            "(PARTITION BY customer_id ORDER BY created_at DESC) = 1"
        )

    def test_a_bracketed_argument_is_a_list(self):
        sql = compile_one(
            "def dedupe(keys, o) = per keys first by o\n"
            "from orders dedupe([customer_id, region], -created_at)"
        )
        assert "PARTITION BY customer_id, region" in sql

    def test_an_expression_argument_stays_one_operand(self):
        sql = compile_one("def over(n) = where amount > n * 2\nfrom orders over(1 + 1)")
        assert sql == "SELECT * FROM orders WHERE amount > (1 + 1) * 2"

    def test_several_steps_in_one_body(self):
        sql = compile_one(
            "def top_by(key, n) = group by key ( sum(amount) as total ) "
            "order by -total limit n\n"
            "from orders where status = 'paid' top_by(region, 3)"
        )
        assert sql == (
            "SELECT region, SUM(amount) AS total FROM orders WHERE status = 'paid' "
            "GROUP BY region ORDER BY total DESC LIMIT 3"
        )

    def test_expanded_steps_are_staged_like_written_ones(self):
        # After an aggregate block, `where` reads the grouped rows from a CTE.
        sql = compile_one(
            "def over(n) = where total > n\n"
            "from orders group by region ( sum(amount) as total ) over(100)"
        )
        assert sql == (
            "WITH __tmp1 AS (SELECT region, SUM(amount) AS total FROM orders "
            "GROUP BY region) SELECT * FROM __tmp1 WHERE total > 100"
        )

    def test_used_more_than_once(self):
        sql = compile_one(
            "def over(n) = where amount > n\n"
            "from orders over(1) select id, amount over(2)"
        )
        assert "WHERE amount > 1" in sql and "WHERE amount > 2" in sql

    def test_no_parameters(self):
        sql = compile_one("def paid() = where status = 'paid'\nfrom orders paid()")
        assert sql == "SELECT * FROM orders WHERE status = 'paid'"

    def test_a_join_as_a_step(self):
        sql = compile_one(
            "def with_customer() = & customers on orders.customer_id = customers.id\n"
            "from orders with_customer() select orders.id, customers.name"
        )
        assert "INNER JOIN customers ON orders.customer_id = customers.id" in sql

    def test_expression_and_step_definitions_together(self):
        sql = compile_one(
            "def net(a, b) = a - b\n"
            "def profitable(floor) = where net(amount, cost) > floor\n"
            "from orders profitable(10)"
        )
        assert sql == "SELECT * FROM orders WHERE (amount - cost) > 10"

    def test_a_step_keyword_followed_by_a_parenthesis_is_an_expression(self):
        assert compile_one(
            "def left2(s) = left(s, 2)\nfrom t select left2(name) as n"
        ) == ("SELECT LEFT(name, 2) AS n FROM t")

    def test_the_name_is_not_read_as_a_table_alias(self):
        sql = compile_one(
            "def paid() = where status = 'paid'\nfrom orders paid() select id"
        )
        assert sql == "SELECT id FROM orders WHERE status = 'paid'"

    def test_wrong_argument_count(self):
        with pytest.raises(
            ASQLCompilationError, match=r"over\(\) takes 1 argument \(n\), got 2"
        ):
            asql.transpile("def over(n) = where a > n\nfrom t over(1, 2)")

    def test_needs_parentheses_at_the_use(self):
        with pytest.raises(
            sqlglot.errors.ParseError, match="Expected `\\(` after `paid`"
        ):
            asql.transpile("def paid() = where status = 'paid'\nfrom orders paid")

    def test_self_reference(self):
        with pytest.raises(ASQLCompilationError, match="cannot call itself"):
            asql.transpile("def over(n) = where a > n over(1)\nfrom t")

    def test_cannot_take_a_built_in_step_name(self):
        with pytest.raises(
            ASQLCompilationError, match="already one of ASQL's own pipeline steps"
        ):
            asql.transpile("def where(n) = limit n\nfrom t")

    def test_does_not_leak_into_the_next_call(self):
        asql.transpile("def paid() = where status = 'paid'\nfrom orders paid()")
        assert asql.transpile("from orders paid") == ["SELECT * FROM orders AS paid"]

    def test_round_trips_through_the_visual_json(self):
        query = (
            "def dedupe(keys, o) = per keys first by o\n"
            "from orders where amount > 1 dedupe(customer_id, -created_at)"
        )
        (text,) = sqlglot.transpile(query, read="asql", write="visual_asql")
        back = json_to_asql(json.loads(text))
        assert asql.transpile(back) == asql.transpile(query)


def _doubling(levels: int, body: str) -> str:
    """`def f0(x) = x + 1`, then `levels` definitions each using the one
    before it as `body` says (`{p}` is that definition's name)."""
    lines = ["def f0(x) = x + 1"]
    lines += [
        f"def f{i}(x) = " + body.format(p=f"f{i - 1}") for i in range(1, levels + 1)
    ]
    return "\n".join([*lines, f"from t select f{levels}(a) as y"])


def _timed(query: str, **settings: object) -> tuple[float, object]:
    start = time.perf_counter()
    try:
        result: object = asql.transpile(query, **settings)[0]
    except Exception as error:  # noqa: BLE001 (the test inspects it)
        result = error
    return time.perf_counter() - start, result


def _weight(node: sqlglot.exp.Expr, seen: set[int] | None = None) -> int:
    """The node objects a tree holds: its own, and those of the written forms
    kept on them (an origin shared by several nodes is counted once)."""
    seen = set() if seen is None else seen
    total = 0
    for part in node.walk():
        total += 1
        origin = origin_of(part)
        if origin is not None and id(origin) not in seen:
            seen.add(id(origin))
            total += sum(_weight(arg, seen) for arg in origin.args)
    return total


class TestExpansionIsBounded:
    """PR #34 review, finding 4: a few hundred characters of definitions that
    use each other twice asked for minutes of work (and froze the playground);
    two hundred that use each other once ended in a RecursionError."""

    # Seconds. The slowest of these takes about 0.7 s on a laptop;
    # before the fix the 13-level sum took 11 s and the 4-level nesting 100 s.
    # CI runners can be slower; 5 s still proves the fix (vs the 11+ s before).
    QUICK = 5.0

    @pytest.mark.parametrize("levels", [13, 20, 60])
    def test_a_sum_that_doubles_per_level_is_refused(self, levels):
        seconds, result = _timed(_doubling(levels, "{p}(x) + {p}(x)"))
        assert isinstance(result, ASQLCompilationError), result
        assert re.search(r"^f\d+\(\): .*more than 50000 syntax nodes", result.message)
        assert result.diagnostic.code == "ERR-DEF-EXPANSION-LIMIT"
        assert "max_def_expansion" in str(result)
        assert "use fewer levels" in str(result)
        assert seconds < self.QUICK

    def test_nesting_costs_what_it_produces(self):
        # f4(a) is `a + 1`, sixteen times over: 100 s before, for 116 characters.
        seconds, result = _timed(_doubling(4, "{p}({p}(x))"))
        assert seconds < self.QUICK
        con = duckdb.connect()
        con.execute("create table t as select 1 as a")
        assert con.execute(t.cast(str, result)).fetchall() == [(17,)]

    @pytest.mark.parametrize("levels", [8, 12, 30])
    def test_deep_nesting_is_refused(self, levels):
        seconds, result = _timed(_doubling(levels, "{p}({p}(x))"))
        assert isinstance(result, ASQLCompilationError), result
        assert seconds < self.QUICK

    @pytest.mark.parametrize("levels", [200, 2000])
    def test_a_long_chain_is_an_asql_error(self, levels):
        seconds, result = _timed(_doubling(levels, "{p}(x) + 1"))
        assert isinstance(result, ASQLCompilationError), result
        assert re.search(r"^def f50: .*more than 50 levels deep", result.message)
        assert result.diagnostic.code == "ERR-DEF-TOO-DEEP"
        assert "Use fewer levels" in str(result)
        assert seconds < self.QUICK

    def test_a_chain_within_the_limit_compiles(self):
        _, result = _timed(_doubling(49, "{p}(x) + 1"))
        con = duckdb.connect()
        con.execute("create table t as select 1 as a")
        assert con.execute(t.cast(str, result)).fetchall() == [(51,)]

    def test_step_definitions_that_double_are_refused(self):
        lines = ["def s0() = where a > 0"]
        lines += [f"def s{i}() = s{i - 1}() s{i - 1}()" for i in range(1, 31)]
        seconds, result = _timed("\n".join([*lines, "from t s30()"]))
        assert isinstance(result, ASQLCompilationError), result
        assert re.search(r"^s\d+\(\): .*more than 50000 tokens", result.message)
        assert seconds < self.QUICK

    def test_plugin_macros_that_double_are_refused(self):
        plugin = Plugin("doubling")
        plugin.macro("m0(x)", "x + 1")
        for i in range(1, 21):
            plugin.macro(f"m{i}(x)", f"m{i - 1}(x) + m{i - 1}(x)")
        seconds, result = _timed("from t select m20(a) as y", plugins=[plugin])
        assert isinstance(result, ASQLCompilationError), result
        assert "max_def_expansion" in str(result)
        assert seconds < self.QUICK

    def test_ordinary_nesting_is_far_from_the_limit(self):
        query = (
            "def net(a, b) = a - b\n"
            "def margin(a, b) = net(a, b) / nullif(a, 0)\n"
            "def pct(a, b) = round(100 * margin(a, b), 1)\n"
            "def banded(a, b) = pct(a, b) > 50 ? 'high' : pct(a, b) > 20 ? 'mid' : 'low'\n"
            "from orders select "
            + ", ".join(f"banded(amount_{i}, cost_{i}) as band_{i}" for i in range(12))
        )
        # A twentieth of the default: a dozen calls, four levels deep.
        sql = asql.transpile(query, max_def_expansion=1000)[0]
        assert sql.count("NULLIF") == 24

    def test_the_limit_is_a_setting(self):
        query = _doubling(5, "{p}(x) + {p}(x)")
        assert asql.transpile(query)[0].count("+ 1") == 32
        with pytest.raises(ASQLCompilationError, match="more than 100 syntax nodes"):
            asql.transpile(query, max_def_expansion=100)
        # 0: no limit
        assert asql.transpile(_doubling(9, "{p}(x) + {p}(x)"), max_def_expansion=0)

    def test_each_statement_has_the_whole_budget(self):
        define = "def double(x) = x + x;\n"
        once = "from t select double(a) as y"
        twice = "from t select double(a) as y, double(b) as z"
        # The limit lets one call through and not two in one statement ...
        limit = 12
        assert asql.transpile(define + once, max_def_expansion=limit)
        with pytest.raises(ASQLCompilationError, match="more than 12 syntax nodes"):
            asql.transpile(define + twice, max_def_expansion=limit)
        # ... so six statements with one call each pass only if each starts
        # from nothing.
        six = define + ";\n".join([once] * 6)
        assert len(asql.transpile(six, max_def_expansion=limit)) == 6

    def test_each_definition_has_the_whole_budget(self):
        lines = ["def double(x) = x + x"]
        lines += [f"def d{i}(x) = double(x) * {i}" for i in range(6)]
        query = "\n".join([*lines, "from t select d5(a) as y"])
        assert asql.transpile(query, max_def_expansion=12)

    def test_a_wide_select_of_an_ordinary_definition_passes(self):
        # Uses that do not multiply: 1,000 columns, one call each.
        query = (
            "def band(v) = v > 500 ? 'a' : v > 400 ? 'b' : v > 300 ? 'c' : "
            "v > 200 ? 'd' : v > 100 ? 'e' : 'f'\n"
            "from t select " + ", ".join(f"band(c{i}) as b{i}" for i in range(1000))
        )
        assert asql.transpile(query)[0].count("CASE") == 5000

    def test_a_query_cannot_lift_the_limit(self):
        with pytest.raises(Exception, match="max_def_expansion"):
            asql.transpile(
                "SET max_def_expansion = 0;\n" + _doubling(13, "{p}(x) + {p}(x)")
            )

    @pytest.mark.parametrize("function", ["days_since", "slugify", "same"])
    def test_written_forms_do_not_double_per_level_of_nesting(self, function):
        # Each level kept its arguments' written forms twice: 2 ** depth.
        depth = 12
        query = (
            "def same(x) = x\nfrom t select "
            + f"{function}(" * depth
            + "a"
            + ")" * depth
            + " as y"
        )
        (tree,) = [s for s in sqlglot.parse(query, read=ASQL()) if s is not None]
        plain = sum(1 for _ in tree.walk())
        assert _weight(tree) < plain + 40 * depth * depth
        # A copy shares the written forms instead of copying them again.
        copy = tree.copy()
        assert sum(1 for _ in copy.walk()) == plain
        originals = {id(o) for n in tree.walk() if (o := origin_of(n))}
        assert originals and originals == {
            id(o) for n in copy.walk() if (o := origin_of(n))
        }

    def test_a_printer_still_spells_every_level(self):
        query = "def same(x) = x\nfrom t select same(days_since(same(month(d)))) as y"
        (text,) = sqlglot.transpile(query, read="asql", write="visual_asql")
        back = json_to_asql(json.loads(text))
        assert "select same(days_since(same(month(d)))) as y" in back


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
