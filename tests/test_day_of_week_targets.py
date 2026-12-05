"""`day of week` on the targets whose own function is not 0 (Sunday) to 6."""

from __future__ import annotations

import sqlite3

import pytest
import sqlglot

import asql

# 2024-01-07 is a Sunday.
_WEEK = [f"2024-01-{day:02d}" for day in range(7, 14)]


class TestSQLite:
    def test_spelling(self) -> None:
        sql = asql.transpile("from t select day of week d as dow", write="sqlite")[0]
        expected = "SELECT CAST(STRFTIME('%w', d) AS INTEGER) AS dow FROM t"
        assert sqlglot.parse_one(sql, read="sqlite") == sqlglot.parse_one(
            expected, read="sqlite"
        )
        assert "DAY_OF_WEEK" not in sql
        assert "DAYOFWEEK" not in sql

    @pytest.mark.parametrize(
        "form", ["day of week d", "day_of_week(d)", "dayofweek(d)"]
    )
    def test_runs_and_counts_from_sunday(self, form: str) -> None:
        sql = asql.transpile(
            f"from t select d, {form} as dow order by d", write="sqlite"
        )[0]
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE t (d TEXT)")
        con.executemany("INSERT INTO t VALUES (?)", [(day,) for day in _WEEK])
        rows = con.execute(sql).fetchall()
        assert rows == list(zip(_WEEK, range(7), strict=True))
        assert all(isinstance(dow, int) for _, dow in rows)

    def test_filter_runs(self) -> None:
        sql = asql.transpile(
            "from t where day of week d in (0, 6) select d order by d", write="sqlite"
        )[0]
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE t (d TEXT)")
        con.executemany("INSERT INTO t VALUES (?)", [(day,) for day in _WEEK])
        assert con.execute(sql).fetchall() == [("2024-01-07",), ("2024-01-13",)]
