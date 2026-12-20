"""Errors and warnings as data: codes, fixes, and a channel for warnings.

`asql.compile()` returns the SQL with the warnings the compiler raised on the
way; an error that has a code carries its `Diagnostic` on the exception.
Codes are registered through the plugin registry, the standard library's and
a third party's alike.
"""

from __future__ import annotations

import pytest
from sqlglot import exp

import asql
from asql.core import DiagnosticDef, Plugin, Registry
from asql.core.diagnostics import Diagnostic
from asql.errors import ASQLCompilationError, ASQLError
from asql.schema import Column, Relationship, Schema, Table
from asql.stdlib import REGISTRY

from .diagnostic_cases import all_cases

_DATE_FILTER = "from orders where created_at >= 7 days ago"
_UNKNOWN_TYPE = "WARN-RELATIVE-DATE-TYPE-UNKNOWN"


def _typed(column_type: str) -> Schema:
    schema = Schema()
    schema.add_table(
        Table(
            name="orders",
            columns={"created_at": Column(name="created_at", type=column_type)},
        )
    )
    return schema


def _fanout_schema() -> Schema:
    schema = Schema()
    schema.add_table(
        Table(
            name="orders",
            columns={
                name: Column(name=name)
                for name in ("order_id", "customer_id", "shipping_cost")
            },
        )
    )
    schema.add_table(
        Table(
            name="order_items",
            columns={
                name: Column(name=name) for name in ("order_id", "item_id", "quantity")
            },
        )
    )
    schema.add_relationship(
        Relationship(
            from_table="order_items",
            from_column="order_id",
            to_table="orders",
            to_column="order_id",
            source="explicit",
        )
    )
    return schema


_JOIN = "from orders & order_items on orders.order_id = order_items.order_id "


def _codes(result: asql.CompileResult) -> list[str]:
    return [diagnostic.code for diagnostic in result.diagnostics]


# --- the result ---------------------------------------------------------------


def test_compile_returns_the_sql_transpile_returns() -> None:
    query = "from users where active; from orders select id"
    result = asql.compile(query, write="postgres")
    assert result.sql == asql.transpile(query, write="postgres")
    assert result.diagnostics == []


def test_a_warning_comes_back_with_the_sql() -> None:
    result = asql.compile(_DATE_FILTER, write="bigquery")
    assert result.sql == asql.transpile(_DATE_FILTER, write="bigquery")
    assert _codes(result) == [_UNKNOWN_TYPE]
    (warning,) = result.warnings
    assert warning.level == "warning"
    assert "created_at" in warning.message
    # The three ways out, so the reader does not have to look them up.
    for way_out in ("schema", "::date", "relative_date_type"):
        assert way_out in warning.fix
    assert warning.docs_url.endswith("reference/warnings.html#" + _UNKNOWN_TYPE.lower())


def test_a_warning_says_where() -> None:
    result = asql.compile(
        "from orders\nwhere created_at >= 7 days ago", write="bigquery"
    )
    (warning,) = result.warnings
    assert warning.span is not None
    assert (warning.span.line, warning.span.column) == (2, 7)


@pytest.mark.parametrize(
    "settings",
    [
        {"schema": _typed("date")},
        {"schema": _typed("timestamp")},
        {"relative_date_type": "date"},
    ],
    ids=["date column", "timestamp column", "relative_date_type"],
)
def test_no_warning_once_the_type_is_known(settings: dict[str, object]) -> None:
    assert asql.compile(_DATE_FILTER, write="bigquery", **settings).diagnostics == []


def test_no_warning_for_a_cast_column_or_another_target() -> None:
    cast = "from orders where created_at::date >= 7 days ago"
    assert asql.compile(cast, write="bigquery").diagnostics == []
    assert asql.compile(_DATE_FILTER, write="postgres").diagnostics == []


def test_a_warning_is_reported_once_per_place() -> None:
    query = "from orders where created_at >= 7 days ago and shipped_at >= 1 day ago"
    result = asql.compile(query, write="bigquery")
    assert _codes(result) == [_UNKNOWN_TYPE, _UNKNOWN_TYPE]
    assert {w.fields["column"] for w in result.warnings} == {"created_at", "shipped_at"}


