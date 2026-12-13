"""A step's registration says how it is parsed, printed and kept in the JSON.

`tests/test_visual_roundtrip.py` checks that every step comes back as written;
these are the pieces under it: what the parser records, how a writer finds the
step for a part of a query that has no record (SQL, an edited tree), and what
happens to a step that says nothing.
"""

from __future__ import annotations

import json
import re
import typing as t
from pathlib import Path

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql import ASQL, Plugin
from asql.core.pipeline import PIPELINE_META
from asql.core.provenance import (
    written as text_read,
)
from asql.core.shapes import Shape
from asql.errors import ASQLCompilationError, ASQLError
from asql.json_schema import json_to_asql
from asql.stdlib import REGISTRY


def _read_newest(p: t.Any) -> exp.Expr:
    """The `parse` half of `newest <column>`: the column."""
    return t.cast(exp.Expr, p.expect(p._parse_column(), "a column", after="newest"))


def _newest() -> Plugin:
    """`newest <column>`: a step with no hook and no shape."""
    plugin = Plugin("newest")

    @plugin.step("newest", parse=_read_newest, writes=("order",))
    def newest(lowering: t.Any, query: exp.Query, key: exp.Expr) -> exp.Query:
        return query.order_by(exp.Ordered(this=key, desc=True), copy=False)

    return plugin


def _paid() -> Plugin:
    """`paid`: a filter with no hook and no operands. It folds into the
    WHERE of the SELECT it follows, as a step that writes "where" does."""
    plugin = Plugin("paid")

    @plugin.step("paid", writes=("where",))
    def paid(lowering: t.Any, query: exp.Query, operands: None) -> exp.Query:
        return query.where("paid", copy=False)

    return plugin


def _top(shape: str = "<n:number> by <key:ordering> [as <name:name>]") -> Plugin:
    plugin = Plugin("top")

    @plugin.step("top", shape=shape, writes=("order", "limit"))
    def top(lowering: t.Any, query: exp.Query, operands: t.Any) -> exp.Query:
        return query.order_by(*operands.key, copy=False).limit(operands.n, copy=False)

    return plugin


class TestTheParserReadsAPipeline:
    def test_a_step_is_its_registration_and_its_operands(self) -> None:
        tree = ASQL().parse("from orders where a > 1 limit 3")[0]
        assert tree is not None
        where, limit = tree.meta[PIPELINE_META].steps
        assert (where.keyword, where.text) == ("WHERE", "where a > 1")
        assert where.definition is ASQL.REGISTRY.steps["WHERE"]
        assert isinstance(where.operands, exp.GT)
        assert limit.text == "limit 3"

    def test_on_the_pipeline_in_the_order_written(self) -> None:
        query = "from orders where a > 1 limit 3"
        tree = ASQL().parse(query)[0]
        assert tree is not None
        record = tree.meta[PIPELINE_META]
        assert record.text == query and record.from_first
        assert [step.text for step in record.steps] == ["where a > 1", "limit 3"]
        # A step is its registration and the operands its parse half read.
        where = record.steps[0]
        assert (where.keyword, where.word) == ("WHERE", "where")
        assert where.operands.sql() == "a > 1"
        assert where.span == (12, 22)

    def test_the_text_of_the_statement_while_the_tree_is_that_one(self) -> None:
        query = "from orders where a > 1 limit 3"
        tree = ASQL().parse(query)[0]
        assert tree is not None
        record = text_read(tree)
        assert record is not None and record.text == query
        assert text_read(tree.copy()) is record
        tree.where("b > 2", copy=False)
        assert text_read(tree) is None

    def test_the_tree_does_not_share_the_operands(self) -> None:
        # What a pass does to the tree is not done to the pipeline.
        tree = ASQL().parse("from orders group by region (sum(amount))")[0]
        assert tree is not None
        (group,) = tree.meta[PIPELINE_META].steps
        assert group.operands.aggregates[0].sql() == "SUM(amount)"
        assert tree.expressions[1].alias == "sum_amount"
        assert not any(node is group.operands.keys[0] for node in tree.walk())

    def test_the_source_is_what_the_steps_read(self) -> None:
        tree = ASQL().parse("from orders where a > 1 limit 3 where b > 2")[0]
        assert tree is not None
        assert tree.meta[PIPELINE_META].source.sql() == "SELECT * FROM orders"

    def test_a_copy_keeps_the_pipeline(self) -> None:
        tree = ASQL().parse("from orders where a > 1")[0]
        assert tree is not None
        assert tree.copy().meta[PIPELINE_META] is tree.meta[PIPELINE_META]

    def test_the_operands_of_a_shape(self) -> None:
        tree = ASQL.with_plugins([_top()])().parse("from orders top 5 by -revenue")[0]
        assert tree is not None
        (top,) = tree.meta[PIPELINE_META].steps
        assert top.operands.n.name == "5"
        assert top.operands.name is None

    def test_a_step_def_is_its_steps_which_say_the_call(self) -> None:
        query = "def firsts(n) = order by id limit n\nfrom orders firsts(3)"
        tree = ASQL().parse(query)[0]
        assert tree is not None
        order, limit = tree.meta[PIPELINE_META].steps
        assert (order.keyword, limit.keyword) == ("ORDER BY", "LIMIT")
        assert order.call is limit.call and order.call.text == "firsts(3)"


class TestStepsAreFoundInSQL:
    """SQL has no record of a step: the registration's `recognise` finds it."""

    @pytest.mark.parametrize(
        ("sql", "written"),
        [
            (
                "SELECT * FROM posts CROSS JOIN UNNEST(tags) AS tag(tag)",
                "from posts\nexplode tags as tag",
            ),
            (
                "SELECT * FROM orders TABLESAMPLE BERNOULLI (10 PERCENT)",
                "from orders\nsample 10%",
            ),
            ("SELECT * EXCLUDE (a) FROM t", "from t\nexcept a"),
            ("SELECT * EXCLUDE (a), a AS b FROM t", "from t\nrename a as b"),
            # `*, expr AS name` is `select` unless `extend` wrote it.
            ("SELECT *, a + 1 AS b FROM t", "from t\nselect *, a + 1 AS b"),
        ],
    )
    def test_as_asql(self, sql: str, written: str) -> None:
        assert sqlglot.transpile(sql, read="duckdb", write="asql") == [written]

    def test_sample_n_is_written_as_sample_n(self) -> None:
        # `sample 5` is an ORDER BY and a LIMIT in a stage of its own.
        tree = ASQL().parse("from orders sample 5")[0]
        assert tree is not None
        tree.limit(9, copy=False)  # no longer the text it was read from
        text = tree.sql(dialect="asql")
        assert "sample 5" in text
        assert asql.transpile(text) == [tree.sql(dialect="duckdb")]


