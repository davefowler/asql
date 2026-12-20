"""A step's operands are checked against its declaration wherever they
enter: what `parse` returns, what `recognise` returns, a transform of the
visual JSON, what `print` is given. A plugin's wrong record is the
plugin's mistake (`ERR-PLUGIN-HOOK-RESULT`); a transform's wrong or
unknown field is `ERR-JSON-WRONG-VALUE`, by name. Nothing is dropped.
"""

from __future__ import annotations

import json
import typing as t

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql import ASQL, Plugin
from asql.errors import ASQLCompilationError, ASQLError
from asql.json_schema import json_to_asql
from asql.stdlib import REGISTRY
from asql.testing import PluginCheckError, check_plugin


def _code(error: pytest.ExceptionInfo[ASQLCompilationError]) -> str | None:
    return error.value.code


def _transform(step: t.Any) -> dict[str, t.Any]:
    """The transform of `step` in its own example."""
    (js,) = asql.transpile(step.example, write="visual_asql")
    found = [
        transform
        for pipeline in json.loads(js)
        for transform in pipeline["transforms"]
        if transform["type"] == step.json
    ]
    assert found, (step.keyword, js)
    return t.cast("dict[str, t.Any]", found[0])


def _read(transform: dict[str, t.Any]) -> str:
    return json_to_asql([{"from": {"table": "t"}, "transforms": [transform]}])


def _read_or_code(transform: dict[str, t.Any]) -> tuple[str | None, str | None]:
    try:
        return _read(transform), None
    except ASQLCompilationError as error:
        return None, error.code


_STEPS = [
    step
    for step in REGISTRY.steps.values()
    if step.listed and step.json and step.keyword != "STASH" and step.example
]
# The names a field had before a transform was its step's operands.
_OLD_FIELDS = {
    "join": {"condition": "a = b"},
    "select": {"expressions": ["a"]},
    "limit": {"limit": 5, "offset": 2},
    "offset": {"offset": 2},
    "order_by": {"columns": ["a"]},
    "group_by": {"aggregations": ["sum(x)"]},
    "explode": {"column": "tags"},
    "rename": {"mappings": [{"old": "a", "new": "b"}], "mapping": {"a": "b"}},
    "per": {"columns": ["a"]},
    "deduplicate": {"columns": ["a"]},
    "spine": {"columns": ["a"], "aggregations": ["sum(x)"]},
    "recurse": {"max_depth": 5},
}


class TestATransformOfTheJSON:
    @pytest.mark.parametrize("step", _STEPS, ids=lambda s: s.json)
    def test_a_key_that_is_no_operand_is_refused_by_name(self, step: t.Any) -> None:
        with pytest.raises(ASQLCompilationError, match="no_such_field") as error:
            _read({**_transform(step), "no_such_field": "x"})
        assert _code(error) == "ERR-JSON-WRONG-VALUE"

    @pytest.mark.parametrize(
        ("kind", "field"),
        [(kind, name) for kind, fields in _OLD_FIELDS.items() for name in fields],
    )
    def test_a_field_by_its_old_name_is_refused(self, kind: str, field: str) -> None:
        step = next(s for s in _STEPS if s.json == kind)
        old = {**_transform(step), field: _OLD_FIELDS[kind][field]}
        with pytest.raises(ASQLCompilationError, match=field) as error:
            _read(old)
        assert _code(error) == "ERR-JSON-WRONG-VALUE"

    @pytest.mark.parametrize("step", _STEPS, ids=lambda s: s.json)
    def test_each_operand_missing_is_refused_or_changes_nothing_else(
        self, step: t.Any
    ) -> None:
        whole = _transform(step)
        for name in [key for key in whole if key not in ("id", "type")]:
            less = {key: value for key, value in whole.items() if key != name}
            text, code = _read_or_code(less)
            if text is None:
                assert code in (
                    "ERR-JSON-WRONG-VALUE",
                    "ERR-JSON-MISSING-OPERAND",
                ), name
                continue
            # An operand that may be left out: the rest is all still there
            # (and a default, written out).
            try:
                (back,) = sqlglot.transpile(text, read=ASQL(), write="visual_asql")
            except ASQLError:
                continue  # a join with no `on` and no schema to find one in
            again = json.loads(back)[0]["transforms"][0]
            kept = {k: v for k, v in less.items() if k != "id"}
            assert {k: again.get(k) for k in kept} == kept, (name, text)

    @pytest.mark.parametrize("step", _STEPS, ids=lambda s: s.json)
    @pytest.mark.parametrize("wrong", [{"no": "operand"}, [["x"]], 3.5])
    def test_an_operand_of_another_kind_is_refused(
        self, step: t.Any, wrong: t.Any
    ) -> None:
        whole = _transform(step)
        for name in [key for key in whole if key not in ("id", "type", "comments")]:
            if type(whole[name]) is type(wrong) or (
                isinstance(wrong, float) and isinstance(whole[name], str)
            ):
                continue  # a number is its digits where text is read
            with pytest.raises(ASQLCompilationError) as error:
                _read({**whole, name: wrong})
            assert _code(error) == "ERR-JSON-WRONG-VALUE", (name, wrong)

    def test_an_item_with_a_key_that_is_not_read_is_refused(self) -> None:
        item = {"expression": "amount * 2", "alias": "double"}
        with pytest.raises(ASQLCompilationError, match="alias") as error:
            _read({"type": "select", "columns": [item]})
        assert _code(error) == "ERR-JSON-WRONG-VALUE"


