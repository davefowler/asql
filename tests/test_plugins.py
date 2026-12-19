"""Extending ASQL from Python: `asql.Plugin` and `transpile(plugins=...)`."""

from __future__ import annotations

import pytest
import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect

import asql
from asql.core import Plugin
from asql.dialect import ASQL
from asql.errors import ASQLCompilationError


def _plugin() -> asql.Plugin:
    plugin = asql.Plugin("test")
    plugin.setting("pct_scale", 100)
    plugin.macro("safe_divide(a, b)", "a / nullif(b, 0)")

    @plugin.function
    def pct(num, den, ctx):
        ratio = exp.Div(
            this=num, expression=exp.Nullif(this=den, expression=exp.Literal.number(0))
        )
        return exp.Mul(
            this=exp.Literal.number(ctx.get("pct_scale")),
            expression=exp.Paren(this=ratio),
        )

    @plugin.function(natural=True)
    def half(x):
        return exp.Div(this=x, expression=exp.Literal.number(2))

    @plugin.function(name="clamp")
    def _clamp(x, low, high=None):
        bounded = exp.func("GREATEST", x, low)
        return exp.func("LEAST", bounded, high) if high else bounded

    return plugin


PLUGIN = _plugin()


def compile_one(query: str, **kwargs) -> str:
    (sql,) = asql.transpile(query, plugins=[PLUGIN], **kwargs)
    return sql


class TestFunctions:
    def test_python_function(self):
        assert (
            compile_one("from t select pct(a, b) as p")
            == "SELECT (100 * (a / NULLIF(b, 0))) AS p FROM t"
        )

    def test_arguments_and_result_stay_single_operands(self):
        # `half` builds Div(x, 2) directly; neither side may regroup.
        assert compile_one("from t select 3 - half(a + 1) as h") == (
            "SELECT 3 - ((a + 1) / 2) AS h FROM t"
        )

    def test_macro_is_a_template_in_asql(self):
        sql = compile_one("from t select 2 * safe_divide(a + 1, b) as r")
        assert sql == "SELECT 2 * ((a + 1) / NULLIF(b, 0)) AS r FROM t"

    def test_every_form_in_one_query(self):
        sql = compile_one(
            "from t select pct(a, b) as p, 2 * safe_divide(a + 1, b) as r, "
            "half amount as h, half_cost"
        )
        assert sql == (
            "SELECT (100 * (a / NULLIF(b, 0))) AS p, 2 * ((a + 1) / NULLIF(b, 0)) AS r, "
            "(amount / 2) AS h, (cost / 2) AS half_cost FROM t"
        )

    def test_natural_function_takes_the_prefix_and_underscore_forms(self):
        assert compile_one("from t select half amount as h") == (
            "SELECT (amount / 2) AS h FROM t"
        )
        assert compile_one("from t select half_amount") == (
            "SELECT (amount / 2) AS half_amount FROM t"
        )

    def test_optional_parameter(self):
        assert "GREATEST(x, 0)" in compile_one("from t select clamp(x, 0) as c")
        assert "LEAST(GREATEST(x, 0), 9)" in compile_one(
            "from t select clamp(x, 0, 9) as c"
        )

    def test_wrong_argument_count_names_the_parameters(self):
        with pytest.raises(ASQLCompilationError, match=r"pct\(\) takes 2 argument"):
            compile_one("from t select pct(a) as p")
        with pytest.raises(ASQLCompilationError, match=r"clamp\(\) takes 2 to 3"):
            compile_one("from t select clamp(a) as p")

    def test_stdlib_functions_still_work_alongside(self):
        sql = compile_one("from t select month(d) as m, days since d as n")
        assert "DATE_TRUNC('MONTH', d)" in sql and "DATE_SUB('DAY', d" in sql

    def test_a_def_can_call_a_plugin_function(self):
        sql = compile_one("def twice(x) = 2 * half(x)\nfrom t select twice(a) as b")
        assert "2 * (a / 2)" in sql


class TestSettings:
    def test_function_reads_its_setting(self):
        assert "1 * (a / NULLIF(b, 0))" in compile_one(
            "from t select pct(a, b) as p", pct_scale=1
        )

    def test_inline_set_reaches_a_plugin_function(self):
        assert "1 * (a / NULLIF(b, 0))" in compile_one(
            "SET pct_scale = 1; from t select pct(a, b) as p"
        )

    def test_unknown_setting_without_the_plugin(self):
        with pytest.raises(ValueError, match="pct_scale"):
            asql.transpile("from t", pct_scale=1)


class TestPasses:
    def test_compile_pass_sees_the_target_and_can_be_ordered(self):
        plugin = asql.Plugin("limit")
        seen: list[str | None] = []

        @plugin.rewrite(after=["alias_reuse"])
        def default_limit(ast, ctx):
            seen.append(ctx.target)
            if isinstance(ast, exp.Select) and not ast.args.get("limit"):
                return ast.limit(1000)
            return None

        assert asql.transpile("from t", plugins=[plugin], write="postgres") == [
            "SELECT * FROM t LIMIT 1000"
        ]
        assert seen == ["postgres"]
        assert asql.transpile("from t limit 5", plugins=[plugin]) == [
            "SELECT * FROM t LIMIT 5"
        ]

    def test_check_can_reject_a_query(self):
        plugin = asql.Plugin("policy")

        @plugin.check(stage="parse")
        def no_select_star(ast, ctx):
            if any(
                isinstance(e, exp.Star)
                for s in ast.find_all(exp.Select)
                for e in s.expressions
            ):
                raise ASQLCompilationError("select the columns you need, not *")

        with pytest.raises(ASQLCompilationError, match="not \\*"):
            asql.transpile("from t", plugins=[plugin])
        assert asql.transpile("from t select a", plugins=[plugin]) == [
            "SELECT a FROM t"
        ]


class TestDialect:
    def test_without_the_plugin_the_function_is_unknown(self):
        assert asql.transpile("from t select pct(a, b) as p") == [
            "SELECT PCT(a, b) AS p FROM t"
        ]

    def test_dialect_class_is_built_once_and_not_registered_by_name(self):
        extended = asql.ASQL.with_plugins([PLUGIN])
        assert extended is asql.ASQL.with_plugins([PLUGIN])
        assert issubclass(extended, asql.ASQL)
        assert sorted(k for k in Dialect.classes if "asql" in k.lower()) == [
            "asql",
            "visual_asql",
            "visualasql",
        ]

    def test_instance_can_be_passed_as_read(self):
        dialect = asql.ASQL.with_plugins([PLUGIN])(pct_scale=10)
        assert asql.transpile("from t select pct(a, b) as p", read=dialect) == [
            "SELECT (10 * (a / NULLIF(b, 0))) AS p FROM t"
        ]

    def test_two_plugins_cannot_define_one_function(self):
        other = asql.Plugin("other")
        other.macro("pct(a, b)", "a / b")
        with pytest.raises(ValueError, match="function 'pct' is registered by both"):
            asql.transpile("from t", plugins=[PLUGIN, other])

    def test_a_plugin_cannot_redefine_a_stdlib_function(self):
        mine = asql.Plugin("mine")
        mine.macro("days_since(a)", "a")
        with pytest.raises(ValueError, match="function 'days_since'"):
            asql.transpile("from t", plugins=[mine])


