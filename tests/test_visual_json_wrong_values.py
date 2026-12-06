"""Visual JSON that holds a value of the wrong kind is refused with a code.

The JSON is written by hand and by programs as well as by the generator. A
number where a condition belongs, a list where a name does: reading it
raises an `ASQLError` that says what was found, in words. It does not crash
with an `AttributeError`, and it does not print the value the way Python
does (`& None on ...`, ``as `{'x': 1}` ``).
"""

from __future__ import annotations

import copy
import json
import typing as t

import pytest

import asql
from asql.errors import ASQLError
from asql.json_schema import json_to_asql

from .test_asql_output_keeps_meaning import _corpus_settings
from .test_visual_roundtrip import CASES

# Fields every transform carries that hold no part of the step.
_NOT_READ = frozenset({"type", "id", "output_columns"})
# A value of each JSON kind, put where the generator wrote something else.
WRONG: list[t.Any] = [None, 5, True, "", [], [5], [None], {}, {"x": 1}, [{"x": 1}]]
# How Python prints a value that is not text.
_REPRS = ("None", "True", "{'", "[5]", "[]", "{}", "[None]")


def _transforms() -> dict[str, dict[str, t.Any]]:
    """One transform of every type and set of fields the corpus writes."""
    found: dict[str, dict[str, t.Any]] = {}
    for _, query in CASES:
        try:
            written = asql.transpile(
                query, write="visual_asql", **_corpus_settings(query)
            )
        except ASQLError:
            continue
        for statement in written:
            for pipeline in json.loads(statement):
                for transform in pipeline.get("transforms", []):
                    fields = ",".join(sorted(set(transform) - _NOT_READ))
                    found.setdefault(f"{transform['type']}({fields})", transform)
    return found


TRANSFORMS = _transforms()


def _read(document: t.Any) -> str | None:
    """The ASQL for `document`; None when it is refused with a code."""
    refusal: ASQLError | None = None
    try:
        return json_to_asql(document)
    except ASQLError as refused:
        refusal = refused
    assert refusal.code, refusal
    for shown in ("{'", "object has no attribute", "NoneType"):
        assert shown not in str(refusal), refusal
    return None


def test_the_corpus_writes_every_kind_of_step() -> None:
    kinds = {name.split("(")[0] for name in TRANSFORMS}
    assert {"where", "select", "group_by", "join", "order_by", "limit"} <= kinds
    assert {"except", "rename", "replace", "extend", "sample", "pivot"} <= kinds


@pytest.mark.parametrize("name", list(TRANSFORMS))
def test_a_field_of_the_wrong_kind_is_read_or_refused(name: str) -> None:
    transform = TRANSFORMS[name]
    for field in set(transform) - _NOT_READ:
        for wrong in WRONG:
            changed = copy.deepcopy(transform)
            changed[field] = wrong
            text = _read(
                [{"name": None, "from": {"table": "t"}, "transforms": [changed]}]
            )
            if text is not None:
                assert not any(shown in text for shown in _REPRS), (field, wrong, text)


@pytest.mark.parametrize("wrong", WRONG[1:], ids=repr)
@pytest.mark.parametrize(
    "place",
    ["pipeline", "from", "table", "alias", "raw", "transforms", "transform", "name"]
    + ["comments", "definitions", "settings", "set_operation"],
)
def test_a_pipeline_part_of_the_wrong_kind_is_read_or_refused(
    place: str, wrong: t.Any
) -> None:
    pipeline: dict[str, t.Any] = {
        "name": None,
        "from": {"table": "t", "alias": None},
        "transforms": [{"type": "where", "condition": "a > 1"}],
    }
    if place == "pipeline":
        document: t.Any = [wrong]
    elif place in ("table", "alias", "raw"):
        pipeline["from"][place] = wrong
        document = [pipeline]
    elif place == "transform":
        pipeline["transforms"] = [wrong]
        document = [pipeline]
    else:
        pipeline[place] = wrong
        document = [pipeline, {"name": None, "from": {"table": "u"}, "transforms": []}]
    text = _read(document)
    if text is not None:
        assert not any(shown in text for shown in _REPRS), text


@pytest.mark.parametrize(
    ("transform", "said"),
    [
        ({"type": "where", "condition": 5}, "a number"),
        ({"type": "select", "columns": 5}, "a number"),
        ({"type": "join", "table": ["a"], "condition": "x = y"}, "a list"),
        ({"type": "explode", "column": "tags", "alias": {"x": 1}}, "an object"),
        ({"type": "limit", "count": [5]}, "a list"),
        ({"type": "rename", "mappings": [5]}, "a number"),
    ],
)
def test_the_error_says_what_was_found(transform: dict[str, t.Any], said: str) -> None:
    with pytest.raises(ASQLError) as raised:
        json_to_asql([{"from": {"table": "t"}, "transforms": [transform]}])
    assert raised.value.code == "ERR-JSON-WRONG-VALUE"
    assert said in str(raised.value)
    assert repr(transform["type"]) in str(raised.value)