# --- silencing ----------------------------------------------------------------


def test_a_warning_can_be_ignored_by_code() -> None:
    result = asql.compile(
        _DATE_FILTER, write="bigquery", ignore_diagnostics=_UNKNOWN_TYPE
    )
    assert result.diagnostics == []


def test_a_warning_can_be_ignored_inline() -> None:
    query = f"SET ignore_diagnostics = '{_UNKNOWN_TYPE}'; {_DATE_FILTER}"
    assert asql.compile(query, write="bigquery").diagnostics == []


def test_an_error_cannot_be_ignored() -> None:
    with pytest.raises(ValueError, match="ERR-FANOUT-UNPROTECTED.*error"):
        asql.compile("from t", ignore_diagnostics="ERR-FANOUT-UNPROTECTED")


def test_an_unknown_code_cannot_be_ignored() -> None:
    with pytest.raises(ValueError, match="WARN-NO-SUCH-THING"):
        asql.compile("from t", ignore_diagnostics="WARN-NO-SUCH-THING")


# --- the two fan-out diagnostics ------------------------------------------------


def test_count_star_beside_a_rewritten_join_is_a_warning() -> None:
    result = asql.compile(
        _JOIN + "group by orders.customer_id (sum(orders.shipping_cost) as s, # as n)",
        schema=_fanout_schema(),
    )
    assert _codes(result) == ["WARN-FANOUT-COUNT-STAR"]
    assert "COUNT(DISTINCT" in result.warnings[0].fix


def test_count_star_warning_does_not_depend_on_comments() -> None:
    result = asql.compile(
        _JOIN + "group by orders.customer_id (sum(orders.shipping_cost) as s, # as n)",
        schema=_fanout_schema(),
        include_transpilation_comments=False,
        passthrough_comments=False,
    )
    assert _codes(result) == ["WARN-FANOUT-COUNT-STAR"]
    assert "fanout warning" not in result.sql[0]


def test_unprotected_fanout_is_an_error_with_a_code() -> None:
    with pytest.raises(ASQLCompilationError) as raised:
        asql.compile(
            _JOIN + "where order_items.quantity > 1 "
            "group by orders.customer_id (sum(orders.shipping_cost) as s)",
            schema=_fanout_schema(),
        )
    error = raised.value
    assert error.code == "ERR-FANOUT-UNPROTECTED"
    assert error.diagnostic is not None
    assert error.diagnostic.level == "error"
    assert "SET fanout_protection = false" in error.diagnostic.fix
    assert error.diagnostic.fields["many"] == "order_items"
    # The text a person or an agent reads has the code, the fix and the page.
    text = str(error)
    assert "ERR-FANOUT-UNPROTECTED" in text
    assert "SET fanout_protection = false" in text
    assert "reference/errors.html#err-fanout-unprotected" in text


def test_an_error_without_a_code_is_unchanged() -> None:
    error = ASQLCompilationError("nothing to see")
    assert (error.code, error.diagnostic, str(error)) == (None, None, "nothing to see")


# --- the registry ---------------------------------------------------------------

# tests/diagnostic_cases/ holds one query that fires each declared code, a
# module per area. A new code needs a case there, so no code exists that
# nothing can produce.
_FIRES = all_cases()


def test_every_declared_code_has_a_query_that_fires_it() -> None:
    assert set(_FIRES) == set(REGISTRY.diagnostics)


@pytest.mark.parametrize("code", sorted(_FIRES))
def test_code_fires(code: str) -> None:
    arguments = dict(_FIRES[code])
    sql = arguments.pop("sql")
    assert isinstance(sql, str)
    if code.startswith("ERR-"):
        with pytest.raises(ASQLError) as raised:
            asql.compile(sql, **arguments)
        assert raised.value.code == code
    else:
        assert code in _codes(asql.compile(sql, **arguments))