class TestAStepWithNoHook:
    """It is written as the text it was parsed from."""

    plugin = _newest()

    def test_is_written_as_it_was(self) -> None:
        query = "from orders where a > 1 newest created_at limit 3"
        (text,) = asql.transpile(query, write="asql", plugins=[self.plugin])
        assert text == query

    def test_is_a_raw_transform_in_the_json(self) -> None:
        (js,) = asql.transpile(
            "from orders newest created_at", write="visual_asql", plugins=[self.plugin]
        )
        (pipeline,) = json.loads(js)
        assert not pipeline.get("raw")
        assert [(s["type"], s["asql"]) for s in pipeline["transforms"]] == [
            ("raw", "newest created_at")
        ]

    @pytest.mark.parametrize(
        "query",
        [
            # The WHERE is `where`'s and `paid`'s: neither text says it all.
            "from orders where region = 'x' paid",
            "def fresh() = newest created_at\nfrom orders fresh()",
            # A step that writes "order" is staged after an ORDER BY: a
            # second ordering replaces the first.
            "from orders order by region newest created_at",
            "from orders newest created_at order by region",
        ],
    )
    def test_is_written_whatever_else_wrote_its_clause(self, query: str) -> None:
        plugins = [self.plugin, _paid()]
        text, _ = _both_ways(query, *plugins)  # each compiles to the query
        assert text == query

    def test_is_not_written_once_the_tree_was_changed(self) -> None:
        # The record is of the text that was read: what the tree holds now
        # is written, as the clauses the step built.
        dialect = ASQL.with_plugins([self.plugin])
        tree = dialect().parse("from orders newest created_at")[0]
        assert tree is not None
        tree.limit(3, copy=False)
        text = tree.sql(dialect=dialect)
        assert "newest" not in text
        assert asql.transpile(text) == [tree.sql(dialect="duckdb")]


class TestAShape:
    plugin = _top()

    def test_reads_prints_and_keeps_the_operands(self) -> None:
        query = "from orders top 5 by -revenue, id as best"
        (text,) = asql.transpile(query, write="asql", plugins=[self.plugin])
        assert text == query
        (js,) = asql.transpile(query, write="visual_asql", plugins=[self.plugin])
        (pipeline,) = json.loads(js)
        (transform,) = pipeline["transforms"]
        assert {k: transform[k] for k in ("type", "n", "key", "name")} == {
            "type": "top",
            "n": "5",
            "key": ["revenue DESC", "id"],
            "name": "best",
        }
        registry = ASQL.with_plugins([self.plugin]).REGISTRY
        back = json_to_asql([pipeline], registry)
        assert back.split() == [
            "from",
            "orders",
            "top",
            "5",
            "by",
            "revenue",
            "DESC,",
            "id",
            "as",
            "best",
        ]
        assert asql.transpile(back, plugins=[self.plugin]) == asql.transpile(
            query, plugins=[self.plugin]
        )

    def test_inside_a_def_it_is_the_call_that_is_written(self) -> None:
        query = "def best(n) = top n by -revenue\nfrom orders best(3)"
        text, back = _both_ways(query, self.plugin)
        assert text == query
        assert "best(3)" in back and "def best(n)" in back

    @pytest.mark.parametrize(
        ("query", "missing"),
        [("from orders top by x", "a number"), ("from orders top 5 revenue", "by")],
    )
    def test_says_what_is_missing(self, query: str, missing: str) -> None:
        with pytest.raises(ASQLError) as raised:
            asql.transpile(query, plugins=[self.plugin])
        assert missing in str(raised.value)

    @pytest.mark.parametrize(
        ("shape", "why"),
        [
            ("<n:wrong>", "is not `<name:kind>`"),
            ("[<n:number>]", "starts with a word"),
            ("by [<n:number>", "never closed"),
            ("<n:number> by <n:name>", "twice"),
        ],
    )
    def test_a_wrong_shape_is_refused_where_it_is_registered(
        self, shape: str, why: str
    ) -> None:
        with pytest.raises(ValueError, match=why):
            Shape(shape)

    def test_spells_a_transform_without_its_optional_part(self) -> None:
        shape = Shape("<n:number> by <key:ordering> [as <name:name>]")
        assert shape.spell("top", {"n": "5", "key": ["-a", "b"]}) == "top 5 by -a, b"


def test_the_shape_example_of_the_plugin_docs() -> None:
    # docs/learn-more/plugins.md, "How a step is written back".
    mine = Plugin("mine")

    @mine.step("top", shape="<n:number> by <key:ordering>", writes=("order", "limit"))
    def top(lowering: t.Any, query: exp.Query, operands: t.Any) -> exp.Query:
        return query.order_by(*operands.key, copy=False).limit(operands.n, copy=False)

    query = "from orders top 5 by -revenue"
    assert asql.transpile(query, write="asql", plugins=[mine]) == [query]
    (js,) = asql.transpile(query, write="visual_asql", plugins=[mine])
    (transform,) = json.loads(js)[0]["transforms"]
    assert {k: transform[k] for k in ("type", "n", "key")} == {
        "type": "top",
        "n": "5",
        "key": ["revenue DESC"],
    }
    assert asql.transpile(query, plugins=[mine]) == [
        "SELECT * FROM orders ORDER BY revenue DESC LIMIT 5"
    ]


