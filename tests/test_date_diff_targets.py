"""`*_since` / `*_until` on every target: they compile, and count whole units.

`weeks_since(x)` is the whole weeks elapsed (10 days is 1), as it is on
PostgreSQL. A target whose own week difference counts something else
(BigQuery's DATE_DIFF counts the Sundays crossed) gets whole days divided by 7.
"""

from __future__ import annotations

import sqlite3

import pytest
import sqlglot

import asql
from asql.errors import ASQLDialectError

TARGETS = ("duckdb", "postgres", "redshift", "snowflake", "bigquery", "mysql", "sqlite")
UNITS = ("second", "minute", "hour", "day", "week", "month", "year")
DIRECTIONS = ("since", "until")


def _compile(expression: str, write: str) -> str:
    return asql.transpile(f"from t select {expression} as n", write=write)[0]


class TestEveryFunctionCompilesOnEveryTarget:
    """A sqlglot release that stops printing one of these fails here, by name."""

    @pytest.mark.parametrize("write", TARGETS)
    @pytest.mark.parametrize("direction", DIRECTIONS)
    @pytest.mark.parametrize("unit", UNITS)
    def test_compiles(self, unit: str, direction: str, write: str) -> None:
        forms = (
            f"{unit}s_{direction}(c)",
            f"{unit}_{direction}(c)",
            f"{unit}s {direction} c",
            f"{unit}s_{direction}_c",
        )
        compiled = []
        for form in forms:
            try:
                compiled.append(_compile(form, write))
            except ASQLDialectError as error:
                pytest.fail(f"`{form}` does not compile for {write}: {error}")
        # One meaning, however it is written.
        assert len(set(compiled)) == 1, compiled
        # And SQL the target's own grammar reads.
        sqlglot.parse_one(compiled[0], read=write)

    def test_the_registry_has_no_other_date_difference(self) -> None:
        names = {
            name.lower()
            for function in asql.ASQL.REGISTRY.describe()["functions"]
            for name in (function["name"], *function["aliases"])
            if name.lower().endswith(("_since", "_until"))
        }
        expected = {
            f"{unit}{plural}_{direction}"
            for unit in UNITS
            for plural in ("", "s")
            for direction in DIRECTIONS
        }
        assert names <= expected, names - expected
        assert {f"{unit}s_{d}" for unit in UNITS for d in DIRECTIONS} <= names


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


class TestSQLiteWeeks:
    """SQLite has no week difference; the compiled SQL runs on sqlite3."""

    def _run(self, expression: str, shift: str) -> int:
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE t (c TEXT)")
        con.execute(f"INSERT INTO t VALUES (datetime('now', {shift}))")
        value = con.execute(_compile(expression, "sqlite")).fetchone()[0]
        assert isinstance(value, int)
        return value

    @pytest.mark.parametrize(
        ("shift", "weeks"),
        [
            ("'-6 days', '-23 hours'", 0),
            ("'-7 days', '-1 hours'", 1),
            ("'-10 days'", 1),
            ("'-20 days', '-1 hours'", 2),
            ("'-21 days', '-1 hours'", 3),
        ],
    )
    def test_since_counts_whole_weeks(self, shift: str, weeks: int) -> None:
        assert self._run("weeks_since(c)", shift) == weeks

    @pytest.mark.parametrize(
        ("shift", "weeks"),
        [("'+6 days'", 0), ("'+10 days', '+1 hours'", 1), ("'+15 days'", 2)],
    )
    def test_until_counts_whole_weeks(self, shift: str, weeks: int) -> None:
        assert self._run("weeks_until(c)", shift) == weeks

    def test_agrees_with_days(self) -> None:
        shift = "'-17 days', '-1 hours'"
        assert self._run("days_since(c)", shift) == 17
        assert self._run("weeks_since(c)", shift) == 2


class TestMySQLUnits:
    """MySQL's DATEDIFF(a, b) is days, whatever the unit asked for."""

    @pytest.mark.parametrize("unit", [u for u in UNITS if u != "day"])
    def test_since_keeps_its_unit(self, unit: str) -> None:
        sql = _compile(f"{unit}s_since(c)", "mysql")
        expected = (
            f"SELECT TIMESTAMPDIFF({unit.upper()}, c, CURRENT_TIMESTAMP()) AS n FROM t"
        )
        assert sqlglot.parse_one(sql, read="mysql") == sqlglot.parse_one(
            expected, read="mysql"
        )
        assert "DATEDIFF(CURRENT_TIMESTAMP(), c)" not in sql

    @pytest.mark.parametrize("unit", [u for u in UNITS if u != "day"])
    def test_until_keeps_its_unit(self, unit: str) -> None:
        sql = _compile(f"{unit}s_until(c)", "mysql")
        assert f"TIMESTAMPDIFF({unit.upper()}, CURRENT_TIMESTAMP(), c)" in sql

    def test_units_differ(self) -> None:
        compiled = {_compile(f"{unit}s_since(c)", "mysql") for unit in UNITS}
        assert len(compiled) == len(UNITS)

    def test_days_are_datediff(self) -> None:
        assert "DATEDIFF(CURRENT_TIMESTAMP(), c)" in _compile("days_since(c)", "mysql")


class TestUnitsDifferOnEveryTarget:
    @pytest.mark.parametrize("write", TARGETS)
    def test_no_two_units_compile_to_the_same_sql(self, write: str) -> None:
        compiled = {_compile(f"{unit}s_since(c)", write) for unit in UNITS}
        assert len(compiled) == len(UNITS)
