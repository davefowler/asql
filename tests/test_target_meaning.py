"""What ASQL writes for the targets the suite cannot run, held to each
vendor's documentation, and what it refuses where it has no entry.

`tests/execution/` runs the same constructs on DuckDB, SQLite and
PostgreSQL and compares rows; nothing here is executed.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import sqlglot

import asql
from asql import units
from asql.errors import ASQLCompilationError, ASQLDialectError
from asql.schema import Schema
from asql.semantic import load_graph
from asql.stdlib.targets import scalars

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


@pytest.mark.parametrize(
    "write", sorted(scalars.EXTREMES) + ["mysql", "oracle", "tsql"]
)
def test_a_greatest_is_the_targets_own(write: str) -> None:
    # Whichever rule it follows for NULL: the bare function, no CASE around it.
    own = "MAX(a, b)" if write == "sqlite" else "GREATEST(a, b)"
    assert _expression("greatest(a, b)", write) == own


def test_what_asql_spells_means_the_same_inside_a_definition() -> None:
    """A `def` body keeps no record of how its parts were spelled; the
    nodes themselves say what they mean."""
    sql = asql.transpile(
        "def f(a, b, d) = (max(a, b) + week of year d);\n"
        "from t where a matches 'x' select f(a, b, d) as v",
        write="snowflake",
    )[0]
    assert "GREATEST_IGNORE_NULLS(a, b)" in sql
    assert "DATE_PART(WEEKISO, d)" in sql
    assert "REGEXP_INSTR(a, 'x') > 0" in sql


@pytest.mark.parametrize(
    ("written", "snowflake"),
    [
        # What the query wrote as SQL is the database's own.
        ("regexp_like(a, 'x')", "REGEXP_LIKE(a, 'x')"),
        ("extract(week from d)", "DATE_PART(WEEK, d)"),
        ("greatest(a, b)", "GREATEST(a, b)"),
        ("x::INT", "CAST(x AS INT)"),
        # What ASQL spells means one thing.
        ("a matches 'x'", "(REGEXP_INSTR(a, 'x') > 0)"),
        ("week of year d", "DATE_PART(WEEKISO, d)"),
        ("week_of_year(d)", "DATE_PART(WEEKISO, d)"),
        ("max(a, b)", "GREATEST_IGNORE_NULLS(a, b)"),
    ],
)
def test_sql_in_a_query_is_the_databases_and_asql_is_asqls(
    written: str, snowflake: str
) -> None:
    assert _expression(written, "snowflake") == snowflake
    # Printed as ASQL and read again, each is still what it was.
    tree = sqlglot.parse_one(f"from t select {written} as v", read="asql")
    again = tree.sql(dialect="asql").replace("\n", " ")
    assert asql.transpile(again, write="snowflake") == asql.transpile(
        f"from t select {written} as v", write="snowflake"
    )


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


def _names(projections: str) -> list[str]:
    sql = asql.transpile(f"from t select {projections}", write="duckdb")[0]
    return [column.alias for column in sqlglot.parse_one(sql, read="duckdb").selects]


def test_a_default_name_has_every_column_argument() -> None:
    assert _names("datediff(e, s, day), nullif(a, b), left(s, n), round(a, 2)") == [
        "datediff_e_s",
        "nullif_a_b",
        "left_s_n",
        "round_a",
    ]
    # What was written, not the DATEDIFF it is.
    assert _names("days_since(d), months_between(e, s), days(e - s)") == [
        "days_since_d",
        "months_between_e_s",
        "days_e_s",
    ]


def test_two_columns_never_share_a_default_name() -> None:
    # Neither is `coalesce_a`: a later step that wrote it could mean either.
    assert _names("coalesce(a, 0), coalesce(a, 1), upper(b)") == ["", "", "upper_b"]
    assert _names("round(a, 1), round(a, 2)") == ["", ""]
    # A name the query wrote is the query's.
    assert _names("lower(c) as lower_d, lower(d)") == ["lower_d", ""]
    # The same expression twice is one column, by either name.
    assert _names("upper(b), upper(b)") == ["upper_b", "upper_b"]


# -- a value that is not the same twice ----------------------------------------


@pytest.mark.parametrize(
    ("written", "write"),
    [
        # COALESCE around each argument writes each one twice.
        ("max(random(), a)", "mysql"),
        ("min(a, (from u select max(b)))", "bigquery"),
        # The suffix is taken by its length, and compared.
        ("s ends with uuid()::TEXT", "duckdb"),
        # RIGHT with a count that is not a literal, where there is no RIGHT.
        ("right(uuid()::TEXT, n)", "sqlite"),
        ("datediff(d + random(), s, month)", "duckdb"),
        ("datediff(d + random(), s, month)", "postgres"),
    ],
)
def test_a_value_that_differs_each_time_is_never_written_twice(
    written: str, write: str
) -> None:
    with pytest.raises(ASQLDialectError, match="more than once") as refused:
        asql.transpile(f"from t select {written} as v", write=write)
    assert "in an earlier step" in str(refused.value)


@pytest.mark.parametrize(
    ("written", "write"),
    [
        ("max(random(), a)", "duckdb"),
        ("max(random(), a)", "snowflake"),
        ("s contains uuid()::TEXT", "duckdb"),
        ("right(uuid()::TEXT, 4)", "sqlite"),
        ("datediff(d + random(), s, day)", "duckdb"),
        ("week of year (d + random())", "sqlite"),
    ],
)
def test_it_is_written_where_it_is_written_once(written: str, write: str) -> None:
    sql = asql.transpile(f"from t select {written} as v", write=write)[0]
    calls = re.findall(r"\b(?:RANDOM|RAND|UUID|UUID_STRING|GEN_RANDOM_UUID)\(", sql)
    assert len(calls) == 1, sql


# -- metrics -------------------------------------------------------------------


def test_a_metric_is_written_for_the_target_as_the_query_is(tmp_path: Path) -> None:
    """A metric is SQL in the graph's dialect: what sqlglot reads as a node
    that means one thing (WEEKOFYEAR, the ISO week; STARTS_WITH) is written
    by the same tables as the query's own, and its GREATEST is the
    target's. The target passes run once the metrics are in the query."""
    graph = (Path(__file__).parent / "semantic" / "marketplace.graph.yaml").read_text()
    metrics = (
        "      volume: SUM(amount)\n"
        "      top: MAX(GREATEST(amount, 0))\n"
        "      starred: COUNT(*) FILTER (WHERE starts_with(status, '5%'))\n"
        "      last_week: MAX(weekofyear(created_at))\n"
    )
    assert "      volume: SUM(amount)\n" in graph
    path = tmp_path / "graph.yaml"
    path.write_text(graph.replace("      volume: SUM(amount)\n", metrics))
    sql = asql.transpile(
        "from transactions group by status (top, starred, last_week)",
        write="snowflake",
        schema=Schema.from_graph(load_graph(path)),
    )[0]
    assert "MAX(GREATEST(transactions.amount, 0)) AS top" in sql
    assert "transactions.status LIKE '5!%%' ESCAPE '!'" in sql
    assert "MAX(DATE_PART(WEEKISO, transactions.created_at)) AS last_week" in sql


