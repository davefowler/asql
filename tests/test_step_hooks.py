"""A step's registration says how it is parsed, printed and kept in the JSON.

`tests/test_visual_roundtrip.py` checks that every step comes back as written;
these are the pieces under it: what the parser records, how a writer finds the
step for a part of a query, and what happens to a step that says nothing.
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
from asql.core.provenance import PROJECTION_STEP_META, STEP_META, StepOrigin
from asql.core.shapes import Shape
from asql.errors import ASQLCompilationError, ASQLError
from asql.json_schema import json_to_asql
from asql.stdlib import REGISTRY


def _newest() -> Plugin:
    """`newest <column>`: a step with no hook and no shape."""
    plugin = Plugin("newest")

    @plugin.step("newest", reads_output=False)
    def newest(p: t.Any, query: exp.Query) -> exp.Query:
        key = p.expect(p._parse_column(), "a column", after="newest")
        return query.order_by(exp.Ordered(this=key, desc=True), copy=False)

    return plugin


def _paid() -> Plugin:
    """`paid`: a filter with no hook. It folds into the WHERE of the SELECT
    it follows, as a step that declares no `writes` does after a `where`
    or a join (and after nothing else: `staging.undeclared_stage_before`)."""
    plugin = Plugin("paid")

    @plugin.step("paid", reads_output=False)
    def paid(p: t.Any, query: exp.Query) -> exp.Query:
        return query.where("paid", copy=False)

    return plugin


def _top(shape: str = "<n:number> by <key:ordering> [as <name:name>]") -> Plugin:
    plugin = Plugin("top")

    @plugin.step("top", shape=shape, reads_output=False)
    def top(
        p: t.Any, query: exp.Query, n: exp.Expr, key: list[exp.Expr], name: t.Any = None
    ) -> exp.Query:
        return query.order_by(*key, copy=False).limit(n, copy=False)

    return plugin


class TestTheParserRecordsTheStep:
    def test_on_the_clause_a_step_wrote(self) -> None:
        tree = ASQL().parse("from orders where a > 1 limit 3")[0]
        assert tree is not None
        where = tree.args["where"].meta[STEP_META]
        assert isinstance(where, StepOrigin)
        assert (where.keyword, where.text, where.slots, where.whole) == (
            "WHERE",
            "where a > 1",
            ("where",),
            True,
        )
        assert tree.args["limit"].meta[STEP_META].text == "limit 3"

    def test_on_the_select_for_its_projection(self) -> None:
        tree = ASQL().parse("from orders extend b * 2 as c")[0]
        assert tree is not None
        origins = [
            select.meta[PROJECTION_STEP_META]
            for select in tree.find_all(exp.Select)
            if PROJECTION_STEP_META in select.meta
        ]
        assert [(o.keyword, o.text) for o in origins] == [
            ("EXTEND", "extend b * 2 as c")
        ]

    def test_a_step_that_adds_to_a_clause_is_not_its_text_alone(self) -> None:
        tree = ASQL().parse("from orders where a > 1 where b > 2")[0]
        assert tree is not None
        assert tree.args["where"].meta[STEP_META].whole is False

    def test_a_copy_keeps_the_record(self) -> None:
        tree = ASQL().parse("from orders where a > 1")[0]
        assert tree is not None
        origin = tree.args["where"].meta[STEP_META]
        assert tree.copy().args["where"].meta[STEP_META] is origin

    def test_the_operands_of_a_shape(self) -> None:
        tree = ASQL.with_plugins([_top()])().parse("from orders top 5 by -revenue")[0]
        assert tree is not None
        origin = tree.args["limit"].meta[STEP_META]
        assert origin.slots == ("order", "limit")
        assert origin.args["n"].name == "5"
        assert origin.args["name"] is None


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
        (text,) = asql.transpile("from orders sample 5", write="asql")
        assert text.splitlines()[:2] == ["from orders", "sample 5 stash as __tmp1"]
        assert asql.transpile(text) == asql.transpile("from orders sample 5")


class TestAStepWithNoHook:
    """It is written as the text it was parsed from, or not at all."""

    plugin = _newest()

    def test_is_written_as_it_was(self) -> None:
        query = "from orders where a > 1 newest created_at limit 3"
        (text,) = asql.transpile(query, write="asql", plugins=[self.plugin])
        assert text == "from orders\nwhere a > 1\nnewest created_at\nlimit 3"

    def test_is_a_raw_transform_in_the_json(self) -> None:
        (js,) = asql.transpile(
            "from orders newest created_at", write="visual_asql", plugins=[self.plugin]
        )
        (pipeline,) = json.loads(js)
        assert not pipeline.get("raw")
        assert [(s["type"], s["asql"]) for s in pipeline["transforms"]] == [
            ("raw", "newest created_at")
        ]

    @pytest.mark.parametrize("write", ["asql", "visual_asql"])
    @pytest.mark.parametrize(
        ("query", "step", "why"),
        [
            # The WHERE is `where`'s and `paid`'s: neither text says it all.
            ("from orders where region = 'x' paid", "paid", "another step wrote"),
            (
                "def fresh() = newest created_at\nfrom orders fresh()",
                "newest",
                "written with a `def`",
            ),
        ],
    )
    def test_is_refused_when_its_text_is_not_all_it_did(
        self, query: str, step: str, why: str, write: str
    ) -> None:
        with pytest.raises(ASQLCompilationError) as raised:
            asql.transpile(query, write=write, plugins=[self.plugin, _paid()])
        assert raised.value.code == "ERR-STEP-NOT-WRITTEN"
        assert f"`{step}`" in str(raised.value) and why in str(raised.value)

    @pytest.mark.parametrize(
        "query",
        [
            # A step that declares no `writes` is staged
            # after an ORDER BY, and a second ordering replaces the first:
            # each step has a SELECT of its own, and its text is all it did.
            "from orders order by region newest created_at",
            "from orders newest created_at order by region",
        ],
    )
    def test_beside_an_ordering_it_has_a_stage_of_its_own(self, query: str) -> None:
        text, _ = _both_ways(query, self.plugin)  # each compiles to the query
        assert "newest created_at" in text and "stash as __tmp1" in text


class TestAShape:
    plugin = _top()

    def test_reads_prints_and_keeps_the_operands(self) -> None:
        query = "from orders top 5 by -revenue, id as best"
        (text,) = asql.transpile(query, write="asql", plugins=[self.plugin])
        assert text == "from orders\ntop 5 by -revenue, id as best"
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

    def test_is_written_from_its_operands_inside_a_def(self) -> None:
        query = "def best(n) = top n by -revenue\nfrom orders best(3)"
        (text,) = asql.transpile(query, write="asql", plugins=[self.plugin])
        assert "top 3 by -revenue" in text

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

    @mine.step("top", shape="<n:number> by <key:ordering>", reads_output=False)
    def top(p: t.Any, query: exp.Query, n: exp.Expr, key: list[exp.Expr]) -> exp.Query:
        return query.order_by(*key, copy=False).limit(n, copy=False)

    query = "from orders top 5 by -revenue"
    assert asql.transpile(query, write="asql", plugins=[mine]) == [
        "from orders\ntop 5 by -revenue"
    ]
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
        plugin.step("keep", slot="where", print=lambda stage, node, w: "keep")(
            lambda p, query: query
        )
        with pytest.raises(ValueError, match="both write the 'where' slot"):
            ASQL.with_plugins([plugin])

    def test_two_steps_for_one_transform_type(self) -> None:
        plugin = Plugin("limits")
        plugin.step("cap", json="limit", from_json=lambda transform, r: "cap")(
            lambda p, query: query
        )
        with pytest.raises(ValueError, match="both read the JSON transform 'limit'"):
            ASQL.with_plugins([plugin])

    def test_a_transform_type_needs_its_reader(self) -> None:
        with pytest.raises(ValueError, match="give both or neither"):
            Plugin("half").step("cap", json="cap")

    def test_a_step_that_recognises_its_own_shares_the_clause(self) -> None:
        # `extend` and `select` both write the projection; `extend` says
        # which projections are its own.
        steps = [step.keyword for step in REGISTRY.steps_at("expressions")]
        assert steps[-1] == "SELECT" and "EXTEND" in steps[:-1]


class TestEveryStdlibStepSaysHowItIsWritten:
    # `recurse` builds a recursive CTE, not a part of a stage: the writers
    # print that CTE as the query it is.
    NOT_A_STAGE_PART = {"RECURSE"}

    def test_as_asql(self) -> None:
        unwritten = {s.keyword for s in REGISTRY.steps.values() if s.print is None}
        assert unwritten == self.NOT_A_STAGE_PART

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


def _both_ways(query: str, plugin: Plugin) -> list[str]:
    """`query` as ASQL text and through the visual JSON, each checked to
    compile to what `query` compiles to."""
    registry = ASQL.with_plugins([plugin]).REGISTRY
    (text,) = asql.transpile(query, write="asql", plugins=[plugin])
    (js,) = asql.transpile(query, write="visual_asql", plugins=[plugin])
    back = json_to_asql(json.loads(js), registry)
    expected = asql.transpile(query, plugins=[plugin])
    for written in (text, back):
        assert asql.transpile(written, plugins=[plugin]) == expected, written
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
        ) == ["from orders\ntop 5 by -revenue"]
        text, back = _both_ways("from orders recent 7", self.plugin)
        assert text == "from orders\nrecent 7"
        assert back.split() == text.split()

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
        @plugin.step("positive", print=lambda stage, where, w: "positive")
        def positive(p: t.Any, query: exp.Query) -> exp.Query:
            return query.where("amount > 0", copy=False)

        return plugin

    def test_alone_it_is_written_by_its_hook(self) -> None:
        text, _ = _both_ways("from orders positive", self._plugin())
        assert text == "from orders\npositive"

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
        assert not stage.written_as("where", "positive")
        alone = dialect().parse("from orders positive")[0]
        assert isinstance(alone, exp.Select)
        assert Stage(alone, dialect.REGISTRY).written_as("where", "positive")


class TestAStepWithNoHookAndADef:
    def test_operands_that_call_a_def_are_not_written_as_the_call(self) -> None:
        # `newest f()` without the `def` orders by a function `f`.
        query = "def f() = x\nfrom t newest f()"
        plugin = _newest()
        assert asql.transpile(query, plugins=[plugin]) == [
            "SELECT * FROM t ORDER BY x DESC"
        ]
        for write in ("asql", "visual_asql"):
            with pytest.raises(ASQLCompilationError) as raised:
                asql.transpile(query, write=write, plugins=[plugin])
            assert raised.value.code == "ERR-STEP-NOT-WRITTEN"
            assert "`def`" in str(raised.value)

    def test_a_def_elsewhere_in_the_query_does_not_matter(self) -> None:
        query = "def f() = x\nfrom t where f() > 1 newest y"
        text, _ = _both_ways(query, _newest())
        assert text.endswith("newest y")

    def test_a_shape_is_written_from_the_operands_as_they_expanded(self) -> None:
        text, _ = _both_ways("def f() = x\nfrom t top 3 by f()", _top())
        assert "top 3 by x" in text


class TestAStepWithNoHookInAPluginDef:
    """A `def` of a plugin is there for whoever reads the query back, so a
    call to it is written as the call."""

    @staticmethod
    def _plugin() -> Plugin:
        plugin = _newest()
        plugin.define("def fresh() = newest created_at\ndef latest(c) = newest c")
        plugin.define("def fresh_three() = newest created_at limit 3")
        return plugin

    @pytest.mark.parametrize(
        ("query", "written"),
        [
            ("from t fresh()", "from t\nfresh()"),
            (
                "from t where a > 1 latest(b) limit 2",
                "from t\nwhere a > 1\nlatest(b)\nlimit 2",
            ),
        ],
    )
    def test_is_written_as_the_call(self, query: str, written: str) -> None:
        text, back = _both_ways(query, self._plugin())
        assert text == written
        assert back.split() == written.split()

    @pytest.mark.parametrize("write", ["asql", "visual_asql"])
    def test_a_def_of_the_query_is_not_there_for_the_reader(self, write: str) -> None:
        query = "def mine() = newest created_at\nfrom t mine()"
        with pytest.raises(ASQLCompilationError) as raised:
            asql.transpile(query, write=write, plugins=[self._plugin()])
        assert raised.value.code == "ERR-STEP-NOT-WRITTEN"

    @pytest.mark.parametrize("write", ["asql", "visual_asql"])
    def test_a_def_of_several_steps_is_refused(self, write: str) -> None:
        # The call stands for one step; with more in the body it is the
        # steps that are written, and the one with no hook has no text.
        with pytest.raises(ASQLCompilationError) as raised:
            asql.transpile(
                "from t fresh_three()", write=write, plugins=[self._plugin()]
            )
        assert raised.value.code == "ERR-STEP-NOT-WRITTEN"
        assert "`newest`" in str(raised.value)


class TestAStepWithNoHookThatClosesItsStage:
    """`p.close_stage(query)` and then a clause: the step's text stands for
    the closing too, so it is written where the stage would have closed."""

    @staticmethod
    def _plugin() -> Plugin:
        plugin = Plugin("keep")

        @plugin.step("keep", reads_output=False)
        def keep(p: t.Any, query: exp.Query) -> exp.Query:
            condition = p.expect(p.parse_step_expression(), "a condition", after="keep")
            return t.cast(exp.Query, p.close_stage(query).where(condition, copy=False))

        return plugin

    @pytest.mark.parametrize(
        ("query", "written"),
        [
            ("from t keep a > 0", "from t\nkeep a > 0"),
            (
                "from t where b = 1 keep a > 0 order by a limit 3",
                "from t\nwhere b = 1\nkeep a > 0\norder by a\nlimit 3",
            ),
            (
                "from t keep a > 0 keep b > 0",
                "from t\nkeep a > 0\nkeep b > 0",
            ),
            (
                "from t keep a > 0 stash as kept where c = 1",
                "from t\nkeep a > 0 stash as kept\n\nfrom kept\nwhere c = 1",
            ),
        ],
    )
    def test_is_written_as_it_was(self, query: str, written: str) -> None:
        text, back = _both_ways(query, self._plugin())
        assert text == written
        assert "keep a > 0" in back

    def test_a_later_step_in_its_clause_writes_the_clause(self) -> None:
        # `where` takes the WHERE over; the stage `keep` closed is a stage.
        text, _ = _both_ways("from t keep a > 0 where b = 1", self._plugin())
        assert text == "from t stash as __tmp1\n\nfrom __tmp1\nwhere a > 0 AND b = 1"

    def test_a_join_written_ahead_of_it_is_refused(self) -> None:
        # The join is in the SELECT `keep` filled and is written before a
        # WHERE: `keep` after it would close the joined rows.
        query = "from t keep a > 0 & u on t.id = u.id"
        with pytest.raises(ASQLCompilationError) as raised:
            asql.transpile(query, write="asql", plugins=[self._plugin()])
        assert raised.value.code == "ERR-STEP-NOT-WRITTEN"
        assert "closed the stage before it" in str(raised.value)

    # The step's text has to be the first thing written of its SELECT, in
    # the order the writers walk it (`PipelineStage`), which is not the
    # order of SQL's clauses in the two cases below.

    @staticmethod
    def _closing(keyword: str, clause: str) -> Plugin:
        plugin = Plugin(keyword)

        @plugin.step(keyword, reads_output=False)
        def step(p: t.Any, query: exp.Query) -> exp.Query:
            operand = p.expect(p.parse_step_expression(), "an operand", after=keyword)
            closed = p.close_stage(query)
            return t.cast(exp.Query, getattr(closed, clause)(operand, copy=False))

        return plugin

    def test_a_distinct_after_its_qualify_is_written_after_it(self) -> None:
        # SQL lists DISTINCT before QUALIFY; a pipeline reads it after.
        plugin = self._closing("keepq", "qualify")
        text, back = _both_ways("from t keepq a > 0 distinct", plugin)
        assert text == "from t\nkeepq a > 0\ndistinct"
        assert "keepq a > 0" in back

    def test_a_projection_after_its_ordering_is_written_after_it(self) -> None:
        # SQL lists the projection before ORDER BY; this ordering was
        # written before it, and is the first thing written of the SELECT.
        plugin = self._closing("sorted", "order_by")
        text, back = _both_ways("from t sorted a select b as a", plugin)
        assert text == "from t\nsorted a\nselect b AS a"
        assert "sorted a" in back


class TestALaterStepChangedWhatAHooklessStepBuilt:
    @staticmethod
    def _plugin() -> Plugin:
        plugin = Plugin("bw")

        # Two clauses from one step: a filter and an ordering.
        @plugin.step("bw", reads_output=False)
        def bw(p: t.Any, query: exp.Query) -> exp.Query:
            return query.where("a > 0", copy=False).order_by("a", copy=False)

        return plugin

    def test_alone_it_is_written_as_it_was(self) -> None:
        text, _ = _both_ways("from orders bw limit 3", self._plugin())
        assert text == "from orders\nbw\nlimit 3"

    @pytest.mark.parametrize("write", ["asql", "visual_asql"])
    def test_its_text_is_refused(self, write: str) -> None:
        # Half of what `bw` built is now part of another step's clause:
        # `bw` and that clause, both written, would say it twice.
        query = "from orders bw where b > 1"
        with pytest.raises(ASQLCompilationError) as raised:
            asql.transpile(query, write=write, plugins=[self._plugin()])
        assert raised.value.code == "ERR-STEP-NOT-WRITTEN"
        assert "a later step changed" in str(raised.value)

    def test_an_ordering_after_it_is_another_stage(self) -> None:
        # A second ordering replaces the first, in a stage of
        # its own: what `bw` built stays `bw`'s, and its text is written.
        text, _ = _both_ways("from orders bw order by b", self._plugin())
        assert text == "from orders\nbw stash as __tmp1\n\nfrom __tmp1\norder by b"


def _in_place() -> Plugin:
    """Steps that change a clause another step wrote, on the node itself:
    nothing the parser compares before and after says they ran."""
    plugin = _newest()

    # `writes=()`: neither is given a stage of its own, which a step that
    # declares nothing is after an ORDER BY.
    @plugin.step("flip", writes=())
    def flip(p: t.Any, query: exp.Query) -> exp.Query:
        for ordered in query.args["order"].expressions:
            ordered.set("desc", not ordered.args.get("desc"))
        return query

    @plugin.step("also", writes=())
    def also(p: t.Any, query: exp.Query) -> exp.Query:
        where = query.args["where"]
        where.set("this", exp.and_(where.this, "z = 9"))
        return query

    @plugin.step("withc")
    def withc(p: t.Any, query: exp.Query) -> exp.Query:
        return (
            t.cast(exp.Select, query)
            .with_("c", "select 1 as one")
            .join("c", join_type="cross")
        )

    return plugin


def _written_or_refused(
    query: str, plugins: list[Plugin], write: str, refused_with: str | None = None
) -> str | None:
    """`query` written as `write` and read back: checked to compile to what
    `query` does, or None when the writer refuses it with `refused_with`."""
    registry = ASQL.with_plugins(plugins).REGISTRY
    expected = asql.transpile(query, plugins=plugins)
    code = None
    try:
        (written,) = asql.transpile(query, write=write, plugins=plugins)
    except ASQLCompilationError as refused:
        code = refused.code
    if code is not None:
        assert code == refused_with
        return None
    if write == "visual_asql":
        written = json_to_asql(json.loads(written), registry)
    again = asql.transpile(written, plugins=plugins)
    assert _sql_trees(again) == _sql_trees(expected), written
    return written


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
        reads_output=False,
        slot="order",
        recognise=found,
        print=lambda stage, order, w: f"newest {w.sql(order.expressions[0].this)}",
    )
    def newest(p: t.Any, query: exp.Query) -> exp.Query:
        key = p.expect(p._parse_column(), "a column", after="newest")
        return query.order_by(exp.Ordered(this=key, desc=True), copy=False)

    return plugin


def _dedupe_on() -> Plugin:
    """`dedupe_on <column>`: DISTINCT ON, which has no plain clause."""
    plugin = Plugin("dedupe")

    def written(stage: t.Any, distinct: exp.Distinct, w: t.Any) -> str:
        return "dedupe_on " + ", ".join(w.sql(e) for e in distinct.args["on"])

    @plugin.step(
        "dedupe_on",
        reads_output=False,
        slot="distinct",
        recognise=lambda stage, distinct: distinct.args.get("on") is not None,
        print=written,
    )
    def dedupe_on(p: t.Any, query: exp.Query) -> exp.Query:
        key = p.expect(p._parse_column(), "a column", after="dedupe_on")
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
class TestWhatASpellingIsHeldTo:
    """The plain clauses of the same tree, not the tree: what the plain
    writer says differently is the same with and without the spelling, and
    neither refuses the query nor changes what is written beside it."""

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

    def test_a_plugins_hook_is_written_as_the_clause_it_stands_for(
        self, inner: str
    ) -> None:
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
            reads_output=False,
            slot="order",
            recognise=lambda stage, order: True,
            print=lambda stage, order, w: f"newest {w.sql(order.expressions[0].this)}",
        )
        def newest(p: t.Any, query: exp.Query) -> exp.Query:
            key = p.expect(p._parse_column(), "a column", after="newest")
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


class TestAHookWithNothingToBeHeldTo:
    """What the step built has no plain clauses that read as the query:
    the hook is not called wrong, and its text is not handed over
    unchecked."""

    def test_a_hook_that_reads_back_is_written(self) -> None:
        dialect = ASQL.with_plugins([_dedupe_on()])
        sql = "SELECT DISTINCT ON (a) * FROM t"
        assert sqlglot.transpile(sql, read="duckdb", write=dialect) == [
            "from t\ndedupe_on a"
        ]

    SQL = "SELECT DISTINCT ON (a) * FROM t WHERE b = NULL"

    def test_one_that_cannot_be_checked_is_refused_and_not_blamed(self) -> None:
        # `b = NULL` reads as IS NULL, and DISTINCT ON as plain clauses is a
        # `per ... first by`, which compiles to another SQL.
        dialect = ASQL.with_plugins([_dedupe_on()])
        with pytest.raises(ASQLCompilationError) as raised:
            sqlglot.transpile(self.SQL, read="duckdb", write=dialect)
        assert raised.value.code == "ERR-STEP-NOT-VERIFIED"
        assert "`dedupe_on`" in str(raised.value)
        assert "cannot be checked" in str(raised.value)
        assert "ERR-STEP-PRINT-HOOK" not in str(raised.value)

    def test_the_json_has_the_sql_to_hold_it_to(self) -> None:
        # Its plain form of a DISTINCT ON is the SQL, which compiles to
        # what the step's text does.
        visual = sqlglot.Dialect.get_or_raise("visual_asql").with_plugins(
            [_dedupe_on()]
        )
        (written,) = sqlglot.transpile(self.SQL, read="duckdb", write=visual)
        registry = ASQL.with_plugins([_dedupe_on()]).REGISTRY
        assert json_to_asql(json.loads(written), registry).endswith("\n  dedupe_on a")


class TestACrashWhileReadingBack:
    def test_surfaces_as_the_steps_own(self) -> None:
        # A step that fails the second time it parses: a bug in the step,
        # not a query that reads differently, and not the fault of a print
        # hook.
        calls: list[int] = []
        plugin = Plugin("brittle")

        @plugin.step("brittle", reads_output=False, print=lambda s, n, w: "brittle")
        def brittle(p: t.Any, query: exp.Query) -> exp.Query:
            calls.append(1)
            if len(calls) > 1:
                raise ZeroDivisionError("a bug in the step")
            return query.limit(1, copy=False)

        with pytest.raises(ASQLCompilationError) as raised:
            asql.transpile("from t brittle", write="asql", plugins=[plugin])
        assert raised.value.code == "ERR-PLUGIN-HOOK-RAISED"
        assert "step `brittle` of the plugin `brittle`" in raised.value.message
        assert isinstance(raised.value.__cause__, ZeroDivisionError)


class TestEverySpellingIsReadBack:
    """Not only the steps found by what a SELECT looks like: whatever a
    hook of the language writes that is not the plain clause."""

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

    def test_a_join_written_by_its_word_is_noted(self) -> None:
        from asql.dialect.reads_back import Spelled

        spelled = Spelled()
        spelled.note(1, REGISTRY.steps["LEFT"], "LEFT")
        spelled.note(2, REGISTRY.steps["WHERE"], "WHERE")
        assert spelled.stages == {1}


@pytest.mark.parametrize("write", ["asql", "visual_asql"])
class TestAStepThatLeavesNoRecord:
    """What a writer wrote is read again before it is handed over: a step
    the parser's record misses is refused, never written as another query."""

    def test_one_that_changes_a_clause_in_place(self, write: str) -> None:
        # `newest x` wrote ORDER BY x DESC; `flip` made it ascending.
        with pytest.raises(ASQLCompilationError) as raised:
            asql.transpile("from t newest x flip", write=write, plugins=[_in_place()])
        assert raised.value.code == "ERR-STEP-NOT-WRITTEN"
        assert "`flip`" in str(raised.value)

    def test_a_clause_written_as_it_stands_says_what_the_step_did(
        self, write: str
    ) -> None:
        # `where` writes the WHERE that is there, `also`'s part included.
        written = _written_or_refused("from t where a > 1 also", [_in_place()], write)
        assert written is not None and "z = 9" in written.replace("==", "=")

    def test_one_that_adds_to_the_clause_of_a_hook(self, write: str) -> None:
        # The docs' `recent` writes its WHERE; `also` ANDs into it.
        plugins = [_docs_plugin(), _in_place()]
        with pytest.raises(ASQLCompilationError) as raised:
            asql.transpile("from orders recent 7 also", write=write, plugins=plugins)
        assert raised.value.code == "ERR-STEP-NOT-WRITTEN"
        assert "`also`" in str(raised.value)

    def test_one_that_adds_a_cte(self, write: str) -> None:
        # Its CTE is written as a pipeline, and its text would add it again.
        refused = "ERR-STEP-NOT-WRITTEN"
        assert (
            _written_or_refused("from t withc", [_in_place()], write, refused) is None
        )

    def test_one_that_leaves_the_query_alone_is_written(self, write: str) -> None:
        written = _written_or_refused("from t newest x", [_in_place()], write)
        assert written is not None and "newest x" in written


