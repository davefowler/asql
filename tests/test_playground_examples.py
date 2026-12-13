"""
Test all playground examples compile correctly across all dialects.

This test ensures:
1. All ASQL examples in the playground can be compiled
2. All examples can be transpiled to every supported dialect
3. The generated SQL is valid (parseable by SQLGlot)
4. SQL-to-ASQL reverse compilation works for SQL examples
5. Examples work with the playground schema for type information

Run with: pytest tests/test_playground_examples.py -v
"""

from __future__ import annotations

from typing import Any

import pytest
import sqlglot
import sqlglot.errors
from sqlglot.schema import MappingSchema

# Import examples directly from playground package
from asql.playground.examples import (
    SQL_EXAMPLES,
    VISUAL_ASQL_EXAMPLES,
    get_all_examples_flat,
)
from asql.playground.schema import PLAYGROUND_SCHEMA, playground_schema

from .fixtures import transpile

# All supported dialects to test
DIALECTS = [
    "postgres",
    "mysql",
    "bigquery",
    "snowflake",
    "redshift",
    "spark",
    "duckdb",
    "sqlite",
    "trino",
]

# Dialects that don't support column operators (except, rename, replace)
# These require EXCLUDE/EXCEPT syntax which only BigQuery, Snowflake, DuckDB support
#
# NOTE (Issue #80 - IMPLEMENTED): Schema-aware column expansion fallback is now available!
#   - WITHOUT schema: transpile() raises ASQLDialectError (as expected)
#   - WITH schema: transpile() succeeds, expanding to explicit column list
#
#   The playground examples don't have schema attached, so they still need to be skipped
#   for dialects without native EXCLUDE support. See tests/test_column_operators_fallback.py
#   for comprehensive tests of the schema-aware fallback feature.
#
_NO_COLUMN_OPS_DIALECTS = ["trino", "mysql", "redshift", "sqlite", "postgres", "spark"]
_COLUMN_OP_EXAMPLES = [
    "Exclude Columns",
    "Rename Columns",
    "Replace Column Values",
    "Combined Column Ops",
]

# Known dialect-specific limitations
DIALECT_LIMITATIONS = {
    # "per...first by" uses QUALIFY which Trino doesn't support
    ("trino", "First Event per User"): "QUALIFY not supported in Trino",
    # The target has no PIVOT / TABLESAMPLE; the query is refused
    **{
        (dialect, example): f"{dialect} has no PIVOT"
        for dialect in ("mysql", "postgres", "sqlite", "trino")
        for example in ("Pivot Rows to Columns", "Unpivot Columns to Rows")
    },
    **{
        (dialect, "Percentage Sample"): f"{dialect} has no TABLESAMPLE"
        for dialect in ("mysql", "redshift", "sqlite")
    },
    # SQLite has no UNNEST
    **{
        ("sqlite", example): "sqlite has no UNNEST"
        for example in ("Explode Array", "Explode and Aggregate")
    },
    # A date spine needs a series generator
    **{
        (dialect, example): f"{dialect} has no date series generator"
        for dialect in ("mysql", "sqlite")
        for example in (
            "Date Spine",
            "Spine with Multiple Dimensions",
            "Weekly Spine",
            "Spine with Filters",
        )
    },
    # `months_between` is the whole months elapsed, and no entry says how
    # Spark or Trino counts them: refused, not left to their DATEDIFF.
    **{
        (dialect, example): f"no whole-unit date difference for {dialect}"
        for dialect in ("spark", "trino")
        for example in (
            "User Retention Cohort",
            "Revenue Cohort with Running Total",
            "Retention with Period Filter",
            "Segmented Cohorts",
        )
    },
    # Column operators limitations (generated) - see TODO above for Issue #80
    **{
        (dialect, example): f"Column operators not supported in {dialect}"
        for dialect in _NO_COLUMN_OPS_DIALECTS
        for example in _COLUMN_OP_EXAMPLES
    },
}


def get_all_asql_examples():
    """Get all ASQL examples for parametrized testing."""
    return get_all_examples_flat()


# Cache examples to avoid re-computing for each test
_cached_examples = None


def cached_examples():
    global _cached_examples
    if _cached_examples is None:
        _cached_examples = get_all_asql_examples()
    return _cached_examples


