"""Date differences on every target: they compile, and to SQL that means the
whole units elapsed.

DuckDB, SQLite and PostgreSQL run the compiled SQL against a matrix of
instants in `tests/execution/test_date_diff_matrix.py`. Snowflake, Redshift,
BigQuery and MySQL are not available here, so their SQL is compared, as a
parsed tree, with a form whose meaning is argued from each database's
documentation in the comments below.
"""

from __future__ import annotations

import typing as t

import duckdb
import pytest
import sqlglot
from sqlglot import exp

import asql
from asql import date_differences
from asql.errors import ASQLCompilationError, ASQLDialectError
from asql.stdlib.targets import date_diff

TARGETS = tuple(sorted(date_diff.WHOLE_UNITS))
UNITS = ("second", "minute", "hour", "day", "week", "month", "quarter", "year")
DIRECTIONS = ("since", "until")
SECONDS = {"minute": 60, "hour": 3600, "day": 86400, "week": 604800}


def _compile(expression: str, write: str) -> str:
    return asql.transpile(f"from t select {expression} as n", write=write)[0]


def _expression(expression: str, write: str) -> str:
    """The compiled SQL of the expression alone."""
    return (
        _compile(expression, write).removeprefix("SELECT ").removesuffix(" AS n FROM t")
    )


def _same(sql: str, expected: str, dialect: str) -> None:
    assert sqlglot.parse_one(sql, read=dialect) == sqlglot.parse_one(
        f"SELECT {expected} AS n FROM t", read=dialect
    ), sql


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
            f"datediff(now(), c, {unit})"
            if direction == "since"
            else f"datediff(c, now(), {unit})",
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

    @pytest.mark.parametrize("write", TARGETS)
    def test_no_two_units_compile_to_the_same_sql(self, write: str) -> None:
        compiled = {_compile(f"{unit}s_since(c)", write) for unit in UNITS}
        assert len(compiled) == len(UNITS)


class TestWrittenForms:
    """`datediff(end, start, unit)` is the two-instant form; the unit-first
    order of DuckDB and Snowflake is read too."""

    @pytest.mark.parametrize("write", TARGETS)
    @pytest.mark.parametrize(
        "form",
        [
            "datediff(e, s, month)",
            "datediff(e, s, MONTH)",
            "datediff(e, s, months)",
            "date_diff(e, s, month)",
            "date_diff('month', s, e)",
            "datediff('month', s, e)",
            "datediff(month, s, e)",
        ],
    )
    def test_one_meaning(self, form: str, write: str) -> None:
        assert _compile(form, write) == _compile("datediff(e, s, month)", write)

    @pytest.mark.parametrize("write", TARGETS)
    def test_no_unit_is_days(self, write: str) -> None:
        assert _compile("datediff(e, s)", write) == _compile(
            "datediff(e, s, day)", write
        )

    @pytest.mark.parametrize("write", ["postgres", "duckdb", "sqlite", "mysql"])
    def test_the_unit_string_is_not_an_operand(self, write: str) -> None:
        # It was: AGE(CAST('day' AS TIMESTAMP), ...) on PostgreSQL.
        sql = _compile("date_diff('day', s, e)", write)
        tree = sqlglot.parse_one(sql, read=write)
        assert not any(
            isinstance(cast.this, exp.Literal) for cast in tree.find_all(exp.Cast)
        )

    def test_wrong_number_of_arguments(self) -> None:
        with pytest.raises(ASQLCompilationError, match="datediff"):
            _compile("datediff(e)", "duckdb")

    def test_a_unit_asql_does_not_define_is_the_targets_own(self) -> None:
        _same(
            _compile("date_diff('decade', s, e)", "snowflake"),
            "DATEDIFF(DECADE, s, e)",
            "snowflake",
        )

    def test_duckdb_date_sub_round_trips(self) -> None:
        # What ASQL compiles a difference to on DuckDB reads back as one.
        compiled = _compile("datediff(e, s, day)", "duckdb")
        text = sqlglot.transpile(compiled, read="duckdb", write="asql")[0]
        assert asql.transpile(text, write="duckdb")[0] == compiled


# What the later instant lacks of a whole month, on a target whose DATEDIFF
# counts boundaries: the position of each instant in its own month, compared.
def _incomplete(end: str, start: str, part: t.Callable[[str], str]) -> str:
    return (
        f"CASE WHEN {end} > {start} AND {part(end)} < {part(start)} THEN 1 "
        f"WHEN {end} < {start} AND {part(end)} > {part(start)} THEN -1 ELSE 0 END"
    )


