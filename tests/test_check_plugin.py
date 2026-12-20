"""`asql.testing.check_plugin`: the contracts a plugin's examples must meet."""

from __future__ import annotations

import itertools

import pytest
from sqlglot import exp

import asql
from asql.testing import PluginCheckError, check_plugin


def _good() -> asql.Plugin:
    plugin = asql.Plugin("good")
    plugin.macro("safe_divide(a, b)", "a / nullif(b, 0)")
    plugin.define("def paid() = where status = 'paid'")

    def read_top(p):
        n = p._parse_number()
        p._match_text_seq("BY")
        return n, exp.Ordered(this=p._parse_column(), desc=True)

    @plugin.step("top", parse=read_top, writes=("order", "limit"))
    def top(lowering, query, operands):
        n, key = operands
        return query.order_by(key, copy=False).limit(n, copy=False)

    @plugin.operator("within range")
    def within_range(left, right):
        low, high = right.expressions
        return exp.Between(this=left, low=low, high=high)

    return plugin


def test_a_sound_plugin_passes():
    check_plugin(
        _good(),
        [
            "from orders paid() top 5 by amount",
            "from orders where amount within range [1, 9] select safe_divide(tax, amount) as r",
            "from orders group by region ( sum(amount) as total ) top 3 by total",
        ],
    )


def test_an_example_that_does_not_compile_is_named():
    with pytest.raises(PluginCheckError) as caught:
        check_plugin(_good(), ["from orders top five by amount", "from orders paid()"])
    ((example, problem),) = caught.value.failures
    assert example == "from orders top five by amount"
    assert problem.startswith("does not compile for duckdb")


def test_a_function_that_breaks_on_one_target_is_caught():
    plugin = asql.Plugin("picky")

    @plugin.rewrite(targets=["bigquery"])
    def refuse(ast, ctx):
        raise asql.errors.ASQLDialectError("not on BigQuery")

    with pytest.raises(PluginCheckError, match="does not compile for bigquery"):
        check_plugin(plugin, ["from t"])
    check_plugin(plugin, ["from t"], targets=["duckdb", "postgres"])


def test_non_deterministic_output_is_caught():
    plugin = asql.Plugin("counter")
    counter = itertools.count()

    @plugin.function
    def ticket():
        return exp.Literal.number(next(counter))

    with pytest.raises(PluginCheckError, match="different SQL each time"):
        check_plugin(plugin, ["from t select ticket() as n"])


def test_a_round_trip_that_changes_meaning_is_caught():
    plugin = asql.Plugin("lossy")

    # Printed back as something that means something else.
    @plugin.spelling(exp.Abs)
    def wrong(node, gen):
        return gen.sql(node, "this")

    with pytest.raises(PluginCheckError, match="changes meaning after a round trip"):
        check_plugin(plugin, ["from t where abs(a - b) > 1"])


def test_plugins_can_be_given_by_name(tmp_path):
    path = tmp_path / "macros.asql"
    path.write_text("def double(x) = x * 2")
    check_plugin(str(path), ["from t select double(a) as b"])


def test_needs_an_example():
    with pytest.raises(ValueError, match="at least one example"):
        check_plugin(_good(), [])
