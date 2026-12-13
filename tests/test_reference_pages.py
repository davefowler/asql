"""The function and operator tables of the reference pages come from the
registry: the page holds a marker, `docs/macros.py` fills it in."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import duckdb
import pytest

import asql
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


def test_keywords_page_lists_every_step_from_the_registry():
    source = (DOCS / "reference" / "keywords.md").read_text()
    assert "<!-- asql:steps -->" in source
    page = _expanded("keywords.md")
    assert "asql:steps" not in page
    for step in REGISTRY.describe()["steps"]:
        assert f"| `{step['keyword']}` |" in page
        assert f"`{step['example']}`" in page
    assert "## Pipeline Keywords" in page, "the hand-written sections stay"


@pytest.mark.parametrize(
    "marker",
    [
        "<!-- asql:function -->",
        "<!-- asql:operators postfix -->",
        "<!-- asql:steps extra -->",
        "<!-- asql:functions infix -->",
        "<!-- asql:skill -->",
        "<!-- asql:skill nope -->",
        "<!-- asql:diagnostics errors -->",
        "<!--asql:functions-->",
    ],
)
def test_a_misspelt_marker_fails_the_build(marker):
    with pytest.raises(ValueError, match="asql:") as raised:
        _macros().expand_markers(f"# Page\n\n{marker}\n")
    assert marker in str(raised.value)
    assert "asql:functions" in str(raised.value), "the message lists the markers"


def test_a_marker_mentioned_in_code_is_left_alone():
    page = "Write `<!-- asql:function -->` on its own line.\n"
    assert _macros().expand_markers(page) == page


def test_every_docs_page_expands():
    for path in sorted(DOCS.rglob("*.md")):
        _macros().expand_markers(path.read_text())


def test_a_runnable_fence_the_build_would_skip_fails_it():
    macros = _macros()
    indented = "- item\n\n    ```asql-play\n    from users\n    ```\n"
    assert "from users" in macros.process_asql_blocks(indented, show_split_pane=False)
    assert "```asql-play" not in macros.process_asql_blocks(
        indented, show_split_pane=False
    )
    with pytest.raises(ValueError, match="asql-play"):
        macros.process_asql_blocks(
            '```asql-play title="x"\nfrom users\n```\n', show_split_pane=False
        )


@pytest.mark.parametrize("fence", ["~~~", "~~~~", "````", "`````"])
def test_a_runnable_fence_of_another_kind_fails_the_build(fence):
    with pytest.raises(ValueError, match="three backticks"):
        _macros().process_asql_blocks(
            f"{fence}asql-play\nfrom users\n{fence}\n", show_split_pane=False
        )


_MATCHES = re.compile(r'email matches "([^"]+)"')


@pytest.mark.parametrize(
    "doc", ["spec.md", "syntax/expressions.md", "reference/operators.md"]
)
def test_documented_regex_example_matches_what_it_says(doc):
    """`matches` takes a regular expression; the example on each page finds a
    gmail address when it is run."""
    patterns = _MATCHES.findall((DOCS / doc).read_text())
    assert patterns, f'{doc} has no `email matches "..."` example'
    con = duckdb.connect()
    con.sql("CREATE TABLE users (email VARCHAR)")
    con.sql("INSERT INTO users VALUES ('a@gmail.com'), ('b@gmailxcom.org')")
    for pattern in patterns:
        (sql,) = asql.compile(
            f'from users where email matches "{pattern}" select email'
        ).sql
        assert con.sql(sql).fetchall() == [("a@gmail.com",)], pattern


def test_integrating_page_shows_no_template_tags():
    assert "{% raw %}" not in (DOCS / "integrating.md").read_text()
