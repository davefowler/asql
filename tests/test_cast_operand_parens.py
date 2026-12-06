"""SQL → ASQL prints `::` after an operand that binds looser in parentheses.

`CAST(a + 1 AS INT)` printed as `a + 1::INT` reads back as
`a + CAST(1 AS INT)`: `::` binds tighter than every operator.
"""

from __future__ import annotations

import pytest
import sqlglot
from sqlglot import exp

import asql


def _to_asql(sql: str) -> str:
    return sqlglot.transpile(sql, read="duckdb", write="asql")[0]


def _select(expression: str) -> str:
    return f"SELECT {expression} AS x FROM t"


def _printed(expression: str) -> str:
    """The ASQL of one select expression, without the `from t select` around it."""
    text = _to_asql(_select(expression))
    assert text.startswith("from t\nselect ")
    assert text.endswith(" AS x")
    return text[len("from t\nselect ") : -len(" AS x")]


def _tree(sql: str) -> exp.Expr:
    """The AST, without the parentheses around a cast's operand: they are how
    ASQL writes `CAST(a + 1 AS INT)`, and change nothing."""
    tree = sqlglot.parse_one(sql, read="duckdb")
    for cast in list(tree.find_all(exp.Cast)):
        while isinstance(cast.this, exp.Paren):
            cast.set("this", cast.this.this)
    return tree


def _round_trips(sql: str) -> None:
    back = asql.transpile(_to_asql(sql), write="duckdb")[0]
    assert _tree(back) == _tree(sql), back


LOOSER = [
    # binary operators
    ("CAST(a + 1 AS DECIMAL(10, 2))", "(a + 1)::DECIMAL(10, 2)"),
    ("CAST(a * b AS INT)", "(a * b)::INT"),
    ("CAST(a || b AS TEXT)", "(a || b)::TEXT"),
    ("CAST(LOWER(a) || 'x' AS TEXT)", "(LOWER(a) || 'x')::TEXT"),
    ("CAST(a AND b AS INT)", "(a AND b)::INT"),
    ("CAST(a > 1 AS INT)", "(a > 1)::INT"),
    ("CAST(a LIKE 'x%' AS INT)", None),
    ("CAST(x BETWEEN 1 AND 2 AS INT)", None),
    ("CAST(a IN (1, 2) AS INT)", None),
    ("CAST(a IS NULL AS INT)", None),
    ("CAST(d - INTERVAL '7' DAY AS DATE)", None),
    ("CAST(a AT TIME ZONE 'UTC' AS DATE)", None),
    # unary operators
    ("CAST(-a AS INT)", "(-a)::INT"),
    ("CAST(-1 AS INT)", "(-1)::INT"),
    ("CAST(NOT a AS INT)", "(NOT a)::INT"),
    # functions ASQL spells as operators
    ("CAST(COALESCE(a, b) AS INT)", "(a ?? b)::INT"),
    ("CAST(COALESCE(f(a), g(b)) AS INT)", "(f(a) ?? g(b))::INT"),
    # nested casts
    ("CAST(CAST(a + 1 AS INT) AS TEXT)", "(a + 1)::INT::TEXT"),
    ("CAST(CAST(a AS INT) + 1 AS TEXT)", "(a::INT + 1)::TEXT"),
    ("CAST(-CAST(a AS INT) AS TEXT)", "(-a::INT)::TEXT"),
]

AS_TIGHT = [
    ("CAST(a AS INT)", "a::INT"),
    ("CAST(t.a AS INT)", "t.a::INT"),
    ("CAST('x' AS DATE)", "'x'::DATE"),
    ("CAST(1 AS TEXT)", "1::TEXT"),
    ("CAST(NULL AS INT)", "NULL::INT"),
    ("CAST(TRUE AS INT)", "TRUE::INT"),
    # function calls
    ("CAST(f(a) AS INT)", "f(a)::INT"),
    ("CAST(LOWER(a) AS TEXT)", "LOWER(a)::TEXT"),
    ("CAST(f(a + 1, g(b)) AS INT)", "f(a + 1, g(b))::INT"),
    ("CAST(SUM(a) AS INT)", "SUM(a)::INT"),
    ("CAST(CURRENT_DATE AS TEXT)", "CURRENT_DATE::TEXT"),
    ("CAST(SUM(a) OVER (PARTITION BY b) AS INT)", "SUM(a) OVER (PARTITION BY b)::INT"),
    # already delimited
    ("CAST((a + 1) AS INT)", "(a + 1)::INT"),
    ("CAST((SELECT 1) AS INT)", "(select 1)::INT"),
    ("CAST(a[1] AS INT)", None),
    ("CAST(CASE WHEN a THEN 1 ELSE 2 END AS INT)", None),
    # nested casts
    ("CAST(CAST(a AS INT) AS TEXT)", "a::INT::TEXT"),
    ("CAST(CAST(CAST(a AS INT) AS TEXT) AS DATE)", "a::INT::TEXT::DATE"),
]


@pytest.mark.parametrize(("expression", "printed"), LOOSER)
def test_looser_operand_is_parenthesized(expression: str, printed: str | None) -> None:
    text = _printed(expression)
    if printed is not None:
        assert text == printed
    assert text.startswith("(")
    _round_trips(_select(expression))


@pytest.mark.parametrize(("expression", "printed"), AS_TIGHT)
def test_tight_operand_gets_no_parentheses(
    expression: str, printed: str | None
) -> None:
    text = _printed(expression)
    if printed is not None:
        assert text == printed
    assert not text.startswith("((")
    _round_trips(_select(expression))


def test_in_a_filter_and_inside_an_expression() -> None:
    _round_trips("SELECT a FROM t WHERE CAST(a + 1 AS INT) > 2")
    _round_trips("SELECT b * CAST(a + 1 AS INT) AS x FROM t")
    _round_trips("SELECT f(CAST(a - b AS DOUBLE)) AS x FROM t")


def test_function_style_needs_none() -> None:
    text = sqlglot.transpile(
        "SELECT CAST(a + 1 AS INT) AS x FROM t",
        read="duckdb",
        write=asql.ASQL(cast="function"),
    )[0]
    assert "CAST(a + 1 AS INT)" in text


def test_asql_text_is_unchanged() -> None:
    # What a user wrote with parentheses keeps exactly one pair.
    query = "from t select (a + 1)::INT as x, -a::INT as y"
    sql = asql.transpile(query, write="duckdb")[0]
    assert sql == "SELECT CAST((a + 1) AS INT) AS x, -CAST(a AS INT) AS y FROM t"