class TestSteps:
    @staticmethod
    def _plugin() -> asql.Plugin:
        plugin = asql.Plugin("steps")

        def read_top(p):  # top 5 by revenue
            n = p._parse_number()
            p._match_text_seq("BY")
            return n, exp.Ordered(this=p._parse_column(), desc=True)

        @plugin.step("top", parse=read_top, writes=("order", "limit"))
        def top(lowering, query, operands):
            n, key = operands
            return query.order_by(key, copy=False).limit(n, copy=False)

        def read_keep(p):  # keep positive amount  →  where amount > 0
            p._match_text_seq("POSITIVE")
            return p._parse_column()

        @plugin.step("keep", parse=read_keep, writes=("where",))
        def keep(lowering, query, column):
            return query.where(
                exp.GT(this=column, expression=exp.Literal.number(0)),
                copy=False,
            )

        return plugin

    def compile(self, query: str) -> str:
        (sql,) = asql.transpile(query, plugins=[self._plugin()])
        return sql

    @pytest.mark.parametrize("writes", [("wher",), "where", ("where", 3)])
    def test_writes_is_checked_when_the_step_is_registered(self, writes):
        # Was a KeyError: 'wher' (or 'w') when a query used the step.
        plugin = asql.Plugin("typo")
        with pytest.raises(ValueError, match=r"writes.*'group'.*'where'"):
            plugin.step("typo", writes=writes)(lambda lowering, query, operands: query)

    def test_the_names_writes_takes_are_the_table_s(self):
        from asql.core.hooks import WRITES
        from asql.dialect.staging import STAGE_BEFORE

        assert set(STAGE_BEFORE) == WRITES

    def test_the_documented_staging_table_is_the_table(self):
        import re
        from pathlib import Path

        from asql.dialect.staging import STAGE_BEFORE

        page = Path(__file__).parent.parent / "docs" / "learn-more" / "plugins.md"
        documented = {}
        for line in page.read_text().splitlines():
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            names = re.findall(r'`"(\w+)"`', cells[0])
            if line.startswith('| `"') and len(cells) == 3:
                for name in names:
                    documented[name] = frozenset(re.findall(r"`(\w+)`", cells[2]))
        assert documented == dict(STAGE_BEFORE)
        assert "`distinct_on`" in page.read_text()

    def test_step_completes_the_select_it_follows(self):
        assert self.compile(
            "from orders group by region ( sum(amount) as revenue ) top 5 by revenue"
        ) == (
            "SELECT region, SUM(amount) AS revenue FROM orders GROUP BY region "
            "ORDER BY revenue DESC LIMIT 5"
        )

    def test_step_that_reads_output_is_staged_after_a_group(self):
        # `keep` writes a WHERE: it filters the grouped rows, from a CTE.
        sql = self.compile(
            "from orders group by region ( sum(amount) as revenue ) keep positive revenue"
        )
        assert sql == (
            "WITH __tmp1 AS (SELECT region, SUM(amount) AS revenue FROM orders "
            "GROUP BY region) SELECT * FROM __tmp1 WHERE revenue > 0"
        )

    def test_step_word_is_not_read_as_a_table_alias(self):
        assert self.compile("from orders top 3 by amount") == (
            "SELECT * FROM orders ORDER BY amount DESC LIMIT 3"
        )

    def test_steps_chain_with_the_built_in_ones(self):
        sql = self.compile(
            "from orders where status = 'paid' keep positive amount top 2 by amount select id"
        )
        assert sql == (
            "SELECT id FROM orders WHERE status = 'paid' AND amount > 0 "
            "ORDER BY amount DESC LIMIT 2"
        )

    def test_without_the_plugin_the_word_is_just_a_word(self):
        assert asql.transpile("from orders top") == ["SELECT * FROM orders AS top"]

    def test_a_plugin_cannot_take_a_built_in_step(self):
        plugin = asql.Plugin("clash")
        plugin.step("where", writes=())(lambda lowering, q, operands: q)
        with pytest.raises(ValueError, match="step 'where' is registered by both"):
            asql.transpile("from t", plugins=[plugin])


class TestOperators:
    @staticmethod
    def _plugin() -> asql.Plugin:
        plugin = asql.Plugin("operators")

        @plugin.operator("within range")
        def within_range(left, right):  # x within range [lo, hi]
            low, high = right.expressions
            return exp.Between(this=left, low=low, high=high)

        @plugin.operator("within")  # a shorter spelling of the same first word
        def within(left, right):
            return exp.In(this=left, expressions=right.expressions)

        @plugin.operator("absolute", position="prefix")
        def absolute(operand):
            return exp.Abs(this=operand)

        return plugin

    def compile(self, query: str) -> str:
        (sql,) = asql.transpile(query, plugins=[self._plugin()])
        return sql

    def test_infix_operator(self):
        assert self.compile("from t where amount within range [1, 9]") == (
            "SELECT * FROM t WHERE amount BETWEEN 1 AND 9"
        )

    def test_infix_operator_binds_at_comparison_level(self):
        assert self.compile("from t where a + 1 within range [1, 9] and b = 2") == (
            "SELECT * FROM t WHERE a + 1 BETWEEN 1 AND 9 AND b = 2"
        )

    def test_longest_spelling_wins(self):
        assert self.compile("from t where status within ['a', 'b']") == (
            "SELECT * FROM t WHERE status IN ('a', 'b')"
        )

    def test_operator_cannot_start_with_a_sql_keyword(self):
        plugin = asql.Plugin("bad")
        plugin.operator("is within")(lambda left, right: left)
        with pytest.raises(ValueError, match="cannot start with 'is'"):
            asql.transpile("from t", plugins=[plugin])

    def test_prefix_operator(self):
        assert self.compile("from t select absolute delta as d") == (
            "SELECT ABS(delta) AS d FROM t"
        )

    def test_built_in_operators_still_work_alongside(self):
        sql = self.compile(
            "from t where name contains 'x' and day of week d = 1 and n within range [1, 2]"
        )
        assert "name LIKE '%x%'" in sql and "n BETWEEN 1 AND 2" in sql

    def test_two_plugins_cannot_take_one_spelling(self):
        clash = asql.Plugin("clash")
        clash.operator("contains")(lambda left, right: left)
        with pytest.raises(ValueError, match="infix operator 'contains'"):
            asql.transpile("from t", plugins=[clash])


