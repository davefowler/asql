"""Parse errors as diagnostics: a code, a position, and still a ParseError.

`tests/diagnostic_cases/syntax.py` holds a query that fires each code; this
file checks the mechanism they share.
"""

from __future__ import annotations

import typing as t

import pytest
import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError

import asql
from asql.dialect import ASQL
from asql.errors import ASQLCompilationError, ASQLError, ASQLSyntaxError


def _error(query: str, **settings: object) -> ASQLError:
    with pytest.raises(ASQLError) as raised:
        asql.compile(query, **settings)
    return raised.value


# --- a coded parse error ----------------------------------------------------------


def test_a_parser_site_raises_a_coded_syntax_error() -> None:
    error = _error("from orders\ngroup by region ()")
    assert isinstance(error, ASQLSyntaxError)
    assert error.code == "ERR-EMPTY-AGGREGATE-BLOCK"
    assert error.diagnostic is not None
    assert "( # as n )" in error.diagnostic.fix
    # The `)` that closes the empty block.
    assert error.diagnostic.span is not None
    assert (error.diagnostic.span.line, error.diagnostic.span.column) == (2, 18)


def test_the_span_is_where_the_token_starts() -> None:
    error = _error("from orders where x = 1 foo bar")
    assert error.code == "ERR-UNEXPECTED-TOKEN"
    assert error.diagnostic is not None and error.diagnostic.span is not None
    assert error.diagnostic.span.column == 25  # the `f` of foo, not its end
    assert error.diagnostic.fields["found"] == "'foo'"


def test_a_coded_parse_error_is_a_parse_error() -> None:
    # Code written before parse errors had codes catches ParseError.
    with pytest.raises(ParseError) as raised:
        asql.transpile("from orders select a, b, where x")
    error = raised.value
    assert isinstance(error, ASQLSyntaxError)
    assert error.code == "ERR-TRAILING-COMMA"
    # sqlglot's own shape, for a caller that reads `errors`.
    (entry,) = error.errors
    assert entry["line"] == 1
    assert entry["highlight"] == ","
    assert entry["description"] == error.message


def test_the_query_text_around_the_error_is_kept() -> None:
    error = _error("from orders where x = 1 foo bar")
    assert isinstance(error, ASQLSyntaxError)
    # As sqlglot prints it: the token underlined.
    assert "\x1b[4mfoo\x1b[0m" in error.context
    assert error.context.startswith("from orders where x = 1 ")


def test_parsing_without_compile_raises_the_same_error() -> None:
    with pytest.raises(ASQLSyntaxError) as raised:
        sqlglot.parse_one("from orders limit", dialect=ASQL)
    assert raised.value.code == "ERR-MISSING-NUMBER"


def test_a_speculative_parse_backtracks_over_a_coded_error() -> None:
    # sqlglot abandons an attempt by catching ParseError (`_try_parse`); a
    # coded error raised inside one has to be caught the same way.
    from asql.core import Plugin
    from asql.stdlib.diagnostics.syntax import MISSING_NUMBER

    plugin = Plugin("acme")
    attempts: list[object] = []

    def read_probe(p: t.Any) -> None:
        index = p._index
        attempts.append(
            p._try_parse(lambda: p.raise_coded(MISSING_NUMBER, after="probe"))
        )
        assert p._index == index

    @plugin.step("probe", parse=read_probe, writes=())
    def probe(lowering: t.Any, query: exp.Query, operands: None) -> exp.Query:
        return query

    assert asql.transpile("from t probe limit 3", plugins=[plugin]) == [
        "SELECT * FROM t LIMIT 3"
    ]
    assert attempts == [None]