class TestSnowflakeAndRedshift:
    """DATEDIFF counts the boundaries of the part that are crossed.

    Snowflake's DATEDIFF reference says only the given part and the larger
    ones are compared, so `DATEDIFF(year, '2020-12-31', '2021-01-01')` is 1
    and `DATEDIFF(month, '2021-01-31', '2021-02-01')` is 1. Redshift's says
    DATEDIFF returns the number of date part boundaries crossed between the
    two expressions. (Paraphrased from the references; not run here.)

    So in SECOND it is the elapsed seconds (to the sub-second remainder), and
    the larger fixed-length units are that divided and truncated: Snowflake's
    `/` on integers is a decimal quotient and TRUNC drops the fraction toward
    zero; sqlglot's Redshift division casts to DOUBLE PRECISION first, TRUNC
    does the same there, and the result is cast back to the BIGINT that
    Redshift's DATEDIFF returns. In MONTH it is the month boundaries crossed,
    which is one too many (too few, backwards) exactly when the later instant
    is earlier in its month than the other is in its own; the position in the
    month is `DATEDIFF(MICROSECOND, DATE_TRUNC('MONTH', x), x)`, an exact
    count at that grain. Whole years are whole months over 12.
    """

    @staticmethod
    def _part(x: str) -> str:
        return f"DATEDIFF(MICROSECOND, DATE_TRUNC('MONTH', {x}), {x})"

    def _months(self) -> str:
        return f"(DATEDIFF(MONTH, s, e) - {_incomplete('e', 's', self._part)})"

    @pytest.mark.parametrize("write", ["snowflake", "redshift"])
    def test_seconds(self, write: str) -> None:
        _same(
            _compile("datediff(e, s, second)", write), "DATEDIFF(SECOND, s, e)", write
        )

    @pytest.mark.parametrize("unit", list(SECONDS))
    def test_snowflake_elapsed_units(self, unit: str) -> None:
        _same(
            _compile(f"datediff(e, s, {unit})", "snowflake"),
            f"TRUNC(DATEDIFF(SECOND, s, e) / {SECONDS[unit]})",
            "snowflake",
        )

    @pytest.mark.parametrize("unit", list(SECONDS))
    def test_redshift_elapsed_units(self, unit: str) -> None:
        _same(
            _compile(f"datediff(e, s, {unit})", "redshift"),
            "CAST(TRUNC(CAST(DATEDIFF(SECOND, s, e) AS DOUBLE PRECISION) "
            f"/ {SECONDS[unit]}) AS BIGINT)",
            "redshift",
        )

    @pytest.mark.parametrize("write", ["snowflake", "redshift"])
    def test_months(self, write: str) -> None:
        _same(_compile("datediff(e, s, month)", write), self._months(), write)

    def test_snowflake_years(self) -> None:
        _same(
            _compile("datediff(e, s, year)", "snowflake"),
            f"TRUNC({self._months()} / 12)",
            "snowflake",
        )

    def test_redshift_years(self) -> None:
        _same(
            _compile("datediff(e, s, year)", "redshift"),
            f"CAST(TRUNC(CAST({self._months()} AS DOUBLE PRECISION) / 12) AS BIGINT)",
            "redshift",
        )

    @pytest.mark.parametrize("write", ["snowflake", "redshift"])
    def test_no_boundary_count_in_a_larger_unit(self, write: str) -> None:
        for unit in ("minute", "hour", "day", "week", "year"):
            sql = _compile(f"{unit}s_since(c)", write)
            assert f"DATEDIFF({unit.upper()}," not in sql

    def test_against_now(self) -> None:
        _same(
            _compile("days_since(c)", "snowflake"),
            "TRUNC(DATEDIFF(SECOND, c, CURRENT_TIMESTAMP()) / 86400)",
            "snowflake",
        )
        _same(
            _compile("days_until(c)", "redshift"),
            "CAST(TRUNC(CAST(DATEDIFF(SECOND, GETDATE(), c) AS DOUBLE PRECISION) "
            "/ 86400) AS BIGINT)",
            "redshift",
        )


