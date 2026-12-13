"""A plugin whose hook misbehaves: what it returned, or the exception it
raised, is reported as the plugin's mistake, by plugin and hook name.

`ERR-PLUGIN-HOOK-RESULT` for a hook that returned something it may not (a
column from a step, text from a function), `ERR-PLUGIN-HOOK-RAISED` for one
that raised anything but an ASQL or sqlglot error. The standard library's
hooks are called the same way, and a fault in one is ASQL's own
(tests/test_own_hook_faults.py).
"""

from __future__ import annotations

import typing as t

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql import Plugin
from asql.core.diagnostics import Diagnostic
from asql.errors import ASQLCompilationError, ASQLError

RESULT = "ERR-PLUGIN-HOOK-RESULT"
RAISED = "ERR-PLUGIN-HOOK-RAISED"

_BAD_RESULTS: dict[str, t.Callable[[], t.Any]] = {
    "column": lambda: exp.column("x"),
    "text": lambda: "x",
    "none": lambda: None,
}


def _failure(
    query: str, plugin: Plugin, **settings: t.Any
) -> tuple[Diagnostic, ASQLError]:
    with pytest.raises(ASQLError) as raised:
        asql.transpile(query, plugins=[plugin], **settings)
    assert raised.value.diagnostic is not None, raised.value
    return raised.value.diagnostic, raised.value


def _as_asql(sql: str, plugin: Plugin) -> str:
    """SQL printed as ASQL, with the plugin's spellings."""
    (written,) = sqlglot.transpile(
        sql, read="postgres", write=asql.ASQL.with_plugins([plugin])
    )
    return written


def _names(diagnostic: Diagnostic, kind: str, name: str) -> None:
    """The report says whose hook it was."""
    assert diagnostic.fields["plugin"] == "bad"
    assert diagnostic.fields["kind"] == kind
    assert diagnostic.fields["name"] == name
    assert "`bad`" in diagnostic.message
    assert f"{kind} `{name}`" in diagnostic.message


# --- what a hook returned ---------------------------------------------------------


@pytest.mark.parametrize(
    ("returned", "said"),
    [("column", "a Column"), ("text", "a str"), ("none", "None")],
)
def test_step_must_return_a_query(returned: str, said: str) -> None:
    plugin = Plugin("bad")

    @plugin.step("s_bad", writes=())
    def s_bad(lowering: t.Any, query: t.Any, operands: t.Any) -> t.Any:
        return _BAD_RESULTS[returned]()

    diagnostic, _ = _failure("from t s_bad", plugin)
    assert diagnostic.code == RESULT
    _names(diagnostic, "step", "s_bad")
    assert diagnostic.fields["returned"] == said
    assert "a query" in diagnostic.message


@pytest.mark.parametrize("stage", ["parse", "compile"])
@pytest.mark.parametrize(
    ("returned", "said"), [("column", "a Column"), ("text", "a str")]
)
def test_pass_must_return_a_query(stage: t.Any, returned: str, said: str) -> None:
    plugin = Plugin("bad")

    @plugin.rewrite(stage=stage)
    def swap(ast: t.Any, ctx: t.Any) -> t.Any:
        return _BAD_RESULTS[returned]()

    diagnostic, error = _failure("from t", plugin)
    assert diagnostic.code == RESULT
    _names(diagnostic, "pass", "swap")
    assert diagnostic.fields["returned"] == said
    assert error.pass_name == "swap"


def test_pass_that_returns_nothing_keeps_the_query() -> None:
    plugin = Plugin("fine")

    @plugin.rewrite()
    def look(ast: t.Any, ctx: t.Any) -> None:
        return None

    assert asql.transpile("from t", plugins=[plugin]) == ["SELECT * FROM t"]


@pytest.mark.parametrize(("returned", "said"), [("text", "a str"), ("none", "None")])
@pytest.mark.parametrize("position", ["infix", "prefix"])
def test_operator_must_return_an_expression(
    position: t.Any, returned: str, said: str
) -> None:
    plugin = Plugin("bad")

    @plugin.operator("nearly", position=position)
    def nearly(*operands: t.Any) -> t.Any:
        return _BAD_RESULTS[returned]()

    query = (
        "from t where a nearly b" if position == "infix" else "from t where nearly a"
    )
    diagnostic, _ = _failure(query, plugin)
    assert diagnostic.code == RESULT
    _names(diagnostic, "operator", "nearly")
    assert diagnostic.fields["returned"] == said
    assert "a sqlglot expression" in diagnostic.message


