"""A query nested deeper than the Python stack is an ASQL error.

sqlglot parses and prints on the Python stack, so a deep enough tree ends in
RecursionError. Every public way in reports it as `ASQLCompilationError`
saying what to do (PR #34 re-review): `asql.transpile`, parsing with the
dialect, printing ASQL (normalize, SQL → ASQL), the visual JSON both ways,
and each playground endpoint.
"""

from __future__ import annotations

import json
import typing as t

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.core import Plugin
from asql.dialect import ASQL
from asql.errors import ASQLCompilationError
from asql.json_schema import json_to_asql

from .conftest import call, compile_, same_sql

SAYS = "nested too deeply"

# A tree 1,000 levels deep that the parser builds in a loop, so it is the
# passes and the printers that run out of stack; and two the parser runs out on.
CHAIN = "from users select " + " + ".join(["id"] * 1000) + " as y"
PARENS = "(" * 3000
NESTED = "from users select " + "(" * 400 + "id" + ")" * 400 + " as y"
SQL_NESTED = "SELECT " + "(" * 400 + "id" + ")" * 400 + " AS y FROM users"


def _built(levels: int = 3000) -> exp.Expr:
    """A select no parser could have read: a column under `levels` parentheses."""
    node: exp.Expr = exp.column("id")
    for _ in range(levels):
        node = exp.Paren(this=node)
    return exp.select(exp.alias_(node, "y")).from_("users")


def _parse_and_print(query: str) -> list[str]:
    statements = sqlglot.parse(query, read=ASQL())
    return [s.sql(dialect=ASQL()) for s in statements if s is not None]


@pytest.mark.parametrize("query", [CHAIN, PARENS, NESTED], ids=["chain", "(", "nested"])
class TestTheLibrary:
    def test_transpile(self, query: str) -> None:
        with pytest.raises(ASQLCompilationError, match=SAYS):
            asql.transpile(query)

    def test_parse(self, query: str) -> None:
        # The chain parses; whatever prints it must then say so.
        with pytest.raises(ASQLCompilationError, match=SAYS):
            _parse_and_print(query)

    def test_visual_json(self, query: str) -> None:
        with pytest.raises(ASQLCompilationError, match=SAYS):
            sqlglot.transpile(query, read="asql", write="visual_asql")


# SQL -> ASQL: another dialect's parser gives up long before the ASQL printers
# would (the playground answers for it, below), so the printers get a tree
# built by hand.
@pytest.mark.parametrize("write", ["asql", "visual_asql"])
def test_printing_a_tree(write: str) -> None:
    with pytest.raises(ASQLCompilationError, match=SAYS):
        _built().sql(dialect=write)


def _deep_json(levels: int = 900) -> dict[str, t.Any]:
    # Under what the JSON parser itself accepts, over what the printer can walk.
    expression: dict[str, t.Any] = {"type": "column", "name": "id"}
    for _ in range(levels):
        expression = {"type": "paren", "expression": expression}
    return {
        "from": {"table": "users"},
        "transforms": [{"type": "where", "condition": expression}],
    }


def test_json_to_asql() -> None:
    with pytest.raises(ASQLCompilationError, match=SAYS):
        json_to_asql([_deep_json(3000)])


@pytest.mark.parametrize("read", ["duckdb", "postgres"])
@pytest.mark.parametrize("write", ["postgres", "asql"])
def test_sql_read_with_another_dialect(read: str, write: str) -> None:
    # sqlglot's own parser runs out of stack and says so as a ParseError.
    with pytest.raises(ASQLCompilationError, match=SAYS) as raised:
        asql.transpile(SQL_NESTED, read=read, write=write)
    assert raised.value.diagnostic is not None
    assert raised.value.diagnostic.code == "ERR-NESTED-TOO-DEEPLY"


def test_an_endpoint_keeps_its_label() -> None:
    """`/api/reverse-compile` says "Parse Error" for what its parser could
    not read, a query nested too deeply included."""
    for sql in (SQL_NESTED, "SELECT ("):
        _, answer = call("POST", "/api/reverse-compile", {"sql": sql})
        assert answer["error"].startswith("Parse Error: "), answer
    _, answer = call("POST", "/api/reverse-compile", {"sql": SQL_NESTED})
    assert answer["diagnostic"]["code"] == "ERR-NESTED-TOO-DEEPLY"
    _, answer = call("POST", "/api/visual/parse-sql", {"sql": SQL_NESTED})
    assert answer["error"].startswith("SQL Parse error: "), answer
    assert answer["success"] is False


def test_the_message_says_what_to_do() -> None:
    with pytest.raises(ASQLCompilationError, match=r"earlier step \(`extend"):
        asql.transpile(CHAIN)


