"""Date literals (`@2025-01-10`) and relative dates (`7 days ago`): what is read as one, and what it compiles to."""

from __future__ import annotations

import pytest

import asql


def compile_(query: str, write: str = "duckdb", **settings: object) -> str:
    return asql.transpile(query, write=write, **settings)[0]


class TestRelativeDateOperand:
    """L4: `7 days ago` is one operand."""

    def test_subtracting_a_relative_date(self):
        sql = compile_("from t select d - 7 days ago as age")
        assert "d - (CURRENT_TIMESTAMP - INTERVAL '7' DAY)" in sql

    def test_comparison_needs_no_parentheses(self):
        assert compile_("from t where d > 7 days ago").endswith(
            "WHERE d > CURRENT_TIMESTAMP - INTERVAL '7' DAY"
        )


class TestDateLiterals:
    """L11: a partial time was read and thrown away."""

    @pytest.mark.parametrize(
        ("literal", "expected"),
        [
            ("@2024-01-15T10", "2024-01-15 10:00:00"),
            ("@2024-01-15T10:30", "2024-01-15 10:30:00"),
            ("@2024-01-15T10:30:15", "2024-01-15 10:30:15"),
        ],
    )
    def test_time_parts(self, literal, expected):
        assert f"CAST('{expected}' AS TIMESTAMP)" in compile_(
            f"from t select {literal} as x"
        )

    @pytest.mark.parametrize(
        "literal", ["@2024-13-45", "@2024-02-30", "@2024-01-15T25:00"]
    )
    def test_impossible_dates_raise(self, literal):
        with pytest.raises(Exception, match="is not a"):
            compile_(f"from t where d > {literal}")


def test_timestamp_literal_is_a_cast_on_postgres() -> None:
    """PostgreSQL has no TIMESTAMP(...) function; the literal must be a cast."""
    sql = asql.transpile("from t where ts < @2024-01-03T06:00:00", write="postgres")[0]
    assert sql == "SELECT * FROM t WHERE ts < CAST('2024-01-03 06:00:00' AS TIMESTAMP)"