@pytest.mark.parametrize("code", sorted(REGISTRY.diagnostics))
def test_declared_code_is_documented(code: str) -> None:
    declared = REGISTRY.diagnostics[code]
    assert declared.title
    assert declared.title[-1] != "."
    assert len(declared.doc) > len(declared.title), "doc explains, beyond the title"
    assert declared.fix, "say what to write instead"
    assert declared.doc != declared.message, "doc explains; it does not repeat"


def test_registry_describes_its_diagnostics() -> None:
    described = REGISTRY.describe()["diagnostics"]
    assert described[_UNKNOWN_TYPE]["level"] == "warning"
    assert described["ERR-FANOUT-UNPROTECTED"]["level"] == "error"


# --- plugins --------------------------------------------------------------------


def _limit_plugin() -> tuple[Plugin, DiagnosticDef]:
    plugin = Plugin("acme", docs_url="https://acme.example/asql/{level}s#{code}")
    no_limit = plugin.diagnostic(
        "WARN-ACME-NO-LIMIT",
        title="Query has no limit",
        message="The query reads all of {table}",
        fix="Add `limit 1000` as the last step.",
        doc="Unbounded queries are slow on the Acme warehouse, which bills per row read.",
    )

    @plugin.check()
    def needs_limit(ast: exp.Expr, ctx: asql.Context) -> None:
        if isinstance(ast, exp.Select) and not ast.args.get("limit"):
            table = ast.find(exp.Table)
            ctx.warn(no_limit, node=table, table=table.name if table else "?")

    return plugin, no_limit


def test_a_plugin_declares_and_emits_its_own_warning() -> None:
    plugin, _ = _limit_plugin()
    result = asql.compile("from orders", plugins=[plugin])
    (warning,) = result.warnings
    assert warning.code == "WARN-ACME-NO-LIMIT"
    assert warning.message == "The query reads all of orders"
    assert warning.fix == "Add `limit 1000` as the last step."
    assert warning.docs_url == "https://acme.example/asql/warnings#warn-acme-no-limit"
    assert asql.compile("from orders limit 5", plugins=[plugin]).diagnostics == []


def test_a_plugin_warning_can_be_ignored() -> None:
    plugin, _ = _limit_plugin()
    result = asql.compile(
        "from orders", plugins=[plugin], ignore_diagnostics="WARN-ACME-NO-LIMIT"
    )
    assert result.diagnostics == []


def test_a_plugin_raises_its_own_error() -> None:
    plugin = Plugin("acme")
    banned = plugin.diagnostic(
        "ERR-ACME-BANNED-TABLE",
        title="Table is not for analysis",
        message="{table} holds raw events and may not be queried directly",
        fix="Query {table}_daily instead.",
        doc="Raw event tables are unbounded; the daily rollups are the supported source.",
    )

    @plugin.check(stage="parse")
    def no_raw(ast: exp.Expr, ctx: asql.Context) -> None:
        for table in ast.find_all(exp.Table):
            if table.name == "events":
                raise ASQLCompilationError.from_code(banned, node=table, table="events")

    with pytest.raises(ASQLCompilationError) as raised:
        asql.compile("from events", plugins=[plugin])
    assert raised.value.code == "ERR-ACME-BANNED-TABLE"
    assert raised.value.diagnostic is not None
    assert raised.value.diagnostic.fix == "Query events_daily instead."
    assert raised.value.pass_name == "no_raw"


def test_a_parse_stage_warning_reaches_the_result() -> None:
    plugin = Plugin("acme")
    noted = plugin.diagnostic(
        "WARN-ACME-SEEN",
        title="Seen at parse time",
        message="parsed {kind}",
        fix="Nothing to do.",
        doc="Shows that a parse-stage pass can warn as a compile-stage one does.",
    )

    @plugin.check(stage="parse")
    def note(ast: exp.Expr, ctx: asql.Context) -> None:
        ctx.warn(noted, kind=type(ast).__name__)

    assert _codes(asql.compile("from t", plugins=[plugin])) == ["WARN-ACME-SEEN"]


