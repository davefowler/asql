"""Every stdlib registration documents itself: one line and one example.

The generated skill and reference pages are built from these, so an empty
`doc` or an example that no longer compiles is a test failure here.
"""

from __future__ import annotations

import re

import duckdb
import pytest
import sqlglot

import asql
from asql import skills
from asql.core import Plugin, Registry
from asql.playground.schema import PLAYGROUND_SCHEMA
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


# The playground writes an array type as ARRAY<T>; DuckDB as T[].
_ARRAY = re.compile(r"ARRAY<(.+)>")
_DUCKDB_ARRAY = r"\1[]"


@pytest.fixture(scope="module")
def con() -> duckdb.DuckDBPyConnection:
    """DuckDB with the playground's tables, empty: an example names real
    tables and columns, so it can be run and not only compiled."""
    con = duckdb.connect()
    for table, columns in PLAYGROUND_SCHEMA.items():
        cols = ", ".join(
            f'"{name}" {_ARRAY.sub(_DUCKDB_ARRAY, dtype)}'
            for name, dtype in columns.items()
        )
        con.sql(f'CREATE TABLE "{table}" ({cols})')
    return con


@pytest.mark.parametrize("registered", DOCUMENTED)
def test_example_runs_on_duckdb(registered, con):
    assert registered.example.strip(), "add example= to the registration"
    (sql,) = asql.compile(registered.example, write="duckdb").sql
    con.sql(sql).fetchall()


def _written(registered) -> re.Pattern[str]:
    """How the example has to use the thing: a function as a call, a step or
    an operator as whole words."""
    if hasattr(registered, "names"):
        names = "|".join(re.escape(name) for name in registered.names)
        return re.compile(rf"(?<![\w.])({names})\s*\(", re.IGNORECASE)
    words = getattr(registered, "keyword", None) or registered.spelling
    spaced = r"\s+".join(re.escape(word) for word in words.split())
    return re.compile(rf"(?<![\w.]){spaced}(?!\w)", re.IGNORECASE)


@pytest.mark.parametrize("registered", DOCUMENTED)
def test_example_uses_what_it_documents(registered):
    assert _written(registered).search(registered.example)


@pytest.mark.parametrize("registered", DOCUMENTED)
def test_example_compiles_to_sql_the_target_parses(registered):
    """On each main target the example compiles to SQL that target parses, or
    the generated pages say which target refuses it (`skills.target_notes`)."""
    refused = skills.target_notes(registered.example)
    for target in skills.TARGETS:
        if target in refused:
            continue
        (sql,) = asql.compile(registered.example, write=target).sql
        assert sqlglot.parse_one(sql, read=target) is not None


def test_examples_that_a_target_refuses_are_the_known_ones():
    """A new entry here is a decision: the generated pages will print it."""
    refused = {
        getattr(r, "keyword", None) or getattr(r, "name", None) or r.spelling: notes
        for r in [*FUNCTIONS, *STEPS, *OPERATORS]
        if (notes := skills.target_notes(r.example))
    }
    star = {"postgres": "ERR-TARGET-STAR-NEEDS-SCHEMA"}
    nulls = {"postgres": "ERR-TARGET-NO-FILL"}
    assert refused == {
        # `*` beside the row number PostgreSQL filters on, with no schema
        "PER": star,
        "DEDUPLICATE": star,
        "FILL_FORWARD": nulls,
        "FILL_BACKWARD": nulls,
        "PIVOT": {"postgres": "ERR-TARGET-NO-PIVOT"},
        "UNPIVOT": {"postgres": "ERR-TARGET-UNSUPPORTED"},
        "EXCEPT": star,
        "RENAME": star,
        "REPLACE": star,
    }