def test_an_ordinary_depth_is_fine() -> None:
    query = "from users select " + " + ".join(["id"] * 40) + " as y"
    assert asql.transpile(query)[0].count("id") == 40
    (text,) = sqlglot.transpile(query, read="asql", write="visual_asql")
    assert asql.transpile(json_to_asql(json.loads(text))) == asql.transpile(query)


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/compile", {"asql": CHAIN, "dialect": "duckdb"}),
        ("/api/compile", {"asql": PARENS, "dialect": "duckdb"}),
        ("/api/normalize", {"asql": CHAIN}),
        ("/api/normalize", {"asql": NESTED}),
        ("/api/visual/parse", {"asql": CHAIN}),
        ("/api/visual/parse", {"asql": NESTED}),
        ("/api/reverse-compile", {"sql": SQL_NESTED, "source_dialect": "duckdb"}),
        ("/api/reverse-compile", {"sql": "SELECT " + "(" * 3000}),
        ("/api/visual/parse-sql", {"sql": SQL_NESTED, "dialect": "duckdb"}),
        ("/api/visual/parse-sql", {"sql": "SELECT " + "(" * 3000}),
        ("/api/visual/transpile", {"query": [_deep_json()]}),
    ],
)
def test_playground_endpoints_answer_with_the_error(path: str, body: t.Any) -> None:
    status, answer = call("POST", path, body)
    assert status == 200, answer
    assert SAYS in answer["error"]


# How deep a query may nest today, as numbers --------------------------------
#
# The deepest of each shape that compiles with Python's default recursion
# limit (1000), measured from an empty stack: the smallest seen on Python
# 3.11 to 3.14, with and without coverage tracing. The count is not exact
# everywhere: a frame or two at the bottom of the stack belong to the
# interpreter and to whatever traces it (under coverage on Python 3.11 one
# `and` term fewer compiles). So the tests hold a band: `floor` of the
# number must compile, and `REFUSED_AT` times it must be the coded refusal.
#
# They are low (plain sqlglot reads 41 parentheses and 39 calls), and each
# parser layer added to an expression level lowers them: a change that costs
# a shape a tenth of its depth fails here. One that raises a limit should
# raise its number.
REFUSED_AT = 2


def floor(measured: int) -> int:
    """`measured` less 3%, and at least one level."""
    return measured - max(1, measured * 3 // 100)


DEEPEST: dict[str, tuple[int, t.Callable[[int], str]]] = {
    "parentheses": (27, lambda n: "from t select " + "(" * n + "a" + ")" * n + " as y"),
    "calls": (25, lambda n: "from t select " + "upper(" * n + "a" + ")" * n + " as y"),
    "where steps": (163, lambda n: "from t" + " where a > 1" * n),
    "subqueries": (88, lambda n: "from (" * n + "from t" + ")" * n),
    "and terms": (978, lambda n: "from t where " + " and ".join(["a > 1"] * n)),
    "nested when": (
        14,
        lambda n: "from t select " + "when a then (" * n + "1" + ")" * n + " as y",
    ),
}


def _from_an_empty_stack(query: str) -> str | ASQLCompilationError:
    """Compile on a thread of its own: the depth left does not depend on how
    deep the test runner happens to be."""
    import sys
    import threading

    outcome: list[str | ASQLCompilationError] = []

    def body() -> None:
        try:
            outcome.append(asql.transpile(query)[0])
        except ASQLCompilationError as refused:
            outcome.append(refused)

    limit = sys.getrecursionlimit()
    sys.setrecursionlimit(1000)
    # Room for 1000 frames of any size: the limit, not the C stack, ends it.
    threading.stack_size(256 * 1024 * 1024)
    try:
        thread = threading.Thread(target=body)
        thread.start()
        thread.join()
    finally:
        threading.stack_size(0)
        sys.setrecursionlimit(limit)
    return outcome[0]


@pytest.mark.parametrize("shape", DEEPEST)
def test_the_depth_that_compiles_today(shape: str) -> None:
    measured, query = DEEPEST[shape]
    depth = floor(measured)
    assert isinstance(_from_an_empty_stack(query(depth)), str), (
        f"{depth} {shape} compiled before ({measured} at most); fewer do now"
    )


@pytest.mark.parametrize("shape", DEEPEST)
def test_well_past_the_depth_is_the_coded_refusal(shape: str) -> None:
    # A change that makes room for twice the depth fails here until the
    # number is raised.
    measured, query = DEEPEST[shape]
    refused = _from_an_empty_stack(query(measured * REFUSED_AT))
    assert isinstance(refused, ASQLCompilationError), f"{measured * REFUSED_AT} {shape}"
    assert refused.code == "ERR-NESTED-TOO-DEEPLY"


def test_the_floor_is_within_a_tenth_of_each_number() -> None:
    for measured, _ in DEEPEST.values():
        assert measured * 0.9 < floor(measured) < measured


class TestANestedCallIsParsedOnce:
    """The comparison level parsed its left operand, then rewound and had
    sqlglot parse it again: every level of nesting doubled the work, and a
    function sixteen calls deep was built 65,000 times (25 s)."""

    def test_each_call_is_built_once(self):
        built = []
        plugin = Plugin("counting")

        @plugin.function
        def wrapped(value):
            built.append(1)
            return sqlglot.exp.Upper(this=value)

        depth = 12
        query = "from t select " + "wrapped(" * depth + "a" + ")" * depth + " as y"
        sql = compile_(query, plugins=[plugin])
        assert sql.count("UPPER(") == depth
        assert len(built) == depth

    def test_word_operators_and_comparisons_still_parse(self):
        assert same_sql(
            compile_(
                "from t where upper(lower(name)) contains 'x' "
                "and len(trim(name)) >= 2 and not (a = b)"
            ),
            "SELECT * FROM t WHERE UPPER(LOWER(name)) LIKE '%x%' "
            "AND LENGTH(TRIM(name)) >= 2 AND NOT (a = b)",
        )
