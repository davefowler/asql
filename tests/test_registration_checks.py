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


class TestMisspellingsThatNeverRan:
    """A registration that named something that does not exist was taken,
    and then never ran (or failed where it was used, about something else)."""

    @pytest.mark.parametrize("argument", ["targets", "skip_targets"])
    def test_pass_target_that_is_no_dialect(self, argument):
        with pytest.raises(ValueError, match="'bigquerry' is not a dialect"):
            Plugin("p").rewrite(**{argument: ["bigquerry"]})
        with pytest.raises(ValueError, match="'bigquerry' is not a dialect"):
            Plugin("p").check(**{argument: "bigquerry"})

    def test_pass_target_is_named_as_write_names_it(self):
        plugin, seen = Plugin("targets"), []

        @plugin.rewrite(targets=["postgresql", "BigQuery"])
        def mark(ast, ctx):
            seen.append(ctx.target)

        for write in ("postgres", "bigquery", "duckdb"):
            asql.transpile("from t", write=write, plugins=[plugin])
        assert seen == ["postgres", "bigquery"]

    @pytest.mark.parametrize(
        "slot", ["wherre", ("where", "limitt"), "projection", ""], ids=repr
    )
    @pytest.mark.parametrize("printed", [False, True])
    def test_slot_that_is_no_part_of_a_stage(self, slot, printed):
        hooks = {"print": lambda stage, node, w: "zap"} if printed else {}
        with pytest.raises(ValueError, match="step 'zap': slot=.* 'expressions'"):
            Plugin("p").step("zap", slot=slot, **hooks)(lambda p, query: query)

    @pytest.mark.parametrize("slot", ["where", ("order", "limit"), "name"], ids=repr)
    def test_slot_that_is_one(self, slot):
        Plugin("p").step("zap", slot=slot, recognise=lambda s, n: False)(
            lambda p, query: query
        )

    @pytest.mark.parametrize(
        ("words", "word"),
        [("like-ish", "like-ish"), ("is.close", "is.close"), ("near to?", "to?")],
    )
    def test_operator_word_that_is_not_one_token(self, words, word):
        with pytest.raises(ValueError, match="not one word") as raised:
            Plugin("p").operator(words)
        assert f"operator {words!r}" in str(raised.value)
        assert repr(word) in str(raised.value)

    def test_operator_words_that_are_tokens(self):
        plugin = Plugin("p")
        for words in ("within", "close_to", "starts2 with", "marked not in"):
            plugin.operator(words)(
                lambda left, right: exp.EQ(this=left, expression=right)
            )
        asql.transpile("from t where a close_to b", plugins=[plugin])

    @pytest.mark.parametrize("name", ["show", "set", "values", "not", "distinct"])
    @pytest.mark.parametrize("how", ["function", "alias", "builder", "parser"])
    def test_function_named_after_a_keyword(self, name, how):
        plugin = Plugin("p")
        if how == "function":
            plugin.function(name=name)(lambda x: exp.Abs(this=x))
        elif how == "alias":
            plugin.function(name="fine", aliases=[name])(lambda x: exp.Abs(this=x))
        elif how == "builder":
            plugin.builder(name.upper(), lambda args: exp.Abs(this=args[0]))
        else:
            plugin.function_parser(name.upper(), lambda p: None)
        with pytest.raises(ValueError, match="could never be called") as raised:
            asql.transpile("from t", plugins=[plugin])
        assert f"function {name!r}" in str(raised.value)
        assert "plugin 'p'" in str(raised.value)
        assert "keyword" in str(raised.value)

    def test_function_named_after_a_word_sql_calls(self):
        """`replace(...)`, `format(...)`: keywords the parser reads a call of."""
        plugin = Plugin("p")
        plugin.function(name="format")(lambda x: exp.Abs(this=x))
        assert asql.transpile("from t select format(a) as b", plugins=[plugin]) == [
            "SELECT ABS(a) AS b FROM t"
        ]

    def test_paren_free_spellings_of_a_keyword_are_not_calls(self):
        """`call=False` registers no call, so there is none to refuse."""
        plugin = Plugin("p")
        plugin.builder("SHOW", lambda args: exp.Abs(this=args[0]), call=False)
        asql.transpile("from t", plugins=[plugin])

    @pytest.mark.parametrize(
        ("stage", "argument", "other"),
        [
            ("parse", "after", "alias_reuse"),
            ("parse", "before", "alias_reuse"),
            ("compile", "after", "auto_alias"),
            ("compile", "before", "auto_alias"),
        ],
    )
    def test_pass_ordered_against_a_pass_of_the_other_stage(
        self, stage, argument, other
    ):
        from asql.stdlib import REGISTRY

        (found,) = [p for p in REGISTRY.passes if p.name == other]
        assert found.stage != stage
        plugin = Plugin("p")
        plugin.rewrite("mine", stage=stage, **{argument: [other]})(
            lambda ast, ctx: None
        )
        with pytest.raises(ValueError, match="passes of one stage") as raised:
            asql.transpile("from t", plugins=[plugin])
        said = str(raised.value)
        assert "'mine'" in said and repr(other) in said
        assert f"{stage}-stage" in said and f"{found.stage}-stage" in said

    def test_pass_ordered_within_its_stage(self):
        plugin, ran = Plugin("p"), []
        plugin.rewrite("mine", after=["alias_reuse"])(lambda ast, ctx: ran.append(1))
        asql.transpile("from t", plugins=[plugin])
        assert ran == [1]

    def test_entry_suffix_that_another_setting_has(self):
        """`SET count_alias_prefix = 'x'` would be an entry of both."""
        plugin = Plugin("p")
        plugin.setting("labels", {}, entry_suffix="_alias_prefix")
        with pytest.raises(ValueError, match="an entry of both") as raised:
            asql.transpile("from t", plugins=[plugin])
        said = str(raised.value)
        assert "'labels'" in said and "'alias_prefixes'" in said
        assert "'_alias_prefix'" in said

    @pytest.mark.parametrize("suffix", ["_prefix", "_my_alias_prefix"])
    def test_entry_suffix_that_ends_like_another_is_the_longer_ones(self, suffix):
        """A key is the entry of the setting whose suffix is the longest it
        ends with: `count_alias_prefix` stays ASQL's beside a plugin's
        `_prefix`, and `tax_prefix` is the plugin's."""
        plugin = Plugin("p")
        plugin.setting("labels", {}, entry_suffix=suffix)
        registry = asql.ASQL.with_plugins([plugin]).REGISTRY
        assert registry.entry_setting(f"tax{suffix}") == ("labels", "tax")
        assert registry.entry_setting("count_alias_prefix") == (
            "alias_prefixes",
            "count",
        )
        asql.transpile(f"SET tax{suffix} = 'VAT'; from t", plugins=[plugin])

    @pytest.mark.parametrize("first", ["_label", "_big_label"])
    def test_the_longest_suffix_whichever_was_registered_first(self, first):
        second = "_big_label" if first == "_label" else "_label"
        plugin = Plugin("p")
        for suffix in (first, second):
            plugin.setting(suffix.strip("_") + "s", {}, entry_suffix=suffix)
        registry = asql.ASQL.with_plugins([plugin]).REGISTRY
        assert registry.entry_setting("tax_big_label") == ("big_labels", "tax")
        assert registry.entry_setting("tax_label") == ("labels", "tax")

    def test_entry_suffix_of_its_own(self):
        plugin = Plugin("p")
        plugin.setting("labels", {}, entry_suffix="_label")
        asql.transpile("SET tax_label = 'VAT'; from t", plugins=[plugin])


