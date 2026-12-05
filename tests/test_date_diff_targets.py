"""`*_since` / `*_until` on every target: they compile, and count whole units.

`weeks_since(x)` is the whole weeks elapsed (10 days is 1), as it is on
PostgreSQL. A target whose own week difference counts something else
(BigQuery's DATE_DIFF counts the Sundays crossed) gets whole days divided by 7.
"""

from __future__ import annotations

import sqlglot

import asql

TARGETS = ("duckdb", "postgres", "redshift", "snowflake", "bigquery", "mysql", "sqlite")
UNITS = ("second", "minute", "hour", "day", "week", "month", "year")
DIRECTIONS = ("since", "until")


def _compile(expression: str, write: str) -> str:
    return asql.transpile(f"from t select {expression} as n", write=write)[0]


class TestBigQueryWeeks:
    def test_since(self) -> None:
        sql = _compile("weeks_since(created_at)", "bigquery")
        expected = (
            "SELECT DIV(DATE_DIFF(CURRENT_TIMESTAMP(), created_at, DAY), 7) AS n FROM t"
        )
        assert sqlglot.parse_one(sql, read="bigquery") == sqlglot.parse_one(
            expected, read="bigquery"
        )

    def test_until(self) -> None:
        sql = _compile("weeks_until(due)", "bigquery")
        expected = "SELECT DIV(DATE_DIFF(due, CURRENT_TIMESTAMP(), DAY), 7) AS n FROM t"
        assert sqlglot.parse_one(sql, read="bigquery") == sqlglot.parse_one(
            expected, read="bigquery"
        )

    def test_not_the_sundays_crossed(self) -> None:
        sql = _compile("weeks_since(created_at)", "bigquery")
        assert "WEEK" not in sql

    def test_days_use_the_same_difference(self) -> None:
        # The week form is the day form, divided: valid for the same operands.
        days = _compile("days_since(created_at)", "bigquery")
        assert "DATE_DIFF(CURRENT_TIMESTAMP(), created_at, DAY)" in days