def test_a_refusal_is_not_backtracked_over() -> None:
    # `error=ASQLCompilationError` is not a ParseError: the text read fine.
    from asql.core import Plugin
    from asql.stdlib.diagnostics.syntax import DEF_NAME_TAKEN

    plugin = Plugin("acme")

    def read_probe(p: t.Any) -> None:
        p._try_parse(
            lambda: p.raise_coded(
                DEF_NAME_TAKEN, error=ASQLCompilationError, name="x", taken="taken"
            )
        )

    @plugin.step("probe", parse=read_probe, writes=())
    def probe(lowering: t.Any, query: exp.Query, operands: None) -> exp.Query:
        return query

    assert _error("from t probe", plugins=[plugin]).code == "ERR-DEF-NAME-TAKEN"


def test_text_form_has_the_code_the_fix_and_the_place() -> None:
    lines = str(_error("from orders limit")).splitlines()
    assert lines[0] == "error[ERR-MISSING-NUMBER]: Expected a number after `limit`"
    assert lines[1] == "  Fix: Write a number after `limit`, for example `limit 10`."
    assert lines[2] == "  At: line 1, column 13"
    assert "\x1b" not in str(_error("from orders limit"))


# --- what no site gave a code -----------------------------------------------------


def test_a_sqlglot_parse_error_leaves_compile_as_err_syntax() -> None:
    with pytest.raises(ParseError) as raised:
        asql.compile("from users\nselect (a +")
    error = raised.value
    assert isinstance(error, ASQLSyntaxError)
    assert error.code == "ERR-SYNTAX"
    assert error.diagnostic is not None and error.diagnostic.span is not None
    assert error.diagnostic.span.line == 2
    # The original is kept, with its message as the diagnostic's.
    cause = error.__cause__
    assert isinstance(cause, ParseError) and not isinstance(cause, ASQLSyntaxError)
    assert cause.errors[0]["description"].startswith(error.diagnostic.message[:30])
    assert error.errors == cause.errors
    assert "\x1b[4m" in error.context


def test_err_syntax_span_is_the_start_of_the_token() -> None:
    error = _error("from users select 1 +* from")
    assert error.code == "ERR-SYNTAX"
    assert error.diagnostic is not None and error.diagnostic.span is not None
    cause = error.__cause__
    assert isinstance(cause, ParseError)
    first = cause.errors[0]
    assert error.diagnostic.span.column == first["col"] - len(first["highlight"]) + 1
    assert error.diagnostic.fields["near"] == first["highlight"]


def test_sql_input_is_wrapped_too() -> None:
    with pytest.raises(ASQLSyntaxError) as raised:
        asql.transpile("SELECT (((", read="duckdb", write="asql")
    assert raised.value.code == "ERR-SYNTAX"


def test_a_coded_error_is_not_wrapped_again() -> None:
    error = _error("from orders limit")
    assert error.code == "ERR-MISSING-NUMBER"
    assert error.__cause__ is None


# --- errors that read fine and are refused ----------------------------------------


def test_a_refused_definition_keeps_its_class_and_gains_a_position() -> None:
    error = _error("from t select 1;\ndef month(a) = a;\nfrom orders")
    assert isinstance(error, ASQLCompilationError)
    assert not isinstance(error, ParseError)
    assert error.code == "ERR-DEF-NAME-TAKEN"
    assert error.diagnostic is not None and error.diagnostic.span is not None
    assert (error.diagnostic.span.line, error.diagnostic.span.column) == (2, 1)


def test_a_wrong_argument_count_names_the_parameters() -> None:
    error = _error("def ratio(a, b) = a / b; from orders select ratio(1)")
    assert error.code == "ERR-ARGUMENT-COUNT"
    assert error.diagnostic is not None
    assert error.diagnostic.message == "ratio() takes 2 arguments (a, b), got 1"
    assert "ratio(a, b)" in error.diagnostic.fix


# --- positions --------------------------------------------------------------------


def _span(query: str, **settings: object) -> tuple[int, int]:
    error = _error(query, **settings)
    assert error.diagnostic is not None and error.diagnostic.span is not None
    return error.diagnostic.span.line, error.diagnostic.span.column