def _cap(**hooks: t.Any) -> Plugin:
    plugin = Plugin("cap")

    @plugin.step("cap", writes=("limit",), **hooks)
    def cap(lowering: t.Any, query: exp.Query, operands: t.Any) -> exp.Query:
        return query.limit(getattr(operands, "n", 3), copy=False)

    return plugin


_NOT_OPERANDS = {
    "true": lambda node: True,
    "a tuple": lambda node: (node.expression,),
    "an expression": lambda node: node.expression,
    "other names": lambda node: asql.Operands(count=node.expression),
}


class TestWhatAPluginHookReturns:
    @pytest.mark.parametrize("returned", _NOT_OPERANDS, ids=str)
    def test_recognise_returns_the_steps_operands(self, returned: str) -> None:
        make = _NOT_OPERANDS[returned]
        plugin = _cap(
            shape="<n:number>", slot="limit", recognise=lambda stage, node: make(node)
        )
        dialect = ASQL.with_plugins([plugin])
        with pytest.raises(ASQLCompilationError) as error:
            sqlglot.transpile("SELECT * FROM t LIMIT 3", read="duckdb", write=dialect)
        assert _code(error) == "ERR-PLUGIN-HOOK-RESULT", error.value

    @pytest.mark.parametrize("returned", ["a tuple", "an expression", "true"])
    def test_parse_with_a_print_returns_a_record(self, returned: str) -> None:
        make = _NOT_OPERANDS[returned]

        def parse(p: t.Any) -> t.Any:
            return make(exp.Limit(expression=p._parse_number()))

        plugin = _cap(parse=parse, print=lambda o, w: f"cap {w.sql(o.n)}")
        with pytest.raises(ASQLCompilationError) as error:
            asql.transpile("from t cap 3", plugins=[plugin])
        assert _code(error) == "ERR-PLUGIN-HOOK-RESULT", error.value
        with pytest.raises(PluginCheckError):
            check_plugin(plugin, examples=["from t cap 3"])

    def test_parse_alone_may_return_what_it_likes(self) -> None:
        plugin = _cap(parse=lambda p: (p._parse_number(),))
        (text,) = asql.transpile("from t cap 3", write="asql", plugins=[plugin])
        assert text.split("\n")[-1].strip() == "cap 3"

    def test_a_print_that_returns_nothing(self) -> None:
        plugin = _cap(
            parse=lambda p: asql.Operands(n=p._parse_number()), print=lambda o, w: None
        )
        with pytest.raises(ASQLCompilationError) as error:
            asql.transpile("from t cap 3", write="asql", plugins=[plugin])
        assert _code(error) == "ERR-STEP-PRINT-HOOK", error.value

    def test_an_error_inside_print_is_the_plugins_reading_json_too(self) -> None:
        def print_(o: t.Any, w: t.Any) -> str:
            return "cap " + w.sql(o.n) + None  # type: ignore[operator]

        plugin = _cap(parse=lambda p: asql.Operands(n=p._parse_number()), print=print_)
        registry = ASQL.with_plugins([plugin]).REGISTRY
        query = [{"from": {"table": "t"}, "transforms": [{"type": "cap", "n": "3"}]}]
        with pytest.raises(ASQLCompilationError) as error:
            json_to_asql(query, registry)
        assert _code(error) == "ERR-PLUGIN-HOOK-RAISED", error.value