def test_a_warning_said_twice_about_one_node_is_reported_once() -> None:
    plugin = Plugin("acme")
    wide = plugin.diagnostic(
        "WARN-ACME-WIDE",
        title="Table is wide",
        message="{table} is wide",
        fix="Select the columns you need.",
        doc="Shows that a pass may meet a node twice and report it once.",
    )

    @plugin.check()
    def twice(ast: exp.Expr, ctx: asql.Context) -> None:
        for _ in range(2):
            for table in ast.find_all(exp.Table):
                ctx.warn(wide, node=table, table=table.name)

    # One table met twice: one warning.
    assert _codes(asql.compile("from a", plugins=[plugin])) == ["WARN-ACME-WIDE"]
    # Two tables: a warning each, in the order they were first met.
    joined = asql.compile("from a join b on a.id = b.id", plugins=[plugin])
    assert [w.message for w in joined.warnings] == ["a is wide", "b is wide"]


def test_a_warning_is_reported_once_a_statement_not_once_a_compile() -> None:
    plugin = Plugin("acme")
    # No node and no field: the two statements' warnings are equal in every
    # way, so only the statement they are about keeps them apart.
    slow = plugin.diagnostic(
        "WARN-ACME-SLOW",
        title="Slow",
        message="This will be slow",
        fix="Add a limit.",
        doc="Shows that what one statement reported does not silence the next.",
    )

    @plugin.check()
    def twice(ast: exp.Expr, ctx: asql.Context) -> None:
        ctx.warn(slow)
        ctx.warn(slow)

    assert _codes(asql.compile("from a", plugins=[plugin])) == ["WARN-ACME-SLOW"]
    both = asql.compile("from a; from a", plugins=[plugin])
    assert _codes(both) == ["WARN-ACME-SLOW", "WARN-ACME-SLOW"]


def test_a_defined_step_used_twice_warns_once_about_its_one_position() -> None:
    step = "order by id replace id with 100 - id limit 3"
    (once,) = asql.compile(f"def s3() = {step}; from t s3() s3()").warnings
    assert once.code == "WARN-ORDER-READS-INPUT-COLUMN"
    # Written out twice, they are two places in the query: two warnings.
    assert _codes(asql.compile(f"from t {step} {step}")) == [once.code, once.code]


def test_warn_refuses_an_undeclared_code() -> None:
    plugin = Plugin("acme")
    stray = DiagnosticDef(
        code="WARN-ACME-STRAY", title="Stray", message="m", fix="f", doc="d d d d"
    )

    @plugin.check()
    def emit(ast: exp.Expr, ctx: asql.Context) -> None:
        ctx.warn(stray)

    # The pass's mistake: reported as its own, with the reason.
    with pytest.raises(
        ASQLCompilationError, match="WARN-ACME-STRAY.*plugin.diagnostic"
    ) as raised:
        asql.compile("from t", plugins=[plugin])
    assert raised.value.code == "ERR-PLUGIN-HOOK-RAISED"
    assert "pass `emit` of the plugin `acme`" in raised.value.message
    assert isinstance(raised.value.__cause__, ValueError)


def test_warn_refuses_an_error_code() -> None:
    plugin = Plugin("acme")
    fatal = plugin.diagnostic(
        "ERR-ACME-FATAL", title="Fatal", message="m", fix="f", doc="d d d d"
    )

    @plugin.check()
    def emit(ast: exp.Expr, ctx: asql.Context) -> None:
        ctx.warn(fatal)

    with pytest.raises(ASQLCompilationError, match="ERR-ACME-FATAL.*raise") as raised:
        asql.compile("from t", plugins=[plugin])
    assert raised.value.code == "ERR-PLUGIN-HOOK-RAISED"
    assert isinstance(raised.value.__cause__, ValueError)


@pytest.mark.parametrize("code", ["ACME-1", "warn-acme-x", "WARN-", "WARN-acme"])
def test_a_code_names_its_level(code: str) -> None:
    with pytest.raises(ValueError, match="ERR-|WARN-"):
        Plugin("acme").diagnostic(code, title="t", message="m", fix="f", doc="d")


def test_a_warning_needs_a_fix() -> None:
    with pytest.raises(ValueError, match="fix"):
        Plugin("acme").diagnostic("WARN-ACME-X", title="t", message="m", doc="d")


