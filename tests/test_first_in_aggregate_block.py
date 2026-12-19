"""`first(x)` in an aggregate block is an aggregate; elsewhere it is a window."""

from __future__ import annotations

import duckdb
import pytest
import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect

from asql.errors import ASQLDialectError

from .fixtures import transpile


# P5 ---------------------------------------------------------------------------
def test_first_in_an_aggregate_block_is_an_aggregate() -> None:
    assert transpile(
        "from t group by customer_id ( first(order_id order by -order_date) as latest, # as n )"
    ) == (
        "SELECT customer_id, ARG_MAX(order_id, order_date) AS latest, COUNT(*) AS n "
        "FROM t GROUP BY customer_id"
    )
    assert (
        transpile(
            "from t group by customer_id ( last(order_id order by -order_date) as earliest )"
        )
        == "SELECT customer_id, ARG_MIN(order_id, order_date) AS earliest FROM t GROUP BY customer_id"
    )
    assert (
        transpile(
            "from t group by customer_id ( arg_max(order_id, order_date) as latest )"
        )
        == "SELECT customer_id, ARG_MAX(order_id, order_date) AS latest FROM t GROUP BY customer_id"
    )


def test_first_in_an_aggregate_block_on_postgres_uses_array_agg() -> None:
    assert transpile(
        "from t group by customer_id ( first(order_id order by -order_date) as latest )",
        dialect="postgres",
    ) == (
        "SELECT customer_id, (ARRAY_AGG(order_id ORDER BY order_date DESC NULLS LAST))[1] "
        "AS latest FROM t GROUP BY customer_id"
    )


@pytest.mark.parametrize("target", ["postgres", "redshift"])
@pytest.mark.parametrize(
    ("call", "wanted"),
    [("first(v order by -k)", 30), ("last(v order by -k)", 10)],
)
def test_the_array_agg_spelling_takes_the_first_element(
    target: str, call: str, wanted: int
) -> None:
    """The subscript is the target's own first index, whatever sqlglot does
    with subscripts (30.41 stopped shifting one it had shifted before, and
    PostgreSQL answered NULL for `[0]`)."""
    sql = transpile(f"from t group by g ( {call} as x )", dialect=target)
    (bracket,) = sqlglot.parse_one(sql, read=target).find_all(exp.Bracket)
    base = Dialect.get_or_raise(target).INDEX_OFFSET
    assert [index.to_py() for index in bracket.expressions] == [base]
    if base == 1:
        # DuckDB counts from 1 as PostgreSQL does and reads this SQL as it is.
        rows = duckdb.sql(
            f"WITH t AS (SELECT * FROM (VALUES (1, 10, 1), (1, 30, 3), (1, 20, 2)) "
            f"AS t(g, v, k)) {sql}"
        ).fetchall()
        assert rows == [(1, wanted)]


def test_first_in_an_aggregate_block_on_mysql_is_refused() -> None:
    with pytest.raises(ASQLDialectError, match="arg_max"):
        transpile(
            "from t group by customer_id ( first(order_id order by -order_date) as latest )",
            dialect="mysql",
        )


def test_first_outside_an_aggregate_block_is_still_a_window() -> None:
    assert transpile("from t select first(x order by y) over g as f") == (
        "SELECT FIRST_VALUE(x) OVER (PARTITION BY g ORDER BY y NULLS FIRST) AS f FROM t"
    )