class TestBigQuery:
    """One DIFF function per operand type, so the operands are cast.

    TIMESTAMP_DIFF(a, b, SECOND): the seconds between two TIMESTAMPs (a
    TIMESTAMP is an absolute instant, so there is no boundary other than the
    second itself). `DIV(x, y)` is integer division, which truncates toward
    zero. CAST(x AS TIMESTAMP) and CAST(x AS DATETIME) accept DATE, DATETIME,
    TIMESTAMP and STRING.

    DATETIME_DIFF(a, b, part) counts the part boundaries between the two
    values (the reference's example: two values a day apart on either side
    of a new year give 1 in YEAR). In MONTH that is the boundary count the month
    rule starts from, and in MICROSECOND from `DATETIME_TRUNC(x, MONTH)` it
    is the position in the month. `DATE_DIFF(..., WEEK)`, which counts
    Sundays, is not used.
    """

    SECONDS_DIFF = "TIMESTAMP_DIFF(CAST(e AS TIMESTAMP), CAST(s AS TIMESTAMP), SECOND)"

    @staticmethod
    def _part(x: str) -> str:
        return (
            f"DATETIME_DIFF(CAST({x} AS DATETIME), "
            f"DATETIME_TRUNC(CAST({x} AS DATETIME), MONTH), MICROSECOND)"
        )

    def _months(self) -> str:
        incomplete = _incomplete(
            "CAST(e AS DATETIME)",
            "CAST(s AS DATETIME)",
            lambda x: self._part(x.removeprefix("CAST(").removesuffix(" AS DATETIME)")),
        )
        return (
            "(DATETIME_DIFF(CAST(e AS DATETIME), CAST(s AS DATETIME), MONTH) - "
            f"{incomplete})"
        )

    def test_seconds(self) -> None:
        _same(
            _compile("datediff(e, s, second)", "bigquery"),
            self.SECONDS_DIFF,
            "bigquery",
        )

    @pytest.mark.parametrize("unit", list(SECONDS))
    def test_elapsed_units(self, unit: str) -> None:
        _same(
            _compile(f"datediff(e, s, {unit})", "bigquery"),
            f"DIV({self.SECONDS_DIFF}, {SECONDS[unit]})",
            "bigquery",
        )

    def test_months(self) -> None:
        _same(_compile("datediff(e, s, month)", "bigquery"), self._months(), "bigquery")

    def test_years(self) -> None:
        _same(
            _compile("datediff(e, s, year)", "bigquery"),
            f"DIV({self._months()}, 12)",
            "bigquery",
        )

    def test_weeks_compile_and_do_not_count_sundays(self) -> None:
        sql = _compile("weeks_since(created_at)", "bigquery")
        _same(
            sql,
            "DIV(TIMESTAMP_DIFF(CURRENT_TIMESTAMP(), "
            "CAST(created_at AS TIMESTAMP), SECOND), 604800)",
            "bigquery",
        )
        assert "WEEK" not in sql

    def test_in_a_filter(self) -> None:
        sql = asql.transpile("from t where days_since(c) > 3", write="bigquery")[0]
        assert (
            "TIMESTAMP_DIFF(CURRENT_TIMESTAMP(), CAST(c AS TIMESTAMP), SECOND)" in sql
        )


class TestMySQL:
    """TIMESTAMPDIFF(unit, start, end) is the whole units from start to end.

    MySQL's manual: it returns the second expression minus the first as an
    integer in the given unit, and a DATE operand is taken as a datetime at
    00:00:00. It counts complete units (paraphrased; not run here): `TIMESTAMPDIFF(MONTH, '2012-05-31', '2012-06-30')`
    is 0 (the month difference less one when the end's day and time are
    before the start's), `TIMESTAMPDIFF(DAY, ...)` is elapsed seconds over
    86400, and a negative result is the same count negated.

    `DATEDIFF(a, b)`, which sqlglot prints for every unit, is the calendar
    dates crossed: 23:59 to 00:01 is 1 day.
    """

    @pytest.mark.parametrize("unit", UNITS)
    def test_every_unit(self, unit: str) -> None:
        _same(
            _compile(f"datediff(e, s, {unit})", "mysql"),
            f"TIMESTAMPDIFF({unit.upper()}, s, e)",
            "mysql",
        )

    @pytest.mark.parametrize("unit", UNITS)
    def test_against_now(self, unit: str) -> None:
        since = _compile(f"{unit}s_since(c)", "mysql")
        until = _compile(f"{unit}s_until(c)", "mysql")
        assert f"TIMESTAMPDIFF({unit.upper()}, c, CURRENT_TIMESTAMP())" in since
        assert f"TIMESTAMPDIFF({unit.upper()}, CURRENT_TIMESTAMP(), c)" in until

    def test_no_datediff(self) -> None:
        for unit in UNITS:
            assert " DATEDIFF(" not in _compile(f"{unit}s_since(c)", "mysql")
        assert " DATEDIFF(" not in _compile("datediff(e, s)", "mysql")


