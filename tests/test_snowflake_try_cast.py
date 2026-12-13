"""Snowflake's TRY_CAST takes text only; `try_cast` must stay a TRY_CAST."""

from __future__ import annotations

import pytest
import sqlglot
from sqlglot import exp

import asql


def _snowflake(query: str) -> str:
    return asql.transpile(query, write="snowflake")[0]


def _same(sql: str, expected: str) -> bool:
    return sqlglot.parse_one(sql, read="snowflake") == sqlglot.parse_one(
        expected, read="snowflake"
    )


def test_operand_of_unknown_type_is_cast_to_text() -> None:
    sql = _snowflake("from t select try_cast(a as int) as b")
    assert _same(sql, "SELECT TRY_CAST(CAST(a AS VARCHAR) AS INT) AS b FROM t")


@pytest.mark.parametrize(
    "query",
    [
        "from t select try_cast(a as int) as b",
        "from t select try_cast(a + 1 as int) as b",
        "from t select try_cast(d as date) as b where try_cast(c as float) > 1",
        "from t select coalesce(try_cast(a as int), 0) as b",
        "from t group by try_cast(a as int) as b (count(*) as n)",
    ],
)
def test_never_a_plain_cast(query: str) -> None:
    tree = sqlglot.parse_one(_snowflake(query), read="snowflake")
    try_casts = list(tree.find_all(exp.TryCast))
    assert try_casts
    for try_cast in try_casts:
        assert try_cast.this.is_type(*exp.DataType.TEXT_TYPES) or isinstance(
            try_cast.this, exp.Cast
        )
    # Every other cast is the operand of a TRY_CAST, to text.
    for cast in tree.find_all(exp.Cast):
        if not isinstance(cast, exp.TryCast):
            assert isinstance(cast.parent, exp.TryCast)
            assert cast.to.is_type(*exp.DataType.TEXT_TYPES)


@pytest.mark.parametrize(
    ("operand", "printed"),
    [
        ("'12'", "'12'"),
        ("a::text", "CAST(a AS VARCHAR)"),
        ("a::varchar", "CAST(a AS VARCHAR)"),
        ("a || 'x'", "a || 'x'"),
    ],
)
def test_text_operand_is_left_alone(operand: str, printed: str) -> None:
    sql = _snowflake(f"from t select try_cast({operand} as int) as b")
    assert _same(sql, f"SELECT TRY_CAST({printed} AS INT) AS b FROM t")


def test_other_targets_are_unchanged() -> None:
    query = "from t select try_cast(a as int) as b"
    assert asql.transpile(query, write="duckdb")[0] == (
        "SELECT TRY_CAST(a AS INT) AS b FROM t"
    )
    assert "SAFE_CAST(a AS INT64)" in asql.transpile(query, write="bigquery")[0]


def test_plain_cast_is_still_a_plain_cast() -> None:
    assert _same(
        _snowflake("from t select a::int as b"), "SELECT CAST(a AS INT) AS b FROM t"
    )
