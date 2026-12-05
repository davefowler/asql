"""The function and operator tables of the reference pages come from the
registry: the page holds a marker, `docs/macros.py` fills it in."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from asql import skills
from asql.core import Plugin
from asql.stdlib import REGISTRY

DOCS = Path(__file__).resolve().parents[1] / "docs"


def _macros():
    spec = importlib.util.spec_from_file_location(
        "asql_docs_macros", DOCS / "macros.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _expanded(page: str) -> str:
    return _macros().expand_markers((DOCS / "reference" / page).read_text())


def test_functions_page_lists_every_function_from_the_registry():
    source = (DOCS / "reference" / "functions.md").read_text()
    assert "<!-- asql:functions -->" in source
    assert "| `week_sunday` |" not in source, "the table is generated, not written"
    page = _expanded("functions.md")
    assert "asql:functions" not in page
    for function in REGISTRY.describe()["functions"]:
        assert f"| `{function['name']}` |" in page
        assert function["doc"] in page
        assert f"`{function['example']}`" in page
    assert "## Aggregate Functions" in page, "the hand-written sections stay"


def test_operators_page_lists_every_word_operator_from_the_registry():
    source = (DOCS / "reference" / "operators.md").read_text()
    assert "<!-- asql:operators infix -->" in source
    assert "<!-- asql:operators prefix -->" in source
    assert "| `icontains" not in source, "the table is generated, not written"
    page = _expanded("operators.md")
    assert "asql:operators" not in page
    for operator in REGISTRY.operators:
        assert operator.doc in page
        assert f"`{operator.example}`" in page
    assert "## Comparison Operators" in page, "the hand-written sections stay"
    strings, dates = page.index("a contains b"), page.index("day of week a")
    assert strings < page.index("## Date Operators") < dates


def test_tables_by_kind():
    functions = skills.reference_table("functions")
    assert functions.startswith("| Function | Also written | What it does | Example |")
    assert "| `sum` | `total`, `sum x`, `sum_x` |" in functions
    infix = skills.reference_table("operators", "infix")
    assert "| `a starts with b` |" in infix
    assert "day of week" not in infix
    assert "| `where` |" in skills.reference_table("steps")


def test_tables_follow_the_registry_given():
    mine = Plugin("mine")
    mine.macro("net(a, b)", "a - b", doc="Net.", example="from t select net(a, b)")
    table = skills.reference_table("functions", registry=REGISTRY.extended([mine]))
    assert "| `net` |  | Net. | `from t select net(a, b)` |" in table


def test_unknown_table():
    with pytest.raises(skills.SkillError, match="no reference table"):
        skills.reference_table("settings")
