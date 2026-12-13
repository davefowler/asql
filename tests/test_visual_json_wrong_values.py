"""Visual JSON that holds a value of the wrong kind is refused with a code.

The JSON is written by hand and by programs as well as by the generator. A
number where a condition belongs, a list where a name does: reading it
raises an `ASQLError` that says what was found, in words. It does not crash
with an `AttributeError`, and it does not print the value the way Python
does (`& None on ...`, ``as `{'x': 1}` ``). And a value is never passed
over: what is not nothing (null, empty text, an empty list) is refused or
changes what is written, at any depth; a condition that is nothing is
refused, since a `where` with none would be dropped without a word.

Only a value is ever at fault this way. An exception a reader raises that
is not about a value (a bug in a plugin's `from_json`, or in a reader of
the language) leaves as itself.
"""

from __future__ import annotations

import copy
import json
import re
import typing as t

import pytest

import asql
from asql import ASQL, Plugin
from asql.errors import ASQLError
from asql.json_schema import json_to_asql

from .test_asql_output_keeps_meaning import _corpus_settings
from .test_visual_roundtrip import CASES

# Fields every transform carries that hold no part of the step.
_NOT_READ = frozenset({"type", "id", "output_columns"})
# A value of each JSON kind, put where the generator wrote something else.
WRONG: list[t.Any] = [None, 0, 5, True, "", [], [5], [None], {}, {"x": 1}, [{"x": 1}]]
# The values that say nothing is there.
NOTHING: list[t.Any] = [None, "", []]
# Fields that say something only for the editor: no reader looks at them.
_FOR_THE_EDITOR = frozenset({"type", "id", "output_columns", "_more_columns"})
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


Path = tuple[t.Any, ...]


def _places(value: t.Any, path: Path = ()) -> t.Iterator[Path]:
    """Every field and list item of `value`, at any depth."""
    if isinstance(value, dict):
        children: t.Iterable[tuple[t.Any, t.Any]] = value.items()
    elif isinstance(value, list):
        children = enumerate(value)
    else:
        return
    for key, child in children:
        if key in _FOR_THE_EDITOR:
            continue
        yield (*path, key)
        yield from _places(child, (*path, key))


def _with(transform: dict[str, t.Any], path: Path, value: t.Any) -> t.Any:
    changed = copy.deepcopy(transform)
    holder: t.Any = changed
    for key in path[:-1]:
        holder = holder[key]
    holder[path[-1]] = value
    return [{"name": None, "from": {"table": "t"}, "transforms": [changed]}]


def _stands_in(wrong: t.Any, text: str) -> bool:
    """A number that is written, where it is also what an absent field
    means (`offset 0`)."""
    if isinstance(wrong, bool) or not isinstance(wrong, int):
        return False
    return re.search(rf"(?<![\w.]){wrong}(?![\w.])", text) is not None


def _says_it_again(transform: dict[str, t.Any], path: Path) -> bool:
    """The `name` of a column entry whose expression is a star: the
    generator names the entry after the star, and a star takes no alias."""
    holder: t.Any = transform
    for key in path[:-1]:
        holder = holder[key]
    star = isinstance(holder, dict) and str(holder.get("expression", "")).endswith("*")
    return path[-1] == "name" and star


@pytest.mark.parametrize("name", list(TRANSFORMS))
def test_a_value_of_the_wrong_kind_is_refused_or_written(name: str) -> None:
    # Every field, the fields of list items and of nested expression nodes.
    transform = TRANSFORMS[name]
    for path in _places(transform):
        without = _read(_with(transform, path, None))
        for wrong in WRONG:
            text = _read(_with(transform, path, wrong))
            if text is None:
                continue
            assert not any(shown in text for shown in _REPRS), (path, wrong, text)
            if wrong not in NOTHING and not _says_it_again(transform, path):
                # Not passed over as if nothing were there.
                assert text != without or _stands_in(wrong, text), (path, wrong, text)


