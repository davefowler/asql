"""A step's registration says how it is parsed, printed and kept in the JSON.

`tests/test_visual_roundtrip.py` checks that every step comes back as written;
these are the pieces under it: what the parser records, how a writer finds the
step for a part of a query, and what happens to a step that says nothing.
"""

from __future__ import annotations

import json
import typing as t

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
        ("query", "why"),
        [
            ("from orders order by region newest created_at", "another step wrote"),
            ("def fresh() = newest created_at\nfrom orders fresh()", "out of a `def`"),
        ],
    )
    def test_is_refused_when_its_text_is_not_all_it_did(
        self, query: str, why: str, write: str
    ) -> None:
        with pytest.raises(ASQLCompilationError) as raised:
            asql.transpile(query, write=write, plugins=[self.plugin])
        assert raised.value.code == "ERR-STEP-NOT-WRITTEN"
        assert "`newest`" in str(raised.value) and why in str(raised.value)

    def test_a_later_step_that_rewrites_the_clause_writes_it(self) -> None:
        # `order by` takes the ORDER BY over: it is that step's to print.
        query = "from orders newest created_at order by region"
        (text,) = asql.transpile(query, write="asql", plugins=[self.plugin])
        assert text == "from orders\norder by -created_at, region"
        assert asql.transpile(text) == asql.transpile(query, plugins=[self.plugin])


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