class TestRegistrationsThatCannotBothBeWritten:
    def test_two_steps_for_one_clause(self) -> None:
        plugin = Plugin("filters")
        plugin.step(
            "keep", writes=(), slot="where", print=lambda stage, node, w: "keep"
        )(lambda lowering, query, operands: query)
        with pytest.raises(ValueError, match="both write the 'where' slot"):
            ASQL.with_plugins([plugin])

    def test_two_steps_for_one_transform_type(self) -> None:
        plugin = Plugin("limits")
        plugin.step(
            "cap", writes=(), json="limit", from_json=lambda transform, r: "cap"
        )(lambda lowering, query, operands: query)
        with pytest.raises(ValueError, match="both read the JSON transform 'limit'"):
            ASQL.with_plugins([plugin])

    def test_a_transform_type_needs_its_reader(self) -> None:
        with pytest.raises(ValueError, match="give both or neither"):
            Plugin("half").step("cap", writes=(), json="cap")

    def test_a_step_that_recognises_its_own_shares_the_clause(self) -> None:
        # `extend` and `select` both write the projection; `extend` says
        # which projections are its own.
        steps = [step.keyword for step in REGISTRY.steps_at("expressions")]
        assert steps[-1] == "SELECT" and "EXTEND" in steps[:-1]


class TestEveryStdlibStepSaysHowItIsWritten:
    def test_one_with_no_hook_comes_back_from_its_record(self) -> None:
        # A step that is one of several clauses in several stages (`per`,
        # `rank`, `recurse`, `spine`) says nothing: a query read from ASQL
        # has it as written, and SQL has no such step to find.
        hookless = [s for s in REGISTRY.steps.values() if s.print is None]
        assert {"RECURSE", "PER"} <= {step.keyword for step in hookless}
        for step in hookless:
            (text,) = asql.transpile(step.example, write="asql")
            assert text == step.example
            (js,) = asql.transpile(step.example, write="visual_asql")
            back = json_to_asql(json.loads(js))
            assert asql.transpile(back) == asql.transpile(step.example), back

    def test_a_transform_type_is_read_by_the_step_that_names_it(self) -> None:
        # A step without a type of its own is a `raw` transform (`per`,
        # `number`), or part of another step's (`left join` is a `join`).
        for kind, step in REGISTRY.json_steps().items():
            assert step.from_json is not None, kind
        assert {"where", "group_by", "join", "extend", "sample", "pivot"} <= set(
            REGISTRY.json_steps()
        )


class TestJSONTransforms:
    def test_an_unknown_type_is_a_coded_error(self) -> None:
        with pytest.raises(ASQLCompilationError) as raised:
            json_to_asql([{"from": {"table": "t"}, "transforms": [{"type": "nope"}]}])
        assert raised.value.code == "ERR-JSON-UNKNOWN-TYPE"

    def test_a_raw_transform_is_its_text(self) -> None:
        text = json_to_asql(
            [
                {
                    "from": {"table": "t"},
                    "transforms": [{"type": "raw", "asql": "where a > 1"}],
                }
            ]
        )
        assert text.split() == ["from", "t", "where", "a", ">", "1"]


# --- review of #53 ---------------------------------------------------------------


def _both_ways(query: str, *plugins: Plugin) -> list[str]:
    """`query` as ASQL text and through the visual JSON, each checked to
    compile to what `query` compiles to."""
    registry = ASQL.with_plugins(list(plugins)).REGISTRY
    (text,) = asql.transpile(query, write="asql", plugins=list(plugins))
    (js,) = asql.transpile(query, write="visual_asql", plugins=list(plugins))
    back = json_to_asql(json.loads(js), registry)
    expected = asql.transpile(query, plugins=list(plugins))
    for text_back in (text, back):
        again = asql.transpile(text_back, plugins=list(plugins))
        assert again == expected, text_back
    return [text, back]


def _docs_plugin() -> Plugin:
    """The steps of docs/learn-more/plugins.md, "How a step is written back",
    run as the page has them."""
    page = Path(__file__).parent.parent / "docs" / "learn-more" / "plugins.md"
    section = page.read_text().split("#### How a step is written back")[1]
    section = section.split("\n### ")[0]
    blocks = re.findall(r"```python\n(.*?)```", section, re.S)
    assert len(blocks) >= 3
    names: dict[str, t.Any] = {"asql": asql, "exp": exp, "mine": Plugin("mine")}
    for block in blocks:
        exec(block, names)  # noqa: S102
    return t.cast(Plugin, names["mine"])


class TestTheStepsOfThePluginDocs:
    plugin = _docs_plugin()

    def test_are_written_as_the_page_says(self) -> None:
        assert asql.transpile(
            "from orders top 5 by -revenue", write="asql", plugins=[self.plugin]
        ) == ["from orders top 5 by -revenue"]
        text, back = _both_ways("from orders recent 7", self.plugin)
        assert text == "from orders recent 7"
        assert back.split() == text.split()

    def test_the_hooks_write_a_tree_that_is_no_longer_its_text(self) -> None:
        # `recognise` of the page's `recent` goes by the record, which an
        # edited tree no longer has: the WHERE is written as the clause.
        dialect = ASQL.with_plugins([self.plugin])
        tree = dialect().parse("from orders recent 7")[0]
        assert tree is not None
        tree.limit(3, copy=False)
        text = tree.sql(dialect=dialect)
        assert asql.transpile(text) == [tree.sql(dialect="duckdb")]

    @pytest.mark.parametrize(
        "query",
        [
            "from orders where amount > 1 recent 7",
            "from orders recent 7 where amount > 1",
            "from orders where amount > 1 recent 7 where status = 'paid'",
        ],
    )
    def test_a_hook_never_drops_the_rest_of_its_clause(self, query: str) -> None:
        # `recent` shares the WHERE with another step: the clause is
        # written whole, by the step that owns it.
        for written in _both_ways(query, self.plugin):
            assert "amount > 1" in written, written