@pytest.mark.parametrize(("returned", "said"), [("text", "a str"), ("none", "None")])
def test_function_must_return_an_expression(returned: str, said: str) -> None:
    plugin = Plugin("bad")

    @plugin.function
    def f_bad(value: t.Any) -> t.Any:
        return _BAD_RESULTS[returned]()

    diagnostic, _ = _failure("from t select f_bad(a)", plugin)
    assert diagnostic.code == RESULT
    _names(diagnostic, "function", "f_bad")
    assert diagnostic.fields["returned"] == said


def test_builder_that_returns_none_refuses_the_arguments() -> None:
    """The raw-builder protocol (`plugin.builder`) keeps its meaning: None
    says the call's arguments are not ones the function takes."""
    plugin = Plugin("strict")

    def needs_two(args: list[t.Any]) -> t.Any:
        return exp.Add(this=args[0], expression=args[1]) if len(args) == 2 else None

    plugin.builder("needs_two", needs_two)

    diagnostic, _ = _failure("from t select needs_two(a)", plugin)
    assert diagnostic.code == "ERR-ARGUMENTS-REFUSED"
    (sql,) = asql.transpile("from t select needs_two(a, b) as s", plugins=[plugin])
    assert sql == "SELECT a + b AS s FROM t"


def test_builder_must_not_return_text() -> None:
    plugin = Plugin("bad")
    plugin.builder("f_text", lambda args: "x")

    diagnostic, _ = _failure("from t select f_text(a)", plugin)
    assert diagnostic.code == RESULT
    _names(diagnostic, "function", "f_text")


def test_function_parser_must_return_an_expression() -> None:
    plugin = Plugin("bad")

    def parse(p: t.Any) -> t.Any:
        p._parse_csv(p._parse_assignment)
        p._match_r_paren()
        return "x"

    plugin.function_parser("F_OWN", parse)

    diagnostic, _ = _failure("from t select f_own(a)", plugin)
    assert diagnostic.code == RESULT
    _names(diagnostic, "function", "f_own")


@pytest.mark.parametrize(("returned", "said"), [("text", "a str"), ("none", "None")])
def test_target_builder_must_return_an_expression(returned: str, said: str) -> None:
    plugin = Plugin("bad")

    @plugin.function(targets={"bigquery": lambda value: _BAD_RESULTS[returned]()})
    def f_target(value: t.Any) -> t.Any:
        return exp.Abs(this=value)

    assert "ABS(a)" in asql.transpile("from t select f_target(a)", plugins=[plugin])[0]
    diagnostic, _ = _failure("from t select f_target(a)", plugin, write="bigquery")
    assert diagnostic.code == RESULT
    _names(diagnostic, "function", "f_target")
    assert "bigquery" in diagnostic.message
    assert diagnostic.fields["returned"] == said


def test_syntax_layer_must_return_an_expression() -> None:
    plugin = Plugin("bad")

    @plugin.syntax("_parse_unary")
    def shout(p: t.Any, parse_next: t.Any) -> t.Any:
        parse_next()
        return "x"

    diagnostic, _ = _failure("from t select a", plugin)
    assert diagnostic.code == RESULT
    _names(diagnostic, "syntax layer", "shout")
    assert "_parse_unary" in diagnostic.message
    assert diagnostic.fields["returned"] == "a str"


def test_syntax_layer_may_return_nothing() -> None:
    """None is what a parser method returns where there is nothing to read."""
    plugin = Plugin("fine")

    @plugin.syntax("_parse_unary")
    def same(p: t.Any, parse_next: t.Any) -> t.Any:
        return parse_next()

    assert asql.transpile("from t select a", plugins=[plugin]) == ["SELECT a FROM t"]


def test_spelling_must_return_text() -> None:
    plugin = Plugin("bad")

    @plugin.spelling(exp.Abs)
    def absolute(node: t.Any, gen: t.Any) -> t.Any:
        return 5

    with pytest.raises(ASQLError) as raised:
        _as_asql("select abs(a) from t", plugin)
    diagnostic = raised.value.diagnostic
    assert diagnostic is not None
    assert diagnostic.code == RESULT
    _names(diagnostic, "spelling", "Abs")
    assert diagnostic.fields["returned"] == "an int"


# --- a hook that raises -----------------------------------------------------------


def _raises(error: BaseException) -> t.Callable[..., t.Any]:
    def hook(*args: t.Any, **kwargs: t.Any) -> t.Any:
        raise error

    return hook


