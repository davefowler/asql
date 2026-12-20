"""A step's registration says what its operands are; how it is parsed,
printed as ASQL and kept in the visual JSON follow from that.

`tests/test_visual_roundtrip.py` checks that every step comes back meaning
what it did; these are the pieces under it: what the parser records, what
each kind of registration (a shape, `parse` with `print`, `parse` alone, no
operands) is written as, and how a step is found in a query that has no
pipeline (SQL, an edited tree).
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
from asql.core.provenance import written as pipeline_read
from asql.errors import ASQLCompilationError, ASQLError
from asql.json_schema import json_to_asql
from asql.stdlib import REGISTRY


def _top(shape: str = "<n:number> by <key:ordering> [as <name:name>]") -> Plugin:
    """`top 5 by -revenue`: a step that is its shape."""
    plugin = Plugin("top")

    @plugin.step("top", shape=shape, writes=("order", "limit"))
    def top(lowering: t.Any, query: exp.Query, operands: t.Any) -> exp.Query:
        return query.order_by(*operands.key, copy=False).limit(operands.n, copy=False)

    return plugin


def _read_newest(p: t.Any) -> t.Any:
    key = p.expect(p._parse_column(), "a column", after="newest")
    return asql.Operands(key=key)


def _newest(**hooks: t.Any) -> Plugin:
    """`newest <column>`: a step that reads its own tokens."""
    plugin = Plugin("newest")

    @plugin.step("newest", parse=_read_newest, writes=("order",), **hooks)
    def newest(lowering: t.Any, query: exp.Query, operands: t.Any) -> exp.Query:
        return query.order_by(exp.Ordered(this=operands.key, desc=True), copy=False)

    return plugin


def _paid() -> Plugin:
    """`paid`: a step with no operands."""
    plugin = Plugin("paid")

    @plugin.step("paid", writes=("where",))
    def paid(lowering: t.Any, query: exp.Query) -> exp.Query:
        return query.where("paid", copy=False)

    return plugin


def _written(query: str, *plugins: Plugin) -> tuple[str, list[dict[str, t.Any]], str]:
    """`query` as ASQL, as the transforms of its JSON, and as the ASQL that
    JSON reads back as; both texts compile to what the query does."""
    (text,) = asql.transpile(query, write="asql", plugins=list(plugins))
    (js,) = asql.transpile(query, write="visual_asql", plugins=list(plugins))
    registry = ASQL.with_plugins(list(plugins)).REGISTRY
    back = json_to_asql(json.loads(js), registry)
    compiled = asql.transpile(query, plugins=list(plugins))
    assert asql.transpile(text, plugins=list(plugins)) == compiled, text
    assert asql.transpile(back, plugins=list(plugins)) == compiled, back
    transforms = [
        {key: value for key, value in transform.items() if key != "id"}
        for pipeline in json.loads(js)
        for transform in pipeline["transforms"]
    ]
    return text, transforms, back


class TestTheParserReadsAPipeline:
    def test_a_step_is_its_registration_and_its_operands(self) -> None:
        tree = ASQL().parse("from orders where a > 1 limit 3")[0]
        assert tree is not None
        record = tree.meta[PIPELINE_META]
        assert record.from_first
        where, limit = record.steps
        assert (where.keyword, where.word, where.text) == (
            "WHERE",
            "where",
            "where a > 1",
        )
        assert where.definition is ASQL.REGISTRY.steps["WHERE"]
        assert (where.at.start, where.at.start + len(where.text) - 1) == (12, 22)
        assert limit.text == "limit 3"

    def test_the_pipeline_is_the_trees_while_the_tree_is_that_one(self) -> None:
        tree = ASQL().parse("from orders where a > 1 limit 3")[0]
        assert tree is not None
        record = pipeline_read(tree)
        assert record is not None
        assert pipeline_read(tree.copy()) is record
        tree.where("b > 2", copy=False)
        assert pipeline_read(tree) is None

    def test_the_tree_does_not_share_the_operands(self) -> None:
        # What a pass does to the tree is not done to the pipeline.
        tree = ASQL().parse("from orders group by region (sum(amount))")[0]
        assert tree is not None
        (group,) = tree.meta[PIPELINE_META].steps
        operands = {id(node) for each in group.nodes() for node in each.walk()}
        assert operands and not any(id(node) in operands for node in tree.walk())

    def test_the_source_is_what_the_steps_read(self) -> None:
        tree = ASQL().parse("from orders where a > 1 limit 3 where b > 2")[0]
        assert tree is not None
        assert tree.meta[PIPELINE_META].source.sql() == "SELECT * FROM orders"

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


class TestAShape:
    """One string: the step is parsed, printed and kept in the JSON by it."""

    def test_is_all_a_step_says(self) -> None:
        text, transforms, back = _written(
            "from orders top 5 by -revenue, id as best", _top()
        )
        assert text == "from orders\ntop 5 by -revenue, id as best"
        assert transforms == [
            {
                "type": "top",
                "n": "5",
                "key": [
                    {"expression": "revenue", "direction": "desc"},
                    {"expression": "id", "direction": "asc"},
                ],
                "name": "best",
            }
        ]
        assert back == "from orders\n  top 5 by -revenue, id as best"

    def test_an_optional_part_left_out_is_not_written(self) -> None:
        text, transforms, _ = _written("from orders top 5 by id", _top())
        assert text == "from orders\ntop 5 by id"
        assert transforms == [
            {"type": "top", "n": "5", "key": [{"expression": "id", "direction": "asc"}]}
        ]

    def test_the_text_is_written_again_not_echoed(self) -> None:
        (text,) = asql.transpile(
            "FROM orders   TOP 5 BY revenue DESC", write="asql", plugins=[_top()]
        )
        assert text == "from orders\ntop 5 by -revenue"

    def test_a_missing_operand_is_named_where_it_is_missing(self) -> None:
        with pytest.raises(ASQLError) as raised:
            asql.transpile("from orders top by id", plugins=[_top()])
        assert raised.value.code == "ERR-MISSING-NUMBER"

    def test_the_shape_example_of_the_plugin_docs(self) -> None:
        page = Path(__file__).parent.parent / "docs" / "learn-more" / "plugins.md"
        found = re.search(r'`(\{"type":\s*"top".*?\}\]\})`', page.read_text(), re.S)
        assert found is not None
        _, transforms, _ = _written("from orders top 5 by -revenue", _docs_plugin())
        assert transforms == [json.loads(found[1])]


class TestAStepThatReadsItsOwnTokens:
    def test_with_a_print_it_is_a_transform_of_its_operands(self) -> None:
        plugin = _newest(print=lambda operands, w: f"newest {w.sql(operands.key)}")
        text, transforms, back = _written("from orders newest created_at", plugin)
        assert text == "from orders\nnewest created_at"
        assert transforms == [{"type": "newest", "key": "created_at"}]
        assert back == "from orders\n  newest created_at"

    def test_without_one_it_is_its_text(self) -> None:
        text, transforms, back = _written("from orders newest created_at", _newest())
        assert text == "from orders\nnewest created_at"
        assert transforms == [{"type": "raw", "asql": "newest created_at"}]
        assert back == "from orders\n  newest created_at"

    def test_the_steps_around_it_are_written_from_their_operands(self) -> None:
        text, transforms, _ = _written(
            "from orders where region = 'x' newest created_at limit 3", _newest()
        )
        assert text.splitlines() == [
            "from orders",
            "where region = 'x'",
            "newest created_at",
            "limit 3",
        ]
        assert [step["type"] for step in transforms] == ["where", "raw", "limit"]


class TestAStepWithNoOperands:
    def test_is_its_keyword(self) -> None:
        text, transforms, back = _written("from orders paid limit 3", _paid())
        assert text == "from orders\npaid\nlimit 3"
        assert transforms == [{"type": "paid"}, {"type": "limit", "count": "3"}]
        assert back == "from orders\n  paid\n  limit 3"


class TestAStepDef:
    def test_is_written_as_its_call(self) -> None:
        query = "def best(n) = top n by -revenue\nfrom orders where a > 1 best(3)"
        text, transforms, _ = _written(query, _top())
        assert (
            text == "def best(n) = top n by -revenue\nfrom orders\nwhere a > 1\nbest(3)"
        )
        assert transforms[1:] == [{"type": "raw", "asql": "best(3)"}]


def _top_of(stage: t.Any, order: exp.Expr) -> t.Any:
    limit = stage.get("limit")
    if limit is None or not all(key.args.get("desc") for key in order.expressions):
        return None
    stage.take("limit")
    return asql.Operands(n=limit.expression, key=list(order.expressions))


class TestStepsAreFoundInSQL:
    """A query with no pipeline is written as the steps that say they are
    its clauses (`slot`, `recognise`), by the same walk."""

    @pytest.mark.parametrize("sql", ["SELECT * FROM t WHERE x", "SELECT a FROM t"])
    def test_a_step_of_the_language_for_each_clause(self, sql: str) -> None:
        (text,) = sqlglot.transpile(sql, read="duckdb", write="asql")
        assert asql.transpile(text) == [sql]

    def test_a_step_that_recognises_its_own_shares_the_clause(self) -> None:
        # `extend` and `select` both write the projection; `extend` says
        # which projections are its own.
        steps = [step.keyword for step in REGISTRY.steps_at("expressions")]
        assert steps[-1] == "SELECT" and "EXTEND" in steps[:-1]

    def test_a_plugins_step_is_found_where_it_says(self) -> None:
        plugin = Plugin("top")
        plugin.step(
            "top",
            shape="<n:number> by <key:ordering>",
            writes=("order", "limit"),
            slot="order",
            recognise=_top_of,
        )(
            lambda lowering, query, o: query.order_by(*o.key, copy=False).limit(
                o.n, copy=False
            )
        )
        dialect = ASQL.with_plugins([plugin])
        sql = "SELECT * FROM orders ORDER BY revenue DESC LIMIT 5"
        (text,) = sqlglot.transpile(sql, read="duckdb", write=dialect)
        assert text == "from orders\ntop 5 by -revenue"
        (js,) = sqlglot.transpile(
            sql, read="duckdb", write=asql.VisualASQL.with_plugins([plugin])
        )
        assert [step["type"] for step in json.loads(js)[0]["transforms"]] == ["top"]
        # What it does not recognise is the language's own clause.
        (plain,) = sqlglot.transpile(
            "SELECT * FROM orders ORDER BY revenue LIMIT 5",
            read="duckdb",
            write=dialect,
        )
        assert plain == "from orders\norder by revenue nulls last\nlimit 5"

    def test_a_tree_changed_after_it_was_parsed_is_written_as_it_stands(self) -> None:
        dialect = ASQL.with_plugins([_paid()])
        tree = dialect().parse("from orders paid")[0]
        assert tree is not None
        tree.limit(3, copy=False)
        text = tree.sql(dialect=dialect)
        assert text == "from orders\nwhere paid\nlimit 3"


def _docs_plugin() -> Plugin:
    """The steps of docs/learn-more/plugins.md, "How a step is written back",
    run as the page has them."""
    page = Path(__file__).parent.parent / "docs" / "learn-more" / "plugins.md"
    section = page.read_text().split("#### How a step is written back")[1]
    section = section.split("\n### ")[0]
    blocks = re.findall(r"```python\n(.*?)```", section, re.S)
    assert len(blocks) >= 4
    names: dict[str, t.Any] = {"asql": asql, "exp": exp, "mine": Plugin("mine")}
    for block in blocks:
        exec(block, names)  # noqa: S102
    return t.cast(Plugin, names["mine"])


class TestTheStepsOfThePluginDocs:
    plugin = _docs_plugin()

    def test_are_written_as_the_page_says(self) -> None:
        text, _, _ = _written("from orders top 5 by -revenue", self.plugin)
        assert text == "from orders\ntop 5 by -revenue"
        text, transforms, back = _written("from orders recent 7", self.plugin)
        assert text == "from orders\nrecent 7"
        assert transforms == [{"type": "recent", "days": "7"}]
        assert back.split() == text.split()

    def test_the_step_found_in_sql(self) -> None:
        sql = "SELECT * FROM orders ORDER BY created_at DESC LIMIT 5"
        (text,) = sqlglot.transpile(
            sql, read="duckdb", write=ASQL.with_plugins([self.plugin])
        )
        assert text == "from orders\nnewest 5 by created_at"

    @pytest.mark.parametrize(
        "query",
        [
            "from orders where amount > 1 recent 7",
            "from orders recent 7 where amount > 1",
            "from orders where amount > 1 recent 7 where status = 'paid'",
        ],
    )
    def test_steps_that_share_a_clause_are_each_written(self, query: str) -> None:
        text, transforms, _ = _written(query, self.plugin)
        assert "amount > 1" in text and "recent 7" in text
        assert {"type": "recent", "days": "7"} in transforms


class TestRegistrationsThatCannotBothBeWritten:
    def test_two_steps_for_one_transform_type(self) -> None:
        plugin = Plugin("limits")
        plugin.step("cap", shape="<n:number>", writes=(), json="limit")(
            lambda lowering, query, operands: query
        )
        with pytest.raises(ValueError, match="both read the JSON transform 'limit'"):
            ASQL.with_plugins([plugin])

    def test_a_slot_needs_its_recognise(self) -> None:
        with pytest.raises(ValueError, match="recognise"):
            Plugin("half").step("cap", writes=(), slot="limit")(
                lambda lowering, query: query
            )

    @pytest.mark.parametrize("given", [{}, {"writes": None}, {"writes": "where"}])
    def test_writes_is_a_tuple_of_parts(self, given: dict[str, t.Any]) -> None:
        with pytest.raises(
            ValueError, match=r"writes=\(\) for a step that writes none"
        ):
            Plugin("p").step("cap", **given)

    def test_a_shape_is_the_parse_half(self) -> None:
        with pytest.raises(ValueError, match="give one of the two"):
            Plugin("p").step(
                "cap", shape="<n:number>", parse=lambda p: None, writes=("limit",)
            )

    @pytest.mark.parametrize("hooks", [{"json": "raw"}, {"shape": "<n:number>"}])
    def test_raw_is_the_jsons_own(self, hooks: dict[str, t.Any]) -> None:
        # Text the form does not model; a shape's type is the step's name.
        keyword = "raw" if "shape" in hooks else "mine"
        with pytest.raises(ValueError, match="`raw`"):
            Plugin("p").step(keyword, writes=(), **hooks)(
                lambda lowering, query, *operands: query
            )


class TestEveryStdlibStepSaysHowItIsWritten:
    def test_none_is_a_raw_transform(self) -> None:
        assert all(step.json is not None for step in REGISTRY.steps.values())

    @pytest.mark.parametrize(
        "step",
        [step for step in REGISTRY.steps.values() if step.example],
        ids=lambda step: step.keyword,
    )
    def test_its_example_is_written_from_its_operands(self, step: t.Any) -> None:
        _, transforms, _ = _written(step.example)
        assert all(transform["type"] != "raw" for transform in transforms)
        # (`stash as` names the pipeline it ends.)
        types = {transform["type"] for transform in transforms}
        assert step.json in types or step.keyword == "STASH"


class TestWhatIsGivenAsWrite:
    """`write` names the output: the settings it carries are kept, and a
    plugin's steps are written, however it is given."""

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
        assert "a == 1" in text and "top 3 by n" in text

    @pytest.mark.parametrize(
        "write",
        [ASQL, ASQL(), "asql", asql.VisualASQL, asql.VisualASQL(), "visual_asql"],
        ids=["class", "instance", "name", "visual class", "visual instance", "visual"],
    )
    def test_a_plugin_step_is_written(self, write: t.Any) -> None:
        query = "from orders top 3 by -revenue"
        (text,) = asql.transpile(query, write=write, plugins=[_top()])
        if text.startswith("["):
            (pipeline,) = json.loads(text)
            assert [step["type"] for step in pipeline["transforms"]] == ["top"]
        else:
            assert text == "from orders\ntop 3 by -revenue"


