"""`except` before a query is the set operation; before column names it drops them."""

from __future__ import annotations

import pytest
import sqlglot

from .fixtures import transpile


def _tree(sql: str) -> sqlglot.exp.Expr:
    return sqlglot.parse_one(sql, read="duckdb")


# `except` between two queries -------------------------------------------------
@pytest.mark.parametrize(
    ("second", "sql"),
    [
        ("from customers select email", "EXCEPT SELECT email FROM customers"),
        ("select email from customers", "EXCEPT SELECT email FROM customers"),
        ("(from customers select email)", "EXCEPT (SELECT email FROM customers)"),
        ("all from customers select email", "EXCEPT ALL SELECT email FROM customers"),
    ],
)
def test_except_before_a_query_is_the_set_operation(second: str, sql: str) -> None:
    """Like `union` and `intersect`, with no parentheses needed."""
    assert transpile(f"from newsletter select email\nexcept\n{second}") == (
        f"SELECT email FROM newsletter {sql}"
    )


def test_except_before_columns_still_drops_them() -> None:
    dropped = transpile("from users except password_hash, notes", dialect="duckdb")
    assert dropped == "SELECT * EXCLUDE (notes, password_hash) FROM users"
    assert transpile(
        "from users where active except notes limit 3", dialect="duckdb"
    ).startswith("SELECT * EXCLUDE (notes) FROM users")


def test_except_before_doubled_parentheses_asks_for_column_names() -> None:
    """`except ((a))` was taken for the set operation and asked for a query."""
    from asql.errors import ASQLSyntaxError

    with pytest.raises(ASQLSyntaxError, match="column names after `except`"):
        transpile("from t except ((a))")
    with pytest.raises(ASQLSyntaxError, match="column names after `except`"):
        transpile("from t except ((a), b)")
    # A query in two pairs of parentheses is still the set operation.
    assert _tree(transpile("from t except ((from u))")) == _tree(
        "SELECT * FROM t EXCEPT ((SELECT * FROM u))"
    )


def test_except_with_parenthesized_columns_drops_them() -> None:
    """It compiled to `SELECT * FROM users`: the clause was dropped."""
    from asql.errors import ASQLSyntaxError

    assert transpile("from users except (password_hash, notes)", dialect="duckdb") == (
        "SELECT * EXCLUDE (notes, password_hash) FROM users"
    )
    with pytest.raises(ASQLSyntaxError, match="ERR-MISSING-NAME"):
        transpile("from users except upper(name)")