def _raised(error: ASQLError, kind: str, name: str, cause: BaseException) -> None:
    assert error.diagnostic is not None, error
    assert error.diagnostic.code == RAISED
    _names(error.diagnostic, kind, name)
    assert type(cause).__name__ in error.diagnostic.message
    assert error.__cause__ is cause


def test_step_that_raises() -> None:
    plugin, cause = Plugin("bad"), ZeroDivisionError("division by zero")
    plugin.step("s_boom", writes=())(_raises(cause))
    _, error = _failure("from t s_boom", plugin)
    _raised(error, "step", "s_boom", cause)
    assert "division by zero" in error.message


def test_step_parse_half_that_raises() -> None:
    plugin, cause = Plugin("bad"), ZeroDivisionError("division by zero")

    @plugin.step("s_boom", parse=_raises(cause), writes=())
    def s_boom(lowering: t.Any, query: t.Any, operands: t.Any) -> t.Any:
        return query

    _, error = _failure("from t s_boom", plugin)
    _raised(error, "step", "s_boom", cause)
    assert "division by zero" in error.message


def test_function_that_raises() -> None:
    plugin, cause = Plugin("bad"), KeyError("missing")

    @plugin.function
    def f_boom(value: t.Any) -> t.Any:
        raise cause

    _, error = _failure("from t select f_boom(a)", plugin)
    _raised(error, "function", "f_boom", cause)


def test_builder_and_function_parser_that_raise() -> None:
    plugin, cause = Plugin("bad"), KeyError("missing")
    plugin.builder("f_raw", _raises(cause))
    _, error = _failure("from t select f_raw(a)", plugin)
    _raised(error, "function", "f_raw", cause)

    plugin, cause = Plugin("bad"), KeyError("missing")
    plugin.function_parser("F_OWN", _raises(cause))
    _, error = _failure("from t select f_own(a)", plugin)
    _raised(error, "function", "f_own", cause)


def test_target_builder_that_raises() -> None:
    plugin, cause = Plugin("bad"), ZeroDivisionError("division by zero")

    @plugin.function(targets={"bigquery": _raises(cause)})
    def f_target(value: t.Any) -> t.Any:
        return exp.Abs(this=value)

    _, error = _failure("from t select f_target(a)", plugin, write="bigquery")
    _raised(error, "function", "f_target", cause)


@pytest.mark.parametrize("position", ["infix", "prefix"])
def test_operator_that_raises(position: t.Any) -> None:
    plugin, cause = Plugin("bad"), ZeroDivisionError("division by zero")
    plugin.operator("nearly", position=position)(_raises(cause))
    query = (
        "from t where a nearly b" if position == "infix" else "from t where nearly a"
    )
    _, error = _failure(query, plugin)
    _raised(error, "operator", "nearly", cause)


@pytest.mark.parametrize("stage", ["parse", "compile"])
def test_pass_that_raises(stage: t.Any) -> None:
    plugin, cause = Plugin("bad"), KeyError("missing")
    plugin.rewrite("p_boom", stage=stage)(_raises(cause))
    _, error = _failure("from t", plugin)
    _raised(error, "pass", "p_boom", cause)
    assert error.pass_name == "p_boom"


def test_syntax_layer_that_raises() -> None:
    plugin, cause = Plugin("bad"), ZeroDivisionError("division by zero")

    @plugin.syntax("_parse_unary")
    def shout(p: t.Any, parse_next: t.Any) -> t.Any:
        raise cause

    _, error = _failure("from t select a", plugin)
    _raised(error, "syntax layer", "shout", cause)


def test_error_below_a_syntax_layer_is_not_the_layers() -> None:
    """What `parse_next()` raises came from further down: the hook that
    raised it is named, not every layer it passed through."""
    plugin, cause = Plugin("bad"), ZeroDivisionError("division by zero")

    @plugin.syntax("_parse_unary")
    def through(p: t.Any, parse_next: t.Any) -> t.Any:
        return parse_next()

    @plugin.function
    def f_boom(value: t.Any) -> t.Any:
        raise cause

    _, error = _failure("from t select f_boom(a)", plugin)
    _raised(error, "function", "f_boom", cause)


def test_spelling_that_raises() -> None:
    plugin, cause = Plugin("bad"), KeyError("missing")
    plugin.spelling(exp.Abs)(_raises(cause))
    with pytest.raises(ASQLError) as raised:
        _as_asql("select abs(a) from t", plugin)
    _raised(raised.value, "spelling", "Abs", cause)