@pytest.mark.parametrize("kind", ["where", "having", "qualify"])
@pytest.mark.parametrize("nothing", [*NOTHING, {}, 0, False], ids=repr)
def test_a_condition_that_is_nothing_is_refused(kind: str, nothing: t.Any) -> None:
    transforms = [{"type": kind, "condition": nothing}, {"type": "limit", "count": 3}]
    with pytest.raises(ASQLError) as raised:
        json_to_asql([{"from": {"table": "t"}, "transforms": transforms}])
    assert raised.value.code == "ERR-JSON-WRONG-VALUE"
    assert "condition" in str(raised.value)


@pytest.mark.parametrize(
    ("transform", "written"),
    [
        ({"type": "select", "columns": [{"expression": 0, "name": "z"}]}, "0 as z"),
        ({"type": "replace", "columns": [{"name": "a", "expression": 0}]}, "a with 0"),
        ({"type": "limit", "count": 0}, "limit 0"),
        ({"type": "limit", "expression": 0}, "limit 0"),
    ],
)
def test_a_zero_is_written(transform: dict[str, t.Any], written: str) -> None:
    text = json_to_asql([{"from": {"table": "t"}, "transforms": [transform]}])
    assert written in text


@pytest.mark.parametrize("kind", ["unary_op", "null_check"])
def test_an_operator_that_is_null_is_refused(kind: str) -> None:
    condition = {"type": kind, "operator": None, "operand": "a"}
    transform = {"type": "where", "condition": condition}
    with pytest.raises(ASQLError) as raised:
        json_to_asql([{"from": {"table": "t"}, "transforms": [transform]}])
    assert raised.value.code == "ERR-JSON-WRONG-VALUE"
    assert "`[0].transforms[0].condition.operator`" in str(raised.value)


@pytest.mark.parametrize(
    ("transform", "path"),
    [
        ({"type": "where", "condition": 5}, "[0].transforms[0].condition"),
        (
            {"type": "select", "columns": ["a", {"expression": ["x"], "name": "z"}]},
            "[0].transforms[0].columns[1].expression",
        ),
        (
            {"type": "order_by", "expressions": [{"column": {"x": 1}}]},
            "[0].transforms[0].expressions[0].column",
        ),
        (
            {
                "type": "where",
                "condition": {
                    "type": "binary",
                    "op": "AND",
                    "left": "a > 1",
                    "right": {"type": "in", "operand": "b", "values": 5},
                },
            },
            "[0].transforms[0].condition.right.values",
        ),
    ],
)
def test_the_error_names_the_field(transform: dict[str, t.Any], path: str) -> None:
    with pytest.raises(ASQLError) as raised:
        json_to_asql([{"from": {"table": "t"}, "transforms": [transform]}])
    assert raised.value.code == "ERR-JSON-WRONG-VALUE"
    assert f"`{path}`" in str(raised.value)


@pytest.mark.parametrize(
    ("transform", "path"),
    [
        # `null` in more fields than the one that is refused.
        (
            {"type": "group_by", "aggregates": [{"function": "sum", "column": "a"}]},
            "dimensions",
        ),
        ({"type": "join", "table": None, "alias": None, "condition": None}, "table"),
        (
            {"type": "select", "columns": [{"name": None, "source": None}]},
            "columns[0].name",
        ),
        (
            {"type": "replace", "columns": [{"name": None, "expression": None}]},
            "columns[0].name",
        ),
        ({"type": "unpivot", "name": None, "value": None}, "columns"),
        # The same wrong text or number in two fields.
        ({"type": "limit", "count": "", "expression": ""}, "count"),
        ({"type": "explode", "column": [], "alias": []}, "column"),
        (
            {
                "type": "order_by",
                "expressions": [{"column": "a", "direction": 7, "nulls": 7}],
            },
            "expressions[0].nulls",
        ),
    ],
)
def test_the_field_is_named_by_where_it_is(
    transform: dict[str, t.Any], path: str
) -> None:
    with pytest.raises(ASQLError) as raised:
        json_to_asql([{"from": {"table": "t"}, "transforms": [transform]}])
    assert raised.value.code == "ERR-JSON-WRONG-VALUE"
    assert f"`[0].transforms[0].{path}`" in str(raised.value)


