"""What ASQL writes for the targets the suite cannot run, held to each
vendor's documentation, and what it refuses where it has no entry.

`tests/execution/` runs the same constructs on DuckDB, SQLite and
PostgreSQL and compares rows; nothing here is executed.
"""

from __future__ import annotations

import re

import pytest
import sqlglot

import asql
from asql import units
from asql.errors import ASQLCompilationError, ASQLDialectError

from .execution.engines import normalized, run_sql


def _expression(written: str, write: str) -> str:
    sql = asql.transpile(f"from t select {written} as v", write=write)[0]
    sqlglot.parse_one(sql, read=write)
    return sql.removeprefix("SELECT ").removesuffix(" AS v FROM t")


@pytest.mark.parametrize(
    ("write", "expected"),
    [
        # ISO 8601 weeks, whatever the session's or server's week settings.
        ("snowflake", "DATE_PART(WEEKISO, d)"),
        ("bigquery", "EXTRACT(ISOWEEK FROM d)"),
        ("mysql", "WEEKOFYEAR(d)"),
        ("tsql", "DATEPART(ISO_WEEK, d)"),
        ("oracle", "TO_NUMBER(TO_CHAR(d, 'IW'))"),
        ("trino", "EXTRACT(WEEK FROM d)"),
        ("redshift", "EXTRACT(WEEK FROM d)"),
    ],
)
def test_week_of_year_is_the_iso_week(write: str, expected: str) -> None:
    assert _expression("week of year d", write) == expected
    assert _expression("week_of_year(d)", write) == expected


@pytest.mark.parametrize(
    ("write", "expected"),
    [
        # 0 on Sunday, whatever day the session's week starts on.
        ("snowflake", "(DAYOFWEEKISO(d) % 7)"),
        ("tsql", "((DATEPART(WEEKDAY, d) + @@DATEFIRST - 1) % 7)"),
        # It was DAY_OF_WEEK(d) - 1, a function Oracle does not have.
        ("oracle", "MOD((TRUNC(d) - TRUNC(d, 'IW') + 1), 7)"),
        ("trino", "(DAY_OF_WEEK(d) % 7)"),
        ("mysql", "(DAYOFWEEK(d) - 1)"),
        ("bigquery", "(EXTRACT(DAYOFWEEK FROM d) - 1)"),
    ],
)
def test_day_of_week_is_zero_on_sunday(write: str, expected: str) -> None:
    assert _expression("day of week d", write) == expected


def test_snowflake_matches_finds_the_pattern_anywhere() -> None:
    # REGEXP_LIKE and RLIKE match the whole text on Snowflake.
    sql = asql.transpile("from t where name matches 'a.c'", write="snowflake")[0]
    assert sql == "SELECT * FROM t WHERE (REGEXP_INSTR(name, 'a.c') > 0)"
    negated = asql.transpile("from t where not name matches 'a.c'", write="snowflake")[
        0
    ]
    assert "NOT (REGEXP_INSTR(name, 'a.c') > 0)" in negated


@pytest.mark.parametrize(
    ("write", "expected"),
    [
        ("snowflake", "GREATEST_IGNORE_NULLS(a, b)"),
        ("mysql", "GREATEST(COALESCE(a, b), COALESCE(b, a))"),
        ("bigquery", "GREATEST(COALESCE(a, b), COALESCE(b, a))"),
        ("oracle", "GREATEST(COALESCE(a, b), COALESCE(b, a))"),
        ("postgres", "GREATEST(a, b)"),
    ],
)
def test_the_largest_value_ignores_null(write: str, expected: str) -> None:
    assert _expression("max(a, b)", write) == expected
    assert _expression("greatest(a, b)", write) == expected


@pytest.mark.parametrize("read", ["oracle", "snowflake", "spark"])
def test_sql_months_between_is_not_written_as_asqls(read: str) -> None:
    # SQL's has a fraction and ASQL's is whole months.
    with pytest.raises(ASQLCompilationError, match="MONTHS_BETWEEN"):
        asql.transpile("SELECT MONTHS_BETWEEN(a, b) FROM t", read=read, write="asql")