class TestSpellingsOfOneNodeType:
    """A later spelling that returns None leaves the node to the one before."""

    QUERY = "from t select week(d) as w"

    @staticmethod
    def _written(plugin: Plugin) -> str:
        dialect = asql.ASQL.with_plugins([plugin])
        (text,) = sqlglot.transpile(
            TestSpellingsOfOneNodeType.QUERY,
            read=dialect(week_start="sunday"),
            write=dialect(week_start="sunday"),
        )
        return text

    def test_declining_falls_through_to_the_earlier_spelling(self):
        (expected,) = sqlglot.transpile(
            self.QUERY,
            read=asql.ASQL(week_start="sunday"),
            write=asql.ASQL(week_start="sunday"),
        )
        assert "week(d)" in expected
        plugin, asked = Plugin("parens"), []

        @plugin.spelling(exp.Paren)
        def paren(node, gen):
            asked.append(node)
            return None

        assert self._written(plugin) == expected
        assert asked

    def test_the_later_spelling_wins_when_it_answers(self):
        plugin = Plugin("parens")
        plugin.spelling(exp.Paren)(lambda node, gen: "parens()")
        assert "parens()" in self._written(plugin)

    def test_every_spelling_declining_prints_the_default_way(self):
        first, second = Plugin("first"), Plugin("second")
        first.spelling(exp.Sqrt)(lambda node, gen: None)
        second.spelling(exp.Sqrt)(lambda node, gen: None)
        dialect = asql.ASQL.with_plugins([first, second])
        (text,) = sqlglot.transpile(
            "SELECT SQRT(x) AS r FROM t", read="duckdb", write=dialect()
        )
        assert "SQRT(x)" in text

    def test_two_spellings_in_one_plugin(self):
        plugin = Plugin("roots")
        plugin.spelling(exp.Sqrt)(lambda node, gen: f"root({gen.sql(node, 'this')})")
        plugin.spelling(exp.Sqrt)(
            lambda node, gen: "root_of_y" if node.this.name == "y" else None
        )
        dialect = asql.ASQL.with_plugins([plugin])
        (text,) = sqlglot.transpile(
            "SELECT SQRT(x) AS r, SQRT(y) AS s FROM t", read="duckdb", write=dialect()
        )
        assert "root(x)" in text and "root_of_y" in text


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