class TestJSONFieldsThatAreNull:
    @pytest.mark.parametrize(
        "transform",
        [
            {"type": "group_by", "dimensions": ["a"], "aggregates": None},
            {"type": "select", "columns": ["a"], "distinct": None, "on": None},
            {"type": "join", "join_type": "cross", "table": "u", "on": None},
            {"type": "limit", "count": "3", "percent": None, "skip": None},
            {"type": "pivot", "aggregate": "sum(a)", "column": "c", "values": None},
        ],
        ids=lambda transform: transform["type"],
    )
    def test_are_as_a_missing_field_is(self, transform: dict[str, t.Any]) -> None:
        def read(transform: dict[str, t.Any]) -> str:
            return json_to_asql([{"from": {"table": "t"}, "transforms": [transform]}])

        without = {k: v for k, v in transform.items() if v is not None}
        assert read(transform) == read(without)


class TestAShapeTransformWithoutAnOperand:
    @staticmethod
    def _read(**fields: t.Any) -> str:
        registry = ASQL.with_plugins([_top()]).REGISTRY
        pipeline = {"from": {"table": "t"}, "transforms": [{"type": "top", **fields}]}
        return json_to_asql([pipeline], registry)

    def test_is_a_coded_error_that_names_it(self) -> None:
        with pytest.raises(ASQLCompilationError) as raised:
            self._read(n="5")
        assert raised.value.code == "ERR-JSON-MISSING-OPERAND"
        assert "`key`" in str(raised.value) and "top" in str(raised.value)

    @pytest.mark.parametrize(
        "fields",
        [
            {"n": "5", "key": [None]},
            {"n": "5", "key": ["a", ""]},
            {"n": "5", "key": [{"column": "a"}]},
            {"n": "5", "key": ["a"], "name": {"x": 1}},
            {"n": True, "key": ["a"]},
        ],
    )
    def test_each_operand_is_checked_item_by_item(
        self, fields: dict[str, t.Any]
    ) -> None:
        with pytest.raises(ASQLCompilationError) as raised:
            self._read(**fields)
        assert raised.value.code in ("ERR-JSON-MISSING-OPERAND", "ERR-JSON-WRONG-VALUE")
        # What it holds is said in words, never as Python prints it.
        assert "{'" not in str(raised.value) and "None" not in str(raised.value)

    def test_a_number_is_text(self) -> None:
        assert self._read(n=5, key=["a"]).split() == [
            "from",
            "t",
            "top",
            "5",
            "by",
            "a",
        ]

    def test_an_optional_one_may_be_missing(self) -> None:
        assert self._read(n="5", key=["-a"]).split() == [
            "from",
            "t",
            "top",
            "5",
            "by",
            "-a",
        ]


def test_core_shapes_know_no_alias_grammar() -> None:
    # `expr [as name]` is ASQL's; the kind that reads it is the standard
    # library's (asql/stdlib/shapes.py).
    import asql.core.shapes as core_shapes

    source = Path(core_shapes.__file__).read_text()
    assert "TokenType" not in source and "ALIAS" not in source
    assert "expressions" in core_shapes.KINDS
