"""The editor's form for a step (`asql/ui-overlay.json`, merged into
`asql/ui-metadata.json`) has the step's operands and no other field, each
of a kind the reader of the visual JSON takes there. A form that drifts
from a step's declaration fails here, by step and field.
"""

from __future__ import annotations

import json
import typing as t

import pytest
import sqlglot

from asql import ASQL
from asql.core.pipeline import PIPELINE_META
from asql.core.shapes import record
from asql.json_schema import json_to_asql
from asql.stdlib import REGISTRY
from asql.ui_schema import get_schema

_FORMS: dict[str, t.Any] = {
    name: form for name, form in get_schema()["transforms"].items() if name != "from"
}

# A value of each type a form's field can have, as an editor would send it.
_SAMPLES: dict[str, t.Any] = {
    "expression": "a > 1",
    "expression[]": ["a", "b + 1"],
    "aliased_expression[]": [{"expression": "a + 1", "name": "b"}, "c"],
    "aggregate[]": [{"expression": "sum(a)", "name": "total"}],
    "ordered_column[]": [{"expression": "a", "direction": "desc"}],
    "column[]": ["a", "b"],
    "column": "a",
    "string": "n",
    "identifier": "n",
    "table": "u",
    "integer": "3",
    "number": "3",
    "boolean": True,
    "rename[]": [{"column": "a", "name": "b"}],
    "replacement[]": [{"column": "a", "expression": "a + 1"}],
}


def _operands(step: t.Any) -> set[str]:
    """The names of the step's operands: of its shape, or of the record
    its `parse` gives for its example."""
    if step.shape is not None:
        return {operand.name for operand in step.shape.operands}
    tree = sqlglot.parse_one(step.example, dialect=ASQL)
    for node in tree.walk():
        pipeline = node.meta.get(PIPELINE_META)
        for found in pipeline.steps if pipeline is not None else ():
            if found.definition.json == step.json:
                return set(record(found.operands) or {})
    (js,) = sqlglot.transpile(step.example, read=ASQL(), write="visual_asql")
    return {
        key
        for pipeline in json.loads(js)
        for transform in pipeline["transforms"]
        if transform["type"] == step.json
        for key in transform
        if key not in ("id", "type")
    }


_STEPS = {
    step.json: step
    for step in reversed(list(REGISTRY.steps.values()))
    if step.listed and step.json and step.example
}


def test_the_menu_is_the_steps_by_their_transform_type() -> None:
    assert set(_FORMS) == set(_STEPS)


@pytest.mark.parametrize("kind", sorted(_STEPS))
def test_a_form_has_the_steps_operands(kind: str) -> None:
    fields = {param["name"] for param in _FORMS[kind].get("parameters", [])}
    assert fields == _operands(_STEPS[kind])


@pytest.mark.parametrize("kind", sorted(_STEPS))
def test_what_a_filled_form_sends_is_read(kind: str) -> None:
    transform: dict[str, t.Any] = {"type": kind}
    for param in _FORMS[kind].get("parameters", []):
        if param["type"] == "enum":
            transform[param["name"]] = param["options"][0]["value"]
        elif param["type"] == "boolean":
            continue  # a switch, off: sent as nothing
        else:
            transform[param["name"]] = _SAMPLES[param["type"]]
    text = json_to_asql([{"from": {"table": "t"}, "transforms": [transform]}])
    assert text.startswith("from t")


@pytest.mark.parametrize("kind", sorted(_STEPS))
def test_a_form_says_which_fields_a_step_cannot_do_without(kind: str) -> None:
    """With only its required fields the form is read; without one of
    them it is refused, so the editor knows not to send it yet."""
    params = _FORMS[kind].get("parameters", [])
    needed = {
        p["name"]: (
            p["options"][0]["value"] if p["type"] == "enum" else _SAMPLES[p["type"]]
        )
        for p in params
        if p.get("required")
    }
    read = json_to_asql(
        [{"from": {"table": "t"}, "transforms": [{"type": kind, **needed}]}]
    )
    assert read.startswith("from t")
    for name in needed:
        less = {key: value for key, value in needed.items() if key != name}
        if kind == "join" and name == "join_type":
            continue  # inner, when it is not said
        with pytest.raises(Exception, match="ERR-JSON"):
            json_to_asql(
                [{"from": {"table": "t"}, "transforms": [{"type": kind, **less}]}]
            )