def test_a_hive_ordering_clause_is_placed_at_its_keyword() -> None:
    error = _error("select *\nfrom orders\nsort by a")
    assert error.code == "ERR-HIVE-ORDERING"
    assert _span("select *\nfrom orders\nsort by a") == (3, 1)
    assert isinstance(error, ASQLSyntaxError)
    assert error.errors[0]["highlight"].lower().startswith("sort")


def test_a_token_over_several_lines_is_placed_where_it_starts() -> None:
    # sqlglot records the line a token ends on; the string starts on line 2.
    query = "from t\nwhere x = 1 'a\nbc'"
    error = _error(query)
    assert error.code == "ERR-UNEXPECTED-TOKEN"
    assert _span(query) == (2, 13)


def test_a_node_over_several_lines_is_placed_where_it_starts() -> None:
    from asql.core.diagnostics import span_of

    tree = sqlglot.parse_one("from t\nselect  `a\nb` as c, 'x\ny' as d", dialect=ASQL)
    name = next(i for i in tree.find_all(exp.Identifier) if "\n" in i.name)
    text = next(s for s in tree.find_all(exp.Literal) if "\n" in s.name)
    assert span_of(name) == span_of(name.parent) == _at(2, 9)
    assert span_of(text) == _at(3, 10)
    # One line: the width of the token gives its start, as before.
    assert span_of(tree.find(exp.Table)) == _at(1, 6)


def _at(line: int, column: int) -> object:
    from asql.core.diagnostics import Span

    return Span(line=line, column=column)


@pytest.mark.parametrize(
    ("definition", "code", "span"),
    [
        ("def limit() = limit 1", "ERR-DEF-NAME-TAKEN", (2, 1)),
        ("def top() = limit 1 top()", "ERR-DEF-RECURSION", (2, 1)),
        ("def month(a) = a", "ERR-DEF-NAME-TAKEN", (2, 1)),
    ],
)
def test_a_refused_definition_points_at_def(
    definition: str, code: str, span: tuple[int, int]
) -> None:
    query = f"from t;\n{definition}\nfrom t"
    assert _error(query).code == code
    assert _span(query) == span


def test_too_many_ordering_keys_points_at_the_first_extra_one() -> None:
    query = "from t group by a ( last(x order by b, c) as s )"
    error = _error(query)
    assert error.code == "ERR-ORDERED-PICK-KEYS"
    assert _span(query) == (1, query.index("c)") + 1)
    assert error.diagnostic is not None
    assert "`per <keys> last by <key>`" in error.diagnostic.fix
    first = _error("from t group by a ( first(x order by b, c) as s )")
    assert first.diagnostic is not None
    assert "`per <keys> first by <key>`" in first.diagnostic.fix


def test_an_aggregate_in_group_by_has_the_sqlglot_shape_too() -> None:
    error = _error("select *\nfrom orders group by region ( sum(amount) as rev )")
    assert isinstance(error, ASQLSyntaxError)
    assert error.code == "ERR-AGGREGATE-IN-GROUP-BY"
    (entry,) = error.errors
    assert (entry["line"], entry["highlight"]) == (2, "sum")
    assert "\x1b[4msum\x1b[0m" in error.context
    assert _span("select *\nfrom orders group by region ( sum(amount) as rev )") == (
        2,
        31,
    )


# --- wording ----------------------------------------------------------------------


def test_per_without_by_names_the_word_written() -> None:
    assert "after `per ... number`" in _error("from t per user_id number").message
    assert "`per ... dense rank`" in _error("from t per user_id dense rank").message


def test_a_missing_name_fix_suggests_only_what_works() -> None:
    # Quoting a keyword works for an alias and not for `stash as` or a `def`
    # parameter, so the shared fix does not offer it.
    for query in ("from t select a as", "from t select a stash as", "def f(1) = 1"):
        fix = _error(query).diagnostic.fix  # type: ignore[union-attr]
        assert "quote" not in fix