class TestSyntaxEscapeHatch:
    @staticmethod
    def _plugin() -> asql.Plugin:
        plugin = asql.Plugin("syntax")

        @plugin.syntax("_parse_unary")
        def percent(p, parse_next):  # 50 percent  →  50 / 100
            this = parse_next()
            if this is not None and p._match_text_seq("PERCENT"):
                return exp.Paren(
                    this=exp.Div(this=this, expression=exp.Literal.number(100))
                )
            return this

        return plugin

    def test_layer_wraps_a_parser_method(self):
        (sql,) = asql.transpile(
            "from t where rate > 50 percent", plugins=[self._plugin()]
        )
        assert sql == "SELECT * FROM t WHERE rate > (50 / 100)"

    def test_layer_sits_outside_the_built_in_layers(self):
        # `7 days ago` is itself a layer on the same method; both still apply.
        (sql,) = asql.transpile(
            "from t where d > 7 days ago and rate > 5 percent",
            plugins=[self._plugin()],
            write="postgres",
        )
        assert "INTERVAL '7 DAY'" in sql and "/ 100)" in sql

    def test_the_stdlib_parser_is_untouched(self):
        asql.transpile("from t where rate > 50 percent", plugins=[self._plugin()])
        assert asql.transpile("from t select 50 percent") == [
            "SELECT 50 AS percent FROM t"
        ]

    def test_unknown_method_is_refused(self):
        plugin = asql.Plugin("bad")
        plugin.syntax("_parse_nothing")(lambda p, parse_next: parse_next())
        with pytest.raises(ValueError, match="no method '_parse_nothing'"):
            asql.transpile("from t", plugins=[plugin])

    def test_table_entry(self):
        from sqlglot.tokens import TokenType

        plugin = asql.Plugin("tables")
        # A plugin's entry replaces the built-in one for the same token.
        plugin.table(
            "PRIMARY_PARSERS", TokenType.HASH, lambda p, token: exp.Literal.number(42)
        )
        assert asql.transpile("from t select # as n", plugins=[plugin]) == [
            "SELECT 42 AS n FROM t"
        ]
        assert asql.transpile("from t select # as n") == ["SELECT COUNT(*) AS n FROM t"]

    def test_unknown_table_is_refused(self):
        plugin = asql.Plugin("bad")
        plugin.table("NO_SUCH_TABLE", 1, 2)
        with pytest.raises(ValueError, match="no table 'NO_SUCH_TABLE'"):
            asql.transpile("from t", plugins=[plugin])


class TestRoundTrip:
    """What a plugin adds is printed back as it was written."""

    @staticmethod
    def _plugin() -> asql.Plugin:
        plugin = asql.Plugin("spelled")
        plugin.macro("safe_divide(a, b)", "a / nullif(b, 0)")

        @plugin.operator("within range")
        def within_range(left, right):
            low, high = right.expressions
            return exp.Between(this=left, low=low, high=high)

        @plugin.operator("absolute", position="prefix")
        def absolute(operand):
            return exp.Abs(this=operand)

        @plugin.spelling(exp.Sqrt)
        def root(node, gen):
            return f"root({gen.sql(node, 'this')})"

        @plugin.function
        def root(x):  # noqa: F811 - the function the spelling prints
            return exp.Sqrt(this=x)

        return plugin

    QUERY = (
        "from orders where amount within range [1, 9] "
        "select absolute discount as d, safe_divide(amount, tax) as r"
    )

    def _visual(self, query: str) -> tuple[str, list[dict]]:
        import json

        import sqlglot

        from asql.visual_dialect import VisualASQL

        dialect = asql.ASQL.with_plugins([self._plugin()])
        visual = VisualASQL.with_plugins([self._plugin()])
        (text,) = sqlglot.transpile(query, read=dialect(), write=visual())
        return text, json.loads(text)

    def test_origin_is_recorded_for_functions_and_operators(self):
        import sqlglot

        from asql.core.provenance import origin_of

        dialect = asql.ASQL.with_plugins([self._plugin()])
        tree = sqlglot.parse_one(self.QUERY, dialect=dialect())
        written = sorted(
            (origin.kind, origin.name)
            for origin in (origin_of(node) for node in tree.walk())
            if origin
        )
        assert written == [
            ("call", "safe_divide"),
            ("infix", "within range"),
            ("prefix", "absolute"),
        ]

    def test_json_spells_plugin_operators_as_written(self):
        text, _ = self._visual(self.QUERY)
        assert "amount within range " in text
        assert "absolute discount" in text
        assert "safe_divide(amount, tax)" in text
        assert "BETWEEN" not in text.upper()

    def test_json_reads_back_to_the_same_query(self):
        from asql.json_schema import json_to_asql

        plugins = [self._plugin()]
        _, pipelines = self._visual(self.QUERY)
        # (The text holds the plugin's operator: its registry reads it.)
        back = json_to_asql(pipelines, asql.ASQL.with_plugins(plugins).REGISTRY)
        assert asql.transpile(back, plugins=plugins) == asql.transpile(
            self.QUERY, plugins=plugins
        )

    def test_built_in_operators_are_spelled_as_written_in_the_json(self):
        _, pipelines = self._visual("from t where name contains 'x'")
        (where,) = pipelines[0]["transforms"]
        assert where["condition"] == "name contains 'x'"

    def test_spelling_prints_a_node_type_in_sql_to_asql(self):
        import sqlglot

        dialect = asql.ASQL.with_plugins([self._plugin()])
        (text,) = sqlglot.transpile(
            "SELECT SQRT(x) AS r FROM t", read="duckdb", write=dialect()
        )
        assert "root(x)" in text
        (plain,) = sqlglot.transpile(
            "SELECT SQRT(x) AS r FROM t", read="duckdb", write="asql"
        )
        assert "SQRT(x)" in plain

    def test_spelling_can_decline(self):
        import sqlglot

        plugin = asql.Plugin("declines")
        plugin.spelling(exp.Sqrt)(lambda node, gen: None)
        dialect = asql.ASQL.with_plugins([plugin])
        (text,) = sqlglot.transpile(
            "SELECT SQRT(x) AS r FROM t", read="duckdb", write=dialect()
        )
        assert "SQRT(x)" in text


class TestNaturalFormOfAPluginFunction:
    """PR #34 review, finding 6: `dbl amount` reached the function's builder
    directly, past the wrapper that checks its result and records the call."""

    @staticmethod
    def _plugin() -> asql.Plugin:
        plugin = asql.Plugin("natural")

        @plugin.function(natural=True)
        def dbl(x):
            return exp.Mul(this=x, expression=exp.Literal.number(2))

        @plugin.function(natural=True)
        def strn(x):
            return "oops"

        @plugin.function(natural=True)
        def nothing(x):
            return None

        return plugin

    def _compile(self, query: str) -> str:
        (sql,) = asql.transpile(query, plugins=[self._plugin()])
        return sql

    def test_both_forms_compile_alike(self):
        assert self._compile("from t select dbl amount as d") == self._compile(
            "from t select dbl(amount) as d"
        )

    @pytest.mark.parametrize(
        ("name", "says"),
        [
            ("strn", "function `strn` of the plugin `natural` returned a str"),
            ("nothing", "function `nothing` of the plugin `natural` returned None"),
        ],
    )
    def test_a_bad_result_is_the_same_error_in_both_forms(self, name, says):
        for call in (f"{name}(amount)", f"{name} amount"):
            with pytest.raises(ASQLCompilationError, match=says):
                self._compile(f"from t select {call} as d")

    def test_the_call_is_recorded(self):
        import sqlglot

        from asql.core.provenance import origin_of

        dialect = asql.ASQL.with_plugins([self._plugin()])
        tree = sqlglot.parse_one("from t select dbl amount as d", dialect=dialect())
        written = [
            (origin.kind, origin.name, [arg.sql() for arg in origin.args])
            for origin in (origin_of(node) for node in tree.walk())
            if origin
        ]
        assert written == [("call", "dbl", ["amount"])]

    def test_visual_round_trip_keeps_the_call(self):
        import json

        import sqlglot

        from asql.json_schema import json_to_asql
        from asql.visual_dialect import VisualASQL

        plugins = [self._plugin()]
        query = "from t select dbl amount as d"
        dialect = asql.ASQL.with_plugins(plugins)
        visual = VisualASQL.with_plugins(plugins)
        (text,) = sqlglot.transpile(query, read=dialect(), write=visual())
        (select,) = json.loads(text)[0]["transforms"]
        (column,) = select["columns"]
        assert column["expression"] == "dbl(amount)"  # was "(amount * 2)"
        back = json_to_asql(json.loads(text))
        assert "dbl(amount) AS d" in back
        assert asql.transpile(back, plugins=plugins) == asql.transpile(
            query, plugins=plugins
        )

    def test_built_in_natural_functions_are_unchanged(self):
        assert self._compile(
            "from t group by month created_at (sum amount as s)"
        ) == self._compile("from t group by month(created_at) (sum(amount) as s)")


