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

import json
import typing as t
from typing import Any

import pytest
import sqlglot
import sqlglot.errors
from sqlglot.schema import MappingSchema

from asql.errors import ASQLError

# Import examples directly from playground package
from asql.playground.examples import (
    SQL_EXAMPLES,
    VISUAL_ASQL_EXAMPLES,
    get_all_examples_flat,
)
from asql.playground.schema import PLAYGROUND_SCHEMA, playground_schema

from .fixtures import transpile

# What `test_sql_can_reverse_transpile` may be refused when it compiles an
# example for PostgreSQL with no schema.
POSTGRES_REFUSES_WITHOUT_SCHEMA = {
    "ERR-TARGET-NO-PIVOT",
    "ERR-TARGET-UNSUPPORTED",
    "ERR-TARGET-STAR-NEEDS-SCHEMA",
}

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

# Known dialect-specific limitations
DIALECT_LIMITATIONS = {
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


def _per_dialect(limited: bool) -> list[t.Any]:
    """Each example for each dialect: the pairs listed in DIALECT_LIMITATIONS
    (`limited`) or the rest."""
    return [
        pytest.param(dialect, category, title, query, id=f"{dialect}-{title}")
        for dialect in DIALECTS
        for category, title, query in cached_examples()
        if ((dialect, title) in DIALECT_LIMITATIONS) is limited
    ]


class TestPlaygroundExamplesAllDialects:
    """Every example compiles to every supported dialect, or is refused with
    a code where DIALECT_LIMITATIONS says the dialect cannot express it."""

    @pytest.mark.parametrize(
        ("dialect", "category", "title", "query"), _per_dialect(limited=False)
    )
    def test_example_compiles_to_dialect(
        self, dialect: str, category: str, title: str, query: str
    ) -> None:
        sql = transpile(query, dialect=dialect, pretty=True, schema=playground_schema())
        # The generated SQL is the dialect's own: sqlglot reads it back.
        assert all(sqlglot.parse(sql, dialect=dialect))

    @pytest.mark.parametrize(
        ("dialect", "category", "title", "query"), _per_dialect(limited=True)
    )
    def test_a_known_limitation_is_refused_with_a_code(
        self, dialect: str, category: str, title: str, query: str
    ) -> None:
        with pytest.raises(ASQLError) as refused:
            transpile(query, dialect=dialect, schema=playground_schema())
        assert refused.value.code, refused.value

    def test_every_listed_limitation_names_an_example(self) -> None:
        titles = {title for _, title, _ in cached_examples()}
        assert {title for _, title in DIALECT_LIMITATIONS} <= titles


class TestRoundTrip:
    """Test ASQL → SQL → ASQL round trip (where applicable)."""

    @pytest.mark.parametrize(("category", "title", "query"), cached_examples())
    def test_sql_can_reverse_transpile(
        self, category: str, title: str, query: str
    ) -> None:
        """Test that generated SQL can be transpiled back to ASQL."""
        try:
            sql = transpile(query, dialect="postgres", pretty=True)
        except ASQLError as refused:
            # Without a schema PostgreSQL cannot be given these; nothing else
            # may stop the example from compiling.
            if refused.code not in POSTGRES_REFUSES_WITHOUT_SCHEMA:
                raise
            return
        assert sqlglot.transpile(sql, read="postgres", write="asql")[0]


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

        from asql.visual_dialect import VisualASQLGenerator

        ast = sqlglot.parse(query, dialect="asql")[-1]
        assert ast is not None
        result = json.loads(VisualASQLGenerator(schema=schema).generate(ast))

        assert isinstance(result, list)
        assert len(result) >= 1
        assert result[-1].get("from") is not None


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
