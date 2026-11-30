"""`def name(params) = expression`: functions defined in the query file."""

from __future__ import annotations

import json

import pytest
import sqlglot

import asql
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
        with pytest.raises(ASQLCompilationError, match="`year` is already defined"):
            asql.transpile("def year(x) = x\nfrom t")

    def test_defining_twice(self):
        with pytest.raises(ASQLCompilationError, match="`f` is already defined"):
            asql.transpile("def f(a) = a\ndef f(b) = b\nfrom t")

    def test_duplicate_parameter(self):
        with pytest.raises(ASQLCompilationError, match="duplicate parameter"):
            asql.transpile("def f(a, a) = a\nfrom t")

    def test_missing_equals(self):
        with pytest.raises(sqlglot.errors.ParseError, match="expected = after"):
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
