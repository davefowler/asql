"""Every way a step can be declared either works everywhere or is refused.

A step is `shape=`, or `parse=` with `print=` (operands in a record), or
`parse=` alone (written as the text it was read from), or its keyword and
nothing else. `recognise=` and `slot=` go together and need a step that is
printed from its operands; so does `json=` for a step with a `parse`. Any
other combination is refused when the step is registered, with what to add.

Generated: every combination of the six arguments × what the step's hooks
return. A cell that registers compiles, and is written back as ASQL, through
the JSON and from SQL without losing the clause; or it is refused with a
plugin's coded error. Never another exception.
"""

from __future__ import annotations

import itertools
import json
import typing as t

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql import ASQL, Operands, Plugin
from asql.errors import ASQLError
from asql.json_schema import json_to_asql

ARGUMENTS = ("shape", "parse", "print", "recognise", "slot", "json")
RETURNS: dict[str, t.Callable[[exp.Expr], t.Any]] = {
    "record": lambda n: Operands(n=n),
    "expression": lambda n: n,
    "tuple": lambda n: (n,),
    "true": lambda n: True,
    "none": lambda n: None,
}
# What a plugin's mistake is reported as.
PLUGIN_CODES = {
    "ERR-PLUGIN-HOOK-RESULT",
    "ERR-PLUGIN-HOOK-RAISED",
    "ERR-STEP-PRINT-HOOK",
}
WANT = sqlglot.parse_one("SELECT * FROM t LIMIT 3", read="duckdb")


def _number(operands: t.Any) -> exp.Expr:
    for found in (getattr(operands, "n", None), operands):
        if isinstance(found, tuple):
            found = found[0]
        if isinstance(found, exp.Expression):
            return found
    return exp.Literal.number(3)


def _plugin(given: frozenset[str], returns: str) -> Plugin:
    """A plugin with the step `cap 3` (`limit 3`), declared with `given`."""
    wrap = RETURNS[returns]
    plugin = Plugin("capped")
    arguments: dict[str, t.Any] = {
        "shape": "<n:number>",
        "parse": lambda p: wrap(p._parse_number()),
        "print": lambda o, w: f"cap {w.sql(o.n)}",
        "recognise": lambda stage, node: wrap(node.expression),
        "slot": "limit",
        "json": "capped",
    }

    def cap(lowering: t.Any, query: exp.Select, operands: t.Any = None) -> exp.Select:
        return query.limit(_number(operands), copy=False)

    plugin.step("cap", writes=("limit",), **{name: arguments[name] for name in given})(
        cap
    )
    return plugin


def _cells() -> t.Iterator[t.Any]:
    for size in range(len(ARGUMENTS) + 1):
        for given in itertools.combinations(ARGUMENTS, size):
            for returns in RETURNS:
                yield pytest.param(
                    frozenset(given),
                    returns,
                    id=f"{'+'.join(given) or 'keyword'}:{returns}",
                )


def _same(sql: list[str]) -> None:
    assert [sqlglot.parse_one(text, read="duckdb") for text in sql] == [WANT], sql


def _registered(given: frozenset[str], returns: str) -> type[ASQL] | None:
    """The dialect with the step; None when the declaration is refused,
    by the step's name."""
    refused: ValueError | None = None
    try:
        return ASQL.with_plugins([_plugin(given, returns)])
    except ValueError as error:
        refused = error
    assert "'cap'" in str(refused), refused
    return None


def _refusal(run: t.Callable[[], None]) -> str | None:
    """The code `run` is refused with (never another exception)."""
    try:
        run()
    except ASQLError as refused:
        return refused.code or type(refused).__name__
    return None


@pytest.mark.parametrize(("given", "returns"), list(_cells()))
def test_a_declaration_works_everywhere_or_is_refused(
    given: frozenset[str], returns: str
) -> None:
    dialect = _registered(given, returns)
    if dialect is None:
        return
    query = "from t cap 3" if given & {"shape", "parse"} else "from t cap"
    registry = dialect.REGISTRY

    def compiled(text: str) -> list[str]:
        return asql.transpile(text, read=dialect(), write="duckdb")

    routes: dict[str, t.Callable[[], str]] = {
        "asql": lambda: query,
        "asql as asql": lambda: asql.transpile(query, read=dialect(), write=dialect())[
            0
        ],
        "asql as json": lambda: json_to_asql(
            json.loads(asql.transpile(query, read=dialect(), write="visual_asql")[0]),
            registry,
        ),
        "sql as asql": lambda: asql.transpile(
            "SELECT * FROM t LIMIT 3", read="duckdb", write=dialect()
        )[0],
    }
    for route, written in routes.items():
        code = _refusal(lambda written=written: _same(compiled(written())))
        assert code is None or code in PLUGIN_CODES, (route, code)