class TestAHookStepThatSharesAClause:
    """A step found only by the record the parser left is not asked to write
    a clause that holds more than its part."""

    @staticmethod
    def _plugin() -> Plugin:
        plugin = Plugin("positive")

        # `print` and nothing to say which WHERE is its own.
        @plugin.step(
            "positive", writes=("where",), print=lambda stage, where, w: "positive"
        )
        def positive(lowering: t.Any, query: exp.Query, operands: None) -> exp.Query:
            return query.where("amount > 0", copy=False)

        return plugin

    def test_alone_it_is_written_as_it_was(self) -> None:
        text, back = _both_ways("from orders positive", self._plugin())
        assert text == "from orders positive"
        assert back.split() == text.split()

    @pytest.mark.parametrize(
        "query",
        ["from orders where a = 1 positive", "from orders positive where a = 1"],
    )
    def test_with_another_step_the_clause_is_written_whole(self, query: str) -> None:
        for written in _both_ways(query, self._plugin()):
            assert "a = 1" in written.replace("==", "="), written

    def test_written_as_is_no_for_a_shared_clause(self) -> None:
        from asql.core.steps import Stage

        dialect = ASQL.with_plugins([self._plugin()])
        tree = dialect().parse("from orders where a = 1 positive")[0]
        assert isinstance(tree, exp.Select)
        stage = Stage(tree, dialect.REGISTRY)
        assert not stage.written_as("positive")
        alone = dialect().parse("from orders positive")[0]
        assert isinstance(alone, exp.Select)
        stage = Stage(alone, dialect.REGISTRY)
        # Only in the stage a step of a pipeline lowers to by itself.
        assert not stage.written_as("positive")
        stage.step = "POSITIVE"
        assert stage.written_as("positive")


class TestAStepWithNoHookAndADef:
    def test_operands_that_call_a_def_are_written_with_the_def(self) -> None:
        # `newest f()` without the `def` orders by a function `f`.
        query = "def f() = x\nfrom t newest f()"
        plugin = _newest()
        assert asql.transpile(query, plugins=[plugin]) == [
            "SELECT * FROM t ORDER BY x DESC"
        ]
        text, back = _both_ways(query, plugin)
        assert text == query
        assert "def f()" in back and "newest f()" in back

    def test_a_def_elsewhere_in_the_query_does_not_matter(self) -> None:
        query = "def f() = x\nfrom t where f() > 1 newest y"
        text, _ = _both_ways(query, _newest())
        assert text.endswith("newest y")

    def test_a_shape_keeps_its_operands_as_written(self) -> None:
        query = "def f() = x\nfrom t top 3 by f()"
        text, back = _both_ways(query, _top())
        assert text == query
        assert "top 3 by f()" in back


class TestAStepWithNoHookInAPluginDef:
    """A `def` of a plugin is there for whoever reads the query back, and a
    `def` of the query is written with it: a call is written as the call."""

    @staticmethod
    def _plugin() -> Plugin:
        plugin = _newest()
        plugin.define("def fresh() = newest created_at\ndef latest(c) = newest c")
        plugin.define("def fresh_three() = newest created_at limit 3")
        return plugin

    @pytest.mark.parametrize(
        "query",
        [
            "from t fresh()",
            "from t where a > 1 latest(b) limit 2",
            # A body of several steps is one step too: its call.
            "from t fresh_three()",
            "def mine() = newest created_at\nfrom t mine()",
        ],
    )
    def test_is_written_as_the_call(self, query: str) -> None:
        text, back = _both_ways(query, self._plugin())
        assert text == query
        assert back.split()[-len(query.split()) :] == query.split()


class TestAStepWithNoHookThatClosesItsStage:
    """`lowering.close_stage(query)` and then a clause: the step's text
    stands for the closing too, so it is written where the stage would have
    closed."""

    @staticmethod
    def _plugin() -> Plugin:
        plugin = Plugin("keep")

        def read_keep(p: t.Any) -> exp.Expr:
            return t.cast(
                exp.Expr,
                p.expect(p.parse_step_expression(), "a condition", after="keep"),
            )

        # `writes=()`: it stages the query itself.
        @plugin.step("keep", parse=read_keep, writes=())
        def keep(lowering: t.Any, query: exp.Query, condition: exp.Expr) -> exp.Query:
            closed = lowering.close_stage(query)
            return t.cast(exp.Query, closed.where(condition, copy=False))

        return plugin

    @pytest.mark.parametrize(
        "query",
        [
            "from t keep a > 0",
            "from t where b = 1 keep a > 0 order by a limit 3",
            "from t keep a > 0 keep b > 0",
            "from t keep a > 0 stash as kept where c = 1",
            # The join is in the SELECT `keep` filled, and is written
            # before a WHERE: only the text has the two in their order.
            "from t keep a > 0 & u on t.id = u.id",
        ],
    )
    def test_is_written_as_it_was(self, query: str) -> None:
        text, back = _both_ways(query, self._plugin())
        assert text == query
        assert "keep a > 0" in back

    def test_a_later_step_in_its_clause_writes_the_clause(self) -> None:
        # `where` takes the WHERE over: the JSON has the two steps as they
        # were written.
        query = "from t keep a > 0 where b = 1"
        plugin = self._plugin()
        assert asql.transpile(query, write="asql", plugins=[plugin]) == [query]
        (js,) = asql.transpile(query, write="visual_asql", plugins=[plugin])
        back = json_to_asql(json.loads(js), ASQL.with_plugins([plugin]).REGISTRY)
        assert _sql_trees(asql.transpile(back, plugins=[plugin])) == _sql_trees(
            asql.transpile(query, plugins=[plugin])
        )

    # The steps are written in the order of the record, which is not the
    # order of SQL's clauses in the two cases below.

    @staticmethod
    def _closing(keyword: str, clause: str) -> Plugin:
        plugin = Plugin(keyword)

        def read(p: t.Any) -> exp.Expr:
            return t.cast(
                exp.Expr,
                p.expect(p.parse_step_expression(), "an operand", after=keyword),
            )

        @plugin.step(keyword, parse=read, writes=())
        def step(lowering: t.Any, query: exp.Query, operand: exp.Expr) -> exp.Query:
            closed = lowering.close_stage(query)
            return t.cast(exp.Query, getattr(closed, clause)(operand, copy=False))

        return plugin

    def test_a_distinct_after_its_qualify_is_written_after_it(self) -> None:
        # SQL lists DISTINCT before QUALIFY; a pipeline reads it after.
        plugin = self._closing("keepq", "qualify")
        text, back = _both_ways("from t keepq a > 0 distinct", plugin)
        assert text == "from t keepq a > 0 distinct"
        assert back.split() == text.split()

    def test_a_projection_after_its_ordering_is_written_after_it(self) -> None:
        # SQL lists the projection before ORDER BY; this ordering was
        # written before it, and is the first thing written of the SELECT.
        plugin = self._closing("sorted", "order_by")
        text, back = _both_ways("from t sorted a select b as a", plugin)
        assert text == "from t sorted a select b as a"
        assert back.split() == text.split()