class TestAPrintHookThatDoesNotWriteItsStep:
    @staticmethod
    def _plugin(printed: str) -> Plugin:
        plugin = Plugin("positive")

        @plugin.step("positive", print=lambda stage, where, w: printed)
        def positive(p: t.Any, query: exp.Query) -> exp.Query:
            return query.where("amount > 0", copy=False)

        return plugin

    @pytest.mark.parametrize("write", ["asql", "visual_asql"])
    @pytest.mark.parametrize("printed", ["where amount > 1", "limit 3", ""])
    def test_is_a_coded_error_that_names_the_step(
        self, printed: str, write: str
    ) -> None:
        with pytest.raises(ASQLCompilationError) as raised:
            asql.transpile(
                "from orders positive", write=write, plugins=[self._plugin(printed)]
            )
        assert raised.value.code == "ERR-STEP-PRINT-HOOK"
        assert "`positive`" in str(raised.value)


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
        assert "a == 1" in text and text.endswith("top 3 by n")

    @pytest.mark.parametrize(
        "write",
        [ASQL, ASQL(), "asql", asql.VisualASQL, asql.VisualASQL(), "visual_asql"],
        ids=["class", "instance", "name", "visual class", "visual instance", "visual"],
    )
    def test_a_plugin_step_is_written_by_its_hooks(self, write: t.Any) -> None:
        plugin = _docs_plugin()
        query = "def best(n) = top n by -revenue\nfrom orders recent 7 best(3)"
        (written,) = asql.transpile(query, write=write, plugins=[plugin])
        if written.startswith("["):
            kinds = [s["type"] for p in json.loads(written) for s in p["transforms"]]
            assert kinds == ["recent", "top"]
        else:
            assert written.endswith("from orders\nrecent 7\ntop 3 by -revenue")


class TestRawIsNoStep:
    """`raw` is the JSON's own: text the form does not model."""

    def test_a_step_cannot_read_raw_transforms(self) -> None:
        with pytest.raises(ValueError, match="`raw`"):
            Plugin("p").step("mine", json="raw", from_json=lambda transform, r: "x")

    def test_a_step_cannot_be_named_raw_with_a_shape(self) -> None:
        # A shape's transform type is the step's name.
        with pytest.raises(ValueError, match="`raw`"):
            Plugin("p").step("raw", shape="<n:number>")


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


def test_the_refusal_tells_the_query_author_what_to_do() -> None:
    with pytest.raises(ASQLCompilationError) as raised:
        asql.transpile(
            "from orders where region = 'x' paid",
            write="asql",
            plugins=[_paid()],
        )
    fix = raised.value.diagnostic.fix  # type: ignore[union-attr]
    assert "print" in fix  # the plugin's author
    assert "own" in fix and "stash" in fix  # whoever wrote the query