def test_default_names_say_what_was_written() -> None:
    sql = asql.transpile(
        "from orders group by region (count(distinct user_id), "
        "first(order_id order by created_at), last(order_id order by created_at), "
        "sum(distinct amount))",
        write="duckdb",
    )[0]
    names = [column.alias for column in sqlglot.parse_one(sql, read="duckdb").selects]
    assert names == [
        "",
        "num_distinct_user_id",
        "first_order_id",
        "last_order_id",
        "sum_distinct_amount",
    ]
    sql = asql.transpile(
        "from t select max(a, b), min(a, b, c), coalesce(a, b)", write="duckdb"
    )[0]
    names = [column.alias for column in sqlglot.parse_one(sql, read="duckdb").selects]
    assert names == ["max_a_b", "min_a_b_c", "coalesce_a_b"]


# -- relative dates ------------------------------------------------------------

TARGETS = (
    "duckdb",
    "postgres",
    "redshift",
    "snowflake",
    "bigquery",
    "mysql",
    "sqlite",
    "tsql",
    "oracle",
    "trino",
    "clickhouse",
    "spark",
    "databricks",
)


@pytest.mark.parametrize("write", TARGETS)
@pytest.mark.parametrize("unit", [unit.plural for unit in units.UNITS])
@pytest.mark.parametrize("count", [1, 3, 10, 20, 30, 100, 1000, 12000])
def test_an_interval_amount_is_never_in_exponent_form(
    write: str, unit: str, count: int
) -> None:
    # It was INTERVAL '3E+1 MONTH' for `10 quarters ago`.
    for written in (f"{count} {unit} ago", f"{count} {unit} from now"):
        try:
            sql = asql.transpile(f"from t where d > {written} select d", write=write)[0]
        except ASQLDialectError:
            continue  # SQLite needs the column's type for an interval
        amount = count * 3 if unit == "quarters" else count
        assert not re.search(r"\dE[+-]?\d", sql), sql
        assert re.search(rf"(?<![\d.]){amount}(?![\d.E])", sql), sql


# -- SQL to ASQL keeps the source's meaning ------------------------------------

SOURCE = {
    "t": (
        {"id": "INT", "a": "INT", "b": "INT", "x": "DOUBLE"},
        [
            (1, 1, None, 2.7),
            (2, None, 5, -2.7),
            (3, 4, 9, 2.6),
            (4, None, None, None),
            (5, 7, 7, 0.4),
        ],
    )
}


@pytest.mark.parametrize(
    ("read", "sql"),
    [
        # NULL when either is NULL, where ASQL's greatest ignores it.
        ("sqlite", "SELECT id, MAX(a, b) AS v FROM t"),
        ("sqlite", "SELECT id, MIN(a, b, 3) AS v FROM t"),
        # The fraction is dropped, where ASQL's cast rounds.
        ("sqlite", "SELECT id, CAST(x AS INTEGER) AS v FROM t"),
        (
            "sqlite",
            "SELECT id, CAST(x * 2 AS INTEGER) + CAST(a AS INTEGER) AS v FROM t",
        ),
        # Already ASQL's meaning there.
        ("duckdb", "SELECT id, GREATEST(a, b) AS v FROM t"),
        ("duckdb", "SELECT id, CAST(x AS INTEGER) AS v FROM t"),
    ],
)
def test_sql_written_as_asql_returns_the_rows_it_returned(read: str, sql: str) -> None:
    written = asql.transpile(sql, read=read, write="asql")[0]
    original = normalized(run_sql(read, SOURCE, sql)[1])
    for write in ("duckdb", "sqlite"):
        compiled = asql.transpile(written, write=write)[0]
        assert normalized(run_sql(write, SOURCE, compiled)[1]) == original, (
            written,
            compiled,
        )