# -- quarters ------------------------------------------------------------------


@pytest.mark.parametrize("amount", ["1.5", "0.5", "2.25", "0.1"])
@pytest.mark.parametrize("form", ["d > {n} quarters ago", "d < {n} quarters from now"])
def test_quarters_that_are_not_whole_months_are_refused(amount: str, form: str) -> None:
    with pytest.raises(ASQLCompilationError) as refused:
        asql.transpile(f"from t where {form.format(n=amount)}", write="duckdb")
    assert refused.value.code == "ERR-QUARTERS-NOT-WHOLE-MONTHS"


def test_quarters_that_are_whole_months_are_those_months() -> None:
    sql = asql.transpile("from t where d > 2 quarters ago", write="duckdb")[0]
    assert "INTERVAL '6' MONTH" in sql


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
        {
            "id": "INT",
            "a": "INT",
            "b": "INT",
            "x": "DOUBLE",
            "code": "VARCHAR",
            "d": "DATE",
        },
        [
            (1, 1, None, 2.7, "12", "2024-01-01"),
            (2, None, 5, -2.7, "1x", "2023-01-01"),
            (3, 4, 9, 2.6, "31", "2024-12-30"),
            (4, None, None, None, None, None),
            (5, 7, 7, 0.4, "07", "2021-01-03"),
        ],
    )
}