class TestALaterStepChangedWhatAHooklessStepBuilt:
    @staticmethod
    def _plugin() -> Plugin:
        plugin = Plugin("bw")

        # Two clauses from one step: a filter and an ordering.
        @plugin.step("bw", writes=("where", "order"))
        def bw(lowering: t.Any, query: exp.Query, operands: None) -> exp.Query:
            return query.where("a > 0", copy=False).order_by("a", copy=False)

        return plugin

    @pytest.mark.parametrize(
        "query",
        [
            "from orders bw limit 3",
            # Half of what `bw` built is now part of another step's clause:
            # the JSON keeps both steps as their text.
            "from orders bw where b > 1",
            # A second ordering replaces the first, in a stage of its own.
            "from orders bw order by b",
        ],
    )
    def test_it_is_written_as_it_was(self, query: str) -> None:
        text, back = _both_ways(query, self._plugin())
        assert text == query
        assert back.split()[2] == "bw"


def _in_place() -> Plugin:
    """Steps that change a clause another step wrote, on the node itself:
    nothing the parser compares before and after says they ran."""
    plugin = _newest()

    # `writes=()`: neither is given a stage of its own, which a step that
    # writes "order" is after an ORDER BY.
    @plugin.step("flip", writes=())
    def flip(lowering: t.Any, query: exp.Query, operands: None) -> exp.Query:
        for ordered in query.args["order"].expressions:
            ordered.set("desc", not ordered.args.get("desc"))
        return query

    @plugin.step("also", writes=())
    def also(lowering: t.Any, query: exp.Query, operands: None) -> exp.Query:
        where = query.args["where"]
        where.set("this", exp.and_(where.this, "z = 9"))
        return query

    @plugin.step("withc", writes=("joins",))
    def withc(lowering: t.Any, query: exp.Query, operands: None) -> exp.Query:
        return (
            t.cast(exp.Select, query)
            .with_("c", "select 1 as one")
            .join("c", join_type="cross")
        )

    return plugin


def _written_back(query: str, plugins: list[Plugin], write: str) -> str:
    """`query` written as `write` and read back, checked to compile to what
    `query` does."""
    registry = ASQL.with_plugins(plugins).REGISTRY
    expected = asql.transpile(query, plugins=plugins)
    (text,) = asql.transpile(query, write=write, plugins=plugins)
    if write == "visual_asql":
        text = json_to_asql(json.loads(text), registry)
    again = asql.transpile(text, plugins=plugins)
    assert _sql_trees(again) == _sql_trees(expected), text
    return text


def _sql_trees(statements: list[str]) -> list[exp.Expr]:
    def bare(node: exp.Expr) -> exp.Expr:
        return node.this if isinstance(node, exp.Paren) else node

    return [sqlglot.parse_one(sql, read="duckdb").transform(bare) for sql in statements]


def _newest_with_a_hook() -> Plugin:
    """`newest <column>` with a correct `print` hook, found in SQL too."""
    plugin = Plugin("newest")

    def found(stage: t.Any, order: exp.Order) -> bool:
        keys = order.expressions
        return len(keys) == 1 and bool(keys[0].args.get("desc"))

    @plugin.step(
        "newest",
        parse=_read_newest,
        writes=("order",),
        slot="order",
        recognise=found,
        print=lambda stage, order, w: f"newest {w.sql(order.expressions[0].this)}",
    )
    def newest(lowering: t.Any, query: exp.Query, key: exp.Expr) -> exp.Query:
        return query.order_by(exp.Ordered(this=key, desc=True), copy=False)

    return plugin


def _dedupe_on() -> Plugin:
    """`dedupe_on <column>`: DISTINCT ON, which has no plain clause."""
    plugin = Plugin("dedupe")

    def written(stage: t.Any, distinct: exp.Distinct, w: t.Any) -> str:
        return "dedupe_on " + ", ".join(w.sql(e) for e in distinct.args["on"])

    @plugin.step(
        "dedupe_on",
        parse=lambda p: p.expect(p._parse_column(), "a column", after="dedupe_on"),
        writes=("distinct",),
        slot="distinct",
        recognise=lambda stage, distinct: distinct.args.get("on") is not None,
        print=written,
    )
    def dedupe_on(lowering: t.Any, query: exp.Query, key: exp.Expr) -> exp.Query:
        return t.cast(exp.Select, query).distinct(key, copy=False)

    return plugin


# What the plain writer writes as ASQL that reads as something else: older
# than the check, and no business of a spelling beside it (issue 47).
_NOT_FAITHFUL = {
    "a comparison with NULL": "SELECT * FROM t WHERE b = NULL",
    "a column ASQL names": "SELECT upper(a), b FROM t",
    "an aggregate ASQL names": "SELECT a, sum(b) FROM t GROUP BY a",
    "?? under an operator": "SELECT COALESCE(x, 0) / y AS r, a FROM t",
}