class TestReturnedNodeArity:
    """A function's parameters are its own. The node it returns is checked
    for what that node needs, not against the number of arguments of the
    call: `revenue(amount, status)` may return a one-argument `SUM`."""

    @staticmethod
    def _plugin() -> asql.Plugin:
        plugin = asql.Plugin("arity")

        @plugin.function
        def revenue(amount, status):
            paid = exp.EQ(this=status, expression=exp.Literal.string("paid"))
            return exp.Sum(this=exp.If(this=paid, true=amount))

        @plugin.function
        def shout(text, times, mark):
            return exp.Upper(this=text)

        plugin.macro("paid_total(amount, status)", "sum(status = 'paid' ? amount : 0)")
        return plugin

    def test_a_function_with_more_parameters_than_its_node_has_slots(self):
        (sql,) = asql.transpile(
            "from orders select revenue(amount, status) as r", plugins=[self._plugin()]
        )
        assert sql == (
            "SELECT SUM(CASE WHEN status = 'paid' THEN amount END) AS r FROM orders"
        )
        (sql,) = asql.transpile(
            "from t select shout(name, 3, '!') as s", plugins=[self._plugin()]
        )
        assert sql == "SELECT UPPER(name) AS s FROM t"

    def test_a_macro_too(self):
        (sql,) = asql.transpile(
            "from orders select paid_total(amount, status) as r",
            plugins=[self._plugin()],
        )
        assert "SUM(CASE WHEN status = 'paid' THEN amount ELSE 0 END)" in sql

    def test_a_def_too(self):
        (sql,) = asql.transpile(
            "def paid(amount, status) = sum(status = 'paid' ? amount : 0)\n"
            "from orders select paid(amount, status) as r"
        )
        assert "SUM(CASE WHEN status = 'paid' THEN amount ELSE 0 END)" in sql

    def test_the_function_s_own_arity_is_still_checked(self):
        with pytest.raises(ASQLCompilationError, match="ERR-ARGUMENT-COUNT"):
            asql.transpile(
                "from orders select revenue(amount) as r", plugins=[self._plugin()]
            )
        with pytest.raises(ASQLCompilationError, match="ERR-ARGUMENT-COUNT"):
            asql.transpile(
                "from orders select revenue(a, b, c) as r", plugins=[self._plugin()]
            )

    def test_a_node_missing_a_required_argument_is_still_refused(self):
        plugin = asql.Plugin("broken")

        @plugin.function
        def broken(a, b):
            return exp.Nullif(this=a)  # no `expression`

        with pytest.raises(sqlglot.errors.ParseError, match="expression"):
            asql.transpile("from t select broken(a, b) as r", plugins=[plugin])

    def test_sql_s_own_functions_keep_their_arity_check(self):
        with pytest.raises(sqlglot.errors.ParseError, match="number of provided"):
            asql.transpile("from t select prior(a, 1, 2, 3, 4) as r")


def _aggregates() -> asql.Plugin:
    plugin = asql.Plugin("aggregates")

    def paid(amount, status):
        return exp.If(
            this=exp.EQ(this=status, expression=exp.Literal.string("paid")),
            true=amount,
        )

    # Declared: the node is not one sqlglot knows as an aggregate.
    @plugin.function(aggregate=True)
    def revenue(amount, status):
        return exp.Anonymous(this="SUM", expressions=[paid(amount, status)])

    # Inferred: the node is an `exp.AggFunc`.
    @plugin.function
    def paid_total(amount, status):
        return exp.Sum(this=paid(amount, status))

    @plugin.function(aggregate=True, natural=True)
    def net(amount):
        return exp.Sum(this=exp.Mul(this=amount, expression=exp.Literal.number(2)))

    plugin.macro(
        "margin(r, c)", "(sum(r) - sum(c)) / nullif(sum(r), 0)", aggregate=True
    )
    plugin.builder(
        "MIDDLE", lambda args: exp.Median(this=args[0]), aggregate=True, natural=True
    )
    return plugin


AGGREGATES = _aggregates()
_PAID = "SUM(CASE WHEN status = 'paid' THEN amount END)"


def _same(left: str, right: str) -> bool:
    return sqlglot.parse_one(left, read="duckdb") == sqlglot.parse_one(
        right, read="duckdb"
    )