class TestADecoratorWithoutParentheses:
    """`@plugin.rewrite` with nothing after it used to take the function for
    the pass's name and register nothing: the pass never ran, with no error.
    A decorator written bare registers what it decorates, or refuses there."""

    @pytest.mark.parametrize("decorator", ["rewrite", "check"])
    def test_a_bare_pass_decorator_registers_the_pass(self, decorator: str) -> None:
        plugin = asql.Plugin("bare")
        ran: list[str] = []

        def note(ast: exp.Expr, ctx: object) -> None:
            ran.append("note")

        assert getattr(plugin, decorator)(note) is note
        assert [declared.name for declared in plugin.passes] == ["note"]
        asql.transpile("from t", plugins=[plugin])
        assert ran == ["note"]

    def test_a_bare_function_decorator_still_registers(self) -> None:
        plugin = asql.Plugin("bare")

        @plugin.function
        def twice(x: exp.Expr) -> exp.Expr:
            return x * 2

        (sql,) = asql.transpile("from t select twice(a) as b", plugins=[plugin])
        assert sql == "SELECT (a * 2) AS b FROM t"

    @pytest.mark.parametrize(
        ("decorator", "needs"),
        [
            ("step", "the step's keyword"),
            ("operator", "the operator's words"),
            ("spelling", "the node type"),
            ("syntax", "the parser method"),
        ],
    )
    def test_a_decorator_that_needs_an_argument_says_so(
        self, decorator: str, needs: str
    ) -> None:
        plugin = asql.Plugin("bare")

        def hook(*args: object) -> None:
            return None

        with pytest.raises(TypeError, match=needs) as refused:
            getattr(plugin, decorator)(hook)
        assert f"@plugin.{decorator}(" in str(refused.value)
        registered = [
            plugin.steps,
            plugin.operators,
            plugin.spellings,
            plugin.syntax_layers,
            plugin.passes,
        ]
        assert not any(registered)

    def test_no_registering_method_takes_a_function_for_a_name(self) -> None:
        """Every method of `Plugin` that returns a decorator, found by its
        return annotation, so one added later is asked the same."""
        import inspect

        def hook(*args: object) -> None:
            return None

        for name, method in inspect.getmembers(asql.Plugin, inspect.isfunction):
            if name.startswith("_") or "Callable[[F], F]" not in str(
                inspect.signature(method).return_annotation
            ):
                continue
            plugin = asql.Plugin("bare")
            before = {key: list(value) for key, value in _lists(plugin).items()}
            try:
                returned = getattr(plugin, name)(hook)
            except TypeError:
                continue  # refused where it was written
            assert returned is hook, f"@plugin.{name} bare returned {returned!r}"
            assert _lists(plugin) != before, f"@plugin.{name} bare registered nothing"


def _lists(plugin: asql.Plugin) -> dict[str, list[object]]:
    return {
        key: list(value)
        for key, value in vars(plugin).items()
        if isinstance(value, list)
    }


class TestAnOperatorOnAKeywordIsRefusedWhereItIsRegistered:
    @pytest.mark.parametrize("words", ["is roughly", "not near", "in about"])
    def test_refused_by_the_decorator(self, words: str) -> None:
        plugin = asql.Plugin("acme")
        with pytest.raises(ValueError, match="cannot start with"):
            plugin.operator(words)
        assert plugin.operators == []

    def test_a_keyword_after_the_first_word_is_fine(self) -> None:
        plugin = asql.Plugin("acme")
        plugin.operator("roughly is")(
            lambda left, right: exp.EQ(this=left, expression=right)
        )
        (sql,) = asql.transpile("from t where a roughly is b", plugins=[plugin])
        assert sql == "SELECT * FROM t WHERE a = b"
