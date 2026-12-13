"""What ASQL writes for the targets the suite cannot run, held to each
vendor's documentation, and what it refuses where it has no entry.

`tests/execution/` runs the same constructs on DuckDB, SQLite and
PostgreSQL and compares rows; nothing here is executed.
"""

from __future__ import annotations

import pytest
import sqlglot

import asql
from asql.errors import ASQLCompilationError, ASQLDialectError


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


@pytest.mark.parametrize(
    ("write", "expected"),
    [
        # These drop the fraction in a cast.
        ("tsql", "CAST(ROUND(price, 0) AS INTEGER)"),
        ("clickhouse", "CAST(ROUND(price) AS Nullable(Int32))"),
        ("spark", "CAST(ROUND(price) AS INT)"),
        # These round in it.
        ("mysql", "CAST(price AS SIGNED)"),
        ("bigquery", "CAST(price AS INT64)"),
        ("snowflake", "CAST(price AS INT)"),
    ],
)
def test_a_cast_to_an_integer_rounds(write: str, expected: str) -> None:
    assert _expression("price::INT", write) == expected


@pytest.mark.parametrize("write", ["trino", "tsql", "clickhouse", "oracle", "spark"])
@pytest.mark.parametrize(
    "written", ["months_since(d)", "days_between(e, d)", "datediff(e, d, year)"]
)
def test_a_date_difference_is_refused_where_no_entry_counts_whole_units(
    write: str, written: str
) -> None:
    # It was the target's own DATEDIFF, which counts boundaries on some.
    with pytest.raises(ASQLDialectError) as refused:
        _expression(written, write)
    assert refused.value.code == "ERR-TARGET-NOT-COVERED"
    assert "duckdb" in str(refused.value)


def test_a_target_no_table_names_is_refused_not_defaulted() -> None:
    with pytest.raises(ASQLDialectError) as refused:
        asql.transpile("from t where name contains 'a'", write="teradata")
    assert refused.value.code == "ERR-TARGET-NOT-COVERED"
    # What the message says compiles: one of the targets it lists.
    assert "postgres" in str(refused.value)
    asql.transpile("from t where name contains 'a'", write="postgres")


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
