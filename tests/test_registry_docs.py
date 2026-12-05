"""Every stdlib registration documents itself: one line and one example.

The generated skill and reference pages are built from these, so an empty
`doc` or an example that no longer compiles is a test failure here.
"""

from __future__ import annotations

import pytest

import asql
from asql.core import Plugin
from asql.stdlib import REGISTRY

FUNCTIONS = sorted(
    {id(f): f for f in REGISTRY.functions.values()}.values(), key=lambda f: f.name
)
# Steps whose keyword starts with ASQL_ are symbol spellings (`&`, `*`) of a
# documented step.
STEPS = [s for s in REGISTRY.steps.values() if not s.keyword.startswith("ASQL_")]
OPERATORS = sorted(REGISTRY.operators, key=lambda op: op.spelling)

DOCUMENTED = [
    *(pytest.param(f, id=f"function-{f.name.lower()}") for f in FUNCTIONS),
    *(pytest.param(s, id=f"step-{s.keyword.lower()}") for s in STEPS),
    *(pytest.param(o, id=f"operator-{o.spelling}") for o in OPERATORS),
]


@pytest.mark.parametrize("registered", DOCUMENTED)
def test_has_a_one_line_doc(registered):
    assert registered.doc.strip(), "add doc= to the registration"
    assert "\n" not in registered.doc, "doc is one line"
    assert not registered.doc.startswith("Parse "), "say what it does in a query"


@pytest.mark.parametrize("registered", DOCUMENTED)
def test_example_compiles(registered):
    assert registered.example.strip(), "add example= to the registration"
    assert asql.compile(registered.example, write="duckdb").sql[0].strip()


@pytest.mark.parametrize("registered", DOCUMENTED)
def test_example_uses_what_it_documents(registered):
    words = getattr(registered, "names", None) or [
        getattr(registered, "keyword", None) or registered.spelling
    ]
    example = " ".join(registered.example.lower().split())
    assert any(word.lower() in example for word in words)


def test_plugin_registrations_take_an_example():
    mine = Plugin("mine")
    mine.macro(
        "safe_divide(a, b)",
        "a / nullif(b, 0)",
        example="from t select safe_divide(a, b)",
    )

    @mine.function(example="from t select double(a)")
    def double(x):
        """Twice the value."""
        return x * 2

    @mine.operator("roughly", example="from t where a roughly b")
    def about(left, right):
        """Within one of each other."""
        return left.eq(right)

    @mine.step("top", example="from t top 5")
    def top(p, query):
        """The first rows."""
        return query.limit(p._parse_number(), copy=False)

    described = REGISTRY.extended([mine]).describe()
    functions = {f["name"]: f for f in described["functions"]}
    assert functions["safe_divide"]["example"] == "from t select safe_divide(a, b)"
    assert functions["double"] == {
        "name": "double",
        "aliases": [],
        "natural": False,
        "spoken": False,
        "doc": "Twice the value.",
        "example": "from t select double(a)",
    }
    steps = {s["keyword"]: s for s in described["steps"]}
    assert steps["top"] == {
        "keyword": "top",
        "doc": "The first rows.",
        "example": "from t top 5",
    }
    operators = {o["spelling"]: o for o in described["operators"]["infix"]}
    assert operators["roughly"]["doc"] == "Within one of each other."
    assert operators["roughly"]["example"] == "from t where a roughly b"


def test_describe_carries_stdlib_docs_and_examples():
    described = REGISTRY.describe()
    steps = {s["keyword"]: s for s in described["steps"]}
    assert steps["where"]["doc"]
    assert steps["where"]["example"]
    assert not any(keyword.startswith("asql_") for keyword in steps)
    prefix = {o["spelling"]: o for o in described["operators"]["prefix"]}
    assert prefix["day of week"]["example"]
    assert all(f["doc"] and f["example"] for f in described["functions"])
