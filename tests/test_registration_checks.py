"""What a registry refuses when it is built, and what `transpile` refuses of its
arguments: conflicts between plugins, registrations that could never run, settings.

First found as the framework bugs found by the 2026-11-30 audit
(`ai_notes/audit-2026-11-30.md`, the F findings)."""

from __future__ import annotations

import pytest
import sqlglot
from sqlglot import exp
from sqlglot.dialects import BigQuery

import asql
from asql import Plugin
from asql.errors import ASQLCompilationError

SPINE = "from orders spine by month(created_at) (sum(amount))"


class TestTargetName:
    """F1: the passes' target was the raw `write` value."""

    def test_settings_string_instance_and_subclass_are_the_dialect(self):
        class MyBigQuery(BigQuery):
            pass

        expected = asql.transpile(SPINE, write="bigquery")[0]
        assert "GENERATE_DATE_ARRAY" in expected
        for write in (
            "bigquery, normalization_strategy=case_insensitive",
            BigQuery(),
            MyBigQuery,
        ):
            assert asql.transpile(SPINE, write=write)[0] == expected

    def test_plugin_pass_targets_see_the_dialect_name(self):
        plugin, seen = Plugin("targets"), []

        @plugin.rewrite(targets="postgres")
        def mark(ast, ctx):
            seen.append(ctx.target)

        asql.transpile("from t", write="postgres, version=15", plugins=[plugin])
        asql.transpile("from t", write="duckdb", plugins=[plugin])
        assert seen == ["postgres"]


class TestTranspileArguments:
    def test_visual_json_is_read_as_the_query_it_spells(self):
        """F2: the JSON was parsed as ASQL text."""
        text = "from t where a > 1"
        as_json = sqlglot.transpile(text, read="asql", write="visual_asql")[0]
        expected = asql.transpile(text)
        assert asql.transpile(as_json, read="visual_asql") == expected
        assert asql.transpile(as_json, read=asql.VisualASQL) == expected

    def test_settings_apply_over_a_dialect_instance(self):
        """F11: kwargs were ignored when `read` was an instance."""
        query = "from t group by week(d) (# as n)"
        assert asql.transpile(query, read=asql.ASQL(), week_start="sunday") == (
            asql.transpile(query, week_start="sunday")
        )

    def test_plugins_with_a_sql_read_are_not_dropped_silently(self):
        with pytest.raises(ValueError, match="apply to ASQL input"):
            asql.transpile("select 1", read="postgres", plugins=["missing"])


class TestRegistryConflicts:
    def test_plugin_named_like_a_standard_one_cannot_override(self):
        """F4: ownership was compared by plugin name."""
        impostor = Plugin("asql.functions")

        @impostor.function
        def days_since(value):
            return exp.Literal.number(42)

        with pytest.raises(ValueError, match="named 'asql.functions'"):
            asql.transpile("from t select days_since(a)", plugins=[impostor])

    def test_one_plugin_cannot_register_a_name_twice(self):
        plugin = Plugin("twice")
        plugin.macro("f(a)", "a + 1")
        plugin.macro("F(a)", "a + 2")
        with pytest.raises(ValueError, match="registered twice"):
            asql.transpile("from t select f(a)", plugins=[plugin])

    def test_plugin_listed_twice_counts_once(self):
        """F5"""
        plugin, calls = Plugin("dup"), []

        @plugin.rewrite()
        def mark(ast, ctx):
            calls.append(1)

        asql.transpile("from t select 1", plugins=[plugin, plugin])
        assert calls == [1]

    def test_registration_after_first_use_takes_effect(self):
        """F20: the dialect built for a plugin was cached by identity alone."""
        plugin = Plugin("grows")
        plugin.macro("one(a)", "a + 1")
        assert "a + 1" in asql.transpile("from t select one(a)", plugins=[plugin])[0]
        plugin.macro("two(a)", "a + 2")
        assert "a + 2" in asql.transpile("from t select two(a)", plugins=[plugin])[0]