@pytest.mark.parametrize("name", ["minimum", "maximum", "total", "average"])
def test_second_names_work_as_a_call_and_as_a_word(name, con):
    of = REGISTRY.functions[name.upper()].alias_of
    assert of is not None
    for form in (f"{name}(amount)", f"{name} amount", f"{name}_amount"):
        (sql,) = asql.compile(f"from orders group by region ({form} as x)").sql
        assert f"{of}(amount)" in sql
        con.sql(sql).fetchall()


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

    @mine.step(
        "top",
        parse=lambda p: p._parse_number(),
        writes=("limit",),
        example="from t top 5",
    )
    def top(lowering, query, n):
        """The first rows."""
        return query.limit(n, copy=False)

    described = REGISTRY.extended([mine]).describe()
    functions = {f["name"]: f for f in described["functions"]}
    assert functions["safe_divide"]["example"] == "from t select safe_divide(a, b)"
    assert functions["double"] == {
        "name": "double",
        "aliases": [],
        "natural": False,
        "spoken": False,
        "call": True,
        "aggregate": False,
        "doc": "Twice the value.",
        "example": "from t select double(a)",
        "category": "",
        "label": "",
        "args": ["x"],
        "returns": "",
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


def _documented_plugin() -> Plugin:
    from sqlglot import exp

    plugin = Plugin("documented")

    @plugin.syntax("_parse_unary", example="from t select total 50% as half")
    def percent(p, parse_next):
        """`N%` after a number: `50%` is 0.5."""
        this = parse_next()
        if this is not None and p._match_text_seq("PERCENT"):
            return exp.Div(this=this, expression=exp.Literal.number(100))
        return this

    @plugin.syntax("_parse_bracket", doc="", example="")
    def undocumented(p, parse_next, *args, **kwargs):
        return parse_next(*args, **kwargs)

    @plugin.spelling(exp.Abs, example="from t select absolute delta")
    def absolute(node, gen):
        """`ABS(x)` is printed `absolute x`."""
        return f"absolute {gen.sql(node, 'this')}"

    plugin.setting(
        "fiscal_year_start",
        1,
        doc="The month the fiscal year starts in, 1 to 12.",
        example="SET fiscal_year_start = 7",
    )
    plugin.setting("quiet", False)
    return plugin


class TestSyntaxSpellingsAndSettingsAreDocumented:
    def test_the_registrations_keep_them(self):
        plugin = _documented_plugin()
        layer = plugin.syntax_layers[0]
        assert layer.doc == "`N%` after a number: `50%` is 0.5."
        assert layer.example == "from t select total 50% as half"
        spelling = plugin.spellings[0]
        assert spelling.doc == "`ABS(x)` is printed `absolute x`."
        assert spelling.example == "from t select absolute delta"
        setting = plugin.settings[0]
        assert setting.description == "The month the fiscal year starts in, 1 to 12."
        assert setting.example == "SET fiscal_year_start = 7"

    def test_describe_lists_them(self):
        described = Registry([_documented_plugin()]).describe()
        assert described["syntax"] == [
            {
                "method": "_parse_unary",
                "doc": "`N%` after a number: `50%` is 0.5.",
                "example": "from t select total 50% as half",
            },
            {"method": "_parse_bracket", "doc": "", "example": ""},
        ]
        assert described["spellings"] == [
            {
                "node": "Abs",
                "doc": "`ABS(x)` is printed `absolute x`.",
                "example": "from t select absolute delta",
            }
        ]
        assert described["settings"]["fiscal_year_start"] == {
            "default": 1,
            "choices": [],
            "group": "compile",
            "doc": "The month the fiscal year starts in, 1 to 12.",
            "example": "SET fiscal_year_start = 7",
        }

    def test_the_skill_page_shows_them(self):
        from asql import skills
        from asql.stdlib import REGISTRY

        page = skills.render("asql", REGISTRY.extended([_documented_plugin()]))
        added = page.split("## From the plugins loaded here")[1].split("\n## ")[0]
        assert "`N%` after a number: `50%` is 0.5." in added
        assert "`from t select total 50% as half`" in added
        assert "`ABS(x)` is printed `absolute x`." in added
        assert "`from t select absolute delta`" in added
        assert "| `fiscal_year_start` | `1` |" in added
        assert "The month the fiscal year starts in, 1 to 12." in added
        assert "`SET fiscal_year_start = 7`" in added
        # A setting with nothing said about it is still a setting to know of.
        assert "| `quiet` | `false` |" in added
        # A layer with nothing said about it has nothing to show.
        assert "_parse_bracket" not in added

    def test_the_command_shows_them(self, tmp_path, capsys, monkeypatch):
        from asql.cli import main

        monkeypatch.syspath_prepend(tmp_path)
        module = tmp_path / "documented_settings_plugin.py"
        module.write_text(
            "from asql import Plugin\n"
            "plugin = Plugin('documented')\n"
            "plugin.setting('fiscal_year_start', 1, doc='The first month.',\n"
            "               example='SET fiscal_year_start = 7')\n"
        )
        named = "documented_settings_plugin:plugin"
        assert main(["skill", "--no-config", "--plugin", named]) == 0
        out = capsys.readouterr().out
        assert "The first month." in out
        assert "`SET fiscal_year_start = 7`" in out