KINDS = [
    {"shape"},
    {"shape", "json"},
    {"shape", "recognise", "slot"},
    {"parse", "print"},
    {"parse", "print", "recognise", "slot", "json"},
    {"parse"},
    set(),
    {"json"},
]


@pytest.mark.parametrize("given", KINDS, ids=lambda given: "+".join(sorted(given)))
def test_the_kinds_of_step_register_and_lose_nothing(given: set[str]) -> None:
    """With hooks that return what they should, no route refuses."""
    plugin = _plugin(frozenset(given), "record")
    dialect = ASQL.with_plugins([plugin])
    query = "from t cap 3" if given & {"shape", "parse"} else "from t cap"
    (text,) = asql.transpile(query, read=dialect(), write=dialect())
    assert "cap" in text
    (js,) = asql.transpile(query, read=dialect(), write="visual_asql")
    back = json_to_asql(json.loads(js), dialect.REGISTRY)
    (from_sql,) = asql.transpile(
        "SELECT * FROM t LIMIT 3", read="duckdb", write=dialect()
    )
    assert ("cap 3" in from_sql) is ("recognise" in given)
    for written in (query, text, back, from_sql):
        _same(asql.transpile(written, read=dialect(), write="duckdb"))


REFUSED = {
    "shape+parse": "one of the two",
    "shape+print": "`shape` prints the step",
    "print": "give `parse`",
    "parse+recognise+slot": "give `print`",
    "recognise+slot": "give `shape`",
    "shape+recognise": "give `slot`",
    "shape+slot": "give `recognise`",
    "parse+json": "give `print`",
}


@pytest.mark.parametrize(("given", "says"), REFUSED.items())
def test_a_combination_that_is_no_kind_says_what_to_add(given: str, says: str) -> None:
    with pytest.raises(ValueError, match=says):
        _plugin(frozenset(given.split("+")), "record")


# What a `print` may give that is not text of the step.
NOT_TEXT: dict[str, t.Any] = {
    "a number": 5,
    "a list of numbers": [5],
    "true": True,
    "a node": exp.Literal.number(3),
    "bytes": b"cap 3",
}


@pytest.mark.parametrize("returned", sorted(NOT_TEXT))
@pytest.mark.parametrize("write", ["asql", "visual_asql"])
def test_a_print_that_returns_no_text_is_told_to_return_a_str(
    returned: str, write: str
) -> None:
    plugin = Plugin("capped")

    @plugin.step(
        "cap",
        writes=("limit",),
        parse=lambda p: Operands(n=p._parse_number()),
        print=lambda o, w: NOT_TEXT[returned],
    )
    def cap(lowering: t.Any, query: exp.Select, operands: t.Any) -> exp.Select:
        return query.limit(operands.n, copy=False)

    def there_and_back() -> None:
        (written,) = asql.transpile("from t cap 3", write=write, plugins=[plugin])
        json_to_asql(json.loads(written), ASQL.with_plugins([plugin]).REGISTRY)

    with pytest.raises(ASQLError) as raised:
        there_and_back()
    assert raised.value.code == "ERR-STEP-PRINT-HOOK"
    assert "return a str" in str(raised.value)


@pytest.mark.parametrize(
    ("shape", "field", "given"),
    [
        ("<n:number>", "n", ["3"]),
        ("<n:number>", "n", [["3"]]),
        ("<keys:columns>", "keys", "a"),
    ],
)
def test_a_list_where_a_shape_takes_one_value_is_the_jsons_mistake(
    shape: str, field: str, given: t.Any
) -> None:
    plugin = Plugin("capped")

    @plugin.step("cap", writes=("limit",), shape=shape)
    def cap(lowering: t.Any, query: exp.Select, operands: t.Any) -> exp.Select:
        return query.limit(3, copy=False)

    registry = ASQL.with_plugins([plugin]).REGISTRY
    transform = {"type": "cap", field: given}
    with pytest.raises(ASQLError) as raised:
        json_to_asql([{"from": {"table": "t"}, "transforms": [transform]}], registry)
    assert raised.value.code == "ERR-JSON-WRONG-VALUE"
    assert f"transforms[0].{field}" in str(raised.value)
