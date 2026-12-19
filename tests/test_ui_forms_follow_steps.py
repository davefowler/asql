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
    "integer": 3,
    "number": 2.5,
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


# Operands the editor has no field for, and why.
_NOT_OFFERED = {
    # `limit 5, 10` compiles to `LIMIT 5, 10` on every target, which only
    # MySQL reads; the `offset` step is the form for rows to skip.
    "limit": {"skip"},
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
    assert fields == _operands(_STEPS[kind]) - _NOT_OFFERED.get(kind, set())


# The query each form writes: with every field filled (a switch off), and
# with each switch on beside the fields the step cannot do without.
_WRITTEN: dict[str, str] = {
    "deduplicate": "from t\n  deduplicate by a, b order by -a",
    "dense": "from t\n  dense rank by -a as n",
    "distinct": "from t\n  distinct on (a, b)",
    "except": "from t\n  except a, b",
    "explode": "from t\n  explode a as n",
    "extend": "from t\n  extend a + 1 AS b, c",
    "group_by": "from t\n  group by a + 1 AS b, c (\n    a + 1 AS b,\n    c\n  )",
    "having": "from t\n  having a > 1",
    "join": "from t\n  & u on a > 1",
    "limit": "from t\n  limit 3",
    "limit:percent": "from t\n  limit 3 percent",
    "limit:ties": "from t\n  limit 3 with ties",
    "number": "from t\n  number by -a as n",
    "offset": "from t\n  offset 3",
    "order_by": "from t\n  order by -a",
    "per": "from t\n  per a, b first by -a as n",
    "pivot": "from t\n  pivot a > 1 by a values (a, b + 1)",
    "qualify": "from t\n  qualify a > 1",
    "rank": "from t\n  rank by -a as n",
    "recurse": "from t\n  recurse(a, 3)",
    "rename": "from t\n  rename a as b",
    "replace": "from t\n  replace a with a + 1",
    "sample": "from t\n  sample 2.5 per a",
    "sample:percent": "from t\n  sample 2.5%",
    "select": "from t\n  select distinct on (a, b) a + 1 AS b, c",
    "select:distinct": "from t\n  select distinct a + 1 AS b, c",
    "spine": "from t\n  spine by a + 1 AS b, c (\n    a + 1 AS b,\n    c\n  )",
    "stash": "from t\n  stash as n",
    "unpivot": "from t\n  unpivot a, b into n, n",
    "where": "from t\n  where a > 1",
}


def _filled(kind: str, switch: str | None) -> dict[str, t.Any]:
    transform: dict[str, t.Any] = {"type": kind}
    for param in _FORMS[kind].get("parameters", []):
        if param["type"] == "enum":
            transform[param["name"]] = param["options"][0]["value"]
        elif param["type"] == "boolean":
            if param["name"] == switch:
                transform[param["name"]] = True
        elif switch is None or param.get("required"):
            transform[param["name"]] = _SAMPLES[param["type"]]
    return transform


def _forms() -> list[str]:
    return [
        name
        for kind in sorted(_STEPS)
        for name in (
            kind,
            *(
                f"{kind}:{param['name']}"
                for param in _FORMS[kind].get("parameters", [])
                if param["type"] == "boolean"
            ),
        )
    ]


def test_every_form_and_every_switch_has_its_query() -> None:
    assert _forms() == list(_WRITTEN)


@pytest.mark.parametrize("form", _forms())
def test_what_a_filled_form_sends_is_the_query(form: str) -> None:
    kind, _, switch = form.partition(":")
    transform = _filled(kind, switch or None)
    text = json_to_asql([{"from": {"table": "t"}, "transforms": [transform]}])
    assert text == _WRITTEN[form]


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