class TestAggregates:
    def _compile(self, query: str, **kwargs) -> str:
        (sql,) = asql.transpile(query, plugins=[AGGREGATES], **kwargs)
        return sql

    def test_registry_knows_them(self):
        from asql.stdlib import REGISTRY

        declared = REGISTRY.extended([AGGREGATES]).aggregate_functions()
        assert {"REVENUE", "NET", "MARGIN", "MIDDLE"} <= declared
        assert "PAID_TOTAL" not in declared
        # ASQL's own are declared the same way, second names included.
        assert {
            "SUM",
            "TOTAL",
            "AVG",
            "AVERAGE",
            "COUNT",
            "UNIQ",
            "MIN",
            "MINIMUM",
            "MAX",
            "MAXIMUM",
        } <= REGISTRY.aggregate_functions()
        assert "MONTH" not in REGISTRY.aggregate_functions()

    def test_no_name_list_is_left_in_the_parser(self):
        from asql.dialect.parser import ASQLParser

        assert not hasattr(ASQLParser, "_AGG_BLOCK_FUNCS")

    def test_a_declared_aggregate_opens_a_block_without_an_alias(self):
        assert _same(
            self._compile("from orders group by region (revenue(amount, status))"),
            f"SELECT region, {_PAID} AS revenue_amount FROM orders GROUP BY region",
        )

    def test_an_inferred_aggregate_does_too(self):
        assert _same(
            self._compile("from orders group by region (paid_total(amount, status))"),
            f"SELECT region, {_PAID} AS paid_total_amount FROM orders GROUP BY region",
        )

    def test_a_macro_and_a_def(self):
        assert _same(
            self._compile("from orders group by region (margin(amount, cost))"),
            "SELECT region, ((SUM(amount) - SUM(cost)) / NULLIF(SUM(amount), 0)) "
            "AS margin_amount FROM orders GROUP BY region",
        )
        assert _same(
            asql.transpile(
                "def paid(a, s) = sum(s = 'paid' ? a : 0)\n"
                "from orders group by region (paid(amount, status))"
            )[0],
            "SELECT region, SUM(CASE WHEN status = 'paid' THEN amount ELSE 0 END) "
            "AS paid_amount FROM orders GROUP BY region",
        )

    @pytest.mark.parametrize(
        "block", ["net(amount)", "net amount", "net of amount", "net_amount"]
    )
    def test_the_paren_free_spellings_open_a_block(self, block):
        assert _same(
            self._compile(f"from orders group by region ({block})"),
            "SELECT region, SUM(amount * 2) AS net_amount FROM orders GROUP BY region",
        )

    def test_a_raw_builder(self):
        assert _same(
            self._compile("from orders group by region (middle(amount), middle tax)"),
            "SELECT region, MEDIAN(amount) AS median_amount, MEDIAN(tax) AS median_tax "
            "FROM orders GROUP BY region",
        )

    def test_several_and_mixed_with_built_in_ones(self):
        assert _same(
            self._compile(
                "from orders group by region, status "
                "(sum(amount), revenue(amount, status), #)"
            ),
            f"SELECT region, status, SUM(amount) AS sum_amount, {_PAID} AS "
            "revenue_amount, COUNT(*) AS num FROM orders GROUP BY region, status",
        )

    def test_order_by_the_alias(self):
        sql = self._compile(
            "from orders group by region (revenue(amount, status)) "
            "order by -revenue_amount"
        )
        assert sql.endswith("ORDER BY revenue_amount DESC")
        sql = self._compile(
            "from orders group by region (revenue(amount, status) as revenue) "
            "order by -revenue"
        )
        assert sql.endswith("ORDER BY revenue DESC")

    def test_the_alias_follows_the_function_s_template(self):
        # The written name is the function's name to every alias setting.
        sql = self._compile(
            "SET alias_templates.revenue = '{prefix}';\n"
            "from orders group by region (revenue(amount, status)) order by -revenue"
        )
        assert _same(
            sql,
            f"SELECT region, {_PAID} AS revenue FROM orders GROUP BY region "
            "ORDER BY revenue DESC",
        )

    def test_named_in_a_plain_select_too(self):
        assert _same(
            self._compile("from orders select revenue(amount, status)"),
            f"SELECT {_PAID} AS revenue_amount FROM orders",
        )

    def test_a_later_step_reads_the_name(self):
        sql = self._compile(
            "from orders group by region (revenue(amount, status)) "
            "where revenue_amount > 10"
        )
        assert "WHERE revenue_amount > 10" in sql

    def test_a_function_call_as_a_key_is_still_a_key(self):
        # `month(created_at)` at the end of the keys is a call, not a block.
        assert _same(
            self._compile("from orders group by month(created_at)"),
            asql.transpile("from orders group by month(created_at)")[0],
        )
        # A function that is not an aggregate, with a non-aggregate argument.
        sql = asql.transpile("from orders group by clean (upper(region))")[0]
        assert "CLEAN(UPPER(region))" in sql

    def test_sqlglot_s_own_aggregates_are_inferred(self):
        assert _same(
            asql.transpile("from orders group by region (count_if(amount > 1))")[0],
            "SELECT region, COUNT_IF(amount > 1) FROM orders GROUP BY region",
        )

    def test_round_trip(self):
        from asql.testing import check_plugin

        check_plugin(
            AGGREGATES,
            [
                "from orders group by region (revenue(amount, status))",
                "from orders group by region (paid_total(amount, status) as p)",
                "from orders group by region (net amount, margin(amount, cost))",
            ],
        )


def _word_steps() -> asql.Plugin:
    from sqlglot.tokens import TokenType

    from asql.core import followed_by

    plugin = asql.Plugin("word-steps")

    # `score` is a column wherever `by` does not follow it.
    def read_score(p):
        p._match_text_seq("BY")
        return exp.Ordered(this=p._parse_column(), desc=True)

    @plugin.step("score", parse=read_score, guard=followed_by("BY"), writes=("order",))
    def score(lowering, query, key):
        return query.order_by(key, copy=False)

    # After a paren-free function `tail` is its column unless a number follows.
    @plugin.step(
        "tail",
        starts_with=lambda p: bool(p._next and p._next.token_type == TokenType.NUMBER),
        parse=lambda p: p._parse_number(),
        writes=("limit",),
    )
    def tail(lowering, query, n):
        return query.limit(n, copy=False)

    # `export as csv`: after a function word that is also a column and its alias.
    def read_export(p):
        p._match(TokenType.ALIAS)
        p._advance()

    # It writes nothing: the query is as it was.
    @plugin.step("export", parse=read_export, starts_with=("AS",), writes=())
    def export(lowering, query, operands):
        return query

    return plugin


WORD_STEPS = _word_steps()


def _udaf() -> asql.Plugin:
    plugin = asql.Plugin("udaf")

    # A warehouse's own aggregate: nothing sqlglot knows to be one.
    @plugin.function(aggregate=True)
    def my_agg(x):
        return exp.Anonymous(this="MY_AGG", expressions=[x])

    return plugin


_ITEMS = "from orders & order_items on orders.order_id = order_items.order_id "
_MOST = "(from orders select max(cost))"


def _without_parentheses(outcome: str) -> str:
    """An outcome with the parentheses a plugin function puts around an
    argument taken out; an error code as it is."""
    if outcome.startswith(("ERR-", "WARN-")):
        return outcome
    tree = sqlglot.parse_one(outcome, read="duckdb")
    return tree.transform(
        lambda node: node.this if isinstance(node, exp.Paren) else node
    ).sql("duckdb")