def test_two_plugins_cannot_declare_one_code() -> None:
    first, second = Plugin("one"), Plugin("two")
    for plugin in (first, second):
        plugin.diagnostic("WARN-SHARED", title="t", message="m", fix="f", doc="d")
    with pytest.raises(ValueError, match="warn-shared.*'one'.*'two'"):
        Registry([first, second])


def test_a_missing_field_is_reported_at_the_site() -> None:
    declared = DiagnosticDef(
        code="WARN-X", title="t", message="{table} is odd", fix="f", doc="d"
    )
    with pytest.raises(ValueError, match="WARN-X.*table"):
        declared.format()


# --- rendering ------------------------------------------------------------------


def test_text_form() -> None:
    (warning,) = asql.compile(_DATE_FILTER, write="bigquery").warnings
    lines = warning.render().splitlines()
    assert lines[0].startswith(f"warning[{_UNKNOWN_TYPE}]: ")
    assert lines[1].startswith("  Fix: ")
    assert lines[2] == "  At: line 1, column 19"
    assert lines[3] == f"  Docs: {warning.docs_url}"


def test_dict_form_is_json_ready() -> None:
    import json

    (warning,) = asql.compile(_DATE_FILTER, write="bigquery").warnings
    data = json.loads(json.dumps(warning.to_dict()))
    assert data["code"] == _UNKNOWN_TYPE
    assert data["level"] == "warning"
    assert data["span"] == {"line": 1, "column": 19}
    assert set(data) == {
        "code",
        "level",
        "title",
        "message",
        "fix",
        "span",
        "fields",
        "docs_url",
    }
    assert isinstance(warning, Diagnostic)


# --- the generated reference ----------------------------------------------------


@pytest.mark.parametrize("level", ["error", "warning"])
def test_reference_lists_every_code_of_its_level(level: str) -> None:
    from asql.core.diagnostics import _markdown_text, render_reference

    text = render_reference(REGISTRY.diagnostics.values(), level)  # type: ignore[arg-type]
    for code, declared in REGISTRY.diagnostics.items():
        listed = f"{{ #{code.lower()} }}" in text
        assert listed == (declared.level == level)
        if listed:
            assert _markdown_text(declared.doc) in text
            assert _markdown_text(declared.fix) in text


@pytest.mark.parametrize("level", ["error", "warning"])
def test_docs_page_is_generated_from_the_registry(level: str) -> None:
    from pathlib import Path

    page = Path(__file__).parent.parent / "docs" / "reference" / f"{level}s.md"
    text = page.read_text()
    assert f"<!-- asql:diagnostics {level} -->" in text
    # No code is written by hand under the marker.
    assert "###" not in text.split("<!-- asql:diagnostics")[1]


def test_docs_url_points_at_the_generated_anchor() -> None:
    declared = REGISTRY.diagnostics[_UNKNOWN_TYPE]
    assert declared.docs_url == (
        "https://analyticsql.com/reference/warnings.html#" + _UNKNOWN_TYPE.lower()
    )


# --- from the independent review of the first version ---------------------------


def test_a_plugin_without_a_docs_page_gives_no_link() -> None:
    plugin = Plugin("acme")
    declared = plugin.diagnostic(
        "WARN-ACME-X", title="t", message="m", fix="f", doc="d d"
    )
    assert declared.docs_url == ""
    assert "Docs:" not in declared.format().render()


def test_from_code_refuses_a_warning() -> None:
    with pytest.raises(ValueError, match="WARN-FANOUT-COUNT-STAR.*ctx.warn"):
        ASQLCompilationError.from_code(REGISTRY.diagnostics["WARN-FANOUT-COUNT-STAR"])


@pytest.mark.parametrize(
    ("code", "says"),
    [("ERR-FANOUT-UNPROTECTED", "error"), ("WARN-NO-SUCH", "declares")],
)
def test_inline_ignore_is_checked_like_the_keyword(code: str, says: str) -> None:
    with pytest.raises(ASQLError, match=f"{code}.*{says}") as raised:
        asql.compile(f"SET ignore_diagnostics = '{code}'; from t")
    assert raised.value.code == "ERR-SETTING-VALUE"