class TestPostgres:
    """Executed in tests/execution; this holds the shape of the SQL."""

    @pytest.mark.parametrize("unit", ["second", *SECONDS])
    @pytest.mark.parametrize("direction", DIRECTIONS)
    def test_truncates_before_the_cast(self, unit: str, direction: str) -> None:
        sql = _compile(f"{unit}s_{direction}(c)", "postgres")
        cast = sqlglot.parse_one(sql, read="postgres").find(exp.Cast)
        assert cast is not None
        assert cast.to.is_type("bigint")
        assert cast.this.sql("postgres").startswith("TRUNC("), sql
        if unit != "second":
            assert f"/ {SECONDS[unit]})" in sql

    def test_months_and_years_read_age(self) -> None:
        assert "AGE(" in _compile("months_since(c)", "postgres")
        assert "AGE(" in _compile("years_since(c)", "postgres")

    def test_no_unit_truncates_like_days(self) -> None:
        assert _compile("date_diff(a, b)", "postgres") == _compile(
            "datediff(a, b, day)", "postgres"
        )
        assert "TRUNC(" in _compile("date_diff(a, b)", "postgres")


class TestDuckDBSpelling:
    """Executed in tests/execution; this holds which function is used."""

    @pytest.mark.parametrize("unit", ["second", *SECONDS])
    def test_elapsed_units_are_date_sub(self, unit: str) -> None:
        # DATE_SUB counts complete units; DATE_DIFF counts boundaries.
        assert _compile(f"datediff(e, s, {unit})", "duckdb") == (
            f"SELECT DATE_SUB('{unit.upper()}', s, e) AS n FROM t"
        )

    def test_date_sub_alone_is_not_the_month_rule(self) -> None:
        # Why months are spelled out: DuckDB counts Jan 31 → Feb 29 as a
        # month, because Feb 29 is the last day of its month.
        con = duckdb.connect()
        native = con.execute(
            "SELECT DATE_SUB('MONTH', DATE '2024-01-31', DATE '2024-02-29')"
        ).fetchone()
        assert native == (1,)
        con.execute(
            "CREATE TABLE t AS SELECT DATE '2024-01-31' AS s, DATE '2024-02-29' AS e"
        )
        assert con.execute(_compile("datediff(e, s, month)", "duckdb")).fetchone() == (
            0,
        )


REPEATING = ("duckdb", "snowflake", "redshift", "bigquery", "sqlite")