class TestADeclaredAggregateIsOneEverywhere:
    """Every pass that asks "is this an aggregate" gives a function declared
    `aggregate=True` the answer it gives `stddev`, an aggregate sqlglot
    knows and no pass has a rule of its own for. The passes used to test
    the node's class (`exp.AggFunc`), which an `exp.Anonymous` is not."""

    @staticmethod
    def _outcome(query: str, function: str, write: str, schema: bool) -> str:
        from tests.execution.test_execution import _fanout_schema

        try:
            (sql,) = asql.transpile(
                query.replace("AGG(", f"{function}("),
                write=write,
                plugins=[_udaf()],
                schema=_fanout_schema() if schema else None,
            )
        except asql.errors.ASQLError as error:
            return str(error.code)
        return sql.replace(function.upper(), "AGG").replace(function, "AGG")

    @pytest.mark.parametrize(
        ("query", "write", "schema"),
        [
            # Each of these differs from the built-in without the helper
            # (`is_aggregate` answering for `exp.AggFunc` alone).
            # (a) alias reuse: an alias read inside an aggregate, on a target
            # without lateral aliases
            ("from orders select cost as c, AGG(c) as total", "postgres", False),
            # (e) spine: a key read inside an aggregate is the table's
            # column, not the spine's
            (
                "from orders spine by month(created_at) (AGG(month(created_at)) as m)",
                "duckdb",
                False,
            ),
            (
                f"from orders select cost as c, AGG(c + {_MOST}) as total",
                "postgres",
                False,
            ),
            # (b) fan-out: the one side's aggregate over a join that repeats
            # its rows is protected, or refused where it cannot be
            (_ITEMS + "select AGG(orders.shipping_cost) as ship", "duckdb", True),
            (
                _ITEMS
                + "group by orders.customer_id (AGG(orders.shipping_cost) as ship)",
                "duckdb",
                True,
            ),
            (
                _ITEMS + "group by orders.customer_id (AGG(orders.shipping_cost) as "
                "ship, AGG(order_items.quantity) as q)",
                "duckdb",
                True,
            ),
            (
                _ITEMS + "group by orders.customer_id (AGG(order_items.quantity) as q)",
                "duckdb",
                True,
            ),
            (
                _ITEMS
                + "group by order_items.product_id (AGG(orders.shipping_cost) as ship)",
                "duckdb",
                True,
            ),
            (
                _ITEMS + f"select AGG(orders.shipping_cost + {_MOST}) as ship",
                "duckdb",
                True,
            ),
            # (c) where it may be written, and what it reads
            ("from orders group by AGG(cost)", "duckdb", False),
            ("from orders limit 3 select AGG(cost) as total", "duckdb", False),
            ("from orders order by cost select AGG(cost) as total", "duckdb", False),
            ("from orders offset 2 select AGG(cost) as total", "duckdb", False),
            # (d) an argument with an aggregate of its own in it (a scalar
            # subquery's) is still the argument of one aggregate call
            (f"from orders group by AGG(cost + {_MOST})", "duckdb", False),
            (
                f"from orders limit 3 select AGG(cost + {_MOST}) as total",
                "duckdb",
                False,
            ),
            (
                f"from orders order by cost select AGG(cost + {_MOST}) as total",
                "duckdb",
                False,
            ),
            (
                f"from orders limit 3 select AGG(case when cost > {_MOST} then 1 end) "
                "as total",
                "duckdb",
                False,
            ),
        ],
    )
    def test_as_a_built_in_aggregate(self, query: str, write: str, schema: bool):
        declared = self._outcome(query, "my_agg", write, schema)
        built_in = self._outcome(query, "stddev", write, schema)
        assert _without_parentheses(declared) == _without_parentheses(built_in)

    def test_an_expansion_made_of_aggregates_is_its_parts(self):
        # `(sum(r) - sum(c)) / sum(r)` is not one aggregate call: the sums
        # are, and each is found as one (here, by the alias pass).
        plugin = asql.Plugin("margin")

        @plugin.function(aggregate=True)
        def margin(revenue, cost):
            return exp.Div(
                this=exp.paren(
                    exp.Sub(this=exp.Sum(this=revenue), expression=exp.Sum(this=cost))
                ),
                expression=exp.Sum(this=revenue.copy()),
            )

        (sql,) = asql.transpile(
            "from orders select cost as c, margin(c, c) as m",
            write="postgres",
            plugins=[plugin],
        )
        # The alias is read inside each sum, as inside a built-in one: no
        # stage for `c`, as an aggregate that hid its parts would need.
        assert "WITH" not in sql
        assert sql.count("SUM(cost)") == 3

    def test_what_those_are(self):
        # So that the comparison above is not of two wrong answers.
        outcome = self._outcome
        assert outcome("from orders group by AGG(cost)", "my_agg", "duckdb", False) == (
            "ERR-AGGREGATE-IN-GROUP-BY"
        )
        assert (
            outcome(
                "from orders select cost as c, AGG(c) as total",
                "my_agg",
                "postgres",
                False,
            )
            == "SELECT cost AS c, AGG(cost) AS total FROM orders"
        )
        assert (
            outcome(
                _ITEMS + "group by orders.customer_id (AGG(orders.shipping_cost) as "
                "ship, AGG(order_items.quantity) as q)",
                "my_agg",
                "duckdb",
                True,
            )
            == "ERR-FANOUT-UNPROTECTED"
        )
        assert "SELECT DISTINCT order_items.order_id" in outcome(
            _ITEMS + "select AGG(orders.shipping_cost) as ship",
            "my_agg",
            "duckdb",
            True,
        )


class TestWordStepStarts:
    def _compile(self, query: str) -> str:
        (sql,) = asql.transpile(query, plugins=[WORD_STEPS])
        return sql

    def test_a_guarded_word_is_a_column_elsewhere(self):
        assert _same(
            self._compile("from games where score > 3 order by score"),
            "SELECT * FROM games WHERE score > 3 ORDER BY score NULLS FIRST",
        )
        assert _same(
            self._compile("from games select id, score"),
            "SELECT id, score FROM games",
        )

    def test_a_guarded_word_starts_its_step(self):
        assert _same(
            self._compile("from games where level > 3 score by points"),
            "SELECT * FROM games WHERE level > 3 ORDER BY points DESC",
        )

    def test_starts_with_a_check(self):
        # `max tail latest`: no number follows, so `tail` is the column.
        assert _same(
            self._compile("from logs select max tail latest"),
            "SELECT MAX(tail) AS latest FROM logs",
        )
        assert _same(
            self._compile("from logs select max size tail 5"),
            "SELECT MAX(size) AS max_size FROM logs LIMIT 5",
        )

    def test_starts_with_words(self):
        assert _same(
            self._compile("from logs select max export"),
            "SELECT MAX(export) AS max_export FROM logs",
        )
        assert _same(
            self._compile("from logs select max size export as csv"),
            "SELECT MAX(size) AS max_size FROM logs",
        )

    def test_a_step_that_starts_with_as_is_ambiguous_after_a_function_word(self):
        # As `max stash as v` is: `max(export) as csv`, or `max` and a step.
        with pytest.raises(asql.errors.ASQLSyntaxError) as error:
            self._compile("from logs select max export as csv")
        assert error.value.code == "ERR-STEP-WORD-OR-COLUMN"

    def test_asql_s_own_steps_say_it_the_same_way(self):
        from asql.dialect.parser import ASQLParser
        from asql.stdlib import REGISTRY

        steps = REGISTRY.steps
        for word in ("NUMBER", "RANK", "DENSE", "SPINE"):
            assert steps[word].guard is not None, word
        assert steps["DEDUPLICATE"].starts_with == ("BY",)
        assert steps["STASH"].starts_with == ("AS",)
        assert callable(steps["SAMPLE"].starts_with)
        assert callable(steps["RECURSE"].starts_with)
        assert not hasattr(ASQLParser, "_STEP_STARTS_WITH")
        assert not hasattr(ASQLParser, "_ranking_keyword_starts_step")

    def test_the_parser_names_no_step(self):
        import inspect

        from asql.dialect import parser
        from asql.stdlib import REGISTRY

        # Whether a word is its step or a column is the registration's to
        # say. (`explode` is also table syntax, `from posts explode tags as
        # tag`, which the parser reads by name.)
        source = inspect.getsource(parser)
        named = [
            word
            for word, step in REGISTRY.steps.items()
            if step.token is None and f'"{word}"' in source
        ]
        assert named == ["EXPLODE"]


# What a step's `parse` half or a syntax layer may call on the parser besides
# sqlglot's own methods: the documented surface (docs/learn-more/plugins.md).
PARSER_SURFACE = (
    "raise_coded",
    "coded_error",
    "expect",
    "expect_word",
    "unexpected",
    "setting",
    "pivots_as_steps",
    "aggregate_block",
    "in_aggregate_block",
    "step_end",
    "parse_within",
    "parse_step_expression",
    "parse_step_projections",
    "word_starts_step",
    "starts_join_step",
    "parenthesis_ends_step",
    "apply_star_column_override",
    "advance_past_count_star",
)

# What a step's `apply` half is given to stage the query, read a setting and
# refuse: the documented surface of `asql.dialect.lowering.Lowering`.
LOWERING_SURFACE = (
    "close_stage",
    "stage_for",
    "setting",
    "raise_coded",
    "coded_error",
    "step",
    "pipeline",
    "dialect",
)


