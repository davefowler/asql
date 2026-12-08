"""Tests for Python-style list comprehensions in ASQL."""

from __future__ import annotations

import typing as t

import pytest
import sqlglot
from sqlglot import exp

import asql
from asql.errors import ASQLDialectError

from .fixtures import assert_sql_contains, assert_valid_sql, transpile


class TestListComprehensions:
    """Test Python-style list comprehensions (default dialect: DuckDB with native syntax)."""

    def test_basic_list_comprehension(self) -> None:
        """Test basic list comprehension: [expr for var in arr]."""
        asql = "from events select [lower(tag) for tag in tags] as normalized"
        sql = transpile(asql)  # defaults to DuckDB

        # DuckDB uses native syntax: [expr FOR var IN arr]
        assert "[" in sql and "]" in sql
        assert "LOWER" in sql.upper()
        assert "FOR" in sql.upper()
        assert "tag" in sql.lower()
        assert_valid_sql(sql)

    def test_list_comprehension_with_condition(self) -> None:
        """Test list comprehension with filter: [expr for var in arr if condition]."""
        asql = "from data select [x * 2 for x in numbers if x > 0] as doubled"
        sql = transpile(asql)

        # DuckDB: [x * 2 FOR x IN numbers IF x > 0]
        assert "FOR" in sql.upper()
        assert "IF" in sql.upper()
        assert "*" in sql and "2" in sql
        assert_valid_sql(sql)

    def test_list_comprehension_with_function(self) -> None:
        """Test list comprehension with function call."""
        asql = "from events select [upper(name) for name in names] as upper_names"
        sql = transpile(asql)

        assert "FOR" in sql.upper()
        assert "UPPER" in sql.upper()
        assert_valid_sql(sql)

    def test_list_comprehension_with_arithmetic(self) -> None:
        """Test list comprehension with arithmetic operations."""
        asql = "from data select [value + 10 for value in values] as incremented"
        sql = transpile(asql)

        assert "FOR" in sql.upper()
        assert "+" in sql
        assert_valid_sql(sql)

    def test_list_comprehension_with_complex_condition(self) -> None:
        """Test list comprehension with complex filter condition."""
        asql = "from data select [x for x in numbers if x > 0 and x < 100] as filtered"
        sql = transpile(asql)

        assert "FOR" in sql.upper()
        assert "IF" in sql.upper()
        assert "AND" in sql.upper()
        assert_valid_sql(sql)

    def test_multiple_list_comprehensions(self) -> None:
        """Test multiple list comprehensions in select."""
        asql = """from events
  select
    [lower(tag) for tag in tags] as normalized_tags,
    [upper(name) for name in names] as upper_names"""
        sql = transpile(asql)

        assert sql.upper().count("FOR") == 2  # Two comprehensions
        assert "LOWER" in sql.upper()
        assert "UPPER" in sql.upper()
        assert_valid_sql(sql)

    def test_list_comprehension_with_other_columns(self) -> None:
        """Test list comprehension referencing other columns."""
        asql = 'from events select [concat(tag, "_", event_id) for tag in tags] as combined'
        sql = transpile(asql)

        assert "FOR" in sql.upper()
        assert "tag" in sql.lower()
        assert_valid_sql(sql)


