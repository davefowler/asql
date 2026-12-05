"""Parse errors as diagnostics: a code, a position, and still a ParseError.

`tests/diagnostic_cases/syntax.py` holds a query that fires each code; this
file checks the mechanism they share.
"""

from __future__ import annotations

import pytest
import sqlglot
from sqlglot.errors import ParseError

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


def test_a_speculative_parse_still_backtracks() -> None:
    # sqlglot tries `(` as a subquery first and backtracks by catching
    # ParseError; a coded error inside that attempt must not escape it.
    sql = asql.transpile("from t select (a + b) * 2 as c, [x * 2 for x in xs] as d")[0]
    assert "(a + b) * 2" in sql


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
    assert error.diagnostic.message == cause.errors[0]["description"]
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