@pytest.mark.parametrize("inner", list(_NOT_FAITHFUL.values()), ids=list(_NOT_FAITHFUL))
class TestASpellingOfTheLanguageIsNotReadBack:
    """What the plain writer says differently is the same with and without
    the spelling, which neither refuses the query nor changes what is
    written beside it."""

    def test_a_spelling_of_the_language_is_written_as_without_it(
        self, inner: str
    ) -> None:
        without = f"WITH x AS ({inner}) SELECT * FROM x"
        sql = f"WITH x AS ({inner}) SELECT * EXCLUDE (a) FROM x"
        (plain,) = sqlglot.transpile(without, read="duckdb", write="asql")
        assert sqlglot.transpile(sql, read="duckdb", write="asql") == [
            f"{plain}\nexcept a"
        ]

        # The JSON is what it is without the step, and the step.
        def through_json(sql: str) -> str:
            (visual,) = sqlglot.transpile(sql, read="duckdb", write="visual_asql")
            return json_to_asql(json.loads(visual))

        assert through_json(sql) == f"{through_json(without)}\n  except a"


@pytest.mark.parametrize(
    "inner",
    ["SELECT upper(a), b FROM t", "SELECT a, sum(b) FROM t GROUP BY a"],
    ids=["a column ASQL names", "an aggregate ASQL names"],
)
def test_a_plugins_hook_is_written_in_place_of_its_clause(inner: str) -> None:
    sql = f"{inner} ORDER BY a DESC"
    (plain,) = sqlglot.transpile(sql, read="duckdb", write="asql")
    assert plain.endswith("\norder by -a")
    dialect = ASQL.with_plugins([_newest_with_a_hook()])
    assert sqlglot.transpile(sql, read="duckdb", write=dialect) == [
        plain.removesuffix("order by -a") + "newest a"
    ]


class TestWhatIsComparedWhenReadingBack:
    def test_a_star_over_a_join_is_the_tables_stars(self) -> None:
        # ASQL writes `*` over a join as `t.*, u.*`.
        dialect = ASQL.with_plugins([_newest_with_a_hook()])
        sql = "SELECT * FROM t JOIN u ON t.id = u.id ORDER BY a DESC"
        assert sqlglot.transpile(sql, read="duckdb", write=dialect) == [
            "from t\n& u on t.id = u.id\nnewest a"
        ]

    def test_a_hook_that_wrote_another_query_is_named(self) -> None:
        plugin = Plugin("newest")

        @plugin.step(
            "newest",
            parse=_read_newest,
            writes=("order",),
            slot="order",
            recognise=lambda stage, order: True,
            print=lambda stage, order, w: f"newest {w.sql(order.expressions[0].this)}",
        )
        def newest(lowering: t.Any, query: exp.Query, key: exp.Expr) -> exp.Query:
            return query.order_by(exp.Ordered(this=key, desc=True), copy=False)

        dialect = ASQL.with_plugins([plugin])
        for sql in ("SELECT * FROM t ORDER BY a", "SELECT upper(a) FROM t ORDER BY a"):
            with pytest.raises(ASQLCompilationError) as raised:
                sqlglot.transpile(sql, read="duckdb", write=dialect)
            assert raised.value.code == "ERR-STEP-PRINT-HOOK"
            assert "`newest`" in str(raised.value)

    def test_a_statement_of_plain_clauses_is_not_checked(self) -> None:
        # Not in this change: the plain writer is as it was (issue 47).
        assert sqlglot.transpile(
            "SELECT * FROM t WHERE b = NULL", read="duckdb", write="asql"
        ) == ["from t\nwhere b = NULL"]


class TestAHookForWhatHasNoPlainClause:
    def test_a_hook_that_reads_back_is_written(self) -> None:
        dialect = ASQL.with_plugins([_dedupe_on()])
        sql = "SELECT DISTINCT ON (a) * FROM t"
        assert sqlglot.transpile(sql, read="duckdb", write=dialect) == [
            "from t\ndedupe_on a"
        ]


@pytest.mark.parametrize("write", ["asql", "visual_asql"])
def test_a_query_read_from_asql_is_not_parsed_again(write: str) -> None:
    calls: list[int] = []
    plugin = Plugin("counted")

    @plugin.step("counted", writes=("limit",), print=lambda s, n, w: "counted")
    def counted(lowering: t.Any, query: exp.Query, operands: None) -> exp.Query:
        calls.append(1)
        return query.limit(1, copy=False)

    assert _written_back("from t counted", [plugin], write).split()[-1] == "counted"
    # Once to write it, and twice by `_written_back` itself.
    assert len(calls) == 3


class TestSortKeysReadAsTheyWere:
    """Whatever a hook of the language writes that is not the plain
    clause reads as the clause."""

    @pytest.mark.parametrize("write", ["asql", "visual_asql"])
    @pytest.mark.parametrize(
        "key",
        [
            "-y DESC",  # `--y` would start a comment
            "-y DESC NULLS FIRST",
            # Ascending: a leading `-` would read as descending.
            "-y",
            "-y + z",
            "-y NULLS FIRST",
            "-y NULLS LAST",
        ],
    )
    def test_a_key_that_starts_with_a_minus(self, key: str, write: str) -> None:
        sql = f"SELECT * FROM t ORDER BY {key}"
        (text,) = sqlglot.transpile(sql, read="duckdb", write=write)
        assert _sql_trees(asql.transpile(text, read=write)) == _sql_trees([sql])

    @pytest.mark.parametrize(
        "key",
        ["-y DESC", "-y + z DESC", "-y DESC NULLS FIRST", "-y", "-y + z", "y DESC"],
    )
    def test_a_key_that_starts_with_a_minus_with_desc_written_after(
        self, key: str
    ) -> None:
        # `set descending = suffix` writes `y DESC`; a leading `-` is read
        # as descending there too.
        write = "asql, descending=suffix"
        sql = f"SELECT * FROM t ORDER BY {key}"
        (text,) = sqlglot.transpile(sql, read="duckdb", write=write)
        assert _sql_trees(asql.transpile(text, read=write)) == _sql_trees([sql])

    @pytest.mark.parametrize(
        "sql",
        [
            "SELECT *, RANK() OVER (ORDER BY -y) AS n FROM t",
            "SELECT *, RANK() OVER (ORDER BY -y DESC) AS n FROM t",
            "SELECT *, RANK() OVER (ORDER BY -y) AS n FROM t ORDER BY -y",
            "SELECT a, SUM(b) OVER (PARTITION BY a ORDER BY -y + 1) AS n FROM t",
        ],
    )
    def test_a_window_key_that_starts_with_a_minus_in_the_json(self, sql: str) -> None:
        # The SQL text the JSON carries is read by ASQL, for which a
        # leading `-` on a key is descending.
        (visual,) = sqlglot.transpile(sql, read="duckdb", write="visual_asql")
        text = json_to_asql(json.loads(visual))
        assert _sql_trees(asql.transpile(text)) == _sql_trees([sql])

    def test_a_ranking_key_that_starts_with_a_minus(self) -> None:
        (text,) = asql.transpile("from t per a first by (-y)", write="asql")
        assert asql.transpile(text) == asql.transpile("from t per a first by (-y)")