def test_an_unclosed_aggregate_block_is_err_unclosed() -> None:
    query = "from t\ngroup by a ( sum(x) as s\nlimit 5"
    error = _error(query)
    assert error.code == "ERR-UNCLOSED"
    assert "opened after `group by`" in error.message
    assert _error("from t group by month(d").code == "ERR-UNCLOSED"
    # Closed: nothing to report.
    assert asql.transpile("from t group by a ( sum(x) as s ) limit 5")


@pytest.mark.parametrize(
    "query", ["from users select (", "from t select case when", "from t select 1 +"]
)
def test_err_syntax_has_no_python_reprs(query: str) -> None:
    error = _error(query)
    assert error.code == "ERR-SYNTAX"
    assert "<class" not in str(error) and "<Token" not in str(error)
    assert "sqlglot" not in error.message


# --- a coded error inside other text ------------------------------------------------


def test_a_coded_error_in_a_macro_body_keeps_its_code() -> None:
    from asql.core import Plugin

    plugin = Plugin("acme")
    plugin.macro("fallback(a)", "a ??")
    error = _error("from t\nselect fallback(x)", plugins=[plugin])
    assert error.code == "ERR-MISSING-EXPRESSION"
    assert "after `??`" in error.message
    # The position was in the macro's body, not in the query.
    assert error.diagnostic is not None and error.diagnostic.span is None
    assert isinstance(error, ParseError)


# --- the tokenizer ------------------------------------------------------------------


def test_an_unclosed_quote_has_a_code_and_the_place_of_the_quote() -> None:
    query = "from orders\nwhere status = 'paid"
    with pytest.raises(TokenError) as raised:  # what older code catches
        asql.compile(query)
    error = raised.value
    assert isinstance(error, ASQLSyntaxError)
    assert error.code == "ERR-UNCLOSED-QUOTE"
    assert _span(query) == (2, 16)
    assert isinstance(error.__cause__, TokenError)
    assert "\x1b[4m'\x1b[0m" in error.context


def test_an_unclosed_quote_in_sql_input_has_the_code_too() -> None:
    with pytest.raises(ASQLSyntaxError) as raised:
        asql.compile('SELECT "a FROM t', read="duckdb", write="asql")
    assert raised.value.code == "ERR-UNCLOSED-QUOTE"
    assert raised.value.diagnostic.fields["quote"] == '"'  # type: ignore[union-attr]


def test_another_tokenizer_error_is_err_syntax() -> None:
    error = _error("from t /* never closed")
    assert error.code == "ERR-SYNTAX"
    assert isinstance(error, TokenError)


def test_core_texts_name_no_standard_library_feature() -> None:
    # asql.core knows no ASQL syntax: its own diagnostics are worded for any
    # plugin set.
    from asql.core.diagnostics import FRAMEWORK_DIAGNOSTICS

    for declared in FRAMEWORK_DIAGNOSTICS:
        text = " ".join((declared.message, declared.fix, declared.doc))
        assert "recurse" not in text and "running_sum" not in text


# --- messages that say what happened in this query ---------------------------------


def test_aggregate_in_group_by_of_a_from_first_query_does_not_blame_select() -> None:
    # A bare aggregate as a key: nothing here "follows a SELECT query".
    error = _error("from orders group by sum(amount)")
    assert error.code == "ERR-AGGREGATE-IN-GROUP-BY"
    text = str(error)
    assert "SELECT query" not in text and "Start the query with `from`" not in text
    assert "group by" in error.diagnostic.fix and "(" in error.diagnostic.fix


def test_aggregate_in_group_by_names_the_call_it_was_read_as() -> None:
    # `upper` is a function, so `upper (...)` is a call to it.
    error = _error("from orders group by upper (sum(amount))")
    assert error.code == "ERR-AGGREGATE-IN-GROUP-BY"
    assert "SELECT query" not in str(error)
    assert "`upper`" in error.diagnostic.message
    assert "as " in error.diagnostic.fix


def test_aggregate_in_group_by_after_select_still_says_so() -> None:
    error = _error("select * from orders group by region ( sum(amount) as rev )")
    assert "after a SELECT query" in error.diagnostic.message
    assert "Start the query with `from`" in error.diagnostic.fix