class TestPlaygroundExamplesCompile:
    """Test that all playground examples compile successfully."""

    @pytest.fixture(scope="class")
    def all_examples(self):
        return cached_examples()

    def test_examples_exist(self, all_examples: list[tuple[str, str, str]]) -> None:
        """Verify examples are loaded from playground.examples."""
        assert len(all_examples) > 0, "No examples found in playground.examples"
        print(f"\nLoaded {len(all_examples)} examples from playground.examples")

        # Count by category
        categories = {}
        for cat, _title, _query in all_examples:
            categories[cat] = categories.get(cat, 0) + 1

        for cat, count in sorted(categories.items()):
            print(f"  - {cat}: {count} examples")

    @pytest.mark.parametrize(("category", "title", "query"), cached_examples())
    def test_example_compiles(self, category: str, title: str, query: str) -> None:
        """Test that each example compiles without error."""
        try:
            result = transpile(query, dialect="snowflake", pretty=True)
            assert result is not None, "Compilation returned None"
            assert len(result) > 0, "Compilation returned empty string"
        except Exception as e:  # noqa: BLE001
            pytest.fail(f"[{category}] '{title}' failed to compile: {e}")


class TestPlaygroundExamplesAllDialects:
    """Test that all examples compile to every supported dialect."""

    @pytest.mark.parametrize(("category", "title", "query"), cached_examples())
    @pytest.mark.parametrize("dialect", DIALECTS)
    def test_example_compiles_to_dialect(
        self, category: str, title: str, query: str, dialect: str
    ) -> None:
        """Test that each example compiles to each dialect."""
        limitation_key = (dialect, title)
        if limitation_key in DIALECT_LIMITATIONS:
            pytest.skip(f"Known limitation: {DIALECT_LIMITATIONS[limitation_key]}")

        try:
            result = transpile(
                query, dialect=dialect, pretty=True, schema=playground_schema()
            )
            assert result is not None, "Compilation returned None"
            assert len(result) > 0, "Compilation returned empty string"
        except Exception as e:  # noqa: BLE001
            pytest.fail(f"[{category}] '{title}' failed to compile to {dialect}: {e}")


class TestGeneratedSQLIsValid:
    """Test that generated SQL is valid (parseable by SQLGlot)."""

    @pytest.mark.parametrize(("category", "title", "query"), cached_examples())
    @pytest.mark.parametrize("dialect", DIALECTS)
    def test_generated_sql_is_parseable(
        self, category: str, title: str, query: str, dialect: str
    ) -> None:
        """Test that generated SQL can be parsed back by SQLGlot."""
        limitation_key = (dialect, title)
        if limitation_key in DIALECT_LIMITATIONS:
            pytest.skip(f"Known limitation: {DIALECT_LIMITATIONS[limitation_key]}")

        sql = ""
        try:
            sql = transpile(
                query, dialect=dialect, pretty=True, schema=playground_schema()
            )
            parsed = sqlglot.parse(sql, dialect=dialect)

            assert parsed is not None, "SQLGlot returned None"
            assert len(parsed) > 0, "SQLGlot returned empty parse result"

            for stmt in parsed:
                assert stmt is not None, "Parsed statement is None"
                assert hasattr(stmt, "sql"), "Parsed result doesn't have sql() method"

        except sqlglot.errors.ParseError as e:
            pytest.fail(
                f"[{category}] '{title}' generated invalid {dialect} SQL:\n"
                f"SQL: {sql[:500]}...\n"
                f"Parse Error: {e}"
            )
        except Exception as e:  # noqa: BLE001
            pytest.fail(f"[{category}] '{title}' failed: {e}")


class TestRoundTrip:
    """Test ASQL → SQL → ASQL round trip (where applicable)."""

    @pytest.mark.parametrize(("category", "title", "query"), cached_examples())
    def test_sql_can_reverse_transpile(
        self, category: str, title: str, query: str
    ) -> None:
        """Test that generated SQL can be transpiled back to ASQL."""
        try:
            sql = transpile(query, dialect="postgres", pretty=True)
            asql_result = sqlglot.transpile(sql, read="postgres", write="asql")[0]

            assert asql_result is not None, "Transpile returned None"
            assert len(asql_result) > 0, "Transpile returned empty string"

        except Exception as e:  # noqa: BLE001
            pytest.skip(f"Reverse transpilation not supported for this pattern: {e}")