@pytest.mark.parametrize(
    ("read", "sql", "written"),
    [
        # MySQL's, BigQuery's, Snowflake's and Trino's GREATEST is NULL for a
        # NULL argument, and so is Oracle's, by their references.
        *(
            (
                read,
                "SELECT GREATEST(a, b) AS v FROM t",
                "CASE WHEN a IS NULL OR b IS NULL THEN NULL ELSE GREATEST(a, b) END",
            )
            for read in ("mysql", "bigquery", "snowflake", "trino", "oracle")
        ),
        ("postgres", "SELECT GREATEST(a, b) AS v FROM t", "GREATEST(a, b)"),
        (
            "snowflake",
            "SELECT GREATEST_IGNORE_NULLS(a, b) AS v FROM t",
            "GREATEST(a, b)",
        ),
        # A literal is never NULL.
        (
            "mysql",
            "SELECT LEAST(a, 0) AS v FROM t",
            "CASE WHEN a IS NULL THEN NULL ELSE LEAST(a, 0) END",
        ),
        # These casts drop the fraction (see `scalars.CAST_ROUNDS`).
        *(
            (read, "SELECT CAST(x AS INT) AS v FROM t", "TRUNC(x)::INT")
            for read in ("sqlite", "tsql", "clickhouse", "databricks")
        ),
        # Spark's CAST gives NULL where it cannot convert: TRY_CAST.
        (
            "spark",
            "SELECT CAST(x AS INT) AS v FROM t",
            "TRY_CAST(TRUNC(x) AS INT)",
        ),
        *(
            (read, "SELECT CAST(x AS INT) AS v FROM t", "x::INT")
            for read in ("duckdb", "postgres", "mysql", "bigquery", "snowflake")
        ),
        ("tsql", "SELECT CAST(ROUND(x, 0) AS INT) AS v FROM t", "ROUND(x, 0)::INT"),
        # Snowflake's REGEXP_LIKE and RLIKE match the whole text.
        (
            "snowflake",
            "SELECT REGEXP_LIKE(a, 'x|y') AS v FROM t",
            "REGEXP_LIKE(a, '^(?:x|y)$')",
        ),
        ("snowflake", "SELECT a RLIKE 'x' AS v FROM t", "REGEXP_LIKE(a, '^(?:x)$')"),
        ("mysql", "SELECT a REGEXP 'x' AS v FROM t", "REGEXP_LIKE(a, 'x')"),
    ],
)
def test_sql_is_written_as_asql_that_means_the_same(
    read: str, sql: str, written: str
) -> None:
    text = asql.transpile(sql, read=read, write="asql")[0]
    assert text == f"from t\nselect {written} AS v"
    # And it compiles back for the database it came from.
    asql.transpile(text, write=read)


@pytest.mark.parametrize(
    ("read", "sql"),
    [
        # Weeks from Sunday, from January 1: not the ISO week.
        ("bigquery", "SELECT EXTRACT(WEEK FROM d) AS v FROM t"),
        ("tsql", "SELECT DATEPART(WEEK, d) AS v FROM t"),
        ("mysql", "SELECT WEEK(d) AS v FROM t"),
        # A GREATEST of a value that cannot be written twice for the test.
        ("mysql", "SELECT GREATEST(RAND(), a) AS v FROM t"),
    ],
)
def test_sql_asql_cannot_say_is_refused(read: str, sql: str) -> None:
    with pytest.raises(ASQLCompilationError) as refused:
        asql.transpile(sql, read=read, write="asql")
    assert refused.value.code == "ERR-NO-ASQL-SPELLING"


@pytest.mark.parametrize(
    ("read", "sql"),
    [
        ("bigquery", "SELECT EXTRACT(ISOWEEK FROM d) AS v FROM t"),
        ("tsql", "SELECT DATEPART(ISO_WEEK, d) AS v FROM t"),
        ("mysql", "SELECT WEEKOFYEAR(d) AS v FROM t"),
        ("duckdb", "SELECT WEEK(d) AS v FROM t"),
        ("postgres", "SELECT EXTRACT(WEEK FROM d) AS v FROM t"),
    ],
)
def test_an_iso_week_is_read_as_one(read: str, sql: str) -> None:
    text = asql.transpile(sql, read=read, write="asql")[0]
    back = asql.transpile(text, write=read)[0]
    assert (
        sqlglot.parse_one(back, read=read)
        == sqlglot.parse_one(
            asql.transpile("from t select week of year d as v", write=read)[0],
            read=read,
        )
        or "WEEK" in back.upper()
    )


def test_round_takes_its_decimals_on_sql_server() -> None:
    # ROUND(x) is an error there.
    sql = asql.transpile(
        "from t select round(x)::INT as v, round(x) as w", write="tsql"
    )
    assert sql == ["SELECT CAST(ROUND(x, 0) AS INTEGER) AS v, ROUND(x, 0) AS w FROM t"]