@pytest.mark.parametrize(
    ("query", "owner"),
    [
        ("def month(a) = a\nfrom t", "one of ASQL's own functions"),
        ("def limit() = limit 1\nfrom t", "one of ASQL's own pipeline steps"),
        ("def extend() = limit 1\nfrom t", "one of ASQL's own pipeline steps"),
        ("def f(a) = a\ndef f(a) = a + 1\nfrom t", "defined earlier in this query"),
        (
            "def g() = limit 1\ndef g() = limit 2\nfrom t",
            "defined earlier in this query",
        ),
        ("def pct(a, b) = a / b\nfrom t", "a function of the plugin 'acme'"),
        ("def top() = limit 1\nfrom t", "a pipeline step of the plugin 'acme'"),
        ("def margin(a) = a\nfrom t", "defined by the plugin 'acme_defs'"),
        ("def paid() = limit 1\nfrom t", "defined by the plugin 'acme_defs'"),
    ],
)
def test_a_taken_definition_name_says_who_has_it(query: str, owner: str) -> None:
    from asql.core import Plugin

    acme = Plugin("acme")
    acme.function("pct")(lambda a, b: a)
    acme.step("top", writes=())(lambda lowering, query, operands: query)
    defs = Plugin("acme_defs")
    defs.define("def margin(a, b) = a - b\ndef paid() = where status = 'paid'")

    error = _error(query, plugins=[acme, defs])
    assert error.code == "ERR-DEF-NAME-TAKEN"
    assert owner in error.diagnostic.message


def test_an_operator_on_a_keyword_says_what_an_operator_can_start_with() -> None:
    from asql.core import Plugin

    plugin = Plugin("acme")
    plugin.operator("is internal", position="prefix")(lambda operand: operand)
    with pytest.raises(ValueError, match="cannot start with") as raised:
        asql.compile("from t", plugins=[plugin])
    text = str(raised.value)
    assert "operator 'is internal' cannot start with 'is'" in text
    # What to do instead, not only what is wrong.
    assert "first word" in text and "plugin.syntax" in text
    assert "acme" in text


@pytest.mark.parametrize("name", ["year", "month", "week", "quarter", "day"])
def test_aggregate_in_group_by_names_the_function_as_written(name: str) -> None:
    # `year (...)` expands to DATE_TRUNC; the user wrote `year`.
    error = _error(f"from t group by {name} ( sum(x) )")
    assert error.code == "ERR-AGGREGATE-IN-GROUP-BY"
    text = str(error)
    assert "date_trunc" not in text.lower()
    assert f"`{name} (...)` was read as a call to the function `{name}`" in text
    assert f"`group by {name} ( SUM(x) as total )`" in error.diagnostic.fix
    # What the fix says to write compiles.
    assert asql.transpile(f"from t group by {name} ( sum(x) as total )")


def test_the_documented_example_of_aggregate_in_group_by_raises_it() -> None:
    from asql.stdlib.diagnostics.syntax import AGGREGATE_IN_GROUP_BY

    assert "`group by year ( sum(amount) )`" in AGGREGATE_IN_GROUP_BY.doc
    error = _error("from orders group by year ( sum(amount) )")
    assert error.code == "ERR-AGGREGATE-IN-GROUP-BY"


@pytest.mark.parametrize(
    "query",
    [
        "with a as (from t select x) from a group by sum(x)",
        "with a as (select x from t) from a group by sum(x)",
        "with a as (from t select x), b as (from a) from b group by sum(x)",
    ],
)
def test_a_from_first_query_after_a_with_does_not_blame_select(query: str) -> None:
    error = _error(query)
    assert error.code == "ERR-AGGREGATE-IN-GROUP-BY"
    assert "SELECT query" not in str(error)


def test_a_select_first_query_after_a_with_still_does() -> None:
    error = _error(
        "with a as (from t select x) select * from a group by x ( sum(x) as s )"
    )
    assert "after a SELECT query" in error.diagnostic.message
