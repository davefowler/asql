"""On BigQuery a relative date compared with a DATE or DATETIME counts from today.

`7 days ago` is a TIMESTAMP, and BigQuery has no `DATE >= TIMESTAMP` or
`DATETIME >= TIMESTAMP`. Against a DATE column it means `CURRENT_DATE - 7
days`, against a DATETIME `CURRENT_DATETIME() - 7 days` — what
`relative_date_type="date"` does globally, chosen per comparison from the
column's type. Only ASQL's own relative dates are rewritten; comparing a DATE
with some other TIMESTAMP is left for BigQuery to reject.
"""

from __future__ import annotations

import typing as t
from typing import Any

import pytest
import sqlglot

import asql

SCHEMA: dict[str, Any] = {
    "tables": {
        # `u`: a column whose type the schema does not give.
        "t": {"columns": {"c": "TIMESTAMP", "d": "DATE", "x": "DATETIME", "u": None}},
    }
}


def bigquery(query: str) -> str:
    return asql.transpile(query, write="bigquery", schema=SCHEMA)[0]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        (
            "from t where d >= 7 days ago",
            "SELECT * FROM t WHERE d >= CURRENT_DATE - INTERVAL '7' DAY",
        ),
        (
            "from t where d >= 12 months ago",
            "SELECT * FROM t WHERE d >= CURRENT_DATE - INTERVAL '12' MONTH",
        ),
        (
            "from t where 7 days ago <= d",
            "SELECT * FROM t WHERE CURRENT_DATE - INTERVAL '7' DAY <= d",
        ),
        (
            "from t where d < now()",
            "SELECT * FROM t WHERE d < CURRENT_DATE",
        ),
        (
            "from t where d between 30 days ago and now()",
            "SELECT * FROM t WHERE d BETWEEN CURRENT_DATE - INTERVAL '30' DAY "
            "AND CURRENT_DATE",
        ),
        (
            "from t where x >= 7 days ago",
            "SELECT * FROM t WHERE x >= CURRENT_DATETIME() - INTERVAL '7' DAY",
        ),
        (
            "from t where x < 2 years from now",
            "SELECT * FROM t WHERE x < CURRENT_DATETIME() + INTERVAL '2' YEAR",
        ),
    ],
)
def test_relative_dates_follow_the_compared_column(query: str, expected: str) -> None:
    assert bigquery(query) == expected


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        (
            "from t where c >= 7 days ago",
            "SELECT * FROM t WHERE c >= CURRENT_TIMESTAMP() - INTERVAL '7' DAY",
        ),
        (
            "from t where u >= 7 days ago",
            "SELECT * FROM t WHERE u >= CURRENT_TIMESTAMP() - INTERVAL '7' DAY",
        ),
        ("from t where d >= c", "SELECT * FROM t WHERE d >= c"),
    ],
)
def test_timestamps_unknown_types_and_user_columns_are_untouched(
    query: str, expected: str
) -> None:
    assert bigquery(query) == expected


def test_other_dialects_are_untouched() -> None:
    assert asql.transpile(
        "from t where d >= 7 days ago", write="postgres", schema=SCHEMA
    )[0].endswith("WHERE d >= CURRENT_TIMESTAMP - INTERVAL '7 DAY'")


def compile_one(query: str, write: str = "duckdb", **settings: t.Any) -> str:
    (sql,) = asql.transpile(query, write=write, **settings)
    return sql


def same_sql(actual: str, expected: str, dialect: str = "duckdb") -> bool:
    return sqlglot.parse_one(actual, dialect=dialect) == sqlglot.parse_one(
        expected, dialect=dialect
    )


TYPED: dict[str, t.Any] = {
    "tables": {"t": {"columns": {"id": "INT64", "c": "TIMESTAMP", "d": "DATE"}}}
}


class TestBigQueryRelativeDateTypes:
    """P23: a relative date is a TIMESTAMP, which BigQuery compares with
    neither a DATE nor a DATETIME; the column's type decides how it is
    written."""

    def bigquery(self, query: str, **settings: t.Any) -> str:
        return compile_one(query, write="bigquery", **settings)

    def test_type_is_read_through_a_star_cte(self) -> None:
        """The column kept its schema type only in the SELECT that reads the
        table; one stage later the DATE was compared with a TIMESTAMP."""
        sql = self.bigquery(
            "with recent as (from t where c >= 7 days ago) "
            "from recent where d >= 2 days ago",
            schema=TYPED,
        )
        assert same_sql(
            sql,
            "WITH recent AS (SELECT * FROM t WHERE c >= CURRENT_TIMESTAMP() - "
            "INTERVAL '7' DAY) SELECT * FROM recent WHERE d >= CURRENT_DATE - "
            "INTERVAL '2' DAY",
            dialect="bigquery",
        )

    def test_type_is_read_through_a_pipeline_stage(self) -> None:
        sql = self.bigquery(
            "from t where id > 1 select * where d >= 2 days ago", schema=TYPED
        )
        assert "d >= CURRENT_DATE - INTERVAL '2' DAY" in sql

    def test_calendar_interval_through_a_star_cte(self) -> None:
        """The sibling pass raised `type is unknown` for a typed column."""
        sql = self.bigquery(
            "with r as (from t where id > 1) from r select d - 1 month as a",
            schema=TYPED,
        )
        assert sql.endswith("SELECT d - INTERVAL '1' MONTH AS a FROM r")