# What a database gives for its own SQL is what the ASQL written from it
# gives on that database: nothing is read as ASQL's meaning that is not.
SAME_DATABASE = [
    ("sqlite", "SELECT id, MAX(a, b) AS v FROM t"),
    ("sqlite", "SELECT id, MIN(a, b, 3) AS v FROM t"),
    ("sqlite", "SELECT id, CAST(x AS INTEGER) AS v FROM t"),
    ("sqlite", "SELECT id, CAST(x * 2 AS INTEGER) + CAST(a AS INTEGER) AS v FROM t"),
    ("sqlite", "SELECT id, CAST(substr(code, 1, 2) AS INTEGER) AS v FROM t"),
    ("sqlite", "SELECT id, CAST(strftime('%Y', d) AS INTEGER) AS v FROM t"),
    ("duckdb", "SELECT id, GREATEST(a, b) AS v FROM t"),
    ("duckdb", "SELECT id, CAST(x AS INTEGER) AS v FROM t"),
    ("duckdb", "SELECT id, TRY_CAST(code AS INTEGER) AS v FROM t"),
    ("duckdb", "SELECT id, EXTRACT(WEEK FROM d) AS v FROM t"),
    ("duckdb", "SELECT id, WEEK(d) AS v FROM t"),
    ("duckdb", "SELECT id, regexp_matches(code, '1') AS v FROM t"),
    ("duckdb", "SELECT id, starts_with(code, '1') IS NULL AS v FROM t"),
]


@pytest.mark.parametrize(("read", "sql"), SAME_DATABASE)
def test_sql_written_as_asql_returns_the_rows_it_returned(read: str, sql: str) -> None:
    written = asql.transpile(sql, read=read, write="asql")[0]
    compiled = asql.transpile(written, write=read)[0]
    assert normalized(run_sql(read, SOURCE, compiled)[1]) == normalized(
        run_sql(read, SOURCE, sql)[1]
    ), (written, compiled)


