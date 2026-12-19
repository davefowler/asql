"""Text in the visual JSON is one operand, wherever it is read.

An expression, a name and a comment are text in the JSON, and the reader
writes ASQL from them. Text that would be more than its field says (a `--`
that comments out what follows on the line, a newline and another step, a
comma and another column, a parenthesis that closes the one it is in) is
refused, or it stays inside its operand: the query read has the steps and
the items the JSON has, never others.

Generated: every text of every transform the corpus writes, with each of
the endings below.
"""

from __future__ import annotations

import contextlib
import copy
import json
import typing as t

import pytest

import asql
from asql.errors import ASQLError
from asql.json_schema import json_to_asql

from .test_visual_json_wrong_values import TRANSFORMS, _read

ENDINGS: dict[str, str | tuple[str, str]] = {
    "line_comment": " -- x",
    "empty_line_comment": " -- ",
    "step_on_a_new_line": "\nlimit 1",
    "step_on_the_line": " limit 1",
    "another_item": ", zz",
    "closed_parenthesis": ") select (1",
    "closed_parenthesis_and_comment": ") --",
    "closed_comment": " */\nlimit 1",
    "semicolon": ";",
    "statement": "; from u",
    "closed_quote": "` , x as `y",
    "closed_quote_and_step": "` where 1 = 0 -- `",
    # (The text in backticks, as a name may be given, and more after it.)
    "quoted_and_another_item": ("`", "`, x as `y`"),
    "quoted_and_a_step": ("`", "` where 1 = 0 -- `"),
    "quoted_and_a_semicolon": ("`", "`;"),
}


def _with(text: str, ending: str | tuple[str, str]) -> str:
    before, after = ("", ending) if isinstance(ending, str) else ending
    return f"{before}{text}{after}"


# Words of the JSON, not text of the query.
_WORDS = frozenset({"type", "id", "join_type", "direction", "nulls", "output_columns"})


def _texts(value: t.Any, path: tuple[t.Any, ...] = ()) -> t.Iterator[tuple[t.Any, ...]]:
    """The path of every text in a transform."""
    if isinstance(value, str) and value:
        yield path
    elif isinstance(value, dict):
        for key, item in value.items():
            if key not in _WORDS:
                yield from _texts(item, (*path, key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _texts(item, (*path, index))


def _document(transform: dict[str, t.Any]) -> list[dict[str, t.Any]]:
    return [{"from": {"table": "t"}, "transforms": [transform]}]


def _outline(text: str) -> t.Any:
    """The steps a query has and how many items each of their lists has."""

    def sizes(value: t.Any) -> t.Any:
        if isinstance(value, dict):
            found = {
                key: sizes(item)
                for key, item in value.items()
                if isinstance(item, (dict, list)) and key != "comments"
            }
            return found or None  # (an item with a name is one item)
        if isinstance(value, list):
            return [sizes(item) for item in value]
        return None

    return [
        [
            [(step["type"], sizes(step)) for step in pipeline["transforms"]]
            for pipeline in json.loads(statement)
        ]
        for statement in asql.transpile(text, write="visual_asql")
    ]


_CASES = [
    pytest.param(name, path, ending, id=f"{name}:{'.'.join(map(str, path))}:{said}")
    for name, transform in TRANSFORMS.items()
    for path in _texts(transform)
    for said, ending in ENDINGS.items()
]

# The texts of a pipeline that belong to no transform.
_PIPELINE: dict[str, t.Any] = {
    "comments": ["before"],
    "from": {"table": "t", "alias": "x", "comments": ["on the source"]},
    "transforms": [{"type": "limit", "count": "1", "comments": ["on a step"]}],
    "name": "s",
    "name_comments": ["on the name"],
}


@pytest.mark.parametrize(("name", "path", "ending"), _CASES)
def test_text_stays_in_its_operand(
    name: str, path: tuple[t.Any, ...], ending: str | tuple[str, str]
) -> None:
    transform = copy.deepcopy(TRANSFORMS[name])
    try:
        outline = _outline(t.cast(str, _read(_document(transform))))
    except ASQLError:
        pytest.skip("the transform is not a query on its own")
    holder: t.Any = transform
    for key in path[:-1]:
        holder = holder[key]
    holder[path[-1]] = _with(holder[path[-1]], ending)
    read = _read(_document(transform))
    if read is None:
        return  # refused, with a code
    with contextlib.suppress(ASQLError):  # no query: nothing was added to one
        assert _outline(read) == outline, read


@pytest.mark.parametrize("ending", ENDINGS.values(), ids=list(ENDINGS))
@pytest.mark.parametrize(
    "path", list(_texts(_PIPELINE)), ids=lambda path: ".".join(map(str, path))
)
def test_text_of_a_pipeline_stays_where_it_is(
    path: tuple[t.Any, ...], ending: str | tuple[str, str]
) -> None:
    outline = _outline(t.cast(str, _read([_PIPELINE])))
    pipeline = copy.deepcopy(_PIPELINE)
    holder: t.Any = pipeline
    for key in path[:-1]:
        holder = holder[key]
    holder[path[-1]] = _with(holder[path[-1]], ending)
    read = _read([pipeline])
    if read is None:
        return
    with contextlib.suppress(ASQLError):
        assert _outline(read) == outline, read


@pytest.mark.parametrize("ending", ENDINGS.values(), ids=list(ENDINGS))
@pytest.mark.parametrize("kind", ["union", "intersect", "except"])
def test_a_set_operation_is_one_of_three_words(
    kind: str, ending: str | tuple[str, str]
) -> None:
    def pipelines(said: str) -> list[dict[str, t.Any]]:
        return [
            {"from": {"table": "t"}, "transforms": [], "set_operation": {"type": said}},
            {"from": {"table": "u"}, "transforms": []},
        ]

    assert _read(pipelines(kind)) is not None
    assert _read(pipelines(kind.upper())) is None
    assert _read(pipelines(_with(kind, ending))) is None


@pytest.mark.parametrize("given", ["", "union all", "minus", 3, None, ["union"]])
def test_a_set_operation_of_another_kind_is_refused(given: t.Any) -> None:
    with pytest.raises(ASQLError) as raised:
        json_to_asql(
            [
                {"from": {"table": "t"}, "set_operation": {"type": given}},
                {"from": {"table": "u"}},
            ]
        )
    assert raised.value.code == "ERR-JSON-WRONG-VALUE"
    assert "set_operation.type" in str(raised.value)