class TestPluginFunctions:
    def test_type_error_inside_a_function_is_not_masked(self):
        """F7: sqlglot's retry-with-dialect turned it into a protocol error.
        It is the function's own, and reported as that."""
        plugin = Plugin("broken")

        @plugin.function
        def strlen(value):
            return exp.Literal.number(len(value))

        with pytest.raises(ASQLCompilationError, match="len") as raised:
            asql.transpile("from t select strlen(x)", plugins=[plugin])
        assert raised.value.code == "ERR-PLUGIN-HOOK-RAISED"
        assert "function `strlen` of the plugin `broken`" in raised.value.message
        assert isinstance(raised.value.__cause__, TypeError)

    def test_keyword_only_parameters_are_not_arguments(self):
        """F8"""
        plugin = Plugin("kw")

        @plugin.function
        def scaled(value, *, scale=2):
            return value * scale

        with pytest.raises(ASQLCompilationError, match="takes 1 argument"):
            asql.transpile("from t select scaled(x, 3)", plugins=[plugin])
        assert "x * 2" in asql.transpile("from t select scaled(x)", plugins=[plugin])[0]

    def test_function_that_returns_nothing(self):
        plugin = Plugin("none")

        @plugin.function
        def nothing(value):
            return None

        with pytest.raises(ASQLCompilationError, match="nothing"):
            asql.transpile("from t select nothing(x)", plugins=[plugin])

    def test_name_can_be_given_positionally(self):
        """F21"""
        plugin = Plugin("named")

        @plugin.function("times_hundred")
        def pct(value):
            return value * 100

        assert (
            "x * 100"
            in asql.transpile("from t select times_hundred(x)", plugins=[plugin])[0]
        )


class TestRegistrationsThatCouldNeverRun:
    """F15"""

    def test_multi_word_step(self):
        with pytest.raises(ValueError, match="one word"):
            Plugin("p").step("keep only")

    def test_unknown_stage_and_position(self):
        with pytest.raises(ValueError, match="stage"):
            Plugin("p").rewrite(stage="prase")  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="position"):
            Plugin("p").operator("near", position="postfix")  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="one word"):
            Plugin("p").operator("")

    def test_targets_on_a_parse_pass(self):
        with pytest.raises(ValueError, match="parse-stage"):
            Plugin("p").rewrite(stage="parse", targets=["postgres"])


class TestSettings:
    def test_unknown_inline_setting_raises(self):
        """F9: a typo was stored and ignored."""
        with pytest.raises(sqlglot.errors.ParseError, match="Unknown setting"):
            asql.transpile("SET week_strat = 'sunday'; from t")

    def test_schema_cannot_be_set_inline(self):
        with pytest.raises(sqlglot.errors.ParseError, match="schema"):
            asql.transpile("SET schema = 'x'; from t")

    def test_inline_number_is_a_number(self):
        plugin, seen = Plugin("n"), []
        plugin.setting("top_n", 10)

        @plugin.rewrite()
        def read(ast, ctx):
            seen.append(ctx.get("top_n"))

        asql.transpile("SET top_n = 5; from t", plugins=[plugin])
        assert seen == [5]

    def test_choice_with_an_uppercase_letter_can_be_selected(self):
        """F10"""
        plugin = Plugin("choices")
        plugin.setting("mode", "a", choices=("a", "B"))
        asql.transpile("from t", plugins=[plugin], mode="B")

    def test_postgresql_is_postgres(self):
        assert asql.transpile("from t", write="postgresql") == asql.transpile(
            "from t", write="postgres"
        )


class TestDefinitions:
    def test_macro_that_calls_itself(self):
        """F13: it hit Python's recursion limit."""
        plugin = Plugin("loop")
        plugin.macro("again(a)", "again(a) + 1")
        with pytest.raises(ASQLCompilationError, match="cannot call itself"):
            asql.transpile("from t select again(x)", plugins=[plugin])

    @pytest.mark.parametrize("name", ["trim", "cast", "extract"])
    def test_def_cannot_take_a_name_with_its_own_sql_syntax(self, name):
        """F12: the def was accepted and never used."""
        with pytest.raises(ASQLCompilationError, match="own syntax"):
            asql.transpile(f"def {name}(a) = a + 1\nfrom t select 1")

    @pytest.mark.parametrize("param", ["limit", "left"])
    def test_def_parameter_cannot_be_a_keyword(self, param):
        """F14: the body read the keyword, not the parameter."""
        with pytest.raises(sqlglot.errors.ParseError, match="keyword"):
            asql.transpile(f"def f({param}) = {param} + 1\nfrom t select f(x)")