def _surface_plugin() -> asql.Plugin:
    plugin = asql.Plugin("surface")

    def read_top(p):  # top 5 by amount
        n = p.expect(p._parse_number(), "a number", after="top")
        p.expect_word("by", after=f"top {n.name}")
        key = p.expect(p._parse_column(), "a column", after="by")
        return n, exp.Ordered(this=key, desc=True)

    @plugin.step("top", parse=read_top, writes=("order", "limit"))
    def top(lowering, query, operands):
        n, key = operands
        return query.order_by(key, copy=False).limit(n, copy=False)

    def read_keep(p):  # keep <condition>: a `where` over the rows so far
        return p.expect(p.parse_step_expression(), "a condition", after="keep")

    # Not staged by the framework: the step closes the query itself.
    @plugin.step("keep", parse=read_keep, writes=())
    def keep(lowering, query, condition):
        return lowering.close_stage(query).where(condition, copy=False)

    return plugin


SURFACE = _surface_plugin()


class TestParserSurface:
    def _compile(self, query: str) -> str:
        (sql,) = asql.transpile(query, plugins=[SURFACE])
        return sql

    @pytest.mark.parametrize("name", PARSER_SURFACE)
    def test_the_names_are_public_and_documented(self, name):
        from pathlib import Path

        from asql.dialect.parser import ASQLParser

        member = getattr(ASQLParser, name)
        assert not hasattr(ASQLParser, f"_{name}")
        if callable(member):
            assert member.__doc__, name
        page = Path(__file__).parent.parent / "docs" / "learn-more" / "plugins.md"
        assert f"`p.{name}" in page.read_text(), name

    @pytest.mark.parametrize("name", LOWERING_SURFACE)
    def test_the_names_of_the_lowering_are_public_and_documented(self, name):
        from pathlib import Path

        from asql.dialect.lowering import Lowering
        from asql.dialect.parser import ASQLParser

        # Staging is the lowering's: the parser a `parse` half is given
        # has no query to close.
        assert not hasattr(ASQLParser, "close_stage")
        assert not hasattr(ASQLParser, "stage_for")
        # `pipeline` and `dialect` are set on the instance.
        assert hasattr(Lowering, name) or name in ("pipeline", "dialect")
        page = Path(__file__).parent.parent / "docs" / "learn-more" / "plugins.md"
        assert f"`lowering.{name}" in page.read_text(), name

    def test_the_stdlib_calls_no_private_name_of_asql_s_own(self):
        import re
        from pathlib import Path

        from sqlglot.parser import Parser

        import asql.stdlib
        from asql.dialect.parser import ASQLParser

        own = {
            name
            for name in vars(ASQLParser)
            if name.startswith("_") and not hasattr(Parser, name)
        }
        called = {
            (path.name, name)
            for path in Path(asql.stdlib.__file__).parent.rglob("*.py")
            for name in re.findall(r"\b(?:p|parser)\.(_\w+)", path.read_text())
            if name in own
        }
        assert called == set()

    def test_a_missing_part_is_a_positioned_coded_error(self):
        assert _same(
            self._compile("from orders top 5 by amount"),
            "SELECT * FROM orders ORDER BY amount DESC LIMIT 5",
        )
        with pytest.raises(asql.errors.ASQLSyntaxError) as error:
            self._compile("from orders top five by amount")
        assert error.value.code == "ERR-MISSING-EXPRESSION"
        assert "Expected a number after `top`" in str(error.value)
        assert error.value.errors[0]["highlight"] == "five"

        with pytest.raises(asql.errors.ASQLSyntaxError) as error:
            self._compile("from orders top 5 amount")
        assert error.value.code == "ERR-MISSING-KEYWORD"
        assert "Expected `by` after `top 5`" in str(error.value)

        with pytest.raises(asql.errors.ASQLSyntaxError) as error:
            self._compile("from orders top 5 by")
        assert error.value.code == "ERR-MISSING-EXPRESSION"

    def test_staging_and_the_step_s_expression(self):
        assert _same(
            self._compile(
                "from orders group by region (sum(amount) as total) "
                "keep total > 10 order by region"
            ),
            "WITH __tmp1 AS (SELECT region, SUM(amount) AS total FROM orders "
            "GROUP BY region) SELECT * FROM __tmp1 WHERE total > 10 "
            "ORDER BY region NULLS FIRST",
        )
        with pytest.raises(asql.errors.ASQLSyntaxError) as error:
            self._compile("from orders keep")
        assert error.value.code == "ERR-MISSING-EXPRESSION"


def _per_target() -> asql.Plugin:
    plugin = asql.Plugin("per-target")

    def call(name: str, *args: exp.Expr) -> exp.Expr:
        return exp.Anonymous(this=name, expressions=list(args))

    @plugin.function(
        targets={
            "bigquery": lambda d: call("FORMAT_DATE", exp.Literal.string("%A"), d),
            ("postgres", "redshift"): lambda d: call(
                "TO_CHAR", d, exp.Literal.string("Day")
            ),
        }
    )
    def weekday_name(d):
        """The name of the day of the week."""
        return call("DAYNAME", d)

    # A target's builder may take the context; there the target is known.
    def seen(d, ctx):
        return call("SEEN_ON_" + ctx.target.upper(), d)

    @plugin.function(targets={"snowflake": seen, "mysql": seen})
    def probe(d, ctx):
        assert ctx.target is None  # at parse time
        return call("SEEN_NOWHERE", d)

    plugin.builder(
        "SHOUT",
        lambda args: exp.Upper(this=args[0]),
        targets={"postgres": lambda args: call("PG_SHOUT", *args)},
    )

    @plugin.operator(
        "per mille",
        targets={
            "bigquery": lambda left, right: call(
                "SAFE_DIVIDE", left * exp.Literal.number(1000), right
            )
        },
    )
    def per_mille(left, right):
        return left * exp.Literal.number(1000) / right

    return plugin


PER_TARGET = _per_target()