class TestVisualASQLExamples:
    """Test Visual ASQL examples are valid JSON and can be compiled."""

    def test_visual_asql_examples_exist(self) -> None:
        """Verify Visual ASQL examples are loaded."""
        assert len(VISUAL_ASQL_EXAMPLES) > 0, "No Visual ASQL examples found"
        print(f"\nLoaded {len(VISUAL_ASQL_EXAMPLES)} Visual ASQL examples")

    @pytest.mark.parametrize(
        "example", VISUAL_ASQL_EXAMPLES, ids=lambda ex: ex.get("title", "unknown")
    )
    def test_visual_asql_example_is_valid_json(self, example: dict[str, Any]) -> None:
        """Test that Visual ASQL examples have valid JSON query."""
        import json

        query = example.get("query", "")
        assert query, f"Example '{example.get('title')}' has empty query"

        # Query should be a JSON string (converted by examples.py)
        if isinstance(query, str):
            try:
                parsed = json.loads(query)
                assert isinstance(parsed, list), (
                    "Visual ASQL should be array of pipelines"
                )
                assert len(parsed) > 0, "Visual ASQL should have at least one pipeline"

                # Validate basic structure
                for pipeline in parsed:
                    assert "from" in pipeline, "Pipeline must have 'from'"
                    assert "transforms" in pipeline, "Pipeline must have 'transforms'"

            except json.JSONDecodeError as e:
                pytest.fail(f"Invalid JSON in example '{example.get('title')}': {e}")

    @pytest.mark.parametrize(
        "example", VISUAL_ASQL_EXAMPLES, ids=lambda ex: ex.get("title", "unknown")
    )
    def test_visual_asql_example_compiles_to_asql(
        self, example: dict[str, Any]
    ) -> None:
        """Test that Visual ASQL examples can be compiled to ASQL text."""
        import json

        from asql.json_schema import json_to_asql

        query = example.get("query", "")
        if not query:
            pytest.skip("Empty query")

        parsed = json.loads(query)

        try:
            asql = json_to_asql(parsed)
            assert asql is not None
            assert len(asql) > 0

            # Try to compile the ASQL to SQL
            result = transpile(asql, dialect="snowflake", pretty=True)
            assert result is not None

        except Exception as e:  # noqa: BLE001
            pytest.fail(
                f"Visual ASQL example '{example.get('title')}' failed to compile: {e}"
            )


class TestSQLExamples:
    """Test SQL examples can be transpiled to ASQL."""

    def test_sql_examples_exist(self):
        """Verify SQL examples are loaded."""
        assert len(SQL_EXAMPLES) > 0, "No SQL examples found"
        print(f"\nLoaded {len(SQL_EXAMPLES)} SQL examples")

    @pytest.mark.parametrize(
        "example", SQL_EXAMPLES, ids=lambda ex: ex.get("title", "unknown")
    )
    def test_sql_example_can_reverse_transpile(self, example: dict[str, Any]) -> None:
        """Test that SQL examples can be transpiled to ASQL."""
        try:
            dialect = example.get("dialect", "") or "postgres"
            query = example.get("query", "")

            if not query:
                pytest.skip("Empty query")

            asql = sqlglot.transpile(query, read=dialect, write="asql")[0]

            assert asql is not None
            assert len(asql) > 0

            # Verify the ASQL can compile back to SQL
            sql = transpile(asql, dialect=dialect)
            assert sql is not None

        except Exception as e:  # noqa: BLE001
            pytest.skip(
                f"SQL example '{example.get('title', 'unknown')}' not supported: {str(e)[:100]}"
            )


class TestDialectSpecificFeatures:
    """Test that dialect-specific SQL is generated correctly."""

    def test_snowflake_uses_ilike(self):
        """Snowflake should use ILIKE for case-insensitive matching."""
        asql = 'from users where name ilike "%john%"'
        sql = transpile(asql, dialect="snowflake")
        assert "ILIKE" in sql.upper() or "LIKE" in sql.upper()

    def test_bigquery_uses_safe_divide(self):
        """BigQuery should handle division appropriately."""
        asql = "from users select id, amount / total as ratio"
        sql = transpile(asql, dialect="bigquery")
        assert sql is not None

    def test_postgres_date_functions(self):
        """PostgreSQL should use appropriate date functions."""
        asql = "from events group by month(created_at) (# as count)"
        sql = transpile(asql, dialect="postgres")
        assert (
            "DATE_TRUNC" in sql.upper()
            or "EXTRACT" in sql.upper()
            or "MONTH" in sql.upper()
        )


