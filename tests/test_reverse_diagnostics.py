"""SQL → ASQL errors have codes, through `sqlglot.transpile` as through
`asql.compile` (which `tests/test_diagnostics.py` covers)."""

from __future__ import annotations

import pytest
import sqlglot

from asql.errors import ASQLCompilationError

from .diagnostic_cases import reverse

# Not a clause with no spelling: text that would read as another query.
_NOT_A_CLAUSE = {"ERR-ASQL-NOT-READ-BACK"}


def test_text_that_reads_as_another_query_is_refused_with_what_differs() -> None:
    case = reverse.CASES["ERR-ASQL-NOT-READ-BACK"]
    with pytest.raises(ASQLCompilationError) as raised:
        sqlglot.transpile(str(case["sql"]), read=str(case["read"]), write="asql")
    error = raised.value
    assert error.code == "ERR-ASQL-NOT-READ-BACK"
    assert error.diagnostic is not None
    assert error.diagnostic.fields["why"] in error.diagnostic.message


@pytest.mark.parametrize("code", sorted(set(reverse.CASES) - _NOT_A_CLAUSE))
def test_code_fires_from_sqlglot_transpile(code: str) -> None:
    case = reverse.CASES[code]
    with pytest.raises(ASQLCompilationError) as raised:
        sqlglot.transpile(str(case["sql"]), read=str(case["read"]), write="asql")
    error = raised.value
    assert error.code == code
    assert error.diagnostic is not None
    # The clause is named, and the fix is the advice for that clause.
    assert error.diagnostic.fields["clause"] in error.diagnostic.message
    assert error.diagnostic.fix
    assert "no ASQL spelling" in str(error)


def test_the_error_says_where_in_the_sql() -> None:
    with pytest.raises(ASQLCompilationError) as raised:
        sqlglot.transpile(
            "SELECT *\nFROM a\nSEMI JOIN b ON a.id = b.id", read="duckdb", write="asql"
        )
    span = raised.value.diagnostic.span  # type: ignore[union-attr]
    assert span is not None and span.line == 3