class TestRepeatedOperands:
    """Months and years write each operand several times on most targets."""

    @pytest.mark.parametrize("write", TARGETS)
    @pytest.mark.parametrize("unit", ["month", "year"])
    def test_now_and_a_column_compile(self, unit: str, write: str) -> None:
        sqlglot.parse_one(_compile(f"{unit}s_since(c)", write), read=write)
        sqlglot.parse_one(_compile(f"datediff(e, s, {unit})", write), read=write)

    @pytest.mark.parametrize("write", TARGETS)
    def test_a_deterministic_expression_is_repeated_as_written(
        self, write: str
    ) -> None:
        # Same value each time: repetition costs time, not meaning.
        sql = _compile("datediff(coalesce(e, f), s + 1, month)", write)
        tree = sqlglot.parse_one(sql, read=write)
        coalesces = len(list(tree.find_all(exp.Coalesce)))
        # Twice more where the months come from the year and month numbers.
        numbered = ("athena", "presto", "trino", "oracle")
        expected = {
            "mysql": 1,
            "postgres": 2,
            # The place in the month is one call of each, as text.
            "clickhouse": 5,
            **dict.fromkeys(("sqlite", "spark", "databricks"), 6),
            **dict.fromkeys(numbered, 8),
        }
        assert coalesces == expected.get(write, 7)

    @pytest.mark.parametrize("write", [*REPEATING, "postgres"])
    @pytest.mark.parametrize(
        ("operand", "reason"),
        [
            ("(from u select max(d))", "a subquery"),
            ("d + random()", "a different value each time"),
            ("uuid()", "a different value each time"),
        ],
    )
    def test_an_operand_that_cannot_be_repeated_is_refused(
        self, write: str, operand: str, reason: str
    ) -> None:
        with pytest.raises(ASQLDialectError) as raised:
            _compile(f"datediff({operand}, s, month)", write)
        message = str(raised.value)
        assert f"A difference in months on {write}" in message
        assert reason in message
        assert raised.value.code == "ERR-TARGET-EVALUATES-TWICE"

    @pytest.mark.parametrize("write", REPEATING)
    def test_years_too(self, write: str) -> None:
        with pytest.raises(ASQLDialectError, match="difference in years"):
            _compile("datediff(e, (from u select max(d)), year)", write)

    @pytest.mark.parametrize("write", TARGETS)
    def test_units_that_write_each_operand_once_take_anything(self, write: str) -> None:
        for unit in ("second", "hour", "day", "week"):
            _compile(f"datediff((from u select max(d)), s, {unit})", write)

    def test_mysql_writes_each_operand_once(self) -> None:
        _compile("datediff((from u select max(d)), s, month)", "mysql")
        _compile("datediff((from u select max(d)), s, year)", "mysql")

    def test_naming_it_first_compiles(self) -> None:
        sql = asql.transpile(
            "from t select *, (from u select max(d)) as last "
            "select datediff(last, s, month) as n",
            write="duckdb",
        )[0]
        assert sql.count("FROM u") == 1


NESTED = [
    "datediff(e, datediff(e, s, day) >= 1 ? s : e, hour)",
    "datediff(e, datediff(e, s, month) >= 1 ? s : e, day)",
    "months_since(days_since(d) > 3 ? d : s)",
    "datediff(e, s, month) - datediff(e, s, year) * 12",
    "datediff(e, s + datediff(e, datediff(f, s, week) > 2 ? s : f, day), year)",
    "from t where days_since(d) > 3 select hours_until(e) as n",
]


class TestNestedDifferences:
    """A difference inside another's operand is a whole-unit difference too."""

    @staticmethod
    def _passed(query: str, write: str) -> exp.Expr:
        if not query.startswith("from"):
            query = f"from t select {query} as n"
        tree = sqlglot.parse_one(query, read="asql")
        return date_diff.transform_whole_unit_differences(tree, write)

    @pytest.mark.parametrize("write", TARGETS)
    @pytest.mark.parametrize("query", NESTED)
    def test_no_difference_is_left_untreated(self, query: str, write: str) -> None:
        tree = self._passed(query, write)
        left = [
            node.sql(dialect=write)
            for node in tree.find_all(exp.DateDiff)
            if not date_diff.is_native(node)
        ]
        assert not left

    @pytest.mark.parametrize("write", TARGETS)
    def test_the_pass_changes_nothing_the_second_time(self, write: str) -> None:
        for query in NESTED:
            once = self._passed(query, write)
            text = once.sql(dialect=write)
            again = date_diff.transform_whole_unit_differences(once, write)
            assert again.sql(dialect=write) == text

    def test_the_inner_difference_is_the_one_the_target_gets(self) -> None:
        inner = _expression("datediff(e, s, day)", "duckdb")
        outer = _expression(NESTED[0], "duckdb")
        assert inner == "DATE_SUB('DAY', s, e)"
        assert outer == f"DATE_SUB('HOUR', CASE WHEN {inner} >= 1 THEN s ELSE e END, e)"

    @pytest.mark.parametrize("write", ["snowflake", "redshift", "bigquery", "mysql"])
    def test_the_targets_not_executed_here(self, write: str) -> None:
        # The inner difference's SQL, as compiled on its own, is what stands
        # inside the outer one, each time the outer one writes its operand.
        inner = _expression("datediff(e, s, day)", write)
        for outer_unit, times in (("hour", 1), ("month", None)):
            outer = _expression(
                f"datediff(e, datediff(e, s, day) >= 1 ? s : e, {outer_unit})", write
            )
            assert f"{inner} >= 1" in outer
            if times is not None:
                assert outer.count(f"{inner} >= 1") == times
            tree = sqlglot.parse_one(outer, read=write)
            conditions = [
                node.this.sql(dialect=write)
                for node in tree.find_all(exp.GTE)
                if node.expression.sql() == "1"
            ]
            assert conditions
            assert set(conditions) == {inner}