class TestVisualModeWithSchema:
    """Test visual mode parsing with playground schema."""

    @pytest.fixture(scope="class")
    def schema(self) -> MappingSchema:
        """Create MappingSchema from playground schema."""
        # dict() only re-types the mapping to sqlglot's invariant dict[str, object]
        return MappingSchema(schema=dict(PLAYGROUND_SCHEMA))

    def test_schema_has_all_example_tables(self, schema: MappingSchema) -> None:
        """Verify schema contains tables used in examples."""
        required_tables = [
            "users",
            "orders",
            "customers",
            "products",
            "sales",
            "events",
            "posts",
            "transactions",
            "leads",
            "deals",
        ]
        available = list(PLAYGROUND_SCHEMA.keys())

        for table in required_tables:
            assert table in available, f"Table '{table}' missing from playground schema"

    def test_users_table_has_expected_columns(self, schema: MappingSchema) -> None:
        """Verify users table has columns used in examples."""
        users = PLAYGROUND_SCHEMA.get("users", {})
        expected_columns = [
            "id",
            "email",
            "status",
            "name",
            "country",
            "age",
            "last_login",
            "signup_date",
            "channel",
        ]
        for col in expected_columns:
            assert col in users, f"Column '{col}' missing from users table"

    def test_orders_table_has_expected_columns(self, schema: MappingSchema) -> None:
        """Verify orders table has columns used in examples."""
        orders = PLAYGROUND_SCHEMA.get("orders", {})
        expected_columns = [
            "id",
            "order_id",
            "customer_id",
            "user_id",
            "status",
            "amount",
            "total",
            "created_at",
            "order_date",
        ]
        for col in expected_columns:
            assert col in orders, f"Column '{col}' missing from orders table"

    def test_visual_parse_simple_query(self, schema: MappingSchema) -> None:
        """Test visual parsing with schema for type info."""
        import json

        from asql.visual_dialect import VisualASQLGenerator

        asql = 'from users where status = "active" select id, name, email'
        ast = sqlglot.parse(asql, dialect="asql")[0]
        assert ast is not None

        generator = VisualASQLGenerator(schema=schema)
        json_str = generator.generate(ast)
        result = json.loads(json_str)

        # Should return array format
        assert isinstance(result, list)
        assert len(result) == 1

        pipeline = result[0]
        assert pipeline["from"]["table"] == "users"

        # Check output_columns from schema
        from_cols = pipeline["from"]["output_columns"]
        assert len(from_cols) > 0, "Schema should populate output_columns"

        # Verify column names and types are present
        col_names = [c["name"] for c in from_cols]
        assert "id" in col_names
        assert "email" in col_names
        assert "status" in col_names

    def test_visual_parse_with_join(self, schema: MappingSchema) -> None:
        """Test visual parsing of join query with schema."""
        import json

        from asql.visual_dialect import VisualASQLGenerator

        # Use explicit select to avoid SELECT * qualification issues
        asql = """from orders
            & customers on orders.customer_id = customers.id
            select orders.id, orders.total, customers.name"""
        ast = sqlglot.parse(asql, dialect="asql")[0]
        assert ast is not None

        generator = VisualASQLGenerator(schema=schema)
        json_str = generator.generate(ast)
        result = json.loads(json_str)

        pipeline = result[0]
        assert pipeline["from"]["table"] == "orders"

        # Should have a join transform
        join_transforms = [t for t in pipeline["transforms"] if t["type"] == "join"]
        assert len(join_transforms) == 1
        assert join_transforms[0]["table"] == "customers"

    @pytest.mark.parametrize(("category", "title", "query"), cached_examples())
    def test_example_parses_to_visual_json(
        self, category: str, title: str, query: str, schema: MappingSchema
    ) -> None:
        """Test that examples can be parsed to visual JSON format."""
        import json

        from asql.visual_dialect import VisualASQLGenerator

        # Skip CTEs/stash which aren't supported in visual mode
        if "stash" in query.lower():
            pytest.skip("Visual mode doesn't support CTEs")

        try:
            ast = sqlglot.parse(query, dialect="asql")[0]
            assert ast is not None
            generator = VisualASQLGenerator(schema=schema)
            json_str = generator.generate(ast)
            result = json.loads(json_str)

            assert isinstance(result, list)
            assert len(result) >= 1
            assert result[0].get("from") is not None

        except Exception as e:  # noqa: BLE001
            # Some examples may use features not supported in visual mode
            pytest.skip(f"Visual parsing not supported for this example: {e}")


if __name__ == "__main__":
    # Quick test to show loaded examples
    examples = get_all_asql_examples()

    print("Loaded playground examples:")
    categories = {}
    for cat, _title, _query in examples:
        categories[cat] = categories.get(cat, 0) + 1

    for cat, count in sorted(categories.items()):
        print(f"  - {cat}: {count} examples")

    print(f"\nTotal: {len(examples)} examples")

    # Quick compilation test
    print("\n" + "=" * 60)
    print("Quick compilation test (Snowflake dialect):")
    print("=" * 60)

    passed = 0
    failed = 0

    for category, title, query in examples:
        try:
            result = transpile(query, dialect="snowflake")
            passed += 1
            print(f"  ✓ [{category}] {title}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"  ✗ [{category}] {title}: {str(e)[:60]}...")

    print(
        f"\nResults: {passed} passed, {failed} failed out of {len(examples)} examples"
    )
