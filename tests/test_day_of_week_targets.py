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


class TestSnowflake:
    """DAYOFWEEK follows the session's WEEK_START; DAYOFWEEKISO (1 = Monday
    to 7 = Sunday) does not, and modulo 7 it is 0 (Sunday) to 6."""

    @pytest.mark.parametrize(
        "form", ["day of week d", "day_of_week(d)", "dayofweek(d)"]
    )
    def test_does_not_read_week_start(self, form: str) -> None:
        sql = asql.transpile(f"from t select {form} as dow", write="snowflake")[0]
        expected = "SELECT (DAYOFWEEKISO(d) % 7) AS dow FROM t"
        assert sqlglot.parse_one(sql, read="snowflake") == sqlglot.parse_one(
            expected, read="snowflake"
        )
        assert "DAYOFWEEK(" not in sql

    def test_iso_numbering_modulo_seven_is_sunday_zero(self) -> None:
        # The arithmetic the spelling relies on, with Python's isoweekday
        # standing in for DAYOFWEEKISO (no Snowflake to run it on).
        import datetime

        days = [datetime.date.fromisoformat(day) for day in _WEEK]
        assert [day.isoweekday() % 7 for day in days] == list(range(7))

    def test_binds_as_one_operand(self) -> None:
        sql = asql.transpile(
            "from t where day of week d + 1 = 7 select d", write="snowflake"
        )[0]
        assert "(DAYOFWEEKISO(d) % 7) + 1 = 7" in sql


# =============================================================================
# L10: target spellings
# =============================================================================


class TestDayOfWeek:
    def test_postgres(self) -> None:
        sql = asql.transpile("from t select day of week d as dow", write="postgres")[0]
        assert sql == "SELECT EXTRACT(DOW FROM d) AS dow FROM t"

    def test_redshift(self) -> None:
        sql = asql.transpile("from t select day of week d as dow", write="redshift")[0]
        assert "DAY_OF_WEEK" not in sql
        assert "DOW" in sql

    def test_bigquery(self) -> None:
        sql = asql.transpile("from t select day of week d as dow", write="bigquery")[0]
        # BigQuery counts from 1; `day of week` is 0 (Sunday) to 6 everywhere.
        assert sql == "SELECT (EXTRACT(DAYOFWEEK FROM d) - 1) AS dow FROM t"

    def test_mysql_counts_from_one(self) -> None:
        sql = asql.transpile("from t select day of week d as dow", write="mysql")[0]
        assert sql == "SELECT (DAYOFWEEK(d) - 1) AS dow FROM t"

    def test_function_form(self) -> None:
        sql = asql.transpile("from t select day_of_week(d) as dow", write="postgres")[0]
        assert sql == "SELECT EXTRACT(DOW FROM d) AS dow FROM t"

    def test_function_form_matches_the_operator(self) -> None:
        for write in ("duckdb", "bigquery", "mysql"):
            spoken = asql.transpile("from t select day of week d as dow", write=write)
            for call in ("day_of_week(d)", "dayofweek(d)"):
                called = asql.transpile(f"from t select {call} as dow", write=write)
                assert called == spoken, (write, call)

    def test_sql_that_counts_from_one_says_so_in_asql(self) -> None:
        # MySQL's DAYOFWEEK is 1 (Sunday) to 7; DuckDB's is 0 to 6.
        from_mysql = sqlglot.transpile(
            "SELECT DAYOFWEEK(d) AS dow FROM t", read="mysql", write="asql"
        )[0]
        assert "(DAY_OF_WEEK(d::DATE) + 1)" in from_mysql
        from_duckdb = sqlglot.transpile(
            "SELECT DAYOFWEEK(d) AS dow FROM t", read="duckdb", write="asql"
        )[0]
        assert "DAY_OF_WEEK(d) AS dow" in from_duckdb
        assert asql.transpile(from_mysql, write="mysql")[0] == (
            "SELECT ((DAYOFWEEK(CAST(d AS DATE)) - 1) + 1) AS dow FROM t"
        )

    def test_duckdb_is_unchanged(self) -> None:
        sql = asql.transpile("from t select day of week d as dow", write="duckdb")[0]
        assert sql == "SELECT DAYOFWEEK(d) AS dow FROM t"