@pytest.mark.parametrize("write", ["asql", "visual_asql"])
class TestAStepThatChangesWhatAnotherStepWrote:
    """On the node itself, where nothing the parser compares before and
    after says it ran: the query is still written as the query it is."""

    @pytest.mark.parametrize(
        "query",
        [
            # `newest x` wrote ORDER BY x DESC; `flip` made it ascending.
            "from t newest x flip",
            # `where` wrote the WHERE; `also` ANDs into it.
            "from t where a > 1 also",
            # Its CTE is no pipeline of the query.
            "from t withc",
            "from t newest x",
        ],
    )
    def test_the_query_is_written_as_itself(self, query: str, write: str) -> None:
        text = _written_back(query, [_in_place()], write)
        assert text.split()[-1] == query.split()[-1] or write == "visual_asql"

    def test_one_that_adds_to_the_clause_of_a_hook(self, write: str) -> None:
        # The docs' `recent` writes its WHERE; `also` ANDs into it.
        plugins = [_docs_plugin(), _in_place()]
        text = _written_back("from orders recent 7 also", plugins, write)
        assert "also" in text or "z == 9" in text


class TestAPrintHookThatDoesNotWriteItsStep:
    @staticmethod
    def _plugin(printed: str) -> Plugin:
        plugin = Plugin("positive")

        @plugin.step(
            "positive", writes=("where",), print=lambda stage, where, w: printed
        )
        def positive(lowering: t.Any, query: exp.Query, operands: None) -> exp.Query:
            return query.where("amount > 0", copy=False)

        return plugin

    @pytest.mark.parametrize("write", ["asql", "visual_asql"])
    @pytest.mark.parametrize("printed", ["where amount > 1", "limit 3", ""])
    def test_is_not_asked_for_a_query_read_from_asql(
        self, printed: str, write: str
    ) -> None:
        text = _written_back("from orders positive", [self._plugin(printed)], write)
        assert text.split() == ["from", "orders", "positive"]

    @pytest.mark.parametrize("write", [ASQL, asql.VisualASQL], ids=["asql", "visual"])
    def test_is_a_coded_error_for_a_query_read_from_sql(self, write: t.Any) -> None:
        plugin = Plugin("newest")

        # It says every ordering is its own, and writes them all descending.
        @plugin.step(
            "newest",
            parse=_read_newest,
            writes=("order",),
            slot="order",
            recognise=lambda stage, order: True,
            print=lambda stage, order, w: f"newest {w.sql(order.expressions[0].this)}",
        )
        def newest(lowering: t.Any, query: exp.Query, key: exp.Expr) -> exp.Query:
            return query.order_by(exp.Ordered(this=key, desc=True), copy=False)

        with pytest.raises(ASQLCompilationError) as raised:
            sqlglot.transpile(
                "SELECT * FROM t ORDER BY a",
                read="duckdb",
                write=write.with_plugins([plugin]),
            )
        assert raised.value.code == "ERR-STEP-PRINT-HOOK"
        assert "`newest`" in str(raised.value)
        fix = raised.value.diagnostic.fix  # type: ignore[union-attr]
        assert "print" in fix  # the plugin's author


class TestAStdlibStepThatWouldNotReadBack:
    """Where a step's spelling does not build the SELECT again, the stage
    is written as its clauses."""

    @pytest.mark.parametrize(
        ("sql", "written"),
        [
            (
                "SELECT * EXCLUDE (a) FROM t GROUP BY b, c",
                "from t\ngroup by b, c\nselect * EXCEPT (a)",
            ),
            (
                "SELECT * EXCLUDE (a), a AS z FROM t GROUP BY a, b",
                "from t\ngroup by a, b\nselect * EXCEPT (a), a AS z",
            ),
        ],
    )
    def test_is_written_as_the_clause(self, sql: str, written: str) -> None:
        assert sqlglot.transpile(sql, read="duckdb", write="asql") == [written]

    def test_only_in_the_stage_where_it_would_not(self) -> None:
        sql = (
            "WITH x AS (SELECT * EXCLUDE (a) FROM t), "
            "y AS (SELECT * EXCLUDE (a) FROM x GROUP BY b) SELECT * FROM y"
        )
        (text,) = sqlglot.transpile(sql, read="duckdb", write="asql")
        assert text == (
            "from t\nexcept a stash as x\n\n"
            "from x\ngroup by b\nselect * EXCEPT (a) stash as y\n\nfrom y"
        )