class TestListComprehensionDialects:
    """Test list comprehensions across different SQL dialects."""

    def test_postgresql_dialect(self) -> None:
        """Test list comprehensions compile to PostgreSQL ARRAY(SELECT ... FROM UNNEST(...))."""
        asql = "from events select [lower(tag) for tag in tags] as normalized"
        sql = transpile(asql, dialect="postgres")

        # Postgres uses ARRAY(SELECT ... FROM UNNEST(...))
        assert_sql_contains(
            sql,
            "ARRAY",
            "SELECT",
            "LOWER",
            "tag",
            "FROM",
            "UNNEST",
            "tags",
            "AS",
            "tag",
        )
        assert_valid_sql(sql)

    def test_bigquery_dialect(self) -> None:
        """Test list comprehensions compile to BigQuery ARRAY(SELECT ... FROM UNNEST(...))."""
        asql = "from events select [lower(tag) for tag in tags] as normalized"
        sql = transpile(asql, dialect="bigquery")

        # BigQuery uses ARRAY(SELECT ... FROM UNNEST(...))
        assert_sql_contains(
            sql, "ARRAY", "SELECT", "LOWER", "tag", "FROM", "UNNEST", "tags"
        )
        assert_valid_sql(sql)

    def test_duckdb_dialect(self) -> None:
        """Test list comprehensions compile to DuckDB native syntax."""
        asql = "from events select [lower(tag) for tag in tags] as normalized"
        sql = transpile(asql, dialect="duckdb")

        # DuckDB uses native list comprehension syntax: [expr FOR var IN arr]
        assert "[" in sql and "]" in sql
        assert "FOR" in sql.upper()
        assert "IN" in sql.upper()
        assert "LOWER" in sql.upper()
        # Should NOT use ARRAY(SELECT...) syntax for DuckDB
        assert "UNNEST" not in sql.upper()
        assert_valid_sql(sql)

    def test_snowflake_dialect(self) -> None:
        """Snowflake has no array subquery; it takes TRANSFORM with a lambda.

        This used to accept whatever compiled (`[SELECT ... FROM TABLE(FLATTEN
        (...))]`, which Snowflake rejects) as a known limitation.
        """
        asql = "from events select [lower(tag) for tag in tags] as normalized"
        sql = transpile(asql, dialect="snowflake")

        assert sql == (
            "SELECT TRANSFORM(tags, tag -> LOWER(tag)) AS normalized FROM events"
        )

    def test_mysql_dialect_error(self) -> None:
        """Test that MySQL raises error (no array support)."""
        asql = "from events select [lower(tag) for tag in tags] as normalized"

        # MySQL doesn't support arrays, so this should fail at SQLGlot parsing/transpilation
        # The exact error depends on SQLGlot's MySQL handling
        try:
            sql = transpile(asql, dialect="mysql")
            # If it doesn't error, the SQL should be invalid or MySQL-specific
            # For now, we'll just verify it compiles (MySQL might reject it at execution time)
            assert "ARRAY" in sql or "array" in sql.lower()
        except Exception:  # noqa: BLE001, S110 - MySQL array failure expected
            pass


class TestListComprehensionEdgeCases:
    """Test edge cases for list comprehensions."""

    def test_list_comprehension_in_select_with_other_expressions(self) -> None:
        """Test list comprehension alongside other SELECT expressions."""
        asql = """from events
  select
    event_id,
    [lower(tag) for tag in tags] as normalized_tags,
    event_name"""
        sql = transpile(asql)

        assert "event_id" in sql.lower()
        assert "event_name" in sql.lower()
        assert "FOR" in sql.upper()
        assert_valid_sql(sql)

    def test_list_comprehension_with_string_literal(self) -> None:
        """Test list comprehension with string literal in expression."""
        asql = 'from data select ["prefix_" || x for x in values] as prefixed'
        sql = transpile(asql)

        assert "FOR" in sql.upper()
        assert "prefix_" in sql
        assert_valid_sql(sql)

    def test_list_comprehension_with_nested_function(self) -> None:
        """Test list comprehension with nested function calls."""
        asql = "from events select [lower(upper(tag)) for tag in tags] as normalized"
        sql = transpile(asql)

        assert "FOR" in sql.upper()
        assert "LOWER" in sql.upper()
        assert "UPPER" in sql.upper()
        assert_valid_sql(sql)

    def test_postgres_array_select_structure(self) -> None:
        """Verify Postgres output has correct ARRAY(SELECT...) structure."""
        asql = "from events select [lower(tag) for tag in tags] as normalized"
        sql = transpile(asql, dialect="postgres")

        # Verify structure
        parsed = sqlglot.parse_one(sql)
        array_expr = parsed.find(exp.Array)
        assert array_expr is not None, "ARRAY expression not found"


def compile_one(query: str, write: str = "duckdb", **settings: t.Any) -> str:
    (sql,) = asql.transpile(query, write=write, **settings)
    return sql


def same_sql(actual: str, expected: str, dialect: str = "duckdb") -> bool:
    return sqlglot.parse_one(actual, dialect=dialect) == sqlglot.parse_one(
        expected, dialect=dialect
    )


@pytest.fixture
def db() -> t.Iterator[t.Any]:
    duckdb = pytest.importorskip("duckdb")
    con = duckdb.connect()
    con.execute(
        """
        create table users(id int, name text, region text, signup_date date);
        create table orders(
            id int, user_id int, amount int, status text, created_at timestamp
        );
        insert into users values
            (1, 'a', 'east', '2024-01-05'), (2, 'b', 'west', '2024-03-10'),
            (3, 'c', 'north', '2024-03-11');
        insert into orders values
            (1, 1, 10, 'paid', '2024-01-10'), (2, 1, 20, 'paid', '2024-03-02'),
            (3, 2, 5, 'open', '2024-03-20'), (4, 2, 7, 'paid', '2024-05-01');
        """
    )
    yield con
    con.close()


COMPREHENSION = "from data select [x * 2 for x in numbers if x > 0] as doubled"