class TestWhichArgumentIsTheUnit:
    """By position and arity; a call that could be read two ways is refused."""

    @pytest.mark.parametrize(
        ("written", "same_as"),
        [
            ("datediff(e, s, day)", "datediff(e, s, 'day')"),
            ("datediff(e, s, days)", "datediff(e, s, 'day')"),
            ("datediff(day, s, e)", "datediff(e, s, 'day')"),
            ("datediff('day', s, e)", "datediff(e, s, 'day')"),
            ("datediff('dd', s, e)", "datediff(e, s, 'day')"),
            ("date_diff('mons', s, e)", "datediff(e, s, 'month')"),
            # A string is the unit; the bare word beside it is a column.
            ("datediff('day', s, quarter)", "datediff(t.quarter, s, 'day')"),
            ("datediff(day, s, 'month')", "datediff(t.day, s, 'month')"),
            # One-letter names are columns: `s` and `d` here are not units.
            ("datediff(d, s, day)", "datediff(t.d, t.s, 'day')"),
            ("datediff(day, s, d)", "datediff(t.d, t.s, 'day')"),
            # An abbreviation is a unit as a string, in either place.
            ("datediff(e, s, 'd')", "datediff(e, s, 'day')"),
            ("datediff(e, s, 'hh')", "datediff(e, s, 'hour')"),
            ("datediff(d, s, 'd')", "datediff(t.d, t.s, 'day')"),
        ],
    )
    def test_reads_as(self, written: str, same_as: str) -> None:
        def columns(sql: str) -> str:
            tree = sqlglot.parse_one(sql, read="duckdb")
            for column in tree.find_all(exp.Column):
                column.set("table", None)
            return tree.sql("duckdb")

        assert columns(_compile(written, "duckdb")) == columns(
            _compile(same_as, "duckdb")
        )

    @pytest.mark.parametrize(
        "written",
        [
            "datediff(day, a, quarter)",
            "datediff(month, a, day)",
            "datediff(days, a, year)",
            "datediff('day', a, 'month')",
        ],
    )
    def test_two_units_are_ambiguous(self, written: str) -> None:
        with pytest.raises(ASQLCompilationError, match="is ambiguous") as raised:
            _compile(written, "duckdb")
        assert raised.value.code == "ERR-DATEDIFF-TWO-UNITS"
        message = str(raised.value)
        assert "datediff(end, start, 'day')" in message
        assert "t.day" in message

    @pytest.mark.parametrize(
        "written",
        [
            "datediff(e, s, zz)",
            "datediff(d, s, e)",
            "datediff(e, s, 1)",
            "datediff(e, s, '2024-03-01')",
            "datediff(e, s, s + 1)",
            "datediff('fortnight', s, e)",
            "datediff(e, s, t.day)",
            # A bare word that is only an abbreviation of a unit is a column:
            # `c` read as centuries, or `d` as days, would be a guess.
            "datediff(a, b, c)",
            "datediff(x, y, d)",
            "datediff(e, s, hh)",
            "datediff(d, s, d)",
            "datediff(m, s, e)",
        ],
    )
    def test_no_unit_is_refused(self, written: str) -> None:
        # It compiled to SQL without the third argument, or with it where
        # the target wants a date part.
        with pytest.raises(ASQLCompilationError, match="names no unit") as raised:
            _compile(written, "duckdb")
        assert raised.value.code == "ERR-DATEDIFF-NO-UNIT"

    @pytest.mark.parametrize(
        ("written", "unit"), [("datediff(x, y, d)", "day"), ("datediff(a, b, c)", None)]
    )
    def test_the_refusal_of_an_abbreviation_says_how_to_write_it(
        self, written: str, unit: str | None
    ) -> None:
        with pytest.raises(ASQLCompilationError) as raised:
            _compile(written, "duckdb")
        fix = raised.value.diagnostic.message
        last = written[-2]
        # The string is offered; what it would mean is said, not assumed.
        assert f"'{last}'" in fix
        assert _compile(written.replace(f", {last})", f", '{last}')"), "duckdb")
        if unit:
            assert f"`{unit}`" in fix
        assert "datediff(end, start, day)" in raised.value.diagnostic.fix

    @pytest.mark.parametrize(
        ("written", "hinted"),
        [
            # The unit goes first or last: the one abbreviation there.
            ("datediff(d, x, z)", "d"),
            ("datediff(x, z, d)", "d"),
            # Two of them: which was meant for the unit is not said.
            ("datediff(d, x, y)", None),
            # The middle argument is never the unit.
            ("datediff(x, d, z)", None),
        ],
    )
    def test_the_hint_is_about_the_one_abbreviation_where_a_unit_goes(
        self, written: str, hinted: str | None
    ) -> None:
        with pytest.raises(ASQLCompilationError) as raised:
            _compile(written, "duckdb")
        message = raised.value.diagnostic.message
        assert raised.value.code == "ERR-DATEDIFF-NO-UNIT"
        assert ("a bare `" in message) == (hinted is not None)
        if hinted:
            assert f"a bare `{hinted}` is a column" in message

    @pytest.mark.parametrize("unit", ["decade", "millisecond"])
    def test_a_unit_asql_does_not_define_is_the_targets_own(self, unit: str) -> None:
        assert _expression(f"datediff(e, s, {unit})", "duckdb") == (
            f"DATE_DIFF('{unit.upper()}', s, e)"
        )
        assert _expression(f"datediff('{unit}', s, e)", "snowflake") == (
            f"DATEDIFF({unit.upper()}, s, e)"
        )

    def test_qualifying_the_column_settles_it(self) -> None:
        assert _expression("datediff(t.day, a, decade)", "duckdb") == (
            "DATE_DIFF('DECADE', a, t.day)"
        )
        assert _expression("datediff(day, a, t.quarter)", "duckdb") == (
            "DATE_SUB('DAY', a, t.quarter)"
        )