class TestWhatIsGivenAsWrite:
    """`write` names the output: the settings it carries are kept, and a
    plugin's steps are written by their hooks, however it is given."""

    QUERY = "from t where a = 1 group by b (# as n)"

    def test_settings_in_the_name_are_kept(self) -> None:
        write = "asql, equality=double, count=function"
        (text,) = asql.transpile(self.QUERY, write=write)
        assert text == sqlglot.transpile(self.QUERY, read="asql", write=write)[0]
        assert "a == 1" in text and "COUNT(*)" in text

    def test_settings_of_an_instance_are_kept(self) -> None:
        (text,) = asql.transpile(self.QUERY, write=ASQL(equality="double"))
        assert "a == 1" in text

    def test_settings_are_kept_with_plugins(self) -> None:
        (text,) = asql.transpile(
            self.QUERY + " top 3 by n",
            write="asql, equality=double",
            plugins=[_top()],
        )
        # Not the text as written: it is written again, in that style.
        assert "a == 1" in text
        assert asql.transpile(text, read="asql, equality=double") == asql.transpile(
            self.QUERY + " top 3 by n", plugins=[_top()]
        )

    @pytest.mark.parametrize(
        "write",
        [ASQL, ASQL(), "asql", asql.VisualASQL, asql.VisualASQL(), "visual_asql"],
        ids=["class", "instance", "name", "visual class", "visual instance", "visual"],
    )
    def test_a_plugin_step_is_written_from_its_record(self, write: t.Any) -> None:
        plugin = _docs_plugin()
        query = "def best(n) = top n by -revenue\nfrom orders recent 7 best(3)"
        (text,) = asql.transpile(query, write=write, plugins=[plugin])
        if text.startswith("["):
            steps = [
                (s["type"], s.get("asql"))
                for p in json.loads(text)
                for s in p["transforms"]
            ]
            # A step by its hook; the call of a `def` as it was written.
            assert steps == [("recent", None), ("raw", "best(3)")]
        else:
            assert text == query


class TestRawIsNoStep:
    """`raw` is the JSON's own: text the form does not model."""

    def test_a_step_cannot_read_raw_transforms(self) -> None:
        with pytest.raises(ValueError, match="`raw`"):
            Plugin("p").step(
                "mine", writes=(), json="raw", from_json=lambda transform, r: "x"
            )

    def test_a_step_cannot_be_named_raw_with_a_shape(self) -> None:
        # A shape's transform type is the step's name.
        with pytest.raises(ValueError, match="`raw`"):
            Plugin("p").step("raw", shape="<n:number>", writes=())


class TestJSONFieldsThatAreNull:
    @pytest.mark.parametrize(
        "transform",
        [
            {"type": "except", "columns": None},
            {"type": "rename", "mappings": None},
            {"type": "replace", "columns": None},
            {"type": "extend", "columns": None},
            {"type": "select", "columns": None},
            {"type": "order_by", "columns": None},
            {"type": "group_by", "dimensions": None, "aggregates": None},
            {"type": "unpivot", "columns": None, "name": "n", "value": "v"},
            {"type": "pivot", "aggregate": "sum(a)", "column": "c", "values": None},
        ],
        ids=lambda transform: transform["type"],
    )
    def test_are_empty(self, transform: dict[str, t.Any]) -> None:
        # As a missing field is, never a TypeError. (An `unpivot` of no
        # columns is refused either way.)
        def read(transform: dict[str, t.Any]) -> str | None:
            try:
                return json_to_asql(
                    [{"from": {"table": "t"}, "transforms": [transform]}]
                )
            except ASQLCompilationError as refused:
                return refused.code

        without = {k: v for k, v in transform.items() if v is not None}
        assert read(transform) == read(without)
        refused = transform["type"] == "unpivot"
        assert (read(transform) == "ERR-JSON-WRONG-VALUE") is refused


class TestAShapeTransformWithoutAnOperand:
    def test_is_a_coded_error_that_names_it(self) -> None:
        registry = ASQL.with_plugins([_top()]).REGISTRY
        pipeline = {"from": {"table": "t"}, "transforms": [{"type": "top", "n": "5"}]}
        with pytest.raises(ASQLCompilationError) as raised:
            json_to_asql([pipeline], registry)
        assert raised.value.code == "ERR-JSON-MISSING-OPERAND"
        assert "`key`" in str(raised.value) and "top" in str(raised.value)

    @pytest.mark.parametrize(
        ("transform", "code"),
        [
            ({"n": "5", "key": [None]}, "ERR-JSON-MISSING-OPERAND"),
            ({"n": "5", "key": ["a", ""]}, "ERR-JSON-MISSING-OPERAND"),
            ({"n": "5", "key": [{"column": "a"}]}, "ERR-JSON-WRONG-VALUE"),
            ({"n": "5", "key": {"column": "a"}}, "ERR-JSON-WRONG-VALUE"),
            ({"n": ["5"], "key": ["a"]}, "ERR-JSON-WRONG-VALUE"),
            ({"n": "5", "key": ["a"], "name": {"x": 1}}, "ERR-JSON-WRONG-VALUE"),
            ({"n": True, "key": ["a"]}, "ERR-JSON-WRONG-VALUE"),
        ],
    )
    def test_each_operand_is_checked_item_by_item(
        self, transform: dict[str, t.Any], code: str
    ) -> None:
        registry = ASQL.with_plugins([_top()]).REGISTRY
        pipeline = {
            "from": {"table": "t"},
            "transforms": [{"type": "top", **transform}],
        }
        with pytest.raises(ASQLCompilationError) as raised:
            json_to_asql([pipeline], registry)
        assert raised.value.code == code
        # What it holds is said in words, never as Python prints it.
        assert "{'" not in str(raised.value) and "None" not in str(raised.value)

    def test_a_number_is_text(self) -> None:
        registry = ASQL.with_plugins([_top()]).REGISTRY
        transform = {"type": "top", "n": 5, "key": ["a"]}
        text = json_to_asql(
            [{"from": {"table": "t"}, "transforms": [transform]}], registry
        )
        assert text.split() == ["from", "t", "top", "5", "by", "a"]

    def test_an_optional_one_may_be_missing(self) -> None:
        registry = ASQL.with_plugins([_top()]).REGISTRY
        transform = {"type": "top", "n": "5", "key": ["-a"]}
        text = json_to_asql(
            [{"from": {"table": "t"}, "transforms": [transform]}], registry
        )
        assert text.split() == ["from", "t", "top", "5", "by", "-a"]


def test_core_shapes_know_no_alias_grammar() -> None:
    # `expr [as name]` is ASQL's; the kind that reads it is the standard
    # library's (asql/stdlib/shapes.py).
    import asql.core.shapes as core_shapes

    source = Path(core_shapes.__file__).read_text()
    assert "TokenType" not in source and "ALIAS" not in source
    assert "expressions" in core_shapes.KINDS