class TestComprehensionTargets:
    """P19: `ARRAY(SELECT ... FROM UNNEST(arr) AS x)` is not portable. Each
    target gets a spelling it runs, or an error."""

    def test_bigquery_keeps_the_element_name_and_the_order(self) -> None:
        sql = compile_one(COMPREHENSION, write="bigquery")
        assert same_sql(
            sql,
            "SELECT ARRAY(SELECT x * 2 FROM UNNEST(numbers) AS x "
            "WITH OFFSET AS __asql_offset WHERE x > 0 ORDER BY __asql_offset) "
            "AS doubled FROM data",
            dialect="bigquery",
        )
        unnest = sqlglot.parse_one(sql, dialect="bigquery").find(exp.Unnest)
        assert unnest is not None
        assert [column.name for column in unnest.args["alias"].columns] == ["x"]

    def test_postgres_takes_the_array_subquery(self) -> None:
        assert same_sql(
            compile_one(COMPREHENSION, write="postgres"),
            "SELECT ARRAY(SELECT x * 2 FROM UNNEST(numbers) AS x WHERE x > 0) "
            "AS doubled FROM data",
            dialect="postgres",
        )

    @pytest.mark.parametrize(
        "target", ["snowflake", "spark", "databricks", "trino", "presto", "athena"]
    )
    def test_lambda_targets(self, target: str) -> None:
        assert compile_one(COMPREHENSION, write=target) == (
            "SELECT TRANSFORM(FILTER(numbers, x -> x > 0), x -> x * 2) "
            "AS doubled FROM data"
        )

    def test_clickhouse(self) -> None:
        assert compile_one(COMPREHENSION, write="clickhouse") == (
            "SELECT arrayMap(x -> x * 2, arrayFilter(x -> x > 0, numbers)) "
            "AS doubled FROM data"
        )

    def test_lambda_without_filter_or_without_mapping(self) -> None:
        assert compile_one(
            "from data select [lower(x) for x in tags] as a", write="snowflake"
        ) == ("SELECT TRANSFORM(tags, x -> LOWER(x)) AS a FROM data")
        assert compile_one(
            "from data select [x for x in tags if x != 'a'] as a", write="snowflake"
        ) == ("SELECT FILTER(tags, x -> x <> 'a') AS a FROM data")

    def test_nested(self) -> None:
        assert compile_one(
            "from data select [[y + 1 for y in x] for x in grid] as a", write="trino"
        ) == ("SELECT TRANSFORM(grid, x -> TRANSFORM(x, y -> y + 1)) AS a FROM data")

    @pytest.mark.parametrize("target", ["mysql", "sqlite", "redshift", "tsql"])
    def test_targets_without_a_spelling_raise(self, target: str) -> None:
        with pytest.raises(ASQLDialectError, match="list comprehension"):
            compile_one(COMPREHENSION, write=target)

    def test_duckdb_native_form_executes(self, db: t.Any) -> None:
        sql = compile_one(
            "from orders where id = 1 select [x * 2 for x in [1, -2, 3] if x > 0] as d"
        )
        assert db.execute(sql).fetchall() == [([2, 6],)]

    def test_duckdb_lambda_reading_matches_the_native_one(self, db: t.Any) -> None:
        """The lambda spelling, read back by sqlglot and run on DuckDB, gives
        what the native comprehension gives."""
        spark = compile_one(
            "from orders where id = 1 select [x * 2 for x in [1, -2, 3] if x > 0] as d",
            write="spark",
        )
        (as_duckdb,) = sqlglot.transpile(spark, read="spark", write="duckdb")
        assert db.execute(as_duckdb).fetchall() == [([2, 6],)]


# C4 ---------------------------------------------------------------------------
def test_duckdb_list_comprehension_keeps_nested_parentheses() -> None:
    assert transpile(
        "from data select [x * 2 for x in numbers if abs(x) > 1] as d"
    ) == ("SELECT [x * 2 FOR x IN numbers IF ABS(x) > 1] AS d FROM data")
    assert transpile(
        "from data select [coalesce(x, 0) for x in numbers if (x > 0)] as d"
    ) == ("SELECT [COALESCE(x, 0) FOR x IN numbers IF (x > 0)] AS d FROM data")


def test_duckdb_list_comprehension_over_a_qualified_array() -> None:
    assert transpile("from data select [x for x in data.numbers] as d") == (
        "SELECT [x FOR x IN data.numbers] AS d FROM data"
    )


def test_list_comprehension_elsewhere_is_array_select() -> None:
    assert transpile(
        "from data select [x * 2 for x in numbers] as d", dialect="postgres"
    ) == ("SELECT ARRAY(SELECT x * 2 FROM UNNEST(numbers) AS x) AS d FROM data")