@pytest.mark.parametrize(
    ("read", "sql", "written"),
    [
        # A GREATEST is the database's, whichever rule it follows for NULL.
        *(
            (read, "SELECT GREATEST(a, b) AS v FROM t", "GREATEST(a, b)")
            for read in (
                "mysql",
                "bigquery",
                "snowflake",
                "trino",
                "oracle",
                "postgres",
            )
        ),
        # The one the database spells apart as ignoring NULL is ASQL's.
        ("snowflake", "SELECT GREATEST_IGNORE_NULLS(a, b) AS v FROM t", "max(a, b)"),
        ("snowflake", "SELECT LEAST_IGNORE_NULLS(a, b) AS v FROM t", "min(a, b)"),
        # A cast is the database's.
        *(
            (read, "SELECT CAST(x AS INT) AS v FROM t", "x::INT")
            for read in ("sqlite", "tsql", "databricks", "postgres")
        ),
        ("tsql", "SELECT TRY_CAST(code AS INT) AS v FROM t", "TRY_CAST(code AS INT)"),
        # A regular expression function is the database's: Snowflake's
        # matches the whole text, and is not ASQL's `matches`.
        (
            "snowflake",
            "SELECT REGEXP_LIKE(a, 'x|y') AS v FROM t",
            "REGEXP_LIKE(a, 'x|y')",
        ),
        ("snowflake", "SELECT a RLIKE 'x' AS v FROM t", "REGEXP_LIKE(a, 'x')"),
        ("mysql", "SELECT a REGEXP 'x' AS v FROM t", "REGEXP_LIKE(a, 'x')"),
        ("postgres", "SELECT a ~ 'x' AS v FROM t", "REGEXP_LIKE(a, 'x')"),
        # A week number is the database's: MySQL's and BigQuery's count from
        # Sunday, SQL Server's from January 1, and none is `week of year`.
        ("mysql", "SELECT EXTRACT(WEEK FROM d) AS v FROM t", "EXTRACT(WEEK FROM d)"),
        ("bigquery", "SELECT EXTRACT(WEEK FROM d) AS v FROM t", "EXTRACT(WEEK FROM d)"),
        ("tsql", "SELECT DATEPART(WEEK, d) AS v FROM t", "EXTRACT(WEEK FROM d)"),
        ("snowflake", "SELECT DATE_PART(WEEK, d) AS v FROM t", "EXTRACT(WEEK FROM d)"),
        ("postgres", "SELECT EXTRACT(WEEK FROM d) AS v FROM t", "EXTRACT(WEEK FROM d)"),
        # The functions that are the ISO week by name are ASQL's.
    ],
)
def test_sql_is_written_as_asql_that_means_the_same(
    read: str, sql: str, written: str
) -> None:
    text = asql.transpile(sql, read=read, write="asql")[0]
    assert text == f"from t\nselect {written} AS v"
    # And it compiles back to what it was read from.
    back = asql.transpile(text, write=read)[0]
    assert sqlglot.parse_one(back, read=read) == sqlglot.parse_one(sql, read=read)


def test_a_week_function_read_from_sql_is_that_databases_week() -> None:
    # MySQL's WEEK(d) counts from Sunday, as its EXTRACT(WEEK) does.
    text = asql.transpile("SELECT WEEK(d) AS v FROM t", read="mysql", write="asql")[0]
    assert "week of year" not in text
    back = asql.transpile(text, write="mysql")[0]
    assert back == "SELECT EXTRACT(WEEK FROM CAST(d AS DATE)) AS v FROM t"
    # The ISO week by name is ASQL's.
    text = asql.transpile(
        "SELECT WEEKOFYEAR(d) AS v FROM t", read="duckdb", write="asql"
    )
    assert text == ["from t\nselect week of year d AS v"]
    text = asql.transpile(
        "SELECT WEEKOFYEAR(d + 1) AS v FROM t", read="duckdb", write="asql"
    )
    assert text == ["from t\nselect week_of_year(d + 1) AS v"]
    assert asql.transpile(text[0], write="mysql") == [
        "SELECT WEEKOFYEAR(d + 1) AS v FROM t"
    ]


@pytest.mark.parametrize(
    ("read", "sql"),
    [
        # ASQL's `week(monday)` is a truncation: no way to say this part.
        ("bigquery", "SELECT EXTRACT(WEEK(MONDAY) FROM d) AS v FROM t"),
        # ASQL's months_between is whole months, and the name is taken.
        ("oracle", "SELECT MONTHS_BETWEEN(a, b) AS v FROM t"),
    ],
)
def test_sql_asql_cannot_say_is_refused(read: str, sql: str) -> None:
    with pytest.raises(ASQLCompilationError) as refused:
        asql.transpile(sql, read=read, write="asql")
    assert refused.value.code == "ERR-NO-ASQL-SPELLING"


def test_round_takes_its_decimals_on_sql_server() -> None:
    # ROUND(x) is an error there.
    sql = asql.transpile(
        "from t select round(x)::INT as v, round(x) as w", write="tsql"
    )
    assert sql == ["SELECT CAST(ROUND(x, 0) AS INTEGER) AS v, ROUND(x, 0) AS w FROM t"]