class TestDateSub:
    """`date_sub` is DuckDB's whole-unit difference only when its first
    argument names a unit; otherwise it is SQL's DATE_SUB."""

    @pytest.mark.parametrize("write", TARGETS)
    @pytest.mark.parametrize(
        "written",
        [
            "date_sub('2024-03-01', 1, day)",
            "date_sub(d, 1, day)",
            "date_sub(d, 1, month)",
            "date_sub('2024-03-01'::date, 2, week)",
            "date_sub(d, interval 1 day)",
        ],
    )
    def test_subtracting_an_interval_is_sqlglots_date_sub(
        self, written: str, write: str
    ) -> None:
        ours = sqlglot.parse_one(f"from t select {written} as n", read="asql")
        node = ours.selects[0].this
        assert isinstance(node, exp.DateSub), written
        theirs = exp.DateSub.from_arg_list(
            [
                arg.copy()
                for arg in (node.this, node.expression, node.args.get("unit"))
                if arg
            ]
        )
        assert node.sql(dialect=write) == theirs.sql(dialect=write)

    def test_a_date_string_on_postgres(self) -> None:
        sql = _compile("date_sub('2024-03-01', 1, day)", "postgres")
        assert "DATE_SUB" not in sql
        assert sqlglot.parse_one(sql, read="postgres") == sqlglot.parse_one(
            "SELECT '2024-03-01' - INTERVAL '1 DAY' AS n FROM t", read="postgres"
        )

    @pytest.mark.parametrize("unit", ["second", "minute", "hour", "day", "week", "hrs"])
    def test_a_unit_first_is_the_whole_unit_difference(self, unit: str) -> None:
        full = date_differences.date_diff_unit(unit)
        assert _compile(f"date_sub('{unit}', s, e)", "duckdb") == _compile(
            f"datediff(e, s, {full})", "duckdb"
        )

    @pytest.mark.parametrize("unit", ["month", "year", "quarter", "months"])
    def test_another_unit_first_is_kept_as_written(self, unit: str) -> None:
        assert f"DATE_SUB('{unit}', s, e)" in _compile(
            f"date_sub('{unit}', s, e)", "duckdb"
        )


class TestVolatileCalls:
    @pytest.mark.parametrize(
        "call",
        [
            "clock_timestamp()",
            "timeofday()::timestamp",
            "sysdate()",
            "random()",
            "gen_random_uuid()",
            "newid()",
        ],
    )
    @pytest.mark.parametrize("write", [*REPEATING, "postgres"])
    def test_refused_where_the_operand_is_repeated(self, call: str, write: str) -> None:
        with pytest.raises(ASQLDialectError, match="a different value each time"):
            _compile(f"datediff({call}, s, month)", write)

    def test_now_is_one_value_per_statement(self) -> None:
        for write in TARGETS:
            _compile("datediff(now(), s, month)", write)
            _compile("datediff(current_timestamp, s, year)", write)