def test_step_guard_that_raises() -> None:
    plugin, cause = Plugin("bad"), ZeroDivisionError("division by zero")

    @plugin.step("s_guarded", guard=_raises(cause), writes=())
    def s_guarded(lowering: t.Any, query: t.Any, operands: t.Any) -> t.Any:
        return query

    _, error = _failure("from t where a = 1 s_guarded", plugin)
    _raised(error, "step", "s_guarded", cause)
    assert "`guard`" in error.message


def test_step_print_that_raises() -> None:
    plugin, cause = Plugin("bad"), KeyError("missing")

    @plugin.step(
        "s_printed",
        writes=("limit",),
        slot="limit",
        recognise=lambda stage, limit: True,
        print=_raises(cause),
    )
    def s_printed(lowering: t.Any, query: t.Any, operands: t.Any) -> t.Any:
        return query.limit(1, copy=False)

    # A query read from ASQL is written as its text: the hook writes one
    # that has no text, as SQL.
    query = "from t s_printed"
    assert asql.transpile(query, write="asql", plugins=[plugin]) == [query]
    with pytest.raises(ASQLError) as raised:
        sqlglot.transpile(
            "SELECT * FROM t LIMIT 1",
            read="duckdb",
            write=asql.ASQL.with_plugins([plugin]),
        )
    _raised(raised.value, "step", "s_printed", cause)
    assert "`print`" in raised.value.message


def test_setting_validator_that_raises() -> None:
    plugin, cause = Plugin("bad"), KeyError("missing")
    plugin.setting("level", 1, validate=_raises(cause))
    _, error = _failure("from t", plugin, level=2)
    _raised(error, "setting", "level", cause)


# --- what passes through ----------------------------------------------------------


def test_asql_error_from_a_hook_is_raised_as_it_is() -> None:
    plugin = Plugin("strict")
    refused = plugin.diagnostic(
        "ERR-STRICT-NO", title="Refused", message="{what} is refused"
    )
    plain = ASQLCompilationError("not on a Tuesday")

    @plugin.step("s_coded", writes=())
    def s_coded(lowering: t.Any, query: t.Any, operands: t.Any) -> t.Any:
        raise ASQLCompilationError.from_code(refused, what="this")

    @plugin.function
    def f_plain(value: t.Any) -> t.Any:
        raise plain

    @plugin.rewrite(targets=["postgres"])
    def p_coded(ast: t.Any, ctx: t.Any) -> t.Any:
        raise ASQLCompilationError.from_code(refused, what="postgres")

    with pytest.raises(ASQLCompilationError) as raised:
        asql.transpile("from t s_coded", plugins=[plugin])
    assert raised.value.code == "ERR-STRICT-NO"
    with pytest.raises(ASQLCompilationError) as raised:
        asql.transpile("from t select f_plain(a)", plugins=[plugin])
    assert raised.value is plain
    with pytest.raises(ASQLCompilationError) as raised:
        asql.transpile("from t", write="postgres", plugins=[plugin])
    assert raised.value.code == "ERR-STRICT-NO"
    assert raised.value.pass_name == "p_coded"


def test_parse_error_from_a_step_is_the_querys() -> None:
    """A step reads its operands with sqlglot's parser methods, and what
    those refuse is a mistake in the query."""
    plugin = Plugin("fine")

    @plugin.step("s_keep", parse=lambda p: p._parse_assignment(), writes=("where",))
    def s_keep(lowering: t.Any, query: t.Any, condition: t.Any) -> t.Any:
        return query.where(condition, copy=False)

    with pytest.raises(sqlglot.errors.ParseError) as raised:
        asql.transpile("from t s_keep a = (", plugins=[plugin])
    assert isinstance(raised.value, ASQLError)
    assert raised.value.code not in (RAISED, RESULT)


def test_well_behaved_hooks_are_untouched() -> None:
    plugin = Plugin("fine")

    @plugin.step("top", parse=lambda p: p._parse_number(), writes=("limit",))
    def top(lowering: t.Any, query: t.Any, n: t.Any) -> t.Any:
        return query.limit(n, copy=False)

    @plugin.operator("nearly")
    def nearly(left: t.Any, right: t.Any) -> t.Any:
        return exp.EQ(this=left, expression=right)

    @plugin.rewrite()
    def limited(ast: t.Any, ctx: t.Any) -> t.Any:
        return ast

    assert asql.transpile("from t where a nearly b top 3", plugins=[plugin]) == [
        "SELECT * FROM t WHERE a = b LIMIT 3"
    ]