def test_ignore_is_checked_when_nothing_compiles() -> None:
    with pytest.raises(ValueError, match="WARN-NO-SUCH"):
        asql.compile("", ignore_diagnostics="WARN-NO-SUCH")


_COUNT_STAR = (
    "from orders & order_items on orders.order_id = order_items.order_id "
    "group by orders.customer_id (sum(orders.shipping_cost) as s, count(*) as n)"
)


def test_each_statement_reports_its_own_warning() -> None:
    result = asql.compile(f"{_COUNT_STAR}; {_COUNT_STAR}", schema=_fanout_schema())
    assert _codes(result) == ["WARN-FANOUT-COUNT-STAR"] * 2


def test_an_ignored_warning_leaves_no_comment_either() -> None:
    said = asql.compile(_COUNT_STAR, schema=_fanout_schema())
    assert "fanout warning" in said.sql[0]
    quiet = asql.compile(
        _COUNT_STAR,
        schema=_fanout_schema(),
        ignore_diagnostics="WARN-FANOUT-COUNT-STAR",
    )
    assert quiet.diagnostics == []
    assert "fanout warning" not in quiet.sql[0]


def test_count_star_warning_points_at_the_count_star() -> None:
    query = (
        "from orders & order_items on orders.order_id = order_items.order_id\n"
        "group by orders.customer_id (\n"
        "  count(orders.order_id) as orders_counted,\n"
        "  sum(orders.shipping_cost) as s,\n"
        "  count(*) as n\n)"
    )
    (warning,) = asql.compile(query, schema=_fanout_schema()).warnings
    assert warning.span is not None
    assert warning.span.line == 5


def test_relative_date_warning_names_the_whole_operand() -> None:
    result = asql.compile(
        "from t where orders.created_at >= 7 days ago and a + b >= 1 day ago",
        write="bigquery",
    )
    assert [w.fields["column"] for w in result.warnings] == [
        "orders.created_at",
        "(a + b)",
    ]
    assert "(a + b)::date" in result.warnings[1].fix
    # Spelled as ASQL, which prints coalesce as an operator: so it is wrapped.
    (call,) = asql.compile(
        "from t where coalesce(a, b) >= 7 days ago", write="bigquery"
    ).warnings
    assert "(a ?? b)::date" in call.fix


def test_a_diagnostic_can_be_put_in_a_set() -> None:
    (warning,) = asql.compile(_DATE_FILTER, write="bigquery").warnings
    assert len({warning, warning}) == 1


def test_reference_text_survives_markdown() -> None:
    """`COUNT(<table>.<column>)` in a fix must reach the page as text: as raw
    Markdown it opens a <table> element and the sentence ends there."""
    import markdown

    from asql.core.diagnostics import render_reference

    page = markdown.markdown(
        render_reference(REGISTRY.diagnostics.values(), "warning"),
        extensions=["attr_list"],
    )
    assert "<table>" not in page
    assert "COUNT(&lt;table&gt;.&lt;column&gt;)" in page
    assert "<code>SET relative_date_type = date;</code>" in page
    assert 'id="warn-fanout-count-star"' in page


@pytest.mark.parametrize("level", ["error", "warning"])
def test_docs_build_fills_the_reference_page(level: str) -> None:
    """The docs hook, not only the marker: without it the page lists nothing."""
    import importlib.util
    from pathlib import Path

    docs = Path(__file__).parent.parent / "docs"
    spec = importlib.util.spec_from_file_location("docs_macros", docs / "macros.py")
    assert spec is not None
    assert spec.loader is not None
    macros = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(macros)

    class Env:
        markdown = (docs / "reference" / f"{level}s.md").read_text()
        variables: dict[str, object] = {}
        page = None

    macros.on_pre_page_macros(Env)
    for code, declared in REGISTRY.diagnostics.items():
        assert (f"{{ #{code.lower()} }}" in Env.markdown) == (declared.level == level)