class TestRedshiftReturnsAnInteger:
    @pytest.mark.parametrize("unit", ["minute", "hour", "day", "week", "year"])
    def test_cast_to_bigint(self, unit: str) -> None:
        tree = sqlglot.parse_one(_compile(f"datediff(e, s, {unit})", "redshift"))
        node = tree.selects[0].this
        assert isinstance(node, exp.Cast)
        assert node.to.this == exp.DataType.Type.BIGINT

    @pytest.mark.parametrize("unit", ["second", "month"])
    def test_already_an_integer(self, unit: str) -> None:
        # DATEDIFF returns BIGINT; the month correction is integer arithmetic.
        sql = _compile(f"datediff(e, s, {unit})", "redshift")
        assert "DOUBLE PRECISION" not in sql


OTHER_UNITS = sorted(date_differences.OTHER_UNITS)


class TestUnitsLeftToTheTarget:
    """A unit ASQL does not define keeps the unit: it is never dropped."""

    @pytest.mark.parametrize("unit", OTHER_UNITS)
    def test_mysql_keeps_the_unit(self, unit: str) -> None:
        # sqlglot's MySQL DATEDIFF(a, b) is days whatever the unit.
        assert _expression(f"datediff(e, s, {unit.lower()})", "mysql") == (
            f"TIMESTAMPDIFF({unit}, s, e)"
        )

    @pytest.mark.parametrize("write", [t for t in TARGETS if t != "mysql"])
    @pytest.mark.parametrize("unit", OTHER_UNITS)
    def test_the_other_targets_get_sqlglots_own(self, unit: str, write: str) -> None:
        node = exp.DateDiff(
            this=exp.column("e"), expression=exp.column("s"), unit=exp.var(unit)
        )
        try:
            theirs = node.sql(dialect=write, unsupported_level=sqlglot.ErrorLevel.RAISE)
        except sqlglot.errors.UnsupportedError:
            with pytest.raises(ASQLDialectError):
                _expression(f"datediff(e, s, {unit.lower()})", write)
            return
        assert _expression(f"datediff(e, s, {unit.lower()})", write) == theirs

    def test_quarter_boundaries_read_from_duckdb_on_mysql(self) -> None:
        text = asql.transpile(
            "SELECT datediff('quarter', s, e) AS n FROM t", read="duckdb", write="asql"
        )[0]
        sql = asql.transpile(text, write="mysql")[0]
        assert "TIMESTAMPDIFF(QUARTER, " in sql
        assert "DATEDIFF(" not in sql.replace("TIMESTAMPDIFF(", "")

    def test_one_list_of_units(self) -> None:
        assert date_diff.UNITS is date_differences.DATE_DIFF_UNITS


class TestNestingIsBounded:
    """A month or year difference writes its operands several times, so one
    inside another multiplies: two deep compiles, three is refused."""

    TWO = "datediff(e, datediff(e, s, month) > 1 ? s : f, month)"
    THREE = (
        "datediff(e, datediff(e, datediff(e, s, year) > 1 ? s : f, month) > 1 "
        "? s : f, month)"
    )

    @pytest.mark.parametrize("write", TARGETS)
    def test_two_deep_compiles(self, write: str) -> None:
        sqlglot.parse_one(_compile(self.TWO, write), read=write)

    @pytest.mark.parametrize("write", REPEATING)
    def test_three_deep_is_refused(self, write: str) -> None:
        with pytest.raises(ASQLDialectError, match="inside one another") as raised:
            _compile(self.THREE, write)
        assert raised.value.code == "ERR-TARGET-NESTED-DIFFERENCES"

    def test_mysql_writes_each_once_at_any_depth(self) -> None:
        assert len(_compile(self.THREE, "mysql")) < 300

    def test_units_written_once_do_not_count(self) -> None:
        deep = "datediff(e, s, day)"
        for _ in range(6):
            deep = f"datediff(e, {deep} > 1 ? s : f, hour)"
        for write in TARGETS:
            assert len(_compile(deep, write)) < 3000