def test_comments_that_are_an_empty_list_add_nothing() -> None:
    transform = {"type": "limit", "count": 3, "comments": []}
    text = json_to_asql([{"from": {"table": "t"}, "transforms": [transform]}])
    assert text == "from t\n  limit 3"


class TestAReaderThatRaises:
    """An exception that is not about a value is a defect in the reader:
    it is not reported as the JSON being wrong, but as the hook's own
    (`ERR-PLUGIN-HOOK-RAISED`), with the exception as its cause."""

    @staticmethod
    def _bug(document: t.Any, registry: t.Any = None) -> ASQLError:
        with pytest.raises(ASQLError) as raised:
            json_to_asql(document, registry)
        assert raised.value.code == "ERR-PLUGIN-HOOK-RAISED"
        return raised.value

    @staticmethod
    def _registry(from_json: t.Any) -> t.Any:
        plugin = Plugin("bump")

        @plugin.step("bump", writes=("limit",), json="bump", from_json=from_json)
        def bump(lowering: t.Any, query: t.Any, operands: None) -> t.Any:
            return query.limit(1, copy=False)

        return ASQL.with_plugins([plugin]).REGISTRY

    DOCUMENT: t.ClassVar[list[dict[str, t.Any]]] = [
        {"from": {"table": "t"}, "transforms": [{"type": "bump"}]}
    ]

    def test_a_bug_in_a_plugins_reader_is_the_readers_own(self) -> None:
        registry = self._registry(lambda transform, r: "limit " + {}["oops"])  # type: ignore[index]
        error = self._bug(self.DOCUMENT, registry)
        assert isinstance(error.__cause__, KeyError)
        assert "`from_json` hook of the step `bump` of the plugin `bump`" in str(error)
        assert "oops" in str(error)

    @pytest.mark.parametrize("error", [AttributeError, TypeError, IndexError])
    def test_whatever_it_raises(self, error: type[Exception]) -> None:
        def from_json(transform: t.Any, r: t.Any) -> str:
            raise error("a bug in the hook")

        raised = self._bug(self.DOCUMENT, self._registry(from_json))
        assert isinstance(raised.__cause__, error)
        assert "a bug in the hook" in str(raised)

    def test_a_value_the_plugins_reader_checks_is_the_json_at_fault(self) -> None:
        registry = self._registry(
            lambda transform, r: f"limit {r.text(transform.get('n'))}"
        )
        with pytest.raises(ASQLError) as raised:
            json_to_asql(self.DOCUMENT, registry)
        assert raised.value.code == "ERR-JSON-WRONG-VALUE"
        assert "`[0].transforms[0].n`" in str(raised.value)

    def test_a_value_is_named_by_where_it_is_not_by_what_it_is(self) -> None:
        # Two fields hold the same empty text; the first is the one refused.
        def from_json(transform: t.Any, r: t.Any) -> str:
            first, second = transform.get("a"), transform.get("b")
            return f"limit {r.text(first, 'a number', needed=True)} {second}"

        document = [
            {"from": {"table": "t"}, "transforms": [{"type": "bump", "a": "", "b": ""}]}
        ]
        with pytest.raises(ASQLError) as raised:
            json_to_asql(document, self._registry(from_json))
        assert "`[0].transforms[0].a`" in str(raised.value)

    def test_a_bug_in_a_reader_of_the_language_surfaces_as_itself(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A fault in ASQL, not in a plugin: see tests/test_own_hook_faults.py.
        def broken(name: t.Any) -> str:
            return name.no_such_attribute  # type: ignore[no-any-return]

        monkeypatch.setattr("asql.json_schema._alias_sql", broken)
        transform = {"type": "explode", "column": "tags", "alias": "tag"}
        with pytest.raises(AttributeError, match="no_such_attribute"):
            json_to_asql([{"from": {"table": "t"}, "transforms": [transform]}])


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