class TestFunctionsPerTarget:
    def _compile(self, query: str, target: str = "duckdb") -> str:
        (sql,) = asql.transpile(query, plugins=[PER_TARGET], write=target)
        return sql

    @pytest.mark.parametrize(
        ("target", "expected"),
        [
            ("duckdb", "SELECT DAYNAME(d) AS day FROM t"),
            ("snowflake", "SELECT DAYNAME(d) AS day FROM t"),
            ("bigquery", "SELECT FORMAT_DATE('%A', d) AS day FROM t"),
            ("postgres", "SELECT TO_CHAR(d, 'Day') AS day FROM t"),
            ("redshift", "SELECT TO_CHAR(d, 'Day') AS day FROM t"),
        ],
    )
    def test_the_target_s_builder_is_the_expansion(self, target, expected):
        assert self._compile("from t select weekday_name(d) as day", target) == expected

    def test_a_target_s_builder_sees_the_target(self):
        query = "from t select probe(d) as p"
        assert "SEEN_NOWHERE(d)" in self._compile(query)
        assert "SEEN_ON_SNOWFLAKE(d)" in self._compile(query, "snowflake")
        assert "SEEN_ON_MYSQL(d)" in self._compile(query, "mysql")

    def test_a_raw_builder_and_an_operator(self):
        assert self._compile("from t select shout(name) as n") == (
            "SELECT UPPER(name) AS n FROM t"
        )
        assert self._compile("from t select shout(name) as n", "postgres") == (
            "SELECT PG_SHOUT(name) AS n FROM t"
        )
        assert "SAFE_DIVIDE(a * 1000, b)" in self._compile(
            "from t select a per mille b as rate", "bigquery"
        )
        assert "(a * 1000) / b" in self._compile("from t select a per mille b as rate")

    def test_everywhere_a_call_can_be_written(self):
        sql = self._compile(
            "from t where weekday_name(d) = 'Monday' "
            "group by weekday_name(d) as day (# as n) order by day",
            "bigquery",
        )
        assert sql.count("FORMAT_DATE('%A', d)") == 2
        assert "DAYNAME" not in sql

    def test_the_arguments_are_the_ones_the_parse_passes_rewrote(self):
        # A parse-stage pass gives `week(d)` its first day; the target's
        # builder gets that node, not the argument as it was written.
        def compiled(call: str) -> str:
            (sql,) = asql.transpile(
                f"from t select {call} as day",
                plugins=[PER_TARGET],
                write="bigquery",
                week_start="sunday",
            )
            return sql

        week = (
            compiled("week(d)").removeprefix("SELECT ").removesuffix(" AS day FROM t")
        )
        assert "SUNDAY" in week or "INTERVAL" in week
        assert compiled("weekday_name(week(d))") == (
            f"SELECT FORMAT_DATE('%A', {week}) AS day FROM t"
        )

    def test_nested(self):
        sql = self._compile(
            "from t select weekday_name(probe(shout(d))) as day", "postgres"
        )
        assert "TO_CHAR(SEEN_NOWHERE(PG_SHOUT(d)), 'Day')" in sql

    def test_the_name_it_was_given_stays(self):
        # Named at parse time, from the call as written.
        default = self._compile("from t select weekday_name(d)")
        bigquery = self._compile("from t select weekday_name(d)", "bigquery")
        assert default.split(" AS ")[1:] == bigquery.split(" AS ")[1:]

    def test_the_written_call_round_trips(self):
        from asql.testing import check_plugin

        query = "from t select a per mille b as rate, weekday_name(d) as day"
        (visual,) = asql.transpile(query, plugins=[PER_TARGET], write=asql.VisualASQL)
        assert "weekday_name" in visual
        assert "per mille" in visual
        check_plugin(PER_TARGET, [query, "from t select probe(shout(d)) as p"])

    def test_asql_s_own_day_of_week_is_sqlglots_zero_based_node(self):
        # Day of week is not registered with `targets=`: it is sqlglot's
        # DayOfWeek with zero_based=True, which each target's generator
        # spells so that it counts from 0. A per-target
        # EXTRACT(DAYOFWEEK ...) counted from 1 on BigQuery.
        from asql.stdlib import REGISTRY

        names = {p.name for p in REGISTRY.passes}
        assert "day_of_week" not in names
        assert "day_of_week_bigquery" not in names
        assert not REGISTRY.functions["DAY_OF_WEEK"].targets
        for query in (
            "from t select day of week d as dow",
            "from t select day_of_week(d) as dow",
            "from t select dayofweek(d) as dow",
        ):
            assert asql.transpile(query, write="bigquery") == [
                "SELECT (EXTRACT(DAYOFWEEK FROM d) - 1) AS dow FROM t"
            ]
            assert asql.transpile(query, write="postgres") == [
                "SELECT EXTRACT(DOW FROM d) AS dow FROM t"
            ]
            assert asql.transpile(query, write="duckdb") == [
                "SELECT DAYOFWEEK(d) AS dow FROM t"
            ]


class TestTargetNames:
    """A `targets=` key is a dialect, by any name `write=` takes; a name
    that is none is refused when the plugin registers it."""

    @staticmethod
    def _weekday(**targets) -> asql.Plugin:
        plugin = asql.Plugin("names")
        plugin.builder(
            "WD",
            lambda args: exp.Anonymous(this="DAYNAME", expressions=args),
            targets={
                name: (lambda args: exp.Anonymous(this="PG_DAY", expressions=args))
                for name in targets.values()
            },
        )
        return plugin

    @pytest.mark.parametrize(
        "key", ["postgresql", "postgres", "Postgres", "POSTGRESQL"]
    )
    @pytest.mark.parametrize("write", ["postgresql", "postgres"])
    def test_an_alias_is_the_dialect(self, key, write):
        plugin = self._weekday(key=key)
        (sql,) = asql.transpile(
            "from t select wd(d) as x", plugins=[plugin], write=write
        )
        assert sql == "SELECT PG_DAY(d) AS x FROM t"

    @pytest.mark.parametrize("name", ["bigqury", "postgre", "sql", ""])
    def test_a_name_that_is_no_dialect_is_refused(self, name):
        with pytest.raises(ValueError, match="not a dialect") as error:
            self._weekday(key=name)
        assert repr(name) in str(error.value)

    def test_the_same_dialect_twice_is_refused(self):
        plugin = asql.Plugin("twice")
        with pytest.raises(ValueError, match="two builders for the target 'postgres'"):
            plugin.function(
                targets={"postgres": lambda d: d, "postgresql": lambda d: d}
            )(lambda d: d)

    def test_operators_and_functions_too(self):
        plugin = asql.Plugin("others")
        with pytest.raises(ValueError, match="not a dialect"):
            plugin.operator("nearly", targets={"bigqury": lambda a, b: a})
        with pytest.raises(ValueError, match="not a dialect"):
            plugin.function(targets={"bigqury": lambda d: d})

    def test_registering_imports_no_dialect(self):
        import subprocess
        import sys

        code = (
            "import sys, asql\n"
            "from sqlglot import exp\n"
            "p = asql.Plugin('p')\n"
            "p.builder('WD', exp.Upper.from_arg_list, targets={'snowflake': exp.Lower.from_arg_list})\n"
            "assert 'sqlglot.dialects.snowflake' not in sys.modules\n"
        )
        subprocess.run([sys.executable, "-c", code], check=True)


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


class TestAStepSaysWhetherItIsListed:
    """`listed=False`: another spelling of a step that is listed. Nothing
    is read off the keyword (the symbol joins are `ASQL_...` and unlisted
    because their registrations say so)."""

    @staticmethod
    def _plugin() -> Plugin:
        plugin = Plugin("spellings")

        def same(lowering: object, query: exp.Query) -> exp.Query:
            return query

        plugin.step("shown", writes=(), doc="A step.")(same)
        plugin.step("asql_x", writes=(), doc="Listed, whatever it is called.")(same)
        plugin.step("other", writes=(), doc="A spelling.", listed=False)(same)
        return plugin

    def test_in_what_the_registry_describes(self) -> None:
        described = asql.core.Registry([self._plugin()]).describe()["steps"]
        assert {step["keyword"] for step in described} == {"shown", "asql_x"}

    def test_in_the_ui_schema(self) -> None:
        from asql.stdlib import REGISTRY
        from asql.ui_schema import build_schema

        transforms = build_schema(REGISTRY.extended([self._plugin()]))["transforms"]
        assert {"shown", "asql_x"} <= set(transforms)
        assert "other" not in transforms

    def test_an_unlisted_step_is_still_a_step(self) -> None:
        sql = asql.transpile("from t other where a = 1", plugins=[self._plugin()])
        assert sql == asql.transpile("from t where a = 1")

    def test_the_symbol_joins_are_unlisted_by_registration(self) -> None:
        from asql.stdlib import REGISTRY

        unlisted = {s.keyword for s in REGISTRY.steps.values() if not s.listed}
        assert unlisted == {
            "ASQL_INNER_JOIN",
            "ASQL_QMARK_JOIN",
            "ASQL_FULL_JOIN",
            "ASQL_CROSS_JOIN",
        }
        described = {s["keyword"] for s in REGISTRY.describe()["steps"]}
        assert not {name.lower() for name in unlisted} & described
