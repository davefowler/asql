"""The plugin framework itself: settings, pass ordering, conflict checks."""

from __future__ import annotations

import pytest
from sqlglot import exp

from asql.core import Context, Plugin, Registry
from asql.core.passes import order_passes, run_passes
from asql.stdlib import REGISTRY


def _names(registry: Registry, stage: str) -> list[str]:
    return [p.name for p in registry.passes if p.stage == stage]


class TestSettings:
    def test_choice_setting_is_lowercased_and_validated(self):
        plugin = Plugin("p")
        setting = plugin.setting("mode", "fast", choices=("fast", "safe"))
        assert setting.normalize("SAFE") == "safe"
        with pytest.raises(ValueError, match="must be 'fast' or 'safe'"):
            setting.normalize("slow")

    def test_three_choices_read_as_a_list(self):
        setting = Plugin("p").setting("m", "a", choices=("a", "b", "c"))
        with pytest.raises(ValueError, match="must be 'a', 'b', or 'c'"):
            setting.normalize("z")

    def test_boolean_is_inferred_from_the_default(self):
        setting = Plugin("p").setting("on", True)
        assert setting.normalize(False) is False
        with pytest.raises(ValueError, match="must be true or false"):
            setting.normalize("yes")

    def test_every_dialect_setting_is_declared_once(self):
        from asql.dialect import ASQL

        declared = set(REGISTRY.settings)
        assert (
            declared
            | {
                "version",
                "normalization_strategy",
            }
            == ASQL.SUPPORTED_SETTINGS
        )
        assert set(ASQL.SETTING_DEFAULTS) == declared


class TestPassOrder:
    def _plugin(self) -> Plugin:
        return Plugin("p")

    def test_registration_order_is_kept_without_constraints(self):
        plugin = self._plugin()
        for name in "abc":
            plugin.rewrite(name)(lambda ast, ctx: None)
        assert [p.name for p in order_passes(plugin.passes)] == ["a", "b", "c"]

    def test_after_and_before_move_a_pass(self):
        plugin = self._plugin()
        plugin.rewrite("a", after=["c"])(lambda ast, ctx: None)
        plugin.rewrite("b")(lambda ast, ctx: None)
        plugin.rewrite("c", before=["b"])(lambda ast, ctx: None)
        assert [p.name for p in order_passes(plugin.passes)] == ["c", "a", "b"]

    def test_cycle_is_refused(self):
        plugin = self._plugin()
        plugin.rewrite("a", after=["b"])(lambda ast, ctx: None)
        plugin.rewrite("b", after=["a"])(lambda ast, ctx: None)
        with pytest.raises(ValueError, match="cycle"):
            order_passes(plugin.passes)

    def test_unknown_name_is_refused(self):
        plugin = self._plugin()
        plugin.rewrite("a", after=["nope"])(lambda ast, ctx: None)
        with pytest.raises(ValueError, match="unknown pass 'nope'"):
            order_passes(plugin.passes)

    def test_target_filters(self):
        plugin = self._plugin()
        seen: list[str] = []
        plugin.rewrite("only_bq", targets=["bigquery"])(
            lambda ast, ctx: seen.append("only_bq")
        )
        plugin.rewrite("not_duck", skip_targets=["duckdb"])(
            lambda ast, ctx: seen.append("not_duck")
        )
        ast = exp.select("1")
        run_passes(ast, plugin.passes, "compile", Context(target="duckdb"))
        assert seen == []
        run_passes(ast, plugin.passes, "compile", Context(target="bigquery"))
        assert seen == ["only_bq", "not_duck"]

    def test_stdlib_order_matches_the_documented_dependencies(self):
        compile_order = _names(REGISTRY, "compile")
        for first, then in [
            ("window_order", "spine"),
            ("semantic_references", "fanout"),
            ("fanout", "spine"),
            ("spine", "group_by_aliases"),
            ("spine", "alias_reuse"),
            ("relative_date_comparisons", "calendar_intervals"),
        ]:
            assert compile_order.index(first) < compile_order.index(then)
        assert compile_order[-1] == "strip_comments"
        parse_order = _names(REGISTRY, "parse")
        assert parse_order.index("underscore_shorthands") < parse_order.index(
            "auto_alias"
        )
        assert parse_order.index("join_inference") < parse_order.index("auto_qualify")


class TestConflicts:
    def test_two_plugins_cannot_register_one_name(self):
        one, two = Plugin("one"), Plugin("two")
        one.rewrite("same")(lambda ast, ctx: None)
        two.rewrite("same")(lambda ast, ctx: None)
        with pytest.raises(ValueError, match="registered by both 'one' and 'two'"):
            Registry([one, two])

    def test_a_plugin_cannot_shadow_a_stdlib_setting(self):
        mine = Plugin("mine")
        mine.setting("week_start", "monday")
        with pytest.raises(ValueError, match="setting 'week_start'"):
            REGISTRY.extended([mine])

    def test_extended_is_a_noop_for_known_plugins(self):
        assert REGISTRY.extended(list(REGISTRY.plugins)) is REGISTRY


class TestDescribe:
    def test_lists_what_the_language_registers(self):
        described = REGISTRY.describe()
        names = {f["name"] for f in described["functions"]}
        assert {"days_since", "month", "running_sum", "bucket"} <= names
        steps = {step["keyword"] for step in described["steps"]}
        assert {"where", "group by", "extend", "deduplicate"} <= steps
        spellings = {
            position: {op["spelling"] for op in operators}
            for position, operators in described["operators"].items()
        }
        assert "contains" in spellings["infix"]
        assert "day of week" in spellings["prefix"]
        assert described["passes"]["compile"][-1] == "strip_comments"
        assert described["settings"]["week_start"]["choices"] == ["monday", "sunday"]

    def test_includes_a_plugin(self):
        mine = Plugin("mine")
        mine.macro("safe_divide(a, b)", "a / nullif(b, 0)")
        described = REGISTRY.extended([mine]).describe()
        assert "mine" in described["plugins"]
        assert "safe_divide" in {f["name"] for f in described["functions"]}


class TestFunctionTables:
    """The tables the parser and the shorthand passes read are built once
    per registry: they wrap every builder, which is not free per statement."""

    @pytest.mark.parametrize(
        "table", ["function_builders", "natural_functions", "spoken_functions"]
    )
    def test_built_once_per_registry(self, table):
        assert getattr(REGISTRY, table)() is getattr(REGISTRY, table)()

    def test_a_registration_gives_a_new_table(self):
        import asql

        mine = Plugin("mine")

        @mine.function(natural=True)
        def half(x):
            return exp.Div(this=x, expression=exp.Literal.number(2))

        first = asql.ASQL.with_plugins([mine]).REGISTRY
        assert "HALF" in first.natural_functions()

        @mine.function(natural=True)
        def third(x):
            return exp.Div(this=x, expression=exp.Literal.number(3))

        second = asql.ASQL.with_plugins([mine]).REGISTRY
        assert "THIRD" in second.natural_functions()
        assert "THIRD" not in first.natural_functions()
        assert asql.transpile("from t select third x as y", plugins=[mine]) == [
            "SELECT (x / 3) AS y FROM t"
        ]


@pytest.mark.parametrize(
    "table", ["function_builders", "natural_functions", "spoken_functions"]
)
def test_the_function_tables_are_read_only(table):
    """One table is built per registry and handed to every caller."""
    functions = getattr(REGISTRY, table)()
    assert functions is getattr(REGISTRY, table)()
    with pytest.raises(TypeError):
        functions["MINE"] = lambda *args: exp.Null()
